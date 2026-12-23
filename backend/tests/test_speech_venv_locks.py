"""音声の専用 venv の lock（speech/venv_locks.py）。初回の導入が --require-hashes で、全部の部品を版とハッシュで固定することを見る。
目的: 取り違い・差し替え・依存の混入を初回でも拒む（2026-12-19 点検の提案 1）。pip は動かさない（偽の _run）。"""
import asyncio
import re

import pytest

from app.speech import haas15, venv_locks
from app.workflows import asr


@pytest.mark.parametrize("name", sorted(venv_locks.LOCKS))
def test_every_lock_line_has_version_and_sha256(name):
    lines = venv_locks.lock_text(name).strip().splitlines()
    assert lines and len(lines) == len({line.split("==")[0] for line in lines})
    for line in lines:
        assert re.fullmatch(r"[A-Za-z0-9._-]+==\d[0-9A-Za-z.]*( --hash=sha256:[0-9a-f]{64})+", line), line


def test_pinned_versions_match_lock():
    assert set(asr.HAAS_PACKAGES) <= set(venv_locks.lock_pins("sherpa"))
    assert set(haas15.PACKAGES) <= set(venv_locks.lock_pins("haas15"))


def _install_with_lock(tmp_path, monkeypatch, packages, lock):
    seen = {}

    async def run(job, *args, cwd=None, timeout=None):
        if "-r" in args:
            seen["args"] = args
            seen["text"] = (tmp_path / "venv-requirements.txt").read_text()

    class Job:
        def set_progress(self, *a, **k):
            pass

    monkeypatch.setattr(asr, "_run", run)
    asyncio.run(asr.build_sherpa_venv(Job(), "venv", packages, None, tmp_path, only_binary=True, lock=lock))
    return seen


@pytest.mark.parametrize("name,packages", [("sherpa", asr.HAAS_PACKAGES), ("haas15", haas15.PACKAGES)])
def test_install_command_requires_hashes_with_lock(tmp_path, monkeypatch, name, packages):
    seen = _install_with_lock(tmp_path, monkeypatch, packages, name)
    assert {"--require-hashes", "--only-binary=:all:", "--no-deps"} <= set(seen["args"])
    assert seen["text"] == venv_locks.lock_text(name)
    assert not (tmp_path / "venv-requirements.txt").exists()


def test_lock_missing_package_is_refused(tmp_path, monkeypatch):
    with pytest.raises(RuntimeError):
        _install_with_lock(tmp_path, monkeypatch, ("sherpa-onnx==9.9.9",), "sherpa")


def test_ensure_sherpa_and_haas15_install_pass_lock(monkeypatch):
    calls = []

    async def build(job, venv, packages, hashes=None, base=None, **kw):
        calls.append(kw)

    async def noop(*a, **k):
        pass

    monkeypatch.setattr(asr, "build_sherpa_venv", build)
    monkeypatch.setattr(asr, "_fetch_files", noop)
    asyncio.run(asr.ensure_sherpa(object()))
    asyncio.run(haas15.install(object()))
    assert calls[0]["lock"] == "sherpa" and calls[1]["lock"] == "haas15"
