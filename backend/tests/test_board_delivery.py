"""目的: 板の配達（board/delivery.py）が表・控えのどちらの機械でも動き、受け持ちを 1 回だけ手放せる（board/swarm_claim.release）ことを守る。
評価: ①配達の見回りは main.py で only_active の外にあり、news_loop は送り箱と延長を呼ばない（控えで貯まったままにならない・表で 2 重に送らない）
②止まっていた Noesis（偽物）が戻ると、貯まった分が 1 回だけ届き、もう 1 度回しても送らない ③release は板へ 1 回だけ resume を送り、2 度目は何もしない。
checkpoint を渡せば手放す前に送り箱へ入り、uid は取得の番号から決まる（同じ物は 1 件）。秘密らしい値の checkpoint は書かずに手放す。板へ届かなくても結び付きは消える
④配り直しの acquire は、残っていた前の受け持ちを先に手放す ⑤起動後の release_orphans は、実行の無い受け持ちだけを手放し、走っている・取ったばかり・review の物は残す
⑥担い手の中継は team_worker で起こし（リーダーの口は今まで通り）、板で受け持った仕事の担い手にだけ、checkpoint の残し方を 1 段落足す（板を使わない実行の文は変えない）。
⑦交代の入れ替えで退けた、この機械の前の送り箱の未送信が、新しい送り箱へ足される（同じ uid は 1 件・送り済みと死んだ手紙は足さない・区分も継ぐ・2 度呼んでも増えない）。
⑧届かないまま 10 分を過ぎた書き込み・断られた書き込みが、ホームの要対応に 1 行ずつ出る。届けば消える。送り箱の無い機械では何も出ず、ファイルも作らない。
対象: file:backend/app/alerts/home_notice.py, file:backend/app/standby/swap.py, file:backend/app/board/delivery.py, file:backend/app/board/swarm_claim.py, file:backend/app/board/outbox.py, file:backend/app/main.py, file:backend/app/commander/team_runner.py, file:backend/app/maintenance/cli_box.py, route:mcp-board
根拠: docs/design-board-and-cli.md 2.2・2.4（控えの機械でも届ける・受け持ちを宙に浮かせない）・利用者 2026-12-28「切断・再起動・停電に耐える」「途中の仕事はほかの機械が引き継ぐ」。外へ通信しない（hub_link.call は偽物）。
"""
from __future__ import annotations

import asyncio
import inspect
import json
import time

import pytest

from app.board import delivery, guard, heartbeat, outbox, scope_guard, settings, swarm_claim
from app.news import hub_link

TEAM = {"id": "t0001", "swarm": True, "data_class": "public", "tasks": [{"id": 3, "title": "画面を直す", "goal": "ボタンを直す", "files": ["a.tsx"], "status": "doing"}]}
MEMBER = {"cli": "claude", "model": "sonnet"}


@pytest.fixture(autouse=True)
def env(tmp_path, monkeypatch):
    outbox.forget()
    monkeypatch.setattr(outbox, "path", lambda: tmp_path / "board" / "outbox.sqlite3")
    monkeypatch.setattr(settings, "_path", lambda: tmp_path / "board" / "settings.json")
    monkeypatch.setattr(scope_guard, "_path", lambda: tmp_path / "board" / "scopes.json")
    monkeypatch.setattr(swarm_claim, "_path", lambda: tmp_path / "board" / "swarm-links.json")
    monkeypatch.setattr(scope_guard, "scope_dirs", lambda: [])
    monkeypatch.setattr(guard, "check_content_sync", lambda texts: None)
    monkeypatch.setattr(hub_link, "ready", lambda state=None: True)
    heartbeat._beats.clear()
    yield
    outbox.forget()
    heartbeat._beats.clear()


class Hub:
    """偽の Noesis。down の間は通信の失敗。posts は届いた uid（重複は duplicate と答える）。"""

    def __init__(self):
        self.down, self.posts, self.calls = False, [], []

    def __call__(self, method, path, **kw):
        if self.down:
            raise hub_link.HubError("つながりません", 0)
        body = kw.get("json_body") or {}
        self.calls.append((path, body))
        if path == "/board/posts":
            out = []
            for p in body["posts"]:
                out.append({"uid": p["uid"], "status": "duplicate" if p["uid"] in self.posts else "ok", "id": len(self.posts)})
                if p["uid"] not in self.posts:
                    self.posts.append(p["uid"])
            return {"results": out}
        if path == "/board/claim":
            return {"task": {"uid": body["task_uid"] or "nx-t0001-3", "scope": {"paths": ["a.tsx"]}}, "token": 9, "branch": "b"}
        return {"ok": True}

    def moves(self):
        return [(p, b.get("to")) for p, b in self.calls if p.endswith("/transition")]


@pytest.fixture
def hub(monkeypatch):
    h = Hub()
    monkeypatch.setattr(hub_link, "call", h)
    return h


def post(uid):
    return {"uid": uid, "kind": "message", "sens": "public", "schema_v": 1, "author": {"cli": "t"}, "body": {"text": "x"}, "refs": [], "task_uid": None, "thread": "", "token": None, "ts": "2026-12-28T00:00:00Z"}


def test_delivery_runs_on_every_machine_and_news_loop_no_longer_sends(monkeypatch):
    from app import parts
    from app.news import service

    row = next(row for row in parts.LOOPS if row.where == "app.board.delivery:loop")
    assert (row.lend, row.on) == (parts.NOW, "board") and row.make is not parts._active      # noqa: SLF001 - 控えの間も、貸す専用の形でも動く
    monkeypatch.setenv("CONTROL_DECK_NEWS_AUTO", "0")
    monkeypatch.delenv("CONTROL_DECK_BOARD_AUTO", raising=False)
    assert not delivery._on()      # noqa: SLF001 - 試験では止まる
    monkeypatch.setenv("CONTROL_DECK_BOARD_AUTO", "1")
    assert delivery._on()      # noqa: SLF001
    monkeypatch.delenv("CONTROL_DECK_NEWS_AUTO")
    monkeypatch.setenv("CONTROL_DECK_BOARD_AUTO", "0")
    assert not delivery._on()      # noqa: SLF001
    news = inspect.getsource(service.news_loop)
    assert "outbox" not in news and "heartbeat" not in news and "board_events.tick()" in news      # 作る側は表だけ・運ぶ側は delivery


def test_stopped_noesis_gets_backlog_exactly_once_when_it_returns(hub, monkeypatch):
    hub.down = True
    for uid in ("m-1", "m-2"):
        outbox.enqueue(post(uid))
    asyncio.run(delivery.tick())
    assert hub.posts == [] and outbox.status()["pending"] == 2
    hub.down = False
    outbox._db().execute("UPDATE posts SET next_at = 0")      # 送り直しの間隔が過ぎた   # noqa: SLF001
    asyncio.run(delivery.tick())
    assert hub.posts == ["m-1", "m-2"] and outbox.status()["pending"] == 0
    n = len(hub.calls)
    asyncio.run(delivery.tick())
    assert len(hub.calls) == n      # 待ちが無ければ通信しない


def test_a_checkpoint_never_overtakes_its_waiting_task(monkeypatch):
    """目的: 仕事の定義が後回しにされた間に、その仕事の checkpoint が先に届いて「その仕事は無い」と断られ、恒久に死ぬのを防ぐ。
    評価: 定義だけに retry を返す Noesis で、①定義が間隔をあけて待つ間、checkpoint は送られない（別の仕事・仕事の無い物は送る）
    ②一緒に送られて no_task と答えられても、死なずに待つ ③通るようになれば、定義・checkpoint の順に届く ④定義が箱に無い no_task は、今まで通り死ぬ。
    対象: file:backend/app/board/outbox.py。根拠: 2026-12-28 の評価（t1 が待ち・m1 が死んだ手紙になった）。"""
    known, busy, sent = set(), [True], []

    def call(method, path, json_body=None, timeout=0):
        out = []
        for p in json_body["posts"]:
            sent.append(p["uid"])
            if p["kind"] == "task":
                known.update(() if busy[0] else (p["uid"],))
                out.append({"uid": p["uid"], "status": "retry" if busy[0] else "ok"})
            else:
                out.append({"uid": p["uid"], "status": "ok" if not p["task_uid"] or p["task_uid"] in known else "no_task"})
        return {"results": out}

    monkeypatch.setattr(hub_link, "call", call)
    state = lambda uid: outbox.result_of(uid)["state"]      # noqa: E731
    outbox.enqueue({**post("t1"), "kind": "task"})
    outbox.enqueue({**post("m1"), "kind": "checkpoint", "task_uid": "t1"})
    outbox.flush()
    assert sent == ["t1", "m1"] and state("m1") == "pending"
    outbox._db().execute("UPDATE posts SET next_at = 0 WHERE uid = 'm1'")      # noqa: SLF001 - 後の分だけ間隔が過ぎた
    outbox.enqueue({**post("m2"), "kind": "checkpoint", "task_uid": "t1"})
    outbox.enqueue(post("free"))
    outbox.enqueue({**post("lost"), "kind": "checkpoint", "task_uid": "t-unknown"})
    sent.clear()
    outbox.flush()
    assert sent == ["free", "lost"] and state("free") == "sent" and state("lost") == "dead"
    busy[0] = False
    sent.clear()
    outbox.flush(force=True)
    assert sent == ["t1", "m1", "m2"] and {state(u) for u in sent} == {"sent"}


def test_delivered_rows_are_swept_after_the_window_that_could_repeat_them(hub, monkeypatch):
    """目的: 届いた行が増え続けないこと。評価: 日のたった送り済みだけが見回りで消え、新しい送り済み・待ち・死んだ手紙は残る。同じ日に 2 度は片付けない。
    残す日数は、出来事を集め直すいちばん長い範囲より長い。対象: file:backend/app/board/outbox.py。根拠: 2026-12-28 の評価（300 件送ると 300 行残り続けた）。"""
    from app.board import events
    from app.maintenance import dev_metrics

    assert outbox.KEEP_SENT_DAYS > max(events.BACKFILL_DAYS, 35) + dev_metrics.POST_MERGE_DAYS      # 35 = pitfalls の収集の既定
    monkeypatch.setattr(outbox, "_swept_at", float("-inf"))
    for uid in ("old", "new", "old-wait", "old-dead"):
        outbox.enqueue(post(uid))
    con = outbox._db()      # noqa: SLF001
    con.execute("UPDATE posts SET state = 'sent' WHERE uid IN ('old', 'new')")
    con.execute("UPDATE posts SET state = 'dead' WHERE uid = 'old-dead'")
    con.execute("UPDATE posts SET next_at = 9e12 WHERE uid = 'old-wait'")
    con.execute("UPDATE posts SET created_at = created_at - ? WHERE uid LIKE 'old%'", ((outbox.KEEP_SENT_DAYS + 1) * 86400,))
    asyncio.run(delivery.tick())
    assert [r[0] for r in con.execute("SELECT uid FROM posts ORDER BY seq")] == ["new", "old-wait", "old-dead"]
    con.execute("UPDATE posts SET created_at = 0 WHERE uid = 'new'")
    asyncio.run(delivery.tick())
    assert outbox.result_of("new")["state"] == "sent"


def test_release_once_with_checkpoint(hub):
    swarm_claim._save({"t0001:3": {"uid": "nx-t0001-3", "token": 9, "paths": []}})      # noqa: SLF001
    heartbeat.register("nx-t0001-3", 9)
    assert swarm_claim.release("t0001", 3, "ゲームが始まったので明け渡す", {"branch": "task/x", "done": "画面の半分", "next": "残りのボタン"})
    assert hub.posts == ["handover-nx-t0001-3-9"] and hub.moves() == [("/board/tasks/nx-t0001-3/transition", "resume")]
    assert hub.calls.index(next(c for c in hub.calls if c[0] == "/board/posts")) < hub.calls.index(next(c for c in hub.calls if c[0].endswith("/transition")))      # 番号が生きているうちに checkpoint
    body = json.loads(outbox._db().execute("SELECT body FROM posts").fetchone()[0])      # noqa: SLF001
    assert body["kind"] == "checkpoint" and body["token"] == 9 and body["task_uid"] == "nx-t0001-3" and body["body"]["next"] == "残りのボタン"
    assert swarm_claim.link_of("t0001", 3) is None and "nx-t0001-3" not in heartbeat.active() and len(swarm_claim._links()) == 0
    assert not swarm_claim.release("t0001", 3, "もう 1 度") and len(hub.moves()) == 1      # 2 度目は板へ行かない


def test_release_skips_secret_checkpoint_and_survives_outage(hub):
    swarm_claim._save({"t0001:3": {"uid": "nx-t0001-3", "token": 9, "paths": []}, "t0001:4": {"uid": "nx-t0001-4", "token": 7, "paths": []}})      # noqa: SLF001
    assert swarm_claim.release("t0001", 3, "明け渡す", {"next": "鍵は sk-" + "a" * 40})
    assert hub.posts == [] and len(hub.moves()) == 1      # 秘密らしい値は書かないが、手放しはする
    hub.down = True
    assert swarm_claim.release("t0001", 4, "切れた") and len(swarm_claim._links()) == 0      # 届かなくても結び付きは消える（板の期限が後始末する）


def test_acquire_releases_leftover_claim_first(hub, monkeypatch):
    monkeypatch.setenv("CONTROL_DECK_BOARD_SWARM_CLAIM", "1")
    swarm_claim._save({"t0001:3": {"uid": "nx-t0001-3", "token": 5, "paths": []}})      # noqa: SLF001
    res = swarm_claim.acquire(TEAM, TEAM["tasks"][0], MEMBER)
    assert res["mode"] == "linked" and res["token"] == 9
    paths = [p for p, _ in hub.calls]
    assert paths.index("/board/tasks/nx-t0001-3/transition") < paths.index("/board/claim")
    assert swarm_claim.link_of("t0001", 3)["at"] > 0


def test_release_orphans_only_drops_runless_claims(hub, monkeypatch):
    from app.commander import team_dispatch, team_runner

    old = time.time() - 600
    swarm_claim._save({"t0001:3": {"uid": "nx-t0001-3", "token": 1, "paths": [], "at": old},      # 実行が無い → 手放す   # noqa: SLF001
                       "t0001:4": {"uid": "nx-t0001-4", "token": 2, "paths": [], "at": old},      # 走っている
                       "t0001:5": {"uid": "nx-t0001-5", "token": 3, "paths": [], "at": time.time()},      # 取ったばかり
                       "t0001:6": {"uid": "nx-t0001-6", "token": 4, "paths": [], "at": old},      # review（settle が閉じる）
                       "gone:1": {"uid": "nx-gone-1", "token": 5, "paths": []}})      # チームが消えた → 手放す
    team = {"id": "t0001", "tasks": [{"id": 3, "status": "todo"}, {"id": 4, "status": "doing"}, {"id": 5, "status": "doing"}, {"id": 6, "status": "review"}]}
    monkeypatch.setattr(team_dispatch, "_fresh", lambda tid: team if tid == "t0001" else None)
    monkeypatch.setattr(team_runner, "is_active", lambda tid, n: n == 4)
    assert swarm_claim.release_orphans() == 2
    assert sorted(p for p, _ in hub.moves()) == ["/board/tasks/nx-gone-1/transition", "/board/tasks/nx-t0001-3/transition"]
    assert len(swarm_claim._links()) == 3 and swarm_claim.release_orphans() == 0


def test_worker_gets_board_hint_only_when_linked_and_relay_is_team_worker():
    from app.commander import team_runner
    from app.maintenance import cli_box

    tools = {"owner": 1, "team": "t0001", "task": 3, "readonly": False}
    assert team_runner._board_hint("t0001", 3, tools) == ""      # noqa: SLF001 - 板で受け持っていない
    swarm_claim._save({"t0001:3": {"uid": "nx-t0001-3", "token": 9, "paths": []}})      # noqa: SLF001
    hint = team_runner._board_hint("t0001", 3, tools)      # noqa: SLF001
    assert "task=nx-t0001-3" in hint and "token=9" in hint and "checkpoint" in hint and "指示ではない" in hint
    assert team_runner._board_hint("t0001", 3, None) == ""      # noqa: SLF001 - 道具の無い実行
    src = inspect.getsource(team_runner._build_boxed)      # noqa: SLF001
    assert "any_tool=bool(mcp), team_worker=not mcp" in src
    from app.maintenance import sandbox_gateway

    relay = inspect.getsource(cli_box)      # 箱の入れ物は試験では偽物に替わるので、起動の引数は文で確かめる（中継の側の動きは test_sandbox_gateway.py）
    assert 'if team_worker:' in relay and 'command.append("--team-worker")' in relay
    assert "team_worker=args.team_worker" in inspect.getsource(sandbox_gateway)


def test_swap_carries_this_machines_unsent_posts_into_the_new_outbox(tmp_path, monkeypatch, hub):
    from app.standby import swap

    monkeypatch.setattr(swap, "data_dir", lambda: tmp_path)
    old = tmp_path / "standby" / "kept" / "20261228-000000" / "board" / "outbox.sqlite3"
    monkeypatch.setattr(outbox, "path", lambda: old)      # 控えの間の箱: 未送信 2（1 つは司令塔の箱にもある）・送り済み 1・死んだ手紙 1
    for uid in ("mine-1", "both-1", "sent-1", "dead-1"):
        outbox.enqueue(post(uid))
    outbox.remember_class("nx-t0001-3", {"kind": "public_source"})
    outbox._db().execute("UPDATE posts SET state = 'sent' WHERE uid = 'sent-1'")      # noqa: SLF001
    outbox._db().execute("UPDATE posts SET state = 'dead' WHERE uid = 'dead-1'")      # noqa: SLF001
    outbox.forget()
    monkeypatch.setattr(outbox, "path", lambda: tmp_path / "board" / "outbox.sqlite3")      # 入れ替えで来た、司令塔の箱
    for uid in ("theirs-1", "both-1"):
        outbox.enqueue(post(uid))
    swap._carry_board({"name": "20261228-000000"})      # noqa: SLF001
    uids = [r[0] for r in outbox._db().execute("SELECT uid FROM posts ORDER BY seq")]      # noqa: SLF001
    assert uids == ["theirs-1", "both-1", "mine-1"] and outbox.class_of("nx-t0001-3") == {"kind": "public_source"}
    swap._carry_board({"name": "20261228-000000"})      # noqa: SLF001
    swap._carry_board({"name": "無い"})      # noqa: SLF001
    assert outbox.status()["pending"] == 3
    asyncio.run(delivery.tick())
    assert sorted(hub.posts) == ["both-1", "mine-1", "theirs-1"]      # 届くのは 1 回ずつ


def test_stuck_and_refused_posts_show_on_home_until_delivered(tmp_path, hub, admin_client):
    assert outbox.notices() == [] and not (tmp_path / "board" / "outbox.sqlite3").exists()      # 送り箱の無い機械
    hub.down = True
    outbox.enqueue(post("m-1"))
    assert outbox.notices() == []      # 貯まったばかり（見回りが自分で送り直す）
    outbox._db().execute("UPDATE posts SET created_at = created_at - 1800")      # noqa: SLF001
    outbox.enqueue(post("m-2"))
    outbox._db().execute("UPDATE posts SET state = 'dead', note = 'no_role: 権限がありません' WHERE uid = 'm-2'")      # noqa: SLF001
    rows = {row["key"]: row for row in outbox.notices()}
    assert rows["board:pending"]["title"] == "掲示板へ届いていない書き込みが 1 件あります" and "30 分前" in rows["board:pending"]["message"] and rows["board:pending"]["to"] == "/settings/news"
    assert "no_role" in rows["board:dead:1"]["message"]
    shown = {item["key"] for item in admin_client.get("/api/v1/home-notices").json()["items"]}
    assert {"board:pending", "board:dead:1"} <= shown
    hub.down = False
    outbox._db().execute("UPDATE posts SET next_at = 0")      # noqa: SLF001
    asyncio.run(delivery.tick())
    assert [row["key"] for row in outbox.notices()] == ["board:dead:1"]

