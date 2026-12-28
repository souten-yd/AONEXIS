"""仕事 1 つを箱の中で動かす部品（app/work の box・container・prepare・slots）と、この機械の姿（placement/machines.own）。

目的: ほかの機械に頼まれたコマンドを、使い捨ての写しの中だけで動かし、結果（記録・差分・集めた物）を安全に返す。支度は 1 回だけ作って使い回す。
評価: 本物の箱（Linux は podman、Mac は sandbox-exec）で、書けるのが写しだけ・外へつながらない・時間切れと取り消しで中のプロセスが残らない・
  リンクで外の物を拾わない・箱の中で .git を書き換えても差分の取り出しが騙されない・支度は同時に来ても 1 回だけ作り、仕事が書いても覚えが変わらないこと。
  箱を使えない所（箱の中で流す試験など）では、箱の要る試験だけを理由つきで飛ばす。部品の取得（npm・pip）はせず、偽の支度のコマンドで確かめる。
対象: file:backend/app/work/box.py file:backend/app/work/container.py file:backend/app/work/prepare.py file:backend/app/work/slots.py file:backend/app/placement/machines.py
根拠: docs/distributed-work.md の 2 節（2026-12-28、利用者「開発を Mac から分散して実行できるように」）。
"""
from __future__ import annotations

import asyncio
import json
import os
import random
import shlex
import subprocess
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.maintenance import cli_box, egress_proxy
from app.placement import machines
from app.platforms import host
from app.work import box, container, prepare, slots
from app.work.units import Needs, Prepare, Unit


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def py(code: str) -> str:
    return "python3 -c " + shlex.quote(code)


@pytest.fixture()
def repo(tmp_path, monkeypatch) -> Path:
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    path = tmp_path / "repo"
    (path / "sub").mkdir(parents=True)
    git(path, "init", "-q", "-b", "main")
    for name, text in {"a.txt": "a\n", "lock.json": "1\n", ".gitignore": "deps/\n*.log\n", "sub/x.py": "print('x')\n"}.items():
        (path / name).write_text(text)
    git(path, "add", ".")
    git(path, "commit", "-qm", "first")
    return path


@pytest.fixture()
def real_box():
    _tools, reason = container.examine()
    if reason:
        pytest.skip(f"ここでは箱を起こせない: {reason[:150]}")
    yield
    assert list(container.root("box").iterdir()) == []           # どの終わり方でも、置き場は残らない


def run(repo: Path, out: Path, command: str, prepare: list[Prepare] = (), **more):
    unit = Unit(id="u", name="試験", command=command, **more)
    return asyncio.run(box.run_unit(repo, git(repo, "rev-parse", "HEAD"), unit, list(prepare), folder=out))


def running(mark: str) -> list[str]:
    """命令の中に mark のあるプロセス。"""
    return [line for line in subprocess.run(["ps", "axww", "-o", "pid,ppid,stat,command"], capture_output=True, text=True).stdout.splitlines() if mark in line]


# ---------------------------------------------------------------- 本物の箱

def test_the_box_writes_only_its_copy_and_reaches_nothing(repo, tmp_path, real_box):
    secret = tmp_path / "outside.txt"
    secret.write_text("外の物")
    seen = []
    code = f"""
import os, socket
def attempt(name, action):
    try: action(); print(name, "ok")
    except OSError: print(name, "denied")
attempt("inside", lambda: open("made.txt", "w").write("x"))
attempt("home", lambda: open(os.path.expanduser("~/x"), "w").write("x"))
attempt("read-outside", lambda: open({str(secret)!r}).read())
attempt("write-outside", lambda: open({str(tmp_path / 'new.txt')!r}, "w"))
attempt("write-source", lambda: open({str(repo / 'a.txt')!r}, "a"))
attempt("write-objects", lambda: open({str(repo / '.git/objects/evil')!r}, "w"))
attempt("network", lambda: socket.create_connection(("192.0.2.1", 443), 1))
print("who", os.getuid() != 0, "git", os.popen("git log --format=%s").read().strip())
"""
    unit = Unit(id="u", name="試験", command=py(code))
    result = asyncio.run(box.run_unit(repo, git(repo, "rev-parse", "HEAD"), unit, [], folder=tmp_path / "out", on_state=lambda *at: seen.append(at)))
    assert (result.state, result.exit_code, result.code) == ("passed", 0, ""), result
    said = dict(line.split(" ", 1) for line in result.tail.splitlines())
    assert said == {"inside": "ok", "home": "ok", "read-outside": "denied", "write-outside": "denied", "write-source": "denied", "write-objects": "denied",
                    "network": "denied", "who": "True git first"}
    assert [state for state, _detail in seen] == ["preparing", "running"]
    assert result.files == ["log.txt"] and (tmp_path / "out" / "log.txt").read_text() == result.tail
    assert git(repo, "status", "--porcelain") == "" and (repo / "a.txt").read_text() == "a\n"


def test_a_failing_command_is_failed_and_a_bare_source_works(repo, tmp_path, real_box):
    bare = tmp_path / "keep.git"
    git(repo, "clone", "-q", "--bare", str(repo), str(bare))
    result = run(bare, tmp_path / "out", "python3 -c 'import sys; print(1); sys.exit(3)'")
    assert (result.state, result.exit_code, result.tail) == ("failed", 3, "1\n")
    there = asyncio.run(box.run_unit(bare, git(repo, "rev-parse", "HEAD"), Unit(id="u", name="n", command="python3 x.py", cwd="sub"), [], folder=tmp_path / "sub"))
    assert there.tail == "x\n"
    missing = asyncio.run(box.run_unit(bare, "0" * 40, Unit(id="u", name="n", command="true"), [], folder=tmp_path / "none"))
    assert (missing.state, missing.code) == ("error", "work_source")


def test_timeout_and_cancel_stop_everything_inside(repo, tmp_path, real_box):
    late, stopped = (f"{random.randrange(10 ** 7, 10 ** 8)}.5" for _ in range(2))      # ほかの物と取り違えない、待つ秒数
    spawn = "import subprocess, time; subprocess.Popen(['sleep', '{0}']); print('up', flush=True); time.sleep({0})"
    result = run(repo, tmp_path / "late", py(spawn.format(late)), timeout=2)
    assert (result.state, result.code, result.exit_code, result.tail) == ("error", "work_timeout", None, "up\n")
    assert not running(late)

    async def cancel() -> None:
        unit = Unit(id="u", name="n", command=py(spawn.format(stopped)))
        task = asyncio.create_task(box.run_unit(repo, git(repo, "rev-parse", "HEAD"), unit, [], folder=tmp_path / "stop"))
        async with asyncio.timeout(30):
            while "up" not in container.tail_of(tmp_path / "stop" / "log.txt"):
                await asyncio.sleep(0.05)
        assert running(stopped)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(cancel())
    assert not running(stopped)


def test_changes_are_taken_without_trusting_the_git_inside(repo, tmp_path, real_box):
    """箱の中で .git の設定・index・フックを書き換えても、こちらでは実行も参照もしない。支度の物は差分に入らない。"""
    mark = tmp_path / "ran"
    code = f"""
import os, pathlib
open("a.txt", "a").write("b\\n"); open("new.bin", "wb").write(bytes(range(256))); os.remove("sub/x.py"); open("skip.log", "w").write("x")
open("deps/more", "w").write("x")
git = pathlib.Path(".git")
(git / "config").write_text('[core]\\n\\tfsmonitor = touch {mark}\\n[diff]\\n\\texternal = touch {mark}\\n[filter "x"]\\n\\tclean = touch {mark}\\n')
(git / "index").write_bytes(b"broken"); (git / "HEAD").write_text("ref: refs/heads/none\\n")
pathlib.Path(".gitattributes").write_text("* filter=x diff=x\\n")
"""
    result = run(repo, tmp_path / "out", py(code), [DEPS], changes=True)
    assert result.state == "passed" and result.files == ["log.txt", "changes.patch"], result
    assert not mark.exists()
    other = tmp_path / "other"
    git(repo, "clone", "-q", str(repo), str(other))
    git(other, "apply", "--binary", str(tmp_path / "out" / "changes.patch"))
    assert (other / "a.txt").read_text() == "a\nb\n" and (other / "new.bin").read_bytes() == bytes(range(256))
    assert not (other / "sub" / "x.py").exists() and not (other / "deps").exists() and not (other / "skip.log").exists()


def test_collect_never_follows_a_link_out(repo, tmp_path, real_box):
    secret = tmp_path / "secret"
    secret.mkdir()
    (secret / "key").write_text("外の秘密")
    code = f"""
import os
os.makedirs("dist/deep"); open("dist/app.js", "w").write("app"); open("dist/deep/x.css", "w").write("css"); open("other.txt", "w").write("no")
os.symlink({str(secret / 'key')!r}, "dist/key"); os.symlink({str(secret)!r}, "dist/folder"); os.mkfifo("dist/pipe"); os.symlink({str(secret)!r}, "out")
"""
    result = run(repo, tmp_path / "out", py(code), collect=["dist/**", "out/*", "sub"])
    assert result.state == "passed" and result.files == ["log.txt", "collect/dist/app.js", "collect/dist/deep/x.css", "collect/sub/x.py"], result
    kept = [path for path in (tmp_path / "out").rglob("*") if not path.is_dir()]
    assert not any(path.is_symlink() for path in kept) and len(kept) == 4


DEPS = Prepare(command=py("import os, time; os.mkdir('deps'); open('deps/made', 'w').write(str(time.time_ns()))"), key=["lock.json"], keep=["deps"], network="none")


def test_supplies_are_made_once_and_never_changed_by_a_unit(repo, tmp_path, real_box):
    use = Unit(id="u", name="n", command=py("print(open('deps/made').read()); open('deps/made', 'a').write('x'); open('deps/new', 'w'); import os; print(os.listdir('deps'))"))
    commit = git(repo, "rev-parse", "HEAD")

    async def together():
        return await asyncio.gather(*[box.run_unit(repo, commit, use, [DEPS], folder=tmp_path / f"o{n}") for n in range(3)])

    results = [*asyncio.run(together()), run(repo, tmp_path / "again", use.command, [DEPS])]
    assert [r.state for r in results] == ["passed"] * 4, results
    assert len({r.tail.splitlines()[-2] for r in results}) == 1 and sum("== 支度" in r.tail for r in results) == 1
    (repo / "lock.json").write_text("2\n")
    git(repo, "commit", "-qam", "lock")
    changed = run(repo, tmp_path / "new", use.command, [DEPS])        # key のファイルが変われば作り直す
    assert changed.tail.splitlines()[-2] != results[0].tail.splitlines()[-2]


def test_a_venv_made_as_a_supply_still_finds_its_own_place(repo, tmp_path, real_box):
    """venv は中に自分の道を書く。別の写しへ見せても、入れた道具が（元の置き場でなく）その写しの中で動くこと。"""
    make = Prepare(command="sh -c " + shlex.quote("python3 -m venv --without-pip env && printf '#!%s/env/bin/python\\nimport sys; print(sys.prefix)\\n' \"$PWD\" > env/bin/hello && chmod +x env/bin/hello"),
                   keep=["env"], network="none")
    result = run(repo, tmp_path / "out", "sh -c 'hello; env/bin/hello; python -c \"import sys; print(sys.prefix)\"; pwd'", [make])
    lines = result.tail.splitlines()
    assert result.state == "passed" and lines[-4:] == [f"{lines[-1]}/env"] * 3 + [lines[-1]], result


def test_a_supply_that_fails_or_makes_nothing_is_an_error(repo, tmp_path, real_box):
    broken = Prepare(command=py("print('理由'); raise SystemExit(4)"), keep=["deps"], network="none")
    result = run(repo, tmp_path / "a", "true", [broken])
    assert (result.state, result.code) == ("error", "work_prepare") and "終了コード 4" in result.message and "理由" in result.tail
    empty = run(repo, tmp_path / "b", "true", [Prepare(command="true", keep=["deps"], network="none")])
    assert (empty.state, empty.code) == ("error", "work_prepare") and "deps" in empty.message
    whole = run(repo, tmp_path / "c", "true", [Prepare(command="true", keep=["."], network="none")])
    assert (whole.state, whole.code) == ("error", "work_prepare")
    assert not list(container.root("prepare").glob("*.part"))


def test_packages_go_only_through_the_gate(repo, tmp_path, real_box, socket_dir, monkeypatch):
    """network: packages でも、箱からじかには出られない。関所は部品の配布元のほかを断り、仕事が終わると止まる。"""
    gates = []
    monkeypatch.setattr(cli_box, "egress_dir", lambda: Path(socket_dir))       # Unix ソケットの名前の長さに収める
    # 試験では systemd-run が身代わりなので、関所は手で起こす（本物のコードそのもの）
    monkeypatch.setattr(cli_box, "_systemd_run", lambda _unit, command, **_more: gates.append(
        subprocess.Popen(command, cwd=Path(cli_box.__file__).resolve().parents[2])))
    monkeypatch.setattr(cli_box, "_stop_unit", lambda _unit: gates[-1].terminate())
    code = """
import os, socket, urllib.parse
try: socket.create_connection(("192.0.2.1", 443), 1); print("open")
except OSError: print("closed")
gate = urllib.parse.urlsplit(os.environ["HTTPS_PROXY"])
for name in ("example.com", "github.com"):
    link = socket.create_connection((gate.hostname, gate.port), 5)
    link.sendall(f"CONNECT {name}:443 HTTP/1.1\\r\\n\\r\\n".encode())
    print(name, link.recv(100).split()[1].decode())
"""
    result = run(repo, tmp_path / "out", py(code), network="packages")
    assert result.state == "passed" and result.tail.splitlines() == ["closed", "example.com 403", "github.com 403"], result
    assert len(gates) == 1 and gates[0].wait(10) is not None
    assert not [path for path in Path(socket_dir).glob("run-*")]


def test_the_machine_tells_what_it_has(real_box):
    own = machines.own()
    assert own["ready"] is True and own["reason"] == "" and own["os"] == host.node_kind and own["arch"] in ("arm64", "x86_64")
    assert own["tools"]["python"].startswith("3.") and own["tools"]["git"] and own["cores"] >= 1 and own["memory_total_gb"] > 0
    assert own["slots"]["busy"] == 0 and set(own) == {"os", "arch", "cores", "load", "memory_free_gb", "memory_total_gb", "slots", "tools", "ready", "reason"}


# ---------------------------------------------------------------- 箱の要らない部分

def test_a_cancel_while_the_place_is_being_made_leaves_nothing(repo, tmp_path, monkeypatch):
    """目的: 置き場を作っている一瞬に取り消されても、置き場と錠が残らないこと。
    根拠: 2026-12-28 推論 PC の全試験で時々落ちた（取り消した仕事の置き場が、起動し直すまで残った）。"""
    making = threading.Event()

    class Slow(container.Place):
        def __init__(self) -> None:
            making.set()
            time.sleep(0.2)
            super().__init__()

    monkeypatch.setattr(container, "Place", Slow)
    monkeypatch.setattr(container, "examine", lambda: ({}, ""))

    async def cancel() -> None:
        task = asyncio.create_task(box.run_unit(repo, git(repo, "rev-parse", "HEAD"), Unit(id="u", name="n", command="true"), [], folder=tmp_path / "out"))
        await asyncio.to_thread(making.wait, 10)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(cancel())
    assert making.is_set() and not list(container.root("box").iterdir())


def test_the_box_tool_gets_the_runtime_folder(monkeypatch):
    """評価: 常駐でない起動のされ方で XDG_RUNTIME_DIR が無くても、箱を起こす道具へは利用者の実行時の場所を渡す（在るときだけ。決めてあればそのまま）。
    根拠: 2026-12-28 無い環境では箱が終わるたびに 20 秒待ち、CI の試験が 40 分の上限を超えた。"""
    from app.maintenance import sandbox

    monkeypatch.delenv("XDG_RUNTIME_DIR", raising=False)
    monkeypatch.setattr(sandbox.os.path, "isdir", lambda path: str(path).startswith("/run/user/"))
    assert sandbox.host_env()["XDG_RUNTIME_DIR"] == f"/run/user/{os.getuid()}"
    monkeypatch.setenv("XDG_RUNTIME_DIR", "/here")
    assert sandbox.host_env()["XDG_RUNTIME_DIR"] == "/here" and "TMPDIR" not in sandbox.host_env()


def test_without_a_box_nothing_runs(repo, tmp_path, monkeypatch):
    monkeypatch.setattr(container, "_probed", None)
    monkeypatch.setattr(type(host), "tool", lambda _self, name: None)
    result = run(repo, tmp_path / "out", "touch ran")
    assert (result.state, result.code, result.exit_code) == ("error", "work_box", None)
    assert machines.own()["ready"] is False and "箱" in machines.own()["reason"]


def test_a_unit_for_another_machine_is_refused(repo, tmp_path, monkeypatch):
    monkeypatch.setattr(container, "examine", lambda: ({"python": "3.12"}, ""))
    other = "linux" if host.node_kind == "mac" else "mac"
    assert run(repo, tmp_path / "a", "true", needs=Needs(os=other)).code == "work_needs"
    result = run(repo, tmp_path / "b", "true", needs=Needs(tools=["python", "cargo"]))
    assert result.code == "work_needs" and "cargo" in result.message and "python" not in result.message


@pytest.mark.parametrize("glob, yes, no", [
    ("dist/**", ["dist/a", "dist/b/c"], ["dist", "xdist/a"]),
    ("**/*.xml", ["a.xml", "x/y/a.xml"], ["a.xmlx"]),
    ("report?.txt", ["report1.txt"], ["report.txt", "x/report1.txt"]),
    ("out", ["out", "out/a/b"], ["outer"]),
    ("a.c", ["a.c"], ["abc"]),
])
def test_the_collect_pattern(glob, yes, no):
    import re

    pattern = re.compile(box._pattern(glob))
    assert all(pattern.fullmatch(name) for name in yes) and not any(pattern.fullmatch(name) for name in no)


def test_a_huge_log_keeps_its_head_and_its_end(tmp_path, monkeypatch):
    monkeypatch.setattr(container, "LOG_HEAD", 100)
    monkeypatch.setattr(container, "LOG_REST", 50)
    log = container.Log(tmp_path / "log.txt")
    for n in range(1000):
        log.add(b"%04d\n" % n)
    log.add(b"\x1b[31mend\x1b[0m\x07\n")
    log.close()
    text = (tmp_path / "log.txt").read_text()
    assert text.startswith("0000\n") and "省きました" in text and "0999" in text and "0500" not in text and len(text) < 400
    assert log.tail().endswith("0999\nend\n")


def test_slots_count_cores_memory_and_load(monkeypatch):
    monkeypatch.setattr(slots, "_held", {})
    monkeypatch.setattr(slots, "_were", [])
    monkeypatch.setattr(slots, "cores", lambda: 8)
    monkeypatch.setattr(slots, "load", lambda: 1.0)
    monkeypatch.setattr(slots, "memory", lambda: (20.0, 32.0))
    assert slots.count() == {"total": 8, "busy": 0} and slots.count(share=0.5)["total"] == 4
    assert slots.count(Needs(memory_gb=4))["total"] == 4                    # (20 - 3.2) / 4
    first = slots.take(Needs(cores=6))
    assert first and slots.count() == {"total": 3, "busy": 1}
    assert not slots.take(Needs(cores=3)) and (second := slots.take(Needs(cores=2)))
    slots.give_back(first)
    slots.give_back(second)
    slots.give_back(second)
    assert slots.count()["busy"] == 0


def test_a_busy_machine_replaces_but_does_not_add(monkeypatch):
    """load が cores を超えていても、終わった分は入れ替えられる（load は遅れて下がるので、減らす一方だと空いているのに止まる。
    2026-12-28、2 つの AONEXIS を本物でつないだとき、1 秒の仕事 20 個に 40 秒かかった）。"""
    now = {"load": 1.0}
    monkeypatch.setattr(slots, "_held", {})
    monkeypatch.setattr(slots, "_were", [])
    monkeypatch.setattr(slots, "cores", lambda: 8)
    monkeypatch.setattr(slots, "load", lambda: now["load"])
    monkeypatch.setattr(slots, "memory", lambda: (60.0, 64.0))
    now["load"] = 9.0
    only = slots.take(Needs())
    assert only and not slots.take(Needs()) and slots.count() == {"total": 1, "busy": 1}      # ほかの仕事で混んでいるときは、1 つだけ
    now["load"] = 1.0
    more = [slots.take(Needs()) for _ in range(3)]
    now["load"] = 9.0
    assert all(more) and not slots.take(Needs())
    slots.give_back(only)
    slots.give_back(more[0])
    assert slots.take(Needs()) and slots.take(Needs()) and not slots.take(Needs())
    monkeypatch.setattr(slots, "_were", [])
    slots.give_back(next(iter(slots._held)))
    monkeypatch.setattr(slots, "LOAD_SECONDS", 0)
    assert not slots.take(Needs())                                 # 1 分たっても混んだままなら、増やさない


def test_a_machine_that_just_finished_is_not_busy(monkeypatch):
    """目的: 前の仕事が終わったばかりの機械を、混んでいると見て外さないこと。評価: 1 分の load は高いままでも、使われている cores が少なければ空きと見る。
    根拠: 2026-12-28、全試験を続けて配ると、2 回目の「自動」が空いている機械を使わなかった（116 秒で済むのに 163 秒かかった）。対象: file:backend/app/work/slots.py"""
    idle = {"now": 90.0}
    monkeypatch.setattr(slots, "cores", lambda: 8)
    monkeypatch.setattr(slots.os, "getloadavg", lambda: (20.0, 9.0, 5.0))
    monkeypatch.setattr(slots.psutil, "cpu_times_percent", lambda interval: SimpleNamespace(idle=idle["now"]))
    assert slots.load() < 1
    idle["now"] = 5.0
    assert slots.load() == 20.0
    monkeypatch.setattr(slots.os, "getloadavg", lambda: (3.0, 9.0, 5.0))
    assert slots.load() == 3.0


# ---------------------------------------------------------------- 支度の覚え（箱の代わりに、その場で動かす）

@pytest.fixture()
def bare_hands(monkeypatch):
    """箱を起こさず、支度のコマンドを写しの中でそのまま動かす（数えるのは、作った回数）。"""
    made = []

    async def execute(place, job, log):
        made.append(job.command)
        await asyncio.sleep(0.2)
        done = await asyncio.to_thread(subprocess.run, job.command, cwd=place.tree / job.cwd, capture_output=True)
        log.add(done.stdout + done.stderr)
        return done.returncode

    monkeypatch.setattr(container, "examine", lambda: ({"python": "3.12"}, ""))
    monkeypatch.setattr(container, "execute", execute)
    container.remove(container.root("prepare"))
    prepare._failed.clear()
    return made


def _get(repo: Path, prep: Prepare, tmp: Path, times: int = 1) -> list:
    async def all_of_them():
        log = container.Log(tmp / "log")
        objects = container.objects_of(repo)
        commit = git(repo, "rev-parse", "HEAD")
        asked = [prepare.ready(prep, repo, source=repo, commit=commit, objects=objects, log=log, on_wait=lambda: None) for _ in range(times)]
        return await asyncio.gather(*asked, return_exceptions=True)

    return asyncio.run(all_of_them())


def test_the_same_key_is_made_once_even_when_asked_together(repo, tmp_path, bare_hands):
    first = _get(repo, DEPS, tmp_path, times=5)
    assert len(bare_hands) == 1 and len({made.folder for made in first}) == 1
    second = _get(repo, DEPS, tmp_path)
    assert len(bare_hands) == 1 and second[0].folder == first[0].folder
    other = _get(repo, DEPS.model_copy(update={"env": {"A": "1"}}), tmp_path)
    assert len(bare_hands) == 2 and other[0].folder != first[0].folder
    for made in [*first, *second, *other]:
        made.let_go()


def test_a_failure_is_told_to_everyone_who_waited(repo, tmp_path, bare_hands):
    broken = Prepare(command="false", keep=["deps"], network="none")
    results = _get(repo, broken, tmp_path, times=4)
    assert len(bare_hands) == 1 and [getattr(r, "code", "") for r in results] == ["work_prepare"] * 4
    _get(repo, broken, tmp_path)                                   # 後から頼まれた分は、もう一度試す
    assert len(bare_hands) == 2


def test_old_supplies_go_first_and_used_ones_stay(repo, tmp_path, bare_hands, monkeypatch):
    made = [_get(repo, DEPS.model_copy(update={"env": {"N": str(n)}}), tmp_path)[0] for n in range(3)]
    for n, one in enumerate(made):
        os.utime(one.folder / "about.json", (time.time() - 1000 + n, time.time() - 1000 + n))
    monkeypatch.setattr(prepare, "KEEP_BYTES", 1)
    made[1].let_go()
    prepare.sweep()                                                # 上限を超えていても、使っている 2 つは残る
    assert [one.folder.is_dir() for one in made] == [True, False, True]
    made[0].let_go()
    made[2].let_go()
    monkeypatch.setattr(prepare, "KEEP_BYTES", json.loads((made[2].folder / "about.json").read_text())["size"])
    prepare.sweep()
    assert [one.folder.is_dir() for one in made] == [False, False, True]
    os.utime(made[2].folder / "about.json", (time.time() - prepare.KEEP_SECONDS - 10,) * 2)
    prepare.sweep()
    assert not made[2].folder.is_dir()


def test_leftovers_of_a_dead_server_are_swept(monkeypatch):
    dropped = []
    monkeypatch.setattr(container, "_drop", dropped.append)
    alive, dead = container.Place(), container.Place()
    os.close(dead._lock)                                           # 落ちたプロセスの錠は、OS が外す
    for place in (alive, dead):
        os.utime(place.dir, (time.time() - 100,) * 2)
    container.sweep()
    assert dropped == [dead.id] and alive.dir.is_dir() and not dead.dir.exists()
    alive.close()


def test_the_gate_for_packages_lists_only_where_packages_come_from():
    hosts = egress_proxy.PROFILES["packages"]
    assert {"registry.npmjs.org", "pypi.org", "files.pythonhosted.org"} <= hosts
    assert not any("*" in name or "github" in name or name.startswith("upload.") for name in hosts)


def test_a_protected_project_never_reaches_the_package_hosts(repo, tmp_path, bare_hands):
    """目的: 守る資料のプロジェクト（local_only）の仕事が、部品の配布元へも通信しないこと。
    評価: 通信の要る仕事と、部品を取りに行く支度は work_protected で断り、何も動かさない。前に作った支度があれば、それを使って動く。
    対象: box.run_unit・prepare.ready の local_only。根拠: 部品の配布元への要求にも、作業場所の中身を乗せられる。"""
    commit, fetch = git(repo, "rev-parse", "HEAD"), DEPS.model_copy(update={"network": "packages"})

    def go(name, unit, supplies, local_only):
        return asyncio.run(box.run_unit(repo, commit, unit, supplies, folder=tmp_path / name, local_only=local_only))

    use = Unit(id="u", name="n", command="true")
    assert go("a", use.model_copy(update={"network": "packages"}), [], True).code == "work_protected"
    refused = go("b", use, [fetch], True)
    assert (refused.state, refused.code) == ("error", "work_protected") and "部品を取りに行く支度" in refused.message and not bare_hands
    assert go("c", use, [fetch], False).state == "passed" and go("d", use, [fetch], True).state == "passed"
    assert len(bare_hands) == 3                    # 支度 1 回と、仕事 2 回


def test_the_copy_and_the_supplies_go_to_the_chosen_external_drive(repo, tmp_path, monkeypatch, bare_hands):
    """目的: 書き換えの多い箱の写しと支度が、選んである外付けへ行き、本体の SSD を減らさないこと。
    評価: 外付けを選ぶと、動いている箱の場所と支度の置き場が外付けになる。守る資料・抜けた外付け・リンクを置けない外付けでは内蔵。どこにも写しは残らず、掃除は両方を見る。
    対象: container.drive・container.placed・box.run_unit・prepare.sweep。根拠: 2026-12-27 利用者「書き換えが多いルートは外部接続の SSD を使うこと」。"""
    from app import external_drive
    from app.addons import inbox

    ssd, there = tmp_path / "SSD", True
    ssd.mkdir()
    monkeypatch.setattr(inbox, "_root", lambda: tmp_path / "inbox")
    monkeypatch.setattr(external_drive, "mounted", lambda _drive: there)
    monkeypatch.setattr(type(host), "external_drives", lambda self: [{"path": str(ssd), "name": "SSD"}])
    inbox.save_settings({"external": str(ssd)})
    commit, use = git(repo, "rev-parse", "HEAD"), Unit(id="u", name="n", command="pwd")

    def where(name: str, **more) -> Path:
        result = asyncio.run(box.run_unit(repo, commit, use, [DEPS], folder=tmp_path / name, **more))
        assert result.state == "passed", result
        return Path(result.tail.strip().splitlines()[-1]).parents[2]

    outside = where("a")
    assert outside.parent == (ssd / "AONEXIS").resolve() and [path.name for path in outside.iterdir()] and list((outside / "prepare").glob("*/about.json"))
    assert where("b", local_only=True) == container.root()
    there = False
    assert where("c") == container.root()
    there = True
    with monkeypatch.context() as patch:
        patch.setattr(external_drive, "on_drive", lambda _drive, call, *args, **_: (_ for _ in ()).throw(OSError("リンクを置けない")) if call is os.symlink else call(*args))
        assert where("d") == container.root()
    assert not list((outside / "box").iterdir()) and not list(container.root("box").iterdir())
    for about in (outside / "prepare").glob("*/about.json"):
        os.utime(about, (0, 0))
    prepare.sweep()                                                # 30 日使っていない物は、外付けの側でも消える
    assert not list((outside / "prepare").glob("*/about.json")) and list(container.root("prepare").glob("*/about.json"))
