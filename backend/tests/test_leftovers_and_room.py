"""目的: 落ちた・切れた後に残る途中の物を決まりどおりに片付け、ディスクの空きが少ないときは「増える仕事」だけを断って、DB と常駐の物を止めない。
評価: 送りかけの預かりは 24 時間で消え、続きを送っている物は残る。更新の控えと移行の前の写しは新しい 3 つだけ残り、更新の途中は触らない。
      人が確かめてから消す物（戻す前の退避・交代で退けたデータ）は消さずに数える。1 つの片付けが失敗しても、ほかは続く。
      空きの段は、割合と量の両方で決まる。断る段では、預かり・写し・受け取り・取得が理由つきで断られ、通知は 1 回。空けば、そのまま通る。
対象: file:backend/app/maintenance/service.py, file:backend/app/files/service.py, file:backend/app/files/tree.py, file:backend/app/addons/inbox.py, file:backend/app/models_mgmt/hf.py
根拠: 2026-12-28 の設計（docs/design-resilience-and-security.md 1 節の 7、2.2）。Files の預かり（data/uploads/*.part）は消す所が無く、
      更新の控え（data/updates/backup-*）は増え続け、内蔵の空きは 10% 未満でログに出るだけだった。
"""
from __future__ import annotations

import io
import os
import time

import pytest

from app.maintenance import service

GIB = service.GIB
DAY = 86400


def _age(path, seconds: float) -> None:
    old = time.time() - seconds
    os.utime(path, (old, old))


@pytest.fixture
def data(tmp_path, monkeypatch):
    monkeypatch.setattr(service, "data_dir", lambda: tmp_path)
    return tmp_path


def test_stale_file_uploads_are_removed_and_live_ones_stay(tmp_path, monkeypatch):
    from app.files import service as files

    monkeypatch.setattr(files, "_uploads_root", lambda: tmp_path)
    for name in ("old", "live", "orphan"):
        (tmp_path / f"{name}.part").write_bytes(b"x")
        (tmp_path / f"{name}.json").write_text("{}")
    (tmp_path / "orphan.part").unlink()
    _age(tmp_path / "old.part", 2 * DAY)
    _age(tmp_path / "old.json", 2 * DAY)
    _age(tmp_path / "orphan.json", 2 * DAY)
    _age(tmp_path / "live.json", 2 * DAY)                  # 添え書きは古いが、続きを送ったばかり
    (tmp_path / "keep.txt").write_text("ほかの物")
    assert files.sweep_uploads(DAY) == 1
    assert sorted(item.name for item in tmp_path.iterdir()) == ["keep.txt", "live.json", "live.part"]


def test_update_and_migration_backups_keep_the_newest_three(data, monkeypatch):
    from app.maintenance import self_update

    monkeypatch.setattr(self_update, "_read_state", lambda: {"phase": "succeeded"})
    updates, migrations = data / "updates", data / "migration-backups"
    updates.mkdir()
    migrations.mkdir()
    for index in range(5):
        folder = updates / f"backup-{1000 + index}"
        folder.mkdir()
        (folder / "a.tar.gz").write_bytes(b"x")
        _age(folder, (10 - index) * DAY)
        copy = migrations / f"control-deck-pre-{index}.db"
        copy.write_bytes(b"x")
        copy.with_suffix(".manifest.json").write_text("{}")
        _age(copy, (10 - index) * DAY)
    (updates / "state.json").write_text("{}")
    found = service.sweep_leftovers()["removed"]
    assert found["update_backups"] == 2 and found["migration_backups"] == 2
    assert sorted(item.name for item in updates.iterdir()) == ["backup-1002", "backup-1003", "backup-1004", "state.json"]
    assert sorted(item.name for item in migrations.glob("*.db")) == [f"control-deck-pre-{index}.db" for index in (2, 3, 4)]
    assert len(list(migrations.glob("*.manifest.json"))) == 3


def test_update_backups_are_untouched_while_an_update_runs(data, monkeypatch):
    from app.maintenance import self_update

    monkeypatch.setattr(self_update, "_read_state", lambda: {"phase": "running"})
    (data / "updates").mkdir()
    for index in range(5):
        (data / "updates" / f"backup-{index}").mkdir()
    assert service._prune_update_backups() == 0
    assert len(list((data / "updates").iterdir())) == 5


def test_things_kept_for_people_are_counted_not_removed(data):
    (data / "pre-restore-20261228-010203").mkdir()
    (data / "standby" / "kept" / "20261228").mkdir(parents=True)
    assert service.sweep_leftovers()["held"] == {"pre_restore": 1, "standby_kept": 1}
    assert (data / "pre-restore-20261228-010203").is_dir() and (data / "standby" / "kept" / "20261228").is_dir()


def test_one_failing_sweep_does_not_stop_the_others(data, monkeypatch):
    def broken() -> int:
        raise OSError("読めません")

    monkeypatch.setitem(service.LEFTOVERS, "file_uploads", broken)
    monkeypatch.setitem(service.LEFTOVERS, "knowledge_uploads", lambda: 4)
    removed = service.sweep_leftovers()["removed"]
    assert removed["file_uploads"] == -1 and removed["knowledge_uploads"] == 4


def test_leftover_sweep_is_part_of_hourly_maintenance():
    assert service.TASKS["sweep_leftovers"] is service.sweep_leftovers
    assert 0 < service.LEFTOVER_DELAY < service.INITIAL_DELAY


@pytest.mark.parametrize("free_gb,total_gb,level", [
    (500, 1000, "ok"),
    (100, 1000, "ok"),          # 10% でも 100 GB ある。大きいディスクで鳴らし続けない
    (40, 1000, "low"),
    (30, 200, "ok"),            # 15% ちょうど
    (25, 200, "low"),
    (15, 1000, "tight"),
    (15, 200, "low"),           # 7.5%
    (8, 200, "tight"),
    (1.5, 16, "tight"),         # 2 GiB を切ったら、割合に関わらず
    (3, 16, "ok"),              # 小さいディスク（試験の置き場など）を、割合だけで止めない
])
def test_disk_level_uses_both_share_and_amount(free_gb, total_gb, level):
    assert service.disk_level(int(free_gb * GIB), int(total_gb * GIB)) == level


@pytest.fixture
def disk(monkeypatch):
    """空きを試験から決める。通知は数えるだけ。"""
    box = {"free": 500 * GIB, "total": 1000 * GIB, "sent": []}

    class Usage:
        def __init__(self) -> None:
            self.free, self.total, self.used = box["free"], box["total"], box["total"] - box["free"]

    monkeypatch.setattr(service.shutil, "disk_usage", lambda _path: Usage())
    monkeypatch.setattr(service, "_disk_seen", {})
    monkeypatch.setattr(service, "DISK_RECHECK_SECONDS", 0.0)
    from app.alerts import events

    monkeypatch.setattr(events, "notify_event", lambda kind, **kw: box["sent"].append((kind, kw)) or {"users": 1, "resting": []})
    return box


def test_room_is_refused_only_while_tight_and_comes_back_by_itself(disk, tmp_path):
    service.require_room("アップロード", tmp_path)
    disk["free"] = 40 * GIB                                   # 少ない: 通知はするが、まだ断らない
    service.require_room("アップロード", tmp_path)
    assert disk["sent"] == []
    disk["free"] = 1 * GIB
    with pytest.raises(service.DiskTight) as caught:
        service.require_room("アップロード", tmp_path)
    assert caught.value.errno == 28 and "アップロードを始められません" in caught.value.strerror and "1.0 GB" in caught.value.strerror
    kind, sent = disk["sent"][0]
    assert kind == "disk_low" and sent["permission"] == "settings.manage" and sent["cooldown"] > 0 and sent["tag"] == "disk-tight"
    disk["free"] = 300 * GIB                                  # 人が空けた
    service.require_room("アップロード", tmp_path)


def test_hourly_check_reports_the_level_and_notifies(disk, data):
    assert service._check_disk()["level"] == "ok" and disk["sent"] == []
    disk["free"] = 40 * GIB
    found = service._check_disk()
    assert found["level"] == "low" and found["free_gb"] == 40.0 and found["free_percent"] == 4.0
    assert [kind for kind, _ in disk["sent"]] == ["disk_low"] and disk["sent"][0][1]["tag"] == "disk-low"


def test_disk_state_looks_at_the_nearest_existing_folder(disk, tmp_path):
    assert service.disk_state(tmp_path / "まだ" / "無い")["path"] == str(tmp_path)


def test_growing_work_is_refused_with_a_reason_while_tight(disk, tmp_path, monkeypatch):
    from app.files import service as files
    from app.files import tree
    from app.models_mgmt import hf

    disk["free"] = 1 * GIB
    monkeypatch.setattr(files, "_uploads_root", lambda: tmp_path)
    monkeypatch.setattr(files, "resolve", lambda path, must_exist=True: tmp_path / "置き場" / "a.bin")
    with pytest.raises(files.FileAccessError, match="空きが少ない"):
        files.create_upload(str(tmp_path), "a.bin", 10, False, 1)
    assert list(tmp_path.iterdir()) == [], "断ったときは、途中のファイルを作らない"
    with pytest.raises(tree.TreeError, match="写しを始められません"):
        tree.receive(io.BytesIO(b""), tmp_path, "tok")
    assert list(tmp_path.iterdir()) == []
    with pytest.raises(hf.HfError, match="モデルの取得を始められません"):
        hf._ensure_free_space(tmp_path, 10)


def test_inbox_refuses_like_any_full_disk(disk, tmp_path, monkeypatch):
    from app.addons import inbox

    disk["free"] = 1 * GIB
    monkeypatch.setattr(inbox, "_path", lambda record: tmp_path / "x.part")
    with pytest.raises(OSError) as caught:
        inbox._Part({"id": "r"}).room(10)
    assert caught.value.errno == 28


def test_disk_low_is_a_known_notification_kind():
    from app.alerts.events import KIND_BY_ID

    assert KIND_BY_ID["disk_low"].group == "system" and KIND_BY_ID["disk_low"].default is True
