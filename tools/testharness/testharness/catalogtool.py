"""試験の目録の集計（T3）。試験ファイルを読み（`catalog.py` の読み手）、対象の照合・機能との対応・重複の候補・未記入を出す。

標準ライブラリだけ。リポジトリ固有のこと（試験の置き場・機能 id の元）は testharness.toml の `[catalog]` へ。
- 試験の単位は「ファイル」。ファイル先頭の docstring・コメント（`目的:`・`評価:`・`対象:`・`根拠:`）が目録の 1 行になる。
  ラベルの無い従来の説明（先頭の段落）は「目的は有るが形式外（implicit）」として数える。何も無いものが「未記入」。
- 対象の書き方: `feature:<id>`・`route:<id>`・`api:<METHOD /path>`・`file:<パス>`（パスだけでも可）。kind ごとの実在の一覧は ids_command が出す。
  一覧の無い kind は照合しない（「未照合」と数える）。
- 重複の候補は目安であって、消すかどうかは人が決める。
"""
from __future__ import annotations

import ast
import glob
import json
import os
import re
import subprocess
from dataclasses import dataclass, field
from itertools import combinations
from pathlib import Path

from testharness import catalog as cat
from testharness.config import Config

_JS_TITLE = re.compile(r"""\btest(?:\.(?:only|skip|fixme))?\(\s*[`"'](?P<title>[^`"']+)""")
_JS_DESCRIBE = re.compile(r"""\b(?:it|test)\(\s*[`"'](?P<title>[^`"']+)""")
KNOWN_KINDS = ("feature", "route", "api", "file")


@dataclass
class TestFile:
    path: str
    purpose: str = ""
    implicit: bool = False                 # 目的がラベルでなく先頭の段落から取れた（形式外）
    evaluation: str = ""
    targets: list[str] = field(default_factory=list)
    basis: str = ""
    tests: list[str] = field(default_factory=list)
    inferred: list[str] = field(default_factory=list)       # 機能の推定（ids_command の inferred。`feature:<id>`）

    @property
    def filled(self) -> bool:
        return bool(self.purpose)

    @property
    def tidy(self) -> bool:
        return bool(self.purpose) and not self.implicit


def _first_paragraph(text: str) -> str:
    for block in re.split(r"\n\s*\n", text.strip()):
        block = " ".join(line.strip() for line in block.splitlines() if line.strip())
        if block:
            return block
    return ""


def _leading_comment(text: str) -> str:
    head = []
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith(("//", "/*", "*")) and not stripped.startswith("*/"):
            head.append(stripped.lstrip("/*").strip())
        elif stripped.startswith("import") or not stripped:
            continue
        else:
            break
    return " ".join(h for h in head if h)


def _merge(entries: list[cat.CatalogEntry]) -> cat.CatalogEntry:
    out = cat.CatalogEntry("")
    for e in entries:
        out.purpose = out.purpose or e.purpose
        out.evaluation = out.evaluation or e.evaluation
        out.basis = out.basis or e.basis
        out.targets += [t for t in e.targets if t not in out.targets]
    return out


def read_file(root: Path, path: Path) -> TestFile:
    rel = path.relative_to(root).as_posix()
    result = TestFile(rel)
    entries: list[cat.CatalogEntry] = []
    try:
        # 横の説明: <名前>.test.toml（拡張子を外した名前、または最初の「.」より前の名前）。ファイルの中の説明より先に読む
        for stem in dict.fromkeys((path.name.rsplit(".", 1)[0], path.name.split(".", 1)[0])):
            side = path.with_name(stem + ".test.toml")
            if side.is_file() and side != path:
                entries += cat.read_catalog(side)
        entries += cat.read_catalog(path)
    except (SyntaxError, OSError, ValueError):
        entries = entries or []
    merged = _merge(entries)
    result.purpose, result.evaluation, result.targets, result.basis = merged.purpose, merged.evaluation, merged.targets, merged.basis
    text = path.read_text(encoding="utf-8", errors="replace") if path.suffix not in (".toml",) else ""
    if path.suffix == ".py":
        try:
            tree = ast.parse(text)
        except SyntaxError:
            tree = None
        if tree:
            result.tests = sorted(n.name for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name.startswith("test"))
            if not result.purpose:
                doc = _first_paragraph(ast.get_docstring(tree) or "")
                result.purpose, result.implicit = doc, bool(doc)
    else:
        result.tests = [m.group("title").strip() for m in _JS_TITLE.finditer(text)] or [m.group("title").strip() for m in _JS_DESCRIBE.finditer(text)]
        if not result.purpose:
            doc = _leading_comment(text)
            result.purpose, result.implicit = doc, bool(doc)
    return result


def collect(cfg: Config) -> list[TestFile]:
    root = cfg.root
    skip = {p for pattern in cfg.catalog.exclude for p in glob.glob(str(root / pattern), recursive=True)}
    paths: list[Path] = []
    for pattern in cfg.catalog.tests:
        paths += [Path(p) for p in sorted(glob.glob(str(root / pattern), recursive=True)) if p not in skip and Path(p).is_file()]
    seen: set[Path] = set()
    files = []
    for path in paths:
        if path in seen:
            continue
        seen.add(path)
        files.append(read_file(root, path))
    return files


def load_ids(cfg: Config, files: list[TestFile]) -> dict[str, set[str]]:
    """ids_command を流して {kind: {id…}} を作り、機能の推定を files へ入れる。command が無い・失敗なら空（照合しない）。"""
    cc = cfg.catalog
    if not cc.ids_command:
        return {}
    tokens = {"python": os.environ.get("TESTHARNESS_PYTHON") or __import__("sys").executable, "root": str(cfg.root)}
    command = [part.replace("{python}", tokens["python"]).replace("{root}", tokens["root"]) for part in cc.ids_command]
    env = {k: v for k, v in os.environ.items() if k not in cc.ids_unset}
    try:
        done = subprocess.run(command, cwd=cfg.root / cc.ids_cwd, env=env, capture_output=True, text=True, timeout=120, check=False)
        data = json.loads(done.stdout) if done.returncode == 0 else {}
    except (OSError, subprocess.TimeoutExpired, ValueError):
        data = {}
    return apply_ids(files, data)


def apply_ids(files: list[TestFile], data: dict) -> dict[str, set[str]]:
    """ids の JSON（{"ids": {kind: [...]}, "inferred": {"feature:id": [paths]}}）を files へ当て、{kind: {id}} を返す。呼び出し側が自分で作った JSON も渡せる。"""
    inferred = data.get("inferred", {})
    by_path: dict[str, list[str]] = {}
    for target, paths in inferred.items():
        for path in paths:
            by_path.setdefault(path, []).append(target)
    for f in files:
        f.inferred = sorted(by_path.get(f.path, []))
    return {kind: set(values) for kind, values in data.get("ids", {}).items()}


def split_target(target: str) -> tuple[str, str]:
    kind, sep, rest = target.partition(":")
    if sep and kind in KNOWN_KINDS:
        return kind, rest.strip()
    return "file", target.strip()


def orphans(root: Path, files: list[TestFile], ids: dict[str, set[str]]) -> list[tuple[str, str, str]]:
    """対象が実在しない（path, 対象, 理由）。ids の無い kind は照合しない。"""
    out = []
    for f in files:
        for target in f.targets:
            kind, value = split_target(target)
            if kind == "file":
                if not any(Path(p).exists() for p in glob.glob(str(root / value), recursive=True)) and not os.path.exists(root / value):     # 説明の文が続いて長すぎる名前でも落ちない
                    out.append((f.path, target, "ファイルが無い"))
            elif kind in ids and value not in ids[kind]:
                out.append((f.path, target, f"{kind} の一覧に無い（消えた・改名した）"))
    return out


def unchecked(files: list[TestFile], ids: dict[str, set[str]]) -> int:
    n = 0
    for f in files:
        for target in f.targets:
            kind, _ = split_target(target)
            if kind != "file" and kind not in ids:
                n += 1
    return n


def coverage(files: list[TestFile], ids: dict[str, set[str]], kind: str = "feature") -> list[dict]:
    """機能ごとの試験の数。declared＝対象に書いた、inferred＝コードから推定（ids_command）。"""
    rows = {i: {"id": i, "declared": [], "inferred": []} for i in sorted(ids.get(kind, ()))}
    for f in files:
        for target in f.targets:
            k, value = split_target(target)
            if k == kind and value in rows:
                rows[value]["declared"].append(f.path)
        for target in f.inferred:
            k, value = split_target(target)
            if k == kind and value in rows and f.path not in rows[value]["declared"]:
                rows[value]["inferred"].append(f.path)
    return list(rows.values())


_STRIP = re.compile(r"[\s、。，．・,.:;：；（）()「」『』\[\]【】①②③④⑤⑥⑦⑧⑨⑩\-—–/`\"']+")


def _grams(text: str) -> set[str]:
    flat = _STRIP.sub("", text.lower())
    return {flat[i:i + 2] for i in range(len(flat) - 1)} if len(flat) > 1 else set()


def similarity(a: set[str], b: set[str]) -> float:
    return len(a & b) / len(a | b) if a and b else 0.0


def dupes(files: list[TestFile], threshold: float = 0.5) -> list[dict]:
    """重複の候補（試験ファイルの組）。目的の文の近さ（文字の 2 つ組）を、同じ対象なら緩めて見る。
    宣言した対象が同じ: threshold の 0.6 倍・推定の機能だけ同じ: 0.7 倍・対象が違う: threshold。評価の文が近いときも候補。候補だけで、消すのは人が決める。"""
    info = []
    for f in files:
        if f.purpose:
            info.append((f, _grams(f.purpose), _grams(f.evaluation), set(f.targets), set(f.inferred)))
    out = []
    for (a, pa, ea, da, ia), (b, pb, eb, db, ib) in combinations(info, 2):
        sp = similarity(pa, pb)
        se = similarity(ea, eb) if len(ea) >= 12 and len(eb) >= 12 else 0.0
        shared_d, shared_i = sorted(da & db), sorted(ia & ib)
        need = threshold * (0.6 if shared_d else 0.7 if shared_i else 1.0)
        reasons = []
        score = 0.0
        if sp >= need:
            reasons.append(f"目的が近い {sp:.2f}")
            score = sp
        if se >= max(threshold, 0.6):
            reasons.append(f"評価が近い {se:.2f}")
            score = max(score, se)
        if not reasons:
            continue
        if shared_d:
            reasons.append("同じ対象: " + ", ".join(shared_d[:3]))
            score += 0.15
        elif shared_i:
            reasons.append("同じ機能（推定）: " + ", ".join(shared_i[:3]))
            score += 0.05
        out.append({"a": a.path, "b": b.path, "score": round(score, 3), "reasons": reasons})
    out.sort(key=lambda r: (-r["score"], r["a"], r["b"]))
    return out


def summary(files: list[TestFile], ids: dict[str, set[str]], root: Path) -> dict:
    """診断・要約へ渡す数（ノイズにしない。数だけ）。"""
    bad = orphans(root, files, ids)
    return {"files": len(files), "tests": sum(len(f.tests) for f in files), "unfilled": sum(1 for f in files if not f.purpose),
            "informal": sum(1 for f in files if f.implicit), "no_targets": sum(1 for f in files if not f.targets),
            "orphans": len(bad)}
