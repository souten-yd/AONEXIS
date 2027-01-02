"""目的: 控えへ写す物・写さない物の一覧（standby/manifest.py）に、data の下へ書くコードの全部が載っていること。載っていない物は、交代したとき黙って失われる。
評価: 本体のコードから data_dir() / "…" の道を全部集め、一覧に無い道が 1 つも無い。守る物（鍵・つないだ機械・Add-on の記録）は写さない側にある。相手から届いた道で外へ出られない。作り直せる物は送らない。
対象: feature:standby, file:backend/app/standby/manifest.py
根拠: 2026-12-28 利用者「推論PCはAoNexisのミラーとして稼働させて、主要機能をMACの代わりに代替できるようにしたい」。docs/design-standby.md。
"""
from __future__ import annotations

import ast
from pathlib import Path

import pytest

from app.standby import manifest

APP = Path(manifest.__file__).parents[1]


def _is_data(node: ast.expr, held: frozenset[str] = frozenset()) -> bool:
    """data_dir() か、それを入れた変数（held）か。"""
    if not isinstance(node, ast.Call):
        return isinstance(node, ast.Name) and node.id in held
    call = node.func
    name = call.id if isinstance(call, ast.Name) else call.attr if isinstance(call, ast.Attribute) else ""
    if name in ("data_dir", "_data_dir"):
        return True
    if isinstance(call, ast.Attribute) and name in ("resolve", "expanduser", "absolute"):
        return _is_data(call.value)
    return isinstance(call, ast.Name) and name in ("Path", "str", "normalize") and bool(node.args) and _is_data(node.args[0])


def _parts(node: ast.expr, names: dict[str, str], held: frozenset[str]) -> list[str | None] | None:
    """data_dir() / "a" / 変数 → ["a", None]。data_dir() から始まらない式は None。"""
    if _is_data(node, held):
        return []
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
        left, added = _parts(node.left, names, held), [node.right]
    elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "joinpath":
        left, added = _parts(node.func.value, names, held), node.args
    else:
        return None
    return None if left is None else left + [
        part.value if isinstance(part, ast.Constant) and isinstance(part.value, str) else names.get(part.id) if isinstance(part, ast.Name) else None for part in added]


def _places() -> dict[str, set[str]]:
    found: dict[str, set[str]] = {}
    for file in APP.rglob("*.py"):
        tree = ast.parse(file.read_text(encoding="utf-8"))
        names = {target.id: node.value.value for node in tree.body if isinstance(node, ast.Assign | ast.AnnAssign) and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str)
                 for target in (node.targets if isinstance(node, ast.Assign) else [node.target]) if isinstance(target, ast.Name)}
        held = frozenset(target.id for node in ast.walk(tree) if isinstance(node, ast.Assign) and _is_data(node.value) for target in node.targets if isinstance(target, ast.Name))
        for node in ast.walk(tree):
            known = []
            for part in (_parts(node, names, held) if isinstance(node, ast.expr) else None) or []:
                if part is None:
                    break
                known += part.split("/")
            if known:
                found.setdefault("/".join(known), set()).add(file.relative_to(APP).as_posix())
    return found


def test_every_place_under_data_has_a_rule():
    """data の下に新しい物を足したら、写すか写さないかを manifest.py に書くまで、この試験が落ちる。"""
    places = _places()
    assert len(places) > 100 and "control-deck.db" not in manifest.unknown()
    missing = {path: sorted(files) for path, files in places.items() if not manifest.classify(path) and not manifest.parent(path)}
    assert not missing, f"standby/manifest.py に行を足してください（写す物か、機械ごとの物か）: {missing}"


@pytest.mark.parametrize("path, kind", [
    ("control-deck.db", "db"), ("control-deck.db-wal", "db"), ("knowledge/general.sqlite3", "db"), ("knowledge/graphs/a.sqlite3", "db"), ("rag/chat-1.db", "db"),
    ("knowledge/blobs/ab/" + "a" * 64, "files"), ("chat-uploads/x/資料.pdf", "files"), ("@projects/試し/main.py", "files"), ("news/settings.json", "files"),
    ("secret.key", "key"), ("knowledge-storage.json", "aside"),
    ("addon-token.key", "own"), ("secret-previous.key", "own"), ("nodes.json", "own"), ("llm-gateway.json", "own"), ("feature-data/media-forge/state.db", "own"), ("addon-lending/borrowers.json", "own"), ("addon-borrow.json", "own"), ("addon-borrow.json.lock", "own"),
    ("ai-commander/teams.json", "own"), ("ai-commander/settings.json", "files"), ("integrations/opencode/settings.json", "own"), ("integrations/opencode/reports/a.md", "files"),
    ("board/cli-events.json", "own"), ("board/settings.json", "files"), ("known-hosts.json", "own"), ("standby/permits.json", "own"), ("models/a.gguf", "own"), ("project-lab/live/a", "own"),
])
def test_rules_choose_the_right_side(path, kind):
    """鍵・許可・つないだ機械・Add-on の記録は機械ごと。会話・知識・Project Lab は写す。"""
    assert manifest.classify(path).kind == kind


@pytest.mark.parametrize("path", [
    "../control-deck.db", "/etc/passwd", "knowledge/../secret.key", "chat-uploads/../../x", "chat-uploads//x", "chat-uploads/a\nb", "chat-uploads/a\\b", "secret.key", "nodes.json", "standby/swap.json",
    "standby.json", "knowledge-storage.json", "control-deck.db-wal", "まだ無い物", "@projects", "@projects/.aonexis-standby/next/x", "@projects/../data/secret.key", "news/settings.json/x", "chat-uploads/" + "あ" * 90,
])
def test_paths_from_the_other_machine_stay_inside(path):
    """相手が送ってきた道は、写す物の行に当たり、外へ出ない物だけを受ける。"""
    assert not manifest.safe(path)


def test_sources_skip_links_and_rebuilt_folders(tmp_path, monkeypatch):
    """リンクの先・作り直せるフォルダ・途中のファイルは送らない。-wal は本体の写しに含まれるので並べない。"""
    data, projects = tmp_path / "data", tmp_path / "CodeDEV"
    monkeypatch.setattr(manifest, "data_dir", lambda: data)
    monkeypatch.setattr(manifest, "codedev_dir", lambda: projects)
    monkeypatch.setattr(manifest, "main_db", lambda: data / "control-deck.db")
    for name in ("data/control-deck.db", "data/control-deck.db-wal", "data/chat-uploads/a/1.txt", "data/chat-uploads/a/2.txt.part", "data/nodes.json", "data/secret.key", "CodeDEV/app/src/main.rs",
                 "CodeDEV/app/.env", "CodeDEV/app/.git/HEAD", "CodeDEV/app/node_modules/x/index.js", "CodeDEV/app/target/CACHEDIR.TAG", "CodeDEV/app/target/debug/app", "CodeDEV/.aonexis-standby/kept/1/a"):
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text("x")
    (data / "chat-uploads" / "a" / "link").symlink_to(tmp_path)
    (data / "知らない物").write_text("x")
    assert {path for path, _, _ in manifest.sources([])} == {"control-deck.db", "chat-uploads/a/1.txt", "@projects/app/src/main.rs", "@projects/app/.env", "@projects/app/.git/HEAD"}
    assert manifest.unknown() == ["知らない物"]
    (data / "project-lab").mkdir()
    (data / "project-lab/publish.json").write_text("{}")
    (data / "project-lab/settings.json").write_text("{}")
    assert {path for path, _, _ in manifest.sources([], projects=False)} == {"control-deck.db", "chat-uploads/a/1.txt", "project-lab/settings.json"}      # 写さない設定（既定）
