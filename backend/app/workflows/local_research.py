"""Deep Research向けローカルコードプロジェクトの有限・読み取り専用アダプター。"""
from __future__ import annotations

import math
import os
import re
import unicodedata
from collections import Counter
from pathlib import Path

from app.files import service as files
from app.workflows.claim_check import _terms
from app.workflows.code_structure import repository_structure_summary
from app.workflows.github_research import _file_score


SKIP_DIRS = {
    ".git", ".hg", ".svn", ".venv", "venv", "node_modules", "dist", "build",
    "coverage", ".next", ".cache", ".pytest_cache", "__pycache__",
}
SENSITIVE_NAMES = {
    ".env", ".env.local", ".npmrc", ".pypirc", "credentials", "credentials.json",
    "id_rsa", "id_ed25519", "secret.key",
}


def _safe_candidates(root: Path, *, max_entries: int = 5000) -> tuple[list[dict], bool]:
    entries: list[dict] = []
    truncated = False
    denied = set(files.denied_inside(root))          # ホームなどを指したとき、Files が断る場所の中身は集めない
    for current, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames[:] = [name for name in dirnames if name not in SKIP_DIRS and not (Path(current) / name).is_symlink()
                       and Path(current) / name not in denied]
        for filename in filenames:
            path = Path(current) / filename
            relative = path.relative_to(root)
            if path.is_symlink() or path in denied or filename.casefold() in SENSITIVE_NAMES:
                continue
            try:
                resolved = path.resolve(strict=True)
                resolved.relative_to(root)
                size = resolved.stat().st_size
            except (OSError, ValueError):
                continue
            entries.append({"path": relative.as_posix(), "type": "blob", "size": size})
            if len(entries) >= max_entries:
                truncated = True
                return entries, truncated
    return entries, truncated


EXCERPT_CHARS = 12_000      # 1 つのファイルから渡す字数
CHUNK_LINES = 40            # 長いファイルから抜き出すときの、ひとまとまりの行数


def _kind(name: str) -> str:
    """実装（code）・文書（doc）・試験（test）。文書と試験は合わせて 3 分の 2 までにする。
    設計書は言葉がよく合うので前に並ぶが、作る前の案のままの値が残っている（2026-12-25: 前の設計書の検索の回数を、今の値として答えた）。"""
    low = "/" + name.casefold()
    if low.endswith((".md", ".rst", ".txt")):
        return "doc"
    return "test" if re.search(r"/(tests?|spec|e2e)/|/test_|\.(spec|test)\.", low) else "code"


def _words(query: str) -> set[str]:
    """問いの中の、漢字・カタカナ・英字のまとまり。長い漢字の並びは 2 字ずつにも分ける。
    2 字ずつに切るだけだと、「計画から」の「画か」のような切れ端が珍しい語として重く数えられ、関係の無いファイルが前に並んだ（2026-12-25 実測）。"""
    text = unicodedata.normalize("NFKC", query).casefold()
    found = set(re.findall(r"[a-z][a-z0-9_.+-]*[a-z0-9]|[ァ-ヴー]{2,}", text))
    for run in re.findall(r"[一-鿿々]{2,}", text):
        found |= {run, *(run[i:i + 2] for i in range(len(run) - 1) if len(run) > 3)}
    return found or _terms(query)


def _best_files(root: Path, entries: list[dict], query: str, count: int) -> tuple[list[tuple[str, str]], list[str]]:
    """中身が問いに近いファイルの（場所, 抜き書き）と、読めなかった物。
    前はファイルの名前だけで選んでいたので、日本語の問いでは関係の無い試験ばかりを読んだ（2026-12-25: 主張 39 件中 24 件が根拠なし）。"""
    terms = _words(query)
    errors, texts = [], {}
    for entry in entries:
        relative = str(entry["path"])
        if _file_score(relative, int(entry["size"]), []) < 0:      # 画像・生成物・大きすぎる物
            continue
        try:
            path = (root / relative).resolve(strict=True)
            path.relative_to(root)
            texts[relative] = path.read_text(encoding="utf-8", errors="replace")
        except (OSError, ValueError) as exc:
            errors.append(f"{relative}: {type(exc).__name__}")
    low = {name: text.casefold() for name, text in texts.items()}
    found = {name: {term: n for term in terms if (n := text.count(term))} for name, text in low.items()}
    spread = Counter(term for own in found.values() for term in own)
    weight = {term: math.log(1 + len(texts) / n) for term, n in spread.items()}
    usual = sum(map(len, texts.values())) / max(1, len(texts)) or 1

    def worth(name: str) -> float:
        room = 1.5 * (0.25 + 0.75 * len(texts[name]) / usual)
        return sum(weight[term] * (n / (n + room) + 0.5 * (term in name.casefold())) for term, n in found[name].items())

    best, taken = [], Counter()
    for name in sorted(texts, key=lambda name: (-worth(name), -_file_score(name, 0, []), name)):
        kind = _kind(name)
        if len(best) < count and (kind == "code" or taken[kind] < max(1, count // 3)):
            best.append(name)
            taken[kind] += 1
    return [(name, _excerpt(texts[name], weight)) for name in best], errors


def _excerpt(text: str, weight: dict[str, float]) -> str:
    """長いファイルは、問いの語の多い所を選んで、元の順に並べる。"""
    if len(text) <= EXCERPT_CHARS:
        return text
    lines = text.splitlines()
    chunks = ["\n".join(lines[i:i + CHUNK_LINES])[:EXCERPT_CHARS // 2] for i in range(0, len(lines), CHUNK_LINES)]
    order = sorted(range(len(chunks)), key=lambda i: (-sum(w for term, w in weight.items() if term in chunks[i].casefold()), i))
    room, chosen = EXCERPT_CHARS, []
    for i in order:
        if len(chunks[i]) + 3 <= room:
            chosen.append(i)
            room -= len(chunks[i]) + 3
    return "\n…\n".join(chunks[i] for i in sorted(chosen))


def inspect_local_project(project_path: str, query: str, *, max_files: int = 12) -> dict:
    """許可root配下のprojectを実行せず、主要テキストファイルと静的構造だけ収集する。"""
    root = files.resolve(project_path)
    if not root.is_dir():
        raise NotADirectoryError(f"コードプロジェクトではありません: {project_path}")
    entries, truncated = _safe_candidates(root)
    selected, errors = _best_files(root, entries, query, max(1, min(max_files, 24)))
    sources: list[dict] = []
    for relative, content in selected:
        sources.append({
            "title": f"local project: {relative}",
            "url": "",
            "source": "Local code",
            "kind": "document",
            "snippet": content,
            "meta": {"path": relative, "project": root.name},
        })
    sources.append({      # 一覧は、どの問いにも同じ物が付く。中身を読めたファイルより後ろに置く
        "title": f"local project: {root.name} structure",
        "url": "",
        "source": "Local project tree",
        "kind": "report",
        "snippet": (
            f"project: {root.name}\nfiles indexed: {len(entries)}\ntruncated: {str(truncated).lower()}\n"
            + "\n".join(str(item["path"]) for item in entries[:800])
        )[:12_000],
        "meta": {"project": root.name},
    })
    code_sources = [source for source in sources if source["source"] == "Local code"]
    if code_sources:
        sources.append({
            "title": f"local project: {root.name} static symbol and integration index",
            "url": "",
            "source": "Local static analysis",
            "kind": "report",
            "snippet": repository_structure_summary(code_sources),
            "meta": {"project": root.name},
        })
    if truncated:
        errors.append(f"ローカルproject索引上限 {len(entries)}件へ到達")
    return {"sources": sources, "errors": errors, "files_selected": len(code_sources), "truncated": truncated}
