"""目的: tmux から端末の様子を読めないときに、「1 つも無い」「終わった」と答えない。
評価: ①端末・コンソール・OpenCode の一覧は 503 と理由を返す ②端末へのつなぎは 4500（画面はつなぎ直しを続ける。4404 は「終わった」の意味）③予約の実行は、投げずに理由つきで見送る（投げると記録が「実行中」のまま残る）。
対象: file:backend/app/terminals/manager.py, file:backend/app/main.py, file:backend/app/terminals/router.py, file:backend/app/terminals/automation.py, feature:terminal
根拠: 2027-01-01、一覧が読めないときに空を返す形をやめた（作業中の CLI を「終了」と書いていた）。受け手が 1 か所でも抜けると、500 か、止まったままの記録になる。
"""
from __future__ import annotations

import pytest
from starlette.websockets import WebSocketDisconnect

from app.terminals import automation
from app.terminals.manager import SessionStateError, manager


@pytest.fixture
def unreadable(monkeypatch):
    def fail():
        raise SessionStateError("ターミナルの一覧を読めませんでした")

    monkeypatch.setattr(manager, "list_sessions", fail)


@pytest.fixture
def opencode_routes():
    """OpenCode を使わない機械では口ごと無い。この試験の間だけ付ける。"""
    from app import main

    had = bool(main._opencode_routes)      # noqa: SLF001
    main._opencode(True)      # noqa: SLF001
    yield
    main._opencode(had)      # noqa: SLF001


@pytest.mark.parametrize("path", ["/terminals", "/commander/consoles", "/opencode/sessions"])
def test_every_list_says_it_could_not_read(admin_client, unreadable, opencode_routes, path):
    answer = admin_client.get("/api/v1" + path)
    assert answer.status_code == 503 and answer.json()["detail"] == "ターミナルの一覧を読めませんでした"


def test_connecting_is_not_told_that_the_session_ended(admin_client, unreadable):
    url = "/api/v1/terminals/01234567/connect?clientInstanceId=unreadable-test-01&connectionGeneration=1"
    with pytest.raises(WebSocketDisconnect) as closed, admin_client.websocket_connect(url, headers={"origin": "http://testserver"}) as ws:
        ws.receive_text()
    assert closed.value.code == 4500


def test_a_scheduled_run_is_skipped_with_the_reason(unreadable):
    assert automation.session_condition("terminal", "01234567", "always", "") == (False, "ターミナルの一覧を読めませんでした", None)
