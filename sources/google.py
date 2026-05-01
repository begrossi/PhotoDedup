import logging
from pathlib import Path

from engine import _parse_dt
from models import PhotoMeta
from sources.base import PhotoSource
from sources.registry import register

log = logging.getLogger("photo_dedup")

_CONFIG_DIR = Path.home() / ".photo_dedup"
_TOKEN_FILE = _CONFIG_DIR / "google_token.json"
_CREDS_FILE = _CONFIG_DIR / "google_credentials.json"
_SCOPES = ["https://www.googleapis.com/auth/photoslibrary.readonly"]

try:
    from google.oauth2.credentials import Credentials
    from google_auth_oauthlib.flow import InstalledAppFlow
    from google.auth.transport.requests import Request
    import googleapiclient.discovery
    _AVAILABLE = True
except ImportError:
    _AVAILABLE = False


@register("google")
class GooglePhotosSource(PhotoSource):
    @property
    def name(self) -> str:
        return "google"

    def list_photos(self) -> list[PhotoMeta]:
        service = self._auth()
        photos: list[PhotoMeta] = []
        page_token = None
        log.info("Fetching Google Photos library…")

        while True:
            body: dict = {"pageSize": 100}
            if page_token:
                body["pageToken"] = page_token
            resp = service.mediaItems().list(**body).execute()  # type: ignore[attr-defined]
            for item in resp.get("mediaItems", []):
                meta = item.get("mediaMetadata", {})
                is_video = "video" in meta
                photos.append(PhotoMeta(
                    source=self.name,
                    id=item["id"],
                    filename=item.get("filename", "").lower(),
                    taken_at=_parse_dt(meta.get("creationTime")),
                    width=int(meta.get("width", 0)),
                    height=int(meta.get("height", 0)),
                    download_url=item.get("baseUrl", "") + ("=dv" if is_video else "=d"),
                ))
            log.info("  Google Photos: %d items so far…", len(photos))
            page_token = resp.get("nextPageToken")
            if not page_token:
                break

        log.info("Google Photos: %d total items.", len(photos))
        return photos

    def _auth(self):
        if not _AVAILABLE:
            raise ImportError(
                "Install: pip install google-auth google-auth-oauthlib "
                "google-auth-httplib2 google-api-python-client"
            )
        _CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        creds = None
        if _TOKEN_FILE.exists():
            creds = Credentials.from_authorized_user_file(str(_TOKEN_FILE), _SCOPES)
        if not creds or not creds.valid:
            if creds and creds.expired and creds.refresh_token:
                creds.refresh(Request())
            else:
                if not _CREDS_FILE.exists():
                    raise FileNotFoundError(
                        f"Google OAuth credentials not found at {_CREDS_FILE}\n"
                        "Download from Google Cloud Console → APIs & Services → Credentials."
                    )
                flow = InstalledAppFlow.from_client_secrets_file(str(_CREDS_FILE), _SCOPES)
                creds = flow.run_local_server(port=0)
            _TOKEN_FILE.write_text(creds.to_json())
        return googleapiclient.discovery.build(
            "photoslibrary", "v1",
            credentials=creds,
            static_discovery=False,
        )
