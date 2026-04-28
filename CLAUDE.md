# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Commands

```bash
# Activate venv (Windows)
.venv\Scripts\activate

# Run with demo data (no auth needed)
python main.py --demo

# Run full pipeline (google vs onedrive by default)
python main.py

# Specify sources explicitly
python main.py --left google --right onedrive
python main.py --left onedrive --right google

# Single stage only
python main.py --mode filename|datetime|phash

# Export to CSV
python main.py --export out.csv

# Tests
pytest test_photo_dedup.py -v
```

## Auth Setup

**Google Photos** — place OAuth credentials at `~/.photo_dedup/google_credentials.json` (download from Google Cloud Console → APIs & Services → Credentials → OAuth 2.0 Desktop client).

**OneDrive** — set env var `ONEDRIVE_CLIENT_ID` to Azure app registration client ID (app must have `Files.Read`, `Files.Read.All` permissions, public client type).

Tokens cached at `~/.photo_dedup/` after first login.

## Architecture

```text
models.py       — PhotoMeta, DuplicatePair
engine.py       — _parse_dt, hashing, _hamming, _better_copy, compare_photos
report.py       — print_report, export_csv
sources/
  base.py       — PhotoSource ABC (name + list_photos)
  registry.py   — @register decorator, get(name), available()
  google.py     — GooglePhotosSource  (@register("google"))
  onedrive.py   — OneDriveSource     (@register("onedrive"))
cli.py          — _cli, _demo_data
main.py         — entry point
```

**Adding a new source**: subclass `PhotoSource`, decorate with `@register("name")`, add one import line to `sources/__init__.py`. CLI picks it up automatically.

**Data model**: `PhotoMeta.source` is a free-form string label (e.g. `"google"`). `DuplicatePair` holds `left`/`right` photos; `recommended_keep` returns the winning `source` string or `"tie"`. `to_row()` uses the source names as column prefixes in CSV output.

**3-stage pipeline** in `compare_photos()`:
1. **Filename** — match on `Path.stem` (no download)
2. **Datetime** — 1-second bucket index, ±1s tolerance (no download)
3. **Perceptual hash** — downloads images, computes 64-bit pHash; only runs on unmatched photos from stages 1–2

Each stage skips already-matched IDs. Stage 3 is O(n×m) on the unmatched remainder.

**Hash backends** (graceful degradation):

- `opencv` → DCT pHash
- `Pillow` → average hash
- `hashlib.md5` → exact bytes only

`PHASH_THRESHOLD = 10` (Hamming distance) in `engine.py` controls perceptual similarity tolerance.
