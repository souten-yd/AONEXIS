"""モデルの取り込み（intake）の安全の試験: 変わっていないファイルだけを再利用し、止めたファイルは動かさず、リンクをたどらず、走査中の差し替えを断る。"""
import os

import pytest

from app.security import malware_scan, model_intake
from app.models_mgmt import sly_radiance
from tests.machine import linux_only


@linux_only("登録するフォルダの検査は /proc/self/fd と O_PATH を使う")
def test_reuse_only_unchanged_files(tmp_path, monkeypatch):
    model = tmp_path / "model"
    model.mkdir()
    config = model / "config.json"
    config.write_text("{}")
    calls = []
    monkeypatch.setattr(malware_scan, "record_local_registration", lambda *_: None)
    monkeypatch.setattr(malware_scan, "scan_file", lambda p, label, **_: (
        calls.append(p.resolve()) or malware_scan.ScanResult(str(p), label)))
    initial = model_intake.check_registration((model,), source="test")
    assert model_intake.check_registration((model,), source="test", previous=initial) == initial
    assert calls == [config]
    old = config.stat()
    config.write_text("[]")
    os.utime(config, ns=(old.st_atime_ns, old.st_mtime_ns))
    assert model_intake.check_registration((model,), source="test", previous=initial) != initial
    assert calls == [config, config]


@linux_only("登録するフォルダの検査は /proc/self/fd と O_PATH を使う")
def test_blocked_file_is_not_moved_and_registration_is_not_written(tmp_path, monkeypatch):
    model = tmp_path / "model"
    model.mkdir()
    (model / "config.json").write_text("{}")
    script = model / "unexpected.sh"
    script.write_text("#!/bin/sh\n")
    recorded = []
    monkeypatch.setattr(malware_scan, "record_local_registration", lambda _, results: recorded.extend(results))
    monkeypatch.setattr(sly_radiance, "_read", lambda: {})
    monkeypatch.setattr(sly_radiance.cr, "register", lambda *_a, **_kw: pytest.fail("registered unsafe folder"))
    with pytest.raises(sly_radiance.SlyRadianceError, match="unexpected.sh"):
        sly_radiance._register_checked("example", {"model_path": str(model), "drafter_path": ""}, replace=False)
    assert script.is_file()
    assert any(r.name == "unexpected.sh" and r.verdict == "blocked" for r in recorded)


@linux_only("登録するフォルダの検査は /proc/self/fd と O_PATH を使う")
def test_does_not_follow_links(tmp_path):
    folder = tmp_path / "model"
    folder.mkdir()
    (folder / "outside").symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises(model_intake.RegistrationScanError, match="リンク"):
        model_intake.check_registration((folder,), source="test")


@linux_only("登録するフォルダの検査は /proc/self/fd と O_PATH を使う")
def test_denies_change_while_scanning(tmp_path, monkeypatch):
    p = tmp_path / "config.json"
    p.write_text("{}")
    def scan(path, **_):
        path.write_text('{"changed":true}')
        return malware_scan.ScanResult(str(path), path.name)
    monkeypatch.setattr(malware_scan, "scan_file", scan)
    with pytest.raises(model_intake.RegistrationScanError, match="検査中"):
        model_intake.check_registration((tmp_path,), source="test")


def test_scan_reads_only_original_inode_after_path_swap(tmp_path, monkeypatch):
    model = tmp_path / "model"
    model.mkdir()
    cfg = model / "config.json"
    cfg.write_text('{"original":true}')
    outside = tmp_path / "outside"
    outside.write_text('{"unrelated":true}')

    def scan(stable, **_):
        cfg.rename(model / "moved")
        cfg.symlink_to(outside)
        assert stable.read_text() == '{"original":true}'
        return malware_scan.ScanResult(str(stable), cfg.name)

    monkeypatch.setattr(malware_scan, "scan_file", scan)
    with pytest.raises(model_intake.RegistrationScanError):
        model_intake.check_registration((model,), source="test")
    assert outside.read_text() == '{"unrelated":true}'


@pytest.mark.parametrize("filename, content", [
    ("weights.safetensors", b"not a safetensors header"),
    ("weights.gguf", b"not a GGUF header"),
    ("weights.pt", b"not a checkpoint"),
    ("modeling_example.py", b"def incomplete("),
])
@linux_only("登録するフォルダの検査は /proc/self/fd と O_PATH を使う")
def test_uninspectable_model_file_is_not_accepted(tmp_path, monkeypatch, filename, content):
    artifact = tmp_path / filename
    artifact.write_bytes(content)
    recorded = []
    monkeypatch.setattr(malware_scan, "record_local_registration", lambda _, results: recorded.extend(results))
    monkeypatch.setattr(malware_scan, "clamav_scan", lambda *_a, **_kw: ("not-installed", ""))
    with pytest.raises(model_intake.RegistrationScanError, match="必要な検査"):
        model_intake.check_registration((tmp_path,), source="test")
    assert artifact.read_bytes() == content
    assert recorded[0].verdict == "blocked"
    assert any(f.rule == "registration-inspection-incomplete" for f in recorded[0].findings)
