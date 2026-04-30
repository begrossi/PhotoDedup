# Import each source module to trigger @register decorators.
# To add a new source, create sources/<name>.py and import it here.
from . import filesystem, google, onedrive  # noqa: F401
from .registry import available, get

__all__ = ["get", "available"]
