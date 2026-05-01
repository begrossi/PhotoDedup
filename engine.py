import hashlib
import io
import logging
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from typing import Optional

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

from models import DuplicatePair, PhotoMeta

log = logging.getLogger("photo_dedup")

PHASH_THRESHOLD = 10  # Hamming distance <= this = visually identical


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


# ── Perceptual hashing ────────────────────────────────────────────────────────

def _download_bytes(url: str) -> bytes:
    with urllib.request.urlopen(url, timeout=20) as r:
        return r.read()


def _compute_phash_cv2(img_bytes: bytes) -> str:
    arr = np.frombuffer(img_bytes, dtype=np.uint8)
    img = cv2.imdecode(arr, cv2.IMREAD_GRAYSCALE)
    img = cv2.resize(img, (32, 32), interpolation=cv2.INTER_AREA)
    dct = cv2.dct(np.float32(img))
    dct_low = dct[:8, :8]
    median = float(np.median(dct_low))
    bits = (dct_low > median).flatten().astype(np.uint8)
    return bytes(
        int("".join(str(b) for b in bits[i:i+8]), 2) for i in range(0, 64, 8)
    ).hex()


def _compute_phash_pil(img_bytes: bytes) -> str:
    img = Image.open(io.BytesIO(img_bytes)).convert("L").resize((8, 8), Image.LANCZOS)
    pixels = list(img.getdata())
    avg = sum(pixels) / len(pixels)
    bits = [1 if p > avg else 0 for p in pixels]
    return bytes(
        int("".join(str(b) for b in bits[i:i+8]), 2) for i in range(0, 64, 8)
    ).hex()


def _compute_phash_video_cv2(url: str) -> Optional[str]:
    """Extract first frame from a local video (file:// URI) and hash it."""
    if not url.startswith("file://"):
        return None
    path = urllib.parse.unquote(urllib.parse.urlparse(url).path)
    cap = cv2.VideoCapture(path)
    ok, frame = cap.read()
    cap.release()
    if not ok or frame is None:
        return None
    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    resized = cv2.resize(gray, (32, 32), interpolation=cv2.INTER_AREA)
    dct = cv2.dct(np.float32(resized))
    dct_low = dct[:8, :8]
    median = float(np.median(dct_low))
    bits = (dct_low > median).flatten().astype(np.uint8)
    return bytes(
        int("".join(str(b) for b in bits[i:i+8]), 2) for i in range(0, 64, 8)
    ).hex()


def compute_phash(photo: PhotoMeta) -> Optional[str]:
    if photo.phash:
        return photo.phash
    if not photo.download_url:
        return None
    try:
        if photo.is_video:
            if _CV2_AVAILABLE:
                photo.phash = _compute_phash_video_cv2(photo.download_url)
            # No fallback for remote videos — filename/datetime matching covers most cases
        else:
            data = _download_bytes(photo.download_url)
            if _CV2_AVAILABLE:
                photo.phash = _compute_phash_cv2(data)
            elif _PIL_AVAILABLE:
                photo.phash = _compute_phash_pil(data)
            else:
                photo.phash = hashlib.md5(data).hexdigest()
    except Exception as exc:
        log.warning("  Could not hash %s (%s): %s", photo.filename, photo.source, exc)
    return photo.phash


def _hamming(a: str, b: str) -> int:
    return bin(int(a, 16) ^ int(b, 16)).count("1")


# ── Quality comparison ────────────────────────────────────────────────────────

def _better_copy(left: PhotoMeta, right: PhotoMeta) -> tuple[str, str]:
    lmp, rmp = left.megapixels, right.megapixels
    ln, rn = left.source.capitalize(), right.source.capitalize()
    if lmp > rmp * 1.05:
        return left.source, f"{ln} higher res ({lmp:.1f} MP vs {rmp:.1f} MP)"
    if rmp > lmp * 1.05:
        return right.source, f"{rn} higher res ({rmp:.1f} MP vs {lmp:.1f} MP)"
    if left.file_size and right.file_size:
        if left.file_size > right.file_size * 1.1:
            return left.source, f"{ln} larger file (likely less compressed)"
        if right.file_size > left.file_size * 1.1:
            return right.source, f"{rn} larger file (likely less compressed)"
    return "tie", "Identical quality; keep either"


# ── Comparison engine ─────────────────────────────────────────────────────────

def compare_photos(
    left_photos: list[PhotoMeta],
    right_photos: list[PhotoMeta],
    mode: str = "all",
) -> list[DuplicatePair]:
    """
    mode: "filename" | "datetime" | "phash" | "all"
    all → runs stages in order; each stage skips already-matched photos.
    """
    duplicates: list[DuplicatePair] = []
    matched_l: set[str] = set()
    matched_r: set[str] = set()

    def _record(l: PhotoMeta, r: PhotoMeta, reason: str):
        matched_l.add(l.id)
        matched_r.add(r.id)
        keep, note = _better_copy(l, r)
        duplicates.append(DuplicatePair(l, r, reason, keep, note))

    if mode in ("filename", "all"):
        log.info("Stage 1/3: filename matching…")
        r_by_name: dict[str, list[PhotoMeta]] = {}
        for r in right_photos:
            r_by_name.setdefault(r.stem, []).append(r)
        for l in left_photos:
            for r in r_by_name.get(l.stem, []):
                if l.id not in matched_l and r.id not in matched_r:
                    _record(l, r, "filename")
                    break
        log.info("  Found %d filename matches.", sum(1 for d in duplicates if d.match_reason == "filename"))

    if mode in ("datetime", "all"):
        log.info("Stage 2/3: date/time matching…")
        unmatched_l = [p for p in left_photos  if p.id not in matched_l and p.taken_at]
        unmatched_r = [p for p in right_photos if p.id not in matched_r and p.taken_at]
        r_by_dt: dict[int, list[PhotoMeta]] = {}
        for r in unmatched_r:
            r_by_dt.setdefault(int(r.taken_at.timestamp()), []).append(r)  # type: ignore[union-attr]
        for l in unmatched_l:
            ts = int(l.taken_at.timestamp())  # type: ignore[union-attr]
            for delta in (0, 1, -1):
                for r in r_by_dt.get(ts + delta, []):
                    if l.id not in matched_l and r.id not in matched_r:
                        _record(l, r, "datetime")
                        break
        log.info("  Found %d date/time matches.", sum(1 for d in duplicates if d.match_reason == "datetime"))

    if mode in ("phash", "all"):
        unmatched_l = [p for p in left_photos  if p.id not in matched_l]
        unmatched_r = [p for p in right_photos if p.id not in matched_r]
        if unmatched_l and unmatched_r:
            log.info("Stage 3/3: perceptual hash matching (%d × %d)…", len(unmatched_l), len(unmatched_r))
            if not (_CV2_AVAILABLE or _PIL_AVAILABLE):
                log.warning("  OpenCV and Pillow not available; using MD5 (exact byte match only).")
            log.info("  Downloading & hashing %d left photos…", len(unmatched_l))
            for i, l in enumerate(unmatched_l, 1):
                compute_phash(l)
                if i % 20 == 0:
                    log.info("    %d/%d hashed", i, len(unmatched_l))
            log.info("  Downloading & hashing %d right photos…", len(unmatched_r))
            for i, r in enumerate(unmatched_r, 1):
                compute_phash(r)
                if i % 20 == 0:
                    log.info("    %d/%d hashed", i, len(unmatched_r))
            log.info("  Comparing hashes…")
            for l in unmatched_l:
                if not l.phash or l.id in matched_l:
                    continue
                for r in unmatched_r:
                    if not r.phash or r.id in matched_r:
                        continue
                    if _hamming(l.phash, r.phash) <= PHASH_THRESHOLD:
                        _record(l, r, "phash")
                        break
            log.info("  Found %d perceptual hash matches.", sum(1 for d in duplicates if d.match_reason == "phash"))
        else:
            log.info("Stage 3/3: no unmatched photos remain — skipping hash stage.")

    return duplicates
