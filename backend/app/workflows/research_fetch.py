"""In-process acquisition facts, not original/edition or citation verification.

Never serialize these receipts into reports, progress or model prompts. Redirect
targets can include credentials or transient query values.
"""
from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
import hashlib
import re
from urllib.parse import urlsplit


@dataclass(frozen=True)
class HttpObservation:
    """Response headers actually observed by the direct HTTP collector."""
    url: str = field(repr=False)
    status_code: int


@dataclass(frozen=True)
class VersionedDelivery:
    """Authority-specific versioned URL actually delivered; NOT edition attestation."""
    authority: str
    identifier: str
    version: int


def _arxiv_version(url: str | None) -> tuple[str, int] | None:
    if not url:
        return None
    try:
        p = urlsplit(url)
        if p.scheme != "https" or p.netloc != "arxiv.org" or p.query or p.fragment:
            return None
        m = re.fullmatch(r"/pdf/(\d{4}\.\d{4,5})v([1-9]\d{0,2})(?:\.pdf)?", p.path)
        return (m[1], int(m[2])) if m else None
    except ValueError:
        return None


def versioned_delivery(requested_url, final_url, *, path, entity_format, entity_sha256, observations):
    """Only a matching, explicit arXiv version URL and direct HTTP PDF bytes.
    A trusted publisher checksum/signature/edition manifest remains necessary
    to turn this observation into independently verified edition identity.
    """
    if (path != "http" or entity_format != "pdf" or not entity_sha256 or not observations
            or observations[-1].url != final_url or observations[-1].status_code != 200):
        return None
    requested = _arxiv_version(requested_url)
    if requested is None or requested != _arxiv_version(final_url):
        return None
    # No cross-origin redirect can be interpreted as the authority's delivery.
    if any(_arxiv_version(h.url) != requested for h in observations):
        return None
    return VersionedDelivery("arxiv.org", requested[0], requested[1])


@dataclass(frozen=True)
class Attempt:
    requested_url: str = field(repr=False)
    status: str
    final_url: str | None = field(default=None, repr=False)
    extraction_sha256: str | None = None
    chars: int = 0
    entity_sha256: str | None = None
    acquisition_path: str = "unknown"
    http_observations: tuple[HttpObservation, ...] = field(default=(), repr=False)
    versioned_delivery: VersionedDelivery | None = None


@dataclass(frozen=True)
class Page:
    attempt: Attempt
    text: str = field(default="", repr=False)
    error: Exception | None = field(default=None, repr=False)

    @classmethod
    def extracted(cls, requested_url: str, final_url: str | None, text: str, *,
                  entity_sha256: str | None = None, acquisition_path: str = "unknown",
                  http_observations: tuple[HttpObservation, ...] = (),
                  entity_format: str | None = None) -> Page:
        # Hash exact UTF-8 text passed to the gatherer, not the HTTP entity,
        # canonical URL, search metadata, or publisher's original bytes.
        delivery = versioned_delivery(requested_url, final_url, path=acquisition_path, entity_format=entity_format,
                                       entity_sha256=entity_sha256, observations=http_observations)
        return cls(Attempt(requested_url, "success", final_url,
                           hashlib.sha256(text.encode("utf-8")).hexdigest() if text else None, len(text), entity_sha256, acquisition_path, http_observations, delivery), text)


Fetch = Callable[[str, int], Awaitable[str | Page]]
