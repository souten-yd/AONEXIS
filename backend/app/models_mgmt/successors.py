"""HF のモデルの「新しい世代」（別のリポジトリとして出る後継）を探す共通の部品。

2026-12-19 利用者「Haas-ja などの HuggingFace のモデルも新しいのがあるので更新してほしいし、自動更新できないか？」
「同じリポジトリで自動更新を入れ、LLM についても適用して」。

背景: 音声の更新（speech/updates.py）は同じリポジトリの新しいコミットしか見ない。ところが新しい世代は、
`oboroge0/Haas-ja-v1.0-onnx-quantized` → `third-intelligence/Haas-ja-v1.5-ONNX` のように、名前の版の数字が違う
**別のリポジトリ**として出る（Parakeet v2→v3・Qwen3.6→Qwen4・V4.1→V4.2 も同じ）。この部品はそれを見つける。

やること（読むだけ。出口は egress.pinned_get_sync の HF 固定ホストだけ。1 日 1 回・ディスクに覚える）:
  1. 名前から版（v1.0・V4.1・3.6）を取り出す（`parse_name`）。大きさ（0.6b・35B）は版ではない。int8・Q4・fp16 も版ではない。
  2. 探してよい作り手（呼び出し側が渡す。元の作者・既知の変換者・量子化の作り手）ごとに、同じ前置き（版より前の名前）で
     版が大きいリポジトリを探す。作り手は組織名の完全一致（大文字小文字は区別しない）。名前が似ているだけの別人は通さない。
  3. 無検閲の名前の物は uncensored_whitelist の作り手のものだけ（既存の白名単の照合と同じ）。
  4. 見つけた物ごとに、呼び出し側が渡す判定（必要なファイル名の組）で「形式が同じか」を調べる。

**版の数字が大きい＝良い、ではない**（2026-12-19 実測: Haas-ja v1.5 は手元のデータで v1.0 より悪かった）。この部品は候補を
返すだけで、入れ替えるかは呼び出し側が評価に合格したときだけ決める。"""
from __future__ import annotations

import json
import logging
import re
import time
from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass
from urllib.parse import quote

from app.config import data_dir
from app.models_mgmt import uncensored_whitelist
from app.web_collector import egress

logger = logging.getLogger("control_deck.models.successors")

CACHE_TTL = 24 * 3600.0
_API = "https://huggingface.co/api/models"
_HEADERS = {"User-Agent": "ControlDeck-Successors", "Accept": "application/json"}
_REPO_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*/[A-Za-z0-9][A-Za-z0-9_.-]*")
_SEGMENT = re.compile(r"^([A-Za-z]*)(\d+(?:\.\d+)*)$")        # 例: v1.0・V4.1・Qwen3.6・3
_SIZE = re.compile(r"^\d+(?:\.\d+)?[bBmM]$")                  # 0.6b・35B・82M は大きさ（版ではない）
_NOT_VERSION_PREFIX = {"q", "iq", "int", "uint", "fp", "bf", "f", "ud", "tq", "mxfp", "nvfp", "i", "a", "k", "w", "gptq", "awq", "bit"}


# 骨格から外してよい接尾辞（量子化・形式・作り手の付ける印）。これ以外の語（Aoi・Korean・Coder・Flash など）が付く物は別の系列
_IGNORABLE = {"gguf", "gsq", "rco", "uncensored", "abliterated", "heretic", "derisked", "decensored", "i1", "ud", "onnx", "quantized",
              "int8", "int4", "fp8", "fp16", "fp32", "bf16", "bnb", "awq", "gptq", "exl2", "exl3", "mlx", "mxfp4", "nvfp4", "imatrix",
              "unsloth", "safetensors", "rad", "iqr"}
_IGNORABLE_RE = re.compile(r"^(i?q\d\w*|\d+bpw|\d+bit|v\d+)$")


def skeleton(parsed: "Parsed") -> tuple[str, ...]:
    """版より後ろの名前から、量子化・形式・作り手の接尾辞を外した残り（大きさ 35b・a3b などは残る）。
    これが同じものだけが「同じ系列の新しい世代」（Qwen3.6-35B-A3B → Qwen4-35B-A3B は可・派生物 Aoi や別の骨格は不可）。"""
    return tuple(t for t in parsed.suffix.split("-") if t and t not in _IGNORABLE and not _IGNORABLE_RE.match(t))


@dataclass(frozen=True)
class Parsed:
    prefix: str                  # 版より前の名前（小文字・区切りは "-"）。探す・照合する鍵
    version: tuple[int, ...]
    text: str                    # 版の表示（v1.0・3.6）
    sizes: tuple[str, ...]       # 名前に入っている大きさ（小文字・並べ替え済み）
    suffix: str                  # 版より後ろの名前（小文字）


@dataclass(frozen=True)
class Candidate:
    repo: str
    version: str
    owner: str
    updated: str                 # HF の lastModified（無ければ空）
    same_format: bool | None     # True=呼び出し側の判定で同じ形式・False=違う・None=確かめていない／確かめられない
    reason: str
    uncensored: bool = False
    newest: bool = False

    def row(self) -> dict:
        return asdict(self)


def parse_name(repo_or_name: str) -> Parsed | None:
    """リポジトリ id か名前から、版の部分を取り出す。版が無ければ None。"""
    name = str(repo_or_name or "").rsplit("/", 1)[-1]
    segments = [s for s in re.split(r"[-_ ]+", name) if s]
    sizes = tuple(sorted(s.lower() for s in segments if _SIZE.match(s)))
    for index, segment in enumerate(segments):
        match = _SEGMENT.match(segment)
        if not match:
            continue
        letters, digits = match.group(1), match.group(2)
        if letters.lower() in _NOT_VERSION_PREFIX:
            continue
        if re.fullmatch(r"\d{4,}", digits):          # 2507 など（日付・ビルド番号）
            continue
        version = tuple(int(part) for part in digits.split("."))
        marker = letters.lower() == "v"
        head = list(segments[:index]) + ([] if marker or not letters else [letters])
        prefix = "-".join(head).lower()
        if not prefix:
            continue
        return Parsed(prefix, version, (letters if marker else "") + digits if marker else digits,
                      sizes, "-".join(segments[index + 1:]).lower())
    return None


# ---- ディスクの覚え（1 日 1 回） ----

def _cache_path():
    return data_dir() / "updates" / "successors-cache.json"


def _load_cache() -> dict:
    try:
        raw = json.loads(_cache_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return raw if isinstance(raw, dict) else {}


def _save_cache(cache: dict) -> None:
    path = _cache_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(cache, ensure_ascii=False) + "\n", encoding="utf-8")
    temp.replace(path)


def _fetch(url: str, limit: int = 4_000_000):
    """HF の API を読むだけ（固定ホスト）。試験はここを差し替える。"""
    try:
        return json.loads(egress.pinned_get_sync(url, hosts=egress.HF_HOSTS, limit=limit, headers=_HEADERS))
    except (OSError, ValueError, egress.EgressRejected) as exc:
        raise RuntimeError(f"huggingface.co へ問い合わせできません（{type(exc).__name__}）") from exc


def _cached(key: str, loader: Callable[[], object], *, force: bool = False):
    """1 日以内の覚えがあればそれ。読めなければ古い覚え、それも無ければ例外。"""
    cache = _load_cache()
    row = cache.get(key)
    now = time.time()
    if isinstance(row, dict) and not force and now - float(row.get("at") or 0) < CACHE_TTL:
        return row.get("data")
    try:
        data = loader()
    except RuntimeError:
        if isinstance(row, dict):
            return row.get("data")
        raise
    cache[key] = {"at": now, "data": data}
    stale = [k for k, v in cache.items() if not isinstance(v, dict) or now - float(v.get("at") or 0) > 14 * CACHE_TTL]
    for k in stale:
        cache.pop(k, None)
    _save_cache(cache)
    return data


def repo_files(repo: str, *, force: bool = False) -> set[str]:
    """リポジトリの主ブランチのファイル名の集合（形式の判定に使う）。"""
    if not _REPO_ID.fullmatch(repo):
        raise RuntimeError("リポジトリ id の形が想定と違います")

    def load() -> list[str]:
        rows = _fetch(f"{_API}/{quote(repo, safe='/')}/tree/main?recursive=true")
        return sorted(row["path"] for row in rows if isinstance(row, dict) and row.get("type") == "file" and isinstance(row.get("path"), str))

    return set(_cached(f"files|{repo.casefold()}", load, force=force))


def _search(owner: str, prefix: str, *, force: bool) -> list[dict]:
    term = prefix.split("-")[0] if len(prefix) < 3 else prefix
    url = (f"{_API}?author={quote(owner, safe='')}&search={quote(term, safe='')}&limit=100"
           "&expand[]=lastModified")

    def load() -> list[dict]:
        rows = _fetch(url)
        return [{"id": row["id"], "updated": str(row.get("lastModified") or "")} for row in rows
                if isinstance(row, dict) and isinstance(row.get("id"), str)]

    return _cached(f"search|{owner.casefold()}|{prefix}", load, force=force)


def find(repo: str, owners: Iterable[str], *, force: bool = False) -> list[Candidate]:
    """repo より新しい世代のリポジトリを、探してよい作り手の中から探す。形式は未確認（same_format=None）。
    読めない作り手があっても他は続ける（全部読めなかったときだけ RuntimeError）。"""
    current = parse_name(repo)
    if current is None:
        return []
    allowed = {o.strip().casefold(): o.strip() for o in owners if o and o.strip()}
    found: dict[str, Candidate] = {}
    errors, ok = [], 0
    for owner_key, owner in allowed.items():
        try:
            rows = _search(owner, current.prefix, force=force)
            ok += 1
        except RuntimeError as exc:
            errors.append(str(exc))
            continue
        for row in rows:
            rid = row["id"]
            if not _REPO_ID.fullmatch(rid) or rid.casefold() == repo.casefold():
                continue
            if rid.split("/", 1)[0].casefold() != owner_key:            # 名前が似ているだけ・転送先の別人は通さない
                continue
            parsed = parse_name(rid)
            if parsed is None or parsed.prefix != current.prefix or parsed.version <= current.version:
                continue
            if skeleton(parsed) != skeleton(current):                   # 骨格（版と量子化の印を除く名前）が同じ物だけ。派生物・別の大きさは出さない
                continue
            uncensored = uncensored_whitelist.looks_uncensored(rid)
            if uncensored and not uncensored_whitelist.is_whitelisted(rid):
                continue
            found[rid.casefold()] = Candidate(rid, parsed.text, rid.split("/", 1)[0], row.get("updated", ""), None,
                                              f"名前の版が {'.'.join(map(str, current.version))} → {'.'.join(map(str, parsed.version))}",
                                              uncensored)
    if errors and not ok:
        raise RuntimeError(errors[0])
    ordered = sorted(found.values(), key=lambda c: (parse_name(c.repo).version, c.updated), reverse=True)  # type: ignore[union-attr]
    return [Candidate(**{**asdict(c), "newest": i == 0}) for i, c in enumerate(ordered)]


def judge_files(required: Iterable[str], candidate_repo: str, *, force: bool = False) -> tuple[bool | None, str]:
    """必要なファイル名の組が、候補のリポジトリの主ブランチにそろっているか（ファイル名が同じ＝読み込む形式が同じ）。"""
    need = set(required)
    try:
        have = repo_files(candidate_repo, force=force)
    except RuntimeError as exc:
        return None, f"形式を確かめられません（{str(exc)[:80]}）"
    missing = sorted(need - have)
    if not missing:
        return True, "必要なファイルがそろっています"
    return False, f"必要なファイルがありません: {', '.join(missing[:4])}{'…' if len(missing) > 4 else ''}"


def scan(repo: str, owners: Iterable[str], required: Iterable[str] | None = None, *,
         format_check: Callable[[str], tuple[bool | None, str]] | None = None, force: bool = False) -> list[Candidate]:
    """find に、形式の判定を付ける。判定は required（ファイル名の組）か format_check（候補の repo → (同じか, 理由)）。
    形式の確認は新しい物から最大 3 件まで（読むだけの問い合わせの数を抑える）。"""
    need = list(required) if required is not None else None
    out: list[Candidate] = []
    for index, cand in enumerate(find(repo, owners, force=force)):
        verdict: tuple[bool | None, str] = (None, "")
        if index < 3:
            if format_check is not None:
                verdict = format_check(cand.repo)
            elif need is not None:
                verdict = judge_files(need, cand.repo, force=force)
        out.append(Candidate(**{**asdict(cand), "same_format": verdict[0],
                                "reason": f"{cand.reason}。{verdict[1]}" if verdict[1] else cand.reason}))
    return out
