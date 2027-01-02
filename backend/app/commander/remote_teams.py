"""ほかの機械で動かしている Nexarch のチーム（借りる側）。約束は docs/remote-teams.md。

板（teams.json）のチームは 1 つのまま、`machine`（ノードの id）と `remote`（相手のチームの番号・受け取った版）を持つ。ここだけがそれを動かす。
- 始める: 今の姿を束にする → 起こす → 足りない分を送る → 頼む。頼む前に失敗したら下書きへ戻し、頼んだ返事を受け取れなければ同じ key で聞き直す。
- 見る: 動いている間だけ相手の記録を待ち、写しを板へ重ね、変わった変更（束）と成果物を受け取る。通信が切れても、AONEXIS を起動し直しても、記録から続ける。
  途中で機械が眠ったら、頼み 1 回につき 1 度だけ、起こしてよいかの表を通して起こす。
- 操作: 会話・画面の操作は、同じ道具の名前で相手へ渡す。取り込みはこの機械の git で行う。
- 止める: 伝えるためだけには起こさない。眠っている・つながらない相手の分は控え（addons/stops.py）に残し、次に起きた時に止める。続ける操作をしたら、その控えを捨てる。
通信は Add-on を借りる部品（addons/remote.py・remote_run.py）をそのまま使う。
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import re
import shutil
import time
import uuid
from collections.abc import Coroutine
from pathlib import Path, PurePosixPath
from typing import Any

from app.addons import remote, remote_run, stops
from app.addons.remote import Link, RemoteError
from app.commander import leader_mcp, team_attachments, team_bundle, team_copy, team_git, team_leader, team_runner, teams
from app.config import data_dir
from app.maintenance import cli_box
from app.models_mgmt import nodes

logger = logging.getLogger(__name__)

WAIT_S = remote.WATCH_S
GAP_S = 2.0                      # 続けて変わるときに、板を書き直す間隔
CHECK_S = 15.0
RETRY_S, RETRY_MAX_S = 2.0, 30.0
CALL_S = 300.0                   # 操作の返事を待つ長さ（寝ていれば起こすので長い）
PRESS_S = 15.0                   # 起きているはずの機械につながらないとき、押した人を待たせる長さ
OUTPUTS_MAX = 500
OUTPUTS_TOTAL_MAX = 2 * 1024 ** 3
# 待っても変わらない断り。相手はもうこのチームを動かしていない
STOPPED_CODES = frozenset({"team_not_found", "lend_not_approved", "lend_not_allowed", "lend_not_requested", "lend_owner_unavailable", "lender_missing"})
# 頼んだ返事が分からない失敗。始まっているかもしれないので、下書きへ戻さず聞き直す
UNKNOWN_CODES = frozenset({"lender_lost", "lender_unreachable", "lender_busy", "lender_wake_failed", "response_too_large", "lender_invalid_response", "lender_error"})
_SHA256 = re.compile(r"[0-9a-f]{64}")

_loop: asyncio.AbstractEventLoop | None = None
_tasks: dict[str, asyncio.Task] = {}
_wake: dict[str, asyncio.Event] = {}
_pressed: dict[str, int] = {}                   # 操作の結果を画面へ出した回数。それより前に頼んだ様子は古いので、後から届いても重ねない
_live: dict[str, dict[str, Any]] = {}          # 画面に出す途中の段（said・done・total）と、つながらない理由（lost・tries）


class _Halted(Exception):
    """頼む前に、利用者が止めた。"""


def _read(team_id: str) -> dict[str, Any] | None:
    team = next((t for t in teams.load_all() if t["id"] == team_id), None)
    return team if team is not None and teams.is_remote(team) else None


def _say(team_id: str, said: str, done: int | None = None, total: int | None = None) -> None:
    _live.setdefault(team_id, {}).update(said=said, done=done, total=total)


def _speaker(team_id: str):
    return lambda said, done=None, total=None: _say(team_id, said, done, total)


def view(team: dict[str, Any]) -> dict[str, Any] | None:
    """画面へ渡す形（どの機械か・いまの段・つながっているか）。手元のチームなら None。"""
    if not teams.is_remote(team):
        return None
    row, live = team.get("remote") or {}, _live.get(team["id"], {})
    out = {"machine": team["machine"], "name": str(row.get("name") or ""), "step": str(row.get("step") or ""), "uncommitted": bool(row.get("uncommitted")),
           "left_out": row.get("left_out") or [], "problem": str(row.get("problem") or ""), "seen": float(row.get("seen") or 0), "closed": bool(row.get("closed")),
           "lost": str(live.get("lost") or ""), "stopping": _stopping(team)}
    if out["step"] != "running":
        out |= {"said": live.get("said") or "用意しています", "done": live.get("done"), "total": live.get("total")}
    return out


def _stopping(team: dict[str, Any]) -> bool:
    """止めると決めたが、相手にまだ伝わっていないか（控えがあるか。始める途中なら、止める印があるか）。"""
    row, node = team.get("remote") or {}, nodes.get(team["machine"])
    if row.get("closed") or row.get("gone") or node is None:
        return False
    return stops.waiting(node, stops.TEAM, team["id"]) if row.get("team") else bool(row.get("stop"))


# ---------------------------------------------------------------- 始める
def start(team_id: str, machine: str, text: object = None) -> dict[str, Any]:
    """下書きを machine へ任せる。すぐ返り、送る・始めるは裏で進む（途中の段は view が持つ）。"""
    from app.commander import team_machines

    offered = team_machines.known(machine)
    team = leader_mcp._read(team_id)  # noqa: SLF001
    draft = team.get("draft")
    if not isinstance(draft, dict):
        raise teams.TeamError("このチームに依頼書の下書きはありません", 409)
    body = teams.clean_text(text if isinstance(text, str) and text.strip() else draft.get("text"), "依頼", team_leader.GOAL_MAX)
    closed = bool(team.get("local_only")) or _confidential(team)

    def save(t: dict[str, Any]) -> None:
        if not isinstance(t.get("draft"), dict) or t.get("leader_run"):
            raise teams.TeamError("このチームは、もう始まっています", 409)
        now = teams._now()  # noqa: SLF001
        t["remote"] = {"name": offered["name"], "step": "preparing", "text": body, "draft": t.pop("draft")}
        t.update(machine=machine, local_only=closed,
                 leader_run={"status": "running", "n": 1, "goal": body, "started_at": now, "resumes": 0, "finish": None})
        teams.asked_now(t)
        t.setdefault("requests", []).append({"at": now, "text": body[:600]})
        leader_mcp.add_timeline(t, "request", f"「{offered['name']}」へ任せます: {body[:120]}")

    leader_mcp._mutate(team_id, save)  # noqa: SLF001
    kick(team_id)
    return leader_mcp._read(team_id)  # noqa: SLF001


def create_and_start(machine: str, goal: object, name: object = "", work_path: object = "", *, owner_user_id: int = 0) -> dict[str, Any]:
    """管制室の「頼む」。チームを作って、そのまま machine へ任せる（手元の team_leader.create_and_start と同じ入力）。"""
    from app.commander import team_machines

    team_machines.known(machine)
    text = teams.clean_text(goal, "依頼", team_leader.GOAL_MAX)
    if not text:
        raise teams.TeamError("依頼を入力してください")
    team = teams.create_team(name if isinstance(name, str) and name.strip() else " ".join(text.split())[:teams.NAME_MAX],
                             workdir_path=str(work_path or ""), owner_user_id=owner_user_id)
    leader_mcp._mutate(team["id"], lambda t: t.update(draft={"text": text, "at": teams._now()}))  # noqa: SLF001
    return start(team["id"], machine)


def _confidential(team: dict[str, Any]) -> bool:
    from app.workflows import chat_persist

    conversation = str((team.get("origin") or {}).get("conversation_id") or "")
    return bool(conversation) and chat_persist._is_confidential_conv(conversation)  # noqa: SLF001


def _back_to_draft(team_id: str, reason: str) -> None:
    """始まらなかった。直した文を残して下書きへ戻し、理由を札に出す。"""
    team_bundle.forget(str(leader_mcp._read(team_id).get("workdir") or ""), team_id)  # noqa: SLF001
    def save(t: dict[str, Any]) -> None:
        row = t.pop("remote", None) or {}
        t["draft"] = {**(row.get("draft") or {}), "text": row.get("text") or "", "error": reason[:500], "machine": t.pop("machine", "")}
        for key in ("leader_run", "git"):
            t.pop(key, None)
        if t.get("requests"):
            t["requests"].pop()
        leader_mcp.add_timeline(t, "stop", f"「{row.get('name')}」へ任せられませんでした: {reason[:200]}")

    leader_mcp._mutate(team_id, save)  # noqa: SLF001
    _live.pop(team_id, None)


def _prepare(team_id: str) -> dict[str, Any]:
    """今の姿を決めて、送ってよい物かを確かめる。続きから（再起動の後）なら、前に決めた姿のまま。"""
    team = leader_mcp._read(team_id)  # noqa: SLF001
    if team["remote"].get("base"):
        return team
    work = Path(teams.ensure_workdir(team_id)).resolve()
    with leader_mcp._git_lock:  # noqa: SLF001
        team_bundle.check_folder(work)                       # git でないフォルダは、鍵を最初のコミットへ入れてしまう前に断る
        info = team_git.base_repo(work, git_init=team.get("git_init", True) is not False)
        if not info["base_branch"]:
            raise team_git.GitError(f"ほかの機械へ渡せません: {info['reason']}")
        snap = team_bundle.snapshot(work, team_id)
        team_bundle.check_contents(work, snap.commit, local_only=bool(team.get("local_only")))

    def save(t: dict[str, Any]) -> None:
        t["remote"].update(base=snap.commit, uncommitted=snap.uncommitted, left_out=snap.left_out, step="sending")
        t["git"] = {**info, "enabled": False, "team_branch": team_git.branch_name(team_id), "base_commit": snap.commit, "head": "",
                    "checked": True, "reason": "まだ変更は届いていません"}

    leader_mcp._mutate(team_id, save)  # noqa: SLF001
    return leader_mcp._read(team_id)  # noqa: SLF001


def _previous_base(team: dict[str, Any]) -> str:
    """同じ作業場所から同じ機械へ、前に送った姿（そこからの違いだけを送る）。"""
    rows = [t for t in teams.load_all() if t["id"] != team["id"] and t.get("machine") == team["machine"] and t.get("workdir") == team["workdir"]
            and (t.get("remote") or {}).get("team")]
    base = str(rows[-1]["remote"].get("base") or "") if rows else ""
    return base if team_bundle.valid_commit(base) and team_bundle.has_commit(Path(team["workdir"]), base) else ""


def _still_wanted(team_id: str) -> None:
    team = _read(team_id)
    if team is None or team["remote"].get("stop"):
        raise _Halted


def _set(team_id: str, **values: Any) -> None:
    leader_mcp._mutate(team_id, lambda t: t.setdefault("remote", {}).update(values))  # noqa: SLF001


def _scratch() -> Path:
    folder = data_dir() / "ai-commander" / "tmp"
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    return folder


async def _begin(team_id: str, node: dict) -> None:
    _say(team_id, "作業場所の今の姿をまとめています")
    team = await asyncio.to_thread(_prepare, team_id)
    asking = team["remote"]["step"] == "asking"               # もう頼んだかもしれない
    if team["remote"].get("stop") and not asking:
        raise _Halted
    async with Link(node) as link:
        link.wakes = not team["remote"].get("stop")           # 止めるために番号を聞くだけなら、起こさない
        if link.wakes:
            await remote.ready(link, _speaker(team_id), owner=team.get("owner_user_id"), need=f"行き先に {node['name']} が選ばれています")
        if not asking:                                        # もう頼んだかもしれないなら、受けられるかは聞き直さない
            offered = await link.patiently("GET", "/teams/choices", say=_speaker(team_id))
            reason = str(offered.get("closed_reason" if team.get("local_only") else "reason") or "")
            if reason:
                raise RemoteError("team_not_ready", f"{link.name}: {reason}", 409)
        pressed = _pressed.get(team_id, 0)
        answer = await _ask(link, team)
        await asyncio.to_thread(_set, team_id, team=remote.opaque(answer.get("team")), step="running")
        if (await asyncio.to_thread(_read, team_id) or {"remote": {}})["remote"].get("stop"):
            await _stop_there(team_id, node, answer["team"])
        await _take(team_id, link, answer, pressed)


async def _ask(link: Link, team: dict[str, Any]) -> dict[str, Any]:
    row, work = team["remote"], Path(team["workdir"])
    inputs = [{"upload_id": await _send(link, team["id"], path, path.name), "name": path.name} for path in await asyncio.to_thread(_attachments, team)]
    body = {"key": team["id"], "name": team["name"], "text": row["text"], "base": row["base"], "branch": team["git"]["base_branch"], "inputs": inputs,
            "project": {"id": hashlib.sha256(str(work.resolve()).encode()).hexdigest()[:32], "name": str(team.get("workdir_name") or work.name)[:200]},
            "settings": {k: team[k] for k in team_copy.REQUESTED if team.get(k) is not None}, "local_only": bool(team.get("local_only")),
            "data_class": str(team.get("data_class") or "")}
    for have in dict.fromkeys((await asyncio.to_thread(_previous_base, team), "")):
        upload = ""
        if have != row["base"]:
            _say(team["id"], "作業場所の今の姿をまとめています")
            bundle = _scratch() / f"{team['id']}-send.bundle"
            try:
                await asyncio.to_thread(team_bundle.pack, work, team_bundle.base_ref(team["id"]), bundle, have=have)
                upload = await _send(link, team["id"], bundle, "work.bundle")
            finally:
                bundle.unlink(missing_ok=True)
        if row["step"] != "asking":                             # 前に頼んだかもしれないなら、番号を聞いてから止める
            await asyncio.to_thread(_still_wanted, team["id"])
        await asyncio.to_thread(_set, team["id"], step="asking")
        _say(team["id"], "始めています")
        try:
            return await link.patiently("POST", "/teams", json={**body, "bundle": upload}, say=_speaker(team["id"]))
        except RemoteError as exc:
            if exc.code != "bundle_incomplete" or not have:
                raise
    raise RemoteError("upload_failed", f"{link.name} へ作業場所を渡せませんでした")


def _attachments(team: dict[str, Any]) -> list[Path]:
    root = team_attachments.inputs_dir(team["id"])
    paths = [root / str(row.get("label")) for row in team.get("attachments") or []]
    if folders := [p.name for p in paths if not p.is_file()]:
        raise teams.TeamError(f"フォルダの資料は、ほかの機械へ渡せません: {', '.join(folders[:5])}")
    return paths


async def _send(link: Link, team_id: str, path: Path, name: str) -> str:
    digest = await asyncio.to_thread(team_bundle.sha256, path)
    fd = await asyncio.to_thread(os.open, path, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        return await remote_run.upload(link, fd, name, os.fstat(fd).st_size, digest, _speaker(team_id))
    finally:
        os.close(fd)


# ---------------------------------------------------------------- 見る
def _settled(team: dict[str, Any]) -> bool:
    """見張る物が無いか（止まっていて、変更も成果物も受け取り終えた）。"""
    row = team.get("remote") or {}
    if row.get("closed") or row.get("gone"):
        return True
    running = (team.get("leader_run") or {}).get("status") == "running" or any(t.get("status") == "doing" for t in team.get("tasks") or [])
    return not running and not row.get("closing") and not row.get("behind") and row.get("step") == "running"


async def _carry(team_id: str) -> None:
    """1 つのチームの、始めるところから止まるまで。失敗は、待てば直る物だけ待ち直す。"""
    await asyncio.to_thread(lambda: _read(team_id) and _set(team_id, refused=""))         # 受け取れなかった変更を、もう一度だけ試す
    while (team := await asyncio.to_thread(_read, team_id)) is not None:
        teams.attend(team)
        try:
            node = await remote.lender(team["machine"])
            if not team["remote"].get("team"):
                await _begin(team_id, node)
            async with Link(node) as link:
                link.owner = team.get("owner_user_id")
                if _live.get(team_id, {}).get("lost"):
                    await _rouse(link, team)
                await _follow(team_id, link)
            return
        except _Halted:
            await asyncio.to_thread(_back_to_draft, team_id, "始める前に止めました")
            return
        except RemoteError as exc:
            if await asyncio.to_thread(_failed, team_id, exc):
                return
        except Exception as exc:  # noqa: BLE001 - 手元の失敗（git・置き場・板）。相手のチームは動き続けている
            if not isinstance(exc, (team_git.GitError, teams.TeamError, leader_mcp.ToolError, OSError)):
                logger.exception("ほかの機械のチームを進められません team=%s", team_id)
            if await asyncio.to_thread(_failed, team_id, RemoteError("local_failure", str(exc) or exc.__class__.__name__, 409)):
                return
        await _pause(team_id)


async def _rouse(link: Link, team: dict[str, Any]) -> None:
    """途中で切れた機械が眠っていたら、起こしてよいかの表を通して、頼み 1 回につき 1 度だけ起こす（コマンドの仕事と同じ）。起こさない訳は、つながるまで札に残す。"""
    live, turn = _live.setdefault(team["id"], {}), int((team.get("leader_run") or {}).get("n") or 0)
    if team["remote"].get("roused") == turn or await asyncio.to_thread(_stopping, team):          # 止めると決めた物のために起こさない
        return
    await asyncio.to_thread(_set, team["id"], roused=turn)

    def say(said: str, _done: int | None = None, _total: int | None = None) -> None:
        live["lost"] = f"{link.name} とつながりません。{said}"

    try:
        await remote.ready(link, say, owner=team.get("owner_user_id"), need=_only_there(link))
    except RemoteError as exc:
        live["why"] = str(exc)
        raise


def _only_there(link: Link) -> str:
    return f"このチームの作業が、{link.name} にしかありません"


async def _pause(team_id: str) -> None:
    live = _live.setdefault(team_id, {})
    live["tries"] = int(live.get("tries") or 0) + 1
    event = _wake.setdefault(team_id, asyncio.Event())
    event.clear()
    try:
        async with asyncio.timeout(min(RETRY_MAX_S, RETRY_S * 2 ** min(live["tries"] - 1, 6))):      # wait_for は、Python 3.11 で取り消しを飲み込むことがある
            await event.wait()
    except TimeoutError:
        pass


def _failed(team_id: str, exc: RemoteError) -> bool:
    """失敗を記録する。もう待たないなら True。"""
    team = _read(team_id)
    if team is None:
        return True
    row = team["remote"]
    if not row.get("team") and (row.get("step") != "asking" or not (exc.transient or exc.code in UNKNOWN_CODES)):
        _back_to_draft(team_id, str(exc))
        return True
    if row.get("team") and exc.code in STOPPED_CODES:
        _gone(team_id, str(exc))
        return True
    live = _live.setdefault(team_id, {})
    live["lost"] = str(live.get("why") or exc)[:300]
    return False


def _gone(team_id: str, reason: str) -> None:
    """相手がもう動かしていない（許可の取り消し・片付け）。受け取った物はそのまま使える。"""
    def save(t: dict[str, Any]) -> None:
        run = t.setdefault("leader_run", {})
        if run.get("status") == "running":
            run.update(status="stopped", ended_at=teams._now(), reason=reason[:300])  # noqa: SLF001
        t["remote"].update(gone=True, problem=reason[:300])
        leader_mcp.add_timeline(t, "stop", f"「{t['remote'].get('name')}」で止まりました: {reason[:200]}")

    leader_mcp._mutate(team_id, save)  # noqa: SLF001
    _live.pop(team_id, None)


async def _follow(team_id: str, link: Link) -> None:
    while (team := await asyncio.to_thread(_read, team_id)) is not None:
        row = team["remote"]
        wait = 0 if _live.get(team_id, {}).get("lost") else WAIT_S          # 切れた後は、変わるのを待たずに聞く（戻ったのに「つながりません」を出し続けない）
        pressed = _pressed.get(team_id, 0)
        state = await link.call("GET", f"/teams/{row['team']}", params={"after": str(row.get("revision") or ""), "wait": wait}, timeout=remote.WATCH_TIMEOUT)
        if not wait:
            stops.came(link.node)                              # 戻った。止めると決めていたら、続きが進む前に伝える
        for key in ("lost", "tries", "why"):
            _live.get(team_id, {}).pop(key, None)
        await _take(team_id, link, state, pressed)
        team = await asyncio.to_thread(_read, team_id)
        if team is not None and team["remote"].get("closing") and _settled({**team, "remote": {**team["remote"], "closing": False}}):
            await link.call("POST", f"/teams/{team['remote']['team']}/received")
            await asyncio.to_thread(_set, team_id, closing=False, closed=True)
            return
        if team is None or _settled(team):
            return
        await asyncio.sleep(GAP_S)


async def _take(team_id: str, link: Link, state: dict[str, Any], pressed: int) -> None:
    """相手の様子を 1 回分受け取る。変更と成果物を先に受け取り、そろってから画面の記録を進める。"""
    team = await asyncio.to_thread(_read, team_id)
    if team is None or not isinstance(state.get("state"), dict):
        return
    head = str(state.get("head") or "")
    if head and head not in (team["git"]["base_commit"], team["git"].get("head"), team["remote"].get("refused")):
        await _receive_branch(team_id, link, team, head)
    await _receive_outputs(team_id, link, team, state.get("outputs"))
    events = await asyncio.to_thread(_adopt, team_id, state, head, pressed)
    if events:
        await asyncio.to_thread(team_runner._notify, events)  # noqa: SLF001


async def _receive_branch(team_id: str, link: Link, team: dict[str, Any], head: str) -> None:
    theirs, git = team["remote"]["team"], team["git"]
    made = await link.call("POST", f"/teams/{theirs}/bundle", json={"have": git.get("head") or git["base_commit"]})
    size, digest, head = made.get("size"), str(made.get("sha256") or ""), str(made.get("head") or "")
    if not isinstance(size, int) or not 0 < size <= team_bundle.BUNDLE_MAX or not _SHA256.fullmatch(digest) or not team_bundle.valid_commit(head):
        raise RemoteError("lender_invalid_response", "受け取る変更の形が違います")
    part = _scratch() / f"{team_id}-{digest[:16]}.bundle"
    await remote_run.download(link, f"/teams/{theirs}/files/{remote.opaque(made.get('file'))}", part, size)
    try:
        await asyncio.to_thread(_bring_in, team_id, team, part, digest, head)
    except team_git.GitError as exc:
        problem = f"変更を受け取れませんでした: {exc}"[:500]
        await asyncio.to_thread(leader_mcp._mutate, team_id, lambda t: (  # noqa: SLF001
            t["remote"].update(refused=head, problem=problem), leader_mcp.add_timeline(t, "git", problem[:300])))
    finally:
        part.unlink(missing_ok=True)


def _bring_in(team_id: str, team: dict[str, Any], bundle: Path, digest: str, head: str) -> None:
    if team_bundle.sha256(bundle) != digest:
        raise RemoteError("checksum_mismatch", "受け取った変更が壊れていました（SHA-256 が違います）", transient=True)
    with leader_mcp._git_lock:  # noqa: SLF001
        team_bundle.receive(Path(team["workdir"]), team_id, bundle, ref=f"refs/heads/{team_git.branch_name(team['remote']['team'])}",
                            head=head, base=team["git"]["base_commit"], known=str(team["git"].get("head") or ""))

    def save(t: dict[str, Any]) -> None:
        t["git"].update(enabled=True, head=head, reason="")
        t["remote"].update(refused="", problem="")

    leader_mcp._mutate(team_id, save)  # noqa: SLF001


def _output_path(root: Path, raw: object) -> Path | None:
    """成果物を置く場所。相手の決めた名前なので、保管の外・隠しファイル・リンクの先へは書かない。"""
    if not isinstance(raw, str) or not raw or len(raw.encode()) > 1000 or "\\" in raw or not raw.isprintable():
        return None
    parts = PurePosixPath(raw).parts
    # 隠しフォルダは、貸す側の箱が画像を写す決まった場所（<仕事>/.codex/generated_images/…）だけ
    made = next((d for d in cli_box.OUTPUT_DIRS if "/".join(parts[1:]).startswith(d + "/")), "")
    names = parts[1 + len(made.split("/")):] if made else parts
    if any(p in ("/", "..") or len(p.encode()) > 255 for p in parts) or parts[0].startswith(".") or any(p.startswith(".") for p in names) or len(parts) > 20:
        return None
    path = root.joinpath(*parts)
    return path if not any(p.is_symlink() for p in (path, *path.parents) if root in p.parents or p == root) else None


async def _receive_outputs(team_id: str, link: Link, team: dict[str, Any], rows: object) -> None:
    """保管の成果物のうち、まだ持っていない物を写す。1 つの失敗で、ほかの受け取りを止めない。"""
    root, have, total = teams.outputs_dir(team_id), dict(team["remote"].get("outputs") or {}), 0
    for row in (rows if isinstance(rows, list) else [])[:OUTPUTS_MAX]:
        path, size, digest = _output_path(root, row.get("path")), row.get("size"), str(row.get("sha256") or "")
        if path is None or not isinstance(size, int) or size < 0 or not _SHA256.fullmatch(digest):
            continue
        total += size
        if have.get(row["path"]) == digest or total > OUTPUTS_TOTAL_MAX:
            continue
        part = _scratch() / f"{team_id}-{digest[:16]}.part"        # 切れたら残し、次は続きから
        try:
            await remote_run.download(link, f"/teams/{team['remote']['team']}/files/{remote.opaque(row.get('file'))}", part, size)
        except RemoteError as exc:
            if exc.transient or exc.code == "lender_lost":
                raise
            part.unlink(missing_ok=True)
            logger.warning("成果物を受け取れません team=%s code=%s", team_id, exc.code)
            continue
        try:
            if await asyncio.to_thread(team_bundle.sha256, part) != digest:
                raise RemoteError("checksum_mismatch", "受け取った中身が壊れていました")
            await asyncio.to_thread(_place, part, path)
        except (RemoteError, OSError) as exc:
            logger.warning("成果物を置けません team=%s reason=%s", team_id, getattr(exc, "code", "") or exc.__class__.__name__)
            continue
        finally:
            part.unlink(missing_ok=True)
        have[row["path"]] = digest
        await asyncio.to_thread(_set, team_id, outputs=dict(have))


def _place(part: Path, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    shutil.move(part, path)


def _adopt(team_id: str, state: dict[str, Any], head: str, pressed: int | None = None) -> list[dict[str, Any]]:
    """写しを板へ重ねる。利用者へ知らせること（質問・完了・停止）を返す。

    pressed は、見張りがこの様子を頼んだときの _pressed。その後に操作の結果（None で呼ぶ）を出していたら、古いので重ねない
    （止めたのに、行き違いで届いた様子で「実行中」へ戻さない。版は空にしてあるので、見張りはすぐ聞き直す）。"""
    events: list[dict[str, Any]] = []

    def save(t: dict[str, Any]) -> None:
        if pressed is None:
            _pressed[team_id] = _pressed.get(team_id, 0) + 1
        elif pressed != _pressed.get(team_id, 0):
            return
        asked = {q.get("id") for q in t.get("questions") or []}
        was, finished = (t.get("leader_run") or {}).get("status"), (t.get("result") or {}).get("finished_at")
        team_copy.adopt(t, state["state"], theirs=t["remote"]["team"])
        received = head in ("", t["git"]["base_commit"], t["git"].get("head"))
        t["remote"].update(revision=str(state.get("revision") or "")[:64], seen=teams._now(), step="running", gone=False,  # noqa: SLF001
                           behind=not received and t["remote"].get("refused") != head)
        result, run = t.get("result") if isinstance(t.get("result"), dict) else None, t.get("leader_run") or {}
        if result is not None and t["remote"].get("landed_outside"):
            result.update(landed=True, landed_outside=True)
        if result is not None and result.get("landable") and received and not result.get("landed"):
            result["can_land"] = True
        if t.get("notify", True) is False:
            return
        name = f"Nexarch: チーム『{str(t['name'])[:40]}』"
        if any(q.get("answer") is None and q.get("id") not in asked for q in t.get("questions") or []):
            events.append({"notify_kind": "team_question", "message": name + "のチームリーダーが質問しています"})
        if result is not None and result.get("finished_at") != finished:
            events.append({"notify_kind": "team_finish", "message": name + ("が完了しました" if result.get("outcome") == "done" else "が止まりました（結果を見てください）")})
        elif was == "running" and run.get("status") in ("failed", "blocked"):
            events.append({"notify_kind": "team_finish", "message": name + "のチームリーダーが止まりました（理由を見てください）"})

    leader_mcp._mutate(team_id, save)  # noqa: SLF001
    _fast_forward(team_id)
    return [{"title": "Nexarch", "team": team_id, **event} for event in events]


def _shown(team_id: str, state: dict[str, Any]) -> None:
    if _read(team_id) is not None and isinstance(state.get("state"), dict):
        team_runner._notify(_adopt(team_id, {**state, "revision": ""}, str(state.get("head") or "")))  # noqa: SLF001


def _fast_forward(team_id: str) -> None:
    """もともと git でない作業場所は、手元で動かすときと同じく、完了したら変更をそのまま入れる。"""
    team = leader_mcp._read(team_id)  # noqa: SLF001
    git, result = team.get("git") or {}, team.get("result") or {}
    if git.get("origin_was_git") or not git.get("enabled") or result.get("outcome") != "done" or result.get("landed") or team["remote"].get("behind") \
            or team["remote"].get("brought") == git.get("head"):
        return
    try:
        with leader_mcp._git_lock:  # noqa: SLF001
            team_git.fast_forward_base(str(team["workdir"]), git)
        landed, said = True, "変更を作業場所へ入れました"
    except team_git.GitError as exc:
        landed, said = False, str(exc)

    def save(t: dict[str, Any]) -> None:
        t["remote"]["brought"] = git["head"]
        t["result"]["landed"] = landed
        leader_mcp.add_timeline(t, "land" if landed else "git", said)

    leader_mcp._mutate(team_id, save)  # noqa: SLF001


# ---------------------------------------------------------------- 見張りを動かす
def _ensure(team_id: str) -> None:
    if (event := _wake.get(team_id)) is not None:
        event.set()
    task = _tasks.get(team_id)
    if task is None or task.done():
        _tasks[team_id] = asyncio.get_running_loop().create_task(_carry(team_id))


def kick(team_id: str) -> None:
    """すぐ見に行く（どのスレッドからでも）。"""
    if _loop is not None and _loop.is_running():
        _loop.call_soon_threadsafe(_ensure, team_id)


async def watch_loop() -> None:
    """動いているほかの機械のチームを見続ける。AONEXIS を起動し直しても、板の記録から続ける。"""
    global _loop
    _loop = asyncio.get_running_loop()
    while True:
        try:
            for team in await asyncio.to_thread(teams.load_all):
                if teams.is_remote(team) and not _settled(team):
                    task = _tasks.get(team["id"])
                    if task is None or task.done():
                        _ensure(team["id"])
        except Exception:  # noqa: BLE001 - 見回りの失敗で常駐を止めない
            logger.exception("ほかの機械のチームの見回りに失敗しました")
        await asyncio.sleep(CHECK_S)


def _run(work: Coroutine[Any, Any, Any]) -> Any:
    """同期の処理（スレッド）から、本体の loop で通信する。"""
    if _loop is None or not _loop.is_running():
        return asyncio.run(work)
    future = asyncio.run_coroutine_threadsafe(work, _loop)
    try:
        return future.result(CALL_S)
    except TimeoutError:
        future.cancel()
        raise RemoteError("lender_lost", "返事がありません。つながってから、もう一度押してください", 503) from None


# ---------------------------------------------------------------- 操作
def _call(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    return {"name": f"control_deck.nexarch_team_{name}", "arguments": arguments, "key": uuid.uuid4().hex}


def goes_there(name: str, arguments: dict[str, Any]) -> bool:
    """動いている機械で行う道具か（状態と結果は手元の写しから、取り込みは手元の git で行う）。"""
    short = name.removeprefix("control_deck.nexarch_team_")
    return short in ("message", "control", "task", "roles", "settings") or (short == "finish" and arguments.get("action") == "close")


def tool(team: dict[str, Any], name: str, arguments: dict[str, Any], *, trusted: bool) -> dict[str, Any]:
    """道具を相手の機械で行う。形と答えは、手元のチームと同じ。通信の失敗は TeamError。"""
    short, args = name.removeprefix("control_deck.nexarch_team_"), {k: v for k, v in arguments.items() if k != "team_id"}
    if trusted and (short in ("roles", "settings", "finish") or short == "task" and args.get("action") == "fix_checks"):
        args["confirmed_by_user"] = True
    settings = args.get("settings")
    if short == "settings" and isinstance(settings, dict) and "notify" in settings and args.get("confirmed_by_user") is True:
        teams.set_notify(team["id"], settings["notify"])             # 通知は、この機械の利用者の設定
        args["settings"] = {k: v for k, v in settings.items() if k != "notify"}
        if not args["settings"] and not {"leader", "members"} & set(args):
            return {"ok": True, "changed": ["notify"], "note": "変えました"}
    row = team["remote"]
    if not row.get("team"):
        if short == "control" and args.get("action") == "stop":
            _set(team["id"], stop=True)
            return {"ok": True, "stopped": True, "note": "始める前に止めます。依頼書は下書きに戻ります"}
        raise teams.TeamError(f"まだ「{row.get('name')}」で始まっていません。始まってから、もう一度押してください", 409)
    if row.get("closed"):
        raise teams.TeamError("このチームはもう閉じています。続きは、新しい依頼として頼んでください", 409)
    try:
        if short == "control" and args.get("action") == "stop":
            answer = _run(_stop(team))
        else:
            answer = _run((_go_on if _goes_on(short, args) else _tell)(team, _call(short, args)))
    except RemoteError as exc:
        if exc.code == "team_not_found":
            _gone(team["id"], str(exc))
            if short == "finish":                              # もう片付いている。手元でも閉じる
                _closed_here(team["id"], str(args.get("summary") or ""))
                return {"ok": True, "state": "done", "note": "相手の機械ではもう片付いていたので、手元で閉じました"}
        raise teams.TeamError(str(exc), exc.status) from exc
    if short == "finish" and not answer.get("needs_confirmation"):
        _set(team["id"], closing=True, landed_outside=args.get("landed_outside") is True)
    kick(team["id"])
    return answer


def _goes_on(short: str, args: dict[str, Any]) -> bool:
    """続ける操作か（再開・伝言・仕事のやり直し）。まだ伝わっていない「止める」は、もう要らない。"""
    return short in ("control", "message") or short == "task" and args.get("action") in ("redo", "reassign", "fix_checks")


async def _stop_there(team_id: str, node: dict, theirs: str) -> bool:
    """相手のチームを止める。伝わったら True。届かなければ、起こさずに控えへ残す（False。次に相手が答えた時に伝わる）。控えにも残せなければ、投げる。"""
    task = stops.spawn(stops.stop(node, stops.TEAM, [(team_id, theirs)]))
    await asyncio.wait({task}, timeout=remote_run.CANCEL_WAIT_S)
    if not task.done() and (await nodes.probe(node)).get("ok"):                 # 起きている。止め終わるのを待つ
        await asyncio.wait({task}, timeout=PRESS_S)
    if await asyncio.to_thread(stops.waiting, node, stops.TEAM, team_id):
        return False
    if not task.done() or not task.result():
        raise RemoteError("lender_unreachable", f"{node['name']} が応答せず、止めることを記録できませんでした。もう一度押してください", 503)
    return True


async def _stop(team: dict[str, Any]) -> dict[str, Any]:
    node = await remote.lender(team["machine"])
    if not await _stop_there(team["id"], node, team["remote"]["team"]):
        return {"ok": True, "stopped": False, "note": f"{node['name']} は休んでいるか、つながりません。起こさずに、次に起きた時に止めます"}
    await _see(team, node)
    return {"ok": True, "stopped": True, "note": "止めました。続けるときは action=resume"}


async def _go_on(team: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    """続ける操作。前の「止める」が後から届いて、続けた仕事を止めないように、先に控えを捨てる。伝えられなければ、控えを戻す。"""
    node = await remote.lender(team["machine"])
    if not await stops.forget(node, stops.TEAM, team["id"]):
        return await _tell(team, body)
    told = False
    try:
        answer = await _tell(team, body)
        told = not answer.get("needs_confirmation")
        return answer
    except RemoteError as exc:
        if exc.code != "team_refused" or body["arguments"].get("action") != "resume":
            raise
        await _see(team, node)                                  # 止まる前だったので、再開を断られた。動いているなら、望みどおり
        told = ((await asyncio.to_thread(_read, team["id"]) or {}).get("leader_run") or {}).get("status") == "running"
        if not told:
            raise
        return {"ok": True, "note": "止めるのをやめました。そのまま続けます"}
    finally:
        if not told:
            await stops.again(node, stops.TEAM, team["id"], team["remote"]["team"])


async def _see(team: dict[str, Any], node: dict) -> None:
    """押した結果をすぐ画面に出す。変更と成果物は見張りが受け取る（版は進めない）。読めなくても、操作は済んでいる。"""
    try:
        async with Link(node) as link:
            state = await link.call("GET", f"/teams/{team['remote']['team']}")
        await asyncio.to_thread(_shown, team["id"], state)
    except RemoteError as exc:
        logger.info("操作の後の様子を読めません team=%s code=%s", team["id"], exc.code)


async def _tell(team: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    async with Link(await remote.lender(team["machine"])) as link:
        path = f"/teams/{team['remote']['team']}/tool"
        try:
            answer = await link.call("POST", path, json=body)
        except RemoteError as exc:
            if not exc.transient:
                raise
            await nodes.probe(link.node)
            try:
                async with asyncio.timeout(PRESS_S if nodes.state(link.node["id"]).healthy else None):
                    await remote.ready(link, _speaker(team["id"]), owner=team.get("owner_user_id"), need=_only_there(link))
                    answer = await link.patiently("POST", path, json=body)
            except TimeoutError:
                raise RemoteError("lender_unreachable", f"{link.name} が応答しません。つながってから、もう一度押してください", 503) from None
    await _see(team, link.node)
    return answer


def _closed_here(team_id: str, summary: str) -> None:
    def save(t: dict[str, Any]) -> None:
        text = teams.clean_text(summary, "まとめ", teams.TEXT_MAX) or "完了にしました"
        t["leader_run"].update(status="done", reason="", finish={"summary": text, "outcome": "done", "at": teams._now()})  # noqa: SLF001
        t["remote"].update(closed=True, closing=False, problem="")
        t["result"] = teams.result_shape({**(t.get("result") or {}), "summary": text, "outcome": "done"}, t)

    leader_mcp._mutate(team_id, save)  # noqa: SLF001


def before_delete(team: dict[str, Any]) -> None:
    """手元の記録を消す前に、相手で動いているチームを閉じる（伝えられなければ、消さずに断る）。"""
    row = team.get("remote") or {}
    if row.get("closed") or row.get("gone"):
        return
    if not row.get("team"):
        _set(team["id"], stop=True)
        raise teams.TeamError("いま始めているところです。止めているので、下書きに戻ってから消してください", 409)

    async def close() -> None:
        async with Link(await remote.lender(team["machine"])) as link:
            await link.call("POST", f"/teams/{row['team']}/tool", json=_call("finish", {"action": "close", "confirmed_by_user": True, "summary": "記録を消しました"}))
            await link.call("POST", f"/teams/{row['team']}/received")

    try:
        _run(close())
    except RemoteError as exc:
        if exc.code not in STOPPED_CODES:
            raise teams.TeamError(f"「{row.get('name')}」へ伝えられないので、まだ消せません: {exc}", 409) from exc


def reset_for_tests() -> None:
    global _loop
    _loop = None
    for registry in (_tasks, _wake, _live, _pressed):
        registry.clear()
