"""機器ごとの「読み上げの声」（利用者 2026-12-05「Supertonic3 のボイス設定もウォッチから変えられるように。設定はウォッチだけ。ControlDeck などは元の設定を維持」）。

- 保存は `CompanionDevice.voice`（声の id。空＝既定）と `speech_rate`（速さ。0＝既定）だけ。ControlDeck 全体の TTS の設定（speech-engines.json）・
  アシスタントの読み上げ・他の機器は一切変えない。既定は Models の TTS で選んだ声・速さ（talk.synthesize_pcm が settings.load() で読む）。
- 選べる声と速さの範囲は **Models の TTS の設定と同じ部品**（speech/settings.TTS_VOICES・SPEED_RANGE。画面の声の選択も同じ値）から取る。新しい一覧は持たない。
  Supertonic 3 の声は F1〜F5・M1〜M5 の 10 種（言語は文から自動で ja/en を判定するので声ごとの言語は無い）。品質（steps）・読む言語は全体の設定のまま（機器では変えない）。
- 声が無い・Supertonic が失敗したときは、全体の既定の声・速さで合成し直して会話を止めない（talk.synthesize_pcm）。
"""
from __future__ import annotations

from fastapi import HTTPException

from app.database import SessionLocal
from app.models import CompanionDevice
from app.speech import settings
from app.speech.dispatch import IRODORI_ENGINES

SAMPLE_TEXT = "この声で話します。"
SPEED_STEPS = (0.85, 0.95, 1.05, 1.25, 1.5)     # 機器の「速さ n/5」。3 番目が全体の既定（1.05）と同じ


def voices() -> list[dict]:
    """機器が選べる声（先頭は既定＝id 空）。id・name・short・gender。"""
    chosen = settings.load()
    if str(chosen["tts"]) in IRODORI_ENGINES:
        return [{"id": "", "name": "既定（Models の Irodori）", "short": "既定", "gender": ""}]
    default = str(chosen["tts_voice"])
    out = [{"id": "", "name": f"既定（{label(default)}）", "short": "既定", "gender": ""}]
    for v in settings.TTS_VOICES:
        out.append({"id": v, "name": label(v), "short": label(v), "gender": "female" if v.startswith("F") else "male"})
    return out


def label(voice: str) -> str:
    return f"{'女性' if voice.startswith('F') else '男性'} {voice[1:]}"


def speed_info() -> dict:
    low, high = settings.SPEED_RANGE
    chosen = settings.load()
    selected = IRODORI_ENGINES.get(str(chosen["tts"]))
    key = f"{selected[1]}_speed" if selected else "tts_speed"
    return {"min": low, "max": high, "default": float(chosen[key]), "steps": list(SPEED_STEPS)}


def validate(voice: str | None, speed: float | None) -> tuple[str | None, float | None]:
    """None は「変えない」。声は一覧にあるものだけ（空で既定）、速さは範囲内（0 で既定）。範囲外・一覧に無いものは 422。"""
    if voice is not None:
        voice = voice.strip()
        if voice and (voice not in settings.TTS_VOICES or str(settings.load()["tts"]) in IRODORI_ENGINES):
            raise HTTPException(status_code=422, detail="一覧にない声は選べません")
    if speed is not None:
        low, high = settings.SPEED_RANGE
        if speed != 0 and not low <= speed <= high:
            raise HTTPException(status_code=422, detail=f"速さは {low}〜{high} の範囲で選んでください")
    return voice, speed


def current(device_id: str) -> tuple[str, float]:
    with SessionLocal() as db:
        device = db.get(CompanionDevice, device_id)
        if device is None:
            return "", 0.0
        return str(device.voice or ""), float(device.speech_rate or 0.0)


def save(device_id: str, voice: str | None, speed: float | None) -> None:
    with SessionLocal() as db:
        device = db.get(CompanionDevice, device_id)
        if device is not None:
            if voice is not None:
                device.voice = voice
            if speed is not None:
                device.speech_rate = float(speed)
            db.commit()


def describe(voice: str, speed: float) -> dict:
    if str(settings.load()["tts"]) in IRODORI_ENGINES:
        voice = ""
    return {"id": voice, "name": label(voice) if voice else "既定", "speed": speed or 0.0}


def effective(device_id: str | None) -> tuple[str | None, float | None]:
    """合成に使う機器の上書き（無ければ None＝全体の既定）。今の一覧に無い声・範囲外の速さは無かったことにする。"""
    if not device_id:
        return None, None
    voice, speed = current(device_id)
    low, high = settings.SPEED_RANGE
    return (voice if voice in settings.TTS_VOICES else None), (speed if low <= speed <= high else None)
