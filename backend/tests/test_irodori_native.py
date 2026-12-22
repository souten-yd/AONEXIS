"""目的: Models の署名固定CPU導入と参照音声の最新結果だけを守る。
評価: PCM以外の拒否、失敗・競合・取り消し、使用権、既定値の独立、再試験を検証する。
対象: file:backend/app/speech/irodori_native.py
"""
import asyncio
import io
from pathlib import Path
import wave

import pytest

from app.speech import irodori_native, settings
from tests.conftest import CSRF_HEADERS


def pcm(value=1):
    out = io.BytesIO()
    with wave.open(out, "wb") as wav:
        wav.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
        wav.writeframes(value.to_bytes(2, "little") * 8000)
    return out.getvalue()


@pytest.fixture
def installed(monkeypatch, tmp_path):
    monkeypatch.setattr(irodori_native, "data_dir", lambda: tmp_path)
    monkeypatch.setattr(settings, "data_dir", lambda: tmp_path)
    monkeypatch.setattr(irodori_native, "_gate", asyncio.Lock())
    monkeypatch.setattr(irodori_native, "ready", lambda: True)
    async def validate(*_args, **_kwargs):
        return b"RIFF-test"
    monkeypatch.setattr(irodori_native, "_speak", validate)
    irodori_native.root().mkdir(parents=True)
    return irodori_native.root()


def test_reference_replace_rollback_clear(installed, monkeypatch):
    async def convert(_binary, action, sample, target, flag, model):
        assert action == "voice" and flag == "--model" and model.endswith(irodori_native.MODEL)
        with wave.open(sample) as src:
            value = src.readframes(1)
        if value == b"\x02\x00":
            raise RuntimeError("failed conversion")
        if value == b"\x04\x00":
            await asyncio.sleep(10)
        Path(target).write_bytes(b"GGUF" + value)

    monkeypatch.setattr(irodori_native, "_run", convert)
    async def verify():
        await irodori_native.save_reference(io.BytesIO(pcm(1)))
        active = irodori_native.reference()
        assert active.read_bytes() == b"GGUF\x01\x00"
        with pytest.raises(RuntimeError, match="failed conversion"):
            await irodori_native.save_reference(io.BytesIO(pcm(2)))
        with pytest.raises(ValueError):
            await irodori_native.save_reference(io.BytesIO(b"not wav"))
        assert active.read_bytes() == b"GGUF\x01\x00"
        pending = asyncio.create_task(irodori_native.save_reference(io.BytesIO(pcm(4))))
        await asyncio.sleep(0)
        pending.cancel()
        with pytest.raises(asyncio.CancelledError):
            await pending
        assert active.read_bytes() == b"GGUF\x01\x00"
        await irodori_native.save_reference(io.BytesIO(pcm(3)))
        assert active.read_bytes() == b"GGUF\x03\x00"
        assert list(installed.iterdir()) == [active]
        await irodori_native.clear_reference()
        assert list(installed.iterdir()) == []
    asyncio.run(verify())


def test_older_conversion_cannot_win(installed, monkeypatch):
    async def verify():
        converting, proceed = asyncio.Event(), asyncio.Event()
        async def convert(_binary, _action, sample, target, *_args):
            with wave.open(sample) as src:
                value = src.readframes(1)
            if value == b"\x01\x00":
                converting.set()
                await proceed.wait()
            Path(target).write_bytes(b"GGUF" + value)
        monkeypatch.setattr(irodori_native, "_run", convert)
        first = asyncio.create_task(irodori_native.save_reference(io.BytesIO(pcm(1))))
        await converting.wait()
        second = asyncio.create_task(irodori_native.save_reference(io.BytesIO(pcm(3))))
        await asyncio.sleep(0)
        proceed.set()
        with pytest.raises(irodori_native.ReferenceSuperseded):
            await first
        await second
        assert irodori_native.reference().read_bytes() == b"GGUF\x03\x00"
        assert len(list(installed.iterdir())) == 1
    asyncio.run(verify())


def test_reference_upload_requires_rights_and_keeps_other_settings(admin_client, installed, monkeypatch):
    before = settings.load()
    async def convert(_binary, _verb, _sample, target, *_args):
        Path(target).write_bytes(b"GGUFvoice")
    monkeypatch.setattr(irodori_native, "_run", convert)
    route = "/api/v1/speech/irodori-cpu/reference"
    def send(rights):
        return admin_client.post(route, headers=CSRF_HEADERS, data={"rights_confirmed": rights},
                                 files={"audio": ("sample.wav", pcm(), "audio/wav")})
    assert send("false").status_code == 422
    assert not irodori_native.reference().exists()
    assert send("true").status_code == 200
    assert settings.load() == before
    assert admin_client.delete(route, headers=CSRF_HEADERS).status_code == 200
    assert not irodori_native.reference().exists()


def test_native_engine_speech_defaults_are_independent(admin_client, installed, monkeypatch):
    async def synth(text, *, speed, steps, style):
        assert (text, speed, steps, style) == ("こんにちは", 1.1, 4, "")
        return b"RIFF-test"
    monkeypatch.setattr(irodori_native, "synthesize", synth)
    res = admin_client.put("/api/v1/speech/engines", headers=CSRF_HEADERS,
                           json={"tts": "irodori-cpu", "irodori_cpu_speed": 1.1})
    assert res.status_code == 200
    assert res.json()["selected"]["irodori_speed"] == 1.0
    wav = admin_client.post("/api/v1/speech/tts", headers=CSRF_HEADERS, json={"text": "こんにちは"})
    assert wav.status_code == 200 and wav.headers["X-Speech-Engine"] == "irodori-cpu"


def test_cast_version_and_source_ownership(admin_client, installed, monkeypatch):
    from app.project_lab import cast_presets, cast_store

    project = installed.parent / "project"
    cast = project / ".controldeck/cast/adopted/test/voice-sample.wav"
    cast.parent.mkdir(parents=True)
    cast.write_bytes(pcm())
    preset = {"version": 3, "sample": str(cast.relative_to(project))}
    monkeypatch.setattr(cast_store, "project_dir", lambda _: project)
    monkeypatch.setattr(cast_presets, "load_preset", lambda *_: preset)
    async def convert(_binary, _verb, _sample, target, *_args):
        Path(target).write_bytes(b"GGUFcast")
    monkeypatch.setattr(irodori_native, "_run", convert)
    def choose(version=3):
        return admin_client.put("/api/v1/speech/irodori-cpu/reference", headers=CSRF_HEADERS,
                                json={"project": "demo", "person": "cast", "version": version,
                                      "rights_confirmed": True})
    assert choose(2).status_code == 422
    assert choose().status_code == 200
    outsider = project / "unrelated.wav"
    outsider.write_bytes(pcm(9))
    preset["sample"] = outsider.name
    assert choose().status_code == 422
    assert irodori_native.reference().read_bytes() == b"GGUFcast"
    assert cast.read_bytes() == pcm() and outsider.read_bytes() == pcm(9)


def test_aborted_upload_does_not_replace_active_voice(installed, monkeypatch):
    from fastapi import HTTPException
    from app.speech.router import _save_reference

    active = irodori_native.reference()
    active.write_bytes(b"GGUFprevious")
    async def verify():
        converting = asyncio.Event()
        class Request:
            async def receive(self):
                await converting.wait()
                return {"type": "http.disconnect"}
        async def convert(*_args):
            converting.set()
            await asyncio.sleep(10)
        monkeypatch.setattr(irodori_native, "_run", convert)
        with pytest.raises(HTTPException) as caught:
            await _save_reference("irodori-cpu", io.BytesIO(pcm()), Request())
        assert caught.value.status_code == 499
        assert active.read_bytes() == b"GGUFprevious"
        assert list(installed.iterdir()) == [active]
    asyncio.run(verify())

def test_smoke_failure_preserves_prior_and_cleans_abandoned_stage(installed, monkeypatch):
    active = irodori_native.reference()
    active.write_bytes(b"GGUFprevious")
    stale = installed / f"{irodori_native.VOICE_STAGE}interrupted"
    stale.mkdir()
    (stale / "reference.wav").write_bytes(pcm())
    model = installed / irodori_native.MODEL
    model.write_bytes(b"unrelated model")
    async def convert(_binary, _verb, _sample, target, *_args):
        assert not stale.exists()
        Path(target).write_bytes(b"GGUFnot-readable")
    async def smoke(*_args, staged_voice):
        assert staged_voice.read_bytes() == b"GGUFnot-readable"
        assert active.read_bytes() == b"GGUFprevious"
        raise RuntimeError("voice cannot be loaded")
    monkeypatch.setattr(irodori_native, "_run", convert)
    monkeypatch.setattr(irodori_native, "_speak", smoke)
    with pytest.raises(RuntimeError, match="voice cannot be loaded"):
        asyncio.run(irodori_native.save_reference(io.BytesIO(pcm())))
    assert sorted(installed.iterdir()) == sorted([active, model])
    assert active.read_bytes() == b"GGUFprevious"
