"""コンパニオン機器ごとの「読み上げの声と速さ」: app/companion/voice.py と router の /device/voices・/device/voice・/device/voice/sample。

目的:
- Models が Irodori のときは、採用した見本の声と機器ごとの速さで読み上げる。Supertonic の声設定は保存したまま隠す。
- 既定（空）は今までどおり Models の TTS の声・速さ。選んだ声・速さはその機器だけに効き、ほかの機器・全体の TTS 設定（speech-engines.json）・アシスタントは変わらない。
- 選べるのは Models の TTS と同じ声の一覧（F1〜F5・M1〜M5）・速さの範囲（0.7〜2.0）だけ。外れたものは 422 で何も変わらない。空/0 で既定へ戻る。
- 試聴は保存せずに選ぶ前の声で試しの文を合成する（省いた方は今の選択）。
- その声で合成できない（Supertonic が失敗した等）ときは全体の既定の声・速さで合成し直して止めない。
- 選択の変更は監査に残る。画面（Cookie）からも持ち主が同じ検証で選べる。
評価: 合成は模擬（呼ばれた声・速さを記録）。Irodori の WAV を実 ffmpeg で時計用 PCM に変換する。本番の TTS は呼ばない。
対象: route:companion-device-api, route:ui-api-companion, file:backend/app/companion/voice.py, file:backend/app/companion/talk.py
根拠: 2026-12-05 利用者「Supertonic3 のボイス設定もウォッチから変えられるように。設定はウォッチだけ。ControlDeck などは元の設定を維持」。
"""
from __future__ import annotations

import io
import shutil
import wave

import pytest
from sqlalchemy import select

from app.companion import talk
from app.database import SessionLocal
from app.models import AuditLog, CompanionDevice
from app.speech import irodori, irodori_native, settings, supertonic
from tests.conftest import CSRF_HEADERS
from tests.machine import linux_only
from tests.test_companion import _auth, _pair, _reset  # noqa: F401


@pytest.fixture()
def tts(monkeypatch):
    seen = {"calls": [], "fail_voice": None}

    async def synthesize(text, *, voice="F1", lang="ja", speed=1.05, steps=8):
        seen["calls"].append((voice, speed))
        if voice == seen["fail_voice"]:
            raise supertonic.SupertonicError("その声がありません")
        return b"RIFF"

    class _Proc:
        returncode = 0

        async def communicate(self, data):
            return b"\x01\x00" * 40, b""

        def kill(self):
            pass

    async def fake_exec(*a, **k):
        return _Proc()

    monkeypatch.setattr(supertonic, "synthesize", synthesize)
    monkeypatch.setattr("asyncio.create_subprocess_exec", fake_exec)
    monkeypatch.setattr("shutil.which", lambda name: "/usr/bin/ffmpeg")
    return seen


def _voice(client, key, **body):
    return client.put("/api/v1/companion/device/voice", json=body, headers=_auth(key))


def _sample(client, key, **body):
    return client.post("/api/v1/companion/device/voice/sample", json=body, headers=_auth(key))


@linux_only("Mac では選べない音声のエンジン（Whisper・Supertonic・Irodori の GPU 版）を使う")
def test_default_list_matches_models_tts_and_synthesis_is_unchanged(admin_client, tts):
    key = _pair(admin_client)["key"]
    body = admin_client.get("/api/v1/companion/device/voices", headers=_auth(key)).json()
    assert [v["id"] for v in body["voices"]] == ["", *settings.TTS_VOICES]          # Models の TTS と同じ一覧
    assert body["speed"]["min"] == 0.7 and body["speed"]["max"] == 2.0 and body["speed"]["default"] == settings.DEFAULTS["tts_speed"]
    assert body["current"] == {"id": "", "name": "既定", "speed": 0.0}
    r = _sample(admin_client, key)
    assert r.status_code == 200 and r.headers["x-sample-rate"] == "24000" and r.content
    assert tts["calls"] == [(settings.DEFAULTS["tts_voice"], settings.DEFAULTS["tts_speed"])]   # 今まで通り


@linux_only("Mac では選べない音声のエンジン（Whisper・Supertonic・Irodori の GPU 版）を使う")
def test_choice_applies_to_that_device_only_and_global_settings_stay(admin_client, tts):
    a, b = _pair(admin_client, "A"), _pair(admin_client, "B")
    before = settings.load()
    r = _voice(admin_client, a["key"], voice="M3", speed=1.25)
    assert r.status_code == 200 and r.json()["current"] == {"id": "M3", "name": "男性 3", "speed": 1.25}
    assert _sample(admin_client, a["key"]).status_code == 200
    assert _sample(admin_client, b["key"]).status_code == 200
    assert tts["calls"][0] == ("M3", 1.25) and tts["calls"][1] == (settings.DEFAULTS["tts_voice"], settings.DEFAULTS["tts_speed"])
    assert settings.load() == before                                                   # 全体の設定は変わらない
    status = admin_client.get("/api/v1/companion/device/status", headers=_auth(a["key"])).json()
    assert status["voice"] == {"id": "M3", "name": "男性 3", "speed": 1.25}
    assert admin_client.get("/api/v1/companion/device/status", headers=_auth(b["key"])).json()["voice"]["id"] == ""


@linux_only("Mac では選べない音声のエンジン（Whisper・Supertonic・Irodori の GPU 版）を使う")
def test_spoken_reply_uses_device_voice_but_other_synthesis_does_not(admin_client, tts):
    paired = _pair(admin_client)
    _voice(admin_client, paired["key"], voice="F4")
    import asyncio
    asyncio.run(talk.synthesize_pcm("こんにちは", paired["device_id"]))
    asyncio.run(talk.synthesize_pcm("こんにちは"))                                      # アシスタント等（機器なし）は既定のまま
    assert [c[0] for c in tts["calls"]] == ["F4", settings.DEFAULTS["tts_voice"]]


def test_out_of_list_voice_and_out_of_range_speed_are_422(admin_client, tts):
    paired = _pair(admin_client)
    assert _voice(admin_client, paired["key"], voice="Z9").status_code == 422
    assert _voice(admin_client, paired["key"], speed=0.5).status_code == 422
    assert _voice(admin_client, paired["key"], speed=2.5).status_code == 422
    assert _sample(admin_client, paired["key"], voice="Z9").status_code == 422
    with SessionLocal() as db:
        d = db.get(CompanionDevice, paired["device_id"])
        assert d.voice == "" and d.speech_rate == 0
    assert tts["calls"] == []


@linux_only("Mac では選べない音声のエンジン（Whisper・Supertonic・Irodori の GPU 版）を使う")
def test_partial_update_and_reset(admin_client, tts):
    key = _pair(admin_client)["key"]
    _voice(admin_client, key, voice="F2")
    assert _voice(admin_client, key, speed=0.85).json()["current"] == {"id": "F2", "name": "女性 2", "speed": 0.85}   # 声は変えない
    assert _voice(admin_client, key, voice="", speed=0).json()["current"] == {"id": "", "name": "既定", "speed": 0.0}


@linux_only("Mac では選べない音声のエンジン（Whisper・Supertonic・Irodori の GPU 版）を使う")
def test_sample_tries_candidate_without_saving(admin_client, tts):
    key = _pair(admin_client)["key"]
    _voice(admin_client, key, speed=1.5)
    assert _sample(admin_client, key, voice="M1").status_code == 200
    assert tts["calls"] == [("M1", 1.5)]                                                # 声は候補・速さは今の選択
    assert admin_client.get("/api/v1/companion/device/voices", headers=_auth(key)).json()["current"]["id"] == ""


@linux_only("Mac では選べない音声のエンジン（Whisper・Supertonic・Irodori の GPU 版）を使う")
def test_missing_voice_falls_back_to_the_default_voice(admin_client, tts):
    paired = _pair(admin_client)
    _voice(admin_client, paired["key"], voice="F5", speed=1.5)
    tts["fail_voice"] = "F5"
    r = _sample(admin_client, paired["key"])
    assert r.status_code == 200                                                         # 止めない
    assert tts["calls"] == [("F5", 1.5), (settings.DEFAULTS["tts_voice"], settings.DEFAULTS["tts_speed"])]
    tts["fail_voice"] = settings.DEFAULTS["tts_voice"]
    tts["calls"].clear()
    assert _sample(admin_client, paired["key"], voice="", speed=0).status_code == 502  # 既定も失敗したら今までどおり 502


@linux_only("Mac では選べない音声のエンジン（Whisper・Supertonic・Irodori の GPU 版）を使う")
def test_stale_stored_voice_is_ignored(admin_client, tts):
    paired = _pair(admin_client)
    with SessionLocal() as db:
        db.get(CompanionDevice, paired["device_id"]).voice = "GONE"
        db.commit()
    import asyncio
    asyncio.run(talk.synthesize_pcm("こんにちは", paired["device_id"]))
    assert tts["calls"] == [(settings.DEFAULTS["tts_voice"], settings.DEFAULTS["tts_speed"])]


@linux_only("Mac では選べない音声のエンジン（Whisper・Supertonic・Irodori の GPU 版）を使う")
def test_change_is_audited_and_screen_can_set_it(admin_client, tts):
    paired = _pair(admin_client)
    _voice(admin_client, paired["key"], voice="M2")
    listing = admin_client.get("/api/v1/companion/voices").json()
    assert [v["id"] for v in listing["voices"]] == ["", *settings.TTS_VOICES] and listing["speed"]["max"] == 2.0
    url = f"/api/v1/companion/devices/{paired['device_id']}/voice"
    r = admin_client.put(url, json={"voice": "F1", "speed": 1.05}, headers=CSRF_HEADERS)
    assert r.status_code == 200 and r.json()["device"]["voice"] == "F1" and r.json()["device"]["speech_rate"] == 1.05
    assert admin_client.put(url, json={"voice": "x"}, headers=CSRF_HEADERS).status_code == 422
    assert admin_client.put(url, json={"speed": 9}, headers=CSRF_HEADERS).status_code == 422
    assert admin_client.put("/api/v1/companion/devices/none/voice", json={"voice": ""}, headers=CSRF_HEADERS).status_code == 404
    with SessionLocal() as db:
        rows = db.execute(select(AuditLog).where(AuditLog.action == "companion.voice.set", AuditLog.resource_id == paired["device_id"])).scalars().all()
    assert len(rows) == 2


@pytest.mark.parametrize("engine,prefix", [(irodori, "irodori"), (irodori_native, "irodori_cpu")])
def test_selected_irodori_reaches_watch_speech_and_preview(admin_client, monkeypatch, engine, prefix):
    if not shutil.which("ffmpeg"):
        pytest.skip("real ffmpeg is required to exercise 48 → 24 kHz")
    watch, other = _pair(admin_client), _pair(admin_client, "別の時計")
    key = watch["key"]
    assert _voice(admin_client, key, voice="F4", speed=1.25).status_code == 200
    settings.save({"tts": engine.ENGINE_ID, f"{prefix}_speed": 0.95,
                     f"{prefix}_steps": 3, f"{prefix}_style": "丁寧に"})
    monkeypatch.setattr(engine, "ready", lambda: True)
    monkeypatch.setattr(supertonic, "ready", lambda: False)
    calls = []

    async def synth(text, *, speed, steps, style):
        assert 0 < len(text) <= 300
        calls.append((text, speed, steps, style))
        out = io.BytesIO()
        with wave.open(out, "wb") as audio:
            audio.setparams((1, 2, 48000, 0, "NONE", "not compressed"))
            audio.writeframes(b"\x12\x00" * 4800)
        return out.getvalue()

    monkeypatch.setattr(engine, "synthesize", synth)
    try:
        listing = admin_client.get("/api/v1/companion/device/voices", headers=_auth(key)).json()
        assert [v["id"] for v in listing["voices"]] == [""]
        assert listing["current"]["id"] == "" and listing["current"]["speed"] == 1.25
        assert listing["speed"]["default"] == 0.95
        assert _voice(admin_client, key, voice="F2").status_code == 422
        assert _sample(admin_client, key, voice="F2").status_code == 422
        assert admin_client.get("/api/v1/companion/device/status", headers=_auth(key)).json()["speech"]

        async def ask(*_args):
            return {"state": "done", "text": "あ" * 300}
        monkeypatch.setattr(talk, "_ask", ask)
        answer = admin_client.post("/api/v1/companion/device/ask", headers=_auth(key), json={"text": "こんにちは"})
        assert answer.status_code == 200 and answer.json()["speech"]
        assert answer.json()["chunks"] > 1
        path = f"/api/v1/companion/device/turns/{answer.json()['turn']}/speech/0"
        assert admin_client.get(path, headers=_auth(other["key"])).status_code == 404
        spoken = admin_client.get(path, headers=_auth(key))
        preview = _sample(admin_client, other["key"])
        for audio in (spoken, preview):
            assert audio.status_code == 200
            assert audio.headers["x-sample-rate"] == "24000"
            assert audio.headers["x-sample-format"] == "s16le-mono"
            assert len(audio.content) == 4800 and audio.content[:4] != b"RIFF"
        assert calls[0][1:] == (1.25, 3, "丁寧に")
        assert ("この声で話します。", 0.95, 3, "丁寧に") in calls
        assert settings.load()["tts"] == engine.ENGINE_ID

        monkeypatch.setattr(engine, "ready", lambda: False)
        assert not admin_client.get("/api/v1/companion/device/status", headers=_auth(key)).json()["speech"]
        assert _sample(admin_client, key).status_code == 409
    finally:
        settings.save({k: settings.DEFAULTS[k] for k in ("tts", f"{prefix}_speed", f"{prefix}_steps", f"{prefix}_style")})
    assert admin_client.get("/api/v1/companion/device/voices", headers=_auth(key)).json()["current"]["id"] == "F4"
