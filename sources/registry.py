from __future__ import annotations
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from sources.base import PhotoSource

_REGISTRY: dict[str, type["PhotoSource"]] = {}


def register(name: str):
    """Decorator: @register("google") on a PhotoSource subclass."""
    def decorator(cls):
        _REGISTRY[name] = cls
        return cls
    return decorator


def get(name: str, **kwargs) -> "PhotoSource":
    cls = _REGISTRY.get(name)
    if not cls:
        raise ValueError(f"Unknown source '{name}'. Available: {available()}")
    # Drop None values so optional constructor args keep their defaults
    return cls(**{k: v for k, v in kwargs.items() if v is not None})


def available() -> list[str]:
    return sorted(_REGISTRY)
