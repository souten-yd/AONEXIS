"""目的: 前はあった data や鍵が見えないとき、黙って空の data・新しい鍵で立ち上がらない。初めての導入と、目印の無い今の data は止めない。
評価: 控えと目印の組み合わせごとに、止める・止めないが決まりどおりになる。止めるときは data も鍵も作らない。待っている間に直れば続く。
      鍵は、目印に印があるのに無ければ作らず例外にし、印が無ければ今までどおり作って印を残す。
対象: file:backend/app/datahome.py, file:backend/app/security/crypto.py, file:backend/app/server.py
根拠: 2026-12-28 の設計（docs/design-resilience-and-security.md 1 節の 6・17）。`secret.key` が無いと新しい鍵を作り、data が無いと空で作っていた。
      今動いている 2 台の data には目印が無いので、そこを止めないことが要る。
"""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest
from cryptography.fernet import Fernet

from app import datahome
from app.security import crypto


@pytest.fixture
def home(tmp_path, monkeypatch):
    """設定の隣（控え）と data の道を、試験の一時の置き場へ向ける。data はまだ作らない。"""
    config = tmp_path / "config"
    config.mkdir()
    data = tmp_path / "volume" / "data"
    monkeypatch.setattr(datahome, "root", lambda: data)
    monkeypatch.setattr(datahome, "witness_path", lambda: config / datahome.WITNESS)
    monkeypatch.setattr(datahome, "armed", True)
    return data


def _fresh_crypto(data: Path):
    spec = importlib.util.spec_from_file_location("datahome_crypto", crypto.__file__)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.data_dir = lambda: data
    return module


def _start(data: Path) -> None:
    """起動が 1 回済んだ形にする（本体は data を作り、DB を置き、目印を付ける）。"""
    data.mkdir(parents=True, exist_ok=True)
    (data / "control-deck.db").write_bytes(b"db")
    datahome.stamp()


def test_first_install_is_never_stopped(home):
    assert datahome.problem() == "" and datahome.key_problem() == ""
    assert not home.exists(), "確かめるだけで data を作らない"
    _start(home)
    mark = json.loads((home / datahome.MARK).read_text())
    assert mark["id"] and mark["key_id"] == ""
    assert json.loads(datahome.witness_path().read_text()) == {"path": str(home), "id": mark["id"]}
    assert datahome.problem() == ""


def test_existing_data_without_mark_is_never_stopped_and_gets_marked(home):
    """今動いている機械の形: data と鍵はあるが、目印も控えも無い。"""
    home.mkdir(parents=True)
    (home / "control-deck.db").write_bytes(b"db")
    key = Fernet.generate_key()
    (home / "secret.key").write_bytes(key)
    assert datahome.problem() == "" and datahome.key_problem() == ""
    datahome.stamp()
    assert json.loads((home / datahome.MARK).read_text())["key_id"] == crypto.key_id(key)
    assert (home / "secret.key").read_bytes() == key
    assert datahome.problem() == "" and datahome.key_problem() == ""


def test_missing_volume_is_stopped_and_nothing_is_created(home):
    _start(home)
    away = home.parent.with_name("volume-away")
    home.parent.rename(away)                       # 外付けが外れた
    reason = datahome.problem()
    assert "見えません" in reason and str(home) in reason and str(datahome.witness_path()) in reason
    assert not home.exists() and not home.parent.exists()
    away.rename(home.parent)                       # つながった
    assert datahome.problem() == ""


def test_empty_folder_where_data_was_is_stopped(home):
    _start(home)
    kept = home.with_name("data-kept")
    home.rename(kept)
    home.mkdir()                                   # 外れた後に、空のフォルダだけが出来ていた
    (home / ".DS_Store").write_bytes(b"")
    assert "空です" in datahome.problem()
    assert sorted(item.name for item in home.iterdir()) == [".DS_Store"]


def test_restored_data_without_mark_is_used(home):
    _start(home)
    (home / datahome.MARK).unlink()                # 写しから戻した data（目印は写しに無い）
    assert datahome.problem() == ""
    datahome.stamp()
    assert (home / datahome.MARK).is_file()


def test_moved_data_dir_setting_is_a_new_home(home, monkeypatch, tmp_path):
    _start(home)
    elsewhere = tmp_path / "elsewhere"
    monkeypatch.setattr(datahome, "root", lambda: elsewhere)
    assert datahome.problem() == ""                # 設定で置き場を変えたのは、人が決めた事
    _start(elsewhere)
    assert json.loads(datahome.witness_path().read_text())["path"] == str(elsewhere)


def test_wait_continues_when_the_volume_comes_back(home, caplog):
    _start(home)
    away = home.parent.with_name("volume-away")
    home.parent.rename(away)
    naps: list[float] = []

    def nap(seconds: float) -> None:
        naps.append(seconds)
        if len(naps) == 3:
            away.rename(home.parent)

    with caplog.at_level("ERROR", logger="control_deck.datahome"):
        assert datahome.wait(datahome.problem, sleep=nap) == ""
    assert len(naps) == 3
    assert sum("起動を止めています" in record.message for record in caplog.records) == 1, "理由は 1 分に 1 回だけ出す"


def test_wait_gives_the_reason_at_the_limit(home):
    _start(home)
    home.parent.rename(home.parent.with_name("volume-away"))
    assert "見えません" in datahome.wait(datahome.problem, sleep=lambda _: None, limit=10)


def test_key_is_created_on_first_use_and_recorded(home):
    _start(home)
    module = _fresh_crypto(home)
    token = module.encrypt_text("値")
    key = (home / "secret.key").read_bytes()
    assert json.loads((home / datahome.MARK).read_text())["key_id"] == crypto.key_id(key)
    assert _fresh_crypto(home).decrypt_text(token) == "値"


def test_missing_key_is_not_recreated(home):
    _start(home)
    _fresh_crypto(home).encrypt_text("値")
    (home / "secret.key").rename(home / "secret.key.away")
    assert "新しい鍵は作りません" in datahome.key_problem()
    module = _fresh_crypto(home)
    with pytest.raises(module.KeyMissing):
        module.encrypt_text("別の値")
    assert not (home / "secret.key").exists()
    (home / "secret.key.away").rename(home / "secret.key")
    assert datahome.key_problem() == ""
    assert _fresh_crypto(home).encrypt_text("別の値")


def test_changed_key_is_accepted_and_restamped(home, caplog):
    """交代（standby/swap.py）と、写しからの戻しでは、鍵が入れ替わる。止めない。"""
    _start(home)
    _fresh_crypto(home).encrypt_text("値")
    other = Fernet.generate_key()
    (home / "secret.key").write_bytes(other)
    assert datahome.key_problem() == ""
    with caplog.at_level("WARNING", logger="control_deck.datahome"):
        datahome.stamp()
    assert json.loads((home / datahome.MARK).read_text())["key_id"] == crypto.key_id(other)
    assert any("鍵が前の起動のときと違います" in record.message for record in caplog.records)


def test_concurrent_first_use_keeps_one_key(home):
    """2 つが同時に初めて使っても、後の方は先の鍵を読む（前は後の方が上書きし、先に封じた値が開けなくなった）。"""
    _start(home)
    first, second = _fresh_crypto(home), _fresh_crypto(home)
    token = first.encrypt_text("値")
    assert second.decrypt_text(token) == "値"


def test_unarmed_process_writes_nothing(home, monkeypatch):
    monkeypatch.setattr(datahome, "armed", False)   # 試験・CLI
    home.mkdir(parents=True)
    datahome.stamp()
    assert not (home / datahome.MARK).exists() and not datahome.witness_path().exists()


def test_stamp_failure_does_not_stop_startup(home, monkeypatch):
    home.mkdir(parents=True)

    def refuse(*_args, **_kwargs):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(datahome.jsonfile, "write_json", refuse)
    datahome.stamp()


def test_server_checks_before_anything_touches_data(monkeypatch):
    """順番: data の確認 → 控えの入れ替え → 鍵の確認 → 本体。入れ替えは data を作るので、確認が後だと意味が無い。"""
    from app import server

    order: list[str] = []
    monkeypatch.setattr(server.datahome, "wait", lambda check, **_: order.append(check.__name__) or "")
    monkeypatch.setattr(server.swap, "at_startup", lambda: order.append("swap"))
    monkeypatch.setattr(server.uvicorn, "run", lambda *_args, **_kwargs: order.append("run"))
    monkeypatch.setattr(server.memory_guard, "limit_arenas", lambda: None)
    monkeypatch.setattr(server.signal_origin, "install", lambda: None)
    monkeypatch.setattr(server.platform_host, "extend_path", lambda: None)
    monkeypatch.setattr(server.datahome, "armed", False)
    server.main()
    assert order == ["problem", "swap", "key_problem", "run"]


def test_waiting_keeps_telling_systemd_that_the_start_goes_on(home, monkeypatch, socket_dir):
    """目的: data が見えるまで待っている間に、systemd（Type=notify）の起動の上限で落とされ、起こし直しを繰り返さない。
    評価: 本物の通知の口（UNIX ソケット）を置き、待つたびに EXTEND_TIMEOUT_USEC が届き、次の確かめまでの間（5 秒）より長い事と、理由が 1 行で入る事を見る。
      問題が無い起動では何も送らない。対象: file:backend/app/datahome.py（wait・_hold_start）。
    根拠: 2026-12-31 の別の組の評価。待つ間は READY も延長も送らず、上限（既定 90 秒）で落とされ続ける形だった。本物の systemd では未確認。"""
    import socket

    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as inbox:
        inbox.bind(f"{socket_dir}/n")
        inbox.settimeout(1)
        monkeypatch.setenv("NOTIFY_SOCKET", f"{socket_dir}/n")
        assert datahome.wait(lambda: "") == ""
        datahome.wait(lambda: "見えません\n2 行目", sleep=lambda _: None, limit=10)
        for _ in range(3):
            first, status = inbox.recv(4096).decode().split("\n")
            assert int(first.removeprefix("EXTEND_TIMEOUT_USEC=")) >= 60_000_000 > datahome.POLL_SECONDS * 1e6
            assert status.startswith("STATUS=") and "見えません 2 行目" in status
        inbox.setblocking(False)
        with pytest.raises(BlockingIOError):
            inbox.recv(4096)
