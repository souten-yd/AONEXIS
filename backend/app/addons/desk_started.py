"""借り手がこの機械の画面の API（desk.py）で始めた物の控え。許可が無くなったら、まだ動いている物を止める。約束は docs/one-desk.md の「取り消したとき」。

- 端末の許可（shell）だけが無くなったときは、その許可で始めた物だけを止める（行の permit）。
- 控えるのは、端末・プログラムの実行・作業場のアプリ・会話の返事・そのほかの仕事。始めた口の答えにある番号で覚える。端末と実行は
  AONEXIS を再起動しても動き続けるので、ファイルに置く。
- 止められないのは、もとからあった端末に打った物と、端末から切り離して動かした物（nohup など）。鍵をかけた端末も、だれも閉じられない決まりなので残る。
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import threading
import time
from collections import Counter
from collections.abc import Awaitable, Callable
from typing import Any

from app import http_body
from app.addon_runtime import grants
from app.addons import lending
from app.addons.lending import Session
from app.security import keystore

logger = logging.getLogger("control_deck.desk")

ANSWER_LIMIT = 1024 * 1024              # 番号を読むために写し取る答えの上限
_TALK = "chat/conversations/{conv_id}/"
# 始める口 → 種類と、答えの中の番号の名前。書いていない口は、答えに job_id があれば仕事（job）
_STARTS = {
    "terminals": ("terminal", "id"), "terminals/run": ("terminal", "session_id"),
    "gitrepos/login-terminal": ("terminal", "id"), "opencode/sessions": ("terminal", "id"),
    "project-lab/projects/{project_id}/runs": ("run", "id"), "project-lab/projects/{project_id}/file-runs": ("run", "id"),
    "opencode/workspaces/{name}/lab/run": ("lab", "started_at"),
    # 会話の番号では覚えない（同じ会話で、持ち主が待っている返事まで止まる）。送信待ちに入れた物は、前の返事が終わってから始まるので、待ちの番号で
    **{_TALK + rest: ("talk", "assistant_message_id") for rest in ("send", "resume-turn", "queue/dispatch", "opencode/resume")},
    _TALK + "queue": ("waiting", "item.id"), _TALK + "queue/{item_id}/restore": ("waiting", "id"),
}
_LOCK = threading.Lock()


def _path():
    return grants.lending_root() / "desk-started.json"


def _rows() -> list[dict[str, Any]]:
    return keystore.read_json(_path()).get("started") or []


def _save(rows: list[dict[str, Any]]) -> None:
    keystore.write_json(_path(), {"started": rows})


# ---------------------------------------------------------------- 種類ごとの、動いているかと止め方
def _terminal_alive(row: dict[str, Any]) -> bool:
    from app.terminals.manager import manager

    return manager.session_exists(row["key"])


async def _stop_terminal(row: dict[str, Any]) -> None:
    from app.terminals.manager import manager
    from app.terminals.router import streams

    await asyncio.to_thread(manager.kill_session, row["key"])
    streams.close_session(row["key"])


def _run_alive(row: dict[str, Any]) -> bool:
    from app.database import SessionLocal
    from app.models import ProjectRun
    from app.project_lab import runs

    with SessionLocal() as db:
        run = db.get(ProjectRun, row["key"])
        return run is not None and runs.refresh_run(db, run).status in runs.RUNNING_STATES


async def _stop_run(row: dict[str, Any]) -> None:
    from app.database import SessionLocal
    from app.models import ProjectRun
    from app.project_lab import runs

    def cancel() -> None:
        with SessionLocal() as db:
            runs.cancel_run(db, db.get(ProjectRun, row["key"]))

    await asyncio.to_thread(cancel)


def _lab_alive(row: dict[str, Any]) -> bool:
    from app.maintenance import sandbox

    try:
        state = sandbox.lab_state(sandbox.load(row["name"]))
    except sandbox.SandboxError:                             # 作業場ごと消えた
        return False
    return state["running"] and state["started_at"] == row["key"]          # 後から持ち主が動かし直した物は、別の物


async def _stop_lab(row: dict[str, Any]) -> None:
    from app.maintenance import sandbox

    await asyncio.to_thread(lambda: sandbox.lab_stop(sandbox.load(row["name"])))


def _talking(row: dict[str, Any]) -> str:
    """その返事を、いま作っている仕事。無ければ空。AONEXIS の再起動で中断した返事は、続きの返事をたどる。"""
    from app.database import SessionLocal
    from app.models import ChatMessage

    key, seen = row["key"], set()
    with SessionLocal() as db:
        while key and key not in seen and (reply := db.get(ChatMessage, key)) is not None:
            if reply.status == "generating":
                return reply.job_id or ""
            seen.add(key)
            again = (http_body.json_of(reply.meta_json or "") or {}).get("auto_resume")
            key = again.get("to") if isinstance(again, dict) else None
    return ""


async def _stop_talk(row: dict[str, Any]) -> None:
    """返事を止める。止めた会話の送信待ちは、持ち主が送り直すまで送られない（chat_queue._after_turn）。"""
    if job := await asyncio.to_thread(_talking, row):
        await _stop_job({**row, "key": job})


def _waiting(row: dict[str, Any]) -> str:
    """送信待ちに入れた発言。まだ送っていなければ "queued"、送っていれば、その返事を作っている仕事。どちらでもなければ空。"""
    from app.database import SessionLocal
    from app.workflows import chat_queue

    with SessionLocal() as db:
        return chat_queue.whereabouts(db, row["key"])


async def _stop_waiting(row: dict[str, Any]) -> None:
    """まだ送っていなければ、送信待ちから外す（持ち主は、画面で戻せる）。送っていれば、返事を止める。"""
    from app.workflows import chat_queue

    await chat_queue.withdraw(row["key"])
    if job := await asyncio.to_thread(_waiting, row):
        await _stop_job({**row, "key": job})


def _job_alive(row: dict[str, Any]) -> bool:
    from app.jobs import service as jobs

    job = jobs.get(row["key"])
    status = job.status if job is not None else (jobs._db_get(row["key"]) or {}).get("status")  # noqa: SLF001
    return status is not None and status not in jobs.TERMINAL_STATUSES


async def _stop_job(row: dict[str, Any]) -> None:
    from app.jobs.router import cancel_visible_job

    with contextlib.suppress(LookupError):                   # 確かめてから止めるまでに終わった
        await cancel_visible_job(row["key"], row["owner"])


_KINDS: dict[str, tuple[str, Callable[[dict[str, Any]], Any], Callable[[dict[str, Any]], Awaitable[None]]]] = {
    "terminal": ("端末", _terminal_alive, _stop_terminal),
    "run": ("プログラム", _run_alive, _stop_run),
    "lab": ("作業場のアプリ", _lab_alive, _stop_lab),
    "talk": ("AI の返事", _talking, _stop_talk),
    "waiting": ("送信待ちの発言", _waiting, _stop_waiting),
    "job": ("そのほかの仕事", _job_alive, _stop_job),
}


def _alive(row: dict[str, Any]) -> bool:
    try:
        return bool(_KINDS[row["kind"]][1](row))
    except Exception:  # noqa: BLE001 - 分からない物は、動いていることにして残す
        logger.warning("動いているかを確かめられません（%s）", row["kind"], exc_info=True)
        return True


# ---------------------------------------------------------------- 覚える・止める・数える
def _found(shape: str, answer: bytes | bytearray) -> tuple[str, Any] | None:
    kind, name = _STARTS.get(shape, ("job", "job_id"))
    given = http_body.json_of(answer)
    if isinstance(given, dict) and given.get("already_running"):          # 持ち主が動かしている物の番号
        return None
    for part in name.split("."):
        given = given.get(part) if isinstance(given, dict) else None
    return (kind, given) if given else None


async def note(session: Session, permit: str, shape: str, values: dict[str, str], answer: bytes | bytearray) -> bool:
    """始める口が、うまく答えた。始まった物があれば控えて、真を返す。permit は、始めるのに頼った許可。"""
    found = _found(shape, answer)
    if found is None:
        return False
    kind, key = found
    row = {"borrower": session.id, "permit": permit, "kind": kind, "key": key, "name": values.get("name", ""), "owner": session.owner_user_id, "at": time.time()}
    same = lambda one: all(one[part] == row[part] for part in ("borrower", "kind", "key", "name"))          # noqa: E731

    def keep() -> None:
        known = {one["id"] for one in lending._borrowers()}  # noqa: SLF001
        with _LOCK:
            # 終わった物は、同じ種類を足すときに忘れる。許可の無くなった借り手の物も、動いている間は残す（並んで始まった物を、この後で止めるため）
            _save([*(one for one in _rows() if not same(one) and (one["borrower"] in known and one["kind"] != kind or _alive(one))), row])

    await asyncio.to_thread(keep)
    return True


def _needs_shell(row: dict[str, Any]) -> bool:
    return row.get("permit", "shell" if row["kind"] == "terminal" else "desk") == "shell"          # 前の版が書いた行に、permit は無い


async def stop(borrower: str, permit: str = "desk") -> None:
    """許可が無くなった。この借り手が（端末の許可だけなら、その許可で）始めて、まだ動いている物を止める。止められなかった物は控えに残り、次に呼ばれたときにまた試す。"""
    ended = []
    for row in [row for row in await asyncio.to_thread(_rows) if row["borrower"] == borrower and (permit == "desk" or _needs_shell(row))]:
        if await asyncio.to_thread(_alive, row):
            try:
                await _KINDS[row["kind"]][2](row)
            except Exception as exc:  # noqa: BLE001 - 1 つ止められなくても、残りを止める
                logger.warning("借り手が始めた物を止められません（%s）: %s", row["kind"], exc)
                await asyncio.to_thread(_log, row, "failure")
                continue
            await asyncio.to_thread(_log, row, "success")
        ended.append(row)

    def drop() -> None:
        with _LOCK:
            _save([row for row in _rows() if row not in ended])

    if ended:
        await asyncio.to_thread(drop)


def _log(row: dict[str, Any], result: str) -> None:
    lending._audit("desk.stop", borrower=row["borrower"], result=result, kind=row["kind"], id=str(row["key"]))  # noqa: SLF001


def running() -> dict[str, dict[str, dict[str, int]]]:
    """借り手ごとの、取り消すと止まる物の名前と数。desk は全部、shell は端末の許可だけを外したときに止まる分。許可の画面が見せる。"""
    counts: dict[str, dict[str, Counter[str]]] = {}
    for row in _rows():
        if _alive(row):
            mine = counts.setdefault(row["borrower"], {"desk": Counter(), "shell": Counter()})
            for permit in ("desk", "shell") if _needs_shell(row) else ("desk",):
                mine[permit][_KINDS[row["kind"]][0]] += 1
    return {borrower: {permit: dict(count) for permit, count in mine.items()} for borrower, mine in counts.items()}
