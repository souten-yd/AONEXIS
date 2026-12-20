"""変更の OS の区分（共通・Linux・Mac）と、Release ノートの検査。

目的: どの変更がどの OS に効くかが機械的に決まり、片方の OS を忘れた Release が止まること。
評価: 場所の区分・OS 固有の語の指摘・ノートの不足の指摘が期待どおりであること。
対象: feature:self-update, file:backend/app/maintenance/os_scope.py
根拠: 2026-12-20 利用者「Mac 用・共通用・Linux 用の変更がわかるようにし、リリースも Linux と Mac で」。
"""
import pytest

from app.maintenance import os_scope
from tests.test_change_policy import _repo

GOOD = "## 共通\n- 直した\n\n## Linux\n- 変更なし\n- 検証: Ubuntu の実機で起動と画面\n\n## Mac\n- 変更なし\n- 検証: Mac mini で起動と画面\n"


def _tree(tmp_path, *, mac: bool):
    paths = ["deploy/systemd/control-deck-web.service.in"] + (["deploy/macos/install.sh"] if mac else [])
    for path in paths:
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / path).write_text("x")
    return tmp_path


@pytest.mark.parametrize("path, area", [
    ("backend/app/platforms/linux.py", "linux"),
    ("backend/app/platforms/macos.py", "macos"),
    ("backend/app/platforms/base.py", "common"),
    ("deploy/systemd/control-deck-web.service.in", "linux"),
    ("deploy/macos/install.sh", "macos"),
    ("frontend/src/pages/Home.tsx", "common"),
])
def test_files_are_sorted_by_place(path, area):
    assert os_scope.area_of(os_scope.load(), path) == area


def test_a_change_shows_every_os_it_touches_and_points_out_os_words_in_common_code(tmp_path):
    base = _repo(tmp_path, {"backend/app/platforms/macos.py": "x = 1", "backend/app/a.py": 'run(["systemctl"])',
                            "backend/app/platforms/base.py": "# systemctl",
                            "docs/a.md": "systemctl", "backend/tests/test_a.py": "systemctl"})
    result = os_scope.scope(tmp_path, base)
    assert result["label"] == "[共通][Mac]"
    assert result["leaks"] == ["backend/app/a.py（Linux）"]
    assert "### Linux（0 件）\n- 変更なし" in os_scope.render(result)


def test_moving_os_words_out_of_common_code_is_not_pointed_out(tmp_path):
    _repo(tmp_path, {"backend/app/a.py": 'run(["systemctl"])'})
    import subprocess
    (tmp_path / "backend/app/a.py").write_text("host.service()")
    subprocess.run(["git", "-c", "user.email=a@b.invalid", "-c", "user.name=t", "commit", "-qam", "move"], cwd=tmp_path, check=True)
    assert os_scope.scope(tmp_path, "HEAD~1")["leaks"] == []


def test_notes_for_both_os_pass(tmp_path):
    assert os_scope.check_notes(GOOD, _tree(tmp_path, mac=True)) == []


@pytest.mark.parametrize("notes, word", [
    (GOOD.split("## Mac")[0], "「## Mac」の節がありません"),
    (GOOD.replace("- 検証: Mac mini で起動と画面\n", ""), "Mac: 「- 検証"),
    (GOOD.replace("- 検証: Mac mini で起動と画面", "- 準備中"), "Mac: 導入の仕組みがある"),
])
def test_notes_that_forget_an_os_fail(tmp_path, notes, word):
    problems = os_scope.check_notes(notes, _tree(tmp_path, mac=True))
    assert len(problems) == 1 and word in problems[0]


def test_mac_can_only_be_in_preparation_until_it_can_be_installed(tmp_path):
    tree = _tree(tmp_path, mac=False)
    assert "リリースできません" in os_scope.check_notes(GOOD, tree)[0]
    assert os_scope.check_notes(GOOD.replace("- 検証: Mac mini で起動と画面", "- 準備中"), tree) == []


def test_notes_cannot_say_no_change_when_there_is_one(tmp_path):
    problems = os_scope.check_notes(GOOD, _tree(tmp_path, mac=True), changed={"common": ["a"], "linux": ["b"], "macos": []})
    assert problems == ["Linux: 変更が 1 件あるのに「変更なし」と書いています"]


def test_no_two_files_differ_only_in_letter_case():
    """大文字小文字だけが違う名前を作らない。macOS の標準のディスクは区別せず、RuntimeSettings.tsx と runtimeSettings.ts の
    取り違えで画面のビルドが落ちた（2026-12-20。Linux では通るので気づけなかった）。拡張子だけの違いも import で取り違える。"""
    import subprocess
    from collections import defaultdict

    listed = subprocess.run(["git", "ls-files", "-z"], cwd=os_scope.REPO_ROOT, capture_output=True, text=True, check=False)
    if listed.returncode:
        pytest.skip("git の作業場所ではない")
    names: dict[str, set[str]] = defaultdict(set)
    for path in filter(None, listed.stdout.split("\0")):
        stem = path.rsplit(".", 1)[0] if path.endswith((".ts", ".tsx", ".mjs", ".js", ".jsx", ".py")) else path
        names[stem.lower()].add(stem)
    assert [sorted(found) for found in names.values() if len(found) > 1] == []
