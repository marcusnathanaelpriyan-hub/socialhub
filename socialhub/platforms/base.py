"""Shared adapter interface, HTTP error handling and media loading."""
import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import requests

MAX_MEDIA_BYTES = 10_000_000


class PlatformError(Exception):
    """The platform definitely did not accept the request."""

    def __init__(self, message, retryable=False, retry_after=None):
        super().__init__(message)
        self.retryable = retryable
        self.retry_after = retry_after


class UncertainError(Exception):
    """The request may have gone through. Never retried automatically: that could double-post."""


@dataclass
class Published:
    remote_id: str
    url: str = None


@dataclass
class Metrics:
    likes: int = 0
    comments: int = 0
    shares: int = 0
    views: int = None


@dataclass
class Interaction:
    remote_id: str
    author: str
    text: str
    meta: dict = field(default_factory=dict)


@dataclass
class PastPost:
    """A post that already exists on the account, with its current numbers."""
    remote_id: str
    text: str
    sent_at: float
    metrics: Metrics
    url: str = None


def epoch(value):
    """Parse API times such as 2026-12-22T10:00:00.000Z or 2026-12-22T10:00:00+0000."""
    value = re.sub(r"\.\d+", "", value).replace("Z", "+00:00")
    return datetime.fromisoformat(re.sub(r"([+-]\d\d)(\d\d)$", r"\1:\2", value)).timestamp()


class Platform:
    name = ""
    max_length = 500
    needs_media = False
    required_env = ()
    supports_interactions = True
    supports_metrics = True

    def __init__(self):
        self.http = requests.Session()

    # --- what each adapter implements -------------------------------------
    def check(self):
        """Read-only credential test. Returns the account name."""
        raise NotImplementedError

    def publish(self, text, media=None, alt_text=None, key=None):
        raise NotImplementedError

    def metrics(self, remote_ids):
        """Return {remote_id: Metrics}."""
        return {}

    def history(self, since, limit=200):
        """Return [PastPost] for the account's own posts since a UTC timestamp, newest first."""
        raise PlatformError(f"{self.name}: existing posts cannot be read here")

    def interactions(self, cursor, post_ids):
        """Return ([Interaction], new_cursor)."""
        return [], cursor

    def reply(self, interaction, text, key=None):
        raise PlatformError(f"{self.name} does not support replies here")

    # --- shared helpers ---------------------------------------------------
    def length(self, text):
        return len(text)

    def validate(self, text, media=None):
        if not text.strip():
            raise ValueError("Post text is empty")
        size = self.length(text)
        if size > self.max_length:
            raise ValueError(f"{self.name}: text is {size} characters, the limit is {self.max_length}")
        if self.needs_media and not media:
            raise ValueError(f"{self.name}: a post needs an image")

    def request(self, method, url, publishes=False, **kwargs):
        """HTTP call. Set publishes=True on the single call that makes content public.

        Messages never contain the URL or headers, so tokens cannot reach logs.
        """
        kwargs.setdefault("timeout", 30)
        try:
            response = self.http.request(method, url, **kwargs)
        except requests.ConnectTimeout:
            raise PlatformError(f"{self.name}: could not connect", retryable=True) from None
        except requests.RequestException as exc:
            message = f"{self.name}: network problem ({type(exc).__name__})"
            if publishes:
                raise UncertainError(message + ". Check the account before retrying") from None
            raise PlatformError(message, retryable=True) from None
        if response.ok:
            return response
        detail = f"{self.name}: HTTP {response.status_code}: {response.text[:300]}"
        if response.status_code == 429:
            wait = response.headers.get("Retry-After", "")
            raise PlatformError(detail, True, int(wait) if wait.isdigit() else None)
        if response.status_code >= 500:
            if publishes:
                raise UncertainError(detail + ". Check the account before retrying")
            raise PlatformError(detail, True)
        raise PlatformError(detail)


def image_type(data):
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def load_image(source):
    """Return (bytes, mime) from a local path or https URL. Refuses anything that is not an image."""
    if source.startswith("https://"):
        try:
            with requests.get(source, timeout=30, stream=True) as response:
                response.raise_for_status()
                data = b""
                for chunk in response.iter_content(65536):
                    data += chunk
                    if len(data) > MAX_MEDIA_BYTES:
                        break
        except requests.RequestException as exc:
            raise PlatformError(f"Could not download image ({type(exc).__name__})", True) from None
    else:
        try:
            with Path(source).open("rb") as handle:
                data = handle.read(MAX_MEDIA_BYTES + 1)
        except OSError as exc:
            raise PlatformError(f"Could not read image {source}: {exc.strerror}") from None
    if len(data) > MAX_MEDIA_BYTES:
        raise PlatformError("Image is larger than 10 MB")
    mime = image_type(data)
    if not mime:
        raise PlatformError("Media must be a PNG, JPEG, GIF or WebP image")
    return data, mime
