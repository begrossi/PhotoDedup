from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Optional

_IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".heic", ".heif", ".webp", ".gif", ".bmp", ".tiff", ".tif"}
_VIDEO_EXTS = {".mp4", ".mov", ".avi", ".mkv", ".m4v", ".3gp", ".wmv", ".flv", ".webm", ".mts", ".m2ts"}
_MEDIA_EXTS = _IMAGE_EXTS | _VIDEO_EXTS


@dataclass
class PhotoMeta:
    source: str                   # arbitrary label, e.g. "google" | "onedrive"
    id: str
    filename: str                 # basename, lowercase-normalised
    taken_at: Optional[datetime]  # UTC
    width: int = 0
    height: int = 0
    file_size: int = 0
    download_url: str = ""
    phash: Optional[str] = None   # 64-bit hex, computed lazily

    @property
    def megapixels(self) -> float:
        return (self.width * self.height) / 1_000_000 if self.width else 0.0

    @property
    def stem(self) -> str:
        return Path(self.filename).stem

    @property
    def ext(self) -> str:
        return Path(self.filename).suffix.lower()

    @property
    def is_video(self) -> bool:
        return self.ext in _VIDEO_EXTS


@dataclass
class DuplicatePair:
    left: PhotoMeta
    right: PhotoMeta
    match_reason: str             # "filename" | "datetime" | "phash"
    recommended_keep: str         # left.source | right.source | "tie"
    quality_note: str = ""

    def to_row(self) -> dict:
        la, ra = self.left.source, self.right.source
        return {
            "match_reason":      self.match_reason,
            "recommended_keep":  self.recommended_keep,
            "quality_note":      self.quality_note,
            f"{la}_id":          self.left.id,
            f"{la}_filename":    self.left.filename,
            f"{la}_taken_at":    self.left.taken_at,
            f"{la}_mp":          f"{self.left.megapixels:.1f}",
            f"{ra}_id":          self.right.id,
            f"{ra}_filename":    self.right.filename,
            f"{ra}_taken_at":    self.right.taken_at,
            f"{ra}_mp":          f"{self.right.megapixels:.1f}",
        }
