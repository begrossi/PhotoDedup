"""Unit tests — run with: pytest test_photo_dedup.py -v"""

import csv
import io
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch, MagicMock

import pytest

from models import PhotoMeta, DuplicatePair
from engine import _parse_dt, _hamming, _better_copy, compare_photos
from report import export_csv, print_report
from cli import _demo_data
from sources.filesystem import FilesystemSource


# ── Helpers ──────────────────────────────────────────────────────────────────

def _utc(s: str) -> datetime:
    return datetime.fromisoformat(s).replace(tzinfo=timezone.utc)

def _photo(source, id_, filename, taken_at_iso=None, width=0, height=0, file_size=0, phash=None):
    taken_at = _utc(taken_at_iso) if taken_at_iso else None
    return PhotoMeta(source, id_, filename, taken_at, width, height, file_size, phash=phash)


# ── PhotoMeta properties ──────────────────────────────────────────────────────

class TestPhotoMetaProperties:
    def test_megapixels(self):
        p = _photo("google", "g1", "a.jpg", width=4000, height=3000)
        assert p.megapixels == pytest.approx(12.0)

    def test_megapixels_zero_when_no_width(self):
        p = _photo("google", "g1", "a.jpg")
        assert p.megapixels == 0.0

    def test_stem(self):
        p = _photo("google", "g1", "vacation_beach.jpg")
        assert p.stem == "vacation_beach"

    def test_stem_no_ext(self):
        p = _photo("google", "g1", "noext")
        assert p.stem == "noext"

    def test_ext(self):
        p = _photo("google", "g1", "photo.HEIC")
        assert p.ext == ".heic"

    def test_ext_missing(self):
        p = _photo("google", "g1", "noext")
        assert p.ext == ""

    def test_is_video_true(self):
        for ext in (".mp4", ".mov", ".avi", ".mkv", ".m4v"):
            p = _photo("google", "g1", f"clip{ext}")
            assert p.is_video, ext

    def test_is_video_false_for_images(self):
        for ext in (".jpg", ".png", ".heic"):
            p = _photo("google", "g1", f"photo{ext}")
            assert not p.is_video, ext


# ── _parse_dt ─────────────────────────────────────────────────────────────────

class TestParseDt:
    def test_basic_utc(self):
        dt = _parse_dt("2024-07-15T10:30:00Z")
        assert dt == _utc("2024-07-15T10:30:00")

    def test_with_microseconds(self):
        dt = _parse_dt("2024-07-15T10:30:00.123456Z")
        assert dt.tzinfo == timezone.utc
        assert dt.microsecond == 123456

    def test_with_offset(self):
        dt = _parse_dt("2024-07-15T10:30:00+03:00")
        assert dt.tzinfo == timezone.utc
        assert dt.hour == 7  # normalized to UTC

    def test_none_input(self):
        assert _parse_dt(None) is None

    def test_empty_string(self):
        assert _parse_dt("") is None

    def test_garbage_string(self):
        assert _parse_dt("not-a-date") is None


# ── _hamming ──────────────────────────────────────────────────────────────────

class TestHamming:
    def test_identical(self):
        assert _hamming("ff00ff00ff00ff00", "ff00ff00ff00ff00") == 0

    def test_one_bit_diff(self):
        # last hex digit: 0x0 vs 0x1 → 1 bit different
        assert _hamming("ff00ff00ff00ff00", "ff00ff00ff00ff01") == 1

    def test_all_bits_flipped(self):
        assert _hamming("ffffffffffffffff", "0000000000000000") == 64

    def test_symmetry(self):
        a, b = "a1b2c3d4e5f60718", "a1b2c3d4e5f60719"
        assert _hamming(a, b) == _hamming(b, a)


# ── _better_copy ──────────────────────────────────────────────────────────────

class TestBetterCopy:
    def test_google_higher_res(self):
        g = _photo("google",   "g1", "a.jpg", width=4000, height=3000)  # 12 MP
        o = _photo("onedrive", "o1", "a.jpg", width=3000, height=2000)  # 6 MP
        keep, note = _better_copy(g, o)
        assert keep == "google"
        assert "Google" in note

    def test_onedrive_higher_res(self):
        g = _photo("google",   "g1", "a.jpg", width=2000, height=1500)  # 3 MP
        o = _photo("onedrive", "o1", "a.jpg", width=4000, height=3000)  # 12 MP
        keep, note = _better_copy(g, o)
        assert keep == "onedrive"

    def test_tie_when_similar_res(self):
        g = _photo("google",   "g1", "a.jpg", width=4000, height=3000)  # 12 MP
        o = _photo("onedrive", "o1", "a.jpg", width=4001, height=3000)  # ~12 MP
        keep, _ = _better_copy(g, o)
        assert keep == "tie"

    def test_file_size_tiebreaker_google(self):
        g = _photo("google",   "g1", "a.jpg", width=100, height=100, file_size=5_000_000)
        o = _photo("onedrive", "o1", "a.jpg", width=100, height=100, file_size=3_000_000)
        keep, note = _better_copy(g, o)
        assert keep == "google"
        assert "larger file" in note

    def test_file_size_tiebreaker_onedrive(self):
        g = _photo("google",   "g1", "a.jpg", width=100, height=100, file_size=2_000_000)
        o = _photo("onedrive", "o1", "a.jpg", width=100, height=100, file_size=5_000_000)
        keep, _ = _better_copy(g, o)
        assert keep == "onedrive"

    def test_tie_when_file_size_unknown(self):
        g = _photo("google",   "g1", "a.jpg", width=100, height=100, file_size=0)
        o = _photo("onedrive", "o1", "a.jpg", width=100, height=100, file_size=0)
        keep, _ = _better_copy(g, o)
        assert keep == "tie"


# ── compare_photos ────────────────────────────────────────────────────────────

class TestComparePhotos:
    def _make_pair(self, g_name, o_name, g_dt=None, o_dt=None, g_phash=None, o_phash=None):
        g = _photo("google",   "g1", g_name, g_dt, phash=g_phash)
        o = _photo("onedrive", "o1", o_name, o_dt, phash=o_phash)
        return [g], [o]

    # Stage 1 — filename
    def test_filename_match(self):
        gp, op = self._make_pair("beach.jpg", "beach.jpg")
        dupes = compare_photos(gp, op, mode="filename")
        assert len(dupes) == 1
        assert dupes[0].match_reason == "filename"

    def test_filename_no_match_different_stem(self):
        gp, op = self._make_pair("beach.jpg", "sunset.jpg")
        assert compare_photos(gp, op, mode="filename") == []

    def test_filename_match_ignores_extension(self):
        # stem matches: "photo" == "photo"
        gp, op = self._make_pair("photo.jpg", "photo.heic")
        dupes = compare_photos(gp, op, mode="filename")
        assert len(dupes) == 1

    # Stage 2 — datetime
    def test_datetime_exact_match(self):
        dt = "2024-01-10T09:15:00"
        gp, op = self._make_pair("a.jpg", "b.jpg", dt, dt)
        dupes = compare_photos(gp, op, mode="datetime")
        assert len(dupes) == 1
        assert dupes[0].match_reason == "datetime"

    def test_datetime_match_within_1s(self):
        gp, op = self._make_pair("a.jpg", "b.jpg", "2024-01-10T09:15:00", "2024-01-10T09:15:01")
        dupes = compare_photos(gp, op, mode="datetime")
        assert len(dupes) == 1

    def test_datetime_no_match_beyond_1s(self):
        gp, op = self._make_pair("a.jpg", "b.jpg", "2024-01-10T09:15:00", "2024-01-10T09:15:05")
        assert compare_photos(gp, op, mode="datetime") == []

    def test_datetime_skips_photos_without_taken_at(self):
        gp, op = self._make_pair("a.jpg", "b.jpg")  # no dates
        assert compare_photos(gp, op, mode="datetime") == []

    # Stage 3 — phash
    def test_phash_match_within_threshold(self):
        # Hamming distance 1 → match
        gp, op = self._make_pair("a.jpg", "b.jpg",
                                 g_phash="a1b2c3d4e5f60718",
                                 o_phash="a1b2c3d4e5f60719")
        dupes = compare_photos(gp, op, mode="phash")
        assert len(dupes) == 1
        assert dupes[0].match_reason == "phash"

    def test_phash_no_match_above_threshold(self):
        # completely different hashes → distance >> 10
        gp, op = self._make_pair("a.jpg", "b.jpg",
                                 g_phash="0000000000000000",
                                 o_phash="ffffffffffffffff")
        assert compare_photos(gp, op, mode="phash") == []

    def test_phash_skips_photos_without_hash_and_no_url(self):
        gp, op = self._make_pair("a.jpg", "b.jpg")  # no phash, no url
        assert compare_photos(gp, op, mode="phash") == []

    # Pipeline — all stages, no double-counting
    def test_all_mode_no_double_match(self):
        dt = "2024-01-10T09:15:00"
        # same filename AND same datetime — should only appear once
        gp, op = self._make_pair("beach.jpg", "beach.jpg", dt, dt)
        dupes = compare_photos(gp, op, mode="all")
        assert len(dupes) == 1
        assert dupes[0].match_reason == "filename"  # filename runs first

    def test_all_mode_demo_data(self):
        gp, op = _demo_data()
        dupes = compare_photos(gp, op, mode="all")
        assert len(dupes) == 4  # g1↔o1 (name), g2↔o2 (dt), g3↔o3 (phash), g4↔o4 (name)
        reasons = {d.match_reason for d in dupes}
        assert reasons == {"filename", "datetime", "phash"}


# ── export_csv ────────────────────────────────────────────────────────────────

class TestExportCsv:
    def test_writes_header_and_rows(self, tmp_path):
        g = _photo("google",   "g1", "a.jpg", "2024-01-01T00:00:00", 100, 100)
        o = _photo("onedrive", "o1", "b.jpg", "2024-01-01T00:00:00", 100, 100)
        pair = DuplicatePair(g, o, "filename", "tie", "Identical quality; keep either")
        out = str(tmp_path / "out.csv")
        export_csv([pair], out)
        with open(out, newline="", encoding="utf-8") as f:
            rows = list(csv.DictReader(f))
        assert len(rows) == 1
        assert rows[0]["match_reason"] == "filename"
        assert rows[0]["recommended_keep"] == "tie"

    def test_no_output_when_empty(self, tmp_path):
        out = str(tmp_path / "out.csv")
        export_csv([], out)
        assert not (tmp_path / "out.csv").exists()


# ── FilesystemSource ──────────────────────────────────────────────────────────

class TestFilesystemSource:
    def test_requires_path(self):
        with pytest.raises(ValueError, match="path"):
            FilesystemSource()

    def test_rejects_nonexistent_dir(self, tmp_path):
        with pytest.raises(NotADirectoryError):
            FilesystemSource(path=str(tmp_path / "nonexistent"))

    def test_rejects_file_path(self, tmp_path):
        f = tmp_path / "file.txt"
        f.write_text("x")
        with pytest.raises(NotADirectoryError):
            FilesystemSource(path=str(f))

    def test_name_is_folder_name(self, tmp_path):
        src = FilesystemSource(path=str(tmp_path))
        assert src.name == tmp_path.name.lower()

    def test_lists_image_and_video_files(self, tmp_path):
        (tmp_path / "photo.jpg").write_bytes(b"fake")
        (tmp_path / "doc.pdf").write_bytes(b"fake")
        (tmp_path / "clip.mp4").write_bytes(b"fake")
        src = FilesystemSource(path=str(tmp_path))
        photos = src.list_photos()
        assert len(photos) == 2
        names = {p.filename for p in photos}
        assert names == {"photo.jpg", "clip.mp4"}

    def test_recurses_subdirectories(self, tmp_path):
        sub = tmp_path / "2024"
        sub.mkdir()
        (sub / "beach.jpg").write_bytes(b"fake")
        (tmp_path / "sunset.png").write_bytes(b"fake")
        src = FilesystemSource(path=str(tmp_path))
        assert len(src.list_photos()) == 2

    def test_photo_fields(self, tmp_path):
        img_path = tmp_path / "shot.jpg"
        img_path.write_bytes(b"fake")
        src = FilesystemSource(path=str(tmp_path))
        photos = src.list_photos()
        p = photos[0]
        assert p.source == tmp_path.name.lower()
        assert p.id == str(img_path)
        assert p.filename == "shot.jpg"
        assert p.file_size == len(b"fake")
        assert p.download_url == img_path.as_uri()
        assert p.taken_at is not None  # falls back to mtime

    def test_mtime_fallback_when_no_exif(self, tmp_path):
        (tmp_path / "noexif.jpg").write_bytes(b"not a real jpeg")
        src = FilesystemSource(path=str(tmp_path))
        photos = src.list_photos()
        assert photos[0].taken_at is not None

    def test_all_image_extensions_recognized(self, tmp_path):
        exts = [".jpg", ".jpeg", ".png", ".gif", ".bmp", ".tiff", ".tif", ".webp", ".heic", ".heif"]
        for ext in exts:
            (tmp_path / f"img{ext}").write_bytes(b"x")
        src = FilesystemSource(path=str(tmp_path))
        assert len(src.list_photos()) == len(exts)

    def test_all_video_extensions_recognized(self, tmp_path):
        exts = [".mp4", ".mov", ".avi", ".mkv", ".m4v", ".3gp", ".wmv", ".flv", ".webm", ".mts", ".m2ts"]
        for ext in exts:
            (tmp_path / f"vid{ext}").write_bytes(b"x")
        src = FilesystemSource(path=str(tmp_path))
        photos = src.list_photos()
        assert len(photos) == len(exts)
        assert all(p.is_video for p in photos)

    def test_video_fields(self, tmp_path):
        vid_path = tmp_path / "clip.mp4"
        vid_path.write_bytes(b"fake")
        src = FilesystemSource(path=str(tmp_path))
        photos = src.list_photos()
        p = photos[0]
        assert p.filename == "clip.mp4"
        assert p.is_video
        assert p.taken_at is not None  # falls back to mtime
        assert p.download_url == vid_path.as_uri()

    def test_integrates_with_compare_photos(self, tmp_path):
        (tmp_path / "beach.jpg").write_bytes(b"x")
        fs_photos = FilesystemSource(path=str(tmp_path)).list_photos()
        cloud_photos = [_photo("google", "g1", "beach.jpg", "2024-07-15T10:30:00")]
        dupes = compare_photos(fs_photos, cloud_photos, mode="filename")
        assert len(dupes) == 1
        assert dupes[0].match_reason == "filename"


# ── print_report ─────────────────────────────────────────────────────────────

class TestPrintReport:
    def test_no_duplicates_message(self, capsys):
        print_report([])
        assert "No duplicates" in capsys.readouterr().out

    def test_summary_line(self, capsys):
        g = _photo("google",   "g1", "a.jpg", "2024-01-01T00:00:00", 100, 100)
        o = _photo("onedrive", "o1", "a.jpg", "2024-01-01T00:00:00", 100, 100)
        pair = DuplicatePair(g, o, "filename", "tie", "Identical quality; keep either")
        print_report([pair])
        out = capsys.readouterr().out
        assert "1 duplicate pair" in out
