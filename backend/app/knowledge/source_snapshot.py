"""Immutable bytes for one admitted document read; display names are not paths."""
from __future__ import annotations

import hashlib
import io
import os
import stat
from dataclasses import dataclass, field
from pathlib import Path

@dataclass(frozen=True, slots=True)
class SourceSnapshot:
    name: str
    data: bytes = field(repr=False)
    @property
    def suffix(self) -> str:
        return Path(self.name).suffix
    @property
    def stem(self) -> str:
        return Path(self.name).stem
    def read_bytes(self) -> bytes:
        return self.data
    @property
    def sha256(self) -> str:
        return hashlib.sha256(self.data).hexdigest()


def capture(path: Path | SourceSnapshot, *, expected_sha: str = "", file_kind: str | None = None) -> SourceSnapshot:
    """Bounded one-read capture. No pathname is retained by later parsers."""
    from app.knowledge import store, upload
    from app.knowledge.pdf_ingest import MAX_PDF_BYTES
    kind = file_kind or (path.suffix.lower() if isinstance(path, SourceSnapshot) else Path(path).suffix.lower())
    if kind not in (".pdf", ".epub"):
        raise store.KnowledgeError("対応していない原本です")
    cap = MAX_PDF_BYTES if kind == ".pdf" else upload.max_bytes()
    if isinstance(path, SourceSnapshot):
        snap = path
        if type(snap.data) is not bytes or len(snap.data) > cap:
            raise store.KnowledgeError("取り込む原本が大きすぎます")
    else:
        path = Path(path)
        # Reject devices/FIFOs before open and verify the opened descriptor.
        try:
            if not stat.S_ISREG(path.stat().st_mode):
                raise store.KnowledgeError("通常の原本ファイルを指定してください")
            fd = os.open(path, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0))
            with os.fdopen(fd, "rb") as handle:
                before = os.fstat(handle.fileno())
                if not stat.S_ISREG(before.st_mode) or before.st_size > cap:
                    raise store.KnowledgeError("取り込む原本が大きすぎるか通常のファイルではありません")
                data = handle.read(cap + 1)
                after = os.fstat(handle.fileno())
                if len(data) > cap or len(data) != before.st_size or (before.st_size, before.st_mtime_ns, before.st_ctime_ns) != (after.st_size, after.st_mtime_ns, after.st_ctime_ns):
                    raise store.KnowledgeError("取り込む原本が変わりました")
        except OSError as exc:
            raise store.KnowledgeError("取り込む原本を読めませんでした") from exc
        snap = SourceSnapshot(path.name, data)
    if expected_sha and snap.sha256 != expected_sha:
        raise store.KnowledgeError("取り込む原本が変わりました")
    return snap


def plumber_input(source):
    return io.BytesIO(source.data) if isinstance(source, SourceSnapshot) else str(source)


def pdfium_input(source):
    return source.data if isinstance(source, SourceSnapshot) else str(source)
