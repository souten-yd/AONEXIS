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
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from app.platforms import host, mac_tool, seatbelt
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


@pytest.mark.parametrize("args", [
    ("systemd-run", "--user", "--property=PrivateNetwork=yes", "/bin/echo"), ("systemd-run", "--user", "--scope", "/bin/echo"),
    ("podman", "run", "--privileged", "--rootfs", "/x", "/bin/echo"), ("podman", "run", "--device", "/dev/x", "--rootfs", "/x", "/bin/echo"),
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
    assert linux.unit_hides(["/a"], keep=None) == [] and linux.tree_cpu_seconds(1) is None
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
