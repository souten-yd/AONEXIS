"""応答の圧縮。逐次流すものは縮めない。"""

from __future__ import annotations

from app.security.compression import SelectiveGZipMiddleware


def _scope(path: str, accept: str = "*/*") -> dict:
    return {
        "type": "http",
        "path": path,
        "headers": [(b"accept", accept.encode()), (b"accept-encoding", b"gzip")],
    }


def test_static_and_api_responses_are_compressed():
    plain = SelectiveGZipMiddleware._plain
    assert plain(_scope("/addon-frame/sonic-forge/app.js")) is False
    assert plain(_scope("/api/v1/terminals")) is False
    assert plain(_scope("/")) is False


def test_the_llm_gateway_is_left_alone():
    """token を 1 つずつ返す経路を縮めると、まとめてからでないと出せなくなる。"""
    plain = SelectiveGZipMiddleware._plain
    assert plain(_scope("/api/v1/llm/v1/chat/completions")) is True
    assert plain(_scope("/api/v1/llm/v1/models")) is True


def test_event_streams_are_left_alone_wherever_they_are():
    plain = SelectiveGZipMiddleware._plain
    assert plain(_scope("/api/v1/workflows/events", accept="text/event-stream")) is True
    assert plain(_scope("/api/v1/workflows/events", accept="application/json")) is False


def test_websocket_scopes_are_never_touched():
    assert SelectiveGZipMiddleware._plain({"type": "websocket", "path": "/x", "headers": []}) is False


def test_the_addon_frame_actually_shrinks(admin_client):
    """実際に縮むこと。ここが効かないと携帯では待ち時間になる。"""
    response = admin_client.get(
        "/addon-frame/sonic-forge/app.js", headers={"Accept-Encoding": "gzip"}
    )
    if response.status_code != 200:
        import pytest

        pytest.skip("sonic-forge が入っていない")
    assert response.headers.get("content-encoding") == "gzip"


def test_files_that_cannot_shrink_are_sent_as_they_are(admin_client, tmp_path, monkeypatch):
    """目的: 縮まない中身（モデル・PDF など）を縮め直して、受け渡しを遅くしない。
    評価: gzip を受けられる相手でも、.bin と .pdf はそのままの長さ（Content-Length つき）で届き、文のファイルは縮む。
    対象: file:backend/app/security/compression.py
    根拠: 2026-12-28 利用者「スループットを高速化すること」。同じ機械の中の受け渡しが 1 秒 42 MB で頭打ちだった（実測）。"""
    from app.files import service as files

    monkeypatch.setattr(files, "allowed_roots", lambda: [tmp_path])
    data = bytes(range(256)) * 1024
    for name, small in (("a.bin", False), ("a.pdf", False), ("a.txt", True)):
        (tmp_path / name).write_bytes(b"a" * len(data) if small else data)
        answer = admin_client.get("/api/v1/files/download", params={"path": str(tmp_path / name)}, headers={"Accept-Encoding": "gzip"})
        assert answer.status_code == 200 and len(answer.content) == len(data)
        assert (answer.headers.get("content-encoding") == "gzip") is small
        assert small or answer.headers["content-length"] == str(len(data))
