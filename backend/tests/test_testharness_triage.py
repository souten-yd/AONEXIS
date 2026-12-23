"""テスト管理ハーネス（tools/testharness。段 T2）の失敗の振り分け・失敗の台帳・関門の判定を守る。

目的: ① 失敗が「揺れ（流し直しで通る）・前から（main でも落ちる）・この変更で新しく落ちた」に正しく分かれる ② 失敗の台帳の状態
（new → triaged → quarantined → fixed）が移り、同じ指紋がまた落ちたら開き直す ③ 関門が「新しく落ちた 0・揺れの新顔 0・期限切れの隔離 0」で
合否を決め、期限内の前からの失敗・隔離中のものは通す ④ main の結果が無いときは判定できず（不合格）待ちに積み、`run --base` で main を流すと判定できる
⑤ `status --json` が ControlDeck の読む形で出る。一時の置き場の小さな git リポジトリで流す（ControlDeck に依存しない汎用の作りを守る）。
評価: 3 つの失敗が正しい分類になる・各状態の移りが台帳に出る・関門の終了コードが 合格 0／不合格 1・fixed の指紋が再び落ちると new へ戻る。
対象: feature:self-update, file:tools/testharness/**, file:testharness.toml
根拠: 2026-12-01 利用者「テスト管理ハーネス」T2（docs/design-test-harness.md 2.3）。失敗を放置させず、関門を「全部合格」でなく「新しく落ちた 0」にするため。
"""
from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path

import pytest
from tests.machine import linux_only

TOOL = Path(__file__).resolve().parents[2] / "tools" / "testharness"
sys.path.insert(0, str(TOOL))

from testharness import cli, ledger, triage  # noqa: E402
from testharness.store import Store  # noqa: E402

TESTS = '''
from pathlib import Path
HERE = Path(__file__).parent

def test_flaky():
    state = HERE.parent / "flaky-state"
    first = not state.exists()
    state.write_text("x")
    assert not first, "flaky first try 17"

def test_prefail():
    assert False, "always broken 5"

def test_changed():
    assert (HERE / "mode.txt").read_text().strip() == "ok", "changed here 9"
'''


def git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "-C", str(repo), *args], check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path, monkeypatch):
    monkeypatch.setenv("TESTHARNESS_CORDON", "pgroup")
    root = tmp_path / "repo"
    (root / "t").mkdir(parents=True)
    (root / "t" / "test_s.py").write_text(TESTS)
    (root / "t" / "mode.txt").write_text("ok")
    store = tmp_path / "store"
    (root / "testharness.toml").write_text(
        f'[harness]\nrepo = "tri"\nstore = "{store}"\nscope_prefix = "thunit-"\ntmp_prefix = "thunit-tmp-"\n\n'
        '[suite.unit]\ncommand = ["{python}", "-m", "pytest", "-q", "-p", "no:cacheprovider", "--rootdir=.", "--junitxml={out}/j.xml"]\n'
        'result = "junit:{out}/j.xml"\n[suite.unit.rerun]\nmode = "ids"\n')
    git(root, "init", "-b", "main")
    git(root, "add", "-A")
    git(root, "commit", "-m", "base")
    return root


def run(repo: Path, *args: str) -> tuple[int, str]:
    import contextlib
    import io
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = cli.main(["--config", str(repo / "testharness.toml"), *args])
    return code, out.getvalue()


def conn_of(repo: Path):
    return ledger.connect(Store(repo.parent / "store"))


def failures(repo: Path) -> dict[str, dict]:
    conn = conn_of(repo)
    try:
        return {json.loads(r["case_ids"])[0].split("::")[-1]: dict(r) for r in conn.execute("SELECT * FROM failures")}
    finally:
        conn.close()


@linux_only("試験の道具 tools/testharness は /proc を読む")
def test_three_kinds_of_failure_are_told_apart_and_gate_follows(repo):
    """目的: 揺れ・前から（main でも落ちる）・この変更で新しく落ちた、の 3 つが分かれ、関門が新しい失敗と揺れの新顔で不合格になる。"""
    code, out = run(repo, "run", "--suite", "unit", "--timeout", "3")            # main 自身: prefail は「前から」、flaky は流し直しで通る
    rows = failures(repo)
    assert rows["test_flaky"]["classification"] == "flaky" and rows["test_prefail"]["classification"] == "pre_existing"
    assert "test_changed" not in rows
    assert code == 1 and out.strip().splitlines()[-1].startswith("判定: 不合格") and "揺れの新顔" in out
    assert run(repo, "triage", str(rows["test_flaky"]["id"]), "--owner", "me", "--note", "順序依存")[0] == 0
    code, out = run(repo, "gate")                                              # 前から（new のまま）と triage 済みの揺れだけ → 合格
    assert code == 0 and out.strip().splitlines()[-1].startswith("判定: 合格"), out
    # この変更で test_changed を壊す → main では通っていたので「新しく落ちた」
    git(repo, "checkout", "-b", "feature")
    (repo / "t" / "mode.txt").write_text("bad")
    git(repo, "commit", "-am", "break")
    code, out = run(repo, "run", "--suite", "unit", "--timeout", "3")
    rows = failures(repo)
    assert rows["test_changed"]["classification"] == "new_here" and rows["test_prefail"]["classification"] == "pre_existing"
    assert code == 1 and out.strip().splitlines()[-1].startswith("判定: 不合格") and "この変更で新しく落ちた 1 件" in out
    # 期限内の隔離は通す → 期限が切れると不合格 → fixed → また落ちたら new へ開き直す
    fid = rows["test_changed"]["id"]
    assert run(repo, "quarantine", str(fid), "--days", "7", "--reason", "調査中")[0] == 0
    assert run(repo, "gate")[0] == 0
    conn = conn_of(repo)
    conn.execute("UPDATE failures SET quarantine_until=? WHERE id=?", (time.time() - 60, fid))
    conn.commit()
    conn.close()
    code, out = run(repo, "gate")
    assert code == 1 and "期限切れの隔離 1 件" in out
    assert run(repo, "fixed", str(fid), "--commit", "abc123")[0] == 0
    assert failures(repo)["test_changed"]["status"] == "fixed"
    code, _ = run(repo, "run", "--suite", "unit", "--timeout", "3")            # まだ壊れている → 同じ指紋で開き直す
    row = failures(repo)["test_changed"]
    assert code == 1 and (row["status"], row["reopen_count"]) == ("new", 1)


@linux_only("試験の道具 tools/testharness は /proc を読む")
def test_unknown_without_base_result_is_pending_until_base_is_run(repo):
    """目的: main の結果が無いと新旧を判定できず（不合格・待ちに積む）、`run --base` で main を流すと判定できる。流す仕事は自動では流さない。"""
    git(repo, "checkout", "-b", "feature")
    (repo / "t" / "mode.txt").write_text("bad")
    git(repo, "commit", "-am", "break")
    code, out = run(repo, "run", "--suite", "unit", "--timeout", "3")
    rows = failures(repo)
    assert rows["test_changed"]["classification"] == "unknown" and code == 1
    assert "tests run --base" in out and out.strip().splitlines()[-1].startswith("判定: 不合格")
    conn = conn_of(repo)
    assert [p["suite"] for p in triage.pending(conn)] == ["unit"]
    assert conn.execute("SELECT COUNT(*) FROM runs WHERE branch='main'").fetchone()[0] == 0          # 自動では流していない
    conn.close()
    link = repo / "linked"
    (repo.parent / "outside").mkdir()
    (repo.parent / "outside" / "keep").write_text("x")
    link.symlink_to(repo.parent / "outside")
    toml = repo / "testharness.toml"
    toml.write_text(toml.read_text().replace("[harness]\n", '[harness]\nbase_links = ["linked"]\n', 1))
    code, out = run(repo, "run", "--base", "--suite", "unit", "--timeout", "3")
    assert code in (0, 1), out
    assert (repo.parent / "outside" / "keep").exists()                          # 借りた置き場の中身は消えない
    conn = conn_of(repo)
    assert not triage.pending(conn)
    assert conn.execute("SELECT COUNT(*) FROM runs WHERE branch='main' AND kind='base'").fetchone()[0] == 1
    conn.close()
    code, _ = run(repo, "run", "--suite", "unit", "--timeout", "3")
    assert failures(repo)["test_changed"]["classification"] == "new_here" and code == 1


@linux_only("試験の道具 tools/testharness は /proc を読む")
def test_gate_reclassifies_unknown_after_base_run(repo):
    """目的: main を流す前の実行で unknown だった失敗が、`run --base` の後の `tests gate` で新旧に判定し直される
    （振り分けは実行の直後に 1 度だけで、既存の実行の unknown が「main の結果が無い」のまま残っていた不具合の再現）。"""
    git(repo, "checkout", "-b", "feature")
    (repo / "t" / "mode.txt").write_text("bad")
    git(repo, "commit", "-am", "break")
    run(repo, "run", "--suite", "unit", "--timeout", "3")
    assert failures(repo)["test_changed"]["classification"] == "unknown"
    run(repo, "run", "--base", "--suite", "unit", "--timeout", "3")
    code, out = run(repo, "gate")
    rows = failures(repo)
    assert rows["test_changed"]["classification"] == "new_here" and rows["test_prefail"]["classification"] == "pre_existing"
    assert "判定できない" not in out and "main の結果が無く" not in out and code == 1
    conn = conn_of(repo)
    assert not triage.pending(conn)
    conn.close()


@linux_only("試験の道具 tools/testharness は /proc を読む")
def test_status_json_has_what_controldeck_reads(repo):
    """目的: `status --json` が最新の実行・新しい失敗・揺れの上位・隔離・放置・待ちを ControlDeck が読める形で返す。"""
    run(repo, "run", "--suite", "unit", "--timeout", "3")
    conn = conn_of(repo)
    conn.execute("UPDATE failures SET moved_at=? WHERE classification='pre_existing'", (time.time() - 4 * 86400,))
    conn.commit()
    conn.close()
    code, out = run(repo, "status", "--json")
    data = json.loads(out)
    assert code == 0 and data["latest_run"]["suite"] == "unit" and data["repo"] == "tri"
    assert [f["case_ids"][0].split("::")[-1] for f in data["stalled"]] == ["test_prefail"]
    assert [f["case_ids"][0].split("::")[-1] for f in data["flaky_top"]] == ["test_flaky"]
    assert data["stalled"][0]["artifacts"] and "quarantine_expired" in data and "quarantine_expiring" in data
    assert triage.status(conn_of(repo), now=time.time() + 100 * 86400)["stalled"]


@linux_only("試験の道具 tools/testharness は /proc を読む")
def test_triage_edits_are_validated(repo):
    """目的: 担当・メモ・理由・commit が無い操作と期限 0 以下の隔離は断り、状態を変えない。"""
    run(repo, "run", "--suite", "unit", "--timeout", "3")
    fid = failures(repo)["test_prefail"]["id"]
    assert run(repo, "triage", str(fid), "--owner", "me")[0] == 2
    assert run(repo, "quarantine", str(fid), "--days", "0", "--reason", "x")[0] == 2
    assert run(repo, "quarantine", str(fid), "--reason", "")[0] == 2
    assert run(repo, "fixed", str(fid))[0] == 2
    assert run(repo, "fixed", "9999", "--commit", "x")[0] == 2
    assert failures(repo)["test_prefail"]["status"] == "new"
    assert run(repo, "quarantine", str(fid), "--reason", "既定の 7 日")[0] == 0
    row = failures(repo)["test_prefail"]
    assert 6.9 * 86400 < row["quarantine_until"] - time.time() < 7.1 * 86400
