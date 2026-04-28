#!/usr/bin/env python3
"""
photo_dedup.py — Google Photos ↔ OneDrive duplicate finder
============================================================
Compares photos across both services using a 3-stage pipeline:
  1. Filename match  (instant, no downloads)
  2. Date/time match (fast, metadata only)
  3. Perceptual hash (thorough, requires download)

Usage:
  python photo_dedup.py [--mode filename|datetime|phash|all] [--export report.csv]
"""

import os
import io
import csv
import json
import hashlib
import logging
import argparse
import tempfile
import urllib.request
from datetime import datetime, timezone
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Optional

# ── Optional heavy dependencies (graceful degradation) ──────────────────────
try:
    import numpy as np
    import cv2
    _CV2_AVAILABLE = True
except ImportError:
    _CV2_AVAILABLE = False

try:
    from PIL import Image
    _PIL_AVAILABLE = True
except ImportError:
    _PIL_AVAILABLE = False

# ── Google / OneDrive SDKs ───────────────────────────────────────────────────
try:
    from google.oauth2.credentials import Credentials
    from google_auth_oauthlib.flow import InstalledAppFlow
    from google.auth.transport.requests import Request
    import googleapiclient.discovery
    _GOOGLE_AVAILABLE = True
except ImportError:
    _GOOGLE_AVAILABLE = False

try:
    import msal
    import requests as _requests
    _MSAL_AVAILABLE = True
except ImportError:
    _MSAL_AVAILABLE = False

# ── Logging ──────────────────────────────────────────────────────────────────
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-8s %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger("photo_dedup")

# ── Configuration ─────────────────────────────────────────────────────────────
CONFIG_DIR = Path.home() / ".photo_dedup"
GOOGLE_TOKEN_FILE  = CONFIG_DIR / "google_token.json"
GOOGLE_CREDS_FILE  = CONFIG_DIR / "google_credentials.json"
ONEDRIVE_TOKEN_FILE = CONFIG_DIR / "onedrive_token.json"

GOOGLE_SCOPES = ["https://www.googleapis.com/auth/photoslibrary.readonly"]

ONEDRIVE_CLIENT_ID = os.getenv("ONEDRIVE_CLIENT_ID", "")
ONEDRIVE_SCOPES    = ["Files.Read", "Files.Read.All"]
ONEDRIVE_AUTHORITY = "https://login.microsoftonline.com/common"

PHASH_THRESHOLD = 10   # Hamming distance ≤ this = visually identical


# ═══════════════════════════════════════════════════════════════════════════════
# Data model
# ═══════════════════════════════════════════════════════════════════════════════

@dataclass
class PhotoMeta:
    """Normalised metadata for one photo from either service."""
    source: str                    # "google" | "onedrive"
    id: str                        # service-native ID
    filename: str                  # basename, lowercase-normalised
    taken_at: Optional[datetime]   # creation / capture time (UTC)
    width: int  = 0
    height: int = 0
    file_size: int = 0             # bytes (0 = unknown)
    download_url: str = ""         # ephemeral URL for pixel download
    phash: Optional[str] = None    # 64-bit hex string, computed lazily

    @property
    def megapixels(self) -> float:
        return (self.width * self.height) / 1_000_000 if self.width else 0.0

    @property
    def stem(self) -> str:
        """Filename without extension."""
        return Path(self.filename).stem

    @property
    def ext(self) -> str:
        return Path(self.filename).suffix.lower()


@dataclass
class DuplicatePair:
    google: PhotoMeta
    onedrive: PhotoMeta
    match_reason: str              # "filename" | "datetime" | "phash"
    recommended_keep: str         # "google" | "onedrive" | "tie"
    quality_note: str = ""

    def to_row(self) -> dict:
        return {
            "match_reason":       self.match_reason,
            "recommended_keep":   self.recommended_keep,
            "quality_note":       self.quality_note,
            "google_id":          self.google.id,
            "google_filename":    self.google.filename,
            "google_taken_at":    self.google.taken_at,
            "google_mp":          f"{self.google.megapixels:.1f}",
            "onedrive_id":        self.onedrive.id,
            "onedrive_filename":  self.onedrive.filename,
            "onedrive_taken_at":  self.onedrive.taken_at,
            "onedrive_mp":        f"{self.onedrive.megapixels:.1f}",
        }


# ═══════════════════════════════════════════════════════════════════════════════
# Auth helpers
# ═══════════════════════════════════════════════════════════════════════════════

def _google_auth() -> "googleapiclient.discovery.Resource":
    if not _GOOGLE_AVAILABLE:
        raise ImportError("Install: pip install google-auth google-auth-oauthlib google-auth-httplib2 google-api-python-client")

    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    creds = None

    if GOOGLE_TOKEN_FILE.exists():
        creds = Credentials.from_authorized_user_file(str(GOOGLE_TOKEN_FILE), GOOGLE_SCOPES)

    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            if not GOOGLE_CREDS_FILE.exists():
                raise FileNotFoundError(
                    f"Google OAuth credentials not found at {GOOGLE_CREDS_FILE}\n"
                    "Download from Google Cloud Console → APIs & Services → Credentials."
                )
            flow = InstalledAppFlow.from_client_secrets_file(str(GOOGLE_CREDS_FILE), GOOGLE_SCOPES)
            creds = flow.run_local_server(port=0)
        GOOGLE_TOKEN_FILE.write_text(creds.to_json())

    return googleapiclient.discovery.build(
        "photoslibrary", "v1",
        credentials=creds,
        static_discovery=False,
    )


def _onedrive_token() -> str:
    if not _MSAL_AVAILABLE:
        raise ImportError("Install: pip install msal requests")
    if not ONEDRIVE_CLIENT_ID:
        raise ValueError("Set env var ONEDRIVE_CLIENT_ID before running.")

    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    cache = msal.SerializableTokenCache()
    if ONEDRIVE_TOKEN_FILE.exists():
        cache.deserialize(ONEDRIVE_TOKEN_FILE.read_text())

    app = msal.PublicClientApplication(
        ONEDRIVE_CLIENT_ID,
        authority=ONEDRIVE_AUTHORITY,
        token_cache=cache,
    )
    accounts = app.get_accounts()
    result = app.acquire_token_silent(ONEDRIVE_SCOPES, account=accounts[0]) if accounts else None

    if not result:
        flow = app.initiate_device_flow(scopes=ONEDRIVE_SCOPES)
        print(flow["message"])   # instructs user to visit URL and enter code
        result = app.acquire_token_by_device_flow(flow)

    if "access_token" not in result:
        raise RuntimeError(f"OneDrive auth failed: {result.get('error_description')}")

    ONEDRIVE_TOKEN_FILE.write_text(cache.serialize())
    return result["access_token"]


# ═══════════════════════════════════════════════════════════════════════════════
# Photo listing
# ═══════════════════════════════════════════════════════════════════════════════

def _parse_dt(s: Optional[str]) -> Optional[datetime]:
    if not s:
        return None
    for fmt in ("%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%dT%H:%M:%S.%fZ", "%Y-%m-%dT%H:%M:%S%z"):
        try:
            dt = datetime.strptime(s, fmt)
            return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)
        except ValueError:
            continue
    return None


def list_google_photos(service) -> list[PhotoMeta]:
    """Page through the entire Google Photos library."""
    photos: list[PhotoMeta] = []
    page_token = None
    log.info("Fetching Google Photos library…")

    while True:
        body = {"pageSize": 100}
        if page_token:
            body["pageToken"] = page_token

        resp = service.mediaItems().list(**body).execute()  # type: ignore[attr-defined]
        items = resp.get("mediaItems", [])

        for item in items:
            meta = item.get("mediaMetadata", {})
            photo_meta = meta.get("photo", {})
            photos.append(PhotoMeta(
                source="google",
                id=item["id"],
                filename=item.get("filename", "").lower(),
                taken_at=_parse_dt(meta.get("creationTime")),
                width=int(meta.get("width", 0)),
                height=int(meta.get("height", 0)),
                download_url=item.get("baseUrl", "") + "=d",
            ))

        log.info("  Google Photos: %d items so far…", len(photos))
        page_token = resp.get("nextPageToken")
        if not page_token:
            break

    log.info("Google Photos: %d total items.", len(photos))
    return photos


def list_onedrive_photos(token: str) -> list[PhotoMeta]:
    """Recursively walk OneDrive looking for image files."""
    import requests as req
    photos: list[PhotoMeta] = []
    headers = {"Authorization": f"Bearer {token}"}
    GRAPH = "https://graph.microsoft.com/v1.0"
    IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".heic", ".heif", ".webp", ".gif", ".bmp", ".tiff", ".tif"}

    log.info("Fetching OneDrive photos…")

    def _walk(folder_url: str):
        resp = req.get(folder_url, headers=headers, timeout=30)
        resp.raise_for_status()
        data = resp.json()

        for item in data.get("value", []):
            if "folder" in item:
                child_url = f"{GRAPH}/me/drive/items/{item['id']}/children"
                _walk(child_url)
            elif "file" in item:
                fname = item.get("name", "").lower()
                if Path(fname).suffix in IMAGE_EXTS:
                    fi = item.get("fileSystemInfo", {})
                    img = item.get("image", {})
                    photos.append(PhotoMeta(
                        source="onedrive",
                        id=item["id"],
                        filename=fname,
                        taken_at=_parse_dt(fi.get("createdDateTime") or fi.get("lastModifiedDateTime")),
                        width=img.get("width", 0),
                        height=img.get("height", 0),
                        file_size=item.get("size", 0),
                        download_url=item.get("@microsoft.graph.downloadUrl", ""),
                    ))

        next_link = data.get("@odata.nextLink")
        if next_link:
            _walk(next_link)

    _walk(f"{GRAPH}/me/drive/root/children")
    log.info("OneDrive: %d total image files.", len(photos))
    return photos


# ═══════════════════════════════════════════════════════════════════════════════
# Perceptual hash
# ═══════════════════════════════════════════════════════════════════════════════

def _download_bytes(url: str) -> bytes:
    with urllib.request.urlopen(url, timeout=20) as r:
        return r.read()


def _compute_phash_cv2(img_bytes: bytes) -> str:
    """64-bit pHash via OpenCV."""
    arr = np.frombuffer(img_bytes, dtype=np.uint8)
    img = cv2.imdecode(arr, cv2.IMREAD_GRAYSCALE)
    img = cv2.resize(img, (32, 32), interpolation=cv2.INTER_AREA)
    dct = cv2.dct(np.float32(img))
    dct_low = dct[:8, :8]
    median = float(np.median(dct_low))
    bits = (dct_low > median).flatten().astype(np.uint8)
    # pack into 8 bytes → 16-char hex
    return bytes(
        int("".join(str(b) for b in bits[i:i+8]), 2) for i in range(0, 64, 8)
    ).hex()


def _compute_phash_pil(img_bytes: bytes) -> str:
    """64-bit average-hash via Pillow (fallback when OpenCV absent)."""
    img = Image.open(io.BytesIO(img_bytes)).convert("L").resize((8, 8), Image.LANCZOS)
    pixels = list(img.getdata())
    avg = sum(pixels) / len(pixels)
    bits = [1 if p > avg else 0 for p in pixels]
    return bytes(
        int("".join(str(b) for b in bits[i:i+8]), 2) for i in range(0, 64, 8)
    ).hex()


def compute_phash(photo: PhotoMeta) -> Optional[str]:
    if photo.phash:
        return photo.phash
    if not photo.download_url:
        return None
    try:
        data = _download_bytes(photo.download_url)
        if _CV2_AVAILABLE:
            photo.phash = _compute_phash_cv2(data)
        elif _PIL_AVAILABLE:
            photo.phash = _compute_phash_pil(data)
        else:
            # Fallback: MD5 of raw bytes (only catches exact duplicates)
            photo.phash = hashlib.md5(data).hexdigest()
    except Exception as exc:
        log.warning("  Could not hash %s (%s): %s", photo.filename, photo.source, exc)
    return photo.phash


def _hamming(a: str, b: str) -> int:
    """Hamming distance between two hex pHash strings."""
    ai, bi = int(a, 16), int(b, 16)
    xor = ai ^ bi
    return bin(xor).count("1")


# ═══════════════════════════════════════════════════════════════════════════════
# Quality comparison
# ═══════════════════════════════════════════════════════════════════════════════

def _better_copy(g: PhotoMeta, o: PhotoMeta) -> tuple[str, str]:
    """Return (recommended_keep, quality_note)."""
    gmp, omp = g.megapixels, o.megapixels
    if gmp > omp * 1.05:
        return "google", f"Google higher res ({gmp:.1f} MP vs {omp:.1f} MP)"
    if omp > gmp * 1.05:
        return "onedrive", f"OneDrive higher res ({omp:.1f} MP vs {gmp:.1f} MP)"
    if g.file_size and o.file_size:
        if g.file_size > o.file_size * 1.1:
            return "google", "Google larger file (likely less compressed)"
        if o.file_size > g.file_size * 1.1:
            return "onedrive", "OneDrive larger file (likely less compressed)"
    return "tie", "Identical quality; keep either"


# ═══════════════════════════════════════════════════════════════════════════════
# Comparison engine
# ═══════════════════════════════════════════════════════════════════════════════

def compare_photos(
    google_photos: list[PhotoMeta],
    onedrive_photos: list[PhotoMeta],
    mode: str = "all",
) -> list[DuplicatePair]:
    """
    mode: "filename" | "datetime" | "phash" | "all"
      all  → run filename first, then datetime on remainders, then phash
    """
    duplicates: list[DuplicatePair] = []
    matched_g: set[str] = set()
    matched_o: set[str] = set()

    def _record(g: PhotoMeta, o: PhotoMeta, reason: str):
        matched_g.add(g.id)
        matched_o.add(o.id)
        keep, note = _better_copy(g, o)
        duplicates.append(DuplicatePair(g, o, reason, keep, note))

    # ── Stage 1: filename ──────────────────────────────────────────────────
    if mode in ("filename", "all"):
        log.info("Stage 1/3: filename matching…")
        od_by_name: dict[str, list[PhotoMeta]] = {}
        for o in onedrive_photos:
            od_by_name.setdefault(o.stem, []).append(o)

        for g in google_photos:
            candidates = od_by_name.get(g.stem, [])
            for o in candidates:
                if g.id not in matched_g and o.id not in matched_o:
                    _record(g, o, "filename")
                    break

        log.info("  Found %d filename matches.", sum(1 for d in duplicates if d.match_reason == "filename"))

    # ── Stage 2: datetime ──────────────────────────────────────────────────
    if mode in ("datetime", "all"):
        log.info("Stage 2/3: date/time matching…")
        unmatched_g = [g for g in google_photos  if g.id not in matched_g and g.taken_at]
        unmatched_o = [o for o in onedrive_photos if o.id not in matched_o and o.taken_at]

        # Build a 1-second-bucket index from OneDrive
        od_by_dt: dict[int, list[PhotoMeta]] = {}
        for o in unmatched_o:
            bucket = int(o.taken_at.timestamp())  # type: ignore[union-attr]
            od_by_dt.setdefault(bucket, []).append(o)

        for g in unmatched_g:
            ts = int(g.taken_at.timestamp())  # type: ignore[union-attr]
            # Check ±1 s to account for timezone rounding
            for delta in (0, 1, -1):
                for o in od_by_dt.get(ts + delta, []):
                    if g.id not in matched_g and o.id not in matched_o:
                        _record(g, o, "datetime")
                        break

        dt_matches = sum(1 for d in duplicates if d.match_reason == "datetime")
        log.info("  Found %d date/time matches.", dt_matches)

    # ── Stage 3: perceptual hash ───────────────────────────────────────────
    if mode in ("phash", "all"):
        unmatched_g = [g for g in google_photos  if g.id not in matched_g]
        unmatched_o = [o for o in onedrive_photos if o.id not in matched_o]

        if unmatched_g and unmatched_o:
            log.info("Stage 3/3: perceptual hash matching (%d × %d)…", len(unmatched_g), len(unmatched_o))
            if not (_CV2_AVAILABLE or _PIL_AVAILABLE):
                log.warning("  OpenCV and Pillow not available; using MD5 (exact byte match only).")

            log.info("  Downloading & hashing %d Google photos…", len(unmatched_g))
            for i, g in enumerate(unmatched_g, 1):
                compute_phash(g)
                if i % 20 == 0:
                    log.info("    %d/%d hashed", i, len(unmatched_g))

            log.info("  Downloading & hashing %d OneDrive photos…", len(unmatched_o))
            for i, o in enumerate(unmatched_o, 1):
                compute_phash(o)
                if i % 20 == 0:
                    log.info("    %d/%d hashed", i, len(unmatched_o))

            log.info("  Comparing hashes…")
            for g in unmatched_g:
                if not g.phash or g.id in matched_g:
                    continue
                for o in unmatched_o:
                    if not o.phash or o.id in matched_o:
                        continue
                    dist = _hamming(g.phash, o.phash)
                    if dist <= PHASH_THRESHOLD:
                        _record(g, o, "phash")
                        break

            ph_matches = sum(1 for d in duplicates if d.match_reason == "phash")
            log.info("  Found %d perceptual hash matches.", ph_matches)
        else:
            log.info("Stage 3/3: no unmatched photos remain — skipping hash stage.")

    return duplicates


# ═══════════════════════════════════════════════════════════════════════════════
# Reporting
# ═══════════════════════════════════════════════════════════════════════════════

def print_report(duplicates: list[DuplicatePair]):
    if not duplicates:
        print("\n✅  No duplicates found.")
        return

    print(f"\n{'─'*72}")
    print(f"  📸  Found {len(duplicates)} duplicate pair(s)")
    print(f"{'─'*72}\n")

    by_reason: dict[str, list[DuplicatePair]] = {}
    for d in duplicates:
        by_reason.setdefault(d.match_reason, []).append(d)

    for reason, pairs in by_reason.items():
        print(f"  ── Matched by {reason.upper()} ({len(pairs)}) ──")
        for p in pairs:
            keep_icon = {"google": "G✓", "onedrive": "O✓", "tie": "≈"}.get(p.recommended_keep, "?")
            print(f"  [{keep_icon}] {p.google.filename}")
            print(f"       Google    : {p.google.megapixels:.1f} MP  taken {p.google.taken_at}")
            print(f"       OneDrive  : {p.onedrive.megapixels:.1f} MP  taken {p.onedrive.taken_at}")
            print(f"       → {p.quality_note}")
            print()


def export_csv(duplicates: list[DuplicatePair], path: str):
    if not duplicates:
        return
    fieldnames = list(duplicates[0].to_row().keys())
    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(d.to_row() for d in duplicates)
    log.info("Report saved → %s", path)


# ═══════════════════════════════════════════════════════════════════════════════
# CLI entry point
# ═══════════════════════════════════════════════════════════════════════════════

def _cli():
    parser = argparse.ArgumentParser(
        description="Find duplicate photos between Google Photos and OneDrive.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    parser.add_argument(
        "--mode",
        choices=["filename", "datetime", "phash", "all"],
        default="all",
        help="Comparison strategy (default: all — runs all three stages in order)",
    )
    parser.add_argument(
        "--export",
        metavar="FILE.csv",
        help="Export results to CSV",
    )
    parser.add_argument(
        "--skip-google",
        action="store_true",
        help="Skip Google Photos (useful for testing with --demo)",
    )
    parser.add_argument(
        "--skip-onedrive",
        action="store_true",
        help="Skip OneDrive",
    )
    parser.add_argument(
        "--demo",
        action="store_true",
        help="Run with synthetic demo data (no auth required)",
    )
    args = parser.parse_args()

    if args.demo:
        google_photos, onedrive_photos = _demo_data()
    else:
        google_photos, onedrive_photos = [], []

        if not args.skip_google:
            service = _google_auth()
            google_photos = list_google_photos(service)

        if not args.skip_onedrive:
            token = _onedrive_token()
            onedrive_photos = list_onedrive_photos(token)

    duplicates = compare_photos(google_photos, onedrive_photos, mode=args.mode)
    print_report(duplicates)

    if args.export:
        export_csv(duplicates, args.export)


# ═══════════════════════════════════════════════════════════════════════════════
# Demo / self-test
# ═══════════════════════════════════════════════════════════════════════════════

def _demo_data() -> tuple[list[PhotoMeta], list[PhotoMeta]]:
    """Return synthetic photo lists to exercise all three match stages."""
    t = lambda s: datetime.fromisoformat(s).replace(tzinfo=timezone.utc)
    google = [
        PhotoMeta("google", "g1", "vacation_beach.jpg",    t("2024-07-15T10:30:00"), 4032, 3024),
        PhotoMeta("google", "g2", "birthday_cake.heic",    t("2024-03-20T18:00:00"), 3024, 4032),
        PhotoMeta("google", "g3", "mountain_sunset.jpg",   t("2023-09-05T19:45:00"), 6000, 4000),
        PhotoMeta("google", "g4", "dog_playing.jpg",       t("2024-01-10T09:15:00"), 2048, 1536),
        PhotoMeta("google", "g5", "unique_google_only.jpg",t("2024-06-01T12:00:00"), 1920, 1080),
    ]
    onedrive = [
        PhotoMeta("onedrive", "o1", "vacation_beach.jpg",  t("2024-07-15T10:30:00"), 3024, 2268),  # same name, lower res
        PhotoMeta("onedrive", "o2", "bday_cake.heic",      t("2024-03-20T18:00:01"), 3024, 4032),  # different name, ±1s
        PhotoMeta("onedrive", "o3", "sunset_copy.jpg",     t("2023-09-05T19:45:10"), 6000, 4000),  # different name/time → phash
        PhotoMeta("onedrive", "o4", "dog_playing.jpg",     t("2024-01-10T09:15:00"), 2048, 1536),  # exact match
        PhotoMeta("onedrive", "o5", "unique_onedrive.jpg", t("2024-05-28T08:00:00"), 5472, 3648),
    ]
    # Assign dummy hashes so phash stage can match g3 ↔ o3
    google[2].phash   = "a1b2c3d4e5f60718"
    onedrive[2].phash = "a1b2c3d4e5f60719"   # Hamming distance 1 → match
    return google, onedrive


if __name__ == "__main__":
    _cli()
