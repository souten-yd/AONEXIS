"""Mac の箱と一時の実行（app/platforms の seatbelt・mac_supervisor・mac_tool）。

目的: Linux の systemd-run・podman と同じ指定で、Mac でも同じ守り（書ける場所・読めない場所・通信・時間・子の片付け）になること。
根拠: 2026-12-22、Mac で OpenCode・Nexarch・Project Lab が動かなかった（systemd と podman が無い）。守りを省いて動かすのではなく、
sandbox-exec で同じ守りを作った。
対象: 外へ書けない・秘密を読めない・許した所には書ける・許した port だけへつながる・時間切れ・残った子の片付け・知らない指定の拒否。
評価: 本物の sandbox-exec を macOS でだけ動かす。Linux では、渡す引数と窓口の答えが今までと変わらないことを確かめる。
"""
from __future__ import annotations

import http.server
import json
import os
import signal
import shutil
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.platforms import host, mac_supervisor, mac_tool, seatbelt
from app.platforms.linux import LinuxPlatform

mac_only = pytest.mark.skipif(sys.platform != "darwin" or not seatbelt.usable(), reason="sandbox-exec は macOS だけ")
PROBE = """
import os, sys, socket
def t(name, f):
    try: f(); print(name, "ok")
    except OSError: print(name, "denied")
inside, outside, secret, open_port, closed_port = sys.argv[1:6]
t("inside", lambda: open(inside + "/made", "w").write("x"))
t("outside", lambda: open(outside + "/made", "w").write("x"))
t("secret", lambda: open(secret).read())
t("link", lambda: open(inside + "/link").read())
t("open_port", lambda: socket.create_connection(("127.0.0.1", int(open_port)), 3).close())
t("closed_port", lambda: socket.create_connection(("127.0.0.1", int(closed_port)), 3).close())
t("external", lambda: socket.create_connection(("192.0.2.1", 9), 0.5).close())
t("launchctl", lambda: open("/bin/launchctl", "rb").read(1))
"""


@pytest.fixture
def box(tmp_path):
    """道具（podman・systemd-run など）を呼ぶ関数。終わったら、残った箱を全部止める。"""
    state = Path(os.path.realpath(tmp_path)) / "state"
    state.mkdir()
    (state / mac_tool.OWN_PORTS).write_text("")

    def call(tool: str, *args: str, **kwargs):
        return subprocess.run([sys.executable, "-I", mac_tool.__file__, str(state), tool, *args],
                              **{"capture_output": True, "text": True, "timeout": 60, "check": False, **kwargs})

    yield call
    for name in (json.loads(p.read_text()).get("name") for p in state.glob("*.json")):
        if name:
            call("systemctl", "--user", "stop", f"{name}.service")


@pytest.fixture
def ports():
    servers = [http.server.ThreadingHTTPServer(("127.0.0.1", 0), http.server.BaseHTTPRequestHandler) for _ in range(2)]
    for server in servers:
        threading.Thread(target=server.serve_forever, daemon=True).start()
    yield [s.server_address[1] for s in servers]
    for server in servers:
        server.shutdown()
        server.server_close()


@pytest.fixture
def places(tmp_path):
    root = Path(os.path.realpath(tmp_path))
    work, outside = root / "work", root / "outside"
    work.mkdir()
    outside.mkdir()
    (outside / "secret").write_text("秘密")
    (work / "link").symlink_to(outside / "secret")
    return work, outside


def _answers(text: str) -> dict[str, str]:
    return dict(line.split() for line in text.splitlines() if len(line.split()) == 2)


@mac_only
def test_a_box_only_touches_what_it_was_given(box, places, ports):
    """箱: 許した所に書け、外へ書けず、秘密もリンク越しに読めず、許した port だけへつながる。"""
    work, outside = places
    done = box("podman", "run", "--rm", "--network", "none", "-p", f"127.0.0.1:{ports[0]}:{ports[0]}", "-v", f"{work}:{work}:rw", "-w", str(work),
               "--rootfs", "/x", sys.executable, "-c", PROBE, str(work), str(outside), str(outside / "secret"), *map(str, ports))
    assert _answers(done.stdout) == {"inside": "ok", "outside": "denied", "secret": "denied", "link": "denied", "open_port": "ok",
                                     "closed_port": "denied", "external": "denied", "launchctl": "denied"}, done.stderr
    assert (work / "made").is_file() and not (outside / "made").exists()


@mac_only
def test_a_read_only_place_inside_a_writable_one_stays_read_only(box, places):
    """書ける場所の中の「読むだけ」は、フォルダの名前を変えても外せない。"""
    work, _outside = places
    kept = work / "a" / "kept"
    kept.mkdir(parents=True)
    (kept / "f").write_text("1")
    script = f"echo 2 > {kept}/f; mv {work}/a {work}/b; mv {kept} {work}/c; rm -rf {kept}; echo 3 > {work}/ok"
    box("podman", "run", "--rm", "--network", "none", "-v", f"{work}:{work}:rw", "-v", f"{kept}:{kept}:ro", "-w", str(work), "--rootfs", "/x",
        "/bin/sh", "-c", script)
    assert (kept / "f").read_text() == "1" and (work / "ok").is_file() and not (work / "b").exists()


@mac_only
def test_nothing_is_left_running_after_a_box(box, places):
    """親から離れた子も、箱が終わったら残らない。"""
    work, _outside = places
    done = box("podman", "run", "--rm", "--network", "none", "-v", f"{work}:{work}:rw", "-w", str(work), "--rootfs", "/x",
               sys.executable, "-c", "import subprocess;print(subprocess.Popen(['/bin/sleep','300'],start_new_session=True,stdout=subprocess.DEVNULL).pid)")
    with pytest.raises(ProcessLookupError):
        os.kill(int(done.stdout), 0)


@mac_only
def test_a_pod_gives_its_boxes_private_dev_ports(box, places, ports):
    """関所つきの pod: 中継の port と、箱に割り当てた開発用の port だけへつながる。`/tmp` は専用の場所になる。"""
    work, outside = places
    private = outside / "tmp"
    private.mkdir()
    assert box("podman", "pod", "create", "--name", "p", "--network", f"pasta:-T,{ports[0]},-T,{ports[0]},-o,127.0.0.1").returncode == 0
    script = ('echo x > /tmp/draft; python3 -m http.server --bind 127.0.0.1 $PORT >/dev/null 2>&1 & '
              'for i in 1 2 3 4 5 6 7 8 9 10; do curl -s -o /dev/null http://127.0.0.1:$PORT/ && echo reached && break; sleep 0.5; done')
    done = box("podman", "run", "--rm", "--pod", "p", "-v", f"{work}:{work}:rw", "-v", f"{private}:/tmp:rw", "-w", str(work), "--rootfs", "/x",
               "/bin/sh", "-c", script)
    assert "reached" in done.stdout and (private / "draft").read_text() == "x\n", done.stderr
    assert box("podman", "pod", "rm", "-f", "p").returncode == 0
    assert box("podman", "pod", "ps", "--format", "{{.Name}}").stdout == ""


@mac_only
def test_a_unit_keeps_the_same_protection(box, places, ports):
    """一時の実行（Project Lab）: 書けるのは ReadWritePaths だけで、InaccessiblePaths は読めない。"""
    work, outside = places
    done = box("systemd-run", "--user", "--quiet", "--wait", "--pipe", "--collect", "--unit=t", "--property=ProtectSystem=strict",
               "--property=PrivateTmp=yes", f"--property=ReadWritePaths={work}", f"--property=InaccessiblePaths={outside}",
               sys.executable, "-c", PROBE, str(work), str(outside), str(outside / "secret"), *map(str, ports))
    seen = _answers(done.stdout)
    assert (seen["inside"], seen["outside"], seen["secret"], seen["link"]) == ("ok", "denied", "denied", "denied"), done.stderr


@mac_only
def test_a_unit_stops_at_its_time_limit(box):
    box("systemd-run", "--user", "--quiet", "--unit=slow", "--property=RuntimeMaxSec=1", "--property=TimeoutStopSec=1", "/bin/sh", "-c", "trap '' TERM; sleep 60")
    for _ in range(60):
        shown = box("systemctl", "--user", "show", "slow.service", "--property=ActiveState,Result").stdout
        if "ActiveState=active" not in shown:
            break
        time.sleep(0.25)
    assert "Result=timeout" in shown


@mac_only
def test_a_unit_started_from_a_thread_that_blocks_signals_can_be_stopped(box):
    """本体は合図を止めて待つ。それを引き継ぐと、停止の合図が届かず止められなかった（2026-12-23）。"""
    held = {signal.SIGTERM, signal.SIGINT}
    box("systemd-run", "--user", "--quiet", "--unit=held", "/bin/sleep", "60", preexec_fn=lambda: signal.pthread_sigmask(signal.SIG_BLOCK, held))
    assert box("systemctl", "--user", "stop", "held.service").returncode == 0
    assert box("systemctl", "--user", "is-active", "held.service").stdout.strip() != "active"


@mac_only
@pytest.mark.parametrize("args", [
    ("systemd-run", "--user", "--property=PrivateNetwork=yes", "/bin/echo"), ("systemd-run", "--user", "--scope", "/bin/echo"),
    ("podman", "run", "--privileged", "--rootfs", "/x", "/bin/echo"), ("podman", "run", "--device", "/dev/x", "--rootfs", "/x", "/bin/echo"),
    ("systemd-run", "--user", "--unit=x", "--property=ProtectHome=read-only", "/bin/echo"),
    ("podman", "run", "--network", "bridge", "--rootfs", "/x", "/bin/echo"), ("podman", "build", "."), ("systemctl", "--user", "enable", "x"),
])
def test_unknown_requests_are_refused_instead_of_ignored(tmp_path, args):
    """守りの指定を読み飛ばすと、守っているつもりで守れない。知らない指定では動かさない。"""
    done = subprocess.run([sys.executable, "-I", mac_tool.__file__, str(tmp_path / "s"), *args], capture_output=True, text=True, timeout=60, check=False)
    assert done.returncode != 0 and "macOS" in done.stderr


@mac_only
def test_a_path_cannot_add_rules_to_the_profile():
    with pytest.raises(ValueError):
        seatbelt.profile(seatbelt.Rules("x", [("/tmp/a\n(allow default)", "rw")]))
    assert '\\")' in seatbelt.profile(seatbelt.Rules("x", [('/tmp/a")', "rw")]))


def test_linux_answers_are_unchanged(tmp_path, monkeypatch):
    """Linux の窓口: 道具は PATH から探し、足した口は何も変えない。"""
    linux = LinuxPlatform()
    monkeypatch.setattr(shutil, "which", lambda name: f"/usr/bin/{name}")
    assert [linux.tool(n) for n in ("systemd-run", "systemctl", "podman")] == ["/usr/bin/systemd-run", "/usr/bin/systemctl", "/usr/bin/podman"]
    assert linux.unit_hides(["/a"], keep=None) == linux.unit_binds(1) == [] and linux.forget_env("HOME") is None and linux.tree_cpu_seconds(1) is None
    assert (linux.shared_loopback, linux.unit_timers, linux.data_disks, linux.box_browser, linux.needs_box) == (False, True, True, True, False)
    assert (linux.box_python, linux.binary_target) == ("/usr/bin/python3", "Linux x86-64")
    assert linux.repo_python(tmp_path) == tmp_path / ".venv" / "bin" / "python"


def test_linux_boxes_get_the_same_arguments(tmp_path, monkeypatch):
    """Linux の箱の引数に、Mac のための port の公開が混ざらない。"""
    from app.maintenance import sandbox

    monkeypatch.setattr(host, "tool", lambda name: f"/usr/bin/{name}", raising=False)
    monkeypatch.setattr(sandbox, "_rootfs", lambda: tmp_path, raising=False)
    argv = sandbox.container_argv(["/bin/true"], workdir=tmp_path, writable=[tmp_path], network="none")
    assert argv[:2] == ["/usr/bin/podman", "run"] and "-p" not in argv


@mac_only
def test_other_spellings_of_a_hidden_place_stay_hidden(box, places):
    """隠す場所を別の書き方（大文字小文字・/System/Volumes/Data・/.vol）で指しても、指定の側が別の書き方でも読めない。"""
    work, outside = places
    info = (outside / "secret").stat()
    names = [str(outside / "secret"), str(outside).upper() + "/SECRET", f"/System/Volumes/Data{outside}/secret", f"/.vol/{info.st_dev}/{info.st_ino}"]
    for hidden in (str(outside), str(outside).upper(), f"/System/Volumes/Data{outside}"):
        done = box("systemd-run", "--user", "--quiet", "--wait", "--pipe", "--collect", "--unit=t", "--property=ProtectSystem=strict",
                   f"--property=ReadWritePaths={work}", f"--property=InaccessiblePaths={hidden}", "/bin/sh", "-c",
                   'for p in "$@"; do cat "$p" 2>/dev/null; done; echo end', "sh", *names)
        assert done.stdout == "end\n", hidden


@pytest.mark.parametrize(("folds", "refused"), [(True, True), (False, False)])
def test_the_box_guard_knows_other_spellings_of_secret_places(tmp_path, monkeypatch, folds, refused):
    """`~/.SSH` は、大文字と小文字を区別しない OS（macOS）では `~/.ssh` と同じ場所なので断る。区別する Linux では今までどおり。"""
    from app.maintenance import cli_box

    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / ".ssh").mkdir()
    monkeypatch.setattr(host, "folds_case", folds, raising=False)
    with pytest.raises(cli_box.BoxError):
        cli_box.guard([tmp_path / ".ssh"], [])
    if refused:
        with pytest.raises(cli_box.BoxError):
            cli_box.guard([tmp_path / ".SSH"], [])
    else:
        cli_box.guard([tmp_path / ".SSH"], [])


@mac_only
def test_the_terminal_can_see_and_interrupt_its_foreground_command(tmp_path):
    """端末の作業場所の表示と、前面のコマンドだけを止める合図が、/proc の無い OS でも効く。"""
    import pty

    pid, fd = pty.fork()
    if pid == 0:
        os.chdir(tmp_path)
        os.execv("/bin/sh", ["sh", "-i"])
    try:
        os.write(fd, b"sleep 60\n")
        for _ in range(50):
            groups = host.terminal_groups(pid)
            if groups and groups[0] != groups[1] > 1:
                break
            time.sleep(0.1)
        assert groups and groups[0] == pid != groups[1]
        assert host.process_name_and_cwd(pid)[1] == os.path.realpath(tmp_path)
    finally:
        os.killpg(groups[1], signal.SIGKILL)
        os.kill(pid, signal.SIGKILL)
        os.close(fd)                    # 先に閉じる。開いたままだと、macOS は残った出力を待って子が終わらない
        os.waitpid(pid, 0)


@mac_only
def test_three_dimensional_models_are_served_with_their_type():
    """Mac の Python は .glb を知らず、Project Lab の 3D が「ただのデータ」として渡っていた。"""
    import mimetypes

    assert mimetypes.guess_type("scene.glb")[0] == "model/gltf-binary"


@mac_only
def test_the_lean_check_runs_in_a_box_without_network(tmp_path, ports):
    """Lean の検証（AI が書いた証明を動かす）は、作業フォルダの外へ書けず、通信もできない箱の中で動く。偽の lean で囲いだけを見る。"""
    from app.commander import lean_check

    root = Path(os.path.realpath(tmp_path))
    (root / "tc" / "bin").mkdir(parents=True)
    (root / "work").mkdir()
    lean = root / "tc" / "bin" / "lean"
    lean.write_text(f"#!/bin/sh\necho made > made; echo x > {root}/outside; curl -s -m 3 http://127.0.0.1:{ports[0]}/ && echo net; echo end $1\n")
    lean.chmod(0o755)
    runner, name = lean_check._make_runner(root / "tc")
    code, text = runner(["-o"], root / "work", 30)
    assert name == "podman" and code == 0 and text.rstrip().endswith("end -o"), text
    assert (root / "work" / "made").is_file() and not (root / "outside").exists() and "net" not in text.split()


def test_without_a_box_the_mac_refuses_instead_of_running_unguarded(tmp_path, monkeypatch):
    """箱が使えないとき、Mac は囲いなしへ逃がさず理由を出す。Linux は今までどおり（どちらも OS の答えだけで決まる）。"""
    from app.commander import lean_check
    from app.integrations.opencode import provider

    monkeypatch.setattr(host, "tool", lambda name: None)
    monkeypatch.setattr(host, "needs_box", True, raising=False)
    monkeypatch.setattr(lean_check, "_toolchain", lambda: tmp_path)
    spec, proof = b"def a_spec : Prop := 2 + 2 = 4\n", b"import Spec\ntheorem a : a_spec := by\n  decide\n"
    result = lean_check.check_sources("Spec.lean", spec, "Proof.lean", proof, [{"theorem": "a", "statement": "a_spec"}],
                                      expected_sha256=lean_check.sha256_of(spec))
    assert result["status"] == "error" and "箱" in result["reasons"][0], result
    monkeypatch.setattr(provider, "get_settings", lambda: {**provider.DEFAULT_SETTINGS})
    with pytest.raises(provider.CodeAgentError, match="箱"):
        provider._launch("v2", ["opencode2"], tmp_path, tmp_path, interactive=True)
    monkeypatch.setattr(host, "needs_box", False, raising=False)
    assert provider._launch("v2", ["opencode2"], tmp_path, tmp_path, interactive=True)[0] == ["opencode2"]


BINDS = """
import socket, sys
def t(name, port, *places, kind=socket.SOCK_STREAM):
    for place in places or ("127.0.0.1", "::1"):
        with socket.socket(socket.AF_INET6 if ":" in place else socket.AF_INET, kind) as s:
            try: s.bind((place, port)); print(name, "ok")
            except PermissionError: print(name, "denied")
            except OSError as e: print(name, e.strerror)
"""


def _free() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


@mac_only
@pytest.mark.parametrize("kind", ["box", "host-network box", "unit"])
def test_a_box_cannot_take_a_port_aonexis_uses(box, places, tmp_path, kind):
    """AONEXIS が使う番号（本体・ランタイム・中継。ここでは偽の番号）は、IPv4・IPv6・全部の口・UDP のどれでも先に取れない。空き番号とほかの番号は使える。

    根拠: 2026-12-23 の評価。箱の 127.0.0.1 は Mac と同じなので、止まっている間の本体の番号や、127.0.0.1 だけで待つ番号の ::1 側を取れた。"""
    work, _outside = places
    own, other = _free(), _free()
    (tmp_path / "state" / mac_tool.OWN_PORTS).write_text(f"{own}\n")
    code = BINDS + f"""
t("own", {own}, "127.0.0.1", "::1", "0.0.0.0", "::"); t("own", {own}, kind=socket.SOCK_DGRAM); t("other", {other}); t("any", 0); t("range", 20005)
"""
    if kind == "unit":
        done = box("systemd-run", "--user", "--quiet", "--wait", "--pipe", "--collect", "--unit=t", "--property=ProtectSystem=strict", sys.executable, "-c", code)
    else:
        done = box("podman", "run", "--rm", "--network", "none" if kind == "box" else "host", "-v", f"{work}:{work}:rw", "-w", str(work), "--rootfs", "/x",
                   sys.executable, "-c", code)
    seen = {(name, result) for name, _, result in (line.partition(" ") for line in done.stdout.splitlines())}
    assert {("own", "denied"), ("other", "ok"), ("any", "ok")} <= seen, done.stderr
    assert not {("own", "ok"), ("other", "denied"), ("any", "denied")} & seen
    if kind != "box":                # 自分へ割り当てられた分に当たることがあるのは box だけ
        assert ("range", "denied") in seen


@mac_only
def test_only_the_owner_can_wait_on_its_ports(box, places, tmp_path):
    """公開した番号・割り当てられた番号は、その箱だけが使える。中継は、自分の番号を名指しされたときだけ待てる。"""
    work, _outside = places
    relay, serve = _free(), _free()
    (tmp_path / "state" / mac_tool.OWN_PORTS).write_text(f"{relay} {serve}")
    base = ("-v", f"{work}:{work}:rw", "-w", str(work), "--rootfs", "/x", sys.executable, "-c")
    assert box("podman", "pod", "create", "--name", "p", "--network", f"pasta:-T,{relay}", "-p", f"127.0.0.1:{serve}:{serve}").returncode == 0
    code = BINDS + f"import os\nt('relay', {relay}); t('serve', {serve}); t('mine', int(os.environ['PORT']))\nprint('port', os.environ['PORT'])"
    first = box("podman", "run", "--rm", "--pod", "p", *base, code).stdout.splitlines()
    assert set(first[:-1]) == {"relay denied", "serve ok", "mine ok"}
    second = box("podman", "run", "--rm", "--network", "none", *base, BINDS + f"t('theirs', {first[-1].split()[1]})")
    assert set(second.stdout.splitlines()) == {"theirs denied"}, second.stderr
    unit = box("systemd-run", "--user", "--quiet", "--wait", "--pipe", "--collect", "--unit=t", "--property=ProtectSystem=strict",
               f"--property=SocketBindAllow=tcp:{relay}", sys.executable, "-c", BINDS + f"t('relay', {relay}); t('serve', {serve})")
    assert set(unit.stdout.splitlines()) == {"relay ok", "serve denied"}, unit.stderr


@mac_only
def test_a_box_is_refused_when_the_port_list_is_missing(box, tmp_path):
    (tmp_path / "state" / mac_tool.OWN_PORTS).unlink()
    done = box("podman", "run", "--rm", "--network", "none", "--rootfs", "/x", "/bin/echo", "ran")
    assert done.returncode != 0 and "番号の一覧" in done.stderr and "ran" not in done.stdout


def test_the_port_list_covers_the_server_and_registered_apps(admin_client, monkeypatch):
    """一覧は、設定・登録から作る。登録した番号が増えれば入る。"""
    from app.addons import registry
    from app.config import get_config
    from app.database import SessionLocal
    from app.maintenance import cli_box, own_ports
    from app.models import ManagedApplication
    from app.models_mgmt import local_llm, nodes

    monkeypatch.setattr(local_llm, "endpoint_ports", lambda: {28081})
    monkeypatch.setattr(nodes, "list_nodes", lambda: [{"base_url": "http://127.0.0.1:28082/v1"}, {"base_url": "http://192.0.2.1:28083/v1"}])
    monkeypatch.setattr(registry, "manifests", lambda **_kw: [(SimpleNamespace(runtime=SimpleNamespace(base_url="http://127.0.0.1:28085")), ())])
    with SessionLocal() as db:
        row = ManagedApplication(name="own-ports", application_type="web", web_port=28084)
        db.add(row)
        db.commit()
        try:
            found = own_ports.own_ports()
        finally:
            db.delete(row)
            db.commit()
    assert {get_config().server.port, 28081, 28082, 28084, 28085, 8888, cli_box.ASSISTANT_PORT_BASE} <= found and 28083 not in found


ARGUMENTS = """
import ctypes, sys
size, text = ctypes.c_size_t(1 << 20), ctypes.create_string_buffer(1 << 20)
ctypes.CDLL(None).sysctl((ctypes.c_int * 3)(1, 49, int(sys.argv[1])), 3, text, ctypes.byref(size), None, 0)
sys.stdout.buffer.write(text.raw[:size.value])
"""


def _shown(pid: int) -> str:
    """ほかのプロセスから見える、引数と環境変数。"""
    return subprocess.run([sys.executable, "-c", ARGUMENTS, str(pid)], capture_output=True, timeout=20, check=True).stdout.decode("utf-8", "replace")


@mac_only
def test_the_supervisor_does_not_expose_the_keys_it_hands_over(box, places, tmp_path):
    """箱へ渡す鍵と、頼んだ側から引き継いだ鍵を、見守りの引数・環境変数に残さない。

    根拠: 2026-12-23 の評価。macOS では、同じ利用者のプロセスの引数と環境変数を、箱の中からも読める。"""
    work, _outside = places
    (tmp_path / "key.env").write_text("FILE_KEY=secret-file\n")
    run = ("podman", "run", "--rm", "--network", "none", "--name", "k", "-v", f"{work}:{work}:rw", "-w", str(work), "-e", "ARG_KEY=secret-arg",
           "--env-file", str(tmp_path / "key.env"))
    tail = ("--rootfs", "/x", "/bin/sh", "-c", "echo $FILE_KEY $ARG_KEY > got; exec sleep 60")
    outer = {**os.environ, "OUTER_KEY": "secret-outer"}
    state = tmp_path / "state" / "k.json"

    def look() -> str:
        for _ in range(100):
            if (work / "got").is_file() and (work / "got").read_text().strip() and state.is_file():
                break
            time.sleep(0.1)
        assert (work / "got").read_text() == "secret-file secret-arg\n"          # 箱の中の処理には届く
        text = _shown(json.loads(state.read_text())["supervisor"][0])
        (work / "got").unlink()
        return text

    front = subprocess.Popen([sys.executable, "-I", mac_tool.__file__, str(tmp_path / "state"), *run, *tail], env=outer)
    try:
        seen = look()
        assert "mac_tool" in seen and "secret-" not in seen
    finally:
        box("podman", "rm", "-f", "k")
        front.wait(20)
    assert box(*run, "-d", *tail, env=outer).returncode == 0
    seen = look()
    assert "mac_tool" in seen and "secret-" not in seen


@mac_only
def test_a_relay_forgets_its_key_after_reading_it():
    """中継は、読み終えた鍵の環境変数を消す（自分では読め、ほかからは見えない）。"""
    code = "import os,sys\nfrom app.platforms import host\nk = os.environ['RELAY_KEY']\nhost.forget_env('RELAY_KEY')\nprint(k, flush=True)\nsys.stdin.read()"
    process = subprocess.Popen([sys.executable, "-c", code], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, cwd=Path(__file__).parents[1],
                               env={**os.environ, "RELAY_KEY": "secret-relay", "KEPT": "still-here"})
    try:
        assert process.stdout.readline() == "secret-relay\n"
        seen = _shown(process.pid)
        assert "secret-relay" not in seen and "still-here" in seen
    finally:
        process.communicate(timeout=20)


@mac_only
def test_an_open_udp_port_is_closed_but_lookups_are_not(box, places):
    """外からも届く UDP の待ち受けは止める。DNS の問い合わせのような、番号を OS に任せた UDP では止めない。"""
    work, _outside = places
    code = """
import socket, sys, time
s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
s.bind(("0.0.0.0", int(sys.argv[1])))
time.sleep(4)
print("alive")
"""
    run = ("podman", "run", "--rm", "--network", "none", "-v", f"{work}:{work}:rw", "-w", str(work), "--rootfs", "/x", sys.executable, "-c", code)
    lookup, waiting = box(*run, "0"), box(*run, "28777")
    assert lookup.stdout == "alive\n", lookup.stderr
    assert waiting.stdout == "" and "28777" in waiting.stderr


@mac_only
def test_an_idle_box_only_looks_at_new_processes(tmp_path, monkeypatch):
    """見守りの負荷: 何も起きていなければ、機械の全部のプロセスを毎回は調べない。片付けのときは全部を調べる。"""
    store = mac_supervisor.Store(tmp_path / "s")
    supervisor = mac_supervisor.Supervisor(store, {"name": "a", "boxes": ["a"]}, foreground=True)
    supervisor.child = subprocess.Popen(["/bin/sleep", "30"])
    asked: list[int] = []
    monkeypatch.setattr(seatbelt, "members", lambda name, pids=None: asked.append(len(pids)) or [])
    try:
        supervisor._tracked()
        supervisor._tracked(full=False)
        supervisor._tracked()
    finally:
        supervisor.child.kill()
        supervisor.child.wait()
    assert asked[0] > 50 and asked[1] < asked[0] / 4 and asked[2] > 50


@mac_only
def test_the_chat_server_box_may_wait_on_its_own_port(tmp_path, monkeypatch):
    """OpenCode の会話サーバーの番号は「AONEXIS が使う番号」なので、その箱にだけ名指しで許す（中継の pod を使わないとき）。"""
    from app.integrations.opencode import provider
    from app.maintenance import sandbox

    for name in ("project", "config"):
        (tmp_path / name).mkdir()
    monkeypatch.setattr(host, "tool", lambda name: f"/tools/{name}")
    monkeypatch.setattr(provider, "get_settings", lambda: {**provider.DEFAULT_SETTINGS})
    monkeypatch.setattr(provider, "data_dir", lambda: tmp_path / "data")
    monkeypatch.setattr(sandbox, "_data_dir", lambda: tmp_path / "data")
    monkeypatch.setattr(provider.Path, "home", lambda: tmp_path / "home")
    argv, _env = provider._launch("v2", ["opencode2", "serve", "--port", "18345"], tmp_path / "project", tmp_path / "config", interactive=False)
    assert argv[argv.index("-p") + 1] == "127.0.0.1:18345:18345"
    monkeypatch.setattr(host, "shared_loopback", False)
    assert "-p" not in provider._launch("v2", ["opencode2", "serve", "--port", "18345"], tmp_path / "project", tmp_path / "config", interactive=False)[0]


def test_dev_ports_never_include_a_port_aonexis_uses(tmp_path, monkeypatch):
    """目的: 利用者が AONEXIS に決めた番号が、箱へ割り当てる範囲（20000 番台）にあっても、箱へ渡さない。持ち主の無くなった組は戻る。
    根拠: 2026-12-23 の評価。本体が止まっている間に、箱が 20005 を取れた。見守りごと落ちた箱の組は、ずっと戻らなかった。
    対象: file:backend/app/platforms/mac_tool.py。評価: 割り当てられた番号。"""
    store = mac_supervisor.Store(tmp_path / "s")
    store.directory.mkdir(exist_ok=True)
    monkeypatch.setattr(mac_tool, "DEV_PORTS", range(20000, 20020))
    monkeypatch.setattr(mac_tool.seatbelt, "members", lambda *_a: [])
    (store.directory / mac_tool.OWN_PORTS).write_text("20005\n")
    assert 20005 in mac_tool._closed_ports(store, [])
    assert mac_tool._dev_ports(store, "one") == list(range(20010, 20020))
    assert mac_tool._dev_ports(store, "two") == []
    claim = store.directory / "dev-20010"
    os.utime(claim, (1, 1))
    store.write("one", {"name": "one", "kind": "box", "active": True, "supervisor": [2**22, 1.0]})        # 見守りは落ちている
    assert mac_tool._dev_ports(store, "two")[0] == 20010
    os.utime(claim, (1, 1))
    store.write("two", {"kind": "pod"})
    assert mac_tool._dev_ports(store, "three") == []
    mac_tool._give_back(store, [20010])
    assert mac_tool._dev_ports(store, "three")[0] == 20010


@mac_only
def test_a_box_without_internet_receives_no_udp(box, places, tmp_path):
    """目的: 外へ出ない箱は、番号を選んでも・替え続けても、UDP を受け取れない。TCP の開発サーバーへは箱の中からつながる。
    根拠: 2026-12-23 の評価。見張りは「同じ番号が 2 回続けて見えた」ものだけを止めるので、49152 以上の番号や、替え続ける待ち方には届き続けた。
    対象: file:backend/app/platforms/seatbelt.py。評価: 箱の中で受け取った数と断られ方。箱が終わると番号の組も戻る。"""
    work, _outside = places
    port = 50123
    code = f"""
import os, socket, time
s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
s.bind(("0.0.0.0", {port})); s.settimeout(2)
try: print("udp", s.recvfrom(9))
except OSError as e: print("udp", e.errno)
w = socket.create_server(("127.0.0.1", int(os.environ["PORT"])))
c = socket.create_connection(w.getsockname(), 3); c.send(b"x"); print("tcp", w.accept()[0].recv(1))
"""
    stop = threading.Event()

    def send():
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sender:
            while not stop.wait(0.05):
                sender.sendto(b"x", ("127.0.0.1", port))

    thread = threading.Thread(target=send)
    thread.start()
    try:
        done = box("podman", "run", "--rm", "--network", "none", "-v", f"{work}:{work}:rw", "-w", str(work), "--rootfs", "/x", sys.executable, "-c", code)
    finally:
        stop.set()
        thread.join()
    assert done.stdout.splitlines() == ["udp 1", "tcp b'x'"], done.stderr
    assert not list((tmp_path / "state").glob("dev-*"))


@mac_only
def test_a_pod_made_before_the_update_still_takes_boxes(box, tmp_path):
    """更新の前に作った pod の状態には listen が無い。箱を足しても落ちない。"""
    assert box("podman", "pod", "create", "--name", "p", "--network", "pasta:-o,127.0.0.1").returncode == 0
    path = next(p for p in (tmp_path / "state").glob("*.json") if json.loads(p.read_text()).get("kind") == "pod")
    state = json.loads(path.read_text())
    state.pop("listen")
    path.write_text(json.dumps(state))
    assert box("podman", "run", "--rm", "--pod", "p", "--rootfs", "/x", "/bin/echo", "ran").stdout == "ran\n"
