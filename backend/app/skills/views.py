"""担い手へ渡す「見え方」（Papercraft を箱で動かす。設計書 3 章・段 5）。

導入した本体（`versions/<id>/<版>/`）は上流のままで、ハッシュの照合の対象。ここはそこから **作り直せる写し**を
`<data>/skills/views/<id>/<鍵>/` に作り、OpenCode と箱へはこの写しを渡す。写しは本体と管理領域の部品（three.js）だけから決まる:

- 3D の雛形（`assets/templates/**/*.html`）の import map が指す CDN の three.js を、同梱の `assets/vendor/three/` への相対パスに差し替える。
- `SKILL.md` の先頭（frontmatter の後）に、置き場の three.js と、capture.py が使えないときの案内を足す。
- `assets/vendor/three/` に three.module.js・three.core.js・LICENSE を置く（読み取り専用）。

比べた案: ① 本体を書き換える（ハッシュの照合が壊れ、更新の差分も汚れる。却下）／② 案内の文だけ足す（雛形の CDN の行が残り、
弱いモデルは従わずに箱で読み込み失敗になる）／③ 箱の許可リストに cdn.jsdelivr.net を足す（利用者の決定で不可）／
④ この写し（本体は無傷・雛形は置き場を指す・案内も足す）を採る。鍵は本体のハッシュ＋部品のハッシュ＋この仕組みの版なので、
three.js を更新・戻したときは別の写しができ、古い写しは消える。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import tempfile
from pathlib import Path

from app.config import data_dir
from app.skills import assets

VIEW_FORMAT = "1"
_IMPORT = re.compile(r'("three"\s*:\s*")https://cdn\.jsdelivr\.net/npm/three@[0-9][0-9A-Za-z.\-]*/build/three\.module\.js(")')
VENDOR = Path("assets") / "vendor" / "three"


class ViewError(RuntimeError):
    pass


def _root() -> Path:
    base = data_dir().resolve() / "skills"
    if base.is_symlink() or base.resolve() != base:
        raise ViewError("skill管理先をsymlinkにはできません")
    return base / "views"


def key(tree_sha256: str, asset_sha256: str) -> str:
    return hashlib.sha256(f"{VIEW_FORMAT}\0{tree_sha256}\0{asset_sha256}".encode()).hexdigest()[:20]


def _note(version: str, tested: str) -> str:
    warn = "" if version == tested else (f"\n> This is three.js {version}, newer than the r{tested.split('.')[1]} this skill was tested with; "
                                        "if something renders wrongly, ask the user to roll the part back in Settings > Skills.\n")
    return (
        "\n> **ControlDeck: offline three.js.** The sandbox has no network, so this copy of the skill does not load three.js from a CDN.\n"
        f"> three.js {version} is at `assets/vendor/three/three.module.js` (with `three.core.js` beside it: keep them together, read-only).\n"
        "> The templates' import map already points `\"three\"` there (`../../vendor/three/three.module.js`, next to `\"papercraft/\": \"../../\"`).\n"
        "> When you build in your own folder, copy `assets/vendor/three/` next to the copied `lib/` and point the import map's `\"three\"` at it;\n"
        "> never use a `cdn.jsdelivr.net` URL (it cannot load here). `capture.py` needs Python Playwright, Chrome and ffmpeg: if\n"
        "> `python3 -c \"import playwright\"` fails here, capture.py is not available in this environment; check the page with the\n"
        "> control_deck.ui_check tool instead and do not try to install anything.\n" + warn
    )


def _insert_note(text: str, note: str) -> str:
    match = re.match(r"---\r?\n.*?\r?\n---\r?\n", text, re.S)
    if not match:
        raise ViewError("SKILL.md に frontmatter がありません")
    return text[:match.end()] + note + text[match.end():]


def _build(source: Path, target: Path, files: dict[str, bytes], version: str, tested: str) -> None:
    shutil.copytree(source, target / source.name, symlinks=True)
    skill = target / source.name
    rewritten = 0
    for page in sorted((skill / "assets").rglob("*.html")):
        text = page.read_text(encoding="utf-8")
        relative = os.path.relpath(skill / VENDOR / "three.module.js", page.parent).replace(os.sep, "/")
        new, count = _IMPORT.subn(lambda m: f"{m.group(1)}{relative}{m.group(2)}", text)
        if count:
            page.write_text(new, encoding="utf-8")
            rewritten += count
    if not rewritten:
        raise ViewError("雛形の three.js の読み込み先（import map）が見つかりません。この版の Papercraft には合いません")
    for path in (p for ext in ("*.html", "*.js") for p in (skill / "assets").rglob(ext)):
        if "cdn.jsdelivr.net" in path.read_text(encoding="utf-8", errors="replace"):
            raise ViewError(f"CDN を読む所が残っています: {path.relative_to(skill)}")
    document = skill / "SKILL.md"
    document.write_text(_insert_note(document.read_text(encoding="utf-8"), _note(version, tested)), encoding="utf-8")
    vendor = skill / VENDOR
    vendor.mkdir(parents=True)
    for name, data in files.items():
        (vendor / name).write_bytes(data)
    for path in skill.rglob("*"):
        if path.is_file() and not path.is_symlink():
            os.chmod(path, 0o555 if path.stat().st_mode & 0o111 else 0o444)    # 読み取り専用（箱へ写してもそのまま）


def ensure(skill_id: str, version_dir: Path, tree_sha256: str, source_name: str, asset: str) -> Path:
    """渡す写しの置き場（`<id>/<鍵>/`。中に `<source_name>/SKILL.md`）。無ければ作る。部品が使えないときは ViewError。"""
    try:
        files, record = assets.current_files(asset)
    except assets.AssetError as exc:
        raise ViewError(str(exc)) from exc
    source = version_dir / source_name
    if not (source / "SKILL.md").is_file():
        raise ViewError("導入した本体に SKILL.md がありません")
    spec = assets.SPECS[asset]
    name = key(tree_sha256, assets.combined_sha256(asset))
    parent = _root() / skill_id
    target = parent / name
    if target.is_dir() and (target / source_name / VENDOR / "three.module.js").is_file():
        return target
    parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=".view-", dir=parent))
    try:
        _build(source, staging, files, str(record["version"]), spec.tested_version)
        shutil.rmtree(target, ignore_errors=True)
        staging.replace(target)
    except (OSError, ViewError):
        shutil.rmtree(staging, ignore_errors=True)
        raise
    (parent / f"{name}.json").write_text(json.dumps({"tree_sha256": tree_sha256, "asset_version": record["version"]}), encoding="utf-8")
    for old in parent.iterdir():            # 古い写しは回収する（作り直せるので残さない）
        if old.name not in (name, f"{name}.json"):
            shutil.rmtree(old, ignore_errors=True) if old.is_dir() else old.unlink(missing_ok=True)
    return target


def remove(skill_id: str) -> None:
    shutil.rmtree(_root() / skill_id, ignore_errors=True)
