# photo_dedup

## The problem

Years of mobile photos. Two cloud backups running in parallel.

It started reasonably: Google Photos on Android, automatic backup always on. Then OneDrive came along, already paying for Microsoft 365, might as well use it. Enable backup. Done.

For a while, both ran at the same time. Every photo backed up twice. Then a phone switch: the new one defaulted to OneDrive only. Then another switch back: Google again. Some periods only one was running, others both were, and it's now impossible to tell which.

The result: two libraries that are neither identical nor complementary. They overlap in unknown ways. Some photos exist only in Google, some only in OneDrive, many in both — sometimes the same file, sometimes the same moment with a different name, sometimes one higher-res than the other because one service re-encoded on upload.

Merging them manually into a single storage is not feasible. There are thousands of photos spanning years. Doing it by hand means either keeping everything (massive duplication) or risking deleting the only copy of something irreplaceable.

## What this does

Scans both libraries and finds duplicate pairs using a 3-stage pipeline, from fastest to most thorough:

| Stage | Method | Downloads needed |
| ----- | ------ | ---------------- |
| 1 | **Filename match** — same file stem across both libraries | No |
| 2 | **Date/time match** — same capture timestamp (±1 s) | No |
| 3 | **Perceptual hash** — pixel-level visual similarity | Yes |

Each stage only processes what the previous stage didn't match. For large libraries, stages 1 and 2 catch ~90% of duplicates without downloading a single image.

For each duplicate pair found, the tool recommends which copy to keep based on resolution and file size — so you delete the right one.

---

## Setup

### 1 — Install dependencies

```bash
python -m venv .venv
.venv\Scripts\activate       # Windows
source .venv/bin/activate    # macOS / Linux

pip install -r requirements.txt
```

### 2 — Google Photos credentials

1. Go to [Google Cloud Console](https://console.cloud.google.com/)
2. Create a project → enable the **Google Photos Library API**
3. Create an **OAuth 2.0 Desktop** client ID
4. Download `credentials.json` and place it at:

```
~/.photo_dedup/google_credentials.json
```

### 3 — OneDrive credentials

1. Go to [Azure Portal → App registrations](https://portal.azure.com/#view/Microsoft_AAD_RegisteredApps)
2. Register a new app → **Public client / native** redirect URI
3. Add API permissions: `Files.Read`, `Files.Read.All`
4. Copy the **Application (client) ID** and export it:

```bash
export ONEDRIVE_CLIENT_ID="your-client-id-here"
```

Tokens are cached at `~/.photo_dedup/` after first login — one browser prompt per service, ever.

---

## Usage

```bash
# Full scan: Google Photos vs OneDrive (default)
python main.py

# Reverse direction
python main.py --left onedrive --right google

# Only run specific stages
python main.py --mode filename
python main.py --mode datetime
python main.py --mode phash

# Export duplicate pairs to CSV for review
python main.py --export duplicates.csv

# Try it without credentials (synthetic demo data)
python main.py --demo
```

---

## Output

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

The `recommended_keep` column tells you which copy wins:

- **Higher megapixels** → that service wins (threshold: >5% difference)
- **Larger file size** → tiebreaker for same resolution (less compression)
- **Tie** → both copies equivalent; delete either

---

## CSV export columns

| Column | Description |
|--------|-------------|
| `match_reason` | `filename` / `datetime` / `phash` |
| `recommended_keep` | source name or `tie` |
| `quality_note` | human-readable explanation |
| `{source}_id` | service-native item ID |
| `{source}_filename` | original filename |
| `{source}_taken_at` | capture timestamp (UTC) |
| `{source}_mp` | megapixels |

Column prefixes reflect the actual source names (e.g. `google_id`, `onedrive_filename`).

---

## Extending

The source system is pluggable. Adding Dropbox, iCloud, or a local folder means implementing one class:

```python
# sources/dropbox.py
from sources.base import PhotoSource
from sources.registry import register
from models import PhotoMeta

@register("dropbox")
class DropboxSource(PhotoSource):
    @property
    def name(self) -> str:
        return "dropbox"

    def list_photos(self) -> list[PhotoMeta]:
        # fetch and return PhotoMeta list
        ...
```

Then add one import to `sources/__init__.py` and the new source appears automatically in the CLI.

---

## TODO

- [ ] **Filesystem source** — scan a local folder as a source or destination. Enables comparing a cloud library against a local disk, an external drive, or an already-merged archive. Same `PhotoSource` interface; reads EXIF for `taken_at`, computes pHash locally without any API.

- [ ] **Operate on duplicates** — move the winning copy to a single destination instead of just reporting. After dedup runs, the tool would download/copy the `recommended_keep` file to a target folder (local or cloud) and optionally delete the losing copy from its origin. Dry-run mode first; destructive actions behind an explicit `--execute` flag.

- [ ] **Better project name** — `photo_dedup` is descriptive but clinical. The tool is really about consolidating a fragmented photo history into one place.

- [ ] **Web UI** — a simple interface to review duplicates, override recommendations, and trigger actions. Could be a Flask app that reads the CSV export and shows side-by-side previews of each pair with buttons to keep either copy or mark as tie.

- [ ] **Fuzzy datetime matching** — allow a wider time window (e.g. ±5 s) to catch duplicates with slightly different timestamps. This would require more careful handling to avoid false positives, especially for burst photos or videos.

- [ ] **Video support** — currently only photos are supported. Extending to videos would involve handling different metadata (e.g. duration, codec) and potentially using a different hashing method for visual similarity.

- [ ] **Parallel processing** — for large libraries, the perceptual hash stage can be slow. Implementing multiprocessing or async downloads could speed this up significantly.

- [ ] **Cloud-to-cloud copying** — instead of just recommending which copy to keep, the tool could directly copy the winning file from one service to the other, creating a single unified library without manual downloads/uploads. This would require handling API differences and potential rate limits.