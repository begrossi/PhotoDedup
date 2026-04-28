# 📸 photo_dedup — Google Photos ↔ OneDrive Duplicate Finder

Finds duplicate photos across **Google Photos** and **Microsoft OneDrive** using
a fast 3-stage pipeline, then tells you which copy has the best quality.

---

## How it works

| Stage | Method | Speed | Downloads required |
|-------|--------|-------|--------------------|
| 1 | **Filename match** — same file stem? | ⚡ Instant | No |
| 2 | **Date/time match** — same capture timestamp (±1 s)? | 🚀 Fast | No |
| 3 | **Perceptual hash** — visually identical pixels? | 🐢 Slow | Yes (thumbnails) |

Each stage only processes photos not already matched by earlier stages.
For large libraries the first two stages catch ~90 % of duplicates for free.

---

## Setup

### 1 — Install dependencies

```bash
pip install -r requirements.txt
```

### 2 — Google Photos credentials

1. Go to [Google Cloud Console](https://console.cloud.google.com/)
2. Create a project → Enable **Google Photos Library API**
3. Create an **OAuth 2.0 Desktop** client ID
4. Download `credentials.json` and save it to:

```
~/.photo_dedup/google_credentials.json
```

### 3 — OneDrive / Azure credentials

1. Go to [Azure Portal → App registrations](https://portal.azure.com/#view/Microsoft_AAD_RegisteredApps)
2. Register a new app → select **Public client / native** as redirect URI
3. Add API permissions: `Files.Read`, `Files.Read.All`
4. Copy the **Application (client) ID** and export it:

```bash
export ONEDRIVE_CLIENT_ID="your-client-id-here"
```

---

## Usage

```bash
# Run everything (recommended)
python photo_dedup.py

# Use a specific stage only
python photo_dedup.py --mode filename
python photo_dedup.py --mode datetime
python photo_dedup.py --mode phash

# Export results to CSV
python photo_dedup.py --export duplicates.csv

# Demo mode — no auth required (synthetic data)
python photo_dedup.py --demo

# Skip one service
python photo_dedup.py --skip-onedrive
python photo_dedup.py --skip-google
```

---

## Output example

```
────────────────────────────────────────────────────────────────────────
  📸  Found 3 duplicate pair(s)
────────────────────────────────────────────────────────────────────────

  ── Matched by FILENAME (1) ──
  [G✓] vacation_beach.jpg
       Google    : 9.2 MP  taken 2024-07-15 10:30:00+00:00
       OneDrive  : 5.2 MP  taken 2024-07-15 10:30:00+00:00
       → Google higher res (9.2 MP vs 5.2 MP)

  ── Matched by DATETIME (1) ──
  [≈]  birthday_cake.heic
       Google    : 9.2 MP  taken 2024-03-20 18:00:00+00:00
       OneDrive  : 9.2 MP  taken 2024-03-20 18:00:01+00:00
       → Identical quality; keep either

  ── Matched by PHASH (1) ──
  [O✓] mountain_sunset.jpg / sunset_copy.jpg
       Google    : 24.0 MP  taken 2023-09-05 19:45:00+00:00
       OneDrive  : 24.0 MP  taken 2023-09-05 19:45:10+00:00
       → Identical quality; keep either
```

---

## Quality comparison logic

When a duplicate is found, the tool recommends which copy to keep:

- **Higher megapixels** → that copy wins (>5 % difference)
- **Larger file size** → that copy wins as a tiebreaker (less compressed)
- **Tie** → both copies are equivalent

---

## Token storage

Auth tokens are cached at `~/.photo_dedup/` so you only need to log in once.

---

## CSV columns

| Column | Description |
|--------|-------------|
| `match_reason` | `filename` / `datetime` / `phash` |
| `recommended_keep` | `google` / `onedrive` / `tie` |
| `quality_note` | Human-readable quality comparison |
| `google_id` | Google Photos media item ID |
| `google_filename` | Original filename |
| `google_taken_at` | Capture timestamp (UTC) |
| `google_mp` | Megapixels |
| `onedrive_id` | OneDrive drive item ID |
| … | (same fields mirrored for OneDrive) |
