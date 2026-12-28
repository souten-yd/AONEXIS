"""会話の LLM が 1 回で作る、Nexarch への依頼書の下書きの試験（OpenCode を動かせない機械）。

目的: 箱を作れない司令塔の会話からも、下書き → 直して任せる → ほかの機械で走る、ができること。会話に無いことを作り話で埋めず、守る会話は手元の LLM だけで書くこと。
評価: 決まった答えを返す偽のモデルで会話を送り、返事・板の下書き・モデルへ渡った物・偽の貸す側へ届いた依頼を見る。
対象: file:backend/app/workflows/team_draft.py, file:backend/app/workflows/chat_persist.py, api:GET /api/v1/commander/team-projects, api:POST /api/v1/chat/conversations/{conv_id}/send
根拠: 2026-12-27 利用者「Mac で開始した AI アシスタントの作業も、ネクサークを使いたい」。司令塔では OpenCode 用の箱を作れない（docs/remote-teams.md）。
"""
from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path

import pytest

from app.commander import team_machines, teams
from app.integrations.opencode import provider
from app.workflows import chat_persist, team_draft
from tests.conftest import CSRF_HEADERS
from tests.test_addon_borrowing import mocks, no_local, world  # noqa: F401 - fixture
from tests.test_commander_team_t3a import _clean_store, env  # noqa: F401 - fixture
from tests.test_commander_team_t3b import _clean_settings_and_models  # noqa: F401 - fixture
from tests.test_remote_teams import board  # noqa: F401 - fixture
from tests.test_team_bundle import work  # noqa: F401 - fixture

CHAT = "/api/v1/chat/conversations"
LOCAL = "http://127.0.0.1:8081/v1"
BRIEF = {"goal": "一覧に色を付ける", "background": "青に決めた", "acceptance": "", "out_of_scope": "", "constraints": "", "reply": ""}


class Model:
    """決まった答えを順に返す偽のモデル。届いた要求を残す。"""

    def __init__(self) -> None:
        self.answers: list[str] = []
        self.asked: list = []

    async def complete(self, request) -> str:
        self.asked.append(request)
        return self.answers.pop(0)

    async def _timed_prepare(self, request) -> None:
        """守る会話が、手元のモデルを起こして確かめる口（起きているものとして通す）。"""

    def will(self, *answers) -> None:
        self.answers = [a if isinstance(a, str) else json.dumps(a, ensure_ascii=False) for a in answers]
        self.asked.clear()


@pytest.fixture()
def model(monkeypatch):
    from app.models_mgmt import runtime_provider

    fake = Model()
    monkeypatch.setattr(runtime_provider, "provider_for_base_url", lambda url: fake)
    monkeypatch.setattr(provider, "box_missing", lambda: True)

    async def no_title(*args, **kwargs):
        return None

    monkeypatch.setattr(chat_persist, "_refine_title", no_title)      # 題名づくりは、下書きの後の別の生成
    return fake


@pytest.fixture()
def place(tmp_path, monkeypatch) -> Path:
    """CodeDEV の代わり。プロジェクトが 2 つある。"""
    from app import config
    from app.config import get_config

    root = tmp_path / "root"
    for name in ("one", "two"):
        (root / name).mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(config, "codedev_dir", lambda: root)
    monkeypatch.setattr(get_config().commander, "workdir_roots", [str(root)])
    return root


def talk(client, text: str, *, conversation: str = "", confidential: bool = False, **body) -> tuple[str, dict]:
    """1 回送って、終わった回答を返す。"""
    if not conversation:
        conversation = client.post(CHAT, json={"confidential": confidential}, headers=CSRF_HEADERS).json()["id"]
    sent = client.post(f"{CHAT}/{conversation}/send", headers=CSRF_HEADERS,
                       json={"content": text, "mode": "chat", "mode_choice": "chat", "code_team": True, "base_url": LOCAL, "model": "local-default", **body})
    assert sent.status_code == 201, sent.text
    for _ in range(200):
        rows = client.get(f"{CHAT}/{conversation}/messages").json()["messages"]
        row = next(m for m in rows if m["id"] == sent.json()["assistant_message_id"])
        if row["status"] != "generating":
            return conversation, row
        time.sleep(0.05)
    raise AssertionError("終わりません")


def drafts(conversation: str) -> list[dict]:
    return [t for t in teams.load_all() if (t.get("origin") or {}).get("conversation_id") == conversation]


def test_toggle_draft_edit_and_run_on_the_other_machine(board, model, monkeypatch):  # noqa: F811
    """目的: OpenCode を動かせない機械で、入切 → 下書き → 直して任せる → ほかの機械で走る、が通ること。
    評価: 動かせる機械があると分かり、会話の LLM へは道具なしの 1 回だけ頼む。下書きは任せるまで走らず、直した文が推論 PC へ届く。
    対象: chat_persist._team_draft_turn・team_machines.overview。根拠: 調整役の追加の依頼（2026-12-28）。"""
    from app import config

    monkeypatch.setattr(config, "codedev_dir", lambda: board.work.parent)
    seen = board.client.get("/api/v1/commander/team-machines").json()
    assert seen["opencode"] is False and seen["machines"][0]["ready"] is True
    listed = board.client.get("/api/v1/commander/team-projects").json()
    assert board.work.name in [p["name"] for p in listed["projects"]]
    model.will(BRIEF)
    conversation, row = talk(board.client, "一覧に青を付けて。チームに任せたい", code_project=board.work.name)
    assert row["status"] == "completed" and "この内容で任せる" in row["content"] and "受け入れ条件・守ること" in row["content"], row
    [request] = model.asked
    assert request.response_format["schema"]["required"] == [*team_draft.FIELDS, "reply"] and "[利用者]\n一覧に青を付けて" in request.messages[-1]["content"]
    [team] = drafts(conversation)
    assert "一覧に色を付ける" in team["draft"]["text"] and "受け入れ条件" not in team["draft"]["text"] and not team.get("leader_run") and board.lender.team is None
    assert Path(team["workdir"]) == board.work.resolve() and team["owner_user_id"] == board.world.user_id
    assert board.client.get(f"{CHAT}/{conversation}/messages").json()["conversation"]["code_team"] is True

    assert board.start(team["id"], text="## 目的\n一覧を青にする").status_code == 200
    board.running(team["id"])
    assert board.lender.team["text"] == "## 目的\n一覧を青にする"


def test_next_message_rewrites_the_draft(admin_client, model, place):
    """目的: 続けて話すと、同じ下書きを直すこと（作業場所を選び直したら、そこで作り直す）。
    評価: 2 回目はモデルへ今の下書きが渡り、チームは 1 つのまま。作業場所を言わなくても前の所で続く。別のプロジェクトを選ぶと、その場所の 1 つだけになる。
    対象: team_draft.write・save。根拠: 2026-11-29 の評価（直すたびに下書きが増えた）。"""
    model.will(BRIEF)
    conversation, _ = talk(admin_client, "色を付けて", code_project="one")
    [first] = drafts(conversation)
    model.will({**BRIEF, "acceptance": "320px で崩れない", "reply": "緑も要りますか"})
    _, row = talk(admin_client, "320px でも崩れないように", conversation=conversation)
    assert "いまの下書き:\n## 目的\n一覧に色を付ける" in model.asked[0].messages[-1]["content"]
    [again] = drafts(conversation)
    assert again["id"] == first["id"] and "320px" in again["draft"]["text"] and "緑も要りますか" in row["content"]
    model.will(BRIEF)
    talk(admin_client, "やっぱり two で", conversation=conversation, code_project="two")
    [moved] = drafts(conversation)
    assert Path(moved["workdir"]).name == "two"


@pytest.mark.parametrize("answers, tries, says", [
    (["すみません、書けません", BRIEF], 2, "依頼書の下書き「一覧に色を付ける」を作りました"),
    (["{", json.dumps({"goal": 3})], 2, team_draft.BROKEN),
    ([{**BRIEF, "goal": "", "reply": "何を作りますか？"}], 1, "何を作りますか？"),
])
def test_broken_or_unclear_answers(admin_client, model, place, answers, tries, says):
    """目的: 壊れた答えは 1 回だけ頼み直し、目的が分からないときは作らずに聞くこと。
    評価: 頼んだ回数・返事・下書きの有無。対象: team_draft.write。根拠: 調整役の追加の依頼（作り話で埋めない）。"""
    model.will(*answers)
    conversation, row = talk(admin_client, "チームにお願い", code_project="one")
    assert len(model.asked) == tries and says in row["content"] and row["status"] == "completed"
    assert len(drafts(conversation)) == (1 if answers[-1] is BRIEF else 0)


def test_asks_for_a_place_first(admin_client, model, place):
    """目的: 作業場所が決まっていなければ、選んでから頼むよう案内し、何も作らないこと。
    評価: モデルを呼ばず、プロジェクトも増えない。対象: chat_persist._team_draft_turn。根拠: 調整役の追加の依頼。"""
    conversation, row = talk(admin_client, "チームに任せて")
    assert row["content"] == team_draft.CHOOSE_PLACE and not model.asked and not drafts(conversation)
    assert sorted(p.name for p in place.iterdir()) == ["one", "two"]


def test_protected_conversation_uses_only_the_local_model(admin_client, model, place, monkeypatch):
    """目的: 守る会話では、手元の LLM だけで下書きを作り、チームも手元の LLM だけの物にすること。
    評価: 外のモデルを選ぶと送る前に断る。手元のモデルへは守る印つきで届き、下書きは local_only。対象: chat_persist._team_draft_turn・team_draft.save。
    根拠: AGENTS.md の守る資料の決まり・docs/remote-teams.md の守る会話。"""
    from app.security import chat_local, offline

    monkeypatch.setattr(chat_local, "target", lambda url, name: (LOCAL, "local-default"))
    conversation = admin_client.post(CHAT, json={"confidential": True}, headers=CSRF_HEADERS).json()["id"]
    outside = admin_client.post(f"{CHAT}/{conversation}/send", headers=CSRF_HEADERS,
                                json={"content": "x", "mode": "chat", "code_team": True, "code_project": "one", "base_url": "http://127.0.0.1:1/api/v1", "model": "cloud:openrouter/x"})
    assert outside.status_code == 409 and not model.asked
    seen: list[bool] = []
    complete = model.complete

    async def watched(request):
        seen.append(offline.in_confidential_scope())
        return await complete(request)

    monkeypatch.setattr(model, "complete", watched)
    model.will(BRIEF)
    _, row = talk(admin_client, "秘密の一覧に色を", conversation=conversation, code_project="one")
    assert row["status"] == "completed", row
    assert seen == [True] and model.asked[0].base_url == LOCAL and model.asked[0].confidential is True
    [team] = drafts(conversation)
    assert team["local_only"] is True


def test_needs_the_same_permission_as_the_tool(admin_client, model, place, monkeypatch):
    """目的: 端末の権限が無い人は、この道でもチームの下書きを作れないこと。
    評価: 送る前に 403。いつもの会話は送れる。対象: chat_persist._start_send_guarded。根拠: agent_mcp の道具と同じ条件。"""
    from app.security import deps

    real = deps.user_permissions
    monkeypatch.setattr(deps, "user_permissions", lambda user: real(user) - {"terminal.use"})
    conversation = admin_client.post(CHAT, json={}, headers=CSRF_HEADERS).json()["id"]
    body = {"content": "任せて", "mode": "chat", "code_project": "one", "base_url": LOCAL, "model": "local-default"}
    assert admin_client.post(f"{CHAT}/{conversation}/send", json={**body, "code_team": True}, headers=CSRF_HEADERS).status_code == 403
    assert admin_client.get("/api/v1/commander/team-projects").status_code == 403


def test_the_place_of_the_card_says_what_it_waits_for(monkeypatch):
    """目的: 下書きを待つ間、相手の機械を起こしているなら、そう出す。評価: 待ちの段を順に返させ、流れた文を見る。
    対象: chat_persist._say_drafting。根拠: 2026-12-28 の評価。約 19 秒、何も出ないままだった。"""
    from app.models_mgmt import model_wait

    states = [("prefill", "読み込み中（プリフィル）"), ("loading", "推論 PC を起こしています（約 40 秒）"), ("loading", "推論 PC を起こしています（約 40 秒）"), ("waiting", "応答待ち")]

    async def current(base_url, name):
        if not states:
            raise asyncio.CancelledError
        phase, detail = states.pop(0)
        return {"phase": phase, "detail": detail}

    class Job:
        said: list[str] = []

        def log(self, message, *, phase, label, **_):
            assert (message, phase) == ("progress", "team_draft")
            self.said.append(label)

    monkeypatch.setattr(model_wait, "current", current)
    monkeypatch.setattr(model_wait, "WAIT_POLL_SECONDS", 0)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(chat_persist._say_drafting(Job(), LOCAL, "auto"))
    assert Job.said == ["下書きを作っています", "下書きを作っています。推論 PC を起こしています（約 40 秒）", "下書きを作っています"]


def test_where_opencode_runs(monkeypatch):
    """目的: 箱が要る機械で箱を作れないときだけ、会話の LLM の道に切り替わること（OpenCode が動く機械は今までどおり）。
    評価: 箱の要る・要らない、podman の有無、設定の組み合わせ。対象: provider.box_missing・team_machines._opencode_runs。根拠: provider の「箱が使えないので、OpenCode を動かしません」と同じ判定。"""
    for needs, podman, isolation, missing in ((True, None, "box", True), (True, "/x/podman", "box", False), (False, None, "box", False), (True, None, "host", False)):
        monkeypatch.setattr(type(provider.host), "needs_box", needs, raising=False)
        monkeypatch.setattr(provider.host, "tool", lambda name, found=podman: found, raising=False)
        monkeypatch.setattr(provider, "get_settings", lambda how=isolation: {"isolation": how})
        assert provider.box_missing() is missing
    from app.features import registry

    monkeypatch.setattr(registry, "is_enabled", lambda name: False)
    assert team_machines._opencode_runs() is False  # noqa: SLF001
