"""TTS / ASR のエンジン一覧・選択・導入・合成の API。Models の「TTS / ASR」タブが使う。"""
from __future__ import annotations

import asyncio

from typing import Literal

from fastapi import APIRouter, Depends, Form, HTTPException, Request, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field

from app.audit import service as audit
from app.database import get_db
from app.jobs import service as jobs
from app.models import User
from app.security.deps import require_permission
from app.speech import evaluate, haas15, irodori, irodori_native, settings, supertonic, updates
from app.speech.dispatch import IRODORI_ENGINES
from app.workflows import asr

router = APIRouter(prefix="/speech", tags=["speech"])
_asr_jobs: dict[str, str] = {}


def _asr_engine(engine: str) -> dict:
    job = jobs.get(_asr_jobs[engine]) if engine in _asr_jobs else None
    installing = bool(job and job.status in ("queued", "running"))
    if engine == "haas":
        ready = asr.haas_ready()
        return {
            "id": "haas", "name": "Haas-ja v1.0", "kind": "asr", "ready": ready, "installed": ready,
            "installing": installing, "job_id": job.id if installing and job else None,
            "runtime": "sherpa-onnx 2.0.1（CPU）", "model": "Haas-ja-v1.0（量子化）", "language": "ja",
            "model_bytes": sum(size for size, _ in asr.HAAS_FILES.values()), "storage": str(asr.haas_root()),
            "summary": "日本語。whisper より約 8 倍速く、句読点も付く（既定）",
            "error": asr.last_install_error if not ready else "",
        }
    if engine == "haas-v15":
        ready = haas15.ready()
        return {
            "id": "haas-v15", "name": "Haas-ja v1.5", "kind": "asr", "ready": ready, "installed": ready,
            "installing": installing, "job_id": job.id if installing and job else None,
            "runtime": f"onnxruntime（公式の Haas-ASR {haas15.CODE_COMMIT[:7]}・CPU）", "model": "Haas-ja-v1.5（int8・公式 ONNX）",
            "language": "ja", "model_bytes": haas15.model_bytes(), "storage": str(haas15.root()),
            "summary": "日本語。公式の ONNX 版。形式が v1.0 と違うので別のエンジン。出力は「聞こえたまま／言いたかった形」を選べる。"
                       "手元の評価では v1.0 の方が誤りが少なかった（取得はボタンから）",
            "error": "", "license": "Apache-2.0",
        }
    if engine == "parakeet-en":
        ready = asr.parakeet_ready()
        return {
            "id": "parakeet-en", "name": "Parakeet TDT 0.6B v2", "kind": "asr", "ready": ready, "installed": ready,
            "installing": installing, "job_id": job.id if installing and job else None,
            "runtime": "sherpa-onnx 2.0.1（CPU）", "model": "nvidia/parakeet-tdt-0.6b-v2（int8）", "language": "en",
            "model_bytes": sum(size for size, _ in asr.PARAKEET_FILES.values()), "storage": str(asr.parakeet_root()),
            "summary": "英語。英会話向け。実音声で単語の誤り 3%、雑音にも強い（CC-BY-4.0）",
            "error": "",
        }
    if engine == "auto-ja-en":
        ready = asr.auto_ready()
        return {
            "id": "auto-ja-en", "name": "日英自動（Haas-ja / Parakeet）", "kind": "asr", "ready": ready, "installed": ready,
            "installing": installing, "job_id": job.id if installing and job else None,
            "runtime": "sherpa-onnx 2.0.1（CPU）", "model": "Whisper tiny で言語判定 → Haas-ja / Parakeet", "language": "ja+en",
            "model_bytes": sum(size for size, _ in asr.LID_FILES.values()) + sum(size for size, _ in asr.HAAS_FILES.values())
            + sum(size for size, _ in asr.PARAKEET_FILES.values()), "storage": str(asr.lid_root()),
            "summary": "日本語と英語を区切りごとに自動で聞き分ける。文の中の英単語はカタカナになる",
            "error": "",
        }
    ready = asr.whisper_ready()
    return {
        "id": "whisper", "name": f"whisper.cpp {asr.MODEL_NAME}", "kind": "asr", "ready": ready, "installed": ready,
        "installing": installing, "job_id": job.id if installing and job else None,
        "runtime": f"whisper.cpp {asr.WHISPER_VERSION}（CPU）", "model": asr.MODEL_NAME, "language": asr.whisper_language(),
        "model_bytes": asr.MODEL_BYTES, "storage": str(asr.runtime_root()),
        "summary": "多言語（日本語・英語・自動）。遅い。導入時にソースからビルドする（git と cmake が要る）",
        "error": "",
    }


# エンジン → 版・評価を持つ更新の部品（speech/updates.py）
ENGINE_COMPONENT = {"haas": "asr-haas", "parakeet-en": "asr-parakeet", "auto-ja-en": "asr-lid"}


def _eval_view(component_id: str) -> dict | None:
    row = evaluate.last(component_id)
    return {"version": row.get("version", ""), "ok": bool(row.get("ok")), "reasons": list(row.get("reasons") or []),
            "at": row.get("at", 0)} if row else None


def engines() -> dict:
    rows = [_asr_engine(engine) for engine in settings.ASR_ENGINES]
    for engine in (supertonic, irodori, irodori_native):
        if engine.ENGINE_ID in settings.TTS_ENGINES:
            row = engine.status()
            if engine is supertonic:
                row["summary"] = "31 言語の多言語 TTS。CPU で実時間の十数倍速。上流は開発終了のため保管庫から導入する"
            rows.append(row)
    badges = updates.engine_badges()
    view = updates.view()
    by_component = {c["id"]: c for c in view["components"]}
    for row in rows:
        row["update"] = badges.get(row["id"])    # 新しい版があるときだけ（保存した確認の結果。画面の印）
        # 版の選択（旧版の保管・新しい世代・評価）は、エンジンのカードに 1 か所へ集める（同じ機能に 2 つの道を作らない）
        component = by_component.get(ENGINE_COMPONENT.get(row["id"], ""))
        row["component"] = component["id"] if component else None
        row["versions"] = component["versions"] if component else []
        row["successor"] = component["successor"] if component else None
        row["evaluation"] = (component["evaluation"] if component else None) if row["id"] != "haas-v15" else _eval_view(haas15.EVAL_ID)
        row["is_default"] = row["id"] == settings.DEFAULTS["asr"]
    return {
        "selected": settings.load(),
        "engines": rows,
        "active_asr": (asr.engine_order() or [None])[0],
        "filter": {"ready": asr.filter_ready(), "gate": dict(asr.gate_counts),
                   "presets": settings.FILTER_PRESETS, "ranges": settings.FILTER_RANGES},
    }


@router.get("/engines")
def list_engines(user: User = Depends(require_permission("workflows.run"))):
    return engines()


@router.get("/updates")
def get_updates(user: User = Depends(require_permission("workflows.run"))):
    """ASR・TTS の更新の状況（部品ごとの現在・最新・大きさ、自動更新の設定と前回の結果）。"""
    return updates.view()


@router.post("/updates/check")
async def check_updates(request: Request, user: User = Depends(require_permission("settings.manage")), db=Depends(get_db)):
    """上流に新しい版があるかを確かめる（読むだけの問い合わせ。何も取得・適用しない）。"""
    await asyncio.to_thread(updates.check_all)
    audit.record(db, "speech.update.check", user=user, resource_type="runtime", resource_id="speech", request=request)
    return updates.view()


class UpdateRun(BaseModel):
    model_config = ConfigDict(extra="forbid")
    components: list[str] | None = Field(default=None, max_length=16)   # 省略は更新できるもの全部


@router.post("/updates/run-jobs", status_code=201)
async def run_updates(body: UpdateRun, request: Request, user: User = Depends(require_permission("settings.manage")),
                      db=Depends(get_db)):
    """新しい版へ更新する Job を始める。取得が済んで検証できてから入れ替え、動かなければ元に戻す。"""
    if body.components is not None and any(item not in updates.BY_ID or not updates.BY_ID[item].apply for item in body.components):
        raise HTTPException(status_code=422, detail="ボタンで更新できない部品です")
    if updates.running():
        raise HTTPException(status_code=409, detail="更新はすでに実行中です")
    if reason := updates._blocked():
        raise HTTPException(status_code=409, detail=reason)
    job = updates.start_job(user.id, trigger="manual", only=body.components)
    audit.record(db, "speech.update.run", user=user, resource_type="runtime", resource_id="speech", request=request,
                 metadata={"job_id": job.id, "components": body.components})
    return {"job_id": job.id}


@router.post("/updates/{component_id}/rollback")
async def rollback_update(component_id: str, request: Request, user: User = Depends(require_permission("settings.manage")),
                          db=Depends(get_db)):
    if component_id not in updates.BY_ID:
        raise HTTPException(status_code=404, detail="未知の部品です")
    if updates.running():
        raise HTTPException(status_code=409, detail="更新の実行中は戻せません")
    try:
        await updates.rollback_component(component_id)
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    await asyncio.to_thread(updates.check_all)
    audit.record(db, "speech.update.rollback", user=user, resource_type="runtime", resource_id=component_id, request=request)
    return updates.view()


class AutoUpdateBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool | None = None
    time: str | None = None


@router.post("/updates/{component_id}/versions/{key}/activate")
async def activate_version(component_id: str, key: str, request: Request, user: User = Depends(require_permission("settings.manage")),
                           db=Depends(get_db)):
    """残してある旧版（または新しい世代）を使う版にする。いまの版も残す。動かなければ元へ戻す。"""
    if component_id not in updates.BY_ID:
        raise HTTPException(status_code=404, detail="未知の部品です")
    if updates.running():
        raise HTTPException(status_code=409, detail="更新の実行中は版を切り替えられません")
    try:
        await updates.activate_version(component_id, key)
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)[:300]) from exc
    audit.record(db, "speech.version.activate", user=user, resource_type="runtime", resource_id=component_id, request=request,
                 metadata={"key": key})
    return updates.view()


@router.delete("/updates/{component_id}/versions/{key}")
async def delete_version(component_id: str, key: str, request: Request, user: User = Depends(require_permission("settings.manage")),
                         db=Depends(get_db)):
    """残してある旧版を消す（使っている版は消せない）。消すのは利用者がこの操作をしたときだけ。"""
    if component_id not in updates.BY_ID:
        raise HTTPException(status_code=404, detail="未知の部品です")
    try:
        updates.delete_version(component_id, key)
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)[:300]) from exc
    audit.record(db, "speech.version.delete", user=user, resource_type="runtime", resource_id=component_id, request=request,
                 metadata={"key": key})
    return updates.view()


@router.put("/updates/auto")
def save_auto_update(body: AutoUpdateBody, request: Request, user: User = Depends(require_permission("settings.manage")),
                     db=Depends(get_db)):
    try:
        values = updates.save_settings(body.model_dump(exclude_none=True))
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    audit.record(db, "speech.update.auto_settings", user=user, resource_type="settings", resource_id="speech-update",
                 request=request, metadata=values)
    return updates.view()


class EngineSelection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    asr: Literal[settings.ASR_ENGINES] | None = None  # type: ignore[valid-type]
    tts: Literal[settings.TTS_ENGINES] | None = None  # type: ignore[valid-type]
    irodori_gender: settings.VoiceGender | None = None
    irodori_cpu_gender: settings.VoiceGender | None = None
    irodori_speed: float | None = Field(default=None, ge=0.7, le=2)
    irodori_steps: int | None = Field(default=None, ge=1, le=16, strict=True)
    irodori_style: str | None = Field(default=None, max_length=120)
    irodori_cpu_speed: float | None = Field(default=None, ge=0.7, le=2)
    irodori_cpu_steps: int | None = Field(default=None, ge=1, le=16, strict=True)
    irodori_cpu_style: str | None = Field(default=None, max_length=120)
    tts_voice: Literal[settings.TTS_VOICES] | None = None  # type: ignore[valid-type]
    tts_speed: float | None = Field(default=None, ge=settings.SPEED_RANGE[0], le=settings.SPEED_RANGE[1])
    tts_steps: int | None = Field(default=None, ge=2, le=32)
    tts_language: Literal[settings.TTS_LANGUAGES] | None = None  # type: ignore[valid-type]
    whisper_language: Literal[settings.WHISPER_LANGUAGES] | None = None  # type: ignore[valid-type]
    haas15_mode: Literal[settings.HAAS15_MODES] | None = None  # type: ignore[valid-type]
    # 入力フィルター: 変える項目だけ送る（プリセットを選ぶとその値に揃う。細かい値を変えるとカスタム）
    input_filter: dict[str, object] | None = None


@router.put("/engines")
def select_engines(body: EngineSelection, request: Request,
                   user: User = Depends(require_permission("settings.manage")), db=Depends(get_db)):
    values = {kind: value for kind, value in body.model_dump().items() if value is not None}
    try:
        selected = settings.save(values)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    audit.record(db, "speech.engines.select", user=user, resource_type="settings", resource_id="speech-engines",
                 request=request, metadata={k: v for k, v in values.items() if k not in ("irodori_style", "irodori_cpu_style")})
    return engines() | {"selected": selected}


@router.post("/engines/{engine_id}/install-jobs", status_code=201)
async def install_engine(engine_id: str, request: Request,
                         user: User = Depends(require_permission("settings.manage")), db=Depends(get_db)):
    if engine_id not in settings.ASR_ENGINES + settings.TTS_ENGINES:
        raise HTTPException(404, "この機種では使えないエンジンです")
    if engine_id == supertonic.ENGINE_ID:
        job = supertonic.start_install_job(user.id)
    elif engine_id == irodori.ENGINE_ID:
        job = irodori.start_install_job(user.id)
    elif engine_id == irodori_native.ENGINE_ID:
        job = irodori_native.start_install_job(user.id)
    elif engine_id in ("haas", "haas-v15", "whisper", "parakeet-en", "auto-ja-en"):
        current = jobs.get(_asr_jobs[engine_id]) if engine_id in _asr_jobs else None
        if current and current.status in ("queued", "running"):
            return {"job_id": current.id, "reused": True}

        async def run(job: jobs.Job) -> dict:
            if engine_id == "haas-v15":
                await haas15.install(job)
                if not haas15.ready():
                    raise RuntimeError("Haas-ja v1.5 の導入後の確認に失敗しました")
            elif engine_id == "haas":
                await asr.install_haas(job)
                if not asr.haas_ready():
                    raise RuntimeError("Haas-ja の導入後の確認に失敗しました")
            elif engine_id == "auto-ja-en":
                await asr.install_auto(job)
                if not asr.auto_ready():
                    raise RuntimeError("日英自動の導入後の確認に失敗しました")
            elif engine_id == "parakeet-en":
                await asr.install_parakeet(job)
                if not asr.parakeet_ready():
                    raise RuntimeError("Parakeet の導入後の確認に失敗しました")
            else:
                await asr.install_whisper(job)
            return _asr_engine(engine_id)

        label = {"haas-v15": "Haas-ja v1.5（ASR）", "haas": "Haas-ja（ASR）", "parakeet-en": "Parakeet（英語 ASR）", "auto-ja-en": "日英自動（ASR）",
                 "whisper": "whisper.cpp（ASR）"}[engine_id]
        job = jobs.create("speech.install", f"{label}を導入", run, owner_user_id=user.id, priority=-5)
        _asr_jobs[engine_id] = job.id
    else:
        raise HTTPException(status_code=404, detail="未知の音声エンジンです")
    audit.record(db, "speech.install", user=user, resource_type="runtime", resource_id=engine_id,
                 request=request, metadata={"job_id": job.id})
    return {"job_id": job.id, "reused": False}


@router.post("/engines/haas-v15/evaluate-jobs", status_code=201)
async def evaluate_haas15(request: Request, user: User = Depends(require_permission("settings.manage")), db=Depends(get_db)):
    """Haas-ja v1.5 を v1.0 と同じ入力で比べる（現行より悪くならないことが合格の条件。結果はカードに出る）。"""
    if not (haas15.ready() and asr.haas_ready()):
        raise HTTPException(status_code=409, detail="比べるには Haas-ja v1.0 と v1.5 の両方の導入が要ります")

    async def run(job: jobs.Job) -> dict:
        return await haas15.evaluate_job(job)

    job = jobs.create("speech.evaluate", "Haas-ja v1.5 を v1.0 と比べて評価", run, owner_user_id=user.id, priority=-5)
    audit.record(db, "speech.evaluate", user=user, resource_type="runtime", resource_id="haas-v15", request=request,
                 metadata={"job_id": job.id})
    return {"job_id": job.id}


@router.post("/engines/{engine_id}/uninstall")
async def uninstall_engine(engine_id: str, request: Request,
                           user: User = Depends(require_permission("settings.manage")), db=Depends(get_db)):
    """音声エンジンを外す。Supertonic 3 は実行環境だけを消し、保管庫（ソース・重み）は残す。"""
    if engine_id == supertonic.ENGINE_ID:
        await asyncio.to_thread(supertonic.uninstall)
    elif engine_id == irodori.ENGINE_ID:
        if irodori.installing():
            raise HTTPException(status_code=409, detail="導入中は外せません")
        await irodori.uninstall()
    elif engine_id == irodori_native.ENGINE_ID:
        if irodori_native.installing():
            raise HTTPException(status_code=409, detail="irodori-cpu を導入中です")
        await irodori_native.uninstall()
    elif engine_id in ("haas", "haas-v15", "whisper", "parakeet-en", "auto-ja-en"):
        current = jobs.get(_asr_jobs[engine_id]) if engine_id in _asr_jobs else None
        if current and current.status in ("queued", "running"):
            raise HTTPException(status_code=409, detail="導入中は外せません")
        await asyncio.to_thread(asr.uninstall_engine, engine_id)
    else:
        raise HTTPException(status_code=404, detail="未知の音声エンジンです")
    audit.record(db, "speech.uninstall", user=user, resource_type="runtime", resource_id=engine_id, request=request)
    return engines()


class SpeechRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = Field(min_length=1, max_length=supertonic.MAX_TEXT_CHARS)
    # 省略すると Models の TTS で選んだ既定の声・速さ
    voice: Literal[supertonic.VOICES] | None = None  # type: ignore[valid-type]
    lang: Literal[supertonic.LANGUAGES] = "ja"  # type: ignore[valid-type]
    speed: float | None = Field(default=None, ge=0.7, le=2.0)
    steps: int | None = Field(default=None, ge=1, le=32)


@router.post("/tts")
async def text_to_speech(body: SpeechRequest, user: User = Depends(require_permission("workflows.run"))):
    """選んだ TTS エンジンで WAV を返す。"""
    chosen = settings.load()
    engine = str(chosen["tts"])
    if engine in IRODORI_ENGINES:
        runtime, prefix = IRODORI_ENGINES[engine]
        if not runtime.ready():
            raise HTTPException(status_code=409, detail="Irodori を Models の TTS / ASR から導入してください")
        if body.voice or (body.steps and body.steps > 16):
            raise HTTPException(status_code=422, detail="Irodori は見本音声と 1〜16 ステップを使います")
        try:
            audio = await runtime.synthesize(
                body.text, speed=body.speed or float(chosen[f"{prefix}_speed"]),
                steps=body.steps or int(chosen[f"{prefix}_steps"]), style=str(chosen[f"{prefix}_style"]))
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except (RuntimeError, OSError) as exc:
            raise HTTPException(status_code=502, detail="Irodori の音声合成に失敗しました") from exc
        return Response(content=audio, media_type="audio/wav",
                        headers={"Cache-Control": "no-store", "X-Speech-Engine": engine})
    if engine == supertonic.ENGINE_ID and not supertonic.ready():
        # この機械に無ければ、手元のノード（推論 PC）の Supertonic をゲートウェイ経由で使う
        from app.models_mgmt import gateway_infer

        lang = str(chosen["tts_language"]) if chosen["tts_language"] != "auto" else body.lang
        remote = await gateway_infer.remote_speech(body.text, voice=body.voice or str(chosen["tts_voice"]), lang=lang,
                                                   speed=body.speed if body.speed is not None else float(chosen["tts_speed"]),
                                                   steps=body.steps if body.steps is not None else int(chosen["tts_steps"]))
        if remote is not None:
            return Response(content=remote, media_type="audio/wav", headers={"Cache-Control": "no-store", "X-Speech-Engine": engine})
    if engine != supertonic.ENGINE_ID or not supertonic.ready():
        raise HTTPException(status_code=409, detail="TTS エンジンが未導入です（Models の TTS / ASR から導入）")
    try:
        # 読む言語: 設定で固定していればそれ、自動なら呼ぶ側の判定（文字に日本語があれば ja）
        lang = str(chosen["tts_language"]) if chosen["tts_language"] != "auto" else body.lang
        audio = await supertonic.synthesize(body.text, voice=body.voice or str(chosen["tts_voice"]), lang=lang,
                                            speed=body.speed if body.speed is not None else float(chosen["tts_speed"]),
                                            steps=body.steps if body.steps is not None else int(chosen["tts_steps"]))
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except supertonic.SupertonicError as exc:
        raise HTTPException(status_code=502, detail="音声合成に失敗しました") from exc
    return Response(content=audio, media_type="audio/wav",
                    headers={"Cache-Control": "no-store", "X-Speech-Engine": engine})


class CastReference(BaseModel):
    model_config = ConfigDict(extra="forbid")
    project: str = Field(min_length=1, max_length=256)
    person: str = Field(min_length=1, max_length=64)
    version: int = Field(ge=1)
    rights_confirmed: Literal[True]


VoiceEngine = Literal["irodori", "irodori-cpu"]


def _reference_engine(voice_engine: VoiceEngine) -> str:
    return irodori_native.ENGINE_ID if voice_engine == "irodori-cpu" else irodori.ENGINE_ID


async def _save_reference(voice_engine: VoiceEngine, source, request: Request) -> None:
    if voice_engine != "irodori-cpu":
        await asyncio.to_thread(irodori.save_reference, source)
        return

    async def disconnected() -> None:
        # FastAPI has fully consumed the reference payload before this point.
        # Block on ASGI's disconnect rather than cancel a poller's receive scope.
        while (await request.receive()).get("type") != "http.disconnect":
            pass

    conversion = asyncio.create_task(irodori_native.save_reference(source))
    client = asyncio.create_task(disconnected())
    try:
        await asyncio.wait((conversion, client), return_when=asyncio.FIRST_COMPLETED)
        if not conversion.done():
            raise HTTPException(status_code=499, detail="見本音声の保存を中断しました")
        await conversion
    except (irodori_native.ReferenceSuperseded, RuntimeError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    finally:
        for task in (conversion, client):
            if not task.done():
                task.cancel()
        await asyncio.gather(conversion, client, return_exceptions=True)


@router.put("/{voice_engine}/reference")
async def set_reference(voice_engine: VoiceEngine, body: CastReference, request: Request,
                  user: User = Depends(require_permission("settings.manage")),
                  _view: User = Depends(require_permission("project_lab.view")), db=Depends(get_db)):
    from app.project_lab import cast_presets, cast_store

    try:
        project = cast_store.project_dir(body.project)
        preset = cast_presets.load_preset(project, body.person)
        if not preset or preset.get("version") != body.version:
            raise cast_store.CastError("声のプリセットを選び直してください")
        path = cast_store.safe_relative(project, preset.get("sample"), must_exist=True, suffixes={".wav"})
        if not path.is_relative_to(cast_store.cast_dir(project)):
            raise cast_store.CastError("キャストの見本音声だけ指定できます")
        await _save_reference(voice_engine, path, request)
    except (ValueError, OSError) as exc:
        raise HTTPException(status_code=422, detail="キャストの見本を確認してください（PCM WAV、1〜30秒）") from exc
    audit.record(db, "speech.irodori.reference.set", user=user, resource_type="settings",
                 resource_id=_reference_engine(voice_engine), request=request)
    return engines()


@router.delete("/{voice_engine}/reference")
async def clear_reference(voice_engine: VoiceEngine, request: Request, user: User = Depends(require_permission("settings.manage")), db=Depends(get_db)):
    if voice_engine == "irodori-cpu":
        try:
            await irodori_native.clear_reference()
        except irodori_native.ReferenceSuperseded as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
    else:
        irodori.reference().unlink(missing_ok=True)
    audit.record(db, "speech.irodori.reference.clear", user=user, resource_type="settings",
                 resource_id=_reference_engine(voice_engine), request=request)
    return engines()


@router.post("/{voice_engine}/reference")
async def upload_reference(voice_engine: VoiceEngine, request: Request, audio: UploadFile, rights_confirmed: bool = Form(...),
                     user: User = Depends(require_permission("settings.manage")), db=Depends(get_db)):
    if not rights_confirmed:
        raise HTTPException(status_code=422, detail="見本音声の使用権を確認してください")
    if audio.size is None or audio.size > 24 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="見本音声は 24 MB 以内です")
    try:
        await _save_reference(voice_engine, audio.file, request)
    except (ValueError, OSError) as exc:
        raise HTTPException(status_code=422, detail="1〜30 秒の PCM WAV を選んでください") from exc
    audit.record(db, "speech.irodori.reference.upload", user=user, resource_type="settings",
                 resource_id=_reference_engine(voice_engine), request=request)
    return engines()
