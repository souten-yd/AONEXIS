"""コンパニオン機器（M5Stack StopWatch）の口: app/companion/*。

目的:
- 組み付け: 6 桁の番号は 1 回・10 分だけ。番号の誤りが続くと全体で止まる（総当たりの防止）。鍵は 1 度だけ返し、DB には sha256 だけ。
- 鍵の範囲: 機器の鍵は /companion/device/* だけ。通常の API（会話の一覧・設定・ファイル・端末）には通らない。期限切れ・取り消しは 401。
- 話す: 録音 → 文字 → アシスタント → 返事と読み上げの区切り。機器の会話は機器ごとで、秘密の印が付いた会話は機器へ返さない。
- 守り: 機器の会話はアシスタントの会話の本体を使い、行き先はローカルだけ（offline.local_target を通る）。
- 状態: ホームの要約を再利用した小さな要約（要対応の数・実行中の仕事・最後の返事）。
評価: 上の各点を API で確かめる（ASR・LLM・TTS は模擬。実機・実モデルは PR に記録）。
対象: route:ui-api-companion, route:companion-device, file:backend/app/companion/service.py, file:backend/app/companion/talk.py
根拠: 2026-12-05 利用者「ControlDeck のコンパニオンを作って M5 StopWatch に入れたい」。機器は LAN の外に持ち出せる小さな端末で、
鍵が盗まれても被害を会話と音声に閉じ、取り消せることが要る。
"""
from __future__ import annotations

import io
import json
import uuid
import wave
from datetime import timedelta

import pytest
from sqlalchemy import select

from app.companion import service, talk
from app.database import SessionLocal
from app.models import AuditLog, ChatMessage, CompanionDevice, Conversation, utcnow
from tests.conftest import CSRF_HEADERS


def _wipe():
    from app.models import CompanionPairing

    with SessionLocal() as db:
        for model in (CompanionDevice, CompanionPairing):
            for row in db.execute(select(model)).scalars():
                db.delete(row)
        db.commit()


@pytest.fixture(autouse=True)
def _reset():
    service.reset_failures()
    from app.security.rate_limit import api_rate_limiter

    api_rate_limiter.clear()
    talk._turns.clear()
    _wipe()
    yield
    service.reset_failures()
    _wipe()


@pytest.fixture()
def fake_pipeline(monkeypatch):
    calls = {"said": []}

    async def transcribe(wav):
        return {"text": "今日の予定は", "language": "ja"}

    async def send(conv_id, user_id, said):
        """アシスタントの会話の本体（_start_send）の代わり。発言と回答を会話へ書く（本体の経路は別の試験で通す）。"""
        calls["said"].append(said)
        calls["conv"] = conv_id
        mode = calls.get("mode", "done")
        with SessionLocal() as db:
            db.add(ChatMessage(id=uuid.uuid4().hex[:16], conversation_id=conv_id, role="user", content=said, status="completed"))
            row = ChatMessage(id=uuid.uuid4().hex[:16], conversation_id=conv_id, role="assistant", model="local-test",
                              content="予定は特にありません。ゆっくりしてください。" if mode == "done" else "",
                              status="completed" if mode == "done" else "generating")
            if mode == "approval":
                row.meta_json = json.dumps({"mode": "code", "permissions": [
                    {"id": "per_1", "status": "pending", "action": "edit", "resources": ["/tmp/x.txt"]}]})
            db.add(row)
            db.commit()
            calls["assistant"] = row.id
            return row.id

    async def synth(text, *_args, **_kw):
        return b"\x01\x00" * 100

    monkeypatch.setattr(talk, "transcribe", transcribe)
    monkeypatch.setattr(talk, "send", send)
    monkeypatch.setattr(talk, "tts_ready", lambda: True)
    monkeypatch.setattr(talk, "synthesize_pcm", synth)
    return calls


def _pair(admin_client, name="テスト機"):
    code = admin_client.post("/api/v1/companion/pairing-codes", headers=CSRF_HEADERS).json()["code"]
    r = admin_client.post("/api/v1/companion/device/pair", json={"code": code, "name": name, "firmware": "t1"})
    assert r.status_code == 201, r.text
    return r.json()


def _auth(key):
    return {"Authorization": f"Bearer {key}"}


def _pcm(seconds=1.0):
    return b"\x00\x01" * int(16000 * seconds)


def test_pairing_code_is_six_digits_once_and_key_is_hashed(admin_client):
    code = admin_client.post("/api/v1/companion/pairing-codes", headers=CSRF_HEADERS).json()
    assert len(code["code"]) == 6 and code["code"].isdigit() and code["expires_in"] == 600
    r = admin_client.post("/api/v1/companion/device/pair", json={"code": code["code"], "name": "A"})
    key = r.json()["key"]
    assert key.startswith("cdk_")
    again = admin_client.post("/api/v1/companion/device/pair", json={"code": code["code"], "name": "B"})
    assert again.status_code == 403
    with SessionLocal() as db:
        row = db.get(CompanionDevice, r.json()["device_id"])
        assert key not in row.key_hash and len(row.key_hash) == 64
        actions = [a.action for a in db.execute(select(AuditLog)).scalars().all()]
    assert "companion.code.issue" in actions and "companion.pair" in actions


def test_expired_code_is_refused(admin_client):
    code = admin_client.post("/api/v1/companion/pairing-codes", headers=CSRF_HEADERS).json()["code"]
    with SessionLocal() as db:
        from app.models import CompanionPairing

        for row in db.execute(select(CompanionPairing)).scalars():
            row.expires_at = utcnow() - timedelta(seconds=1)
        db.commit()
    assert admin_client.post("/api/v1/companion/device/pair", json={"code": code}).status_code == 403


def test_wrong_codes_lock_pairing_for_everyone(admin_client):
    good = admin_client.post("/api/v1/companion/pairing-codes", headers=CSRF_HEADERS).json()["code"]
    bad = "000000" if good != "000000" else "111111"
    for _ in range(service.MAX_FAILURES):
        assert admin_client.post("/api/v1/companion/device/pair", json={"code": bad}).status_code == 403
    locked = admin_client.post("/api/v1/companion/device/pair", json={"code": good})
    assert locked.status_code == 429 and "Retry-After" in locked.headers


def test_device_key_cannot_use_normal_api(admin_client, fake_pipeline):
    key = _pair(admin_client)["key"]
    from fastapi.testclient import TestClient

    from app.main import app

    with TestClient(app) as bare:      # Cookie の無いクライアント。機器の鍵だけを持つ
        assert bare.get("/api/v1/companion/device/status", headers=_auth(key)).status_code == 200
        for path in ("/api/v1/chat/conversations", "/api/v1/home/summary", "/api/v1/speech/engines",
                     "/api/v1/companion/devices"):
            assert bare.get(path, headers=_auth(key)).status_code == 401, path
        assert bare.post("/api/v1/companion/pairing-codes", headers={**_auth(key), **CSRF_HEADERS}).status_code == 401
        assert bare.get("/api/v1/companion/device/status").status_code == 401
        assert bare.get("/api/v1/companion/device/status", headers=_auth("cdk_wrong")).status_code == 401


def test_revoked_and_expired_keys_are_refused(admin_client):
    paired = _pair(admin_client)
    key = paired["key"]
    assert admin_client.get("/api/v1/companion/device/status", headers=_auth(key)).status_code == 200
    expired = _pair(admin_client, "期限")
    with SessionLocal() as db:
        db.get(CompanionDevice, expired["device_id"]).expires_at = utcnow() - timedelta(seconds=1)
        db.commit()
    assert admin_client.get("/api/v1/companion/device/status", headers=_auth(expired["key"])).status_code == 401
    r = admin_client.delete(f"/api/v1/companion/devices/{paired['device_id']}", headers=CSRF_HEADERS)
    assert r.status_code == 204
    assert admin_client.get("/api/v1/companion/device/status", headers=_auth(key)).status_code == 401
    states = {d["id"]: d["state"] for d in admin_client.get("/api/v1/companion/devices").json()["devices"]}
    # 取り消した機器は既定の一覧に出さない（行は残り、include_revoked で読める）。期限切れは出す
    assert paired["device_id"] not in states and states[expired["device_id"]] == "expired"
    states = {d["id"]: d["state"] for d in admin_client.get("/api/v1/companion/devices?include_revoked=true").json()["devices"]}
    assert states[paired["device_id"]] == "revoked"
    with SessionLocal() as db:
        assert "companion.revoke" in [a.action for a in db.execute(select(AuditLog)).scalars()]


def test_revoke_and_pairing_need_csrf_header(admin_client):
    assert admin_client.post("/api/v1/companion/pairing-codes").status_code == 403


def test_talk_runs_asr_assistant_and_returns_speech_chunks(admin_client, fake_pipeline):
    key = _pair(admin_client)["key"]
    r = admin_client.post("/api/v1/companion/device/talk", content=_pcm(), headers={**_auth(key), "content-type": "application/octet-stream"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["said"] == "今日の予定は" and "予定は" in body["reply"] and body["chunks"] >= 1 and body["speech"]
    pcm = admin_client.get(f"/api/v1/companion/device/turns/{body['turn']}/speech/0", headers=_auth(key))
    assert pcm.status_code == 200 and pcm.headers["x-sample-rate"] == "24000" and len(pcm.content) == 200
    from urllib.parse import unquote
    assert unquote(pcm.headers["x-chunk-text"]) and unquote(pcm.headers["x-chunk-text"]) in body["reply"].replace(" ", "")  # 字幕は読み上げる区切りと同じ文字
    assert admin_client.get(f"/api/v1/companion/device/turns/{body['turn']}/speech/99", headers=_auth(key)).status_code == 404
    hist = admin_client.get("/api/v1/companion/device/history", headers=_auth(key)).json()["messages"]
    assert [m["role"] for m in hist[-2:]] == ["user", "assistant"]
    status = admin_client.get("/api/v1/companion/device/status", headers=_auth(key)).json()
    assert status["last_reply"].startswith("予定は") and status["speech"] is True and "attention" in status
    with SessionLocal() as db:
        talks = [a for a in db.execute(select(AuditLog).where(AuditLog.action == "companion.talk")).scalars()]
        assert talks and "今日の予定" not in talks[-1].metadata_json     # 話した内容は監査に入れない


def test_other_device_cannot_fetch_speech(admin_client, fake_pipeline):
    a, b = _pair(admin_client, "A")["key"], _pair(admin_client, "B")["key"]
    turn = admin_client.post("/api/v1/companion/device/ask", json={"text": "こんにちは"}, headers=_auth(a)).json()["turn"]
    assert admin_client.get(f"/api/v1/companion/device/turns/{turn}/speech/0", headers=_auth(b)).status_code == 404


def test_wav_and_raw_pcm_are_accepted_and_bad_recordings_refused(admin_client, fake_pipeline):
    key = _pair(admin_client)["key"]
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(_pcm())
    ok = admin_client.post("/api/v1/companion/device/talk", content=buf.getvalue(), headers={**_auth(key), "content-type": "audio/wav"})
    assert ok.status_code == 200
    assert admin_client.post("/api/v1/companion/device/talk", content=b"\x00" * 100, headers=_auth(key)).status_code == 422
    assert admin_client.post("/api/v1/companion/device/talk", content=b"\x00" * (talk.MAX_PCM_BYTES + 10_000),
                             headers=_auth(key)).status_code == 413


def test_confidential_conversation_is_continued_on_the_device_but_stays_local(admin_client, fake_pipeline, monkeypatch):
    """利用者 2026-12-05「ウォッチコンパニオンは秘密情報を渡していい」: 秘密の印が付いた会話も機器へ返し、続ける。行き先はローカルのまま。"""
    paired = _pair(admin_client)
    key = paired["key"]
    admin_client.post("/api/v1/companion/device/ask", json={"text": "覚えて: 試験の言葉"}, headers=_auth(key))
    with SessionLocal() as db:
        conv_id = db.get(CompanionDevice, paired["device_id"]).conversation_id
        db.get(Conversation, conv_id).confidential_at = utcnow()
        db.commit()
    hist = admin_client.get("/api/v1/companion/device/history", headers=_auth(key)).json()["messages"]
    assert any("試験の言葉" in m["text"] for m in hist)
    admin_client.post("/api/v1/companion/device/ask", json={"text": "次の話"}, headers=_auth(key))
    assert fake_pipeline["said"][-1] == "次の話" and fake_pipeline["conv"] == conv_id      # 同じ会話で続ける（本体が履歴を文脈にする）
    with SessionLocal() as db:
        assert db.get(CompanionDevice, paired["device_id"]).conversation_id == conv_id   # 会話は替えない
        assert db.get(Conversation, conv_id).confidential_at is not None


def test_history_is_the_same_conversation_as_the_assistant_screen(admin_client, fake_pipeline):
    """機器の会話はアシスタントの画面と同じ会話（2026-12-05 利用者「AIアシスタントと同等の機能」）。画面で足した発言も履歴に出る。"""
    paired = _pair(admin_client)
    key = paired["key"]
    admin_client.post("/api/v1/companion/device/ask", json={"text": "一つ目"}, headers=_auth(key))
    with SessionLocal() as db:
        conv_id = db.get(CompanionDevice, paired["device_id"]).conversation_id
        db.add(ChatMessage(id="x" * 16, conversation_id=conv_id, role="user", content="持ち主が PC から足した発言", status="completed"))
        db.commit()
    texts = [m["text"] for m in admin_client.get("/api/v1/companion/device/history", headers=_auth(key)).json()["messages"]]
    assert "持ち主が PC から足した発言" in texts and "一つ目" in texts


def test_split_sentences_and_clean_reply():
    chunks = talk.split_sentences("こんにちは。今日はいい天気ですね！" + "あ" * 130 + "。")
    assert 1 <= len(chunks) <= talk.MAX_CHUNKS and all(len(c) <= 100 for c in chunks)
    assert "```" not in talk.clean_reply("前\n```code```\n後")


def test_status_works_without_tts(admin_client, monkeypatch):
    key = _pair(admin_client)["key"]
    monkeypatch.setattr(talk, "tts_ready", lambda: False)
    body = admin_client.get("/api/v1/companion/device/status", headers=_auth(key)).json()
    assert body["speech"] is False and isinstance(body["now"], int) and body["jobs_running"] >= 0


# ---------------------------------------------------------------- OTA


def _image(size=70_000):
    return b"\xe9" + b"\x01" * (size - 1)


@pytest.fixture()
def fw_dir(monkeypatch, tmp_path):
    from app.companion import firmware

    monkeypatch.setattr(firmware, "root", lambda: tmp_path / "fw")
    return tmp_path


def test_publish_firmware_validates_and_is_admin_only(admin_client, fw_dir):
    h = {**CSRF_HEADERS, "content-type": "application/octet-stream"}
    assert admin_client.put("/api/v1/companion/firmware?version=0.2.0", content=b"\x00" * 70_000, headers=h).status_code == 422
    assert admin_client.put("/api/v1/companion/firmware?version=abc", content=_image(), headers=h).status_code == 422
    assert admin_client.put("/api/v1/companion/firmware?version=0.2.0", content=b"\xe9" * 10, headers=h).status_code == 422
    ok = admin_client.put("/api/v1/companion/firmware?version=0.2.0", content=_image(), headers=h)
    assert ok.status_code == 200 and len(ok.json()["latest"]["sha256"]) == 64
    assert admin_client.put("/api/v1/companion/firmware?version=0.1.0", content=_image(), headers=h).status_code == 409
    assert admin_client.get("/api/v1/companion/firmware").json()["latest"]["version"] == "0.2.0"
    # 機器の鍵では登録も一覧もできない
    from fastapi.testclient import TestClient

    from app.main import app

    key = _pair(admin_client)["key"]
    with TestClient(app) as bare:
        assert bare.put("/api/v1/companion/firmware?version=0.3.0", content=_image(), headers={**_auth(key), **CSRF_HEADERS}).status_code == 401


def test_device_sees_newer_firmware_downloads_it_and_manual_update_sets_force(admin_client, fw_dir):
    h = {**CSRF_HEADERS, "content-type": "application/octet-stream"}
    paired = _pair(admin_client)
    key = paired["key"]
    status = admin_client.get("/api/v1/companion/device/status", headers={**_auth(key), "X-Firmware": "0.1.0"}).json()
    assert status["firmware"] is None                                    # 置き場が空
    data = _image()
    admin_client.put("/api/v1/companion/firmware?version=0.2.0", content=data, headers=h)
    status = admin_client.get("/api/v1/companion/device/status", headers={**_auth(key), "X-Firmware": "0.1.0"}).json()
    fw = status["firmware"]
    assert fw["version"] == "0.2.0" and fw["force"] is False and fw["size"] == len(data)
    got = admin_client.get("/api/v1/companion/device/firmware/bin", headers=_auth(key))
    assert got.status_code == 200 and got.content == data and got.headers["x-sha256"] == fw["sha256"]
    # 手動の更新
    assert admin_client.post(f"/api/v1/companion/devices/{paired['device_id']}/update", headers=CSRF_HEADERS).status_code == 202
    assert admin_client.get("/api/v1/companion/device/status", headers={**_auth(key), "X-Firmware": "0.1.0"}).json()["firmware"]["force"] is True
    listed = admin_client.get("/api/v1/companion/devices").json()["devices"][0]
    assert listed["firmware"] == "0.1.0" and listed["update_requested"] is True
    # 更新が済んだ（機器が新しい版を名乗った）ら、要求は消え、通知も無くなる
    done = admin_client.get("/api/v1/companion/device/status", headers={**_auth(key), "X-Firmware": "0.2.0"}).json()
    assert done["firmware"] is None
    assert admin_client.get("/api/v1/companion/devices").json()["devices"][0]["update_requested"] is False
    assert admin_client.post(f"/api/v1/companion/devices/{paired['device_id']}/update", headers=CSRF_HEADERS).status_code == 409
    with SessionLocal() as db:
        actions = [a.action for a in db.execute(select(AuditLog)).scalars()]
    assert {"companion.firmware.publish", "companion.firmware.download", "companion.firmware.request"} <= set(actions)


def test_update_request_needs_a_published_firmware(admin_client, fw_dir):
    paired = _pair(admin_client)
    assert admin_client.post(f"/api/v1/companion/devices/{paired['device_id']}/update", headers=CSRF_HEADERS).status_code == 409


def test_version_compare():
    from app.companion import firmware

    assert firmware.is_newer("0.10.0", "0.9.9") and not firmware.is_newer("0.2.0", "0.2.0") and firmware.is_newer("0.2.0", "")
    assert not firmware.is_newer("0.1.0", "0.2.0")


# ---------------------------------------------------------------- 診断・画面の写し


@pytest.fixture()
def diag_dir(monkeypatch, tmp_path):
    from app.companion import diag

    monkeypatch.setattr(diag, "_root", lambda: tmp_path / "companion")
    return tmp_path


def test_device_diag_is_stored_filtered_and_read_by_one_function(admin_client, diag_dir):
    from app.companion import diag

    paired = _pair(admin_client)
    key = paired["key"]
    report = {"fw": "0.3.0", "uptime_s": 120, "reset": "poweron", "battery": {"mv": 3900, "pct": 80, "charging": False},
              "wifi": {"rssi": -60, "fail": 1}, "mem": {"heap": 100000, "psram": 7000000}, "errors": [{"t": 5, "m": "x" * 500}],
              "wifi_password": "secret", "key": "cdk_leak"}
    r = admin_client.post("/api/v1/companion/device/diag", json=report, headers=_auth(key))
    assert r.status_code == 202
    got = admin_client.get(f"/api/v1/companion/devices/{paired['device_id']}/diag").json()
    assert got["summary"]["battery_pct"] == 80 and got["summary"]["rssi"] == -60 and got["count"] == 1
    assert "wifi_password" not in str(got) and "cdk_leak" not in str(got)
    assert len(got["reports"][0]["errors"][0]["m"]) <= 160
    assert diag.read_device(paired["device_id"])["summary"] == got["summary"]        # 司令塔と画面は同じ関数
    for i in range(diag.KEEP + 5):
        admin_client.post("/api/v1/companion/device/diag", json={"fw": f"0.0.{i}"}, headers=_auth(key))
    assert diag.read_device(paired["device_id"], 100)["count"] == diag.KEEP
    assert admin_client.post("/api/v1/companion/device/diag", content=b"[1]", headers=_auth(key)).status_code == 422
    assert admin_client.post("/api/v1/companion/device/diag", content=b"x" * 20000, headers=_auth(key)).status_code == 413


def test_screenshot_request_flow_is_admin_only_and_unrequested_upload_refused(admin_client, diag_dir):
    paired = _pair(admin_client)
    key, did = paired["key"], paired["device_id"]
    png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 100
    h = {**_auth(key), "content-type": "image/png"}
    assert admin_client.post("/api/v1/companion/device/screenshot", content=png, headers=h).status_code == 409
    assert admin_client.get(f"/api/v1/companion/devices/{did}/screenshot").status_code == 404
    assert admin_client.get("/api/v1/companion/device/status", headers=_auth(key)).json()["shot_requested"] is False
    assert admin_client.post(f"/api/v1/companion/devices/{did}/screenshot", headers=CSRF_HEADERS).status_code == 202
    assert admin_client.get("/api/v1/companion/device/status", headers=_auth(key)).json()["shot_requested"] is True
    assert admin_client.post("/api/v1/companion/device/screenshot", content=b"notpng" * 10, headers=h).status_code == 422
    assert admin_client.post("/api/v1/companion/device/screenshot", content=png, headers=h).status_code == 201
    assert admin_client.get("/api/v1/companion/device/status", headers=_auth(key)).json()["shot_requested"] is False
    shot = admin_client.get(f"/api/v1/companion/devices/{did}/screenshot")
    assert shot.status_code == 200 and shot.content == png and shot.headers["content-type"] == "image/png"
    from fastapi.testclient import TestClient

    from app.main import app

    with TestClient(app) as bare:      # 機器の鍵では診断も写しも読めない
        assert bare.get(f"/api/v1/companion/devices/{did}/screenshot", headers=_auth(key)).status_code == 401
        assert bare.get(f"/api/v1/companion/devices/{did}/diag", headers=_auth(key)).status_code == 401


def test_diag_rejects_path_like_device_ids(admin_client, diag_dir):
    assert admin_client.get("/api/v1/companion/devices/..%2Fx/diag").status_code in (404, 422)


# ---------------------------------------------------------------- 承認・時間（アシスタントの本体は send の模擬。本体の経路は test_companion_assistant_path.py）


@pytest.fixture()
def approvals(monkeypatch):
    """OpenCode の許可の答え（reply_opencode_permission）を記録する模擬。答えたら回答が終わる。"""
    from app.workflows import chat_persist

    seen: list[tuple] = []

    async def reply(conv_id, message_id, request_id, decision, user_id):
        seen.append((message_id, request_id, decision, user_id))
        with SessionLocal() as db:
            row = db.get(ChatMessage, message_id)
            row.status, row.content, row.meta_json = "completed", "直しました。", "{}"
            db.commit()

    monkeypatch.setattr(chat_persist, "reply_opencode_permission", reply)
    return seen


def test_approval_is_not_run_without_the_owner_saying_yes(admin_client, fake_pipeline, approvals):
    """承認の要る操作は、機器の「はい」「ボタン」が無ければ実行されない。聞き違い（はい以外の文）も承認にしない。"""
    key = _pair(admin_client)["key"]
    fake_pipeline["mode"] = "approval"
    first = admin_client.post("/api/v1/companion/device/ask", json={"text": "ファイルを直して"}, headers=_auth(key)).json()
    assert first["state"] == "approval" and first["approval"]["id"] == "per_1" and "よいですか" in first["reply"] or "実行してよいですか" in first["reply"]
    assert approvals == []
    # 別の話・「はい」を含む文は承認にならない（同じ承認待ちが返る）
    for said in ("今日の天気は", "はい、でもやめたい気もする"):
        again = admin_client.post("/api/v1/companion/device/ask", json={"text": said}, headers=_auth(key)).json()
        assert again["state"] == "approval"
    assert approvals == [] and fake_pipeline["said"] == ["ファイルを直して"]       # 新しい発言として送られてもいない
    status = admin_client.get("/api/v1/companion/device/status", headers=_auth(key)).json()
    assert status["unread"]["pending"] is True and status["unread"]["approval"]["id"] == "per_1"
    yes = admin_client.post("/api/v1/companion/device/ask", json={"text": "はい"}, headers=_auth(key)).json()
    assert approvals == [(fake_pipeline["assistant"], "per_1", "once", approvals[0][3])]
    assert yes["state"] == "done" and "直しました" in yes["reply"]


def test_device_button_approves_or_rejects_and_stale_ids_are_refused(admin_client, fake_pipeline, approvals):
    key = _pair(admin_client)["key"]
    fake_pipeline["mode"] = "approval"
    admin_client.post("/api/v1/companion/device/ask", json={"text": "消して"}, headers=_auth(key))
    assert admin_client.post("/api/v1/companion/device/approve", json={"id": "per_old", "decision": "yes"}, headers=_auth(key)).status_code == 409
    assert admin_client.post("/api/v1/companion/device/approve", json={"id": "per_1", "decision": "always"}, headers=_auth(key)).status_code == 422
    r = admin_client.post("/api/v1/companion/device/approve", json={"id": "per_1", "decision": "no"}, headers=_auth(key))
    assert r.status_code == 200 and approvals[-1][2] == "reject"
    # 答え済みの承認は二度と実行できない
    assert admin_client.post("/api/v1/companion/device/approve", json={"id": "per_1", "decision": "yes"}, headers=_auth(key)).status_code == 409


def test_yes_no_words_are_exact():
    assert talk.yes_no("はい。") == "yes" and talk.yes_no("お願いします") == "yes" and talk.yes_no("いいえ") == "no"
    assert talk.yes_no("やめて") == "no" and talk.yes_no("はい、天気も教えて") is None and talk.yes_no("") is None


def test_long_job_is_accepted_then_finishes_in_background_and_shows_unread(admin_client, fake_pipeline, monkeypatch):
    """40 秒で終わらない仕事は「受け付けました」で返し（時計は 65 秒で切れる）、終わったら履歴と status の印に出る。"""
    monkeypatch.setattr(talk, "WAIT_SECONDS", 0.4)
    paired = _pair(admin_client)
    key = paired["key"]
    fake_pipeline["mode"] = "generating"
    r = admin_client.post("/api/v1/companion/device/ask", json={"text": "深く調べて"}, headers=_auth(key)).json()
    assert r["state"] == "accepted" and "受け付けました" in r["reply"]
    st = admin_client.get("/api/v1/companion/device/status", headers=_auth(key)).json()["unread"]
    assert st == {"ready": False, "pending": True, "approval": None}
    # 続けて話しても二重に送らない
    busy = admin_client.post("/api/v1/companion/device/ask", json={"text": "まだ？"}, headers=_auth(key)).json()
    assert "まだ続いて" in busy["reply"] and fake_pipeline["said"] == ["深く調べて"]
    assert admin_client.post("/api/v1/companion/device/result", headers=_auth(key)).json()["reply"] == "まだ続いています。"
    with SessionLocal() as db:        # 裏の仕事が終わった
        row = db.get(ChatMessage, fake_pipeline["assistant"])
        row.status, row.content = "completed", "調べた結果です。" + "詳しい説明。" * 60
        db.commit()
    st = admin_client.get("/api/v1/companion/device/status", headers=_auth(key)).json()["unread"]
    assert st["ready"] is True
    done = admin_client.post("/api/v1/companion/device/result", headers=_auth(key)).json()
    assert done["state"] == "done" and done["reply"].startswith("調べた結果です") and talk.MORE_TEXT in done["reply"] and len(done["reply"]) < 260
    assert admin_client.get("/api/v1/companion/device/status", headers=_auth(key)).json()["unread"]["ready"] is False
    assert admin_client.post("/api/v1/companion/device/result", headers=_auth(key)).status_code == 404
    hist = [m["text"] for m in admin_client.get("/api/v1/companion/device/history", headers=_auth(key)).json()["messages"]]
    assert any("調べた結果です" in t for t in hist)         # 全文は会話の履歴（アシスタントの画面と同じ会話）に残る


# ---------------------------------------------------------------- 時計のアプリの目録・GitHub Release の取り込み


def _release(app_repo, data, *, digest="ok", manifest_sha="ok", mid=None, prerelease=False, name="chaoswatch-launcher.bin", file=None):
    import hashlib

    sha = hashlib.sha256(data).hexdigest()
    base = f"https://github.com/{app_repo}/releases/download/v1.2.3"
    assets = [{"name": name, "browser_download_url": f"{base}/{name}",
               **({"digest": "sha256:" + (sha if digest == "ok" else "0" * 64)} if digest else {})},
              {"name": "manifest.json", "browser_download_url": f"{base}/manifest.json"}]
    manifest = {"id": mid or "chaoswatch", "version": "1.2.3", "sha256": sha if manifest_sha == "ok" else "f" * 64, **({"file": file} if file else {})}
    files = {f"{base}/{name}": data, f"{base}/manifest.json": json.dumps(manifest).encode(),
             f"https://api.github.com/repos/{app_repo}/releases/latest":
                 json.dumps({"tag_name": "v1.2.3", "name": "1.2.3 の Release", "prerelease": prerelease, "assets": assets}).encode()}
    return files


@pytest.fixture()
def fake_github(monkeypatch, fw_dir):
    from app.companion import apps

    state = {"files": {}, "urls": []}

    def fetch(url, hosts, limit):
        state["urls"].append(url)
        return state["files"][url]

    monkeypatch.setattr(apps, "fetch", fetch)
    return state


def test_apps_import_splashbox(admin_client, fake_github):
    """SplashBox（水とおもちゃの箱）も ChaosWatch と同じ形（<id>-launcher.bin と manifest.json）で取り込めて、機器の目録に出る。
    目的: 目録の表に足しただけで、取り込みの照合（repo・id・sha256）を通ることを確かめる。"""
    h = CSRF_HEADERS
    key = _pair(admin_client)["key"]
    data = _image(700_000)
    fake_github["files"] = _release("souten-yd/SplashBox", data, mid="splashbox", name="splashbox-launcher.bin",
                                    file="splashbox-launcher.bin")
    got = admin_client.post("/api/v1/companion/apps/splashbox/import", headers=h)
    assert got.status_code == 200 and got.json()["latest"]["version"] == "1.2.3"
    assert all("souten-yd/SplashBox" in u for u in fake_github["urls"])
    apps_ = admin_client.get("/api/v1/companion/device/apps", headers=_auth(key)).json()["apps"]
    assert [a["id"] for a in apps_] == ["splashbox"] and apps_[0]["name"] == "SplashBox"
    # 別のアプリの Release（id が違う）は取り込まない
    fake_github["files"] = _release("souten-yd/SplashBox", data, mid="chaoswatch", name="splashbox-launcher.bin")
    assert admin_client.post("/api/v1/companion/apps/splashbox/import", headers=h).status_code == 422


def test_apps_import_catalog_and_device_download(admin_client, fake_github):
    h = CSRF_HEADERS
    key = _pair(admin_client)["key"]
    data = _image(800_000)
    assert admin_client.get("/api/v1/companion/device/apps", headers=_auth(key)).json() == {"apps": [], "updating": False}
    fake_github["files"] = _release("souten-yd/ChaosWatch", data)
    got = admin_client.post("/api/v1/companion/apps/chaoswatch/import", headers=h)
    assert got.status_code == 200 and got.json()["latest"]["version"] == "1.2.3"
    assert all(u.startswith("https://api.github.com/repos/souten-yd/ChaosWatch/") or "/souten-yd/ChaosWatch/" in u for u in fake_github["urls"])
    apps_ = admin_client.get("/api/v1/companion/device/apps", headers=_auth(key)).json()["apps"]
    assert [a["id"] for a in apps_] == ["chaoswatch"] and apps_[0]["size"] == len(data)
    assert apps_[0]["url"] == "/api/v1/companion/device/apps/chaoswatch/bin" and apps_[0]["min_launcher"] and apps_[0]["notes"]
    # 時計は Accept-Encoding を送らない（gzip を受けるクライアントには SelectiveGZip が Content-Length を外す）
    bin_ = admin_client.get("/api/v1/companion/device/apps/chaoswatch/bin", headers={**_auth(key), "Accept-Encoding": "identity"})
    assert bin_.headers["content-length"] == str(len(data))      # ランチャーは Content-Length が無いと拒否する
    assert bin_.content == data and bin_.headers["x-sha256"] == apps_[0]["sha256"]
    # 画面の一覧
    ui = {a["id"]: a for a in admin_client.get("/api/v1/companion/apps").json()["apps"]}
    assert ui["chaoswatch"]["latest"]["version"] == "1.2.3" and ui["launcher"]["importable"] is False
    # companion の古い口は別のまま（kind 省略）
    assert admin_client.get("/api/v1/companion/device/firmware", headers=_auth(key)).json()["latest"] is None
    actions = {r.action for r in _audit_rows()}
    assert {"companion.app.import", "companion.firmware.download"} <= actions


def _audit_rows():
    with SessionLocal() as db:
        return db.execute(select(AuditLog)).scalars().all()


def test_apps_import_rejects_unlisted_and_mismatch(admin_client, fake_github):
    h = CSRF_HEADERS
    assert admin_client.post("/api/v1/companion/apps/evil/import", headers=h).status_code == 422
    assert admin_client.post("/api/v1/companion/apps/launcher/import", headers=h).status_code == 422   # repo なし（記録のみ）
    data = _image(300_000)
    for kw in ({"digest": "bad"}, {"manifest_sha": "bad"}, {"digest": None, "manifest_sha": "bad"}, {"mid": "other"}, {"prerelease": True}):
        fake_github["files"] = _release("souten-yd/ChaosWatch", data, **kw)
        assert admin_client.post("/api/v1/companion/apps/chaoswatch/import", headers=h).status_code == 422, kw
    from app.companion import firmware

    assert firmware.info("chaoswatch") is None                       # 照合に失敗したら登録しない
    # 資産が別の repo の URL なら取りに行かない
    files = _release("souten-yd/ChaosWatch", data)
    files = {k.replace("souten-yd/ChaosWatch/releases/download", "evil/x/releases/download"): v for k, v in files.items()}
    files["https://api.github.com/repos/souten-yd/ChaosWatch/releases/latest"] = json.dumps(
        {"tag_name": "v1.2.3", "assets": [{"name": "firmware.bin", "digest": "sha256:" + "0" * 64,
                                           "browser_download_url": "https://github.com/evil/x/releases/download/v1/firmware.bin"}]}).encode()
    fake_github["files"] = files
    assert admin_client.post("/api/v1/companion/apps/chaoswatch/import", headers=h).status_code == 422
    # 単体用の firmware.bin しか無い Release（manifest あり）は取らない
    fake_github["files"] = _release("souten-yd/ChaosWatch", data, name="firmware.bin")
    assert admin_client.post("/api/v1/companion/apps/chaoswatch/import", headers=h).status_code == 422
    assert firmware.info("chaoswatch") is None


def test_apps_import_manifest_file_name(admin_client, fake_github):
    fake_github["files"] = _release("souten-yd/ChaosWatch", _image(300_000), name="custom-l.bin", file="custom-l.bin")
    assert admin_client.post("/api/v1/companion/apps/chaoswatch/import", headers=CSRF_HEADERS).status_code == 200
    fake_github["files"] = _release("souten-yd/ChaosWatch", _image(300_000), file="../x.bin")
    assert admin_client.post("/api/v1/companion/apps/chaoswatch/import", headers=CSRF_HEADERS).status_code == 422


def test_apps_need_device_key_and_admin(admin_client, fake_github):
    assert admin_client.get("/api/v1/companion/device/apps", headers={"Authorization": "Bearer cdk_nope"}).status_code == 401
    assert admin_client.get("/api/v1/companion/device/apps/chaoswatch/bin", headers={"Authorization": "Bearer cdk_nope"}).status_code == 401
    key = _pair(admin_client)["key"]
    assert admin_client.get("/api/v1/companion/device/apps/chaoswatch/bin", headers=_auth(key)).status_code == 404
    assert admin_client.get("/api/v1/companion/device/apps/launcher/bin", headers=_auth(key)).status_code == 404
    from fastapi.testclient import TestClient

    from app.main import app

    with TestClient(app) as bare:
        assert bare.post("/api/v1/companion/apps/chaoswatch/import", headers={**_auth(key), **CSRF_HEADERS}).status_code == 401


def test_publish_kind_is_separate_and_old_default_unchanged(admin_client, fw_dir):
    h = CSRF_HEADERS
    assert admin_client.put("/api/v1/companion/firmware?version=0.2.0", content=_image(), headers=h).status_code == 200
    assert admin_client.put("/api/v1/companion/firmware?version=0.1.0&kind=launcher", content=_image(), headers=h).status_code == 200
    assert admin_client.put("/api/v1/companion/firmware?version=0.1.0&kind=nope", content=_image(), headers=h).status_code == 422
    assert admin_client.get("/api/v1/companion/firmware").json()["latest"]["version"] == "0.2.0"
    assert (fw_dir / "fw" / "m5-stopwatch.bin").is_file() and (fw_dir / "fw" / "launcher.bin").is_file()
    key = _pair(admin_client)["key"]
    ids = [a["id"] for a in admin_client.get("/api/v1/companion/device/apps", headers=_auth(key)).json()["apps"]]
    assert ids == ["companion"]                                                                          # launcher は配らない


def test_diag_keeps_launcher_keys(admin_client):
    from app.companion import diag

    clean = diag.sanitize({"kind": "launcher", "slots": ["companion|0.5.0", ""], "ledger": {"try": 2, "ok": 2}, "evil": 1, "fw": "0.1.0",
                            "ui": {"frame_ms": 30, "push_ms": 9, "max_ms": 80, "frames": 100, "rain": 1, "rain_cfg": 2, "talk_view": 0},
                            "status_calls": {"tries": 5, "ok": 4, "net_fail": 1, "fail": 0, "last_try_s_ago": 3, "last_ok_s_ago": 9}})
    assert clean["ui"]["frame_ms"] == 30 and clean["status_calls"]["net_fail"] == 1
    assert clean["kind"] == "launcher" and clean["ledger"]["ok"] == 2 and "evil" not in clean and clean["fw"] == "0.1.0"


def _board_release(app_repo, sw, s3, *, app_id="chaoswatch", s3_sha=None, s3_name=None, sw_name=None, boards=True, extra=None):
    """StopWatch 用と CoreS3 用の bin を持つ Release（新しい形の manifest: 上の段は StopWatch・boards に機種ごと）。"""
    import hashlib

    base = f"https://github.com/{app_repo}/releases/download/v1.3.0"
    sw_name, s3_name = sw_name or f"{app_id}-launcher.bin", s3_name or f"{app_id}-cores3-launcher.bin"
    sha = {n: hashlib.sha256(d).hexdigest() for n, d in ((sw_name, sw), (s3_name, s3))}
    manifest = {"id": app_id, "version": "1.3.0", "size": len(sw), "sha256": sha[sw_name], "file": sw_name}
    if boards:
        manifest["boards"] = {"stopwatch": {"file": sw_name, "sha256": sha[sw_name], "size": len(sw)},
                              "cores3": {"file": s3_name, "sha256": s3_sha or sha[s3_name], "size": len(s3)}}
    files = {f"{base}/{sw_name}": sw, f"{base}/{s3_name}": s3, f"{base}/manifest.json": json.dumps(manifest).encode()}
    assets = [{"name": n, "browser_download_url": f"{base}/{n}", "digest": "sha256:" + sha[n]} for n in (sw_name, s3_name)]
    assets.append({"name": "manifest.json", "browser_download_url": f"{base}/manifest.json"})
    for n, d in (extra or {}).items():
        files[f"{base}/{n}"] = d
        assets.append({"name": n, "browser_download_url": f"{base}/{n}", "digest": "sha256:" + hashlib.sha256(d).hexdigest()})
    files[f"https://api.github.com/repos/{app_repo}/releases/latest"] = json.dumps(
        {"tag_name": "v1.3.0", "name": "1.3.0", "assets": assets}).encode()
    return files


def test_apps_per_board_catalog_and_download(admin_client, fake_github, fw_dir):
    """機種ごとの目録: CoreS3 のランチャーには CoreS3 用の bin があるアプリだけを出し、bin も機種ごとに配る。
    board を送らない古いランチャーは今までどおり StopWatch 用（URL も置き場の名前も変えない）。
    根拠: 2026-12-06 利用者「M5CoreS3 用の ChaosWatch を ControlDeck に登録しておいて。繋げた機器に対応するアプリだけ選択できるように」。
    StopWatch 用の bin を CoreS3 に入れると起動しない（画面・区画が違う）ので、機種を取り違えて配らないことが要る。"""
    h = CSRF_HEADERS
    key = _pair(admin_client)["key"]
    sw, s3 = _image(500_000), b"\xe9" + b"\x03" * 599_999
    fake_github["files"] = _board_release("souten-yd/ChaosWatch", sw, s3)
    got = admin_client.post("/api/v1/companion/apps/chaoswatch/import", headers=h)
    assert got.status_code == 200, got.text
    body = got.json()
    assert body["latest"]["board"] == "stopwatch" and set(body["boards"]) == {"stopwatch", "cores3"}
    # StopWatch 用は今までの名前、CoreS3 用は別の名前で置く
    assert (fw_dir / "fw" / "chaoswatch.bin").read_bytes() == sw and (fw_dir / "fw" / "chaoswatch-cores3.bin").read_bytes() == s3
    # コンパニオン（StopWatch だけ）も登録しておく → CoreS3 の目録には出ない
    assert admin_client.put("/api/v1/companion/firmware?version=0.5.0", content=_image(), headers=h).status_code == 200
    old = admin_client.get("/api/v1/companion/device/apps", headers=_auth(key)).json()["apps"]
    assert [a["id"] for a in old] == ["companion", "chaoswatch"]
    assert old[1]["url"] == "/api/v1/companion/device/apps/chaoswatch/bin" and old[1]["size"] == len(sw)
    assert admin_client.get("/api/v1/companion/device/apps?board=stopwatch", headers=_auth(key)).json()["apps"] == old
    s3_apps = admin_client.get("/api/v1/companion/device/apps?board=cores3", headers=_auth(key)).json()["apps"]
    assert [a["id"] for a in s3_apps] == ["chaoswatch"]
    assert s3_apps[0]["url"] == "/api/v1/companion/device/apps/chaoswatch/bin?board=cores3" and s3_apps[0]["size"] == len(s3)
    assert s3_apps[0]["board"] == "cores3" and old[1]["board"] == "stopwatch"     # ランチャーは自分の機種と違う項目を捨てる
    ident = {**_auth(key), "Accept-Encoding": "identity"}
    assert admin_client.get(s3_apps[0]["url"], headers=ident).content == s3
    assert admin_client.get("/api/v1/companion/device/apps/chaoswatch/bin", headers=ident).content == sw
    assert admin_client.get("/api/v1/companion/device/apps/companion/bin?board=cores3", headers=_auth(key)).status_code == 404
    # 知らない機種には何も配らない
    assert admin_client.get("/api/v1/companion/device/apps?board=nope", headers=_auth(key)).json() == {"apps": [], "updating": False}
    assert admin_client.get("/api/v1/companion/device/apps/chaoswatch/bin?board=nope", headers=_auth(key)).status_code == 404
    # 画面の一覧は機種ごとの版（コンパニオンは CoreS3 の欄を持たない）
    ui = {a["id"]: a for a in admin_client.get("/api/v1/companion/apps").json()["apps"]}
    assert ui["chaoswatch"]["boards"]["cores3"]["version"] == "1.3.0" and ui["chaoswatch"]["latest"]["version"] == "1.3.0"
    assert set(ui["companion"]["boards"]) == {"stopwatch"} and ui["splashbox"]["boards"] == {"stopwatch": None, "cores3": None}


def test_apps_old_manifest_and_old_registration_still_work(admin_client, fake_github, fw_dir):
    """古い形の manifest（boards なし・今の ChaosWatch v0.3.0）は StopWatch 用だけを取り込み、CoreS3 には何も出さない。
    すでに本番に登録済みの版（board の項目が無い json）もそのまま配る。単体用の CoreS3 の bin（SplashBox v0.2.0 の
    splashbox-cores3.bin）はランチャーへ戻れないので、CoreS3 用として取り込まない。
    根拠: 2026-12-06 機種ごとの目録へ移すとき、本番に登録済みの StopWatch の版と古い Release を壊さないため。"""
    h = CSRF_HEADERS
    key = _pair(admin_client)["key"]
    folder = fw_dir / "fw"
    folder.mkdir(parents=True)
    old = _image(300_000)
    import hashlib

    (folder / "chaoswatch.bin").write_bytes(old)
    (folder / "chaoswatch.json").write_text(json.dumps({"kind": "chaoswatch", "version": "0.3.0", "size": len(old),
                                                        "sha256": hashlib.sha256(old).hexdigest(), "notes": ""}))
    assert [a["id"] for a in admin_client.get("/api/v1/companion/device/apps", headers=_auth(key)).json()["apps"]] == ["chaoswatch"]
    assert admin_client.get("/api/v1/companion/device/apps?board=cores3", headers=_auth(key)).json() == {"apps": [], "updating": False}
    fake_github["files"] = _release("souten-yd/ChaosWatch", _image(310_000))      # 古い形（boards なし・file なし）
    got = admin_client.post("/api/v1/companion/apps/chaoswatch/import", headers=h)
    assert got.status_code == 200 and set(got.json()["boards"]) == {"stopwatch"}
    assert admin_client.get("/api/v1/companion/device/apps?board=cores3", headers=_auth(key)).json() == {"apps": [], "updating": False}
    # SplashBox v0.2.0 の形: splashbox-launcher.bin（StopWatch）と単体用の splashbox-cores3.bin
    sw, standalone = _image(400_000), _image(410_000)
    files = _release("souten-yd/SplashBox", sw, mid="splashbox", name="splashbox-launcher.bin", file="splashbox-launcher.bin")
    rel_url = "https://api.github.com/repos/souten-yd/SplashBox/releases/latest"
    rel = json.loads(files[rel_url])
    base = "https://github.com/souten-yd/SplashBox/releases/download/v1.2.3"
    rel["assets"].append({"name": "splashbox-cores3.bin", "browser_download_url": f"{base}/splashbox-cores3.bin",
                          "digest": "sha256:" + hashlib.sha256(standalone).hexdigest()})
    files[rel_url], files[f"{base}/splashbox-cores3.bin"] = json.dumps(rel).encode(), standalone
    fake_github["files"] = files
    got = admin_client.post("/api/v1/companion/apps/splashbox/import", headers=h)
    assert got.status_code == 200 and set(got.json()["boards"]) == {"stopwatch"}
    assert not (folder / "splashbox-cores3.bin").exists()


def test_apps_per_board_mismatch_registers_nothing(admin_client, fake_github, fw_dir):
    """機種のどれか 1 つでも sha256 が合わなければ、どの機種も登録しない（片方だけ新しい版になるのを防ぐ）。
    manifest が名指しした機種の bin が Release に無いときも取り込まない。
    根拠: 2026-12-06 機種ごとの取り込みを足したとき、照合の甘さで StopWatch 用だけ更新されると版が機種でずれるため。"""
    h = CSRF_HEADERS
    from app.companion import firmware

    sw, s3 = _image(300_000), _image(320_000)
    fake_github["files"] = _board_release("souten-yd/ChaosWatch", sw, s3, s3_sha="a" * 64)
    assert admin_client.post("/api/v1/companion/apps/chaoswatch/import", headers=h).status_code == 422
    assert firmware.info("chaoswatch") is None and firmware.info("chaoswatch", "cores3") is None
    files = _board_release("souten-yd/ChaosWatch", sw, s3)
    files = {k: v for k, v in files.items() if not k.endswith("chaoswatch-cores3-launcher.bin")}
    rel_url = "https://api.github.com/repos/souten-yd/ChaosWatch/releases/latest"
    rel = json.loads(files[rel_url])
    rel["assets"] = [a for a in rel["assets"] if a["name"] != "chaoswatch-cores3-launcher.bin"]
    files[rel_url] = json.dumps(rel).encode()
    fake_github["files"] = files
    assert admin_client.post("/api/v1/companion/apps/chaoswatch/import", headers=h).status_code == 422
    assert firmware.info("chaoswatch") is None
    # manifest の boards の名前も検査する
    fake_github["files"] = _board_release("souten-yd/ChaosWatch", sw, s3, s3_name="../evil.bin")
    assert admin_client.post("/api/v1/companion/apps/chaoswatch/import", headers=h).status_code == 422
    # 機種の名前も置き場の表で検査する（PUT の board）
    assert admin_client.put("/api/v1/companion/firmware?version=0.1.0&kind=chaoswatch&board=nope", content=_image(),
                            headers=h).status_code == 422
    assert admin_client.put("/api/v1/companion/firmware?version=0.1.0&kind=chaoswatch&board=cores3", content=_image(),
                            headers=h).status_code == 200
    assert firmware.info("chaoswatch", "cores3")["board"] == "cores3" and firmware.info("chaoswatch") is None


def test_apps_table_matches_firmware_stems():
    """目録の表（apps.APPS）のアプリは、置き場の表（firmware.STEMS）にも必ずある。
    根拠: 2026-12-06、APPS にだけ splashbox を足すと firmware.info が 422 を出し、機器の目録（/device/apps）全体が取れなくなった。"""
    from app.companion import apps, firmware

    assert set(apps.APPS) <= set(firmware.STEMS)


# ---- アプリの素材の配信（ChaosHead の取り寄せ）----

@pytest.fixture()
def app_data(monkeypatch, fw_dir):
    """素材の置き場を一時の場所へ（本番の data に書かない）。"""
    from app.companion import appdata, apps, firmware, registry

    monkeypatch.setattr(registry, "path", lambda: fw_dir / "registry.json")
    monkeypatch.setattr(apps, "_reg_key", None)
    monkeypatch.setattr(apps, "APPS", {k: dict(v) for k, v in apps.APPS.items()})
    monkeypatch.setattr(firmware, "STEMS", dict(firmware.STEMS))
    base = fw_dir / "apps"
    monkeypatch.setattr(appdata, "root", lambda app_id: base / app_id / "data")
    d = base / "chaoshead" / "data"
    (d / "sub").mkdir(parents=True)
    (d / "a.bin").write_bytes(bytes(range(100)))
    (d / "sub" / "b.txt").write_bytes(b"hello")
    (d / "empty.bin").write_bytes(b"")
    return d


def _data(client, key, path, rng=None, method="GET", app="chaoshead"):
    h = _auth(key)
    if rng:
        h["Range"] = rng
    return client.request(method, f"/api/v1/companion/device/apps/{app}/data/{path}", headers=h)


def test_app_data_full_head_and_range(admin_client, app_data):
    """素材は全体・HEAD・Range（a-b・a-・-n）で取れ、常に Content-Length があり、範囲外は 416。
    目的: ChaosHead が HEAD で大きさを見て Range で分けて取り寄せる約束（Content-Length 必須・chunked 不可）を守る。
    根拠: 2026-12-07 ChaosHead の取り寄せ（runtime/HttpAssets.h）の仕様。
    対象: api:GET /api/v1/companion/device/apps/{app_id}/data/{path}, file:backend/app/companion/appdata.py"""
    key = _pair(admin_client)["key"]
    raw = bytes(range(100))
    r = _data(admin_client, key, "a.bin")
    assert r.status_code == 200 and r.content == raw and r.headers["content-length"] == "100" and r.headers["accept-ranges"] == "bytes"
    assert "transfer-encoding" not in r.headers
    h = _data(admin_client, key, "a.bin", method="HEAD")
    assert h.status_code == 200 and h.headers["content-length"] == "100" and h.content == b""
    r = _data(admin_client, key, "a.bin", "bytes=10-19")
    assert r.status_code == 206 and r.content == raw[10:20] and r.headers["content-range"] == "bytes 10-19/100" and r.headers["content-length"] == "10"
    r = _data(admin_client, key, "a.bin", "bytes=90-")
    assert r.status_code == 206 and r.content == raw[90:] and r.headers["content-range"] == "bytes 90-99/100"
    r = _data(admin_client, key, "a.bin", "bytes=95-500")
    assert r.status_code == 206 and r.content == raw[95:] and r.headers["content-range"] == "bytes 95-99/100"
    r = _data(admin_client, key, "a.bin", "bytes=-5")
    assert r.status_code == 206 and r.content == raw[95:]
    h = _data(admin_client, key, "a.bin", "bytes=0-9", method="HEAD")
    assert h.status_code == 206 and h.headers["content-length"] == "10"
    for bad in ("bytes=100-", "bytes=200-300", "bytes=5-2"):
        r = _data(admin_client, key, "a.bin", bad)
        assert r.status_code == 416 and r.headers["content-range"] == "bytes */100", bad
    assert _data(admin_client, key, "sub/b.txt").content == b"hello"
    assert _data(admin_client, key, "empty.bin").headers["content-length"] == "0"


def test_app_data_refuses_escapes_unknown_and_missing(admin_client, app_data):
    """`..`・絶対パス・外へ向く symlink・ディレクトリは配らない。知らない app・無いファイルは 404。
    目的: 素材の口から置き場の外（機器の鍵・設定・DB）が読めないこと。
    根拠: AGENTS.md「パスは resolve して許可ルート配下か検証」。
    対象: api:GET /api/v1/companion/device/apps/{app_id}/data/{path}, file:backend/app/companion/appdata.py"""
    key = _pair(admin_client)["key"]
    secret = app_data.parent.parent.parent / "secret.txt"
    secret.write_text("x")
    (app_data / "link").symlink_to(secret)
    (app_data / "dirlink").symlink_to(secret.parent)
    for p in ("link", "dirlink/secret.txt", "..%2F..%2F..%2Fsecret.txt", "sub/..%2F..%2F..%2F..%2Fsecret.txt", "%2Fetc%2Fpasswd",
              "..%5C..%5Csecret.txt", "sub", "a.bin%00"):
        assert _data(admin_client, key, p).status_code in (400, 404), p
        assert _data(admin_client, key, p).content != b"x"
    assert _data(admin_client, key, "//etc/passwd").status_code in (400, 404)
    assert _data(admin_client, key, "nope.bin").status_code == 404
    assert _data(admin_client, key, "a.bin", app="nonexistent").status_code == 404
    assert _data(admin_client, key, "a.bin", app="launcher").status_code == 404      # device でないアプリ
    assert _data(admin_client, key, "a.bin", app="splashbox").status_code == 404     # 素材が無いアプリ


def test_app_data_needs_device_key_and_is_audited_sparsely(admin_client, app_data):
    """鍵なし・不正な鍵は 401。監査は同じ機器・同じアプリで 1 回だけ（毎ファイルは残さない）。
    目的: 機器の鍵だけが入口であることと、取り寄せ（何十ファイル）で監査が溢れないこと。
    根拠: /bin は毎回監査だが素材は数が多いため間引く（判断は PR に記録）。
    対象: api:GET /api/v1/companion/device/apps/{app_id}/data/{path}"""
    from app.companion import router as r
    from app.models import AuditLog

    r._data_audited.clear()
    with SessionLocal() as db:
        before = len(db.execute(select(AuditLog).where(AuditLog.action == "companion.app.data")).scalars().all())
    url = "/api/v1/companion/device/apps/chaoshead/data/a.bin"
    assert admin_client.get(url).status_code in (401, 403)
    assert admin_client.get(url, headers={"Authorization": "Bearer " + "cdk_" + "nope"}).status_code == 401
    key = _pair(admin_client)["key"]
    for _ in range(5):
        assert _data(admin_client, key, "a.bin").status_code == 200
    with SessionLocal() as db:
        rows = db.execute(select(AuditLog).where(AuditLog.action == "companion.app.data")).scalars().all()
    assert len(rows) - before == 1


def test_app_data_zip_import_replaces_and_rejects_slip(admin_client, app_data):
    """管理者が zip を入れると置き場が丸ごと入れ替わる。zip slip・symlink・壊れた zip は 422 で何も変えない。管理者以外は不可。
    目的: 素材の入れ方が安全（外へ書けない・途中で壊れた状態が残らない）。
    根拠: zip slip（CVE 多数）の定番の対策。
    対象: api:PUT /api/v1/companion/apps/{app_id}/data, file:backend/app/companion/appdata.py"""
    import zipfile

    def make(entries, symlink=None):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            for name, data in entries.items():
                z.writestr(name, data)
            if symlink:
                zi = zipfile.ZipInfo(symlink)
                zi.external_attr = (0o120777 << 16)
                z.writestr(zi, "/etc/passwd")
        return buf.getvalue()

    h = CSRF_HEADERS
    url = "/api/v1/companion/apps/chaoshead/data"
    ok = admin_client.put(url, content=make({"new.txt": "n", "d/e.txt": "e"}), headers=h)
    assert ok.status_code == 200 and ok.json()["files"] == 2
    assert (app_data / "new.txt").read_text() == "n" and (app_data / "d" / "e.txt").read_text() == "e" and not (app_data / "a.bin").exists()
    assert not [p for p in app_data.parent.iterdir() if p.name.startswith(".data-")]
    for blob in (make({"../evil.txt": "x"}), make({"/abs.txt": "x"}), make({"ok.txt": "x"}, symlink="ln"), b"not a zip", make({})):
        assert admin_client.put(url, content=blob, headers=h).status_code == 422
    assert (app_data / "new.txt").exists() and not (app_data.parent / "evil.txt").exists()
    assert admin_client.put("/api/v1/companion/apps/nonexistent/data", content=make({"a": "b"}), headers=h).status_code == 404
    key = _pair(admin_client)["key"]
    from fastapi.testclient import TestClient

    from app.main import app

    with TestClient(app) as bare:      # Cookie なし＋機器の鍵 → 管理者の口は通らない
        assert bare.put(url, content=make({"a": "b"}), headers={**_auth(key), **h}).status_code in (401, 403)


def test_chaoshead_is_in_catalog_per_board(admin_client, fake_github, fw_dir):
    """ChaosHead は目録（表）に入り、機種ごとの bin が登録されると StopWatch・CoreS3 の目録に出る。
    目的: 表に足した app が置き場の表（STEMS）と揃い、機種ごとの名前（chaoshead-<board>-launcher.bin）で取り込める。
    根拠: 2026-12-07 ChaosHead をランチャーから入れる依頼。
    対象: api:GET /api/v1/companion/device/apps, file:backend/app/companion/apps.py"""
    from app.companion import apps

    assert apps.APPS["chaoshead"]["repo"] == "souten-yd/ChaosHead"
    assert apps.APPS["chaoshead"]["boards"] == {"stopwatch": "chaoshead-stopwatch-launcher.bin", "cores3": "chaoshead-cores3-launcher.bin"}
    key = _pair(admin_client)["key"]
    sw, s3 = _image(300_000), _image(310_000)
    fake_github["files"] = _board_release("souten-yd/ChaosHead", sw, s3, app_id="chaoshead", sw_name="chaoshead-stopwatch-launcher.bin")
    assert admin_client.post("/api/v1/companion/apps/chaoshead/import", headers=CSRF_HEADERS).status_code == 200
    for board, size in (("stopwatch", len(sw)), ("cores3", len(s3))):
        got = admin_client.get(f"/api/v1/companion/device/apps?board={board}", headers=_auth(key)).json()["apps"]
        assert [(a["id"], a["board"], a["size"]) for a in got] == [("chaoshead", board, size)]


def test_karaage_is_in_catalog_per_board(admin_client, fake_github, fw_dir):
    """唐揚げダンジョンは目録（表）に入り、機種ごとの bin が登録されると StopWatch・CoreS3 の目録に出る。
    目的: 表・置き場の表（STEMS）・素材の置き場（/apps/karaage/data・最後に kd/manifest.txt）が揃い、機種ごとの名前で取り込める。
    根拠: 2026-12-10 唐揚げダンジョンを両機種へ移植する依頼（souten-yd/KarageDungeon）。
    対象: api:GET /api/v1/companion/device/apps, file:backend/app/companion/apps.py"""
    from app.companion import apps, firmware

    assert apps.APPS["karaage"]["repo"] == "souten-yd/KarageDungeon"
    assert apps.APPS["karaage"]["boards"] == {"stopwatch": "karaage-launcher.bin", "cores3": "karaage-cores3-launcher.bin"}
    assert "karaage" in firmware.STEMS
    assert apps.sd_root("karaage") == "/apps/karaage/data" and apps.sd_last("karaage") == ["kd/manifest.txt"]
    key = _pair(admin_client)["key"]
    sw, s3 = _image(300_000), _image(310_000)
    fake_github["files"] = _board_release("souten-yd/KarageDungeon", sw, s3, app_id="karaage", sw_name="karaage-launcher.bin")
    assert admin_client.post("/api/v1/companion/apps/karaage/import", headers=CSRF_HEADERS).status_code == 200
    for board, size in (("stopwatch", len(sw)), ("cores3", len(s3))):
        got = admin_client.get(f"/api/v1/companion/device/apps?board={board}", headers=_auth(key)).json()["apps"]
        assert [(a["id"], a["board"], a["size"]) for a in got] == [("karaage", board, size)]


def test_apps_catalog_carries_icon_and_color_only_when_valid(admin_client, fake_github, fw_dir):
    """manifest の icon・color は、形が合うものだけ目録に付く（合わない値は捨てて取り込みは続く・無ければ鍵ごと出さない）。
    目的: ランチャー 0.4.0 以降がホームの絵を目録から読む（SD の app.json の次の出どころ）ので、壊れた値を機器へ流さない。
    根拠: M5BootLoader docs/app-guide.md 5.1（icon は 32×32 RGB565 リトルエンディアン 2048 バイトの base64＝2732 文字・color は #RRGGBB）。
    対象: api:GET /api/v1/companion/device/apps, file:backend/app/companion/apps.py"""
    import base64

    good = base64.b64encode(bytes(range(256)) * 8).decode()
    assert len(good) == 2732
    key = _pair(admin_client)["key"]
    sw, s3 = _image(300_000), _image(310_000)

    def run(manifest_extra):
        files = _board_release("souten-yd/ChaosHead", sw, s3, app_id="chaoshead", sw_name="chaoshead-stopwatch-launcher.bin")
        url = "https://github.com/souten-yd/ChaosHead/releases/download/v1.3.0/manifest.json"
        files[url] = json.dumps({**json.loads(files[url]), **manifest_extra}).encode()
        fake_github["files"] = files
        assert admin_client.post("/api/v1/companion/apps/chaoshead/import", headers=CSRF_HEADERS).status_code == 200
        return admin_client.get("/api/v1/companion/device/apps?board=cores3", headers=_auth(key)).json()["apps"][0]

    got = run({})
    assert "icon" not in got and "color" not in got
    got = run({"icon": good, "color": "#1A2b3C"})
    assert got["icon"] == good and got["color"] == "#1A2b3C"
    # 形が違う（長さ・base64 でない・色の書式）は捨てる。取り込み（200）は止まらない
    got = run({"icon": good[:-4], "color": "red"})
    assert "icon" not in got and "color" not in got
    got = run({"icon": "!" * 2732, "color": 123})
    assert "icon" not in got and "color" not in got
    # 機種ごとの段が上の段より優先
    got = run({"color": "#111111", "boards": {"cores3": {"file": "chaoshead-cores3-launcher.bin", "color": "#222222"},
                                               "stopwatch": {"file": "chaoshead-stopwatch-launcher.bin"}}})
    assert got["color"] == "#222222"


def test_apps_catalog_carries_stack_and_save_only_when_valid(admin_client, fake_github, fw_dir):
    """manifest の stack・save は、形が合うものだけ目録の apps[] に付く（合わない値は捨てて取り込みは続く・無ければ鍵ごと出さない）。
    目的: 目録から入れる・その場で起動する M5OS が、置き場の app.json と同じ起動のスタックとセーブの同期で動けるようにする
    （無いと ChaosDiving が loop の 16KB で動き、セーブの同期も外れた。2026-12-19 0d の実測）。
    根拠: M5BootLoader docs/savesync.md（save は {sync, exclude}・exclude は 15 字までの NVS の鍵を 32 件まで）、app.json の stack。
    対象: api:GET /api/v1/companion/device/apps, file:backend/app/companion/apps.py, file:backend/app/companion/firmware.py"""
    key = _pair(admin_client)["key"]
    sw, s3 = _image(300_000), _image(310_000)

    def run(manifest_extra):
        files = _board_release("souten-yd/ChaosHead", sw, s3, app_id="chaoshead", sw_name="chaoshead-stopwatch-launcher.bin")
        url = "https://github.com/souten-yd/ChaosHead/releases/download/v1.3.0/manifest.json"
        files[url] = json.dumps({**json.loads(files[url]), **manifest_extra}).encode()
        fake_github["files"] = files
        assert admin_client.post("/api/v1/companion/apps/chaoshead/import", headers=CSRF_HEADERS).status_code == 200
        return admin_client.get("/api/v1/companion/device/apps?board=cores3", headers=_auth(key)).json()["apps"][0]

    got = run({})
    assert "stack" not in got and "save" not in got
    got = run({"stack": 32768, "save": {"sync": True, "exclude": ["sound", "gfx", "gfxc"]}})
    assert got["stack"] == 32768 and got["save"] == {"sync": True, "exclude": ["sound", "gfx", "gfxc"]}
    got = run({"save": {"sync": False}})
    assert got["save"] == {"sync": False, "exclude": []}
    # 形が違う（範囲外・1024 の倍数でない・型・知らない鍵・長すぎる鍵・重複）は捨てる。取り込み（200）は止まらない
    for bad in ({"stack": 1024}, {"stack": 32769}, {"stack": "32768"}, {"stack": True},
                {"save": {"sync": "yes"}}, {"save": {"sync": True, "other": 1}},
                {"save": {"sync": True, "exclude": ["a" * 16]}}, {"save": {"sync": True, "exclude": ["a", "a"]}},
                {"save": {"sync": True, "exclude": ["k%d" % i for i in range(33)]}}):
        got = run(bad)
        assert "stack" not in got and "save" not in got, bad
    # 機種ごとの段が上の段より優先
    got = run({"stack": 16384, "boards": {"cores3": {"file": "chaoshead-cores3-launcher.bin", "stack": 32768},
                                          "stopwatch": {"file": "chaoshead-stopwatch-launcher.bin"}}})
    assert got["stack"] == 32768


def test_apps_catalog_query_imports_new_release(admin_client, fake_github, monkeypatch):
    """機器が目録を問い合わせたら、新しい Release を取り込んで同じ問い合わせで返す（2026-12-07 利用者の指定）。
    目的: 管理者が押さなくても時計のアプリが最新になること・同じ版は取り直さないこと・間隔の内は GitHub を見ないこと・
    失敗しても目録は返ることを確かめる。"""
    from app.companion import apps

    monkeypatch.setattr(apps, "AUTO_REFRESH", True)
    key = _pair(admin_client)["key"]
    data = _image(800_000)
    files = _release("souten-yd/ChaosWatch", data)
    fake_github["files"] = files          # ChaosWatch だけ。他の repo は KeyError（失敗）になる
    before = {r.id for r in _audit_rows()}
    got = admin_client.get("/api/v1/companion/device/apps", headers=_auth(key)).json()["apps"]
    assert [(a["id"], a["version"]) for a in got] == [("chaoswatch", "1.2.3")]
    actions = [r.action for r in _audit_rows() if r.id not in before]
    assert actions.count("companion.app.auto_import") == 1 and "companion.app.auto_import_failed" in actions
    # 間隔の内はもう GitHub を見ない
    n = len(fake_github["urls"])
    admin_client.get("/api/v1/companion/device/apps", headers=_auth(key))
    assert len(fake_github["urls"]) == n
    # 間隔が過ぎても、同じ Release なら manifest までで bin は取らない
    apps._checked.clear()
    admin_client.get("/api/v1/companion/device/apps", headers=_auth(key))
    assert all(u.startswith("https://api.github.com/") or u.endswith("/manifest.json") for u in fake_github["urls"][n:])
    assert [r.action for r in _audit_rows() if r.id not in before].count("companion.app.auto_import") == 1


def _updating_setup(monkeypatch, *, version="9.9.9", fail=False):
    """裏の仕事を Event で制御する（GitHub へは出ない）。chaoshead だけを対象にし、取り込みは gate が開くまで止まる。"""
    import threading

    from app.companion import apps

    monkeypatch.setattr(apps, "AUTO_REFRESH", True)
    monkeypatch.setattr(apps, "WAIT_SECONDS", 0.05)
    monkeypatch.setattr(apps, "APPS", {"chaoshead": {**apps.APPS["chaoshead"]}})
    ctl = {"gate": threading.Event(), "started": threading.Event(), "calls": 0, "checks": 0}

    def import_latest(app_id, _progress, report, *, on_import=None):
        ctl["checks"] += 1
        report["version"] = version
        if ctl.get("unchanged"):
            report["unchanged"] = True
            return {}
        if on_import:
            on_import(version)
        ctl["calls"] += 1
        ctl["started"].set()
        assert ctl["gate"].wait(5)
        if fail:
            raise RuntimeError("GitHub が落ちた")
        return {"stopwatch": {"sha256": "a" * 64}}

    monkeypatch.setattr(apps, "import_latest", import_latest)
    return ctl


def _finish_job():
    from app.companion import apps

    job = apps._job
    if job is not None:
        job["thread"].join(5)


def test_apps_catalog_reports_updating_while_importing(admin_client, monkeypatch):
    """取り込みが WAIT を越えたら updating=true・retry_after・update（id と版）を返し、問い合わせ直しで仕事を増やさない。終われば false。
    目的: ランチャーが「更新中」を出して待ち、終わりしだい新しい目録を取り直せること（2026-12-09 利用者の依頼）。
    根拠: 以前は WAIT を越えると今の目録だけを返し、機器には更新中が伝わらなかった。
    対象: api:GET /api/v1/companion/device/apps, file:backend/app/companion/apps.py"""
    key = _pair(admin_client)["key"]
    ctl = _updating_setup(monkeypatch)
    url = "/api/v1/companion/device/apps?board=stopwatch"
    first = admin_client.get(url, headers=_auth(key)).json()
    assert ctl["started"].wait(5)
    assert first["updating"] is True and first["retry_after"] == 3 and first["update"] == {"id": "chaoshead", "version": "9.9.9"}
    # 問い合わせ直し: 新しい仕事を起こさず（確認も取り込みも 1 回のまま）、状態だけ返す
    for _ in range(3):
        again = admin_client.get(url, headers=_auth(key)).json()
        assert again["updating"] is True and again["update"]["version"] == "9.9.9"
    assert ctl["checks"] == 1 and ctl["calls"] == 1
    ctl["gate"].set()
    _finish_job()
    done = admin_client.get(url, headers=_auth(key)).json()
    assert done["updating"] is False and "retry_after" not in done and "update" not in done and "apps" in done
    assert ctl["checks"] == 1 and ctl["calls"] == 1            # 間隔の内なので見直さない


def test_apps_catalog_not_updating_when_no_new_version(admin_client, monkeypatch):
    """確認だけで新しい版が無ければ、WAIT の内に済んで updating=false（待たされない）。
    目的: 更新があったときだけランチャーを待たせる。対象: api:GET /api/v1/companion/device/apps"""
    from app.companion import apps, firmware

    key = _pair(admin_client)["key"]
    ctl = _updating_setup(monkeypatch)
    ctl["unchanged"] = True
    monkeypatch.setattr(apps, "WAIT_SECONDS", 5.0)
    got = admin_client.get("/api/v1/companion/device/apps?board=stopwatch", headers=_auth(key)).json()
    assert got["updating"] is False and ctl["checks"] == 1 and ctl["calls"] == 0


def test_apps_catalog_import_failure_clears_updating(admin_client, monkeypatch):
    """取り込みが失敗したら updating=false に戻り、失敗は監査に残る。
    目的: 失敗でランチャーを待たせ続けない。対象: api:GET /api/v1/companion/device/apps"""
    key = _pair(admin_client)["key"]
    ctl = _updating_setup(monkeypatch, fail=True)
    url = "/api/v1/companion/device/apps?board=stopwatch"
    assert admin_client.get(url, headers=_auth(key)).json()["updating"] is True
    ctl["gate"].set()
    _finish_job()
    assert admin_client.get(url, headers=_auth(key)).json()["updating"] is False
    assert "companion.app.auto_import_failed" in [r.action for r in _audit_rows()]


def test_apps_updating_time_limits(monkeypatch):
    """上限時間: 1 段階が UPDATE_MAX_SECONDS を越えたら updating=false を返す（仕事は続く）。
    ABANDON_SECONDS を越えて固まった仕事は見捨て、新しい仕事を起こせる（古い仕事の報告は無視）。
    目的: GitHub が固まってもランチャーを待たせ続けず、更新の確認も永久には止まらない。対象: file:backend/app/companion/apps.py"""
    from app.companion import apps

    ctl = _updating_setup(monkeypatch)
    assert apps.refresh_on_query("stopwatch")["updating"] is True
    assert ctl["started"].wait(5)
    monkeypatch.setattr(apps, "UPDATE_MAX_SECONDS", -1.0)
    assert apps.update_status() == {"updating": False}
    monkeypatch.setattr(apps, "UPDATE_MAX_SECONDS", 100.0)
    old = apps._job
    monkeypatch.setattr(apps, "ABANDON_SECONDS", -1.0)
    apps._checked.clear()
    ctl["started"].clear()
    assert apps.refresh_on_query("stopwatch")["updating"] is True
    assert apps._job is not old and ctl["started"].wait(5)
    ctl["gate"].set()
    old["thread"].join(5)
    _finish_job()
    assert apps._job is None          # 古い仕事の終了が新しい仕事の状態を消さない（世代で見分ける）


def test_launcher_self_update_endpoints(admin_client, fw_dir):
    """ランチャー自身の更新口: 登録→目録→像（HEAD・Range）→別の機種→未登録 404→鍵なし 401。"""
    h = CSRF_HEADERS
    key = _pair(admin_client)["key"]
    ident = {**_auth(key), "Accept-Encoding": "identity"}
    assert admin_client.get("/api/v1/companion/device/launcher", headers=ident).status_code == 404       # 未登録
    img = _image(70_000)
    assert admin_client.put("/api/v1/companion/firmware?version=0.4.1&kind=launcher&board=stopwatch", content=img, headers=h).status_code == 200
    info = admin_client.get("/api/v1/companion/device/launcher?board=stopwatch", headers=ident).json()
    import hashlib
    assert info == {"version": "0.4.1", "size": len(img), "sha256": hashlib.sha256(img).hexdigest(),
                    "url": "/api/v1/companion/device/launcher/firmware?board=stopwatch"}
    assert admin_client.get("/api/v1/companion/device/launcher", headers=ident).json()["version"] == "0.4.1"   # board 省略は stopwatch
    full = admin_client.get(info["url"], headers=ident)
    assert full.status_code == 200 and full.content == img and full.headers["content-length"] == str(len(img))
    assert full.headers["content-encoding"] == "identity" and full.headers["x-sha256"] == info["sha256"]
    head = admin_client.head(info["url"], headers=ident)
    assert head.status_code == 200 and head.headers["content-length"] == str(len(img)) and head.content == b""
    part = admin_client.get(info["url"], headers={**ident, "Range": "bytes=10-19"})
    assert part.status_code == 206 and part.content == img[10:20] and part.headers["content-range"] == f"bytes 10-19/{len(img)}"
    assert admin_client.get(info["url"], headers={**ident, "Range": "bytes=-5"}).content == img[-5:]
    assert admin_client.get(info["url"], headers={**ident, "Range": f"bytes={len(img)}-"}).status_code == 416
    # 別の機種は未登録 404・知らない機種も 404
    assert admin_client.get("/api/v1/companion/device/launcher?board=cores3", headers=ident).status_code == 404
    assert admin_client.get("/api/v1/companion/device/launcher/firmware?board=cores3", headers=ident).status_code == 404
    assert admin_client.get("/api/v1/companion/device/launcher?board=nope", headers=ident).status_code == 404
    img3 = _image(80_000)
    assert admin_client.put("/api/v1/companion/firmware?version=0.4.1&kind=launcher&board=cores3", content=img3, headers=h).status_code == 200
    assert admin_client.get("/api/v1/companion/device/launcher/firmware?board=cores3", headers=ident).content == img3
    assert admin_client.get(info["url"], headers=ident).content == img                                     # stopwatch は変わらない
    # 鍵なし・不正な鍵は 401
    for url in ("/api/v1/companion/device/launcher", "/api/v1/companion/device/launcher/firmware"):
        assert admin_client.get(url, headers={"Authorization": "Bearer cdk_nope"}).status_code == 401
        assert admin_client.get(url, headers={"Accept-Encoding": "identity"}).status_code in (401, 403)


# ---- 素材の目録（data-index。SD の差分更新用）----

_IDX = "/api/v1/companion/device/apps/{}/data-index"


def _idx(client, key, app="chaoshead", method="GET", **headers):
    return client.request(method, _IDX.format(app), headers={**_auth(key), **headers})


def _idx_lines(text):
    head, *rows = text.split("\n")
    assert rows[-1] == ""
    return head, rows[:-1]


def test_data_index_format_etag_and_head(admin_client, app_data):
    """目録は見出し・並び（パスのバイト順）・crc32・rev・root の形で返り、ETag と 304、HEAD が使える。
    目的: ランチャーが SD の素材を差分更新するときの契約（CDIDX1）を守る。1 行 3 項目・Content-Length 必須・identity。
    根拠: 2026-12-08 ランチャー側の担い手と共有した契約（形を変えない）。
    対象: api:GET /api/v1/companion/device/apps/{app_id}/data-index, file:backend/app/companion/appdata.py"""
    import hashlib
    import zlib

    (app_data / "Z.bin").write_bytes(b"z")
    (app_data / "sub" / "c.txt").write_bytes(b"c" * 3000000)    # 1MB の区切りをまたぐ
    key = _pair(admin_client)["key"]
    r = _idx(admin_client, key)
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/plain")
    assert r.headers["content-encoding"] == "identity" and r.headers["content-length"] == str(len(r.content))
    head, rows = _idx_lines(r.content.decode("utf-8"))
    paths = [x.split(" ", 2)[2] for x in rows]
    assert paths == ["Z.bin", "a.bin", "empty.bin", "sub/b.txt", "sub/c.txt"]      # 大文字が先（バイト順）
    expect = {"a.bin": bytes(range(100)), "sub/b.txt": b"hello", "empty.bin": b"", "Z.bin": b"z", "sub/c.txt": b"c" * 3000000}
    for row in rows:
        size, crc, p = row.split(" ", 2)
        assert int(size) == len(expect[p]) and crc == f"{zlib.crc32(expect[p]):08x}"
    body = "".join(x + "\n" for x in rows)
    rev = hashlib.sha256(body.encode()).hexdigest()[:16]
    assert head == f"CDIDX1 count=5 bytes={sum(map(len, expect.values()))} rev={rev} root=/ last="
    assert r.headers["etag"] == f'"{rev}"'
    not_modified = _idx(admin_client, key, **{"If-None-Match": f'"{rev}"'})
    assert not_modified.status_code == 304 and not not_modified.content and not_modified.headers["etag"] == f'"{rev}"'
    assert _idx(admin_client, key, **{"If-None-Match": '"0000000000000000"'}).status_code == 200
    # 機器（ランチャー）は rev を引用符なしで送る。それでも 304 になる
    assert _idx(admin_client, key, **{"If-None-Match": rev}).status_code == 304
    h = _idx(admin_client, key, method="HEAD")
    assert h.status_code == 200 and not h.content and h.headers["content-length"] == str(len(r.content))


def test_data_index_rebuilds_on_import_and_when_data_is_newer(admin_client, app_data):
    """入れ替え（PUT）で目録が作り直され、置き場が目録より新しいときも作り直す。目録は置き場の外に置く。
    目的: 毎回は計算せず（数秒かかる）、素材が変わったら必ず新しい rev になる。
    根拠: 532MB・4,218 件で数秒。古い目録を返すと機器が古い素材のまま「最新」と信じる。
    対象: api:GET /api/v1/companion/device/apps/{app_id}/data-index, api:PUT /api/v1/companion/apps/{app_id}/data, file:backend/app/companion/appdata.py"""
    import os
    import zipfile

    from app.companion import appdata

    key = _pair(admin_client)["key"]
    idx_file = app_data.parent / "data-index.txt"
    assert not idx_file.exists()
    first = _idx(admin_client, key)
    assert idx_file.exists() and not (app_data / "data-index.txt").exists()      # 初回の要求で作る・置き場の外
    calls = []
    real = appdata.build_index
    appdata.build_index = lambda a: (calls.append(a), real(a))[1]
    try:
        assert _idx(admin_client, key).content == first.content and not calls       # 使い回す
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("ChaosHead/x.bin", b"xx")
        assert admin_client.put("/api/v1/companion/apps/chaoshead/data", content=buf.getvalue(), headers=CSRF_HEADERS).status_code == 200
        assert len(calls) == 1                                                     # 入れ替えで作った
        second = _idx(admin_client, key)
        assert len(calls) == 1 and second.headers["etag"] != first.headers["etag"]
        assert _idx_lines(second.text)[1][0].endswith(" ChaosHead/x.bin") and "count=1 bytes=2" in second.text
        (app_data / "late.bin").write_bytes(b"late")          # 置き場が目録より新しい
        t = idx_file.stat().st_mtime_ns
        os.utime(app_data, ns=(t + 5_000_000_000, t + 5_000_000_000))
        third = _idx(admin_client, key)
        assert len(calls) == 2 and "late.bin" in third.text
    finally:
        appdata.build_index = real


def test_data_index_skips_suspicious_paths(admin_client, app_data):
    """空白・改行・制御文字を含む名前と symlink は目録に載せない（1 行 3 項目の形を壊さない）。
    目的: import_zip は入れない想定だが、置き場に紛れ込んでも機器が解釈を誤らない。
    根拠: 区切りが空白・改行なので、名前に入ると行が割れて別のファイルに見える。
    対象: api:GET /api/v1/companion/device/apps/{app_id}/data-index, file:backend/app/companion/appdata.py"""
    from app.companion import appdata

    (app_data / "has space.bin").write_bytes(b"1")
    (app_data / "new\nline.bin").write_bytes(b"1")
    (app_data / "tab\t.bin").write_bytes(b"1")
    (app_data / "ln").symlink_to(app_data / "a.bin")
    assert [appdata._safe_rel(p) for p in ("../x", "/x", "a/../b", "a//b", "a\\b", "ok/f.bin")] == [False] * 5 + [True]
    key = _pair(admin_client)["key"]
    _, rows = _idx_lines(_idx(admin_client, key).text)
    assert [x.split(" ", 2)[2] for x in rows] == ["a.bin", "empty.bin", "sub/b.txt"]


def test_data_index_default_root_missing_auth_and_rate_limit(admin_client, app_data, fw_dir):
    """root の既定は /apps/<id>/data（chaoshead は /）。素材の無い・知らない・device でないアプリは 404。鍵なしは 401/403。毎分の上限を超えると 429 と Retry-After。
    目的: SD の置き場が表（sd_root）で決まり、素材の口と同じ認証・制限が目録にもかかる（差分更新は多数のファイルを取る）。
    根拠: 差分更新で何百回も取る。上限を超えたら機器は Retry-After を見て待つ約束。
    対象: api:GET /api/v1/companion/device/apps/{app_id}/data-index, file:backend/app/companion/apps.py"""
    from app.companion import apps
    from app.companion import router as r

    assert apps.sd_root("chaoshead") == "/" and apps.sd_root("splashbox") == "/apps/splashbox/data"
    key = _pair(admin_client)["key"]
    other = app_data.parent.parent / "splashbox" / "data"
    other.mkdir(parents=True)
    (other / "f.bin").write_bytes(b"f")
    assert "root=/apps/splashbox/data" in _idx(admin_client, key, app="splashbox").text.split("\n")[0]
    assert _idx(admin_client, key, app="chaoswatch").status_code == 404        # 素材が無い
    assert _idx(admin_client, key, app="nonexistent").status_code == 404
    assert _idx(admin_client, key, app="launcher").status_code == 404
    url = _IDX.format("chaoshead")
    assert admin_client.get(url).status_code in (401, 403)
    assert admin_client.get(url, headers={"Authorization": "Bearer cdk_nope"}).status_code == 401
    old = r.DATA_PER_MINUTE
    r.DATA_PER_MINUTE = 3
    key = _pair(admin_client)["key"]        # 新しい機器（数えは機器ごと）
    try:
        codes = [_idx(admin_client, key).status_code for _ in range(5)]
        assert codes[:3] == [200, 200, 200] and codes[3:] == [429, 429]
        limited = _idx(admin_client, key)
        assert int(limited.headers["retry-after"]) >= 1
        assert _data(admin_client, key, "a.bin").status_code == 429 and "retry-after" in _data(admin_client, key, "a.bin").headers
    finally:
        r.DATA_PER_MINUTE = old


def test_data_index_last_lists_only_existing_in_order(admin_client, app_data):
    """見出しの last= は表（sd_last）の並びのまま、置き場に実在する物だけ。無ければ last=（空）。本文の並びは昇順のまま。
    目的: ランチャーが manifest.bin を最後に置いて「完了」にできる（途中で切れても半端な素材が有効にならない）。
    根拠: 2026-12-08 司令塔からの契約追加。
    対象: api:GET /api/v1/companion/device/apps/{app_id}/data-index, file:backend/app/companion/apps.py"""
    key = _pair(admin_client)["key"]
    assert _idx(admin_client, key).text.split("\n")[0].endswith(" last=")
    for name in ("ChaosHead/manifest.bin", "ChaosHead/voice/index.bin", "ChaosHead/other.bin"):
        (app_data / name).parent.mkdir(parents=True, exist_ok=True)
        (app_data / name).write_bytes(b"1")
    (app_data / "a.bin").touch()
    import os
    t = (app_data.parent / "data-index.txt").stat().st_mtime_ns + 5_000_000_000
    os.utime(app_data, ns=(t, t))
    text = _idx(admin_client, key).text
    assert text.split("\n")[0].endswith(" last=ChaosHead/voice/index.bin,ChaosHead/manifest.bin")
    paths = [x.split(" ", 2)[2] for x in text.split("\n")[1:-1]]
    assert paths == sorted(paths, key=str.encode)


# ---------------------------------------------------------------- 本体（bin）と素材（data）を対で取り込む

def _crc_bin(crc):
    return b"CHMF" + b"\x00" * 12 + int(crc).to_bytes(4, "little") + b"\x00" * 8


def _paired(app_data, monkeypatch, *, crc=1234, json_crc=None, bin_crc=None, sha_ok=True, files=None, total=None,
            extra=None, entries=None, data_key=True, version="1.2.3", bin_byte=1, boards=("stopwatch", "cores3")):
    """ChaosHead の Release（2 機種の bin + manifest.json + 素材の zip）を模擬する。返すのは (state, release の files)。"""
    import hashlib
    import zipfile

    from app.companion import apps

    body = {"ChaosHead/manifest.json": json.dumps({"catalogCrc": crc if json_crc is None else json_crc}).encode(),
            "ChaosHead/manifest.bin": _crc_bin(crc if bin_crc is None else bin_crc),
            "ChaosHead/img/a.bin": b"A" * 100}
    body.update(entries or {})
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for k, v in {**body, "apps/x.bin": b"no", "INSTALL.txt": b"no"}.items():
            z.writestr(zipfile.ZipInfo(k, date_time=(2026, 1, 1, 0, 0, 0)), v)
        for k, v in (extra or {}).items():
            z.writestr(zipfile.ZipInfo(k, date_time=(2026, 1, 1, 0, 0, 0)), v)
    zdata = buf.getvalue()
    root = {k: v for k, v in body.items() if k.startswith("ChaosHead/")}
    base = f"https://github.com/souten-yd/ChaosHead/releases/download/v{version}"
    bins = {b: b"\xe9" + bytes([bin_byte]) * (n - 1) for b, n in (("stopwatch", 70_000), ("cores3", 71_000)) if b in boards}
    manifest = {"id": "chaoshead", "version": version,
                "boards": {b: {"file": f"chaoshead-{b}-launcher.bin", "sha256": hashlib.sha256(d).hexdigest()} for b, d in bins.items()}}
    if data_key:
        manifest["data"] = {"file": "d.zip", "size": len(zdata), "sha256": hashlib.sha256(zdata).hexdigest() if sha_ok else "0" * 64,
                            "root": "ChaosHead/", "catalogCrc": crc, "files": len(root) if files is None else files,
                            "bytes": sum(map(len, root.values())) if total is None else total}
    assets = [{"name": "manifest.json", "browser_download_url": f"{base}/manifest.json"}]
    files_ = {f"{base}/manifest.json": json.dumps(manifest).encode()}
    for b, d in bins.items():
        n = f"chaoshead-{b}-launcher.bin"
        assets.append({"name": n, "browser_download_url": f"{base}/{n}"})
        files_[f"{base}/{n}"] = d
    if data_key:
        assets.append({"name": "d.zip", "browser_download_url": f"{base}/d.zip"})
    files_["https://api.github.com/repos/souten-yd/ChaosHead/releases/latest"] = json.dumps(
        {"tag_name": f"v{version}", "name": "r", "assets": assets}).encode()
    state = {"zip_fetches": 0, "tmp_seen": []}

    def fetch(url, hosts, limit):
        return files_[url]

    def fetch_file(url, hosts, limit, dest):
        state["zip_fetches"] += 1
        state["tmp_seen"].append(dest)
        dest.write_bytes(zdata)

    monkeypatch.setattr(apps, "fetch", fetch)
    monkeypatch.setattr(apps, "fetch_file", fetch_file)
    return state, root


def _leftovers(app_data):
    return sorted(p.name for p in app_data.parent.iterdir() if p.name.startswith(".data-"))


def test_paired_import_puts_bin_and_data_together(admin_client, app_data, fw_dir, monkeypatch):
    """data 付きの Release は、素材の root の項目だけを置き場へ入れ（apps/・INSTALL.txt は除く）、目録を作り直し、bin も公開する。
    素材が既に同じなら zip は取らない。一時の物は残らない。監査に素材の情報が入る。
    目的: ChaosHead の bin と素材の目録 CRC が必ず対になる（INVALID MANIFEST を防ぐ）。
    根拠: 2026-12-09 利用者の決定（案 2: 本体と素材を対で取り込む）。
    対象: api:POST /api/v1/companion/apps/{app_id}/import, file:backend/app/companion/apps.py, file:backend/app/companion/appdata.py"""
    from app.companion import appdata

    state, root = _paired(app_data, monkeypatch)
    r = admin_client.post("/api/v1/companion/apps/chaoshead/import", headers=CSRF_HEADERS)
    assert r.status_code == 200 and set(r.json()["boards"]) == {"stopwatch", "cores3"}
    assert state["zip_fetches"] == 1
    base = appdata.root("chaoshead")
    got = sorted(p.relative_to(base).as_posix() for p in base.rglob("*") if p.is_file())
    assert got == sorted(root)                      # 古い a.bin・sub/ は入れ替わり、apps/・INSTALL.txt は入らない
    assert appdata.get_index("chaoshead").startswith(f"CDIDX1 count={len(root)} bytes={sum(map(len, root.values()))} ")
    assert _leftovers(app_data) == [] and not state["tmp_seen"][0].exists()
    with SessionLocal() as db:
        rows = [a.metadata_json for a in db.execute(select(AuditLog)).scalars() if a.action == "companion.app.import"]
    assert any("data" in str(x) and "1234" in str(x) for x in rows)
    # 同じ素材の Release（manifest だけ差し替わった想定）→ zip を取らず bin だけ公開
    r = admin_client.post("/api/v1/companion/apps/chaoshead/import", headers=CSRF_HEADERS)
    assert r.status_code == 200 and state["zip_fetches"] == 1
    # 同版の組が変わったら通常更新で混ぜず、版番号が上がってから対で置換する。
    from app.companion import apps, firmware

    old = firmware.path("chaoshead").read_bytes()
    state2, _ = _paired(app_data, monkeypatch, crc=999, bin_byte=2)
    url = "/api/v1/companion/apps/chaoshead/import"
    apps._checked.clear()
    assert "chaoshead" not in apps.refresh("stopwatch")
    assert admin_client.post(url, headers=CSRF_HEADERS).status_code == 409
    assert state2["zip_fetches"] == 0
    assert firmware.path("chaoshead").read_bytes() == old
    assert appdata.catalog_crc_of_json(base, "ChaosHead/") == 1234
    newer, _ = _paired(app_data, monkeypatch, crc=999, bin_byte=2, version="1.2.4")
    assert admin_client.post(url, headers=CSRF_HEADERS).status_code == 200
    assert newer["zip_fetches"] == 1
    assert firmware.path("chaoshead").read_bytes() != old
    assert appdata.catalog_crc_of_json(base, "ChaosHead/") == 999


def test_same_version_new_board_requires_known_installed_zip(admin_client, app_data, fw_dir, monkeypatch):
    from app.companion import apps, firmware

    state, _ = _paired(app_data, monkeypatch, crc=None, bin_crc=1234, boards=("stopwatch",))
    url = "/api/v1/companion/apps/chaoshead/import"
    assert admin_client.post(url, headers=CSRF_HEADERS).status_code == 200
    assert state["zip_fetches"] == 1 and not firmware.path("chaoshead", "cores3").exists()
    receipt = apps._receipt_path("chaoshead")
    old = receipt.read_bytes()
    receipt.unlink()
    mixed, _ = _paired(app_data, monkeypatch, crc=None, bin_crc=1234)
    assert admin_client.post(url, headers=CSRF_HEADERS).status_code == 409
    assert mixed["zip_fetches"] == 0 and not firmware.path("chaoshead", "cores3").exists()
    receipt.write_bytes(old)
    assert admin_client.post(url, headers=CSRF_HEADERS).status_code == 200
    assert mixed["zip_fetches"] == 0 and firmware.path("chaoshead", "cores3").exists()


@pytest.mark.parametrize("board", ["stopwatch", "cores3"])
def test_paired_new_release_missing_other_board_keeps_shared_data(admin_client, app_data, fw_dir, monkeypatch, board):
    from app.companion import appdata, firmware

    url = "/api/v1/companion/apps/chaoshead/import"
    _paired(app_data, monkeypatch)
    assert admin_client.post(url, headers=CSRF_HEADERS).status_code == 200
    old = {b: firmware.path("chaoshead", b).read_bytes() for b in firmware.BOARDS}
    changed, _ = _paired(app_data, monkeypatch, version="1.2.4", crc=999, bin_byte=2, boards=(board,))
    assert admin_client.post(url, headers=CSRF_HEADERS).status_code == 409
    tree = appdata.root("chaoshead")
    assert changed["zip_fetches"] == 0 and appdata.catalog_crc_of_json(tree, "ChaosHead/") == 1234
    assert all(firmware.path("chaoshead", b).read_bytes() == old[b] for b in firmware.BOARDS)
    compatible, _ = _paired(app_data, monkeypatch, version="1.2.4", bin_byte=2, boards=(board,))
    assert admin_client.post(url, headers=CSRF_HEADERS).status_code == 200
    other = next(b for b in firmware.BOARDS if b != board)
    assert compatible["zip_fetches"] == 0 and firmware.path("chaoshead", other).read_bytes() == old[other]
    assert firmware.info("chaoshead", board)["version"] == "1.2.4"


def test_paired_snapshot_failure_preserves_material(admin_client, app_data, fw_dir, monkeypatch):
    from app.companion import appdata, apps

    _paired(app_data, monkeypatch)
    url = "/api/v1/companion/apps/chaoshead/import"
    assert admin_client.post(url, headers=CSRF_HEADERS).status_code == 200
    tree = appdata.root("chaoshead")
    _paired(app_data, monkeypatch, crc=999, version="1.2.4")

    def refuse(*_):
        assert appdata.catalog_crc_of_json(tree, "ChaosHead/") == 1234
        raise HTTPException(503, "test snapshot failed")

    from fastapi import HTTPException
    monkeypatch.setattr(apps, "_snapshot_bins", refuse)
    assert admin_client.post(url, headers=CSRF_HEADERS).status_code == 503
    assert appdata.catalog_crc_of_json(tree, "ChaosHead/") == 1234


def test_paired_receipt_skips_legacy_zip_without_catalog_crc(admin_client, app_data, fw_dir, monkeypatch):
    from app.companion import appdata, apps

    state, _ = _paired(app_data, monkeypatch, crc=None, bin_crc=1234)
    route = "/api/v1/companion/apps/chaoshead/import"
    assert admin_client.post(route, headers=CSRF_HEADERS).status_code == 200
    assert state["zip_fetches"] == 1
    apps._checked.clear()
    assert "chaoshead" not in apps.refresh("stopwatch")
    assert admin_client.post(route, headers=CSRF_HEADERS).status_code == 200
    assert state["zip_fetches"] == 1
    (appdata.root("chaoshead") / "ChaosHead/img/a.bin").write_bytes(b"Z" * 100)
    appdata.write_index("chaoshead")
    assert admin_client.post(route, headers=CSRF_HEADERS).status_code == 200
    assert state["zip_fetches"] == 1
    assert (appdata.root("chaoshead") / "ChaosHead/img/a.bin").read_bytes() == b"Z" * 100


def test_same_release_bin_repair_preserves_admin_data_override(admin_client, app_data, fw_dir, monkeypatch):
    import zipfile

    from app.companion import appdata, apps, firmware

    state, _ = _paired(app_data, monkeypatch, crc=None, bin_crc=1234)
    root = "/api/v1/companion"
    api = root + "/apps/chaoshead/import"
    assert admin_client.post(api, headers=CSRF_HEADERS).status_code == 200
    data_path = appdata.root("chaoshead") / "custom.bin"
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("custom.bin", b"admin curated data")
    assert admin_client.put(root + "/apps/chaoshead/data", content=buf.getvalue(), headers=CSRF_HEADERS).status_code == 200
    assert data_path.read_bytes() == b"admin curated data"
    monkeypatch.setattr(apps, "AUTO_REFRESH", True)
    auth = _auth(_pair(admin_client)["key"])
    poll = root + "/device/apps?board=stopwatch"
    apps._checked.clear()
    assert admin_client.get(poll, headers=auth).status_code == 200
    assert state["zip_fetches"] == 1 and data_path.read_bytes() == b"admin curated data"
    bin_path = firmware.path("chaoshead")
    expected = bin_path.read_bytes()
    bin_path.write_bytes(expected[:-1] + bytes([expected[-1] ^ 1]))
    assert bin_path.stat().st_size == len(expected)
    apps._checked.clear()
    assert admin_client.get(poll, headers=auth).status_code == 200
    assert bin_path.read_bytes() == expected
    assert state["zip_fetches"] == 1 and data_path.read_bytes() == b"admin curated data"
    assert admin_client.post(api, headers=CSRF_HEADERS).status_code == 200
    assert state["zip_fetches"] == 1 and data_path.read_bytes() == b"admin curated data"


@pytest.mark.parametrize("damage", ["none", "short_bin", "invalid_sidecar", "no_receipt_write", "unreadable_receipt"])
def test_no_receipt_upgrade_preserves_existing_material_until_new_release(admin_client, app_data, fw_dir, monkeypatch, damage):
    import zipfile

    from app.companion import appdata, apps, firmware

    state, _ = _paired(app_data, monkeypatch, crc=None, bin_crc=1234)
    root = "/api/v1/companion"
    api = root + "/apps/chaoshead/import"
    assert admin_client.post(api, headers=CSRF_HEADERS).status_code == 200
    receipt = apps._receipt_path("chaoshead")
    receipt.unlink()  # deployed old version with files and no tracking
    if damage == "no_receipt_write":
        monkeypatch.setattr(apps, "_save_receipt", lambda *_: None)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("custom.bin", b"already on site")
    assert admin_client.put(root + "/apps/chaoshead/data", content=buf.getvalue(), headers=CSRF_HEADERS).status_code == 200
    assert not receipt.exists()
    if damage == "unreadable_receipt":
        receipt.write_bytes(b"bad receipt")
    override = appdata.root("chaoshead") / "custom.bin"
    bin_path = firmware.path("chaoshead")
    good = bin_path.read_bytes()
    sidecar = bin_path.with_suffix(".json")
    metadata = sidecar.read_bytes()
    if damage == "short_bin":
        bin_path.write_bytes(good[:-1])
    elif damage == "invalid_sidecar":
        sidecar.write_bytes(b"invalid")
    monkeypatch.setattr(apps, "AUTO_REFRESH", True)
    auth = _auth(_pair(admin_client)["key"])
    for _ in range(2):
        apps._checked.clear()
        assert admin_client.get(root + "/device/apps", headers=auth).status_code == 200
        assert override.read_bytes() == b"already on site" and state["zip_fetches"] == 1
        if damage in {"invalid_sidecar", "no_receipt_write"}:
            assert not receipt.exists()
        else:
            assert receipt.exists()
            assert bin_path.read_bytes() == good
    if damage == "invalid_sidecar":
        sidecar.write_bytes(metadata)
    newer, _ = _paired(app_data, monkeypatch, crc=None, bin_crc=1234, version="1.2.4")
    apps._checked.clear()
    assert admin_client.get(root + "/device/apps", headers=auth).status_code == 200
    assert newer["zip_fetches"] == 1 and not override.exists()
    assert firmware.info("chaoshead")["version"] == "1.2.4"


@pytest.mark.parametrize("kw", [
    {"sha_ok": False}, {"files": 99}, {"total": 5}, {"json_crc": 7}, {"bin_crc": 7},
    {"extra": {"ChaosHead/../evil": b"x"}}, {"entries": {"ChaosHead/../../evil": b"x"}},
])
def test_paired_import_rejects_mismatch_and_changes_nothing(admin_client, app_data, fw_dir, monkeypatch, kw):
    """sha256・files・bytes・manifest.json/manifest.bin の catalogCrc の不一致・zip slip は 422 で、置き場も bin も変わらず、一時の物が残らない。
    目的: 半端な素材が機器へ配られない。根拠: 2026-12-09 案 2（素材がそろってから bin を出す）。
    対象: api:POST /api/v1/companion/apps/{app_id}/import, file:backend/app/companion/apps.py"""
    from app.companion import firmware

    before = sorted(p.relative_to(app_data).as_posix() for p in app_data.rglob("*") if p.is_file())
    state, _ = _paired(app_data, monkeypatch, **kw)
    r = admin_client.post("/api/v1/companion/apps/chaoshead/import", headers=CSRF_HEADERS)
    assert r.status_code == 422
    assert sorted(p.relative_to(app_data).as_posix() for p in app_data.rglob("*") if p.is_file()) == before
    assert firmware.info("chaoshead", "stopwatch") is None and firmware.info("chaoshead", "cores3") is None
    assert _leftovers(app_data) == []


def test_paired_import_symlink_is_rejected(admin_client, app_data, fw_dir, monkeypatch):
    """素材の zip に symlink があれば拒否する（既存の import_zip と同じ検査）。対象: file:backend/app/companion/appdata.py
    目的: 取り込みの素材も symlink で外を指せない。根拠: zip slip・symlink の定番の対策。"""
    import zipfile

    from app.companion import appdata

    z = app_data.parent / "t.zip"
    with zipfile.ZipFile(z, "w") as f:
        zi = zipfile.ZipInfo("ChaosHead/link")
        zi.external_attr = 0o120777 << 16
        f.writestr(zi, "/etc/passwd")
    with pytest.raises(Exception) as e:
        appdata.stage_zip_file("chaoshead", z, "ChaosHead/", 1, 11, None)
    assert getattr(e.value, "status_code", 0) == 422 and _leftovers(app_data) == []


def test_paired_import_rolls_back_data_when_publish_fails(admin_client, app_data, fw_dir, monkeypatch):
    """bin の公開が失敗したら、置き場（と目録）を古い物へ戻す。
    目的: bin が出ないのに素材だけ新しくなる状態を残さない。根拠: 2026-12-09 案 2（途中で失敗したら何も変えない）。
    対象: file:backend/app/companion/apps.py"""
    from app.companion import appdata, firmware

    old_index = appdata.get_index("chaoshead")
    _paired(app_data, monkeypatch)

    def boom(*a, **k):
        raise RuntimeError("disk full")

    monkeypatch.setattr(firmware, "publish", boom)
    with pytest.raises(RuntimeError):
        from app.companion import apps
        apps.import_latest("chaoshead")
    assert (app_data / "a.bin").read_bytes() == bytes(range(100)) and not (app_data / "ChaosHead").exists()
    assert appdata.get_index("chaoshead") == old_index
    assert _leftovers(app_data) == []


def test_paired_import_restores_first_board_bin_when_second_publish_fails(admin_client, app_data, fw_dir, monkeypatch):
    """2 機種目の公開が失敗したら、先に公開した機種の bin も前の物へ戻す（素材だけ戻して bin が新しいままの組を残さない）。
    目的: 素材と bin の組を崩さない。根拠: 2026-12-09 案 2 のレビュー（機種ごとの公開の途中失敗）。対象: file:backend/app/companion/apps.py"""
    from app.companion import apps, firmware

    _paired(app_data, monkeypatch)
    real = firmware.publish
    before = {b: (firmware.path("chaoshead", b).read_bytes() if firmware.path("chaoshead", b).exists() else None) for b in ("stopwatch", "cores3")}
    calls = []

    def second_fails(version, data, kind, notes="", board="stopwatch", look=None):
        calls.append(board)
        if len(calls) == 2:
            raise RuntimeError("disk full")
        return real(version, data, kind, notes=notes, board=board, look=look)

    monkeypatch.setattr(firmware, "publish", second_fails)
    with pytest.raises(RuntimeError):
        apps.import_latest("chaoshead")
    assert len(calls) == 2
    after = {b: (firmware.path("chaoshead", b).read_bytes() if firmware.path("chaoshead", b).exists() else None) for b in ("stopwatch", "cores3")}
    assert after == before
    assert not (app_data / "ChaosHead").exists() and _leftovers(app_data) == []


def test_import_without_data_key_is_unchanged(admin_client, app_data, fw_dir, monkeypatch):
    """manifest に data が無いアプリは今までどおり bin だけ。素材は触らず、zip も取らない。
    目的: 既存のアプリへの影響なし。根拠: 2026-12-09 案 2。対象: file:backend/app/companion/apps.py"""
    state, _ = _paired(app_data, monkeypatch, data_key=False)
    r = admin_client.post("/api/v1/companion/apps/chaoshead/import", headers=CSRF_HEADERS)
    assert r.status_code == 200 and state["zip_fetches"] == 0
    assert (app_data / "a.bin").exists() and _leftovers(app_data) == []
