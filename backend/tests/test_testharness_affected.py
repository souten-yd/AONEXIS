"""テスト管理ハーネス（tools/testharness。段 T5）の「変更に関係する試験だけを流す」を守る。

目的: ① import のつながり（直接・間接）・目録の対象・変えた試験そのもので試験が選ばれ、関係の無い試験は選ばれない ② 共通の土台（full_if）・差分を取れない・
どの規則にも当たらない変更は全部へ倒れる ③ ブロックの段（1 次は常に・2 次以降は外への口の変更／落ちた／合格の記録が無い・古いときだけ広げ、無ければ止めて理由を出す）が働く
④ 台帳に選んだ実行（kind=affected）と全部の実行を区別して残し、ブロックごとの合格の記録（指紋・時刻・範囲）が足され、中身が変わると無効になる
⑤ 関門が、選んだ実行だけで main の全部の実行が 24 時間以内に無いときに注意を出す（合否は変えない）。一時の小さな git リポジトリで流す（汎用の作りを守る）。
評価: A を変えると A を読む B の試験も選ばれ C は選ばれない・conftest 相当で全部・外への口が同じで記録が有効なら B は流さない・形が変われば B も流す・記録は指紋が変わると無効・注意の文が出る。
対象: file:tools/testharness/**, file:testharness.toml
根拠: 2026-12-02 利用者「試験って全部やる必要あるか？関連する箇所に絞ってやるハーネス作れないか？」「ブロック単位で…1 次までの試験を実施し、2 次以降は順次広げる」（docs/design-test-harness.md §10）。
"""
from __future__ import annotations

import contextlib
import io
import json
import subprocess
import sys
import time
from pathlib import Path

import pytest
from tests.machine import linux_only

TOOL = Path(__file__).resolve().parents[2] / "tools" / "testharness"
sys.path.insert(0, str(TOOL))

from testharness import affected, cli, config as cfgmod, ledger, triage  # noqa: E402
from testharness.store import Store  # noqa: E402

FILES = {
    "app/a.py": "def fa(x):\n    return x + 1\n",
    "app/b.py": "from app import a\n\ndef fb(x):\n    return a.fa(x) * 2\n",
    "app/c.py": "def fc():\n    return 3\n",
    "tests/test_a.py": "from app import a\n\ndef test_a():\n    assert a.fa(1) == 2\n",
    "tests/test_b.py": "from app import b\n\ndef test_b():\n    assert b.fb(1) == 4\n",
    "tests/test_c.py": "from app import c\n\ndef test_c():\n    assert c.fc() == 3\n",
    "tests/test_doc.py": '"""対象: file:data/**"""\n\ndef test_doc():\n    pass\n',
    "docs/readme.md": "x\n",
    "data/x.json": "{}\n",
}


def git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "-C", str(repo), *args], check=True, capture_output=True, text=True).stdout


@pytest.fixture
def repo(tmp_path, monkeypatch):
    monkeypatch.setenv("TESTHARNESS_CORDON", "pgroup")
    root = tmp_path / "repo"
    for rel, text in FILES.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text)
    store = tmp_path / "store"
    (root / "testharness.toml").write_text(
        f'[harness]\nrepo = "aff"\nstore = "{store}"\nscope_prefix = "thunit-"\ntmp_prefix = "thunit-tmp-"\n\n'
        '[suite.unit]\ncommand = ["{python}", "-m", "pytest", "-q", "-p", "no:cacheprovider", "--rootdir=.", "--junitxml={out}/j.xml"]\n'
        'result = "junit:{out}/j.xml"\ntests = ["tests/test_*.py"]\n\n'
        '[affected]\nstrategy = "staged"\nfull_if = ["pytest.ini"]\nignore = ["docs/**"]\nunmapped = "full"\npy_roots = ["."]\n'
        '[[affected.block]]\nid = "blk:a"\npaths = ["app/a.py"]\n[[affected.block]]\nid = "blk:b"\npaths = ["app/b.py"]\n'
        '[[affected.block]]\nid = "blk:c"\npaths = ["app/c.py"]\n[[affected.block]]\nid = "blk:data"\npaths = ["data/**"]\n')
    (root / "pytest.ini").write_text("[pytest]\n")
    git(root, "init", "-b", "main")
    git(root, "add", "-A")
    git(root, "commit", "-m", "base")
    git(root, "checkout", "-b", "feature")
    return root


def load(root: Path):
    return cfgmod.load(root / "testharness.toml")


def pick(root: Path, changed: list[str], **kw) -> affected.Selection:
    cfg = load(root)
    mb = affected.resolve_base(root, "main")
    return affected.select(cfg, changed, mb=mb, **kw)


def test_simple_follows_imports_but_not_unrelated(repo):
    sel = pick(repo, ["app/a.py"], strategy="simple")
    assert set(sel.tests) == {"tests/test_a.py", "tests/test_b.py"} and not sel.full
    assert any("読む" in r or "直接" in r for r in sel.tests["tests/test_b.py"])
    assert set(pick(repo, ["tests/test_c.py"], strategy="simple").tests) == {"tests/test_c.py"}


def test_declared_file_target_selects_test_for_data_file(repo):
    sel = pick(repo, ["data/x.json"], strategy="simple")
    assert "tests/test_doc.py" in sel.tests and "対象 file:data/**" in sel.tests["tests/test_doc.py"][0]


def test_safety_net_full_and_unmapped_and_ignored(repo):
    assert pick(repo, ["pytest.ini"]).full
    sel = pick(repo, ["deck.sh"])                              # どの規則にも当たらない → 全部へ倒す
    assert sel.full and "どの規則にも当たらない" in sel.full_reasons[0]
    sel = pick(repo, ["docs/readme.md"])                       # 除外（ignore）は何も選ばない
    assert not sel.full and not sel.tests and sel.ignored == ["docs/readme.md"]
    assert affected.select(load(repo), None, why_none="x").full                   # 差分を取れない → 全部


def test_staged_stops_when_records_valid_and_interface_same(repo):
    (repo / "app" / "a.py").write_text("def fa(x):\n    return x + 100 - 99\n")           # 中身だけ（外への口は同じ）
    cfg = load(repo)
    changed, mb = affected.changed_files(repo, "main")
    assert changed == ["app/a.py"]
    none = affected.select(cfg, changed, mb=mb)                                              # 記録なし → b は「記録が無い」ので広げる
    assert set(none.tests) == {"tests/test_a.py", "tests/test_b.py"} and none.stages[1]["blocks"] == ["blk:b"]
    state = affected.load_state(cfg)
    valid = lambda block, fp: block == "blk:b" and fp == state["fps"]["blk:b"]               # b の合格の記録が有効
    sel = affected.select(cfg, changed, mb=mb, valid=valid)
    assert set(sel.tests) == {"tests/test_a.py"} and "記録が有効" in sel.stop_reason
    assert "段 1 で止めた" in affected.explain(sel)
    (repo / "app" / "a.py").write_text("def fa(x, y=0):\n    return x + 1\n")                 # 外への口（引数）が変わった → 記録が有効でも b を流す
    sel = affected.select(cfg, ["app/a.py"], mb=mb, valid=valid)
    assert "tests/test_b.py" in sel.tests and "(a) 外への口が変わった" in sel.stages[1]["why"]


def test_failure_widens_one_stage_at_a_time(repo):
    (repo / "app" / "a.py").write_text("def fa(x):\n    return x + 100 - 99\n")
    cfg = load(repo)
    changed, mb = affected.changed_files(repo, "main")
    state = affected.load_state(cfg)
    valid = lambda block, fp: fp == state["fps"].get(block)
    sel = affected.select(cfg, changed, mb=mb, valid=valid)
    assert set(sel.tests) == {"tests/test_a.py"}
    assert affected.expand_failed(sel, set(sel.tests)) == ["tests/test_b.py"]                # (b) 落ちたら使う側を 1 段
    assert affected.expand_failed(sel, set(sel.tests) | {"tests/test_b.py"}) == []          # その先は無い


def test_interface_comparison_ignores_bodies_and_sees_shapes():
    same = affected._iface_py("def f(x):\n    return 1\nclass T:\n    id = Column(Integer)\n")
    assert same == affected._iface_py("def f(x):\n    return 2\nclass T:\n    id = Column(Integer)\n")
    assert same != affected._iface_py("def f(x, y):\n    return 1\nclass T:\n    id = Column(Integer)\n")
    assert same != affected._iface_py("def f(x):\n    return 1\nclass T:\n    id = Column(String)\n")
    assert not affected._removed(same, affected._iface_py("def f(x):\n    return 1\ndef g():\n    pass\nclass T:\n    id = Column(Integer)\n"))   # 足しただけは口の変更ではない
    assert affected._removed(same, affected._iface_py("def f(x, y):\n    return 1\nclass T:\n    id = Column(Integer)\n"))
    assert affected._iface_py("def _p(x): pass\n") == affected._iface_py("def _p(x, y): pass\n")


def run(repo: Path, *args: str) -> tuple[int, str]:
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = cli.main(["--config", str(repo / "testharness.toml"), *args])
    return code, out.getvalue()


@linux_only("試験の道具 tools/testharness は /proc を読む")
def test_run_affected_records_kind_and_block_passes_then_skips_valid_blocks(repo):
    (repo / "app" / "a.py").write_text("def fa(x):\n    return x + 100 - 99\n")
    git(repo, "commit", "-am", "a body")
    code, out = run(repo, "run", "--affected", "--timeout", "3")
    assert code == 0 and "選んだ試験 2 / 4 件" in out.replace("判定: ", "") or "選んだ試験 2 / 4" in out, out
    conn = ledger.connect(Store(repo.parent / "store"))
    runs = conn.execute("SELECT kind, full, total FROM runs").fetchall()
    assert [(r["kind"], r["full"]) for r in runs] == [("affected", 0)] and runs[0]["total"] == 2
    recorded = {r["block"]: r for r in conn.execute("SELECT * FROM block_passes")}
    assert {"blk:a", "blk:b"} <= set(recorded) and "blk:c" not in recorded                    # 流した範囲のブロックだけ
    assert json.loads(recorded["blk:b"]["scope"]) == ["tests/test_b.py"]
    assert "注意: 選んだ試験だけの実行です" in out and out.strip().splitlines()[-1].startswith("判定: 合格")   # main の全部の実行が無い
    conn.close()
    # もう一度 a の中身だけ変える: b の記録は指紋が同じ（b は変わっていない）ので 2 次は止まり、a の試験だけ
    (repo / "app" / "a.py").write_text("def fa(x):\n    return x + 200 - 199\n")
    code, out = run(repo, "affected", "--explain")
    assert "選んだ試験 1 / 4 件" in out and "記録が有効" in out, out
    # b の中身を変えると b の指紋が変わり、記録は無効（b 自身は 1 次で流れる）
    (repo / "app" / "b.py").write_text("from app import a\n\ndef fb(x):\n    return a.fa(x) * 2 + 0\n")
    code, out = run(repo, "affected", "--json")
    assert set(json.loads(out)["tests"]) == {"tests/test_a.py", "tests/test_b.py"}


def test_gate_notice_when_no_recent_full_run_on_main(repo):
    conn = ledger.connect(Store(repo.parent / "store"))
    now = time.time()
    ledger.start_run(conn, "r-aff", "unit", repo="aff", commit="x", branch="feature", actor="t", command="c", kind="affected", full=False)
    ledger.finish_run(conn, "r-aff", outcome="passed", exit_code=0, duration=1, cases=[], cordon="pgroup")
    assert "全部の実行が台帳に無い" in triage.evaluate(conn, ["r-aff"], base_branch="main", now=now).notices[0]
    ledger.start_run(conn, "r-full", "unit", repo="aff", commit="y", branch="main", actor="t", command="c", kind="base", full=True)
    ledger.finish_run(conn, "r-full", outcome="passed", exit_code=0, duration=1, cases=[type("C", (), {"case_id": "t::x", "outcome": "passed", "duration": 0, "message": "", "fingerprint": ""})()], cordon="pgroup")
    assert triage.evaluate(conn, ["r-aff"], base_branch="main", now=now).notices == []                       # 24 時間以内にある
    assert "時間前" in triage.evaluate(conn, ["r-aff"], base_branch="main", now=now + 30 * 3600).notices[0]  # 古い
    gate = triage.evaluate(conn, ["r-aff"], base_branch="main", now=now + 30 * 3600)
    assert gate.passed and gate.line().startswith("判定: 合格")                                               # 注意は合否を変えない
    conn.close()


@linux_only("試験の道具 tools/testharness は /proc を読む")
def test_nightly_full_run_on_main_is_recorded_as_full_base_run(repo):
    git(repo, "checkout", "main")
    code, out = run(repo, "run", "--full", "--nightly", "--timeout", "3")
    assert code == 0, out
    conn = ledger.connect(Store(repo.parent / "store"))
    row = triage.last_full_on_base(conn, "main")
    assert row is not None and row["kind"] == "base" and row["total"] == 4
    assert {r["block"] for r in conn.execute("SELECT block FROM block_passes")} >= {"blk:a", "blk:b", "blk:c", "blk:data"}   # 全部の実行で全ブロック
    conn.close()
