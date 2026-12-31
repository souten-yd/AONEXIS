"""どの箱にも同じ守りが付くこと（maintenance/sandbox.container_argv）と、箱が無いときに囲いなしで動かさないこと。

目的: 箱の守りを呼ぶ側の書き忘れに任せない。中で動くコードが、この機械のメモリを使い切る・権限を取り戻す・隠した場所を読むことが、どの箱でもできないようにする。
評価: 引数（全部の呼び元が通る 1 か所）と、本物の箱（Linux は podman、Mac は sandbox-exec。箱を使えない所では理由つきで飛ばす）で実際に攻めた結果。
対象: file:backend/app/maintenance/sandbox.py file:backend/app/integrations/opencode/provider.py file:backend/app/commander/lean_check.py
根拠: docs/design-resilience-and-security.md の 5 節（2026-12-28）。それまで上限があるのは配る仕事と Skill の検査だけで、OpenCode・担い手・作業場の箱には無かった。
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from app.maintenance import sandbox
from app.platforms import host

GUARD = {"--cap-drop=all", "--security-opt=no-new-privileges"}


@pytest.fixture
def argv_of(monkeypatch, tmp_path):
    """podman を呼ばずに、箱の引数だけを作る。"""
    monkeypatch.setattr(sandbox, "host", type("Host", (), {"tool": staticmethod(lambda name: "/usr/bin/podman"), "shared_loopback": False,
                                                           "memory": staticmethod(host.memory), "install_command": staticmethod(host.install_command)}))
    monkeypatch.setattr(sandbox, "_rootfs", lambda: tmp_path / "rootfs")
    return lambda **more: sandbox.container_argv(["true"], workdir=tmp_path, writable=[tmp_path], **more)


@pytest.fixture
def real_box():
    from app.work import container

    _tools, reason = container.examine()
    if reason:
        pytest.skip(f"ここでは箱を起こせない: {reason[:150]}")


def inside(argv: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(argv, capture_output=True, text=True, timeout=90, env=sandbox.host_env(), check=False)


def test_every_box_has_limits_even_when_the_caller_forgets(argv_of):
    """目的: 呼ぶ側が何も書かなくても、権限なし・メモリ・プロセスの数の上限が付くこと。
    評価: 何も渡さない箱・値を渡した箱・起こすユニットの上限に入れる箱（cgroup を作らない。上限は 2 重に書かない）の引数。
    対象: sandbox.container_argv。根拠: OpenCode・担い手の箱に上限が無く、1 つの試験の暴走で機械ごと止まりえた（2026-12-28 の調べ）。"""
    plain, small, unit = set(argv_of()), set(argv_of(memory_gb=1, pids=128)), set(argv_of(in_unit=True))
    assert GUARD <= plain and {"--memory=4096m", "--memory-swap=4096m", "--pids-limit=4096"} <= plain
    assert GUARD <= small and {"--memory=1024m", "--memory-swap=1024m", "--pids-limit=128"} <= small
    assert GUARD <= unit and "--cgroups=disabled" in unit and not any(a.startswith(("--memory", "--pids")) for a in unit)


def test_boxes_for_development_get_room_and_the_setting_wins(monkeypatch):
    """目的: 中でビルドも試験もする箱は広く取り、狭ければ利用者が変えられること。
    評価: 96 GB・12 GB の機械での自動の値と、設定した値。止まったときの言葉に、上限と設定の名前が出ること（ほかの終わり方では何も足さない）。
    対象: sandbox.work_gb・over_limit_note。根拠: 配る仕事の 4 GB を開発の箱へそのまま使うと、大きいビルドが理由も分からずに止まる。"""
    from types import SimpleNamespace

    from app.config import get_config

    room = lambda gb: monkeypatch.setattr(type(host), "memory", lambda self: SimpleNamespace(total=gb * 2**30))  # noqa: E731
    room(96)
    assert sandbox.work_gb() == 32
    room(12)
    assert sandbox.work_gb() == 8
    monkeypatch.setattr(get_config().security, "box_memory_gb", 20)
    assert sandbox.work_gb() == 20
    assert "20 GB" in sandbox.over_limit_note(137) and "security.box_memory_gb" in sandbox.over_limit_note(143)
    assert [sandbox.over_limit_note(code) for code in (0, 1, None, -15)] == ["", "", "", ""]


def test_hidden_places_are_covered_without_copying_what_is_below(argv_of, tmp_path):
    """目的: 隠した場所に、下にある中身が写り込まないこと。ファイルも隠せること。
    評価: フォルダの覆いに notmpcopyup が付き、ファイルには空の物が載る引数。対象: sandbox.container_argv の hide。
    根拠: podman の tmpfs は、既定で下の中身を写してから覆う。隠したつもりの鍵が推論 PC でそのまま読めた（2026-12-28 の実測）。"""
    folder, file = tmp_path / "data", tmp_path / "netrc"
    folder.mkdir()
    file.write_text("x")
    argv = argv_of(hide=[folder, file])
    cover = argv[argv.index("--tmpfs") + 1]
    assert cover.startswith(f"{folder}:") and "notmpcopyup" in cover.split(":")[1].split(",")
    assert f"/dev/null:{file}:ro" in argv


def test_code_in_a_real_box_cannot_read_what_is_hidden_or_regain_rights(tmp_path, real_box):
    """目的: 本物の箱の中から、隠した場所を読めず、覆いを外せず、権限を取り戻せないこと。
    評価: 中の Python が、隠したフォルダの鍵・隠したファイルを読もうとし、自分の権限を見る。隣の見えるファイルは読める（隠した所だけが見えない）。
    対象: sandbox.container_argv。根拠: 引数の形だけでは、上の写り込みに気づけなかった。"""
    place = tmp_path / "home"
    work, data = place / "work", place / "data"
    work.mkdir(parents=True)
    data.mkdir()
    (data / "secret.key").write_text("FAKE-SECRET")
    (place / "netrc").write_text("FAKE-NETRC")
    (place / "plain.txt").write_text("見える")
    code = """
import pathlib, sys
place = pathlib.Path(sys.argv[1])
def tell(what, path):
    try: print(what, path.read_text())
    except OSError as error: print(what, type(error).__name__)
tell("鍵", place / "data" / "secret.key"); tell("ファイル", place / "netrc"); tell("となり", place / "plain.txt")
if sys.platform == "linux":
    print([line.split()[1] for line in open("/proc/self/status") if line.startswith(("CapEff", "CapBnd", "NoNewPrivs"))])
"""
    argv = sandbox.container_argv([host.box_python, "-c", code, str(place)], workdir=work, writable=[work], readonly=[place, Path(sys.prefix)],
                                  hide=[data, place / "netrc"], network="none")
    done = inside(argv)
    assert done.returncode == 0, done.stderr
    assert "FAKE" not in done.stdout and "となり 見える" in done.stdout
    if sys.platform == "linux":
        assert "['0000000000000000', '0000000000000000', '1']" in done.stdout


def test_a_real_box_is_stopped_at_its_memory_limit(tmp_path, real_box):
    """目的: 箱の中の暴走が、箱の上限で止まること（この機械の空きを食いつぶさない）。
    評価: 上限 256 MB の箱で 3 GB まで取り続ける Python が、終わりまで行けずに外から止められる。対象: sandbox.container_argv の memory_gb。
    根拠: 上限が引数に書いてあっても、cgroup が渡っていない機械では効かない。"""
    code = "import time\nhog = []\nfor _ in range(150):\n    hog.append(b'x' * 20_000_000); time.sleep(0.02)\nprint('終わりまで行けた')"
    done = inside(sandbox.container_argv([host.box_python, "-c", code], workdir=tmp_path, writable=[tmp_path], readonly=[Path(sys.prefix)], network="none", memory_gb=0.25))
    assert done.returncode in (137, 143) and "終わりまで行けた" not in done.stdout, (done.returncode, done.stderr[-300:])


def test_without_a_box_nothing_runs_unguarded(tmp_path, monkeypatch):
    """目的: 箱を作れない機械で、囲いなしへ逃げずに、理由と直し方を出すこと（Linux も Mac も同じ）。
    評価: podman が無い機械で、OpenCode の起動・Lean の検証・設定の画面へ渡す値・点検。利用者が「囲いなし」を選んでいるときだけ、そのまま動く。
    対象: sandbox.container_argv・provider._launch・box_problem・lean_check.check_sources・diagnostics.selftest。根拠: Linux は podman が無いと、黙って利用者と同じ権限で動いていた。"""
    from app.commander import lean_check
    from app.diagnostics import selftest
    from app.integrations.opencode import provider

    monkeypatch.setattr(host, "tool", lambda name: None)
    monkeypatch.setattr(type(host), "install_command", lambda self, package: f"入れる {package}")
    monkeypatch.setattr(provider, "get_settings", lambda: {**provider.DEFAULT_SETTINGS})
    with pytest.raises(provider.CodeAgentError, match="箱.*入れる podman.*切ると"):
        provider._launch("v2", ["opencode2"], tmp_path, tmp_path, interactive=True)
    with pytest.raises(sandbox.SandboxError, match="入れる podman"):
        sandbox.container_argv(["true"], workdir=tmp_path, writable=[tmp_path])
    assert "OpenCode" in provider.box_problem() and selftest._opencode_box()[0] is False
    monkeypatch.setattr(lean_check, "_toolchain", lambda: tmp_path)
    spec, proof = b"def a_spec : Prop := 2 + 2 = 4\n", b"import Spec\ntheorem a : a_spec := by\n  decide\n"
    result = lean_check.check_sources("Spec.lean", spec, "Proof.lean", proof, [{"theorem": "a", "statement": "a_spec"}], expected_sha256=lean_check.sha256_of(spec))
    assert result["status"] == "error" and "入れる podman" in result["reasons"][0], result
    monkeypatch.setattr(provider, "get_settings", lambda: {**provider.DEFAULT_SETTINGS, "isolation": "host"})
    assert provider._launch("v2", ["opencode2"], tmp_path, tmp_path, interactive=True)[0] == ["opencode2"] and provider.box_problem() == ""
