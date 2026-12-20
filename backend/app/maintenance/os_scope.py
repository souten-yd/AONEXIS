"""変更を「共通・Linux・Mac」に分け、Release が両方の OS を扱っているかを確かめる。

    ./deck.sh os-scope [--base <ref>] [--head <ref>]     変更の区分（PR の本文に貼る形）
    ./deck.sh os-scope --notes <ファイル> [--base <ref>]  Release ノートの検査（不合格なら終了コード 1）

目的と根拠: 2026-12-20 利用者「Mac 用の変更と共通用の変更、Linux 用の変更がわかるようにし、リリースする際も Linux と
Mac でリリースしてほしい。これをルールとして」。決まりの本文は AGENTS.md「変更は共通・Linux・Mac に分け、両方の OS で
リリースする」。

- 区分はファイルの場所で決める（config/os-scope.json）。当たらないものは共通。
- 共通のファイルに OS 固有の語（systemctl・/proc・launchctl など）を足した行は「窓口へ移す候補」として出す（止めない）。
- 変更の取り出しと場所の照合は change_policy のものを使う（危険度の区分とは別の軸。どちらか一方で他方を代えない）。
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

from app.maintenance import change_policy

RULES = change_policy.POLICY_DIR.parent / "os-scope.json"
REPO_ROOT = RULES.parents[1]
COMMON = "common"
HEADINGS = {COMMON: "共通", "linux": "Linux", "macos": "Mac"}
NOT_READY = "準備中"
VERIFIED = re.compile(r"^\s*-\s*検証[:：]\s*\S", re.MULTILINE)
# 共通の語の検査は実行されるコードだけに当てる（文書・試験は OS の命令の名前を当然含む）。
_CODE = (".py", ".sh", ".ts", ".tsx", ".mjs", ".js")


def load(path: Path = RULES) -> dict:
    rules = json.loads(path.read_text(encoding="utf-8"))
    for area in rules["areas"].values():
        area["_paths"] = [change_policy._glob(pattern) for pattern in area["paths"]]
    rules["_words"] = {name: re.compile("|".join(words)) for name, words in rules["os_words"].items()}
    return rules


def area_of(rules: dict, path: str) -> str:
    return next((name for name, area in rules["areas"].items() if any(p.match(path) for p in area["_paths"])), COMMON)


def _added(repo: Path, base: str, head: str) -> dict[str, list[str]]:
    """ファイルごとの、足した行だけ（消した行は移行の成果なので数えない）。"""
    files: dict[str, list[str]] = {}
    current = None
    for line in change_policy._git(repo, "diff", "-U0", "--no-color", "--no-renames", f"{base}...{head}").splitlines():
        if line.startswith("diff --git "):
            current = line.split(" b/", 1)[-1]
            files.setdefault(current, [])
        elif current and line.startswith("+") and not line.startswith("+++"):
            files[current].append(line[1:])
    return files


def scope(repo: str | Path, base: str, head: str = "HEAD", rules: dict | None = None) -> dict:
    rules = rules or load()
    areas: dict[str, list[str]] = {name: [] for name in HEADINGS}
    leaks: list[str] = []
    for path, lines in sorted(_added(Path(repo), base, head).items()):
        area = area_of(rules, path)
        areas[area].append(path)
        # 窓口そのもの（app/platforms の口）は、閉じ込める相手の名前を説明に書くので見ない。
        if area == COMMON and path.endswith(_CODE) and "/tests/" not in path and not path.startswith(("tools/", "backend/app/platforms/")):
            text = "\n".join(lines)
            leaks += [f"{path}（{HEADINGS[name]}）" for name, words in rules["_words"].items() if words.search(text)]
    return {"areas": areas, "leaks": leaks, "label": "".join(f"[{HEADINGS[n]}]" for n, paths in areas.items() if paths)}


def render(result: dict) -> str:
    lines = [f"区分: {result['label'] or '変更なし'}"]
    for name, paths in result["areas"].items():
        lines += ["", f"### {HEADINGS[name]}（{len(paths)} 件）", *([f"- `{path}`" for path in paths] or ["- 変更なし"])]
    if result["leaks"]:
        lines += ["", "### 確認: 共通のコードに OS 固有の語を足しています（app/platforms の窓口へ移せないか見る）",
                  *[f"- `{item}`" for item in result["leaks"]]]
    return "\n".join(lines)


def _sections(text: str) -> dict[str, str]:
    parts = re.split(r"^##[ \t]+(.+?)[ \t]*$", text, flags=re.MULTILINE)
    return {title: body.strip() for title, body in zip(parts[1::2], parts[2::2])}


def check_notes(text: str, repo: str | Path = REPO_ROOT, rules: dict | None = None, changed: dict | None = None) -> list[str]:
    """Release ノートの問題の一覧（空なら合格）。changed は scope() の areas。"""
    rules = rules or load()
    sections = _sections(text)
    problems = [f"「## {title}」の節がありません（変更が無いときも「変更なし」と書く）"
                for title in HEADINGS.values() if not sections.get(title)]
    for name, area in rules["areas"].items():
        title, body = HEADINGS[name], sections.get(HEADINGS[name], "")
        if not body:
            continue
        missing = [path for path in area["requires"] if not (Path(repo) / path).is_file()]
        if missing:
            if NOT_READY not in body:
                problems.append(f"{title}: 導入に要るファイルが無いのでリリースできません（{', '.join(missing)}）。「{NOT_READY}」と書く")
        elif NOT_READY in body:
            problems.append(f"{title}: 導入の仕組みがあるので「{NOT_READY}」にはできません")
        elif not VERIFIED.search(body):
            problems.append(f"{title}: 「- 検証: …」の行がありません（{title} の実機で確かめた内容を書く）")
    for name, paths in (changed or {}).items():
        if paths and re.fullmatch(r"-?\s*変更なし[。.]?", sections.get(HEADINGS[name], "").splitlines()[0] if sections.get(HEADINGS[name]) else ""):
            problems.append(f"{HEADINGS[name]}: 変更が {len(paths)} 件あるのに「変更なし」と書いています")
    return problems


def main(argv: list[str]) -> int:
    import argparse

    parser = argparse.ArgumentParser(prog="deck.sh os-scope")
    parser.add_argument("--base", help="比べる元。Release では前の Release のタグ（既定 origin/main）")
    parser.add_argument("--head", default="HEAD")
    parser.add_argument("--notes", type=Path, help="Release ノートを検査する")
    args = parser.parse_args(argv)
    try:
        result = scope(REPO_ROOT, args.base or "origin/main", args.head) if args.base or not args.notes else None
        if not args.notes:
            print(render(result))
            return 0
        problems = check_notes(args.notes.read_text(encoding="utf-8"), changed=result and result["areas"])
    except (change_policy.PolicyError, OSError, ValueError, subprocess.TimeoutExpired) as exc:
        print(f"エラー: {exc}", file=sys.stderr)
        return 1
    print("\n".join([*(f"[不合格] {item}" for item in problems), "不合格（Release しない）" if problems else "合格"]))
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
