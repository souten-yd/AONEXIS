"""Files の拒否リスト。

目的: 秘密（認証情報・署名鍵・鍵の保存庫）は読むのも書くのも拒否し、本番の起動設定（systemd の unit・
シェルの rc・autostart）は書くのだけ拒否する。判定はパスの正規化（symlink・..）の後で行う。
根拠: 2026-11-29 全体の監査 §2.4（~/.claude・~/.codex・~/.keys・~/.config/gh などが読めた）。
"""
import os

import pytest

from app.files import service


@pytest.fixture()
def home(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(service.Path, "home", classmethod(lambda cls: home))
    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setattr(service, "data_dir", lambda: data)
    monkeypatch.setattr(service, "allowed_roots", lambda: [home.resolve(), data.resolve()])
    return home


SECRETS = [".claude/.credentials.json", ".codex/auth.json", ".keys/media-forge.pem", ".config/gh/hosts.yml",
           ".config/sonicforge/release/key.pem", ".local/share/opencode/auth.json", ".ssh/id_ed25519",
           ".gnupg/pubring.kbx", ".npmrc", ".netrc", ".git-credentials", ".config/google-chrome/Default/Cookies",
           ".mozilla/firefox/x/logins.json"]


@pytest.mark.parametrize("relative", SECRETS)
def test_secrets_are_denied_for_read_and_write(home, relative):
    target = home / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("x")
    with pytest.raises(service.FileAccessError):
        service.resolve(str(target))
    with pytest.raises(service.FileAccessError):
        service.read_text(str(target))
    with pytest.raises(service.FileAccessError):
        service.resolve(str(target), must_exist=False)


@pytest.mark.parametrize("relative", ["secret.key", "addon-token.key", "grd-tls.key", "control-deck.db"])
def test_data_key_store_is_denied(home, tmp_path, relative):
    target = tmp_path / "data" / relative
    target.write_text("x")
    with pytest.raises(service.FileAccessError):
        service.resolve(str(target))


def test_systemd_units_and_shell_rc_are_write_only_denied(home):
    unit = home / ".config" / "systemd" / "user" / "controldeck.service.d" / "x.conf"
    unit.parent.mkdir(parents=True)
    unit.write_text("[Service]\n")
    rc = home / ".bashrc"
    rc.write_text("")
    service.resolve(str(unit))           # 読むのは可
    for path in (unit, rc, home / ".config" / "autostart" / "a.desktop"):
        with pytest.raises(service.FileAccessError):
            service.write_text(str(path), "evil")
    with pytest.raises(service.FileAccessError):
        service.delete(str(rc))
    assert rc.read_text() == ""


def test_deny_is_checked_after_normalization(home):
    (home / ".claude").mkdir()
    (home / ".claude" / "c.json").write_text("x")
    (home / "docs").mkdir()
    # .. で抜ける
    with pytest.raises(service.FileAccessError):
        service.resolve(str(home / "docs" / ".." / ".claude" / "c.json"))
    # symlink で抜ける（読み・新規書き込み先が既存の symlink）
    os.symlink(home / ".claude" / "c.json", home / "docs" / "link.json")
    with pytest.raises(service.FileAccessError):
        service.resolve(str(home / "docs" / "link.json"))
    with pytest.raises(service.FileAccessError):
        service.write_text(str(home / "docs" / "link.json"), "evil")
    assert (home / ".claude" / "c.json").read_text() == "x"
    # 拒否の場所そのものが symlink でも拒否
    (home / "elsewhere").mkdir()
    (home / "elsewhere" / "k").write_text("x")
    (home / ".keys").symlink_to(home / "elsewhere")
    with pytest.raises(service.FileAccessError):
        service.resolve(str(home / "elsewhere" / "k"))


def test_ordinary_files_still_work(home):
    (home / "docs").mkdir()
    service.write_text(str(home / "docs" / "a.txt"), "hello")
    assert service.read_text(str(home / "docs" / "a.txt")) == "hello"
    assert service.rename(str(home / "docs" / "a.txt"), "b.txt").endswith("b.txt")


def test_programs_beside_the_checkout_are_write_only_denied(home, monkeypatch):
    """本体が使うプログラム（checkout の隣の bin・venv・tools）は、読めるが書けない。git の守りが信用する gh がここにある（2026-12-23 の再評価）。"""
    monkeypatch.setattr(service, "REPO_ROOT", home / "deck" / "app")
    for name in ("bin/gh", "venv/bin/python", "tools/node/bin/node"):
        place = home / "deck" / name
        place.parent.mkdir(parents=True)
        place.write_text("real")
        assert service.read_text(str(place)) == "real"
        for act in (lambda p=place: service.write_text(str(p), "evil"), lambda p=place: service.delete(str(p)),
                    lambda p=place: service.rename(str(p.parent), "aside"), lambda p=place: service.write_text(str(p.parent / "new"), "evil")):
            with pytest.raises(service.FileAccessError):
                act()
        assert place.read_text() == "real"
    with pytest.raises(service.FileAccessError):
        service.rename(str(home / "deck"), "aside")              # 上のフォルダごと動かす
    (home / "deck" / "notes").mkdir()
    service.write_text(str(home / "deck" / "notes" / "a.txt"), "ok")


def test_a_checkout_in_the_home_folder_leaves_the_users_folders_writable(home, monkeypatch):
    """checkout がホームの直下なら、隣の venv・tools は利用者の物かもしれないので断らない。bin だけ断る。"""
    monkeypatch.setattr(service, "REPO_ROOT", home / "app")
    for name in ("tools", "venv", "bin"):
        (home / name).mkdir()
    service.write_text(str(home / "tools" / "mine.sh"), "ok")
    service.write_text(str(home / "venv" / "mine.txt"), "ok")
    with pytest.raises(service.FileAccessError):
        service.write_text(str(home / "bin" / "gh"), "evil")


def test_every_place_trusted_for_gh_cannot_be_written(home, monkeypatch):
    """git の守りが本物の gh とみなす場所のうち、ホームの中にある物は、どれも Files から書けない。"""
    from app.security import git_guard

    monkeypatch.setenv("HOME", str(home))
    for module in (service, git_guard):
        monkeypatch.setattr(module, "REPO_ROOT", home / "deck" / "app")
    monkeypatch.setattr(git_guard.shutil, "which", lambda name: None)
    trusted = [path for path in git_guard._github_cli() if path.startswith(str(home))]
    assert len(trusted) == 3
    for path in trusted:
        with pytest.raises(service.FileAccessError):
            service.write_text(path, "evil")
