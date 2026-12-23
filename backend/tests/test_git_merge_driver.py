"""生成物・追記の記録の docs が、本物の git rebase でぶつからずに合流できること（.gitattributes と merge driver `regen`）。

目的と根拠: 2026-11-29、docs/test-catalog.md・ROUTE-MAP.md・FEATURE-MAP.md（生成物）と implementation-status.md・ISSUES.md
（先頭への追記）が rebase のたびにぶつかり、手で「main の版を取って作り直す」を 10 回以上した。一時のリポジトリで、2 つの枝が
同じ行を変えてぶつかる状況を本物の rebase で作り、driver で自動で解けること（driver が無ければぶつかること）を確かめる。
"""
import subprocess
from pathlib import Path

from app.maintenance import git_merge

REPO = Path(__file__).resolve().parents[2]
GENERATED = ("docs/test-catalog.md", "docs/ROUTE-MAP.md", "docs/ROUTE-MAP-MACOS.md", "docs/FEATURE-MAP.md")


def _git(repo: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=check)


def _commit(repo: Path, message: str) -> None:
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", message)


def _scenario(tmp_path: Path, *, register: bool) -> tuple[Path, subprocess.CompletedProcess]:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "t@example.invalid")
    _git(repo, "config", "user.name", "t")
    (repo / ".gitattributes").write_text((REPO / ".gitattributes").read_text(encoding="utf-8"), encoding="utf-8")
    (repo / "docs").mkdir()
    for path in GENERATED:
        (repo / path).write_text("# 生成物\n\n- a\n- b\n- c\n", encoding="utf-8")
    for path in ("docs/implementation-status.md", "docs/ISSUES.md"):
        (repo / path).write_text("# 記録\n\n## 古い節\n- x\n", encoding="utf-8")
    _commit(repo, "base")
    if register:
        git_merge.register(repo)
    _git(repo, "checkout", "-q", "-b", "feature")
    for path in GENERATED:
        (repo / path).write_text("# 生成物\n\n- a\n- feature の行\n- c\n", encoding="utf-8")
    for path in ("docs/implementation-status.md", "docs/ISSUES.md"):
        (repo / path).write_text("# 記録\n\n## 枝の節\n- f\n\n## 古い節\n- x\n", encoding="utf-8")
    _commit(repo, "feature")
    _git(repo, "checkout", "-q", "main")
    for path in GENERATED:
        (repo / path).write_text("# 生成物\n\n- a\n- main の行\n- c\n", encoding="utf-8")
    for path in ("docs/implementation-status.md", "docs/ISSUES.md"):
        (repo / path).write_text("# 記録\n\n## main の節\n- m\n\n## 古い節\n- x\n", encoding="utf-8")
    _commit(repo, "main")
    _git(repo, "checkout", "-q", "feature")
    return repo, _git(repo, "rebase", "main", check=False)


def test_rebase_with_driver_resolves_generated_docs_and_keeps_both_appended_records(tmp_path):
    repo, result = _scenario(tmp_path, register=True)
    assert result.returncode == 0, result.stdout + result.stderr
    assert _git(repo, "status", "--porcelain").stdout == ""
    for path in GENERATED:    # ぶつかったら main 側（rebase の自分側）の版。衝突の印は残らない
        text = (repo / path).read_text(encoding="utf-8")
        assert "main の行" in text and "feature の行" not in text and "<<<<" not in text
    for path in ("docs/implementation-status.md", "docs/ISSUES.md"):    # 追記は両方残る
        text = (repo / path).read_text(encoding="utf-8")
        assert "main の節" in text and "枝の節" in text and "古い節" in text and "<<<<" not in text


def test_rebase_without_driver_conflicts_on_generated_docs(tmp_path):
    # 対照: driver が未登録なら生成物でぶつかる（登録が要る理由。dev-check が未登録を案内する）
    repo, result = _scenario(tmp_path, register=False)
    assert result.returncode != 0
    assert "CONFLICT" in result.stdout


def test_driver_merges_cleanly_when_only_one_side_changed(tmp_path):
    # 片側だけの変更は普通の 3 方向の合流で、変更が消えない（自分側へ戻すのは、ぶつかったときだけ）
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "t@example.invalid")
    _git(repo, "config", "user.name", "t")
    (repo / ".gitattributes").write_text("docs/g.md merge=regen\n", encoding="utf-8")
    (repo / "docs").mkdir()
    (repo / "docs/g.md").write_text("1\n2\n3\n4\n5\n6\n7\n8\n", encoding="utf-8")
    _commit(repo, "base")
    git_merge.register(repo)
    _git(repo, "checkout", "-q", "-b", "feature")
    (repo / "docs/g.md").write_text("1\n2\n3\n4\n5\n6\n7\n8\nfeature\n", encoding="utf-8")
    _commit(repo, "feature")
    _git(repo, "checkout", "-q", "main")
    (repo / "docs/g.md").write_text("main\n1\n2\n3\n4\n5\n6\n7\n8\n", encoding="utf-8")
    _commit(repo, "main")
    _git(repo, "checkout", "-q", "feature")
    assert _git(repo, "rebase", "main", check=False).returncode == 0
    assert (repo / "docs/g.md").read_text(encoding="utf-8") == "main\n1\n2\n3\n4\n5\n6\n7\n8\nfeature\n"


def test_register_and_configured(tmp_path):
    repo = tmp_path / "r"
    repo.mkdir()
    _git(repo, "init", "-q")
    assert git_merge.configured(repo) is False
    git_merge.register(repo)
    assert git_merge.configured(repo) is True


def test_gitattributes_points_every_generated_doc_at_the_driver():
    attrs = (REPO / ".gitattributes").read_text(encoding="utf-8")
    for path in GENERATED:
        assert f"{path} merge={git_merge.DRIVER_NAME}" in attrs
    assert "docs/implementation-status.md merge=union" in attrs and "docs/ISSUES.md merge=union" in attrs
