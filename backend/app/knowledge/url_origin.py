"""Server-created URL identity, not caller-supplied document metadata.

Raw URL and redirect targets are transient. The origin-only label is not a
re-openable locator; a keyed digest distinguishes public navigation variants.
"""
from dataclasses import dataclass, field
import hmac
import hashlib
import json
import re
from urllib.parse import parse_qsl, urlsplit, urlunsplit

_REFUSAL = "認証情報を含むか不正な URL は取り込めません。公開 URL を指定してください。"
_CREDENTIAL = re.compile(r"token|secret|password|passwd|credential|signature|session|bearer|oauth|auth|cookie|api.?key|access.?key|private.?key|x-amz-|x-goog-|^sig$|^key$|^code$", re.I)
_ID = re.compile(r"web-hmac256:[0-9a-f]{64}\Z")
_MAC = re.compile(r"[0-9a-f]{64}\Z")


def _digest(purpose, message):
    from app.security.crypto import keyed_digest
    return keyed_digest("knowledge-url-" + purpose, message, length=64)


def _parts(url):
    try:
        if len(url) > 8192 or any(ord(c) < 33 or ord(c) == 127 for c in url) or "\\" in url:
            raise ValueError()
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.hostname or parts.username is not None or parts.password is not None:
            raise ValueError()
        _ = parts.port
        return parts
    except (ValueError, UnicodeError):
        raise ValueError(_REFUSAL) from None


def _host(parts):
    host = parts.hostname.encode("idna").decode("ascii").lower()
    if not re.fullmatch(r"[a-z0-9.:-]+", host):
        raise ValueError(_REFUSAL)
    netloc = f"[{host}]" if ":" in host else host
    if parts.port and parts.port != (443 if parts.scheme == "https" else 80):
        netloc += f":{parts.port}"
    return netloc


def validate_request(url):
    parts = _parts(url)
    try:
        _host(parts)
        if parts.fragment or any(_CREDENTIAL.search(k) or _CREDENTIAL.search(v.split("=", 1)[0]) and "=" in v
                                 for k, v in parse_qsl(parts.query, keep_blank_values=True, max_num_fields=128)):
            raise ValueError()
    except ValueError:
        raise ValueError(_REFUSAL) from None


@dataclass(frozen=True)
class Origin:
    url: str
    ext_id: str

    def fields(self):
        return {"url": self.url, "ext_id": self.ext_id}


@dataclass(frozen=True)
class AuthorizedURL:
    requested: str = field(repr=False)
    collection: str
    owner: int
    origin: Origin


def _canonical(value):
    p = _parts(value)
    return urlunsplit((p.scheme, _host(p), p.path or "/", p.query, ""))


def identity(collection, value):
    canonical = _canonical(value)
    return "web-hmac256:" + _digest("identity-v1", json.dumps([collection, canonical]))


def authorize(url, collection, owner):
    validate_request(url)
    parts = _parts(url)
    public_origin = urlunsplit((parts.scheme, _host(parts), "/", "", ""))
    return AuthorizedURL(url, collection, int(owner), Origin(public_origin, identity(collection, url)))


def legacy_identities(collection, *urls):
    """Only opaque tokens cross the intake boundary, including signed redirect aliases.

    Do not validate a redirect as if it were a caller-provided URL: it has
    already been acquired under the collector's authority, and its raw value
    must not be persisted or reflected. Identity comparison is not retrieval.
    """
    out = []
    for value in urls:
        try:
            opaque = identity(collection, value)
        except (ValueError, UnicodeError):
            # If an acquired alias cannot be represented, fail closed.
            raise ValueError(_REFUSAL) from None
        if opaque not in out:
            out.append(opaque)
    return tuple(out)


def validate_legacy_identities(identities):
    if not isinstance(identities, (list, tuple)) or not 1 <= len(identities) <= 3:
        raise ValueError(_REFUSAL)
    if any(not isinstance(v, str) or not _ID.fullmatch(v) for v in identities):
        raise ValueError(_REFUSAL)
    return tuple(identities)


def legacy_matches(collection, ext_id, identities):
    if not ext_id.startswith("web:"):
        return False
    try:
        return identity(collection, ext_id[4:]) in identities
    except (ValueError, UnicodeError):
        return False


def reject_legacy(collection, *urls):
    """Early hint; final admission independently checks inside its transaction."""
    from app.knowledge import store
    if store.find_collection(collection) is None:
        return
    aliases = legacy_identities(collection, *urls)
    if any(legacy_matches(collection, str(row.get("ext_id") or ""), aliases) for row in store.list_documents(collection)):
        raise ValueError("旧形式の URL 資料があります。重複防止のため取り込みません。")


def processing_digest(scope):
    if scope is None or scope.actor is None:
        raise ValueError(_REFUSAL)
    return _digest("processing-v2", json.dumps([scope.collection, scope.scope[:2], scope.scope[2].hex(),
                   scope.stamp[0].hex(), scope.stamp[1], scope.actor], default=str, sort_keys=True))


def file_digest(path):
    from app.knowledge.pdf_ingest import MAX_PDF_BYTES
    digest = hashlib.sha256()
    size = 0
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            size += len(chunk)
            if size > MAX_PDF_BYTES:
                raise ValueError("PDF の原本が大きすぎます")
            digest.update(chunk)
    return digest.hexdigest()


def seal_resume(request, *, upload_id, scope=None, job=None, source_sha="", aliases=()):
    if (not upload_id or scope is None or job is None or scope.collection != request.collection
            or scope.actor is None or scope.actor[0] != job.id or scope.actor[2] != request.owner
            or not _MAC.fullmatch(source_sha)):
        raise ValueError(_REFUSAL)
    aliases = validate_legacy_identities(aliases)
    if request.origin.ext_id not in aliases:
        raise ValueError(_REFUSAL)
    data = {**request.origin.fields(), "aliases": list(aliases), "processing": processing_digest(scope), "job_id": job.id, "sha256": source_sha}
    signed = json.dumps([request.collection, request.owner, upload_id, data], sort_keys=True)
    return {**data, "scope_mac": _digest("resume-v2", signed)}


def resume_origin(params, *, scope=None, job=None):
    if "url" in params:  # Old raw URL metadata never resumes as ordinary upload.
        raise ValueError(_REFUSAL)
    if "url_origin" not in params:
        if job is not None and job.kind == "rag.ingest_url":
            raise ValueError(_REFUSAL)
        return {}
    raw = params["url_origin"]
    keys = {"url", "ext_id", "scope_mac", "processing", "job_id", "sha256", "aliases"}
    if not isinstance(raw, dict) or set(raw) != keys:
        raise ValueError(_REFUSAL)
    if (not all(isinstance(v, str) for k,v in raw.items() if k != "aliases") or not _ID.fullmatch(raw["ext_id"])
            or any(not _MAC.fullmatch(raw[k]) for k in ("scope_mac", "processing", "sha256"))):
        raise ValueError(_REFUSAL)
    aliases = validate_legacy_identities(raw["aliases"])
    if raw["ext_id"] not in aliases:
        raise ValueError(_REFUSAL)
    parts = _parts(raw["url"])
    if (parts.path != "/" or parts.query or parts.fragment or not params.get("upload_id")
            or params.get("path") or job is None or job.kind != "rag.ingest_url" or raw["job_id"] != job.id
            or scope is None or scope.collection != params.get("collection")
            or not hmac.compare_digest(raw["processing"], processing_digest(scope))):
        raise ValueError(_REFUSAL)
    data = {k: v for k, v in raw.items() if k != "scope_mac"}
    signed = json.dumps([str(params.get("collection") or ""), int(params.get("user_id") or 0), str(params["upload_id"]), data], sort_keys=True)
    if not hmac.compare_digest(raw["scope_mac"], _digest("resume-v2", signed)):
        raise ValueError(_REFUSAL)
    return {"url": raw["url"], "ext_id": raw["ext_id"], "source": raw["url"], "expected_source_sha": raw["sha256"], "legacy_url_identities": aliases}
