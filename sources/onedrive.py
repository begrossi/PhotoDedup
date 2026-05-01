import logging
import os
from pathlib import Path

from engine import _parse_dt
from models import PhotoMeta
from sources.base import PhotoSource
from sources.registry import register

log = logging.getLogger("photo_dedup")

_CONFIG_DIR = Path.home() / ".photo_dedup"
_TOKEN_FILE = _CONFIG_DIR / "onedrive_token.json"
_AUTHORITY  = "https://login.microsoftonline.com/common"
_SCOPES     = ["Files.Read", "Files.Read.All"]
_GRAPH      = "https://graph.microsoft.com/v1.0"
_IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".heic", ".heif", ".webp", ".gif", ".bmp", ".tiff", ".tif"}
_VIDEO_EXTS = {".mp4", ".mov", ".avi", ".mkv", ".m4v", ".3gp", ".wmv", ".flv", ".webm", ".mts", ".m2ts"}
_MEDIA_EXTS = _IMAGE_EXTS | _VIDEO_EXTS

try:
    import msal
    import requests as _requests
    _AVAILABLE = True
except ImportError:
    _AVAILABLE = False


@register("onedrive")
class OneDriveSource(PhotoSource):
    def __init__(self, client_id: str = ""):
        self._client_id = client_id or os.getenv("ONEDRIVE_CLIENT_ID", "")

    @property
    def name(self) -> str:
        return "onedrive"

    def list_photos(self) -> list[PhotoMeta]:
        token = self._auth()
        photos: list[PhotoMeta] = []
        headers = {"Authorization": f"Bearer {token}"}
        log.info("Fetching OneDrive photos…")

        def _walk(url: str):
            resp = _requests.get(url, headers=headers, timeout=30)
            resp.raise_for_status()
            data = resp.json()
            for item in data.get("value", []):
                if "folder" in item:
                    _walk(f"{_GRAPH}/me/drive/items/{item['id']}/children")
                elif "file" in item:
                    fname = item.get("name", "").lower()
                    if Path(fname).suffix in _MEDIA_EXTS:
                        fi  = item.get("fileSystemInfo", {})
                        img = item.get("image", {})
                        vid = item.get("video", {})
                        photos.append(PhotoMeta(
                            source=self.name,
                            id=item["id"],
                            filename=fname,
                            taken_at=_parse_dt(fi.get("createdDateTime") or fi.get("lastModifiedDateTime")),
                            width=img.get("width", 0) or vid.get("width", 0),
                            height=img.get("height", 0) or vid.get("height", 0),
                            file_size=item.get("size", 0),
                            download_url=item.get("@microsoft.graph.downloadUrl", ""),
                        ))
            next_link = data.get("@odata.nextLink")
            if next_link:
                _walk(next_link)

        _walk(f"{_GRAPH}/me/drive/root/children")
        log.info("OneDrive: %d total media files.", len(photos))
        return photos

    def _auth(self) -> str:
        if not _AVAILABLE:
            raise ImportError("Install: pip install msal requests")
        if not self._client_id:
            raise ValueError("Set ONEDRIVE_CLIENT_ID env var or pass client_id= to OneDriveSource.")
        _CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        cache = msal.SerializableTokenCache()
        if _TOKEN_FILE.exists():
            cache.deserialize(_TOKEN_FILE.read_text())
        app = msal.PublicClientApplication(self._client_id, authority=_AUTHORITY, token_cache=cache)
        accounts = app.get_accounts()
        result = app.acquire_token_silent(_SCOPES, account=accounts[0]) if accounts else None
        if not result:
            flow = app.initiate_device_flow(scopes=_SCOPES)
            print(flow["message"])
            result = app.acquire_token_by_device_flow(flow)
        if "access_token" not in result:
            raise RuntimeError(f"OneDrive auth failed: {result.get('error_description')}")
        _TOKEN_FILE.write_text(cache.serialize())
        return result["access_token"]
