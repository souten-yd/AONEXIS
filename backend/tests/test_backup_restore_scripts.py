"""./deck.sh backup・restore の中身（scripts/backup.sh・restore.sh）を、一時の導入先で通す試験。

目的: 作ったバックアップから元の中身に戻り、上書きの前のものが欠けずに退避に残り、設定を読めないときに別の場所へ書かないこと。
根拠: 2026-12-23 別のチームの評価。Mac で、設定を読めないと ~/.local/share/control-deck へ書いて「リストア完了」と出る、退避の後に -wal を消すので
最後の書き込みが失われる、Linux で作ったものを戻すと設定の data の場所が合わなくなる、を確かめた。
対象: feature:backup, file:scripts/backup.sh, file:scripts/restore.sh, file:scripts/lib_paths.sh, file:backend/app/monitoring/router.py
評価: 本物のスクリプトを、偽の uname・launchctl と一時の HOME（空白と & を含む）で動かす。本物の launchd と ~/Library/LaunchAgents には触らない。
"""
from __future__ import annotations

import io
import os
import plistlib
import shutil
import sqlite3
import subprocess
import sys
import tarfile
from pathlib import Path
from types import SimpleNamespace

import pytest

REPO = Path(__file__).resolve().parents[2]
LAUNCHCTL = """#!/bin/sh
echo "$*" >> "$HOME/launchctl.log"
case "$1" in
  print) [ -e "$HOME/loaded" ] ;;
  bootout) rm -f "$HOME/loaded" ;;
  bootstrap) [ ! -e "$HOME/broken" ] && touch "$HOME/loaded" ;;
esac
"""


# 偽の systemctl。本物を呼ぶと、試験を流している機械の本体（control-deck-web.service）を止めてしまう
SYSTEMCTL = """#!/bin/sh
echo "$*" >> "$HOME/systemctl.log"
case "$*" in
  *is-active*) [ -e "$HOME/active" ] ;;
  *stop*) rm -f "$HOME/active" ;;
  *start*) touch "$HOME/active" ;;
esac
"""


def _write(path: Path, text: str, mode: int = 0o644) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    path.chmod(mode)
    return path


def _add_row(db: Path, value: str) -> None:
    """閉じずに終わる書き手。行は -wal にだけ残る。"""
    code = ("import os, sqlite3, sys; db = sqlite3.connect(sys.argv[1]); db.execute('pragma journal_mode=wal');"
            "db.execute('create table if not exists t(a)'); db.execute('insert into t values (?)', (sys.argv[2],)); db.commit(); os._exit(0)")
    subprocess.run([sys.executable, "-c", code, str(db), value], check=True, timeout=60)


def _rows(db: Path) -> list[str]:
    with sqlite3.connect(db) as connection:
        assert connection.execute("pragma integrity_check").fetchone() == ("ok",)
        return [row[0] for row in connection.execute("select a from t order by rowid")]


def _site(tmp_path: Path, system: str) -> SimpleNamespace:
    """system（Darwin か Linux）の導入先。ソースは写し、本体は本物の backend を指す。"""
    home, repo = tmp_path / "home & 1", tmp_path / "repo 1"
    root = home / "ControlDeck"
    shutil.copytree(REPO / "scripts", repo / "scripts", ignore=lambda folder, names: [n for n in names if not n.endswith(".sh")])
    (repo / "backend").symlink_to(REPO / "backend")
    mac = system == "Darwin"
    data = root / "data" if mac else tmp_path / "data 1"
    config = _write((root if mac else repo) / "config" / "config.yaml", f'data_dir: "{data}"\n', 0o600)
    python = _write((root / "venv" if mac else repo / ".venv") / "bin" / "python", f'#!/bin/sh\nexec "{sys.executable}" "$@"\n', 0o755)
    _write(tmp_path / "bin" / "uname", f"#!/bin/sh\necho {system}\n", 0o755)
    _write(tmp_path / "bin" / "launchctl", LAUNCHCTL, 0o755)
    _write(tmp_path / "bin" / "systemctl", SYSTEMCTL, 0o755)
    _write(tmp_path / "bin" / "lsof", "#!/bin/sh\nexit 1\n", 0o755)          # 本物は、試験の親が開いているファイルまで見る
    _write(data / "secret.key", "鍵 1", 0o600)
    _write(data / "rag" / "a b.txt", "索引 1")
    _write(data / "icons" / "1.svg", "絵 1")
    _add_row(data / "control-deck.db", "1 件目")
    env = {"HOME": str(home), "PATH": f"{tmp_path / 'bin'}:/usr/bin:/bin:/usr/sbin:/sbin", "TMPDIR": str(tmp_path), "LANG": "C.UTF-8",
           "PYTHONDONTWRITEBYTECODE": "1"}

    def run(name: str, *args: str, answer: str = "y\n") -> subprocess.CompletedProcess[str]:
        return subprocess.run(["/bin/bash", str(repo / "scripts" / name), *args], input=answer, capture_output=True, text=True, timeout=120, env=env)

    def backup() -> str:
        done = run("backup.sh", str(tmp_path / "out 1"))
        assert done.returncode == 0, done.stderr
        return str(next((tmp_path / "out 1").glob("*.tar.gz")))

    return SimpleNamespace(home=home, repo=repo, root=root, data=data, config=config, python=python, env=env, run=run, backup=backup,
                           safety=lambda: next(data.glob("pre-restore-*")))


def _change(site: SimpleNamespace) -> None:
    _add_row(site.data / "control-deck.db", "2 件目")
    assert (site.data / "control-deck.db-wal").stat().st_size > 0
    (site.data / "secret.key").write_text("鍵 2")
    (site.data / "rag" / "a b.txt").write_text("索引 2")
    (site.data / "icons" / "1.svg").write_text("絵 2")
    site.config.write_text(f'data_dir: "{site.data}"\nui: {{app_name: "今の設定"}}\n')


def _agent(site: SimpleNamespace) -> Path:
    """install.sh の登録と同じ形。先に、同じ場所を使う本体ではないものを置く。"""
    folder = site.home / "Library" / "LaunchAgents"
    folder.mkdir(parents=True)
    root = str(site.root)
    for name, argv in {"assistant": ["/bin/x", root], "web": ["/bin/bash", f"{site.repo}/deploy/macos/run-web.sh", root, str(site.repo)]}.items():
        (folder / f"com.controldeck.{name}.plist").write_bytes(plistlib.dumps({"Label": f"com.controldeck.{name}", "ProgramArguments": argv}))
    (site.home / "loaded").touch()
    return folder / "com.controldeck.web.plist"


@pytest.mark.parametrize("system", ["Darwin", "Linux"])
def test_a_backup_brings_everything_back_and_keeps_what_was_there(tmp_path, system):
    site = _site(tmp_path, system)
    archive = site.backup()
    _change(site)
    now = site.config.read_text()
    # Linux でも、前の DB の続き（-wal）を消してから置く。前は残したままで、kill された本体の -wal が戻した DB に混ざった
    done = site.run("restore.sh", archive)
    assert done.returncode == 0 and "リストア完了" in done.stdout, done.stderr
    assert _rows(site.data / "control-deck.db") == ["1 件目"]
    assert [(site.data / name).read_text() for name in ("secret.key", "rag/a b.txt", "icons/1.svg")] == ["鍵 1", "索引 1", "絵 1"]
    safety = site.safety()
    assert _rows(safety / "control-deck.db") == ["1 件目", "2 件目"]              # -wal にだけあった行も残る
    assert [(safety / name).read_text() for name in ("secret.key", "rag/a b.txt", "icons/1.svg", "config.yaml")] == ["鍵 2", "索引 2", "絵 2", now]
    assert safety.stat().st_mode & 0o077 == 0
    if system == "Darwin":          # 設定は今のまま。バックアップのものは退避の隣に置いて知らせる
        assert site.config.read_text() == now
        assert (safety / "config.from-backup.yaml").read_text() == f'data_dir: "{site.data}"\n' and "config.from-backup.yaml" in done.stdout
    else:
        assert site.config.read_text() == f'data_dir: "{site.data}"\n' and "from-backup" not in done.stdout


@pytest.mark.parametrize("system", ["Darwin", "Linux"])
def test_backup_is_readable_only_by_its_owner(tmp_path, system):
    """バックアップには暗号鍵・設定・DB が入る。ゆるい umask（022。端末や systemd の既定）で動かしても、書庫も置き場も他の利用者に開けない。"""
    site = _site(tmp_path, system)
    before = os.umask(0o022)
    try:
        archive = Path(site.backup())
    finally:
        os.umask(before)
    assert archive.stat().st_mode & 0o077 == 0
    assert archive.parent.stat().st_mode & 0o077 == 0


@pytest.mark.parametrize("system", ["Darwin", "Linux"])
def test_a_backup_also_closes_what_an_older_version_left_open(tmp_path, system):
    """前の版は 0755 の置き場と 0644 の書庫を作っていた。次のバックアップで、既定の置き場と書庫をそろえる。

    利用者が選んだ置き場はフォルダの権限を変えず（共有のフォルダかもしれない）、書庫だけを閉じる。ほかのファイルには触らない。"""
    site = _site(tmp_path, system)
    for folder, args in ((site.repo / "backups", ()), (tmp_path / "shared", (str(tmp_path / "shared"),))):
        folder.mkdir()
        old, other = folder / "control-deck-backup-20260101-000000.tar.gz", folder / "memo.txt"
        for path in (old, other):
            path.write_text("x")
            path.chmod(0o644)
        folder.chmod(0o755)
        done = site.run("backup.sh", *args)
        assert done.returncode == 0, done.stderr
        assert {p.stat().st_mode & 0o777 for p in folder.glob("*.tar.gz")} == {0o600} and len(list(folder.glob("*.tar.gz"))) == 2
        assert other.stat().st_mode & 0o777 == 0o644
        assert folder.stat().st_mode & 0o777 == (0o755 if args else 0o700)


def test_mac_stops_only_its_own_web_and_starts_it_again(tmp_path):
    site = _site(tmp_path, "Darwin")
    archive, plist = site.backup(), _agent(site)
    done = site.run("restore.sh", archive)
    assert done.returncode == 0 and not done.stderr, done.stderr
    domain = f"gui/{os.getuid()}"
    calls = [line for line in (site.home / "launchctl.log").read_text().splitlines() if not line.startswith("print")]
    assert calls == [f"bootout {domain}/com.controldeck.web", f"bootstrap {domain} {plist}"]


def test_mac_tells_how_to_start_when_it_does_not_come_back(tmp_path):
    site = _site(tmp_path, "Darwin")
    archive, plist = site.backup(), _agent(site)
    (site.home / "broken").touch()
    done = site.run("restore.sh", archive)
    assert done.returncode == 0 and "リストア完了" in done.stdout
    assert f'launchctl bootstrap gui/{os.getuid()} "{plist}"' in done.stderr


@pytest.mark.parametrize("script", ["backup.sh", "restore.sh"])
@pytest.mark.parametrize("trouble", ["venv が無い", "設定が無い", "設定が壊れている"])
def test_mac_stops_when_the_settings_cannot_be_read(tmp_path, script, trouble):
    site = _site(tmp_path, "Darwin")
    archive = site.backup()
    _change(site)
    if trouble == "venv が無い":
        site.python.unlink()
    elif trouble == "設定が無い":
        site.config.unlink()
    else:
        site.config.write_text("data_dir: [\n")
    done = site.run(script, archive if script == "restore.sh" else str(tmp_path / "out 2"))
    assert done.returncode != 0 and "完了" not in done.stdout and "作成しました" not in done.stdout
    assert ("導入先が見つかりません" if trouble == "venv が無い" else str(site.config)) in done.stderr
    assert not (site.home / ".local").exists() and (site.data / "secret.key").read_text() == "鍵 2"


def test_linux_stops_the_web_before_it_replaces_the_database_and_starts_it_again(tmp_path):
    """根拠: 2026-12-28 の設計（docs/design-resilience-and-security.md 3.3）。Linux は本体を止めずに DB を置き換えていた。"""
    site = _site(tmp_path, "Linux")
    archive = site.backup()
    _change(site)
    (site.home / "active").touch()
    done = site.run("restore.sh", archive)
    assert done.returncode == 0, done.stderr
    calls = (site.home / "systemctl.log").read_text().splitlines()
    stop, start = calls.index("--user stop control-deck-web.service"), calls.index("--user start control-deck-web.service")
    assert stop < start and (site.home / "active").exists()
    assert _rows(site.data / "control-deck.db") == ["1 件目"] and "起動してください" not in done.stdout


@pytest.mark.parametrize("system", ["Darwin", "Linux"])
def test_a_broken_database_in_the_archive_replaces_nothing(tmp_path, system):
    """評価: 書庫の中の DB が検査に通らなければ、今の DB・鍵・-wal をそのままにして止まる。Linux では止めた本体を起動し直す。"""
    site = _site(tmp_path, system)
    archive = Path(site.backup())
    with tarfile.open(archive) as source, tarfile.open(tmp_path / "broken.tar.gz", "w:gz") as target:
        for member in source.getmembers():
            body = source.extractfile(member).read() if member.isfile() else None
            if member.name.endswith("data/control-deck.db"):
                body = body[:100] + bytes(len(body) - 100)                       # 頭書きだけ残して、中身を潰す
            target.addfile(member, io.BytesIO(body) if body is not None else None)
    _change(site)
    (site.home / "active").touch()
    done = site.run("restore.sh", str(tmp_path / "broken.tar.gz"))
    assert done.returncode == 1 and "検査に通りません" in done.stderr and "リストア完了" not in done.stdout
    assert _rows(site.data / "control-deck.db") == ["1 件目", "2 件目"] and (site.data / "secret.key").read_text() == "鍵 2"
    if system == "Linux":
        assert (site.home / "active").exists()


def test_a_backup_is_not_made_from_a_database_that_cannot_be_copied_whole(tmp_path):
    """評価: 一貫した写しを作れないとき、普通の cp に落ちて「作成しました」と言わない（前は、壊れているかもしれない写しを黙って入れた）。"""
    site = _site(tmp_path, "Linux")
    (site.data / "control-deck.db-wal").unlink(missing_ok=True)
    (site.data / "control-deck.db").write_bytes(b"SQLite format 3\x00" + bytes(5000))
    done = site.run("backup.sh", str(tmp_path / "out 2"))
    assert done.returncode == 1 and "作っていません" in done.stderr
    assert not list((tmp_path / "out 2").glob("*.tar.gz"))


def test_linux_still_falls_back_to_the_default_place(tmp_path):
    site = _site(tmp_path, "Linux")
    command = ["/bin/bash", "-c", f'source "{site.repo}/scripts/lib_paths.sh"; resolve_data_dir']
    ask = lambda: subprocess.run(command, capture_output=True, text=True, timeout=60, check=True, env=site.env).stdout.strip()  # noqa: E731
    assert ask() == str(site.data)
    site.python.unlink()
    assert ask() == str(site.home / ".local/share/control-deck")


def test_the_screen_can_download_a_backup(admin_client, tmp_path, monkeypatch):
    site = _site(tmp_path, "Darwin")
    monkeypatch.setenv("CONTROL_DECK_ROOT", str(site.root))
    monkeypatch.setenv("CONTROL_DECK_CONFIG", str(site.config))
    monkeypatch.setenv("PYTHONDONTWRITEBYTECODE", "1")
    response = admin_client.get("/api/v1/system/backup")
    assert response.status_code == 200, response.text
    with tarfile.open(fileobj=io.BytesIO(response.content)) as archive:
        (tmp_path / "got.db").write_bytes(archive.extractfile("control-deck-backup/data/control-deck.db").read())
        assert archive.extractfile("control-deck-backup/data/secret.key").read().decode() == "鍵 1"
    assert _rows(tmp_path / "got.db") == ["1 件目"]


def test_the_screen_backs_up_without_a_venv_beside_it_and_says_why_it_fails(admin_client, tmp_path, monkeypatch):
    """目的: 導入先の決まった場所に venv が無くても、動いている本体の Python で作れる。作れないときは、台本の言う理由が画面に出る。
    根拠: Mac の伝達ルートを動かしたら 500 になり、画面には「終了コード 1」しか出なかった。
    対象: file:backend/app/monitoring/router.py、file:scripts/lib_paths.sh。評価: 200 と、設定が無いときの文。"""
    site = _site(tmp_path, "Darwin")
    venv = site.root / "venv"
    venv.unlink() if venv.is_symlink() else shutil.rmtree(venv)
    monkeypatch.setenv("CONTROL_DECK_ROOT", str(site.root))
    monkeypatch.setenv("CONTROL_DECK_CONFIG", str(site.config))
    monkeypatch.setenv("PYTHONDONTWRITEBYTECODE", "1")
    assert admin_client.get("/api/v1/system/backup").status_code == 200
    monkeypatch.setenv("CONTROL_DECK_CONFIG", str(tmp_path / "none.yaml"))
    response = admin_client.get("/api/v1/system/backup")
    assert response.status_code == 500 and "設定がありません" in response.json()["detail"], response.text
