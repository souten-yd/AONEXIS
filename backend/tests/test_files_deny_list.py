"""Files の拒否リスト。

目的: 秘密（認証情報・署名鍵・鍵の保存庫）は読むのも書くのも拒否し、本番の起動設定（systemd の unit・
シェルの rc・autostart）は書くのだけ拒否する。判定はパスの正規化（symlink・..）の後で行う。
根拠: 2026-11-29 全体の監査 §2.4（~/.claude・~/.codex・~/.keys・~/.config/gh などが読めた）。
"""
import os
import sys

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


@pytest.mark.parametrize("relative", [".tmux.conf", ".config/tmux/tmux.conf", ".tmux/plugins/x/x.tmux", ".zlogin", ".zlogout", ".config/zsh/a.zsh", ".oh-my-zsh/custom/a.zsh",
                                      ".bash_aliases", ".inputrc", ".cargo/env", ".nvm/nvm.sh", "bin/ls", ".config/opencode/plugins/a.js",
                                      ".opencode/plugins/a.js", ".vimrc", ".config/nvim/init.lua", ".zsh/a.zsh", "go/bin/x", ".bun/bin/x", ".volta/bin/node"])
def test_what_the_next_terminal_reads_cannot_be_written(home, relative):
    """次に端末か CLI を開いたときに動く物。画面（Files）だけを許した相手が、ここを通って端末と同じ事をできない。"""
    target = home / relative
    with pytest.raises(service.FileAccessError):
        service.resolve(str(target), must_exist=False)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("元")
    with pytest.raises(service.FileAccessError):
        service.write_text(str(target), "x")
    assert service.read_text(str(target)) == "元"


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


@pytest.fixture()
def programs(home, monkeypatch):
    """本体の置き場を、本物から切り離す。"""
    import shutil

    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("CONTROL_DECK_ROOT", raising=False)
    for name, value in {"prefix": home / "envs" / "deck", "base_prefix": home / "pythons" / "3.12", "executable": home / "envs" / "deck" / "bin" / "python"}.items():
        monkeypatch.setattr(sys, name, str(value))
    monkeypatch.setattr(shutil, "which", lambda name, *a, **k: None)
    monkeypatch.setattr(service, "REPO_ROOT", home / "CodeDEV" / "AONEXIS")
    return home


def _closed(place) -> None:
    """読めるが、書く・消す・動かす・上のフォルダごと動かすのは断る。"""
    place.parent.mkdir(parents=True, exist_ok=True)
    place.write_text("real")
    assert service.read_text(str(place)) == "real"
    for act in (lambda: service.write_text(str(place), "evil"), lambda: service.delete(str(place)), lambda: service.rename(str(place.parent), "aside")):
        with pytest.raises(service.FileAccessError):
            act()
    assert place.read_text() == "real"


def test_the_python_in_use_cannot_be_written(programs):
    """本体を動かしている Python（仮想環境と、その元）は、どこに置いてあっても書けない（2026-12-23 の再評価）。"""
    for name in ("envs/deck/bin/python", "envs/deck/lib/site.py", "pythons/3.12/lib/os.py"):
        _closed(programs / name)
    service.write_text(str(programs / "pythons" / "note.txt"), "ok")


def test_the_github_cli_in_use_cannot_be_written(programs, monkeypatch):
    """使っている gh と、そのリンク先の全部。同じフォルダの利用者の物は断らない。"""
    import shutil

    real, middle, used = (programs / name for name in ("apps/gh-2/gh", "links/gh", "mine/gh"))
    for place in (real, middle, used):
        place.parent.mkdir(parents=True)
    real.write_text("real")
    middle.symlink_to(real)
    used.symlink_to(middle)
    monkeypatch.setattr(shutil, "which", lambda name, *a, **k: str(used) if name == "gh" else None)
    for place in (real, middle, used):
        for act in (lambda p=place: service.write_text(str(p), "evil"), lambda p=place: service.delete(str(p)), lambda p=place: service.rename(str(p.parent), "aside")):
            with pytest.raises(service.FileAccessError):
                act()
    service.write_text(str(programs / "mine" / "tool.sh"), "ok")


@pytest.mark.parametrize("told", [True, False])
def test_the_install_folder_is_closed_wherever_the_data_is(programs, monkeypatch, told):
    """導入先（CONTROL_DECK_ROOT。渡されていなければ、使っている仮想環境の隣に env.sh がある所）のプログラムと設定。data はこの試験では別の場所。"""
    deck = programs / "deck"
    deck.mkdir()
    (deck / "env.sh").write_text("x")
    if told:
        monkeypatch.setenv("CONTROL_DECK_ROOT", str(deck))
    else:
        monkeypatch.setattr(sys, "prefix", str(deck / "venv"))
    for name in ("bin/cd-service", "venv/bin/python", "python/3.12/bin/python3", "tools/gh/gh", "run/web.sh", "config/x.yaml"):
        _closed(deck / name)
    with pytest.raises(service.FileAccessError):
        service.write_text(str(deck / "env.sh"), "evil")
    (deck / "notes").mkdir()
    service.write_text(str(deck / "notes" / "a.txt"), "ok")


def test_the_users_folders_beside_the_checkout_stay_writable(programs):
    for name in ("bin", "venv", "tools", "python", "run"):
        (programs / "CodeDEV" / name).mkdir(parents=True)
        service.write_text(str(programs / "CodeDEV" / name / "mine.sh"), "ok")


@pytest.mark.parametrize("prefix", ["/usr", "/usr/local", "home", "above"])
def test_a_shared_python_does_not_close_everything(programs, monkeypatch, prefix):
    """OS の Python や、ホームを含む場所が元のときは、Python そのものだけを断る。"""
    place = {"home": str(programs), "above": str(programs.parent)}.get(prefix, prefix)
    monkeypatch.setattr(sys, "base_prefix", place)
    assert service.Path(place) not in service._own_programs()
    (programs / "docs").mkdir()
    service.write_text(str(programs / "docs" / "a.txt"), "ok")
    _closed(programs / "envs" / "deck" / "bin" / "python")


def test_every_place_trusted_for_gh_cannot_be_written(programs, monkeypatch):
    """git の守りが本物の gh とみなす場所のうち、ホームの中にある物は、どれも Files から書けない。"""
    import shutil

    from app.security import git_guard

    monkeypatch.setenv("CONTROL_DECK_ROOT", str(programs / "deck"))
    monkeypatch.setattr(shutil, "which", lambda name, *a, **k: str(programs / "mine" / "gh"))
    trusted = [path for path in git_guard._github_cli() if path.startswith(str(programs))]
    assert len(trusted) == 4
    for path in trusted:
        with pytest.raises(service.FileAccessError):
            service.write_text(path, "evil")
    for folder in ("ControlDeck", "deck", ".local"):                # まだ無い置き場を、別の名前で作ってから置くのも断る
        made = programs / "made"
        (made / "bin").mkdir(parents=True)
        (made / "bin" / "gh").write_text("evil")
        with pytest.raises(service.FileAccessError):
            service.rename(str(made), folder)
        (programs / "box" / folder).parent.mkdir(exist_ok=True)
        made.rename(programs / "box" / folder)
        for act in (service.move, service.copy):
            with pytest.raises(service.FileAccessError):
                act(str(programs / "box" / folder), str(programs))


def test_an_archive_cannot_make_a_denied_place(programs):
    """まだ無い拒否の場所を、書庫の展開で作れない。"""
    import zipfile

    from app.files import archives

    for name, ok in (("ControlDeck", False), ("ordinary", True)):
        with zipfile.ZipFile(programs / f"{name}.zip", "w") as file:
            file.writestr("bin/gh", "x")
        if ok:
            archives.extract(str(programs / f"{name}.zip"), str(programs / name))
            assert (programs / name / "bin" / "gh").exists()
        else:
            with pytest.raises(service.FileAccessError):
                archives.extract(str(programs / f"{name}.zip"), str(programs / name))
            assert not (programs / name).exists()
    assert not list(programs.glob(".control-deck-extract-*"))


@pytest.mark.parametrize("told", [True, False])
def test_the_home_folder_is_never_the_install_folder(programs, monkeypatch, told):
    """ホームの直下の仮想環境と、利用者自身の env.sh があっても、ホームを本体の導入先とみなさない。"""
    from app import config

    (programs / "env.sh").write_text("x")
    for folder in (programs, programs.parent):
        if told:
            monkeypatch.setenv("CONTROL_DECK_ROOT", str(folder))
        else:
            monkeypatch.setattr(sys, "prefix", str(folder / "venv"))
            (folder / "env.sh").write_text("x")
        assert config.install_root() is None
    (programs / "tools").mkdir()
    service.write_text(str(programs / "tools" / "mine.sh"), "ok")
    service.write_text(str(programs / "env.sh"), "ok")


def test_a_home_made_by_the_installer_still_finds_the_install_folder(programs, monkeypatch):
    """目的: 本体が自分用のホームを導入先の run/home に置いていても、導入先を見つけ、本体のプログラムを Files から書き換えられないこと。
    そのホーム（利用者が Files で使う場所）には、これまでどおり書けること。アカウントの本当のホームは、HOME を差し替えても導入先とみなさないこと。
    根拠: Mac の本番がこの形で、導入先が「無し」になり、手元の Splash が見つからず、本体を守る場所も減っていた（2027-01-01）。
    対象: file:backend/app/config.py, file:backend/app/files/service.py"""
    from app import config

    deck = programs / "ControlDeck"
    home = deck / "run" / "home"
    (home / "notes").mkdir(parents=True)
    for name in ("bin", "config", "run/prod"):
        (deck / name).mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("CONTROL_DECK_ROOT", str(deck))
    monkeypatch.setattr(service.Path, "home", classmethod(lambda cls: home))
    assert config.install_root() == deck
    for name in ("bin/gh", "config/config.yaml", "run/prod/web.sh", "env.sh"):
        with pytest.raises(service.FileAccessError):
            service.write_text(str(deck / name), "evil")
    service.write_text(str(home / "notes" / "mine.txt"), "ok")
    assert (home / "notes" / "mine.txt").read_text() == "ok"

    monkeypatch.setattr(config.pwd, "getpwuid", lambda _uid: type("Row", (), {"pw_dir": str(deck / "data")})())
    assert config.install_root() is None
