# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Commands

```bash
# Activate venv (Windows)
.venv\Scripts\activate

# Run with demo data (no auth needed)
python photo_dedup.py --demo

# Run full pipeline
python photo_dedup.py

# Single stage only
python photo_dedup.py --mode filename|datetime|phash

# Export to CSV
python photo_dedup.py --export out.csv

# Skip one service
python photo_dedup.py --skip-google
python photo_dedup.py --skip-onedrive
```

## Auth Setup

**Google Photos** — place OAuth credentials at `~/.photo_dedup/google_credentials.json` (download from Google Cloud Console → APIs & Services → Credentials → OAuth 2.0 Desktop client).

**OneDrive** — set env var `ONEDRIVE_CLIENT_ID` to Azure app registration client ID (app must have `Files.Read`, `Files.Read.All` permissions, public client type).

Tokens cached at `~/.photo_dedup/` after first login.

## Architecture

Single-file script (`photo_dedup.py`). Two data classes:

- `PhotoMeta` — normalized photo record from either service; `phash` computed lazily on demand
- `DuplicatePair` — matched pair with `match_reason` and `recommended_keep`

**3-stage pipeline** in `compare_photos()`:
1. **Filename** — match on `Path.stem` (no download)
2. **Datetime** — 1-second bucket index, ±1s tolerance (no download)
3. **Perceptual hash** — downloads images, computes 64-bit pHash; only runs on unmatched photos from stages 1–2

Each stage skips already-matched IDs via `matched_g` / `matched_o` sets. Stage 3 is O(n×m) on the unmatched remainder.

**Hash backends** (graceful degradation):
- `opencv` → DCT-based pHash (preferred, in requirements.txt)
- `Pillow` → average hash (fallback)
- `hashlib.md5` → exact byte match only (last resort)

`PHASH_THRESHOLD = 10` (Hamming distance) controls perceptual similarity tolerance.

**Quality scoring** in `_better_copy()`: megapixels first (>5% difference wins), file size as tiebreaker (>10%).
