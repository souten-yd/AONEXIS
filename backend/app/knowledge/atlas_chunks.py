"""P2 の分割（計画 §11.1・§11.4）: 本文からチャンクを作り、現代語の層を一対一に持つ。

- チャンクの text は **L0（原文）のまま**（OCR の誤り・〓 もそのまま）。現代語の層は modern（atlas_modern の規則・edits で原文へ戻せる）。
- 座標の無い本文から作る（locator = {ref, ord}）。見出し（heading・heading_level）を持つ locator があれば chapters が章に切る。
- 章（chapters）は P3 の単位。見出し（レベル 2 以下）で区切り、長い章は CHAPTER_MAX 字ごとに分ける。
"""
from __future__ import annotations

from app.knowledge import atlas_modern

SPLIT_VER = 2            # 分け方を変えたら上げる
CHUNK_CHARS = 700
CHUNKS_MAX = 5000        # Noesis の入口の上限
CHAPTER_MAX = 12000


def chunks_from_text(text: str, *, max_chars: int = CHUNK_CHARS, ref: str = "") -> list[dict]:
    """レイアウトの無い本（手元の PDF・EPUB の本文）。段落（空行）を max_chars までまとめる。座標は無い。"""
    out: list[dict] = []
    buf: list[str] = []
    size = 0

    def flush() -> None:
        nonlocal buf, size
        if buf:
            t = "\n".join(buf)
            m = atlas_modern.modernize(t)
            out.append({"text": t, "modern": m["text"], "edits": m["edits"], "locator": {"ref": ref, "ord": len(out)}})
            buf, size = [], 0

    for para in (p.strip() for p in text.replace("\r\n", "\n").split("\n\n")):
        if not para:
            continue
        while len(para) > max_chars * 2:      # 改行のない長い段落は文字数で切る
            if buf:
                flush()
            buf.append(para[:max_chars])
            flush()
            para = para[max_chars:]
        if buf and size + len(para) + 1 > max_chars:
            flush()
        buf.append(para)
        size += len(para) + 1
        if len(out) >= CHUNKS_MAX:
            return out[:CHUNKS_MAX]
    flush()
    return out[:CHUNKS_MAX]


def chapters(chunks: list[dict], *, max_chars: int = CHAPTER_MAX) -> list[dict]:
    """P3 の単位。[{title, start, end（チャンクの範囲。end は含まない）, chars}]。見出しレベル 2 以下で区切り、長い章は max_chars ごとに分ける。"""
    out: list[dict] = []
    cur: dict | None = None
    for i, c in enumerate(chunks):
        loc = c.get("locator") or {}
        new_chapter = bool(loc.get("heading_level")) and 0 < int(loc["heading_level"]) <= 2
        too_big = cur is not None and cur["chars"] + len(c["text"]) > max_chars
        if cur is None or new_chapter or too_big:
            if cur is not None:
                out.append(cur)
            cur = {"title": str(loc.get("heading") or "") or (cur["title"] if cur else ""), "start": i, "end": i, "chars": 0}
        cur["end"] = i + 1
        cur["chars"] += len(c["text"])
    if cur is not None:
        out.append(cur)
    return out
