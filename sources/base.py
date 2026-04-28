from abc import ABC, abstractmethod

from models import PhotoMeta


class PhotoSource(ABC):
    @property
    @abstractmethod
    def name(self) -> str: ...

    @abstractmethod
    def list_photos(self) -> list[PhotoMeta]: ...
