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
