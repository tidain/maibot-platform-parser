"""Define the capabilities shared by media downloaders."""

from abc import ABC, abstractmethod

from ..models import MediaSource


class BaseDownloader(ABC):
    """Build media sources and release any resources owned by the downloader."""

    @abstractmethod
    def download(self, url: str) -> MediaSource:
        """Create a media source that loads on demand.

        Args:
            url: Media URL or page supported by the downloader.

        Returns:
            A source that resolves to the downloaded file.
        """

    async def close(self) -> None:
        """Release resources when the downloader is unloaded."""
