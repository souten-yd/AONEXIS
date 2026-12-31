"""ゲートウェイの埋め込み・reranker・音声認識・音声合成の口（/v1/embeddings・/v1/rerank・/v1/audio/transcriptions・/v1/audio/speech）。

司令塔が別の機械（Mac など）にいても、推論 PC の bge-m3・ruri・Parakeet・Supertonic を使えるようにする。
- 口は OpenAI 互換（embeddings・audio/*）と Cohere／Jina 互換（rerank）。鍵はゲートウェイと同じ（gateway._authorize）。
- 振り分けはチャットと同じ node_router（plan_sync の role 付き）。守る資料（機密の印・守る区分・音声）は手元（home_lan）のノードだけ。
  埋め込みは次元の違うノードへ振らない（索引が壊れる）。
- この機械で動かすときは、既存のランタイムの起動（呼ばれたらロード・ensure_ready）と受け入れ（llm_admission）を通る。
- 内部の呼び出し側（rag・時計・音声入力）は、この機械で使えるなら今までの道のまま（HTTP を経ない）。この機械で使えないときだけ
  remote_* でノードへ振る（呼び出し側は守る資料のため常に confidential=True。手元のノードだけ）。
"""
from __future__ import annotations

import asyncio
import io
import json
import logging
import shutil
from typing import Any

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse, Response

from app.config import data_dir
from app.models_mgmt import node_router, nodes

logger = logging.getLogger("control_deck.gateway.infer")

ASR_MODEL = "control-deck-asr"
TTS_MODEL = "control-deck-tts"
MAX_AUDIO_BYTES = 25 * 1024 * 1024
MAX_INPUTS = 2048
MAX_DOCUMENTS = 1000
_FORMATS = {"wav": ("audio/wav", None), "mp3": ("audio/mpeg", "mp3"), "opus": ("audio/ogg", "opus"),
            "flac": ("audio/flac", "flac"), "aac": ("audio/aac", "adts"), "pcm": ("audio/L16", "s16le")}


# ---- 埋め込みの次元の記録（学んだ次元。次元の違うノードへ振らないために使う） ----
def _dims_path():
    return data_dir() / "embed-dims.json"


def _dims() -> dict[str, int]:
    try:
        data = json.loads(_dims_path().read_text(encoding="utf-8"))
        return {str(k): int(v) for k, v in data.items()} if isinstance(data, dict) else {}
    except (OSError, ValueError, TypeError):
        return {}


def known_dim(model: str) -> int:
    return _dims().get(model, 0)


def learn_dim(model: str, dim: int) -> None:
    if not model or dim <= 0 or _dims().get(model) == dim:
        return
    data = _dims()
    data[model] = dim
    try:
        _dims_path().parent.mkdir(parents=True, exist_ok=True)
        _dims_path().write_text(json.dumps(data), encoding="utf-8")
    except OSError:
        logger.debug("次元の記録を書けません", exc_info=True)


# ---- この機械の状態 ----
def _instance(model: str, role: str) -> dict | None:
    from app.models_mgmt import local_llm

    item = local_llm.find(model)
    return item if item is not None and str(item.get("role") or "llm") == role else None


def local_state(model: str, role: str) -> tuple[bool, int] | None:
    """この機械でその役のモデルが使えるか: (読み込み済みか, 空き枠)。使えなければ None。"""
    from app.workflows import cpu_reranker, asr

    if role in ("embedding", "reranker"):
        item = _instance(model, role)
        if item is not None:
            from app.models_mgmt import parallel_slots

            busy = nodes._local_busy([item])  # noqa: SLF001
            return bool(item.get("loaded")), max(0, parallel_slots.slots_of(item) - busy)
        if role == "reranker" and model in cpu_reranker.MODELS and cpu_reranker.ready(model):
            return cpu_reranker.running(model), 1
        return None
    if role == "asr":
        return (True, 1) if model == ASR_MODEL and asr.is_ready() else None
    if role == "tts":
        from app.speech import supertonic

        return (True, 1) if model == TTS_MODEL and supertonic.ready() else None
    return None


def local_models() -> list[dict]:
    """/v1/models?kind=infer の中身（他の機械のゲートウェイが、使えるモデルを知るため）。"""
    from app.models_mgmt import local_llm
    from app.workflows import cpu_reranker

    out: list[dict] = []
    for item in local_llm.list_instances():
        role = str(item.get("role") or "llm")
        if role in ("embedding", "reranker") and item.get("model_path"):
            alias = str(item["alias"])
            out.append({"id": alias, "object": "model", "role": role, "dim": known_dim(alias) if role == "embedding" else 0})
    for model_id in cpu_reranker.MODELS:
        if cpu_reranker.ready(model_id):
            out.append({"id": model_id, "object": "model", "role": "reranker", "dim": 0})
    for model, role in ((ASR_MODEL, "asr"), (TTS_MODEL, "tts")):
        if local_state(model, role) is not None:
            out.append({"id": model, "object": "model", "role": role, "dim": 0})
    return out


def _default_local(role: str) -> str:
    from app.models_mgmt import llama
    from app.workflows import cpu_reranker

    if role == "asr":
        return ASR_MODEL
    if role == "tts":
        return TTS_MODEL
    inst = llama.find_role_instance(role)
    if role == "reranker":
        choice = cpu_reranker.choose(False)
        if choice in cpu_reranker.MODELS:
            return choice
    return str(inst["alias"]) if inst else ""


def resolve_model(role: str, model: str, *, hand_only: bool = False) -> str:
    """要求のモデル名 → 実在のモデル名。この機械・ノードのどちらにも無い名前（OpenAI の whisper-1・tts-1 や auto）は既定へ。"""
    model = str(model or "")
    if role in ("asr", "tts"):
        return ASR_MODEL if role == "asr" else TTS_MODEL
    if model and (local_state(model, role) is not None or nodes.nodes_serving_role(model, role)):
        return model
    default = _default_local(role)
    if default:
        return default
    found = nodes.first_serving_role(role, hand_only=hand_only)
    if found:
        return found[0]
    raise HTTPException(status_code=404, detail=f"{ {'embedding': '埋め込み', 'reranker': 'reranker', 'asr': '音声認識', 'tts': '音声合成'}[role] }のモデルが登録されていません")


# ---- 振り分け ----
def request_class(request: Request) -> tuple[bool, str]:
    from app.models_mgmt import gateway, runpod_auto

    confidential = gateway.is_confidential_request(request)
    data_class = runpod_auto.class_of(request.headers)
    return confidential or runpod_auto.is_protected(data_class), data_class


async def _plan(request: Request | None, model: str, role: str, *, confidential: bool, data_class: str = "",
                expect_dim: int = 0, text: str = "") -> list[node_router.Candidate] | None:
    if node_router.is_relayed(request):
        return None             # 別の機械から回ってきた依頼は、この機械だけで動かす（さらに回すと往復し続ける）
    intent = node_router.intent_of(request) if request is not None else "chat"
    from app.models_mgmt import usage_placement

    usage = usage_placement.usage_of_headers(request.headers) if request is not None else ""
    node_router.mark_background(request, usage)
    plan = await asyncio.to_thread(lambda: node_router.plan_sync(model, intent, confidential, data_class, role=role, expect_dim=expect_dim, usage=usage))
    if plan is not None and request is not None and text:
        plan = await node_router.guard_external(request, {"model": model, "messages": [{"role": "user", "content": text}]}, plan)
    return plan


def _texts(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, list) and value and all(isinstance(v, str) for v in value):
        return list(value)
    raise HTTPException(status_code=422, detail="input は文字列か文字列の配列にしてください")


def _json_of(result: node_router.RawResult) -> Any:
    try:
        return json.loads(result.content)
    except ValueError:
        return None


def _vectors(body: Any) -> list[list[float]] | None:
    if not isinstance(body, dict) or not isinstance(body.get("data"), list):
        return None
    try:
        return [list(item["embedding"]) for item in body["data"]]
    except (KeyError, TypeError):
        return None


def _embed_check(expect_dim: int, count: int):
    def check(result: node_router.RawResult) -> bool:
        vectors = _vectors(_json_of(result))
        if vectors is None or len(vectors) != count or not vectors[0]:
            return False
        return not expect_dim or all(len(v) == expect_dim for v in vectors)
    return check


# ---- 内部の呼び出し側（この機械で使えないときだけ別の機械へ） ----
async def remote_embed(texts: list[str], model: str, *, expect_dim: int = 0) -> list[list[float]] | None:
    """この機械に無い埋め込みモデルを、手元のノードで。振る先が無ければ None（呼び出し側が従来の道へ）。"""
    expect = expect_dim or known_dim(model)
    plan = await _plan(None, model, "embedding", confidential=True, expect_dim=expect)
    if plan is None:
        return None
    result = await node_router.dispatch_raw(model, plan, "/embeddings", confidential=True,
                                            json_body={"model": model, "input": texts}, check=_embed_check(expect, len(texts)))
    vectors = _vectors(_json_of(result)) if result is not None else None
    if vectors:
        learn_dim(model, len(vectors[0]))
    return vectors


async def remote_rerank(query: str, documents: list[str], *, model: str = "") -> list[float] | None:
    """資料の順の点数。手元のノードの reranker。無ければ None。"""
    model = model or (nodes.first_serving_role("reranker", hand_only=True) or ("", None))[0]
    if not model:
        return None
    plan = await _plan(None, model, "reranker", confidential=True)
    if plan is None:
        return None
    result = await node_router.dispatch_raw(model, plan, "/rerank", confidential=True,
                                            json_body={"model": model, "query": query, "documents": documents, "top_n": len(documents)})
    body = _json_of(result) if result is not None else None
    if not isinstance(body, dict) or not isinstance(body.get("results"), list):
        return None
    scores = [0.0] * len(documents)
    for item in body["results"]:
        index = int(item.get("index", -1))
        if 0 <= index < len(documents):
            scores[index] = float(item.get("relevance_score", 0.0))
    return scores


async def remote_transcribe(audio: bytes, filename: str = "audio.wav", content_type: str = "audio/wav") -> dict | None:
    plan = await _plan(None, ASR_MODEL, "asr", confidential=True)
    if plan is None:
        return None
    result = await node_router.dispatch_raw(ASR_MODEL, plan, "/audio/transcriptions", confidential=True,
                                            data={"model": ASR_MODEL}, files={"file": (filename, audio, content_type)})
    body = _json_of(result) if result is not None else None
    return body if isinstance(body, dict) and "text" in body else None


async def remote_speech(text: str, *, voice: str | None = None, speed: float | None = None, lang: str = "", steps: int | None = None) -> bytes | None:
    """WAV のバイト。手元のノードの Supertonic。無ければ None。"""
    plan = await _plan(None, TTS_MODEL, "tts", confidential=True)
    if plan is None:
        return None
    payload = {"model": TTS_MODEL, "input": text, "response_format": "wav"}
    for key, value in (("voice", voice), ("speed", speed), ("lang", lang), ("steps", steps)):
        if value:
            payload[key] = value
    result = await node_router.dispatch_raw(TTS_MODEL, plan, "/audio/speech", confidential=True, json_body=payload)
    if result is None or result.status >= 400:
        return None
    return result.content


# ---- HTTP の口 ----
def _raw_response(result: node_router.RawResult) -> Response:
    return Response(content=result.content, status_code=result.status, media_type=result.media_type)


async def _json_body(request: Request) -> dict:
    try:
        payload = await request.json()
    except ValueError:
        raise HTTPException(status_code=400, detail="JSONボディが不正です") from None
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="JSONボディが不正です")
    return payload


async def _admitted_post(request: Request, alias: str, path: str, payload: dict) -> Any:
    """この機械の llama-server の補助モデル（埋め込み・reranker）へ、載せ替えの調停・GPU の借り受け・起動の確認を通して送る。"""
    import httpx

    from app.http_tls import shared_ssl_context
    from app.models_mgmt import llm_admission

    instance = _instance(alias, "embedding") or _instance(alias, "reranker")
    if instance is None or not int(instance.get("port") or 0):
        raise HTTPException(status_code=404, detail=f"モデル {alias} はこの機械にありません")
    admission = await llm_admission.admit(alias, request, loaded=bool(instance.get("loaded")))
    try:
        async with httpx.AsyncClient(verify=shared_ssl_context(), timeout=None) as client:
            response = await client.post(f"http://127.0.0.1:{int(instance['port'])}/v1{path}", json=payload)
    finally:
        await admission.release()
    return response


async def http_embeddings(request: Request):
    payload = await _json_body(request)
    texts = _texts(payload.get("input"))
    if len(texts) > MAX_INPUTS or not all(t.strip() for t in texts):
        raise HTTPException(status_code=422, detail=f"input は空でない文字列 1〜{MAX_INPUTS} 件にしてください")
    confidential, data_class = request_class(request)
    model = resolve_model("embedding", str(payload.get("model") or ""), hand_only=confidential)
    expect = known_dim(model)
    plan = await _plan(request, model, "embedding", confidential=confidential, data_class=data_class,
                       expect_dim=expect, text="\n".join(texts))
    if plan is not None:
        result = await node_router.dispatch_raw(model, plan, "/embeddings", confidential=confidential,
                                                json_body={**payload, "model": model}, check=_embed_check(expect, len(texts)))
        if result is not None:
            vectors = _vectors(_json_of(result))
            if vectors:
                learn_dim(model, len(vectors[0]))
            return _raw_response(result)
    response = await _admitted_post(request, model, "/embeddings", {**payload, "model": model})
    body = _json_of(node_router.RawResult(response.status_code, response.content, ""))
    vectors = _vectors(body)
    if response.status_code < 400 and vectors:
        learn_dim(model, len(vectors[0]))
    if body is None:
        raise HTTPException(status_code=502, detail="埋め込みの応答が JSON ではありません")
    return JSONResponse(status_code=response.status_code, content=body)


def _documents(value: Any) -> list[str]:
    if not isinstance(value, list) or not value or len(value) > MAX_DOCUMENTS:
        raise HTTPException(status_code=422, detail=f"documents は 1〜{MAX_DOCUMENTS} 件の配列にしてください")
    out = []
    for item in value:
        text = item.get("text") if isinstance(item, dict) else item
        if not isinstance(text, str):
            raise HTTPException(status_code=422, detail="documents は文字列か {text} の配列にしてください")
        out.append(text)
    return out


def rerank_body(model: str, order: list[tuple[int, float]], documents: list[str], top_n: int | None, return_documents: bool) -> dict:
    order = sorted(order, key=lambda kv: -kv[1])[: top_n if top_n else len(order)]
    results = []
    for index, score in order:
        row: dict[str, Any] = {"index": index, "relevance_score": round(float(score), 6)}
        if return_documents:
            row["document"] = {"text": documents[index]}
        results.append(row)
    return {"object": "list", "model": model, "results": results, "usage": {"total_tokens": 0}}


async def http_rerank(request: Request):
    from app.workflows import cpu_reranker

    payload = await _json_body(request)
    query = payload.get("query")
    if not isinstance(query, str) or not query.strip():
        raise HTTPException(status_code=422, detail="query が要ります")
    documents = _documents(payload.get("documents"))
    top_n = payload.get("top_n")
    top_n = int(top_n) if isinstance(top_n, int) and not isinstance(top_n, bool) and top_n > 0 else None
    want_docs = bool(payload.get("return_documents"))
    confidential, data_class = request_class(request)
    model = resolve_model("reranker", str(payload.get("model") or ""), hand_only=confidential)
    plan = await _plan(request, model, "reranker", confidential=confidential, data_class=data_class,
                       text=query + "\n" + "\n".join(documents))
    if plan is not None:
        result = await node_router.dispatch_raw(model, plan, "/rerank", confidential=confidential,
                                                json_body={**payload, "model": model})
        if result is not None:
            return _raw_response(result)
    if model in cpu_reranker.MODELS:
        # GPU の ruri などの worker（起動・VRAM の取り合いは cpu_reranker の中）。会話の速さより精度（Knowledge と同じ設定）
        pool_factor, max_tokens = cpu_reranker.limits(model, False)
        try:
            scores = await cpu_reranker.score(query, documents, model_id=model, max_tokens=max_tokens)
        except (cpu_reranker.CpuRerankerError, ValueError) as exc:
            raise HTTPException(status_code=503, detail=f"reranker が使えません: {exc}"[:300], headers={"Retry-After": "5"}) from exc
        return JSONResponse(rerank_body(model, list(enumerate(scores)), documents, top_n, want_docs))
    upstream_payload = {"model": model, "query": query, "documents": documents, "top_n": top_n or len(documents)}
    response = await _admitted_post(request, model, "/rerank", upstream_payload)
    body = _json_of(node_router.RawResult(response.status_code, response.content, ""))
    if body is None:
        raise HTTPException(status_code=502, detail="rerank の応答が JSON ではありません")
    if response.status_code >= 400 or not isinstance(body.get("results"), list):
        return JSONResponse(status_code=response.status_code, content=body)
    order = [(int(r["index"]), float(r.get("relevance_score", 0.0))) for r in body["results"] if "index" in r]
    return JSONResponse(rerank_body(model, order, documents, top_n, want_docs))


async def http_transcriptions(request: Request):
    from starlette.datastructures import Headers, UploadFile

    from app.workflows import asr

    try:
        form = await request.form()
    except Exception:  # noqa: BLE001 - multipart でない
        raise HTTPException(status_code=422, detail="multipart/form-data で file を送ってください") from None
    upload = form.get("file")
    if upload is None or not hasattr(upload, "read"):
        raise HTTPException(status_code=422, detail="file が要ります")
    data = await upload.read(MAX_AUDIO_BYTES + 1)
    if len(data) > MAX_AUDIO_BYTES:
        raise HTTPException(status_code=413, detail="音声は25MiB以内にしてください")
    if not data:
        raise HTTPException(status_code=422, detail="音声データが空です")
    # 音声は中身を照合できない。外へ出すと秘密が漏れうるので、手元のノードだけに振る（守る資料と同じ）
    plan = await _plan(request, ASR_MODEL, "asr", confidential=True)
    name = getattr(upload, "filename", "") or "audio"
    ctype = getattr(upload, "content_type", "") or "application/octet-stream"
    if plan is not None:
        form_data = {k: str(v) for k, v in form.items() if k in ("model", "language", "prompt") and isinstance(v, str)}
        form_data["model"] = ASR_MODEL
        result = await node_router.dispatch_raw(ASR_MODEL, plan, "/audio/transcriptions", confidential=True,
                                                data=form_data, files={"file": (name, data, ctype)})
        if result is not None:
            return _raw_response(result)
    if not asr.is_ready():
        raise HTTPException(status_code=409, detail="音声認識が未導入です")
    local = UploadFile(file=io.BytesIO(data), filename=name, headers=Headers({"content-type": ctype}))
    reply = await asr.transcribe_local(local)
    return JSONResponse({"text": reply["text"], "language": reply.get("language", ""), "model": reply.get("model", "")})


def _is_ja(text: str) -> bool:
    from app.companion import talk

    return bool(talk._JA.search(text))  # noqa: SLF001


async def _convert(wav: bytes, fmt: str) -> bytes:
    codec = _FORMATS[fmt][1]
    if codec is None:
        return wav
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise HTTPException(status_code=503, detail="音声変換に必要な ffmpeg がありません")
    args = [ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-i", "pipe:0"]
    args += ["-ar", "24000", "-ac", "1"] if fmt == "pcm" else []
    process = await asyncio.create_subprocess_exec(*args, "-f", codec, "pipe:1", stdin=asyncio.subprocess.PIPE,
                                                   stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    try:
        out, _ = await asyncio.wait_for(process.communicate(wav), timeout=30)
    except TimeoutError:
        process.kill()
        await process.wait()
        raise HTTPException(status_code=504, detail="音声変換が時間内に終わりませんでした") from None
    if process.returncode != 0 or not out:
        raise HTTPException(status_code=502, detail="音声変換に失敗しました")
    return out


async def http_speech(request: Request):
    from app.speech import settings, supertonic

    payload = await _json_body(request)
    text = payload.get("input")
    if not isinstance(text, str) or not text.strip():
        raise HTTPException(status_code=422, detail="input が要ります")
    if len(text) > supertonic.MAX_TEXT_CHARS:
        raise HTTPException(status_code=422, detail=f"input は {supertonic.MAX_TEXT_CHARS} 文字以内にしてください")
    fmt = str(payload.get("response_format") or "mp3").lower()
    if fmt not in _FORMATS:
        raise HTTPException(status_code=422, detail=f"response_format は {', '.join(_FORMATS)} のどれかです")
    confidential, data_class = request_class(request)
    plan = await _plan(request, TTS_MODEL, "tts", confidential=confidential, data_class=data_class, text=text)
    if plan is not None:
        result = await node_router.dispatch_raw(TTS_MODEL, plan, "/audio/speech", confidential=confidential,
                                                json_body={**payload, "model": TTS_MODEL, "response_format": fmt})
        if result is not None:
            return _raw_response(result)
    if not supertonic.ready():
        raise HTTPException(status_code=409, detail="音声合成が未導入です")
    chosen = settings.load()
    voice = payload.get("voice")
    voice = voice if voice in settings.TTS_VOICES else str(chosen["tts_voice"])       # OpenAI の alloy などは既定の声へ
    speed = payload.get("speed")
    speed = float(speed) if isinstance(speed, (int, float)) and not isinstance(speed, bool) else float(chosen["tts_speed"])
    speed = min(max(speed, settings.SPEED_RANGE[0]), settings.SPEED_RANGE[1])
    lang = str(payload.get("lang") or chosen["tts_language"])
    if lang == "auto":
        lang = "ja" if _is_ja(text) else "en"
    steps = payload.get("steps")
    steps = steps if isinstance(steps, int) and not isinstance(steps, bool) and 1 <= steps <= 32 else int(chosen["tts_steps"])
    try:
        wav = await supertonic.synthesize(text, voice=voice, lang=lang, speed=speed, steps=steps)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except supertonic.SupertonicError as exc:
        raise HTTPException(status_code=502, detail="音声合成に失敗しました") from exc
    return Response(content=await _convert(wav, fmt), media_type=_FORMATS[fmt][0], headers={"Cache-Control": "no-store"})
