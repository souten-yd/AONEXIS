"""`./deck.sh work`（端末から、試験やコマンドを機械へ配る）と、プロジェクトの仕事の決まり（.controldeck/work.json）。

目的: 端末の利用者・Claude Code・Codex が、1 行で試験を配って動かし、終了コードと最後の行だけで良し悪しと原因が分かること。AONEXIS 自身の試験も、同じ決まりで配れること。
評価: 決まりのファイルの良い形・悪い形の表。CLI の main を、偽の箱と偽の貸す側（test_work_run の farm）で動かし、終了コード・出た行・記録を見る。本物の deck.sh は 1 回だけ通す。
対象: feature:distributed-work, file:backend/app/work/plan.py, file:backend/app/work/cli.py, file:.controldeck/work.json, file:deck.sh
根拠: 2026-12-28 利用者「MACから分散コンピュティング的に効率的に並行や単体など自由に切り替えて柔軟に実行できるようにしたい」。約束は docs/distributed-work.md の「支度」と「入口」。
  同じ観点の試験は無い（./deck.sh test-catalog で確認。配る処理そのものは test_work_run）。
"""
from __future__ import annotations

import json
import os
import shlex
import subprocess
from pathlib import Path

import pytest

from app.work import plan
from tests.test_inference_nodes import mocks, no_local  # noqa: F401  (fixture)
from tests.test_work_run import farm  # noqa: F401  (fixture)

REPO = Path(__file__).resolve().parents[2]
NPM = {"name": "web", "command": "npm ci", "keep": ["node_modules"]}


def _write(project: Path, value: object) -> None:
    (project / ".controldeck").mkdir(exist_ok=True)
    (project / ".controldeck/work.json").write_text(value if isinstance(value, str) else json.dumps(value))


# ---- 決まり ----

def test_jobs_are_split_and_get_only_their_supplies(tmp_path):
    """目的: split がファイルを過不足なく分け、仕事ごとに要る支度だけが付くこと。評価: 7 ファイルを 3 つずつ。空白の入った名前も 1 つの引数のまま。"""
    (tmp_path / "back/tests").mkdir(parents=True)
    for n in range(6):
        (tmp_path / f"back/tests/test_{n}.py").touch()
    (tmp_path / "back/tests/test_a b.py").touch()
    _write(tmp_path, {"prepare": [NPM, {"command": "make deps", "keep": ["deps"]}], "jobs": {
        "back": {"command": "pytest {files}", "cwd": "back", "split": {"glob": "tests/test_*.py", "size": 3}, "uses": [], "env": {"CI": "1"}},
        "web": {"command": "npm run build", "uses": ["web"]}, "all": {"command": "make"}}})
    held = plan.load(tmp_path)
    units, supplies = plan.units(tmp_path, held)
    assert [unit.id for unit in units] == ["back.1", "back.2", "back.3", "web", "all"]
    files = [name for unit in units[:3] for name in shlex.split(unit.command)[1:]]
    assert files == sorted(["tests/test_a b.py", *(f"tests/test_{n}.py" for n in range(6))])
    assert units[0].cwd == "back" and units[0].env == {"CI": "1"}
    assert [len(supplies[unit.id]) for unit in units] == [0, 0, 0, 1, 2]                 # uses が無ければ、全部の支度
    assert [unit.id for unit in plan.units(tmp_path, held, ["web", "back.2"])[0]] == ["back.2", "web"]
    with pytest.raises(plan.PlanError, match="その名前の仕事はありません: moon"):
        plan.units(tmp_path, held, ["moon"])


def test_files_for_another_machine_go_to_their_own_job(tmp_path):
    """目的: 動かせる機械がちがうファイルを別の仕事へ分けても、どのファイルもちょうど 1 回動くこと。評価: without の相手が受け持つ 2 つだけが抜け、要る OS は別々。
    対象: plan.Split.without・glob の並び。根拠: Mac の箱では、空きポートで待つ試験を動かせない。"""
    for name in "abcde":
        (tmp_path / f"test_{name}.py").touch()
    pytest_run = {"command": "pytest {files}"}
    _write(tmp_path, {"jobs": {
        "any": pytest_run | {"split": {"glob": "test_*.py", "size": 2, "without": "ports"}},
        "ports": pytest_run | {"split": {"glob": ["test_b.py", "test_d*.py"]}, "needs": {"os": "linux"}}}})
    units, _supplies = plan.units(tmp_path, plan.load(tmp_path))
    assert [(unit.id, shlex.split(unit.command)[1:], unit.needs.os) for unit in units] == [
        ("any.1", ["test_a.py", "test_c.py"], ""), ("any.2", ["test_e.py"], ""), ("ports.1", ["test_b.py", "test_d.py"], "linux")]


@pytest.mark.parametrize(("value", "said"), [
    ("{", "を読めません"),
    ({"jobs": {"a": {"command": "x {files}"}}}, "両方を書いてください"),
    ({"jobs": {"a": {"command": "x", "split": {"glob": "*"}}}}, "両方を書いてください"),
    ({"jobs": {"a": {"command": "x", "uses": ["web"]}}}, "uses の支度がありません: web"),
    ({"jobs": {"a": {"command": "x", "shell": True}}}, "jobs.a.shell"),
    ({"jobs": {"a b": {"command": "x"}}}, "jobs"),
    ({"jobs": {"a": {"command": "x", "cwd": "../.."}}}, "作業場所の中の道"),
    ({"jobs": {"a": {"command": "x", "env": {"LD_PRELOAD": "y"}}}}, "LD_PRELOAD は渡せません"),
    ({"jobs": {"a": {"command": "x {files}", "split": {"glob": "../*"}}}}, "cwd の中の型"),
    ({"jobs": {"a": {"command": "x {files}", "split": {"glob": "*.none"}}}}, "合うファイルがありません"),
    ({"jobs": {"a": {"command": "x {files}", "split": {"glob": [".controldeck/*", "*.none"]}}}}, "合うファイルがありません: *.none"),
    ({"jobs": {"a": {"command": "x {files}", "split": {"glob": "*", "without": "b"}}}}, "split のある、ほかの仕事"),
    ({"jobs": {"a": {"command": "x {files}", "split": {"glob": "*", "without": "a"}}}}, "split のある、ほかの仕事"),
    ({}, "仕事（jobs）がありません"),
])
def test_a_wrong_file_says_where_it_is_wrong(tmp_path, value, said):
    """書き間違いは、動かす前に、場所と理由を出して断る。"""
    _write(tmp_path, value)
    with pytest.raises(plan.PlanError) as caught:
        plan.units(tmp_path, plan.load(tmp_path))
    assert said in str(caught.value)


def test_our_own_plan_covers_every_backend_test():
    """目的: AONEXIS 自身の決まりで、backend の試験の全部が 1 回ずつ動き、frontend と route-verify も入っていること。支度の鍵は、部品の一覧のファイル。
    根拠: backend-linux は、Mac の箱で実際に落ちたファイル（つなげるポートは 10 個だけ・箱の中で箱を起こせない）と、Linux の箱で Chrome を起こすファイル。
    そのうち --deselect の物は、Linux の箱でも動かない（本物の箱・Chrome・外の名前を引く・この機械のプロセスを見る）ので、機械の上でそのまま流す。名前が変わったら、ここで気づく。"""
    held = plan.load(REPO)
    units, supplies = plan.units(REPO, held)
    words = {unit.id: shlex.split(unit.command) for unit in units if unit.id.startswith("backend")}
    apart = {word for line in words.values() for word in line if "::" in word}
    files = [word for line in words.values() for word in line if word.startswith("tests/") and word not in apart]
    assert all(f"def {name}(" in (REPO / "backend" / file).read_text(encoding="utf-8") for file, name in (one.split("::") for one in apart))
    assert {unit.needs.os for unit in units if unit.id.startswith("backend-linux.")} == {"linux"} and not any(unit.needs.os for unit in units if unit.id.startswith("backend."))
    assert sorted(files) == sorted(f"tests/{path.name}" for path in (REPO / "backend/tests").glob("test_*.py")) and len(files) == len(set(files))
    assert {"types", "build", "route-verify"} <= {unit.id for unit in units}
    for made in held.prepare:
        assert all((REPO / name).is_file() for name in made.key) and made.network == "packages"
    assert all(len(supplies[unit.id]) == 1 for unit in units)
    if (REPO / ".git").exists():                                       # 決まりは、プロジェクトの一部として残る
        assert subprocess.run(["git", "check-ignore", "-q", ".controldeck/work.json"], cwd=REPO).returncode == 1


# ---- CLI ----

@pytest.fixture()
def cli(farm, monkeypatch, capsys):  # noqa: F811
    from app.work import cli as module

    monkeypatch.setenv("AONEXIS_WORK_DIR", str(farm.project))
    _write(farm.project, {"jobs": {"good": {"command": "ok"}, "bad": {"command": "bad"}}})

    def call(*argv: str) -> tuple[int, str]:
        code = module.main(list(argv))
        out = capsys.readouterr()
        return code, out.out + out.err
    return call


def test_run_prints_one_line_each_and_the_end_of_failures(cli, farm):  # noqa: F811
    """目的: 仕事 1 つに 1 行、最後に落ちた物の終わりの行。全部通れば 0、落ちれば 1。評価: 通る物と落ちる物を、相手の機械で動かす。"""
    farm.add("pc")
    code, text = cli("run", "--on", "pc")
    assert code == 1
    assert "✓ good  pc" in text and "✗ bad  pc" in text
    end = text[text.index("==== bad"):]
    assert "終了コード 1" in end and "終わり" in end and "1/2 通りました、落ちた 1" in end
    assert cli("run", "good")[0] == 0
    code, text = cli("run", "--json", "--on", "here", "--spread", "one", "good")
    view = json.loads(text)
    assert code == 0 and view["state"] == "passed" and [unit["machine"] for unit in view["units"]] == ["local"]
    listed = cli("status")[1].splitlines()
    assert len(listed) == 3 and listed[0].startswith(view["id"]) and "全部通りました" in listed[0] and "落ちた仕事があります" in listed[2]
    assert "✓ good" in cli("status", view["id"])[1]


def test_a_command_after_two_dashes(cli, farm, monkeypatch):  # noqa: F811
    """目的: -- の後のコマンドを、呼んだフォルダと同じ場所で 1 つだけ動かすこと。引数の空白・記号は、そのまま 1 つの引数で届く。"""
    seen = []
    keep = farm.run_unit
    (farm.project / "sub").mkdir()
    monkeypatch.setenv("AONEXIS_WORK_DIR", str(farm.project / "sub"))

    async def run_unit(source, commit, unit, prepare, **more):
        seen.append(unit)
        return await keep(source, commit, unit, prepare, **more)

    from app import work

    monkeypatch.setattr(work.box, "run_unit", run_unit)
    assert cli("run", "--timeout", "30", "--", "ok", "0.01", "a b;c")[0] == 0
    assert (seen[0].cwd, seen[0].timeout, shlex.split(seen[0].command)) == ("sub", 30, ["ok", "0.01", "a b;c"])


@pytest.mark.parametrize(("argv", "said"), [
    (("run", "moon"), "その名前の仕事はありません"),
    (("run", "--on", "moon"), "その機械は登録されていません"),
    (("run", "--"), "-- の後にコマンド"),
    (("run", "good", "--", "ls"), "どちらか 1 つ"),
    (("run", "--with", "x", "--", "ls"), "その名前の支度はありません"),
    (("run", "--timeout", "5", "good"), "-- <コマンド> のときだけ"),
    (("status", "../../etc"), "その記録はありません"),
])
def test_wrong_requests_end_with_2(cli, argv, said):
    """頼み方の誤りは、何も動かさずに理由を出して 2 で終わる。"""
    code, text = cli(*argv)
    assert code == 2 and said in text


def test_machines_shows_what_each_can_do(cli, farm):  # noqa: F811
    """目的: どの機械に何があり、使えない機械はなぜかが、1 台 1 行で分かること。"""
    farm.add("pc")
    farm.add("game", work=False)
    code, text = cli("machines")
    lines = {line.split("  ")[0]: line for line in text.splitlines() if not line.startswith(" ")}
    assert code == 0 and "使えます" in lines["pc"] and "コマンドを動かす許可がありません" in lines["game"]
    assert "pc" in lines[next(name for name in lines if name.startswith("試験・確認のコマンド"))]
    assert {row["id"] for row in json.loads(cli("machines", "--json")[1])} == {"local", "pc", "game"}


def test_deck_sh_passes_the_calling_folder(tmp_path):
    """目的: deck.sh は backend へ移ってから動くので、呼んだフォルダが別に渡ること。評価: git でないフォルダから本物の deck.sh を呼び、そのフォルダの名前で断られる。"""
    import sys

    (tmp_path / "config.yaml").write_text(f"data_dir: {tmp_path / 'data'}\n")
    env = {**os.environ, "CONTROL_DECK_CONFIG": str(tmp_path / "config.yaml"), "CONTROL_DECK_SOURCE_VENV": str(Path(sys.executable).parents[1])}
    done = subprocess.run([str(REPO / "deck.sh"), "work", "run"], cwd=tmp_path, env=env, capture_output=True, text=True, timeout=60)
    assert done.returncode == 2 and str(tmp_path.name) in done.stderr, done.stdout + done.stderr
