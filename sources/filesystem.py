import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from models import PhotoMeta, _VIDEO_EXTS, _MEDIA_EXTS
from sources.base import PhotoSource
from sources.registry import register

log = logging.getLogger("photo_dedup")

# EXIF tag IDs
_EXIF_DATETIME_ORIGINAL = 36867
_EXIF_DATETIME_DIGITIZED = 36868
_EXIF_DATETIME = 306

try:
    from PIL import Image
    _PIL_AVAILABLE = True
except ImportError:
    _PIL_AVAILABLE = False

try:
    import cv2 as _cv2
    _CV2_AVAILABLE = True
except ImportError:
    _CV2_AVAILABLE = False


@register("filesystem")
class FilesystemSource(PhotoSource):
    def __init__(self, path: str = ""):
        if not path:
            raise ValueError(
                "FilesystemSource requires a directory path. "
                "Pass --left-path or --right-path on the CLI."
            )
        self._root = Path(path).expanduser().resolve()
        if not self._root.is_dir():
            raise NotADirectoryError(f"Not a directory: {self._root}")

    @property
    def name(self) -> str:
        # Use folder name as source label so reports/CSV are descriptive
        return self._root.name.lower() or "filesystem"

    def list_photos(self) -> list[PhotoMeta]:
        photos: list[PhotoMeta] = []
        log.info("Scanning filesystem: %s", self._root)

        for filepath in sorted(self._root.rglob("*")):
            ext = filepath.suffix.lower()
            if ext not in _MEDIA_EXTS:
                continue

            if ext in _VIDEO_EXTS:
                width, height = self._read_video_meta(filepath)
                taken_at = self._mtime(filepath)
            else:
                width, height, taken_at = self._read_image_meta(filepath)
                if taken_at is None:
                    taken_at = self._mtime(filepath)

            photos.append(PhotoMeta(
                source=self.name,
                id=str(filepath),
                filename=filepath.name.lower(),
                taken_at=taken_at,
                width=width,
                height=height,
                file_size=filepath.stat().st_size,
                download_url=filepath.as_uri(),  # file:// URI, works with urllib
            ))

        log.info("Filesystem (%s): %d media files.", self._root, len(photos))
        return photos

    def _read_video_meta(self, path: Path) -> tuple[int, int]:
        """Return (width, height) for a video file using cv2; (0, 0) on failure."""
        if not _CV2_AVAILABLE:
            return 0, 0
        try:
            cap = _cv2.VideoCapture(str(path))
            w = int(cap.get(_cv2.CAP_PROP_FRAME_WIDTH))
            h = int(cap.get(_cv2.CAP_PROP_FRAME_HEIGHT))
            cap.release()
            return w, h
        except Exception:
            return 0, 0

    def _read_image_meta(self, path: Path) -> tuple[int, int, Optional[datetime]]:
        """Return (width, height, taken_at). All fields 0/None on failure."""
        if not _PIL_AVAILABLE:
            return 0, 0, None
        try:
            with Image.open(path) as img:
                width, height = img.size
                taken_at = self._exif_dt(img)
            return width, height, taken_at
        except Exception:
            return 0, 0, None

    def _exif_dt(self, img) -> Optional[datetime]:
        try:
            exif = img._getexif()
            if not exif:
                return None
            for tag_id in (_EXIF_DATETIME_ORIGINAL, _EXIF_DATETIME_DIGITIZED, _EXIF_DATETIME):
                raw = exif.get(tag_id)
                if raw:
                    return datetime.strptime(raw, "%Y:%m:%d %H:%M:%S").replace(tzinfo=timezone.utc)
        except Exception:
            pass
        return None

    @staticmethod
    def _mtime(path: Path) -> datetime:
        return datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc)
