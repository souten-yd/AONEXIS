"""GGUF のテンソル表（ヘッダだけ）から、GPU に載らないテンソルの大きさを数える。

llama.cpp の --lazy-mode auto（既定）では、Qwen4（qwen4exp）の N-gram の表（per_layer_token_embd.weight）は
GPU へ載らずディスクから読まれる。ファイルの大きさをそのまま VRAM の見積りにすると、実測の約 25.7GB に対し
36GB と見て、32GB の GPU では「置ける見込みなし」と即座に断ってしまう（2026-12-04 本番）。
テンソルの中身は読まない。名前・形・位置（オフセット）だけを読み、大きさは隣のオフセットとの差で出す。
"""
from __future__ import annotations

import json
import re
import struct
from dataclasses import dataclass
from pathlib import Path

# GPU へ載らない（lazy でディスクから読まれる）テンソル名の部分一致。
LAZY_TENSOR_MARKERS = ("per_layer_token_embd",)

_SCALAR = {0: 1, 1: 1, 2: 2, 3: 2, 4: 4, 5: 4, 6: 4, 7: 1, 10: 8, 11: 8, 12: 8}
_cache: dict[tuple[str, int, int], int] = {}
_controls_cache: dict[tuple[str, int, int], ThinkingControls] = {}


def _lazy_bytes_uncached(path: Path, size: int) -> int:
    with path.open("rb") as f:
        if f.read(4) != b"GGUF":
            return 0
        f.read(4)
        n_tensors, n_kv = struct.unpack("<QQ", f.read(16))
        if n_tensors > 1_000_000 or n_kv > 1_000_000:
            return 0

        def text() -> str:
            (n,) = struct.unpack("<Q", f.read(8))
            return f.read(min(n, 1 << 20)).decode("utf-8", "replace")

        def skip(kind: int) -> int | None:
            if kind == 8:
                text()
            elif kind == 9:
                (item,) = struct.unpack("<I", f.read(4))
                (n,) = struct.unpack("<Q", f.read(8))
                if item in _SCALAR:
                    f.seek(_SCALAR[item] * n, 1)
                else:
                    for _ in range(n):
                        skip(item)
            else:
                raw = f.read(_SCALAR[kind])
                return int.from_bytes(raw, "little") if kind in (4, 10) else None
            return None

        alignment = 32
        for _ in range(n_kv):
            key = text()
            (kind,) = struct.unpack("<I", f.read(4))
            got = skip(kind)
            if key == "general.alignment" and got:
                alignment = int(got)
        tensors: list[tuple[str, int]] = []
        for _ in range(n_tensors):
            name = text()
            (dims,) = struct.unpack("<I", f.read(4))
            f.seek(8 * dims + 4, 1)
            (offset,) = struct.unpack("<Q", f.read(8))
            tensors.append((name, offset))
        pos = f.tell()
    data_start = (pos + alignment - 1) // alignment * alignment
    ends = sorted(offset for _name, offset in tensors) + [max(0, size - data_start)]
    total = 0
    for name, offset in tensors:
        if any(marker in name for marker in LAZY_TENSOR_MARKERS):
            nxt = next(end for end in ends if end > offset)
            total += nxt - offset
    return total


def lazy_tensor_bytes(path: str) -> int:
    """GPU へ載らないテンソルの合計バイト数。読めない・GGUF でないときは 0（差し引かない側に倒す）。"""
    try:
        p = Path(path)
        stat = p.stat()
        key = (str(p), stat.st_size, stat.st_mtime_ns)
        if key not in _cache:
            if len(_cache) > 256:
                _cache.clear()
            _cache[key] = _lazy_bytes_uncached(p, stat.st_size)
        return _cache[key]
    except (OSError, struct.error, KeyError, ValueError, StopIteration):
        return 0


def _chat_template(path: Path) -> str:
    """GGUF の会話の型（tokenizer.chat_template）。無ければ空。"""
    with path.open("rb") as f:
        if f.read(4) != b"GGUF":
            return ""
        f.read(12)
        (n_kv,) = struct.unpack("<Q", f.read(8))

        def text() -> bytes:
            (n,) = struct.unpack("<Q", f.read(8))
            return f.read(n)

        def skip(kind: int) -> None:
            if kind == 8:
                (n,) = struct.unpack("<Q", f.read(8))
                f.seek(n, 1)
            elif kind == 9:
                item, n = struct.unpack("<IQ", f.read(12))
                if item in _SCALAR:
                    f.seek(_SCALAR[item] * n, 1)
                else:
                    for _ in range(n):
                        skip(item)
            else:
                f.seek(_SCALAR[kind], 1)

        for _ in range(min(n_kv, 1_000_000)):
            key = text()
            (kind,) = struct.unpack("<I", f.read(4))
            if key == b"tokenizer.chat_template" and kind == 8:
                return text().decode("utf-8", "replace")
            skip(kind)
    return ""


def _folder_template(path: Path) -> str:
    """フォルダの形（MLX・HF）の会話の型。chat_template.jinja が無ければ tokenizer_config.json の中。"""
    file = path / "chat_template.jinja"
    if file.is_file():
        return file.read_text(encoding="utf-8")
    config = path / "tokenizer_config.json"
    value = json.loads(config.read_text(encoding="utf-8")).get("chat_template") if config.is_file() else ""
    return value if isinstance(value, str) else ""


@dataclass(frozen=True)
class ThinkingControls:
    """会話の型が受ける思考の指定。switch: 入切（enable_thinking）を持つ。default_on: 何も指定しないと考える（分からなければ None）。
    efforts: 受ける強さ（弱い順。none は「考えない」）。空なら強さを受けない。"""

    switch: bool = False
    default_on: bool | None = None
    efforts: tuple[str, ...] = ()


# 強さの確かめ方は 2 通り: 並び（effort not in ('xhigh', 'low')）か、対応の表（effort_map = {'low': 8, …}）
_EFFORT_LIST = re.compile(r"effort\w*\s+not\s+in\s*[(\[]([^)\]]*)[)\]]|effort\w*\s*=\s*\{([^}]*)\}")
_WORD = re.compile(r"""['"](\w+)['"]""")
_DEFAULT_ON = re.compile(r"enable_thinking\s+is\s+(?:undefined|false)|enable_thinking\s*\|\s*default\(\s*(?:none|true)"
                         r"|enable_thinking\s+is\s+defined\s+else\s+true", re.I)
_DEFAULT_OFF = re.compile(r"enable_thinking\s+is\s+defined\s+and\s+enable_thinking\b(?!\s+is\s+(?!true))"
                          r"|enable_thinking\s*\|\s*default\(\s*false|enable_thinking\s+is\s+defined\s+else\s+false", re.I)


def _controls(template: str) -> ThinkingControls:
    from app.models_mgmt import thinking

    efforts: tuple[str, ...] = ()
    if "reasoning_effort" in template:
        found = _EFFORT_LIST.search(template)
        words = _WORD.findall(found[1] or found[2] or "") if found else []
        # 一覧を書いていない型は値を確かめないので、どのモデルも知っている 3 つだけを渡す
        efforts = tuple(level for level in thinking.EFFORT_ORDER if level in words) or ("low", "medium", "high")
    default = True if _DEFAULT_ON.search(template) else False if _DEFAULT_OFF.search(template) else None
    return ThinkingControls("enable_thinking" in template, default, efforts)


def thinking_controls(path: str) -> ThinkingControls:
    """GGUF か、フォルダの形のモデルの会話の型が受ける思考の指定。読めないときは空（何も足さない側に倒す）。"""
    try:
        p = Path(path)
        source = next((f for f in (p / "chat_template.jinja", p / "tokenizer_config.json") if f.is_file()), p) if p.is_dir() else p
        stat = source.stat()
        key = (str(source), stat.st_size, stat.st_mtime_ns)
        if key not in _controls_cache:
            if len(_controls_cache) > 256:
                _controls_cache.clear()
            _controls_cache[key] = _controls(_folder_template(p) if p.is_dir() else _chat_template(p))
        return _controls_cache[key]
    except (OSError, struct.error, KeyError, ValueError, AttributeError):
        return ThinkingControls()


def effort_only_template(path: str) -> bool:
    """思考の切（enable_thinking）を持たず、強さ（reasoning_effort）だけを受ける会話の型か（Muse Glimmer 1.5 など）。"""
    controls = thinking_controls(path)
    return bool(controls.efforts) and not controls.switch
