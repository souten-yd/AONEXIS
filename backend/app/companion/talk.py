"""機器との会話の本体: 録音 → 音声認識 → アシスタント → 読み上げ（区切りごと）。

守り（docs/design-companion-stopwatch.md）:
- 機器の会話は **AI アシスタントの会話の本体そのもの**（chat_persist._start_send → _run_chat_job。道具の配り方・Web 検索・ナレッジ・
  OpenCode への引き継ぎ・秘密の会話の扱い・出典・記憶が同じ）。違いは入り口が機器であることと、行き先が手元の LLM
  （security/offline.local_target。クラウドへは出ない・機器から変えられない）であることだけ。道具の表で狭めず、機器だけ緩めもしない。
- 会話は機器ごとの 1 つで、持ち主の会話一覧に「機器: 名前」で出る（アシスタントの画面で同じ会話を読める・続けられる）。機器は他の会話を読めない・選べない。
- 承認が要る操作（OpenCode の許可）は機器で勝手に実行しない。「〜をします。よいですか」と返し、機器のボタン（/device/approve）か次の発話の
  「はい／いいえ」で確かめてから、アシスタントの許可の答え（chat_persist.reply_opencode_permission）で実行する。待ちはアシスタントの画面にも出る。
- 時計は 65 秒で切れる。約 40 秒で終わらない仕事は「受け付けました」を返して裏で続け、結果は会話に残し、status の `unread` で知らせる。
- 秘密の印が付いた会話も機器へ返し、続けてよい（利用者 2026-12-05）。扱いはアシスタントと同じ（外部の調査・OpenCode を断つ）。
- 音声は 16 kHz・16 bit・1 ch。認識と合成は既存の ASR・TTS（設定の選択に従う）。録音はディスクに残さない
  （ASR の一時フォルダは処理後に消える）。
"""
from __future__ import annotations

import asyncio
import io
import json
import logging
import re
import shutil
import subprocess
import tempfile
import time
import uuid
import wave
from datetime import datetime
from pathlib import Path

from fastapi import HTTPException, UploadFile
from sqlalchemy import select
from starlette.datastructures import Headers

from app.database import SessionLocal
from app.models import ChatMessage, CompanionDevice, Conversation, utcnow
from app.platforms import host

logger = logging.getLogger("control_deck.companion")

MAX_PCM_BYTES = 16000 * 2 * 30      # 録音は 30 秒まで
MIN_PCM_BYTES = 16000 * 2 // 4      # 0.25 秒より短いものは声として扱わない
SAMPLE_RATE = 16000
SPEECH_RATE = 24000                 # 機器へ返す読み上げ（16 bit・1 ch）
MAX_REPLY_CHARS = 400
MAX_CHUNKS = 8
CHUNK_CHARS = 60
HISTORY_TURNS = 6
TURN_TTL = 600.0
MAX_TURNS = 24

SYSTEM_PROMPT = (
    "あなたは AONEXIS の AI アシスタントです。利用者の腕時計型の小さな機器から、声で話しかけられています。"
    "返事は声で読み上げられ、丸い小さな画面にも出ます。日本語で、短く（3 文以内・200 字以内）、"
    "結論から答えてください。Markdown・箇条書き・記号・絵文字は使わず、話し言葉の文だけにします。"
    "天気・ニュース・今の情報など、自分の知識で答えられないことは、道具で調べてから答えます。"
    "分からないことは分からないと言ってください。機器からはファイルや設定は触れません。"
)

_JA = re.compile(r"[぀-ヿ㐀-鿿]")
_SENTENCE_END = re.compile(r"(?<=[。！？!?\n])|(?<=[.])\s+")
_locks: dict[str, asyncio.Lock] = {}
_turns: dict[str, dict] = {}        # 返事の読み上げの区切り（メモリだけ。10 分で捨てる）


# ---------------------------------------------------------------- 音声


def to_wav(body: bytes, content_type: str) -> bytes:
    """機器が送る録音（WAV か生の PCM s16le 16 kHz mono）を、認識へ渡せる WAV にする。"""
    if len(body) > MAX_PCM_BYTES + 4096:
        raise HTTPException(status_code=413, detail="録音は 30 秒までです")
    if body[:4] == b"RIFF":
        try:
            with wave.open(io.BytesIO(body), "rb") as w:
                if (w.getnchannels(), w.getsampwidth()) != (1, 2) or w.getframerate() not in (16000, 24000, 44100, 48000):
                    raise HTTPException(status_code=422, detail="録音は 16 bit・モノラルの WAV にしてください")
                if w.getnframes() * 2 > MAX_PCM_BYTES * 3:
                    raise HTTPException(status_code=413, detail="録音は 30 秒までです")
        except wave.Error as exc:
            raise HTTPException(status_code=422, detail="WAV を読めません") from exc
        return body
    if len(body) < MIN_PCM_BYTES:
        raise HTTPException(status_code=422, detail="録音が短すぎます")
    if len(body) % 2:
        body = body[:-1]
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SAMPLE_RATE)
        w.writeframes(body)
    return out.getvalue()


async def transcribe(wav: bytes) -> dict:
    from app.workflows import asr

    upload = UploadFile(file=io.BytesIO(wav), filename="companion.wav", headers=Headers({"content-type": "audio/wav"}))
    return await asr.transcribe(audio=upload, user=None)  # type: ignore[arg-type]  # Depends は呼び出し側で済んでいる


def split_sentences(text: str) -> list[str]:
    """読み上げの区切り。文の終わりで切り、短いものは前へ寄せ、長いものは句点・読点で切る。"""
    pieces = [p.strip() for p in _SENTENCE_END.split(text) if p and p.strip()]
    out: list[str] = []
    for piece in pieces:
        while len(piece) > CHUNK_CHARS * 1.5:
            cut = max(piece.rfind(c, 0, CHUNK_CHARS + 20) for c in "、，,")
            cut = cut + 1 if cut > 10 else CHUNK_CHARS
            out.append(piece[:cut])
            piece = piece[cut:].strip()
        if piece:
            out.append(piece)
    merged: list[str] = []
    for piece in out:
        if merged and len(merged[-1]) + len(piece) <= CHUNK_CHARS:
            merged[-1] += piece
        else:
            merged.append(piece)
    return merged[:MAX_CHUNKS]


# 出典の印（[R1]・[K2]・[R1, R3]・【R1】・(R1) など）と、末尾の参考文献・出典の一覧と URL。時計では表示も読み上げもしない
# （利用者 2026-12-05「ウォッチでのソースの表示、RH とか RK とかリファレンスの表示の音読は不要」）。全文と出典はアシスタントの画面で見られる
_CITE = re.compile(r"\s*[\[【(（]\s*[A-Z]{1,3}\d+(?:[-–]\d+)?(?:\s*[,、，]\s*[A-Z]{1,3}\d+(?:[-–]\d+)?)*\s*[\]】)）]")
_REF_TAIL = re.compile(r"\n\s*(?:#+\s*)?(?:参考文献|参考資料|出典|引用元|ソース|Sources?|References?)\s*[:：]?\s*\n.*\Z", re.S | re.I)
_URL = re.compile(r"\(?https?://\S+\)?")


def strip_citations(text: str) -> str:
    text = _REF_TAIL.sub("", text)
    text = _CITE.sub("", text)
    text = _URL.sub("", text)
    return re.sub(r"[ \t]+([。、．，！？])", r"\1", text)


def clean_reply(text: str) -> str:
    text = strip_citations(text)
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S)
    text = re.sub(r"```.*?```", "", text, flags=re.S)
    text = re.sub(r"[*_`#>]+", "", text)
    text = re.sub(r"\n{2,}", "\n", text).strip()
    return text[:MAX_REPLY_CHARS]


def tts_ready() -> bool:
    from app.speech import settings, supertonic
    from app.speech.dispatch import IRODORI_ENGINES

    selected = IRODORI_ENGINES.get(str(settings.load()["tts"]))
    return selected[0].ready() if selected else supertonic.ready()


async def synthesize_pcm(text: str, device_id: str | None = None, *, voice: str | None = None, speed: float | None = None) -> bytes:
    """区切り 1 つを 24 kHz・16 bit・モノラルの生 PCM にする（機器がそのまま鳴らす）。

    device_id があれば、その機器だけの声・速さ（companion/voice.py）で合成する。voice・speed を直接渡すと試聴用（保存前の候補）。
    Irodori は Models の見本の声を使う。Supertonic は機器の声で失敗したら全体の既定で合成し直す。"""
    from app.companion import voice as device_voice
    from app.speech import settings
    from app.speech.dispatch import IRODORI_ENGINES

    chosen = settings.load()
    own_voice, own_speed = ((voice, speed) if voice or speed else
                            await asyncio.to_thread(device_voice.effective, device_id))
    selected = IRODORI_ENGINES.get(str(chosen["tts"]))
    if selected:
        runtime, prefix = selected
        if not runtime.ready():
            raise HTTPException(status_code=409, detail="Models の TTS / ASR から Irodori を導入してください")
        try:
            wav = await runtime.synthesize(text, speed=own_speed or float(chosen[f"{prefix}_speed"]),
                                           steps=int(chosen[f"{prefix}_steps"]), style=str(chosen[f"{prefix}_style"]))
        except (ValueError, RuntimeError, OSError) as exc:
            raise HTTPException(status_code=502, detail="音声合成に失敗しました") from exc
    else:
        wav = await _supertonic_wav(text, chosen, own_voice, own_speed)
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        out = await asyncio.to_thread(_pcm_without_ffmpeg, wav)
        if out is None:
            raise HTTPException(status_code=503, detail="音声変換に必要な ffmpeg がありません")
        return out
    process = await asyncio.create_subprocess_exec(
        ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-i", "pipe:0", "-ar", str(SPEECH_RATE), "-ac", "1",
        "-f", "s16le", "pipe:1", stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    try:
        out, _ = await asyncio.wait_for(process.communicate(wav), timeout=30)
    except TimeoutError:
        process.kill()
        await process.wait()
        raise HTTPException(status_code=504, detail="音声変換が時間内に終わりませんでした") from None
    if process.returncode != 0 or not out:
        raise HTTPException(status_code=502, detail="音声変換に失敗しました")
    return out


def _pcm_without_ffmpeg(wav: bytes) -> bytes | None:
    """OS に付いている変換で、時計へ送る形（SPEECH_RATE・16 bit・1 ch の生の音）にする。変換が無い OS では None。"""
    with tempfile.TemporaryDirectory(prefix="cd-talk-") as folder:
        source, target = Path(folder) / "in.wav", Path(folder) / "out.wav"
        argv = host.wav_argv(source, target, SPEECH_RATE)
        if argv is None:
            return None
        source.write_bytes(wav)
        try:
            subprocess.run(argv, check=True, capture_output=True, timeout=30, stdin=subprocess.DEVNULL)
            with wave.open(str(target), "rb") as result:
                return result.readframes(result.getnframes())
        except (OSError, subprocess.SubprocessError, wave.Error, EOFError) as exc:
            raise HTTPException(status_code=502, detail="音声変換に失敗しました") from exc


async def _supertonic_wav(text: str, chosen: dict, own_voice: str | None, own_speed: float | None) -> bytes:
    from app.speech import supertonic

    lang = str(chosen["tts_language"])
    if lang == "auto":
        lang = "ja" if _JA.search(text) else "en"
    steps = int(chosen["tts_steps"])
    try:
        try:
            wav = await supertonic.synthesize(text, voice=own_voice or str(chosen["tts_voice"]), lang=lang,
                                              speed=own_speed or float(chosen["tts_speed"]), steps=steps)
        except (ValueError, supertonic.SupertonicError):
            if not (own_voice or own_speed):
                raise
            wav = await supertonic.synthesize(text, voice=str(chosen["tts_voice"]), lang=lang, speed=float(chosen["tts_speed"]), steps=steps)
    except (ValueError, supertonic.SupertonicError) as exc:
        wav = None
        if not supertonic.ready():
            # この機械に Supertonic が入っていない（Mac の司令塔など）ときだけ、手元のノードの音声合成をゲートウェイ経由で使う。
            # 入っているときは今までの道のまま（HTTP を経ない）
            from app.models_mgmt import gateway_infer

            wav = await gateway_infer.remote_speech(text, voice=own_voice or str(chosen["tts_voice"]), lang=lang,
                                                    speed=own_speed or float(chosen["tts_speed"]), steps=steps)
        if wav is None:
            raise HTTPException(status_code=502, detail="音声合成に失敗しました") from exc
    return wav


# ---------------------------------------------------------------- 会話


WAIT_SECONDS = 40.0                 # 時計は 65 秒で切れる。ここまで待って終わらなければ「受け付けました」で返し、裏で続ける
POLL_SECONDS = 0.25
SPOKEN_CHARS = 200                  # 読み上げは短く。全文はアシスタントの画面で読める
ACCEPTED_TEXT = "受け付けました。終わったら知らせます。"
BUSY_TEXT = "前の依頼がまだ続いています。終わってからお話しください。"
MORE_TEXT = "続きはアシスタントの画面で読めます。"
_YES = {"はい", "ハイ", "うん", "ええ", "いいよ", "いいです", "いいですよ", "お願いします", "おねがいします", "お願い", "ok", "okay", "オーケー",
        "オッケー", "実行して", "やって", "やってください", "承認", "承認します", "yes"}
_NO = {"いいえ", "イイエ", "いや", "いやです", "ううん", "やめて", "やめてください", "やめる", "やめます", "だめ", "ダメ", "だめです", "キャンセル",
       "拒否", "しない", "no", "ノー"}
_PUNCT = re.compile(r"[\s、。，．,.!！?？]+")


def yes_no(said: str) -> str | None:
    """承認の返事（「はい」「いいえ」だけ。文が混ざるものは承認としない＝聞き違いで実行しない）。"""
    word = _PUNCT.sub("", said).lower()
    word = word.removesuffix("です") if word not in _YES and word not in _NO else word
    return "yes" if word in {w.lower() for w in _YES} else "no" if word in {w.lower() for w in _NO} else None


def prepare(device_id: str, user_id: int, name: str) -> str:
    """機器の会話の ID。アーカイブ・削除された会話は使わず新しく作る（秘密の印は問わない）。"""
    with SessionLocal() as db:
        device = db.get(CompanionDevice, device_id)
        conv = db.get(Conversation, device.conversation_id) if device and device.conversation_id else None
        if conv is None or conv.owner_user_id != user_id or conv.archived_at is not None:
            conv = Conversation(id=uuid.uuid4().hex[:16], owner_user_id=user_id, title=f"機器: {name}"[:200])
            db.add(conv)
            if device is not None:
                device.conversation_id = conv.id
                device.pending_message_id = None
            db.commit()
        return conv.id


def history(device_id: str, user_id: int, limit: int = 6) -> list[dict]:
    """画面に出す履歴（古い順）。機器の会話はアシスタントの画面と同じ会話なので、そこで話した分も含む。"""
    with SessionLocal() as db:
        device = db.get(CompanionDevice, device_id)
        if device is None or not device.conversation_id:
            return []
        conv = db.get(Conversation, device.conversation_id)
        if conv is None or conv.owner_user_id != user_id:
            return []
        rows = db.execute(select(ChatMessage).where(ChatMessage.conversation_id == conv.id, ChatMessage.status == "completed")
                          .order_by(ChatMessage.created_at.desc()).limit(limit * 2)).scalars().all()
        mine = [m for m in reversed(rows) if m.role in ("user", "assistant") and m.content]
        return [{"role": m.role, "text": m.content[:MAX_REPLY_CHARS]} for m in mine[-limit * 2:]]


def _meta_of(row: ChatMessage) -> dict:
    try:
        meta = json.loads(row.meta_json or "{}")
    except json.JSONDecodeError:
        return {}
    return meta if isinstance(meta, dict) else {}


def _approval_text(item: dict) -> str:
    resources = [str(r) for r in (item.get("resources") or [])][:2]
    what = " ".join(x for x in [str(item.get("action") or item.get("tool") or "作業"), *resources] if x)[:80]
    return f"OpenCode が「{what}」をしようとしています。実行してよいですか。はい、か、いいえで答えてください。"


def _pending_approval(row: ChatMessage) -> dict | None:
    for item in _meta_of(row).get("permissions") or []:
        if isinstance(item, dict) and item.get("status") == "pending" and item.get("id"):
            return {"id": str(item["id"]), "message_id": row.id, "text": _approval_text(item)}
    return None


def message_state(message_id: str) -> dict:
    with SessionLocal() as db:
        row = db.get(ChatMessage, message_id)
        if row is None:
            return {"status": "failed", "content": "", "error": "メッセージがありません", "approval": None}
        return {"status": row.status, "content": row.content or "", "error": row.error or "",
                "approval": _pending_approval(row) if row.status == "generating" else None}


def active_message(conv_id: str) -> dict | None:
    """この会話で裏で動いている（承認待ちを含む）最新の回答。"""
    with SessionLocal() as db:
        row = db.execute(select(ChatMessage).where(ChatMessage.conversation_id == conv_id, ChatMessage.role == "assistant",
                                                   ChatMessage.status == "generating")
                         .order_by(ChatMessage.created_at.desc()).limit(1)).scalar_one_or_none()
        if row is None:
            return None
        return {"id": row.id, "approval": _pending_approval(row)}


def set_pending(device_id: str, message_id: str | None) -> None:
    with SessionLocal() as db:
        device = db.get(CompanionDevice, device_id)
        if device is not None and device.pending_message_id != message_id:
            device.pending_message_id = message_id
            db.commit()


def speakable(text: str) -> str:
    """読み上げ用に短くする。長ければ文の切れ目で切り、続きは画面で読めると添える。"""
    text = clean_reply(text) if len(text) <= MAX_REPLY_CHARS * 4 else clean_reply(text[:MAX_REPLY_CHARS * 4])
    if len(text) <= SPOKEN_CHARS:
        return text
    cut = max(text.rfind(c, 0, SPOKEN_CHARS) for c in "。！？\n")
    return (text[:cut + 1] if cut > 40 else text[:SPOKEN_CHARS]) + MORE_TEXT


async def wait_result(message_id: str, seconds: float | None = None) -> dict:
    """回答が終わるのを約 40 秒まで待つ。終わった・承認待ち・まだ続いている（受け付けた）のどれかを返す。"""
    end = time.monotonic() + (WAIT_SECONDS if seconds is None else seconds)
    while True:
        state = await asyncio.to_thread(message_state, message_id)
        if state["status"] == "completed":
            return {"state": "done", "text": state["content"], "message_id": message_id}
        if state["status"] != "generating":
            raise HTTPException(status_code=502, detail=state["error"] or "返事を作れませんでした")
        if state["approval"]:
            return {"state": "approval", "approval": state["approval"], "message_id": message_id}
        if time.monotonic() >= end:
            return {"state": "accepted", "message_id": message_id}
        await asyncio.sleep(POLL_SECONDS)


async def send(conv_id: str, user_id: int, said: str, target: tuple[str, str] | None = None) -> str:
    """アシスタントの会話の本体へ発言を送る（画面の送信と同じ _start_send）。行き先は既定で手元の LLM（offline.local_target）。機器で選んだモデルがあれば target で渡る。回答のメッセージ ID を返す。"""
    from app.models_mgmt import gateway
    from app.security import caller_tier, offline
    from app.workflows import chat_persist

    try:
        # 機器で選んだモデル（companion/llm.py。クラウドも可）があればそれ。無ければ手元の LLM の自動。
        # 秘密の会話のクラウド落としは llm.route_for が先に判定し、_start_send の local_target も同じ守りで受ける
        base_url, model = target or await asyncio.to_thread(caller_tier.local_target, gateway.base_url(), gateway.AUTO_MODEL)
    except offline.LocalModelUnavailable as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    now = datetime.now().strftime("%Y年%m月%d日 %H:%M")
    body = chat_persist.SendBody(content=said, mode="chat", mode_choice="auto", base_url=base_url, model=model,
                                 system=SYSTEM_PROMPT + f"\nいまの日時: {now}", thinking="off")
    with SessionLocal() as db:
        conv = db.get(Conversation, conv_id)
        if conv is None or conv.owner_user_id != user_id:
            raise HTTPException(status_code=404, detail="会話が見つかりません")
        started = await chat_persist._start_send(db, conv, body, user_id)
    return str(started["assistant_message_id"])


async def _ask(device_id: str, conv_id: str, user_id: int, said: str) -> dict:
    """発言を送って待つ。機器で選んだモデルが秘密の会話・使えない・途中で失敗のときは手元の LLM へ落とし、返事に一言添える。"""
    from app.companion import llm

    route = await llm.route(device_id, conv_id)
    note = route.note
    if route.target is None:
        outcome = await wait_result(await send(conv_id, user_id, said))
    else:
        try:
            outcome = await wait_result(await send(conv_id, user_id, said, target=route.target))
        except HTTPException as exc:
            logger.warning("機器 %s の選んだモデル %s で失敗したので手元へ落とします: %s", device_id, route.target[1], exc.detail)
            note = llm.UNAVAILABLE_NOTE
            outcome = await wait_result(await send(conv_id, user_id, said))
    if note:
        if outcome["state"] == "done":
            outcome = outcome | {"text": note + str(outcome["text"])}
        elif outcome["state"] == "accepted":
            outcome = outcome | {"reply": note + ACCEPTED_TEXT}
    return outcome


async def decide(approval: dict, verdict: str, conv_id: str, user_id: int) -> None:
    """承認の答え（今回だけ許可 or 拒否。「常に」は機器からは選べない）。アシスタントの画面と同じ答えの本体を使う。"""
    from app.workflows import chat_persist

    await chat_persist.reply_opencode_permission(conv_id, approval["message_id"], approval["id"],
                                                 "once" if verdict == "yes" else "reject", user_id)


def lock_for(device_id: str) -> asyncio.Lock:
    return _locks.setdefault(device_id, asyncio.Lock())


async def _finish(device_id: str, said: str, outcome: dict) -> dict:
    """待った結果を機器への返事（文・読み上げの区切り・状態）にする。"""
    state = outcome["state"]
    extra: dict = {}
    if state == "done":
        reply = speakable(outcome["text"])
        if not reply:
            raise HTTPException(status_code=502, detail="返事を作れませんでした")
        await asyncio.to_thread(set_pending, device_id, None)
    elif state == "approval":
        reply = outcome["approval"]["text"]
        extra["approval"] = outcome["approval"]
        await asyncio.to_thread(set_pending, device_id, outcome["message_id"])
    else:
        reply = outcome.get("reply") or ACCEPTED_TEXT
        await asyncio.to_thread(set_pending, device_id, outcome["message_id"])
    chunks = split_sentences(reply) if await asyncio.to_thread(tts_ready) else []
    turn_id = register_turn(device_id, chunks)
    return {"turn": turn_id, "said": said, "reply": reply, "chunks": len(chunks), "sample_rate": SPEECH_RATE,
            "speech": bool(chunks), "state": state} | extra


async def turn(device_id: str, user_id: int, name: str, said: str) -> dict:
    """1 回のやり取り（文字になった発言 → 返事と読み上げの区切り）。同じ機器の同時の発言は順番に処理する。
    承認待ちがあれば、発話の「はい／いいえ」を承認の答えとして扱う（ほかの発話は承認にしない）。"""
    async with lock_for(device_id):
        conv_id = await asyncio.to_thread(prepare, device_id, user_id, name)
        active = await asyncio.to_thread(active_message, conv_id)
        if active and active["approval"]:
            verdict = yes_no(said)
            if verdict is None:
                return await _finish(device_id, said, {"state": "approval", "approval": active["approval"], "message_id": active["id"]})
            await decide(active["approval"], verdict, conv_id, user_id)
            outcome = await wait_result(active["id"])
        elif active:
            return await _finish(device_id, said, {"state": "accepted", "message_id": active["id"], "reply": BUSY_TEXT})
        else:
            outcome = await _ask(device_id, conv_id, user_id, said)
        return await _finish(device_id, said, outcome)


async def approve(device_id: str, user_id: int, name: str, request_id: str, verdict: str) -> dict:
    """機器のボタンでの承認（はい／いいえ）。承認待ちの ID が今のものと違えば断る（古い画面の押し間違い）。"""
    async with lock_for(device_id):
        conv_id = await asyncio.to_thread(prepare, device_id, user_id, name)
        active = await asyncio.to_thread(active_message, conv_id)
        if not active or not active["approval"] or active["approval"]["id"] != request_id:
            raise HTTPException(status_code=409, detail="この承認はもう答えられません")
        await decide(active["approval"], verdict, conv_id, user_id)
        return await _finish(device_id, "", await wait_result(active["id"]))


async def unread(device_id: str) -> dict:
    """status に載せる、裏の仕事の印。ready＝終わった結果がある・pending＝まだ続いている・approval＝承認待ち。"""
    with SessionLocal() as db:
        device = db.get(CompanionDevice, device_id)
        message_id = device.pending_message_id if device else None
    if not message_id:
        return {"ready": False, "pending": False, "approval": None}
    state = await asyncio.to_thread(message_state, message_id)
    if state["status"] == "generating":
        return {"ready": False, "pending": True, "approval": state["approval"]}
    return {"ready": True, "pending": False, "approval": None}


async def take_result(device_id: str) -> dict:
    """裏で終わった結果を取り出し、読み上げの区切りにする（取り出したら印を消す）。無ければ 404。"""
    with SessionLocal() as db:
        device = db.get(CompanionDevice, device_id)
        message_id = device.pending_message_id if device else None
    if not message_id:
        raise HTTPException(status_code=404, detail="新しい結果はありません")
    state = await asyncio.to_thread(message_state, message_id)
    if state["status"] == "generating":
        return await _finish(device_id, "", {"state": "accepted", "message_id": message_id, "reply": "まだ続いています。"})
    await asyncio.to_thread(set_pending, device_id, None)
    if state["status"] != "completed":
        text = "うまくいきませんでした。アシスタントの画面で確かめてください。"
        outcome = {"state": "done", "text": text}
    else:
        outcome = {"state": "done", "text": state["content"]}
    return await _finish(device_id, "", outcome)


# ---------------------------------------------------------------- 読み上げの区切り


def register_turn(device_id: str, chunks: list[str]) -> str:
    now = time.monotonic()
    for key in [k for k, v in _turns.items() if now - v["at"] > TURN_TTL]:
        _turns.pop(key, None)
    while len(_turns) >= MAX_TURNS:
        _turns.pop(min(_turns, key=lambda k: _turns[k]["at"]), None)
    turn_id = uuid.uuid4().hex[:16]
    _turns[turn_id] = {"device": device_id, "chunks": chunks, "at": now, "audio": {}, "tasks": {}}
    return turn_id


def _start(entry: dict, index: int) -> asyncio.Task | None:
    if index >= len(entry["chunks"]):
        return None
    task = entry["tasks"].get(index)
    if task is None:
        task = asyncio.get_running_loop().create_task(synthesize_pcm(entry["chunks"][index], entry["device"]))
        entry["tasks"][index] = task
    return task


def chunk_caption(text: str) -> str:
    """区切りの文字を HTTP ヘッダ X-Chunk-Text の値（UTF-8 のパーセント符号化）にする。機器が読み上げと同じ文字を字幕に出す。"""
    from urllib.parse import quote

    return quote(" ".join(text.split()), safe="")


def turn_chunk_text(turn_id: str, index: int) -> str:
    entry = _turns.get(turn_id)
    return entry["chunks"][index] if entry and 0 <= index < len(entry["chunks"]) else ""


async def speech_chunk(device_id: str, turn_id: str, index: int) -> bytes:
    entry = _turns.get(turn_id)
    if entry is None or entry["device"] != device_id:
        raise HTTPException(status_code=404, detail="その返事の読み上げはもうありません")
    if not 0 <= index < len(entry["chunks"]):
        raise HTTPException(status_code=404, detail="読み上げの区切りがありません")
    task = _start(entry, index)
    _start(entry, index + 1)        # 次の区切りを先に作っておく（機器が鳴らしている間に合成する）
    assert task is not None
    return await task
