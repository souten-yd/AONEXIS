"""コンパニオン機器の API。

- 画面側（Cookie のセッション。CSRF あり）: `POST /companion/pairing-codes`（6 桁の番号を出す）・`GET /companion/devices`・
  `DELETE /companion/devices/{id}`（取り消し）・`GET /companion/models`・`PUT /companion/devices/{id}/model`（機器の使う LLM）・
  `GET /companion/voices`・`PUT /companion/devices/{id}/voice`（機器の読み上げの声と速さ。試聴は既存の POST /speech/tts）。
- 機器側（`Authorization: Bearer cdk_…`。Cookie は見ない。CSRF の対象外）: `/companion/device/*`
  - `POST /pair`（番号 → 鍵。鍵は認証なし・番号が証明）
  - `POST /talk`（録音 → 文字 → 返事 → 読み上げの区切りの数）・`POST /ask`（文字で聞く）
  - `GET /turns/{turn}/speech/{n}`（読み上げの区切り。生 PCM s16le・24 kHz）
  - `GET /status`（時計の画面に出す小さな要約）・`GET /history`
  - `GET /models`（選べる LLM と今の選択）・`PUT /model`（この機器だけの LLM。一覧にあるものだけ・空で既定）
  - `GET /voices`（選べる声・速さの範囲と今の選択）・`PUT /voice`（この機器だけの声・速さ）・`POST /voice/sample`（試しの文を PCM で）
"""
from __future__ import annotations

import asyncio
import json
import time

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import FileResponse, Response, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.audit import service as audit
from app.companion import appdata, apps, diag, elf_assets, firmware, kgmap, llm, news, saves, service, talk, usb, voice
from app.database import SessionLocal, get_db
from app.models import CompanionDevice, User
from app.security.deps import require_permission
from app.security.rate_limit import api_rate_limiter

router = APIRouter(prefix="/companion", tags=["companion"])

TALKS_PER_MINUTE = 12
MIN_TEXT_CHARS = 1
MAX_ASK_CHARS = 500


# ---------------------------------------------------------------- 画面側（持ち主）


@router.post("/pairing-codes", status_code=201)
def create_pairing_code(request: Request, user: User = Depends(require_permission("workflows.run")),
                        db: Session = Depends(get_db)):
    return service.issue_code(db, user, request)


@router.get("/devices")
def list_devices(include_revoked: bool = False, user: User = Depends(require_permission("workflows.run")),
                 db: Session = Depends(get_db)):
    # 取り消した機器は既定で出さない（USB 登録を何度か試すと取り消し済みの行が並ぶ・2026-12-06 利用者「消したい」）。
    # 行は監査のために残す。include_revoked=true で全部
    query = select(CompanionDevice).where(CompanionDevice.user_id == user.id)
    if not include_revoked:
        query = query.where(CompanionDevice.revoked_at.is_(None))
    rows = db.execute(query.order_by(CompanionDevice.created_at.desc())).scalars().all()
    return {"devices": [service.device_out(d) for d in rows]}


@router.delete("/devices/{device_id}", status_code=204)
def revoke_device(device_id: str, request: Request, user: User = Depends(require_permission("workflows.run")),
                  db: Session = Depends(get_db)):
    service.revoke(db, user, device_id, request)
    return Response(status_code=204)


class UsbWifiBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ssid: str = Field(min_length=1, max_length=32)
    password: str | None = Field(default=None, max_length=63)   # None = 今のまま
    url: str = Field(min_length=8, max_length=200, pattern=r"^https?://")
    # 予備の接続先（任意）。ssid2 が None = 予備は触らない・空 = 予備を消す。password2 が None = 今のまま
    ssid2: str | None = Field(default=None, max_length=32)
    password2: str | None = Field(default=None, max_length=63)


class UsbProvisionBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    port: str = Field(pattern=r"^/dev/ttyACM\d{1,3}$")
    # 空（None・空白だけ）なら機種から自動で付ける。古い画面が "StopWatch" を送ってきたらそれを使う
    name: str | None = Field(default=None, max_length=32)


@router.get("/usb")
async def usb_status(request: Request, user: User = Depends(require_permission("settings.manage"))):
    """USB でつながった M5 の機器と、預かった Wi-Fi（パスワードは返さない）。住所の候補はこの画面を開いた住所。"""
    ports = await asyncio.to_thread(usb.list_ports)
    known = usb.known_devices()
    out = []
    with SessionLocal() as db:
        for p in ports:
            row = p.out()
            device = db.get(CompanionDevice, known[p.serial]) if p.serial in known else None
            # 登録済み = この名乗りで USB 登録し、その鍵が今も使える（取り消し・別の持ち主は出さない）
            if device is not None and device.user_id == user.id and device.revoked_at is None:
                row["device"] = service.device_out(device)
            out.append(row)
    return {"ports": out, "wifi": usb.load_wifi(),
            "url_hint": f"{request.url.scheme}://{request.url.netloc}"}


@router.put("/usb/wifi")
def usb_save_wifi(body: UsbWifiBody, request: Request, user: User = Depends(require_permission("settings.manage")),
                  db: Session = Depends(get_db)):
    out = usb.save_wifi(body.ssid, body.password, body.url, body.ssid2, body.password2)
    audit.record(db, "companion.usb.wifi", user=user, resource_type="companion", request=request,
                 metadata={"ssid": body.ssid, "url": body.url, "password_changed": body.password is not None,
                           "ssid2": body.ssid2, "password2_changed": body.password2 is not None})
    return out


async def _taken_names(db: Session, user: User, port: str) -> list[str]:
    """自動で名前を付けるために、使える機器（取り消し済み・期限切れを除く）の名前を集める（スレッドへ入る前に）。
    同じ USB の名乗りで前に登録した機器は、登録し直しで取り消されるので数えない。"""
    ports = await asyncio.to_thread(usb.list_ports)
    serial = next((p.serial for p in ports if p.path == port), "")
    previous = usb.known_devices().get(serial) if serial else None
    return service.active_names(db, user, exclude_id=previous)


@router.post("/usb/provision")
async def usb_provision(body: UsbProvisionBody, request: Request,
                        user: User = Depends(require_permission("settings.manage")), db: Session = Depends(get_db)):
    """USB の機器へ Wi-Fi・住所・新しい鍵を書き込む。書けなかったら作った鍵は取り消す。"""
    given = (body.name or "").strip() or None
    taken = await _taken_names(db, user, body.port) if given is None else []
    key, device = service.register_direct(db, user, given or "M5", "", request)
    try:
        result = await asyncio.to_thread(usb.provision, body.port, given, key, taken)
    except Exception:
        service.revoke(db, user, device.id, request)
        raise
    if result.get("name") and result["name"] != device.name:
        device.name = result["name"][:64]   # 機器へ送った名前に合わせる
        db.commit()
    # 同じ機器を登録し直したら、前の鍵（機器にはもう無い）を取り消す。一覧に使えない行が残らないように
    old = usb.remember(result.pop("serial", ""), device.id)   # 名乗りは書く前に読んだもの（再起動で口の番号が変わっても同じ）
    if old:
        previous = db.get(CompanionDevice, old)
        if previous is not None and previous.user_id == user.id and previous.revoked_at is None:
            service.revoke(db, user, old, request)
    audit.record(db, "companion.usb.provision", user=user, resource_type="companion", resource_id=device.id, request=request,
                 metadata={"port": body.port, "launcher": result.get("launcher", ""), "ok": bool(result["test"].get("ok")),
                           "replaced": old or ""})
    return {**result, "device": service.device_out(device)}


@router.get("/firmware")
def firmware_info(user: User = Depends(require_permission("workflows.run"))):
    """置いてあるファームウェア（最新の版）。無ければ latest は null。"""
    return {"latest": firmware.info()}


@router.put("/firmware")
async def publish_firmware(request: Request, version: str, kind: str = firmware.KIND, board: str = firmware.BOARD,
                           user: User = Depends(require_permission("settings.manage"))):
    """ビルドしたファームウェア（firmware.bin そのまま）を登録する。管理者だけ。版は 1.2.3 の形。board は機種（既定 stopwatch）。"""
    body = bytearray()
    async for part in request.stream():
        body += part
        if len(body) > firmware.MAX_BYTES:
            raise HTTPException(status_code=413, detail="ファームウェアが大きすぎます")
    meta = await asyncio.to_thread(firmware.publish, version, bytes(body), kind, "", board)
    await asyncio.to_thread(_audit_firmware, user, meta)
    return {"latest": meta}


@router.get("/apps")
def list_apps(user: User = Depends(require_permission("workflows.run"))):
    """時計のアプリの一覧（画面）。取り込める repo は登録簿（data/companion/registry.json）に登録した souten-yd の repo だけ。"""
    return {"apps": apps.listing()}


class RepoBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    url: str = Field(min_length=1, max_length=200)


@router.post("/apps/inspect")
async def inspect_app(body: RepoBody, user: User = Depends(require_permission("settings.manage"))):
    """登録の前の「確かめる」。GitHub の URL（souten-yd の repo だけ）から最新 Release の manifest.json を読み、id・名前・機種・素材を返す。登録簿は変えない。"""
    return await asyncio.to_thread(apps.inspect, body.url)


@router.post("/apps/register", status_code=201)
async def register_app(body: RepoBody, user: User = Depends(require_permission("settings.manage"))):
    """目録に登録する（確かめ直して登録簿へ足し、最初の取り込みも行う）。取り込みに失敗しても登録は残り、import_error に理由を返す。"""
    info = await asyncio.to_thread(apps.register, body.url, user.username)
    await asyncio.to_thread(_audit_app, user, info["id"], "companion.app.register",
                            {"repo": info["repo"], "name": info["name"], "boards": info["boards"], "version": info["version"],
                             **({"elf_boards": info["elf_boards"]} if info.get("elf_boards") else {})})
    out: dict = {"app": info, "imported": False, "import_error": ""}
    try:
        rep: dict = {}
        boards = await asyncio.to_thread(apps.import_latest, info["id"], None, rep)
        out["imported"] = True
        apps.note(info["id"], info["version"])
        await asyncio.to_thread(_audit_app, user, info["id"], "companion.app.import",
                                {"version": info["version"], "boards": {b: m["sha256"] for b, m in boards.items()}, "trigger": "register",
                                 **({"data": rep["data"]} if rep.get("data") else {}),
                                 **({"elf": {b: m["sha256"] for b, m in rep["elf"].items()}} if rep.get("elf") else {})})
    except HTTPException as exc:
        out["import_error"] = str(exc.detail)[:200]
        apps.note(info["id"], error=out["import_error"])
        await asyncio.to_thread(_audit_app, user, info["id"], "companion.app.import_failed", {"reason": out["import_error"], "trigger": "register"})
    return out


@router.delete("/apps/{app_id}")
async def unregister_app(app_id: str, purge: bool = False, user: User = Depends(require_permission("settings.manage"))):
    """目録から外す（管理者）。purge=true なら置き場の bin・素材も消す（既定は残す）。"""
    out = await asyncio.to_thread(apps.unregister, app_id, purge)
    await asyncio.to_thread(_audit_app, user, app_id, "companion.app.unregister", {"purge": purge, "removed": out["purged"]})
    return out


@router.post("/apps/check")
async def check_apps(user: User = Depends(require_permission("settings.manage"))):
    """登録済みの全アプリの最新 Release を今すぐ確かめ、版が違えば取り込む（管理者）。"""
    results = await asyncio.to_thread(apps.check_all, _audit_auto_by(user))
    return {"results": results, "apps": apps.listing()}


def _audit_auto_by(user: User):
    def run(app_id: str, action: str, metadata: dict) -> None:
        _audit_app(user, app_id, action, metadata)
    return run


@router.post("/apps/{app_id}/import")
async def import_app(app_id: str, user: User = Depends(require_permission("settings.manage")),
                     replace_data: bool = False):
    """GitHub の最新 Release から機種ごとの bin を取り込む。管理者が押したときだけ。sha256 が全部一致したときだけ登録する。
    latest は StopWatch 用（無ければ最初の機種）・boards は機種ごと。"""
    try:
        rep: dict = {}
        boards = await asyncio.to_thread(apps.import_latest, app_id, None, rep, replace_data=replace_data)
    except HTTPException as exc:
        await asyncio.to_thread(_audit_app, user, app_id, "companion.app.import_failed", {"reason": str(exc.detail)[:200]})
        raise
    elves = rep.get("elf", {})
    meta = boards.get(firmware.BOARD) or next(iter(boards.values()), None)
    if not meta:
        meta = elves.get(firmware.BOARD) or next(iter(elves.values()))
    await asyncio.to_thread(_audit_app, user, app_id, "companion.app.import",
                            {"version": meta["version"], "sha256": meta["sha256"],
                             **({"replace_data": True} if replace_data else {}),
                             "boards": {b: m["sha256"] for b, m in boards.items()},
                             **({"data": rep["data"]} if rep.get("data") else {}),
                             **({"elf": {b: m["sha256"] for b, m in elves.items()}} if elves else {})})
    return {"latest": meta, "boards": boards, **({"elf_boards": elves} if elves else {})}


def _audit_app(user: User, app_id: str, action: str, metadata: dict) -> None:
    with SessionLocal() as db:
        audit.record(db, action, username=user.username, resource_type="companion", resource_id=app_id, metadata=metadata)


def _audit_firmware(user: User, meta: dict) -> None:
    with SessionLocal() as db:
        audit.record(db, "companion.firmware.publish", username=user.username, resource_type="companion",
                     resource_id=meta["kind"], metadata={"board": meta.get("board", firmware.BOARD), "version": meta["version"], "size": meta["size"], "sha256": meta["sha256"]})


def _known_device(db: Session, device_id: str) -> CompanionDevice:
    device = db.get(CompanionDevice, device_id)
    if device is None:
        raise HTTPException(status_code=404, detail="機器が見つかりません")
    return device


class ModelBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    model: str = Field(default="", max_length=200)


@router.get("/models")
async def list_models(user: User = Depends(require_permission("workflows.run"))):
    """機器が使える LLM の一覧（画面の機器の行の選択。機器の GET /device/models と同じ部品 companion/llm.choices）。"""
    return {"models": await llm.choices()}


@router.put("/devices/{device_id}/model")
async def set_device_model(device_id: str, body: ModelBody, request: Request,
                           user: User = Depends(require_permission("workflows.run")), db: Session = Depends(get_db)):
    """画面からその機器の使う LLM を決める（持ち主だけ。空で既定へ戻す）。機器の PUT /device/model と同じ検証・監査。"""
    device = db.get(CompanionDevice, device_id)
    if device is None or device.user_id != user.id:
        raise HTTPException(status_code=404, detail="機器が見つかりません")
    chosen = await llm.validate(body.model)
    before = device.model
    device.model = chosen
    db.commit()
    audit.record(db, "companion.model.set", user=user, resource_type="companion", resource_id=device.id, request=request,
                 metadata={"from": before, "to": chosen, "by": "screen"})
    return {"device": service.device_out(device)}


class VoiceBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    voice: str | None = Field(default=None, max_length=16)       # None＝変えない・空＝既定
    speed: float | None = Field(default=None, ge=0, le=10)       # None＝変えない・0＝既定（範囲は voice.validate が見る）


@router.get("/voices")
async def list_voices(user: User = Depends(require_permission("workflows.run"))):
    """機器が選べる読み上げの声と速さの範囲（画面の機器の行の選択。機器の GET /device/voices と同じ部品 companion/voice）。"""
    return {"voices": voice.voices(), "speed": voice.speed_info()}


@router.put("/devices/{device_id}/voice")
async def set_device_voice(device_id: str, body: VoiceBody, request: Request,
                           user: User = Depends(require_permission("workflows.run")), db: Session = Depends(get_db)):
    """画面からその機器の読み上げの声・速さを決める（持ち主だけ）。機器の PUT /device/voice と同じ検証・監査。"""
    device = db.get(CompanionDevice, device_id)
    if device is None or device.user_id != user.id:
        raise HTTPException(status_code=404, detail="機器が見つかりません")
    chosen, rate = voice.validate(body.voice, body.speed)
    before = {"voice": device.voice, "speed": device.speech_rate}
    if chosen is not None:
        device.voice = chosen
    if rate is not None:
        device.speech_rate = float(rate)
    db.commit()
    audit.record(db, "companion.voice.set", user=user, resource_type="companion", resource_id=device.id, request=request,
                 metadata={"from": before, "to": {"voice": device.voice, "speed": device.speech_rate}, "by": "screen"})
    return {"device": service.device_out(device)}


@router.get("/devices/{device_id}/diag")
def device_diag(device_id: str, limit: int = 10, user: User = Depends(require_permission("settings.manage")),
                db: Session = Depends(get_db)):
    """機器の診断（管理者）。読む関数は diag.read_device 1 つで、司令塔も同じ関数で読む。"""
    device = _known_device(db, device_id)
    return {"device": service.device_out(device)} | diag.read_device(device.id, limit)


@router.post("/devices/{device_id}/screenshot", status_code=202)
def request_screenshot(device_id: str, request: Request, user: User = Depends(require_permission("settings.manage")),
                       db: Session = Depends(get_db)):
    """画面を撮る頼み。機器が次に起きたとき縮小した PNG を送る（追加の起床はしない）。"""
    device = _known_device(db, device_id)
    diag.request_shot(device.id)
    audit.record(db, "companion.screenshot.request", user=user, resource_type="companion", resource_id=device.id, request=request)
    return {"requested": True}


@router.get("/devices/{device_id}/screenshot")
def get_screenshot(device_id: str, user: User = Depends(require_permission("settings.manage")), db: Session = Depends(get_db)):
    device = _known_device(db, device_id)
    path = diag.shot_path(device.id)
    if not path.is_file():
        raise HTTPException(status_code=404, detail="画面の写しはまだありません")
    return FileResponse(path, media_type="image/png", headers={"Cache-Control": "no-store"})


@router.post("/devices/{device_id}/update", status_code=202)
def request_update(device_id: str, request: Request, user: User = Depends(require_permission("workflows.run")),
                   db: Session = Depends(get_db)):
    """画面の「更新する」。機器が次に状態を取りに来たとき、電池・充電の条件を問わず更新する（条件の確認は最低限の電池だけ）。"""
    device = db.get(CompanionDevice, device_id)
    if device is None or device.user_id != user.id:
        raise HTTPException(status_code=404, detail="機器が見つかりません")
    latest = firmware.info()
    if latest is None:
        raise HTTPException(status_code=409, detail="配るファームウェアがまだ登録されていません")
    if not firmware.is_newer(latest["version"], device.firmware):
        raise HTTPException(status_code=409, detail="この機器はすでに最新の版です")
    device.update_requested_at = service._now()
    db.commit()
    audit.record(db, "companion.firmware.request", user=user, resource_type="companion", resource_id=device.id, request=request,
                 metadata={"from": device.firmware, "to": latest["version"]})
    return {"requested": True, "to": latest["version"]}


# ---------------------------------------------------------------- 機器側


class PairBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    code: str = Field(pattern=r"^\d{6}$")
    name: str = Field(default="StopWatch", max_length=64)
    firmware: str = Field(default="", max_length=32)


@router.post("/device/pair", status_code=201)
def device_pair(body: PairBody, request: Request, db: Session = Depends(get_db)):
    ok, wait = api_rate_limiter.check("companion-pair", request.client.host if request.client else "-", 20)
    if not ok:
        raise HTTPException(status_code=429, detail="組み付けの要求が多すぎます", headers={"Retry-After": str(wait)})
    return service.pair(db, body.code, body.name, body.firmware, request)


def _limit(ctx: service.DeviceContext) -> None:
    ok, wait = api_rate_limiter.check("companion-talk", ctx.device.id, TALKS_PER_MINUTE)
    if not ok:
        raise HTTPException(status_code=429, detail="話しかけが多すぎます。少し待ってください", headers={"Retry-After": str(wait)})


def _audit_talk(ctx: service.DeviceContext, kind: str, chars: int, result: str = "success") -> None:
    """機器ごとの監査。話した内容は入れない（会話に残る）。長さだけ。"""
    with SessionLocal() as db:
        audit.record(db, "companion.talk", username="(device)", resource_type="companion", resource_id=ctx.device.id,
                     result=result, metadata={"kind": kind, "chars": chars, "owner": ctx.user.id})


@router.post("/device/talk")
async def device_talk(request: Request, ctx: service.DeviceContext = Depends(service.current_device)):
    """録音（audio/wav か application/octet-stream の生 PCM s16le 16 kHz mono）を送る。"""
    _limit(ctx)
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > talk.MAX_PCM_BYTES + 4096:
        raise HTTPException(status_code=413, detail="録音は 30 秒までです")
    body = bytearray()
    async for part in request.stream():
        body += part
        if len(body) > talk.MAX_PCM_BYTES + 4096:
            raise HTTPException(status_code=413, detail="録音は 30 秒までです")
    wav = talk.to_wav(bytes(body), request.headers.get("content-type", ""))
    heard = await talk.transcribe(wav)
    said = str(heard.get("text", "")).strip()
    if not said:
        raise HTTPException(status_code=422, detail="音声を認識できませんでした")
    result = await talk.turn(ctx.device.id, ctx.user.id, ctx.device.name, said)
    await asyncio.to_thread(_audit_talk, ctx, "voice", len(said))
    return result | {"language": heard.get("language", "")}


class AskBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = Field(min_length=MIN_TEXT_CHARS, max_length=MAX_ASK_CHARS)


@router.post("/device/ask")
async def device_ask(body: AskBody, ctx: service.DeviceContext = Depends(service.current_device)):
    """文字で聞く（録音の無い試験・文字入力の将来用）。"""
    _limit(ctx)
    result = await talk.turn(ctx.device.id, ctx.user.id, ctx.device.name, body.text.strip())
    await asyncio.to_thread(_audit_talk, ctx, "text", len(body.text))
    return result


class ApproveBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(min_length=1, max_length=128)
    decision: str = Field(pattern="^(yes|no)$")


@router.post("/device/approve")
async def device_approve(body: ApproveBody, ctx: service.DeviceContext = Depends(service.current_device)):
    """機器のボタンで承認を返す（はい／いいえ）。承認待ちの `approval.id` を添える。許可は「今回だけ」で、「常に」は機器からは選べない。"""
    _limit(ctx)
    result = await talk.approve(ctx.device.id, ctx.user.id, ctx.device.name, body.id, body.decision)
    await asyncio.to_thread(_audit_talk, ctx, f"approve_{body.decision}", 0)
    return result


@router.post("/device/result")
async def device_result(ctx: service.DeviceContext = Depends(service.current_device)):
    """裏で終わった結果（status の unread.ready）を取り出す。短い読み上げの返事と区切りを返し、印を消す。全文はアシスタントの画面。"""
    _limit(ctx)
    return await talk.take_result(ctx.device.id)


@router.get("/device/turns/{turn_id}/speech/{index}")
async def device_speech(turn_id: str, index: int, ctx: service.DeviceContext = Depends(service.current_device)):
    pcm = await talk.speech_chunk(ctx.device.id, turn_id, index)
    return Response(content=pcm, media_type="application/octet-stream",
                    headers={"Cache-Control": "no-store", "X-Chunk-Text": talk.chunk_caption(talk.turn_chunk_text(turn_id, index)), "X-Sample-Rate": str(talk.SPEECH_RATE), "X-Sample-Format": "s16le-mono"})


@router.get("/device/history")
async def device_history(ctx: service.DeviceContext = Depends(service.current_device)):
    return {"messages": await asyncio.to_thread(talk.history, ctx.device.id, ctx.user.id)}


@router.get("/device/models")
async def device_models(ctx: service.DeviceContext = Depends(service.current_device)):
    """機器が選べる LLM の一覧と今の選択。where=local|cloud。既定（id 空）は手元の LLM の自動。"""
    items = await llm.choices()
    chosen = await asyncio.to_thread(llm.current, ctx.device.id)
    return {"models": items, "current": llm.describe(chosen, items)}


@router.put("/device/model")
async def device_set_model(body: ModelBody, ctx: service.DeviceContext = Depends(service.current_device)):
    """機器で使う LLM を決める（この機器だけ。一覧にあるものだけ・空で既定へ戻す）。ControlDeck の設定は変えない。監査を残す。"""
    chosen = await llm.validate(body.model)
    before = await asyncio.to_thread(llm.current, ctx.device.id)
    await asyncio.to_thread(llm.save, ctx.device.id, chosen)

    def record() -> None:
        with SessionLocal() as db:
            audit.record(db, "companion.model.set", username="(device)", resource_type="companion", resource_id=ctx.device.id,
                         metadata={"from": before, "to": chosen, "by": "device", "owner": ctx.user.id})

    await asyncio.to_thread(record)
    return {"current": llm.describe(chosen, await llm.choices())}


def _voice_limit(ctx: service.DeviceContext) -> None:
    ok, wait = api_rate_limiter.check("companion-voice", ctx.device.id, 20)
    if not ok:
        raise HTTPException(status_code=429, detail="試聴が多すぎます。少し待ってください", headers={"Retry-After": str(wait)})


@router.get("/device/voices")
async def device_voices(ctx: service.DeviceContext = Depends(service.current_device)):
    """機器が選べる読み上げの声（id・name・short・gender）・速さの範囲と段（steps）・今の選択。先頭（id 空）は全体の既定の声。"""
    chosen, rate = await asyncio.to_thread(voice.current, ctx.device.id)
    return {"voices": voice.voices(), "speed": voice.speed_info(), "current": voice.describe(chosen, rate)}


@router.put("/device/voice")
async def device_set_voice(body: VoiceBody, ctx: service.DeviceContext = Depends(service.current_device)):
    """機器で使う読み上げの声・速さを決める（この機器だけ。一覧にある声・範囲内の速さだけ・空/0 で既定）。ControlDeck の設定は変えない。監査を残す。"""
    chosen, rate = voice.validate(body.voice, body.speed)
    before = await asyncio.to_thread(voice.current, ctx.device.id)
    await asyncio.to_thread(voice.save, ctx.device.id, chosen, rate)
    after = await asyncio.to_thread(voice.current, ctx.device.id)

    def record() -> None:
        with SessionLocal() as db:
            audit.record(db, "companion.voice.set", username="(device)", resource_type="companion", resource_id=ctx.device.id,
                         metadata={"from": {"voice": before[0], "speed": before[1]}, "to": {"voice": after[0], "speed": after[1]},
                                   "by": "device", "owner": ctx.user.id})

    await asyncio.to_thread(record)
    return {"current": voice.describe(*after)}


@router.post("/device/voice/sample")
async def device_voice_sample(body: VoiceBody, ctx: service.DeviceContext = Depends(service.current_device)):
    """選ぶ前の試聴。声・速さ（保存はしない。省くと今の選択）で短い試しの文を、機器の speech と同じ形（生 PCM s16le・24 kHz）で返す。"""
    _voice_limit(ctx)
    chosen, rate = voice.validate(body.voice, body.speed)
    saved, saved_rate = await asyncio.to_thread(voice.current, ctx.device.id)     # 省いた方は今の選択で鳴らす
    chosen = saved if chosen is None else chosen
    rate = saved_rate if rate is None else rate
    pcm = await talk.synthesize_pcm(voice.SAMPLE_TEXT, None, voice=chosen or None, speed=rate or None)
    return Response(content=pcm, media_type="application/octet-stream",
                    headers={"Cache-Control": "no-store", "X-Sample-Rate": str(talk.SPEECH_RATE), "X-Sample-Format": "s16le-mono"})


@router.get("/device/status")
async def device_status(request: Request, ctx: service.DeviceContext = Depends(service.current_device)):
    """時計の画面に出す小さな要約。ホームの要約（home/summary.build）を再利用し、持ち主の権限で見える分だけ。"""
    from app.home import summary

    body = await summary.build(ctx.user)
    sections = body["sections"]
    attention = sections.get("attention") or {"items": [], "total": 0}
    items = attention.get("items", [])
    jobs = sections.get("jobs") or {}
    messages = await asyncio.to_thread(talk.history, ctx.device.id, ctx.user.id, 1)
    last = next((m["text"] for m in reversed(messages) if m["role"] == "assistant"), "")
    now = time.time()
    offset = -time.timezone if not time.localtime(now).tm_isdst else -time.altzone
    update = await asyncio.to_thread(_firmware_for, ctx, request.headers.get("x-firmware", "").strip()[:32])
    return {
        "firmware": update,
        "shot_requested": await asyncio.to_thread(diag.shot_requested, ctx.device.id),
        "now": int(now), "utc_offset_min": offset // 60, "name": ctx.device.name,
        "attention": {"total": int(attention.get("total", 0)),
                      "top": str(items[0].get("title", ""))[:60] if items else "",
                      "level": str(items[0].get("level", "")) if items else ""},
        "jobs_running": int(jobs.get("running", 0)),
        "busy": bool(body.get("busy")), "last_reply": last[:120],
        "unread": await talk.unread(ctx.device.id),
        "speech": await asyncio.to_thread(talk.tts_ready),
        "model": llm.describe(await asyncio.to_thread(llm.current, ctx.device.id)),
        "voice": voice.describe(*await asyncio.to_thread(voice.current, ctx.device.id)),
        "key_expires_at": service._aware(ctx.device.expires_at).isoformat(),
    }


def _firmware_for(ctx: service.DeviceContext, reported: str) -> dict | None:
    """機器が名乗った版を控え、新しい版があれば知らせる。`force` は画面の「更新する」が押されている印。"""
    latest = firmware.info()
    with SessionLocal() as db:
        device = db.get(CompanionDevice, ctx.device.id)
        if device is None:
            return None
        if reported and reported != device.firmware:
            device.firmware = reported
        if latest and device.update_requested_at is not None and not firmware.is_newer(latest["version"], device.firmware):
            device.update_requested_at = None      # 最新になったので要求は済み
        db.commit()
        force = device.update_requested_at is not None
        current = device.firmware
    if latest is None or not firmware.is_newer(latest["version"], current):
        return None
    return {"version": latest["version"], "size": latest["size"], "sha256": latest["sha256"], "force": force}


@router.get("/device/firmware")
def device_firmware(ctx: service.DeviceContext = Depends(service.current_device)):
    return {"latest": firmware.info()}


@router.get("/device/firmware/bin")
def device_firmware_bin(ctx: service.DeviceContext = Depends(service.current_device)):
    """ファームウェアの本体。機器は X-Sha256 と照合してから切り替える。監査（機器ごと）。"""
    meta = firmware.info()
    if meta is None:
        raise HTTPException(status_code=404, detail="配るファームウェアがありません")
    with SessionLocal() as db:
        audit.record(db, "companion.firmware.download", username="(device)", resource_type="companion", resource_id=ctx.device.id,
                     metadata={"version": meta["version"]})
    return FileResponse(firmware.path(), media_type="application/octet-stream",
                        headers={"X-Sha256": meta["sha256"], "X-Firmware-Version": meta["version"], "Cache-Control": "no-store"})


@router.get("/device/apps")
def device_apps(board: str | None = Query(None, max_length=32), kind: str = Query("", max_length=16),
                ctx: service.DeviceContext = Depends(service.current_device)):
    """ランチャーが取る目録（その機種の bin があるアプリだけ）。時計は GitHub と話さず、ここだけを見る。
    board を送らない古いランチャーは StopWatch 用。知らない機種には空の目録を返す。
    問い合わせのたびに、間隔の過ぎたアプリの新しい Release を取り込む（apps.refresh_on_query。待つのは数秒まで）。
    裏の仕事（確認・取り込み）が動いていれば updating=true・retry_after・（取り込み中は）update {id, version} を足す。機器は retry_after 秒ごとに問い合わせ直す。"""
    if kind == "m5os" and board in firmware.BOARDS:
        status = apps.refresh_on_query(board, _audit_auto, m5os=True)
        return {"apps": apps.catalog(board, m5os=True), **status}
    if kind:
        return {"apps": [], "updating": False}
    legacy_board = board if board is not None else firmware.BOARD
    status = apps.refresh_on_query(legacy_board, _audit_auto)
    return {"apps": apps.catalog(legacy_board), **status}


def _audit_auto(app_id: str, action: str, metadata: dict) -> None:
    with SessionLocal() as db:
        audit.record(db, action, username="(device)", resource_type="companion", resource_id=app_id, metadata=metadata)


@router.get("/device/apps/{app_id}/bin")
def device_app_bin(app_id: str, board: str = Query(firmware.BOARD, max_length=32),
                   ctx: service.DeviceContext = Depends(service.current_device)):
    apps.sync()
    spec = apps.APPS.get(app_id)
    meta = firmware.info(app_id, board) if spec and spec["device"] and board in firmware.BOARDS else None
    if meta is None:
        raise HTTPException(status_code=404, detail="配るアプリがありません（この機種の版がありません）")
    with SessionLocal() as db:
        audit.record(db, "companion.firmware.download", username="(device)", resource_type="companion", resource_id=ctx.device.id,
                     metadata={"app": app_id, "board": board, "version": meta["version"]})
    return FileResponse(firmware.path(app_id, board), media_type="application/octet-stream",
                        headers={"Content-Length": str(meta["size"]), "X-Sha256": meta["sha256"], "X-Firmware-Version": meta["version"], "Cache-Control": "no-store"})


@router.get("/device/apps/{app_id}/elf")
def device_app_elf(app_id: str, board: str = Query(..., max_length=32),
                   sha256: str = Query(..., pattern=r"^[a-f0-9]{64}$"),
                   ctx: service.DeviceContext = Depends(service.current_device)):
    apps.sync()
    spec = apps.APPS.get(app_id)
    got = elf_assets.load(app_id, board, spec["repo"], sha256) if spec and spec["device"] else None
    if got is None:
        raise HTTPException(status_code=404, detail="この機種・版の M5OS ELF がありません")
    meta, data = got
    with SessionLocal() as db:
        audit.record(db, "companion.firmware.download", username="(device)", resource_type="companion",
                     resource_id=ctx.device.id, metadata={"app": app_id, "board": board, "version": meta["version"], "kind": "m5os"})
    return Response(content=data, media_type="application/octet-stream",
                    headers={"X-Sha256": meta["sha256"], "X-Firmware-Version": meta["version"], "Cache-Control": "private, no-store",
                             "Content-Encoding": "identity", "Content-Length": str(meta["size"])})


@router.get("/device/launcher")
def device_launcher(board: str = Query(firmware.BOARD, max_length=32), ctx: service.DeviceContext = Depends(service.current_device)):
    """ランチャー自身の更新の目録（機器が自分を Wi-Fi で更新する。管理者が PUT /firmware?kind=launcher&board=… で登録した版）。
    登録が無い・知らない機種は 404。像は /device/launcher/firmware（Range 可）。機器は sha256 を照合してから切り替える。"""
    meta = firmware.info("launcher", board) if board in firmware.BOARDS else None
    if meta is None:
        raise HTTPException(status_code=404, detail="配るランチャーがありません（この機種の版がありません）")
    return {"version": meta["version"], "size": meta["size"], "sha256": meta["sha256"],
            "url": f"/api/v1/companion/device/launcher/firmware?board={board}"}


@router.api_route("/device/launcher/firmware", methods=["GET", "HEAD"])
def device_launcher_firmware(request: Request, board: str = Query(firmware.BOARD, max_length=32),
                             ctx: service.DeviceContext = Depends(service.current_device)):
    """ランチャーの像。GET・HEAD、Range（bytes=a-b・a-・-n）で分けて取る。常に Content-Length つき・Content-Encoding identity。"""
    meta = firmware.info("launcher", board) if board in firmware.BOARDS else None
    if meta is None:
        raise HTTPException(status_code=404, detail="配るランチャーがありません（この機種の版がありません）")
    size = meta["size"]
    rng = appdata.parse_range(request.headers.get("range"), size)
    if request.method == "GET" and rng is None:
        with SessionLocal() as db:
            audit.record(db, "companion.firmware.download", username="(device)", resource_type="companion", resource_id=ctx.device.id,
                         metadata={"app": "launcher", "board": board, "version": meta["version"]})
    start, end = rng if rng else (0, size - 1)
    headers = {"Accept-Ranges": "bytes", "Cache-Control": "no-store", "Content-Encoding": "identity", "Content-Length": str(end - start + 1),
               "X-Sha256": meta["sha256"], "X-Firmware-Version": meta["version"]}
    if rng:
        headers["Content-Range"] = f"bytes {start}-{end}/{size}"
    status = 206 if rng else 200
    if request.method == "HEAD":
        return Response(status_code=status, headers=headers, media_type="application/octet-stream")
    return StreamingResponse(appdata.iter_range(firmware.path("launcher", board), start, end), status_code=status, headers=headers,
                             media_type="application/octet-stream")


DATA_PER_MINUTE = 600       # 機器 1 台あたり。ChaosHead が素材を一気に取り寄せる量に余裕を持たせた上限
_DATA_AUDIT_EVERY = 600     # 同じ機器・同じアプリの素材の監査は 10 分に 1 回だけ（毎ファイルは多すぎる）
_data_audited: dict[tuple[str, str], float] = {}


@router.api_route("/device/apps/{app_id}/data/{path:path}", methods=["GET", "HEAD"])
def device_app_data(app_id: str, path: str, request: Request, ctx: service.DeviceContext = Depends(service.current_device)):
    """アプリの素材（data/companion/apps/<id>/data/ の下）。HEAD で大きさ、Range（bytes=a-b・a-・-n）で分けて取る。
    常に Content-Length つき（chunked にしない）。範囲外は 416。置き場の外へ出るパスは 400。"""
    ok, wait = api_rate_limiter.check("companion-appdata", ctx.device.id, DATA_PER_MINUTE)
    if not ok:
        raise HTTPException(status_code=429, detail="素材の取得が多すぎます", headers={"Retry-After": str(wait)})
    target = appdata.resolve(app_id, path)
    size = target.stat().st_size
    rng = appdata.parse_range(request.headers.get("range"), size)
    now = time.monotonic()
    if now - _data_audited.get((ctx.device.id, app_id), -1e9) >= _DATA_AUDIT_EVERY:
        _data_audited[(ctx.device.id, app_id)] = now
        with SessionLocal() as db:
            audit.record(db, "companion.app.data", username="(device)", resource_type="companion", resource_id=ctx.device.id,
                         metadata={"app": app_id, "first_path": path[:120]})
    # Content-Encoding を付けておくと gzip の層が触らない（圧縮されると Content-Length・Range の意味が変わる）
    headers = {"Accept-Ranges": "bytes", "Cache-Control": "no-store", "Content-Encoding": "identity"}
    start, end = rng if rng else (0, size - 1)
    length = end - start + 1 if size else 0
    headers["Content-Length"] = str(length)
    if rng:
        headers["Content-Range"] = f"bytes {start}-{end}/{size}"
    status = 206 if rng else 200
    media = "application/octet-stream"
    if request.method == "HEAD":
        return Response(status_code=status, headers=headers, media_type=media)
    return StreamingResponse(appdata.iter_range(target, start, end), status_code=status, headers=headers, media_type=media)


@router.api_route("/device/apps/{app_id}/data-index", methods=["GET", "HEAD"])
async def device_app_data_index(app_id: str, request: Request, ctx: service.DeviceContext = Depends(service.current_device)):
    """素材の目録（ランチャーが SD の素材を差分更新するための一覧。形は appdata.py の「素材の目録」）。
    ETag は rev。If-None-Match が合えば 304。作り直しは重いので別スレッド。素材が無いアプリは 404。取得の制限は素材と同じ枠。"""
    ok, wait = api_rate_limiter.check("companion-appdata", ctx.device.id, DATA_PER_MINUTE)
    if not ok:
        raise HTTPException(status_code=429, detail="素材の取得が多すぎます", headers={"Retry-After": str(wait)})
    appdata.check_app(app_id)
    text = await asyncio.to_thread(appdata.get_index, app_id)
    etag = f'"{appdata.index_rev(text)}"'
    headers = {"ETag": etag, "Cache-Control": "no-store", "Content-Encoding": "identity"}
    # 機器は rev をそのまま（引用符なし）送ることがある。引用符の有無・弱い印 W/ を外して比べる
    tags = {t.strip().removeprefix("W/").strip('"') for t in (request.headers.get("if-none-match") or "").split(",")}
    if appdata.index_rev(text) in tags or "*" in tags:
        return Response(status_code=304, headers=headers)
    raw = text.encode("utf-8")
    headers["Content-Length"] = str(len(raw))
    return Response(content=b"" if request.method == "HEAD" else raw, headers=headers, media_type="text/plain; charset=utf-8")


@router.put("/apps/{app_id}/data")
async def put_app_data(app_id: str, request: Request, user: User = Depends(require_permission("settings.manage"))):
    """素材の包み（zip）を置き場へ展開して丸ごと入れ替える。管理者だけ・監査つき。"""
    appdata.check_app(app_id)
    body = bytearray()
    async for part in request.stream():
        body += part
        if len(body) > appdata.MAX_ZIP_BYTES:
            raise HTTPException(status_code=413, detail="包みが大きすぎます")
    result = await asyncio.to_thread(apps.import_admin_data, app_id, bytes(body))
    await asyncio.to_thread(_audit_app, user, app_id, "companion.app.data.import", result)
    return result


MAX_DIAG_BODY = 16 * 1024


@router.post("/device/diag", status_code=202)
async def device_diag_post(request: Request, ctx: service.DeviceContext = Depends(service.current_device)):
    """機器の診断（状態の更新のついでに）。知っている項目だけ残す。"""
    raw = await request.body()
    if len(raw) > MAX_DIAG_BODY:
        raise HTTPException(status_code=413, detail="診断が大きすぎます")
    try:
        report = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise HTTPException(status_code=422, detail="JSON を読めません") from exc
    if not isinstance(report, dict):
        raise HTTPException(status_code=422, detail="診断は JSON のオブジェクトにしてください")
    await asyncio.to_thread(diag.record, ctx.device.id, report)
    return {"ok": True}


@router.post("/device/screenshot", status_code=201)
async def device_screenshot_post(request: Request, ctx: service.DeviceContext = Depends(service.current_device)):
    """頼まれた画面の写し（縮小した PNG）。頼まれていないときは受け取らない。"""
    if not await asyncio.to_thread(diag.shot_requested, ctx.device.id):
        raise HTTPException(status_code=409, detail="画面の写しは頼まれていません")
    body = bytearray()
    async for part in request.stream():
        body += part
        if len(body) > diag.MAX_SHOT_BYTES:
            raise HTTPException(status_code=413, detail="写しが大きすぎます")
    result = await asyncio.to_thread(diag.store_shot, ctx.device.id, bytes(body))
    await asyncio.to_thread(_audit_talk, ctx, "screenshot", result["size"])
    return result


# ---------------------------------------------------------------- Noesis のニュースと知識の地図（機器の鍵。読むだけ・公開の区分だけ）


def _noesis_limit(ctx: service.DeviceContext) -> None:
    ok, wait = api_rate_limiter.check("companion-noesis", ctx.device.id, 40)
    if not ok:
        raise HTTPException(status_code=429, detail="操作が多すぎます。少し待ってください", headers={"Retry-After": str(wait)})


async def _noesis(fn, *args):
    """Noesis へ読みに行く（同期の通信なので別スレッド）。読めないときは理由つきの 503（機器の画面に出せる detail と reason）。"""
    from app.news import noesis_view

    try:
        return await asyncio.to_thread(fn, *args)
    except noesis_view.Unavailable as exc:
        status = 404 if exc.reason == "not_found" else 503
        raise HTTPException(status_code=status, detail=exc.message) from None
    except kgmap.NoFont as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from None


@router.get("/device/news")
async def device_news(limit: int = 8, ctx: service.DeviceContext = Depends(service.current_device)):
    """Noesis の主なニュース（見出し・出所・時刻・短い要約・記事 id）。"""
    _noesis_limit(ctx)
    return await _noesis(news.latest, limit)


@router.get("/device/news/{article_id}/speech")
async def device_news_speech(article_id: int, n: int = 0, ctx: service.DeviceContext = Depends(service.current_device)):
    """ニュースの要約の読み上げ。n 番目の区切りを生 PCM（s16le・24 kHz）で返す。X-Chunks が区切りの総数（機器は 0 から順に取る）。"""
    _noesis_limit(ctx)
    pieces = news.chunks_of(await _noesis(news.text_for, article_id))
    if not pieces or not 0 <= n < len(pieces):
        raise HTTPException(status_code=404, detail="読み上げる文がありません")
    pcm = await talk.synthesize_pcm(pieces[n], ctx.device.id)
    return Response(content=pcm, media_type="application/octet-stream",
                    headers={"Cache-Control": "no-store", "X-Chunks": str(len(pieces)), "X-Chunk-Text": talk.chunk_caption(pieces[n]), "X-Sample-Rate": str(talk.SPEECH_RATE), "X-Sample-Format": "s16le-mono"})


@router.get("/device/kgmap")
async def device_kgmap(entity: str = "", ctx: service.DeviceContext = Depends(service.current_device)):
    """知識の地図（中心の物と近い隣）を 466×466 の PNG で返す。entity は名前か id。省くと今日のニュースで目立つ物。X-Center-Id が中心の id。"""
    _noesis_limit(ctx)
    data = await _noesis(kgmap.build, entity[:100])
    png = await _noesis(kgmap.render, data)
    return Response(content=png, media_type="image/png", headers={"Cache-Control": "no-store", "X-Center-Id": str(data["center"]["id"]), "X-Neighbors": str(len(data["neighbors"]))})


@router.get("/device/kgmap/neighbors")
async def device_kgmap_neighbors(entity: str = "", ctx: service.DeviceContext = Depends(service.current_device)):
    """地図に出ている隣の一覧（機器で次の物へ移る用）。"""
    _noesis_limit(ctx)
    data = await _noesis(kgmap.build, entity[:100])
    return {"center": data["center"], "neighbors": [{k: n[k] for k in ("id", "name", "type", "rel", "rel_label")} for n in data["neighbors"]]}


# ---- セーブの同期（設計: saves.py） ----
def _audit_save(action: str, owner_id: str, actor: str, app: str, metadata: dict) -> None:
    with SessionLocal() as db:
        audit.record(db, action, username=actor, resource_type="companion", resource_id=app,
                     metadata={"owner": str(owner_id), **metadata})


@router.get("/device/saves")
async def device_saves(ctx: service.DeviceContext = Depends(service.current_device)):
    return {"saves": await asyncio.to_thread(saves.list_latest, ctx.user.id)}


@router.get("/device/saves/{app}/data")
async def device_save_data(app: str, ctx: service.DeviceContext = Depends(service.current_device)):
    row, data = await asyncio.to_thread(saves.read, ctx.user.id, app)
    return Response(content=data, media_type="application/octet-stream",
                    headers={"X-Save-Rev": str(row["rev"]), "X-Sha256": row["sha256"]})


@router.put("/device/saves/{app}")
async def device_save_put(app: str, request: Request, base_rev: int = Query(0, ge=0), force: int = Query(0),
                          ctx: service.DeviceContext = Depends(service.current_device)):
    saves.check_app(app)
    declared = request.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > saves.MAX_BYTES:
        raise HTTPException(status_code=413, detail="束が大きすぎます")
    chunks, total = [], 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > saves.MAX_BYTES:
            raise HTTPException(status_code=413, detail="束が大きすぎます")
        chunks.append(chunk)
    out = await asyncio.to_thread(saves.put, ctx.user.id, app, b"".join(chunks), request.headers.get("x-sha256", ""),
                                  base_rev, bool(force), ctx.device.name)
    if out["status"] == "conflict":
        return Response(content=json.dumps({"rev": out["rev"], "sha256": out["sha256"]}), status_code=409,
                        media_type="application/json")
    if out["status"] == "saved":
        await asyncio.to_thread(_audit_save, "companion.save.put", ctx.user.id, "(device)", app,
                                {"rev": out["rev"], "device": ctx.device.id, "force": bool(force), "base_rev": base_rev})
    return {"rev": out["rev"]}


@router.get("/saves")
async def list_saves(user: User = Depends(require_permission("workflows.run"))):
    return {"saves": await asyncio.to_thread(saves.list_history, user.id)}


@router.get("/saves/{app}/{rev}")
async def get_save(app: str, rev: int, user: User = Depends(require_permission("workflows.run"))):
    row, data = await asyncio.to_thread(saves.read, user.id, app, rev)
    return Response(content=data, media_type="application/octet-stream",
                    headers={"X-Save-Rev": str(row["rev"]), "X-Sha256": row["sha256"]})


@router.post("/saves/{app}/{rev}/restore")
async def restore_save(app: str, rev: int, user: User = Depends(require_permission("workflows.run"))):
    out = await asyncio.to_thread(saves.restore, user.id, app, rev, "画面")
    if not out["unchanged"]:
        await asyncio.to_thread(_audit_save, "companion.save.restore", user.id, user.username, app,
                                {"rev": out["rev"], "restored_from": rev})
    return out
