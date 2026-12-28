"""Nexarch の swarm の仕事の割り振りを、掲示板の取得（claim_next・期限・延長）に乗せる受け口（段 1 の残り・計画 8 節）。

- **切り替え**: `board/settings.swarm_claim`（環境変数 CONTROL_DECK_BOARD_SWARM_CLAIM）が入で、かつチームの swarm が入のときだけ。**既定は切＝今のまま**（`dispatch_team` は何も変わらない）。
- 流れ（配り手 `team_dispatch.dispatch_team` が、今まで通り「この仕事をこの担い手で走らせる」と決めた後に `acquire` を呼ぶ）:
  1. 仕事の定義を板へ送る（送り箱・uid は `nx-<チーム>-<番号>` で冪等・目的と担当ファイルだけ・依存は Nexarch の側で済んだものだけが来るので板へは送らない）。
  2. 板の `claim`（task_uid なし＝claim_next）で受け取る。返ってきたのがこの仕事ならそのまま使う。別の仕事（他の機械が出した分など）なら手放して（resume）この仕事を名指しで取る。
     取れなければ `skip`（板が「担当の範囲が取得済みの別の仕事と重なる」などで断った＝待つ）。板につながらない・資料の区分が public でない・守る資料に当たる・権限が無いときは `none`（今まで通り走らせる。板のせいで Nexarch を止めない）。
  3. 取れたら期限の自動の延長（heartbeat・実行が走っている間は生きているとみなす）と担当範囲の見張り（scope_guard・固定の範囲）を登録する。
  4. 実行が終わったら `run_record.after_run` が review へ（失敗・止めたは手放す）。Nexarch の仕事が done になったら `settle` が関門の権限で completed へ、dropped は canceled へ（review のまま残ると、同じ範囲の仕事が取れなくなる）。
- 結び付き（チーム・番号 → uid・取得の番号）は `data/board/swarm-links.json`。ControlDeck を再起動しても残る（期限の自動の延長だけはメモリなので、再起動で止まり、期限が切れれば板が再開待ちへ戻す）。
- 秘密・守る資料: チームの区分が public のときだけ送る。本文は guard（秘密らしい値・守る資料の指紋）を通す。
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

from app.board import guard, heartbeat, outbox, scope_guard, settings
from app.config import data_dir
from app.news import hub_link

logger = logging.getLogger("control_deck.board.swarm_claim")

MATERIAL = {"kind": "public_source", "shard": "news"}
LEASE = 900
CALL_TIMEOUT = 8.0
GOAL_CHARS = 1500
ORPHAN_GRACE = 120.0      # 取ったばかりの受け持ちは、実行の登録がまだでも手放さない
_lock = threading.Lock()


def _path() -> Path:
    return data_dir() / "board" / "swarm-links.json"


def _links() -> dict:
    try:
        raw = json.loads(_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return raw if isinstance(raw, dict) else {}


def _save(data: dict) -> None:
    p = _path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, p)


def _key(team_id: str, task_id: int) -> str:
    return f"{team_id}:{int(task_id)}"


def board_uid(team_id: str, task_id: int) -> str:
    return f"nx-{team_id}-{int(task_id)}"


def link_of(team_id: str, task_id: int) -> dict | None:
    return _links().get(_key(team_id, task_id))


def enabled(team: dict) -> bool:
    from app.commander import team_swarm

    return settings.swarm_claim() and team_swarm.enabled(team) and hub_link.ready()


def _clip(text: object, n: int) -> str:
    s = " ".join(str(text or "").split())
    return s if len(s) <= n else s[: n - 1] + "…"


def definition(team: dict, task: dict) -> dict:
    """板へ送る仕事の定義（純粋な関数）。依存は送らない（Nexarch の側で済んだ仕事だけがここへ来る）。"""
    goal = _clip(task.get("goal") or task.get("title"), GOAL_CHARS)
    files = [str(f) for f in task.get("files") or [] if isinstance(f, str)][:50]
    return {"title": _clip(task.get("title"), 120), "goal": goal, "acceptance": [{"id": "done", "text": "Nexarch のチェックと確認に通る"}],
            "scope": {"paths": files}, "priority": 0, "work": f"team:{team['id']}"}


def publish_task(team: dict, task: dict) -> str:
    """仕事の定義を送り箱へ（同じ uid は 1 件）。送れない理由があれば例外 guard.Refused。"""
    if str(team.get("data_class") or "") != "public":
        raise guard.Refused("チームの資料の区分が public でないので、板へ送りません")
    guard.check_class(MATERIAL)
    body = definition(team, task)
    texts = guard.strings(body)
    guard.check_secret(texts)
    guard.check_content_sync(texts)
    uid = board_uid(team["id"], task["id"])
    outbox.enqueue({"uid": uid, "kind": "task", "sens": "public", "schema_v": 1, "author": {"cli": "nexarch", "role": "dispatcher"}, "body": body, "refs": [],
                    "task_uid": None, "thread": "", "token": None, "ts": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")})
    outbox.remember_class(uid, guard.check_class(MATERIAL))
    return uid


def _holder(member: dict) -> dict:
    return {k: _clip(v, 60) for k, v in (("cli", member.get("cli")), ("model", member.get("model")), ("role", "worker")) if v}


def _claim(task_uid: str, member: dict) -> dict:
    return hub_link.call("POST", "/board/claim", json_body={"task_uid": task_uid, "holder": _holder(member), "lease_seconds": LEASE}, timeout=CALL_TIMEOUT)


def _release(uid: str, token: object, note: str) -> None:
    try:
        hub_link.call("POST", f"/board/tasks/{uid}/transition", json_body={"to": "resume", "token": int(token), "note": note[:200]}, timeout=CALL_TIMEOUT)
    except (hub_link.HubError, TypeError, ValueError):
        logger.info("取りすぎた仕事を手放せませんでした: %s", uid)


def acquire(team: dict, task: dict, member: dict) -> dict:
    """配り手が決めた (仕事, 担い手) を、板の取得に通す。戻り: {"mode": "linked"|"skip"|"none", "reason": 文, "uid": …}。"""
    if not enabled(team):
        return {"mode": "none", "reason": ""}
    team_id, task_id = team["id"], int(task["id"])
    uid = board_uid(team_id, task_id)
    release(team_id, task_id, "配り直すので、前の受け持ちを手放す")      # 前の実行の受け持ちが残っていると、期限が切れるまで自分で自分を断る
    try:
        publish_task(team, task)
    except guard.Refused as exc:
        return {"mode": "none", "reason": f"板へ送れません（今まで通り配ります）: {exc}"}
    outbox.flush(force=True, timeout=5.0)
    res = outbox.result_of(uid)
    if res["state"] == "dead":      # 配り手の権限が無い・形が違う: 板は使えない（今まで通り配る）
        return {"mode": "none", "reason": f"板が仕事の定義を断りました（今まで通り配ります）: {str(res.get('note'))[:100]}"}
    try:
        got = _claim("", member)
        if got.get("task") and got["task"]["uid"] != uid:      # 別の仕事が先に来た（他の機械の分など）: 手放してこの仕事を名指しで取る
            _release(got["task"]["uid"], got.get("token"), "Nexarch の配りが別の仕事を選んだので手放す")
            got = _claim(uid, member)
        elif not got.get("task"):
            got = _claim(uid, member)
    except hub_link.HubError as exc:
        status = getattr(exc, "status", 0)
        if status == 409:
            return {"mode": "skip", "reason": f"板が取得を断りました（{exc.message[:100]}）"}
        return {"mode": "none", "reason": f"板につながらない・使えないので今まで通り配ります（{exc.message[:100]}）"}
    token = got.get("token")
    if token is None:
        return {"mode": "none", "reason": "板が取得の番号を返しませんでした"}
    paths = scope_guard.clean_paths(got["task"].get("scope"))
    with _lock:
        data = _links()
        data[_key(team_id, task_id)] = {"uid": uid, "token": int(token), "branch": got.get("branch", ""), "paths": paths, "member": str(member.get("cli") or ""), "at": time.time()}
        _save(data)
    from app.commander import team_runner

    heartbeat.register(uid, int(token), LEASE, alive=lambda: team_runner.is_active(team_id, task_id))
    scope_guard.register(uid, token, {"paths": paths})
    return {"mode": "linked", "reason": "", "uid": uid, "token": int(token)}


def _forget(team_id: str, task_id: int) -> None:
    with _lock:
        data = _links()
        link = data.pop(_key(team_id, task_id), None)
        if link is not None:
            _save(data)
    if link is not None:
        heartbeat.drop(link["uid"])


def holding() -> int:
    """この機械の配り手が持っている受け持ちの数（眠らせる前の「使っている」の判定に使える）。"""
    return len(_links())


def _checkpoint(link: dict, checkpoint: dict, note: str) -> None:
    """手放す前の最後の checkpoint を送り箱へ（uid は取得の番号から決まるので、何度呼んでも 1 件）。秘密らしい値・守る資料に当たれば書かない。"""
    body = {k: _clip(checkpoint.get(k), 600) for k in ("branch", "commit", "done", "next") if checkpoint.get(k)}
    if not body:
        return
    try:
        texts = guard.strings(body)
        guard.check_secret(texts)
        guard.check_content_sync(texts)
    except guard.Refused as exc:
        logger.info("手放す前の checkpoint を書きませんでした（%s）: %s", link["uid"], str(exc)[:100])
        return
    outbox.enqueue({"uid": f"handover-{link['uid']}-{int(link['token'])}", "kind": "checkpoint", "sens": "public", "schema_v": 1, "author": {"cli": "nexarch", "role": "dispatcher"},
                    "body": {**body, "handover": _clip(note, 200)}, "refs": [], "task_uid": link["uid"], "thread": "", "token": int(link["token"]),
                    "ts": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")})
    outbox.flush(force=True, timeout=5.0)      # 取得の番号が生きているうちに届ける（届かなければ送り箱に残る）


def release(team_id: str, task_id: int, note: str, checkpoint: dict | None = None) -> bool:
    """受け持ちを**1 回だけ**手放す（ゲームの明け渡し・機械が切れた・配り直し）。手放したら True、持っていなければ False。

    結び付きを先に消すので、2 か所から同時に呼ばれても板へ行くのは 1 回。checkpoint（{branch, commit, done, next}）があれば、手放す前に板へ残す
    （引き継ぐ担い手が続きから出来る）。板へ届かなくても結び付きは消える: 期限が切れれば板が自分で再開待ちへ戻し、古い取得の番号の書き込みは断られる。
    """
    with _lock:
        data = _links()
        link = data.pop(_key(team_id, task_id), None)
        if link is not None:
            _save(data)
    if link is None:
        return False
    heartbeat.drop(link["uid"])
    try:
        if checkpoint:
            _checkpoint(link, checkpoint, note)
    except Exception:  # noqa: BLE001 - checkpoint の不具合で手放すのを止めない
        logger.exception("手放す前の checkpoint に失敗しました: %s", link["uid"])
    _release(link["uid"], link.get("token"), note)
    return True


def release_orphans(grace: float = ORPHAN_GRACE) -> int:
    """実行の無くなった受け持ちを手放す（起動の後に 1 回）。AONEXIS を起動し直すと実行は中断になり、結び付きだけが残る。手放した数を返す。

    残すもの: 実行が走っている・取ったばかり（grace 秒）・Nexarch の仕事が review／done／dropped（settle が閉じる）。
    """
    from app.commander import team_dispatch, team_runner

    n = 0
    now = time.time()
    for key, link in list(_links().items()):
        team_id, _, tid = key.partition(":")
        try:
            task_id = int(tid)
        except ValueError:
            continue
        if now - float(link.get("at") or 0) < grace or team_runner.is_active(team_id, task_id):
            continue
        team = team_dispatch._fresh(team_id)      # noqa: SLF001 - チームが消えていれば None（持ち続ける理由が無い）
        task = next((t for t in (team or {}).get("tasks", []) if str(t.get("id")) == tid), None)
        if task is not None and task.get("status") in ("review", "done", "dropped"):
            continue
        if release(team_id, task_id, "AONEXIS の再起動で実行が中断されたので手放す"):
            n += 1
    return n


def finish_run(team_id: str, task_id: int, outcome: str) -> None:
    """実行が終わった。ok は review へ（Nexarch の仕事が done になるまで取得は持つ）、失敗・止めたは手放す。"""
    link = link_of(team_id, task_id)
    if link is None:
        return
    to = "review" if outcome == "ok" else ("failed" if outcome == "failed" else "resume")
    try:
        hub_link.call("POST", f"/board/tasks/{link['uid']}/transition", json_body={"to": to, "token": int(link["token"]), "note": f"Nexarch の実行: {outcome}"}, timeout=CALL_TIMEOUT)
    except (hub_link.HubError, ValueError) as exc:
        logger.info("板の状態を変えられませんでした（%s）: %s", link["uid"], str(exc)[:100])
    if to != "review":
        _forget(team_id, task_id)


def settle(team: dict) -> int:
    """review のまま残った板の仕事を閉じる（配りのたびに呼ぶ）。Nexarch の仕事が done → 関門の権限で completed、dropped → canceled。閉じた数を返す。"""
    n = 0
    for key, link in list(_links().items()):
        team_id, _, tid = key.partition(":")
        if team_id != team.get("id"):
            continue
        task = next((t for t in team.get("tasks", []) if str(t.get("id")) == tid), None)
        status = (task or {}).get("status", "dropped")
        try:
            if status == "done":
                hub_link.call("POST", f"/board/tasks/{link['uid']}/gate", json_body={"passed": ["done"]}, timeout=CALL_TIMEOUT)
            elif status == "dropped":
                hub_link.call("POST", f"/board/tasks/{link['uid']}/transition", json_body={"to": "canceled", "note": "Nexarch で取り下げられた"}, timeout=CALL_TIMEOUT)
            else:
                continue
        except hub_link.HubError as exc:
            if getattr(exc, "status", 0) not in (403, 404, 409):
                continue      # 通信の失敗は次の回に
            logger.info("板の仕事を閉じられませんでした（%s）: %s", link["uid"], exc.message[:100])
        _forget(team_id, int(tid))
        n += 1
    return n
