"""目的: Mac で Homebrew に入れた道具（tmux など）を常駐の AONEXIS から使え、足りない道具の案内が OS に合うこと。

根拠: 2026-12-21 利用者「MACはhomebrewなので、Terminalの表示を見直して。あと導入コードも違う。今Tmuxインストールしたけど使えない状態になってるので確認して」。
  launchd の常駐の PATH は /usr/bin:/bin:/usr/sbin:/sbin だけで /opt/homebrew/bin の tmux が見えず、画面は apt の命令を案内していた。
対象: platforms の tool_dirs・extend_path・install_command と、/terminals・/remote-desktop の案内の値。
評価: Mac は Homebrew の置き場をある物だけ PATH の後ろに足す（OS の道具を先に使う・二重に足さない）。案内は Mac が brew、Linux が apt。
"""
from app.platforms.base import HostPlatform
from app.platforms.linux import LinuxPlatform
from app.platforms.macos import MacPlatform


def test_mac_adds_existing_homebrew_dirs_after_the_system_ones(tmp_path, monkeypatch):
    brew, missing = tmp_path / "brew-bin", tmp_path / "nothing"
    brew.mkdir()
    monkeypatch.setattr(MacPlatform, "tool_dirs", (str(brew), str(missing)))
    env = {"PATH": "/usr/bin:/bin"}
    assert MacPlatform().extend_path(env) == [str(brew)]
    assert env["PATH"] == f"/usr/bin:/bin:{brew}"
    assert MacPlatform().extend_path(env) == [] and env["PATH"] == f"/usr/bin:/bin:{brew}"   # 二度目は足さない


def test_linux_and_unknown_hosts_leave_path_alone():
    for platform in (LinuxPlatform(), HostPlatform()):
        env = {"PATH": "/usr/bin:/bin"}
        assert platform.extend_path(env) == [] and env["PATH"] == "/usr/bin:/bin"


def test_install_hint_matches_the_os():
    assert MacPlatform().install_command("tmux") == "brew install tmux"
    assert MacPlatform().install_command("guacd") == ""      # Homebrew に無い。動かない命令を案内しない
    assert LinuxPlatform().install_command("tmux") == "sudo apt install tmux"


def test_the_installed_node_is_used_when_homebrew_has_none(tmp_path, monkeypatch):
    """目的: Homebrew の Node.js が無い Mac でも、OpenCode や AI の CLI を導入できること。
    根拠: install.sh が画面のビルド用に導入先へ Node.js を置くのに、常駐の PATH に無く「Node.js が必要です」と出ていた。
    対象: file:backend/app/platforms/macos.py（extend_path）
    評価: 新しい版の Node.js が最後に足され、npm の置き場は導入先の中。Homebrew などの npm があれば足さない。Linux は変わらない。"""
    monkeypatch.setattr(MacPlatform, "tool_dirs", ())
    for version in ("node-v9.1.0", "node-v26.15.1"):
        (tmp_path / "tools" / version / "bin").mkdir(parents=True)
        npm = tmp_path / "tools" / version / "bin" / "npm"
        npm.write_text("#!/bin/sh\n")
        npm.chmod(0o755)
    shared, node = tmp_path / "tools/npm-global/bin", tmp_path / "tools/node-v26.15.1/bin"
    env = {"PATH": "/usr/bin:/bin", "CONTROL_DECK_ROOT": str(tmp_path)}
    assert MacPlatform().extend_path(env) == [str(shared), str(node)]
    assert env["PATH"] == f"/usr/bin:/bin:{shared}:{node}" and env["npm_config_prefix"] == str(shared.parent)
    assert env["npm_config_cache"] == str(tmp_path / "cache/npm")
    brew = {"PATH": f"/usr/bin:{tmp_path}/tools/node-v9.1.0/bin", "CONTROL_DECK_ROOT": str(tmp_path)}
    assert MacPlatform().extend_path(brew) == [] and "npm_config_prefix" not in brew
    linux = {"PATH": "/usr/bin:/bin", "CONTROL_DECK_ROOT": str(tmp_path)}
    assert LinuxPlatform().extend_path(linux) == [] and linux["PATH"] == "/usr/bin:/bin"
