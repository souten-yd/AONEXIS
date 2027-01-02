"""送られて来る本文の大きさの上限と、422 の答え。

目的: ログインしていない人の大きな本文で、メモリと置き場が埋まらない。添付・Files・LLM の長い文脈・写し・Add-on への中継は、今までどおり通る。
評価: 長さを名乗る物は 1 バイトも読まずに、名乗らない物は上限を超えた所で 413。大きい物を受ける口は、口の側の上限より先に断られない。
      本体の口を全部並べ、ファイルを受ける口・本文をそのまま読む口が、表か「小さい」の一覧にある。422 の答えに、送った値が無い。
対象: file:backend/app/security/body_limit.py, file:backend/app/main.py, config:security.max_body_mb
根拠: 2027-01-02 の守りの見直し
"""
from __future__ import annotations

import asyncio
import importlib
import inspect
import re

import pytest

from app.config import get_config
from app.security.body_limit import MB, WIDE, BodyLimit, limit_for
from tests.conftest import CSRF_HEADERS
from tests.routes_of import routes_of
from tests.test_every_entry_is_guarded import with_optional_entries  # noqa: F401 - 設定で足される入口も載せる

LOGIN = "/api/v1/auth/login"


def _ask(app, path: str, chunks: list[bytes], *, length: int | None = None, name: bool = False) -> tuple[int, bytes, int]:
    """本文を小分けで送る。(状態・答え・読まれた小分けの数)"""
    read, sent = 0, []

    async def receive():
        nonlocal read
        if read >= len(chunks):
            return {"type": "http.disconnect"}
        read += 1
        return {"type": "http.request", "body": chunks[read - 1], "more_body": read < len(chunks)}

    async def send(message):
        sent.append(message)

    headers = [(b"host", b"testserver"), (b"content-type", b"application/json"), (b"x-requested-with", b"ControlDeck")]
    headers.append((b"content-length", str(length).encode()) if name else (b"transfer-encoding", b"chunked"))
    scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "POST", "scheme": "http", "path": path, "raw_path": path.encode(),
             "query_string": b"", "root_path": "", "headers": headers, "client": ("127.0.0.1", 50000), "server": ("testserver", 80)}
    asyncio.run(app(scope, receive, send))
    starts = [m["status"] for m in sent if m["type"] == "http.response.start"]
    assert len(starts) == 1
    return starts[0], b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body"), read


def test_a_large_body_is_refused_before_it_is_read(client):
    from app.main import app

    status, answer, read = _ask(app, LOGIN, [b"x" * MB] * 64, length=64 * MB, name=True)
    assert (status, read) == (413, 0) and len(answer) < 300 and "2 MB" in answer.decode()
    status, answer, read = _ask(app, LOGIN, [b"x" * MB] * 64)
    assert status == 413 and read == 3 and len(answer) < 300
    assert client.post(LOGIN, content=b'{"username":"a","password":"' + b"x" * (3 * MB) + b'"}', headers=CSRF_HEADERS).status_code == 413


def test_ordinary_bodies_pass_and_a_disconnect_is_left_alone(client):
    from app.main import app

    assert client.post(LOGIN, json={"username": "nobody"}, headers=CSRF_HEADERS).status_code == 422      # 中まで届いた（ログインの回数の制限は数えさせない）
    status, answer, read = _ask(app, LOGIN, [b'{"username":', b'"nobody"}'])
    assert (status, read) == (422, 2) and "password" in answer.decode()


def test_the_inside_sees_a_cut_and_a_started_answer_is_not_rewritten():
    """上限を超えたとき、中は「途中で切れた」と見て後始末をする。もう返し始めた答えに、413 を重ねない。"""
    seen = []

    async def early(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        while (message := await receive())["type"] == "http.request":
            seen.append(len(message["body"]))
        seen.append(message["type"])
        await send({"type": "http.response.body", "body": b"cut"})

    assert _ask(BodyLimit(early), LOGIN, [b"x" * MB] * 5) == (200, b"cut", 3)
    assert seen == [MB, MB, "http.disconnect"]

    async def breaks(scope, receive, send):
        while (await receive())["type"] == "http.request":
            pass
        raise RuntimeError("途中で切れた")

    assert _ask(BodyLimit(breaks), LOGIN, [b"x" * MB] * 5)[0] == 413
    with pytest.raises(RuntimeError):                               # 上限と関係の無い失敗は、そのまま
        _ask(BodyLimit(breaks), LOGIN, [b"x"])


def test_the_limit_can_be_changed_and_turned_off(monkeypatch):
    monkeypatch.setattr(get_config().security, "max_body_mb", 5)
    assert limit_for(LOGIN) == 5 * MB and limit_for("/api/v1/apps/3/icon") == 5 * MB      # 表は、ふだんの上限より狭めない
    monkeypatch.setattr(get_config().security, "max_body_mb", 0)
    assert limit_for(LOGIN) is None
    assert _ask(BodyLimit(_ok), LOGIN, [b"x" * MB] * 5) == (200, b"5", 5)


async def _ok(scope, receive, send):
    count, more = 0, True
    while more:
        message = await receive()
        count, more = count + 1, message.get("more_body")
    await send({"type": "http.response.start", "status": 200, "headers": []})
    await send({"type": "http.response.body", "body": str(count).encode()})


# (道, 口の側の上限がある所)。表の値は、口の側の上限より狭くしない（狭いと、今まで通った物が通らなくなる）
OWN = (
    ("/api/v1/chat/conversations/c1/attachments", "app.workflows.archive_import:MAX_ARCHIVE_BYTES"),
    ("/api/v1/chat/conversations/c1/attachments", "app.workflows.chat_attachments:MAX_ATTACHMENT_BYTES"),
    ("/api/v1/chat/asr/transcribe", "app.workflows.asr:MAX_AUDIO_BYTES"),
    ("/api/v1/llm/v1/audio/transcriptions", "app.models_mgmt.gateway_infer:MAX_AUDIO_BYTES"),
    ("/api/v1/terminals/attachments", "app.terminals.attachments:MAX_ATTACHMENT_BYTES"),
    ("/api/v1/files/text", "app.files.service:TEXT_MAX_BYTES"),
    ("/api/v1/knowledge/collections/x/import", "app.knowledge.bulk:MAX_IMPORT_BYTES"),
    ("/api/v1/companion/firmware", "app.companion.firmware:MAX_BYTES"),
    ("/api/v1/companion/apps/x/data", "app.companion.appdata:MAX_ZIP_BYTES"),
    ("/api/v1/addon-runtime/x/files/outputs/o/content", "app.addon_runtime.grants:MAX_TRANSFER_BYTES"),
    ("/api/v1/addon-runtime/x/jobs/j/staged", "app.addon_runtime.grants:STAGED_MAX_BYTES"),
    ("/api/v1/addon-runtime/x/ai/complete", "app.addon_runtime.ai:MAX_REQUEST_JSON_BYTES"),
    ("/addon-frame/x/a/b", "app.addons.proxy:MAX_REQUEST_BYTES"),
    ("/project-view/r/1/t/a", "app.project_lab.webview:MAX_REQUEST_BYTES"),
    ("/api/v1/at/x/files/text", "app.addons.desk:BODY_LIMIT"),
    ("/api/v1/llm/v1/lend/desk/api", "app.addons.desk:BODY_LIMIT"),
    ("/api/v1/llm/v1/lend/uploads/u", "app.addons.lending:CHUNK_LIMIT"),
    ("/api/v1/llm/v1/lend/standby/copies/c/blocks", "app.standby.snapshot:PACK"),
)


def test_the_places_that_take_large_things_are_wide_enough():
    for path, where in OWN:
        module, name = where.split(":")
        assert limit_for(path) >= getattr(importlib.import_module(module), name) + 64 * 1024, path
    assert limit_for("/api/v1/files/uploads/u/chunk") > 8 * MB and limit_for("/api/v1/llm/v1/chat/completions") >= 100 * MB
    assert limit_for("/appview/3/upload") >= 256 * MB and limit_for("/api/v1/speech/haas-v15/reference") > 24 * MB
    assert limit_for("/api/v1/knowledge/uploads") > get_config().knowledge.max_upload_mb * MB
    for path in (LOGIN, "/api/v1/hooks/t", "/api/v1/commander/teams", "/api/v1/files/uploads", "/api/v1/terminals/attachments/x"):
        assert limit_for(path) == 2 * MB, path


# ファイルや生の本文を受けるが、2 MB で足りる口（口の側の上限か、受ける物の大きさ）
SMALL = {
    "/api/v1/hooks/{token}": "外からの知らせ。履歴に残す入力で、大きい物は入れない",
    "/api/v1/companion/device/talk": "録音は 30 秒（1 MB）まで",
    "/api/v1/companion/device/diag": "16 KB まで",
    "/api/v1/companion/device/screenshot": "200 KB まで",
    "/api/v1/companion/device/saves/{app}": "64 KB まで",
    "/api/v1/chat/conversations/{conv_id}/attachments/from-machine": "ほかの機械の道だけ。中身は本体が取りに行く",
    "/api/v1/link/pair": "4 KB まで",
}
RAW = re.compile(r"request\.(?:stream|body|json|form)\(|_read\(request|_body\(request|_secret_body\(|UploadFile")


def test_every_place_that_takes_files_or_raw_bodies_is_known():
    """口を足した人が、大きい物を受けることを表へ書き忘れない。"""
    from app.main import app

    unknown, seen = [], set()
    for route in routes_of(app.routes):
        endpoint = getattr(route, "endpoint", None)
        if not (getattr(route, "methods", None) or set()) & {"POST", "PUT", "PATCH"} or endpoint is None:
            continue
        if not RAW.search(inspect.getsource(endpoint)):
            continue
        sample = re.sub(r"\{[^}]*\}", "x", route.path)
        seen.add(route.path)
        if limit_for(sample) == 2 * MB and route.path not in SMALL:
            unknown.append(route.path)
    assert unknown == [], "大きい物を受けるなら body_limit.WIDE へ、2 MB で足りるなら SMALL へ書いてください"
    assert sorted(set(SMALL) - seen) == [] and len(seen) > 25
    paths = [re.sub(r"\{[^}]*\}", "x", route.path) for route in routes_of(app.routes)]
    for pattern, _ in WIDE:                                          # 無くなった口の行を残さない
        shape = re.compile(re.escape(pattern).replace(r"\*\*", ".*").replace(r"\*", "[^/]+"))
        assert any(shape.fullmatch(path) for path in paths), pattern


def test_the_422_answer_does_not_hold_what_was_sent(client):
    secret = "ひみつの値-0123456789"
    response = client.post(LOGIN, json={"username": [secret], "password": {"a": secret}}, headers=CSRF_HEADERS)
    assert response.status_code == 422 and secret not in response.text and "0123456789" not in response.text
    assert all(set(item) == {"type", "loc", "msg"} for item in response.json()["detail"])
    assert ["body", "username"] in [item["loc"] for item in response.json()["detail"]]
    many = client.post("/api/v1/auth/login", json={"username": "x" * MB, "password": ["y"] * 1000, "z" * 5000: 1}, headers=CSRF_HEADERS)
    assert many.status_code == 422 and len(many.content) < 2000
