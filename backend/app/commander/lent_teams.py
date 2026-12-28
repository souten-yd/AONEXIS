"""ほかの機械（借りる側）から任された Nexarch のチーム。約束は docs/remote-teams.md、口は lent_teams_router.py。

- 許可・資料の預かり・監査は、Add-on を貸す部品（addons/lending.py）をそのまま使う。
- 届いた束は、借りる側・プロジェクトごとの控え（data の中の bare リポジトリ。箱からは見えない）で確かめてから、チームごとの新しい
  作業場所へ取り出す。場所の名前はこの機械が決め、頼まれた名前は path に使わない。同じプロジェクトを 2 チームが同時に進めても混ざらない。
- 動かすのは、手元のチームと同じ部品（team_leader・agent_mcp.team_tool）。取り込み（land）は借りる側がする。
"""
from __future__ import annotations

import asyncio
import contextlib
import hashlib
import logging
import shutil
import threading
import time
from pathlib import Path
from typing import Any

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field

from app.addons import lending
from app.addons.lending import LendError, Session
from app.commander import leader_mcp, team_attachments, team_bundle, team_copy, team_git, team_leader, team_roles, team_runner, teams
from app.config import codedev_dir, data_dir

logger = logging.getLogger(__name__)

MAX_RUNNING = 8                             # 借りる側ごとの、同時に動かすチーム
KEEP_SECONDS = 14 * 86400                   # 止まってから片付けるまで
ASKING_SECONDS = 30 * 60                    # 質問で待つチームが、機械の眠りを止める長さ
MAX_WAIT_SECONDS = 25.0
LOOK_SECONDS = 1.5
CALLS_KEPT = 30
# 借りる側が変えられる設定。守り（local_only・箱の関所・区分）は頼むときに決まり、後から弱められない
SETTINGS = team_copy.REQUESTED
_locks: dict[str, threading.Lock] = {}
_locks_lock = threading.Lock()
_hashes: dict[tuple[str, int, int], str] = {}


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Project(_Strict):
    id: str = Field(pattern=r"^[0-9a-f]{16,64}$")
    name: str = Field(max_length=200)


class Input(_Strict):
    upload_id: str = Field(max_length=64)
    name: str = Field(min_length=1, max_length=255)


class NewTeam(_Strict):
    key: str = Field(pattern=r"^t[0-9a-f]{8}$")                        # 借りる側のチームの番号（同じなら同じチームを返す）
    name: str = Field(min_length=1, max_length=200)
    text: str = Field(min_length=1, max_length=team_leader.GOAL_MAX)
    project: Project
    bundle: str = Field(default="", max_length=64)                      # 空 = 前に受けた物に base がある
    base: str = Field(pattern=r"^[0-9a-f]{40}([0-9a-f]{24})?$")
    branch: str = Field(min_length=1, max_length=200)
    inputs: list[Input] = Field(default_factory=list, max_length=team_attachments.INPUTS_MAX)
    leader: dict[str, Any] | None = None
    roles: list[dict[str, Any]] | None = Field(default=None, max_length=50)
    settings: dict[str, Any] = Field(default_factory=dict)
    local_only: bool                                                    # 守る会話・守る資料のチームか。借りる側が必ず言う（代理の機密の印では分からない）
    data_class: str = Field(default="", max_length=10)


class ToolCall(_Strict):
    name: str = Field(max_length=100)
    arguments: dict[str, Any]
    key: str = Field(min_length=1, max_length=200)


def _lock(name: str) -> threading.Lock:
    with _locks_lock:
        return _locks.setdefault(name, threading.Lock())


def _root(*parts: str) -> Path:
    return data_dir().joinpath("ai-commander", "lent", *parts)


def _place(borrower_id: str, project_id: str, key: str) -> Path:
    from app.commander import settings as commander_settings, workdir

    base = commander_settings.team_root()
    parent = workdir.resolve_dir(base) if base else codedev_dir().resolve()
    return parent / ".lent" / borrower_id / project_id / key


def _need_teams(session: Session) -> None:
    if not session.teams:
        raise LendError(403, "lend_not_allowed", "貸す側の画面で、Nexarch のチームを任せる許可がされていません")


def _lent(borrower_id: str | None = None) -> list[dict[str, Any]]:
    return [t for t in teams.load_all() if t.get("lent_to") and borrower_id in (None, t["lent_to"])]


def _running(team: dict[str, Any]) -> bool:
    return (team.get("leader_run") or {}).get("status") == "running" or any(t.get("status") == "doing" for t in team.get("tasks") or [])


def _team(session: Session, team_id: str) -> dict[str, Any]:
    _need_teams(session)
    team = next((t for t in _lent(session.id) if t["id"] == team_id), None)
    if team is None:
        raise LendError(404, "team_not_found", "そのチームは見つかりません（片付けたか、別の機械の物です）")
    return team


# ---------------------------------------------------------------- 選べる物
def choices(session: Session) -> dict[str, Any]:
    """使えるリーダーと担い手と、いま受けられるか。closed は、守る会話・守る資料のチーム（ローカル LLM だけ）を動かせない理由。"""
    from app.commander import models

    _need_teams(session)
    fresh = {"id": "t00000000", "roles": team_roles.new_team_roles(), "leader": team_roles.new_team_leader()}
    busy = "" if sum(map(_running, _lent(session.id))) < MAX_RUNNING else f"同時に任せられるのは {MAX_RUNNING} チームまでです"
    reason = busy or team_leader.unavailable(fresh)
    closed = busy or team_leader.unavailable({**fresh, "local_only": True})
    offered = models.role_choices()
    return {"ready": not reason, "reason": reason, "closed_reason": closed, **team_copy.hide(offered, fresh)}  # type: ignore[dict-item]


# ---------------------------------------------------------------- 始める
def start(session: Session, body: NewTeam) -> tuple[dict[str, Any], bool]:
    """チームを作って走らせる。同じ key なら、前に作ったチームを返す（もう一度は走らせない）。返り値は (様子, 新しく作ったか)。"""
    _need_teams(session)
    unknown = sorted(set(body.settings) - set(SETTINGS))
    if unknown:
        raise LendError(422, "invalid_request", f"変えられない設定です: {', '.join(unknown)[:200]}")
    _headless_only([body.leader, body.roles])
    with _lock(f"{session.id}:{body.key}"):
        known = next((t for t in _lent(session.id) if t["lent"]["key"] == body.key), None)
        if known is not None and known.get("leader_run"):
            return state(known), False
        if known is not None:                                   # 作っている途中で止まった残り
            _discard(known)
        team = _create(session, body)
    lending._audit("team.lend.start", borrower=session.id, team=team["id"])  # noqa: SLF001
    return state(team), True


def _create(session: Session, body: NewTeam) -> dict[str, Any]:
    if sum(map(_running, _lent(session.id))) >= MAX_RUNNING:
        raise LendError(409, "too_many_teams", f"同時に任せられるのは {MAX_RUNNING} チームまでです")
    leader, roles = team_copy.reveal(body.leader), team_copy.reveal(body.roles)
    reason = team_leader.unavailable({"leader": leader or team_roles.new_team_leader(), "roles": roles or team_roles.new_team_roles(),
                                      "local_only": body.local_only})
    if reason:
        raise LendError(409, "team_not_ready", reason)
    wanted = {str(n): item.upload_id for n, item in enumerate(body.inputs)}
    ready = lending.ready_uploads(session.id, {**wanted, **({"bundle": body.bundle} if body.bundle else {})})
    lending._need_free(2 * sum(path.stat().st_size for path, _name in ready.values()))  # noqa: SLF001
    ref, dest = team_bundle.base_ref(body.key), _place(session.id, body.project.id, body.key)
    store = _root(session.id, f"{body.project.id}.git")
    team: dict[str, Any] | None = None
    try:
        with _lock(str(store)):
            team_bundle.keep(store, ready["bundle"][0] if body.bundle else None, ref=ref, base=body.base)
            team_bundle.checkout(store, dest, ref=ref, branch=body.branch)
        team = teams.create_team(" ".join(body.name.split())[:teams.NAME_MAX], workdir_path=str(dest), owner_user_id=session.owner_user_id)
        lent = {"lent_to": session.id, "lent": {"key": body.key, "name": session.name, "project": body.project.id, "base": body.base, "at": time.time(), "calls": []}}
        leader_mcp._mutate(team["id"], lambda t: t.update(lent, notify=False, workdir_name=body.project.name[:80] or t["workdir_name"]))  # noqa: SLF001
        teams.update_team(team["id"], {**body.settings, "local_only": body.local_only, **({"data_class": body.data_class} if body.data_class else {})})
        if leader:
            teams.set_leader(team["id"], leader)
        if roles:
            teams.set_roles(team["id"], roles)
        _stage(team["id"], [(ready[str(n)][0], item.name) for n, item in enumerate(body.inputs)], body.local_only)
        return team_leader.start(team["id"], body.text)
    except Exception as exc:
        if team is not None:
            _discard(teams._find_team(teams.load_all(), team["id"]))  # noqa: SLF001
        else:
            shutil.rmtree(dest, ignore_errors=True)
        if isinstance(exc, team_bundle.MissingBase):
            raise LendError(409, "bundle_incomplete", "貸す側に前のコミットがありません。初めから送り直してください") from exc
        if isinstance(exc, (team_git.GitError, teams.TeamError, leader_mcp.ToolError, ValueError)):
            raise LendError(getattr(exc, "status_code", getattr(exc, "status", 422)), "team_refused", _shown(exc, dest)) from exc
        raise


def _shown(exc: Exception, dest: Path | None = None) -> str:
    """借りる側へ返す理由（この機械の道は出さない）。"""
    return str(team_copy.hide(str(exc), {"id": "t00000000", "workdir": str(dest or "")}))[:500]


def _headless_only(value: object) -> None:
    """画面のコンソールは、この機械の利用者が開いている物なので、ほかの機械からは担い手にできない。"""
    if isinstance(value, dict):
        if value.get("kind") == "console" or "session_id" in value:
            raise LendError(422, "invalid_request", "ほかの機械のチームでは、画面のコンソールを担い手にできません")
        value = list(value.values())
    if isinstance(value, list):
        for item in value:
            _headless_only(item)


def _stage(team_id: str, files: list[tuple[Path, str]], local_only: bool) -> None:
    if not files:
        return
    folder = _root("tmp", team_id)
    try:
        items = []
        for n, (path, raw) in enumerate(files):
            name = lending._safe_name(raw)  # noqa: SLF001
            if name is None:
                raise LendError(422, "invalid_request", "資料の名前が正しくありません")
            place = folder / str(n) / name
            place.parent.mkdir(parents=True, mode=0o700)
            shutil.copyfile(path, place)
            items.append(team_attachments.Item(place, place.stat().st_size, 1, local_only))
        rows = [{**row, "source": row["label"]} for row in team_attachments.stage(team_id, items)]
        leader_mcp._mutate(team_id, lambda t: t.update(attachments=rows))  # noqa: SLF001
    finally:
        shutil.rmtree(folder, ignore_errors=True)


# ---------------------------------------------------------------- 様子
def _output_id(path: str) -> str:
    return "out-" + hashlib.sha256(path.encode()).hexdigest()[:24]


def _head(team: dict[str, Any]) -> str:
    """チームのブランチの先頭（まだ何も進んでいなければ、任された時のまま）。"""
    git = team.get("git") or {}
    return team_bundle.head_of(Path(team["workdir"]), f"refs/heads/{git['team_branch']}") if git.get("enabled") else ""


def _outputs(team_id: str) -> list[dict[str, Any]]:
    rows = []
    for row in teams.list_outputs(team_id):
        with contextlib.suppress(OSError):                   # 数えている間に消えた・替わった物は、次に出す
            rows.append({"file": _output_id(row["path"]), **row, "sha256": _digest(teams.outputs_dir(team_id) / row["path"])})
    return rows


def state(team: dict[str, Any]) -> dict[str, Any]:
    out = {"head": _head(team), "outputs": _outputs(team["id"]), "state": team_copy.view(team)}
    return {"team": team["id"], "revision": team_copy.revision(out), **out}


async def status(session: Session, team_id: str, *, after: str = "", wait: float = 0) -> dict[str, Any]:
    deadline = time.monotonic() + min(wait, MAX_WAIT_SECONDS)
    while True:
        now = await asyncio.to_thread(lambda: state(_team(session, team_id)))
        if now["revision"] != after or time.monotonic() >= deadline:
            return now
        await asyncio.sleep(LOOK_SECONDS)


# ---------------------------------------------------------------- 道具
def tool(session: Session, team_id: str, call: ToolCall) -> dict[str, Any]:
    """会話・画面の操作を、手元のチームと同じ道具で行う。同じ key の頼みは 1 度だけ行い、前の答えを返す。"""
    from app.addons import agent_mcp

    with _lock(team_id):
        team = _team(session, team_id)
        done = next((row for row in team["lent"].get("calls") or [] if row["key"] == call.key), None)
        if done is not None:
            return done["answer"]
        arguments = _allowed(call.name, team_copy.reveal(call.arguments))
        try:
            if call.name == agent_mcp.NEXARCH_ROLES_TOOL and "roles" in arguments:      # 画面の役割の保存（丸ごと）
                teams.set_roles(team_id, arguments["roles"])
                answer: dict[str, Any] = {"ok": True}
            else:
                answer = agent_mcp.team_tool(team, call.name, {**arguments, "team_id": team_id}, trusted=False)
        except (HTTPException, teams.TeamError) as exc:
            raise LendError(exc.status_code, "team_refused", _shown(Exception(str(getattr(exc, "detail", exc))), Path(team["workdir"]))) from exc
        answer = team_copy.hide(answer, team)

        def keep(t: dict[str, Any]) -> None:
            t["lent"]["calls"] = [*(t["lent"].get("calls") or []), {"key": call.key, "answer": answer}][-CALLS_KEPT:]

        leader_mcp._mutate(team_id, keep)  # noqa: SLF001
    action = str(arguments.get("action") or "")
    if action in ("stop", "resume", "close") and not answer.get("needs_confirmation"):
        lending._audit(f"team.lend.{action}", borrower=session.id, team=team_id)  # noqa: SLF001
    return answer


def _allowed(name: str, arguments: Any) -> dict[str, Any]:
    from app.addons import agent_mcp as mcp

    if name not in (mcp.NEXARCH_MESSAGE_TOOL, mcp.NEXARCH_CONTROL_TOOL, mcp.NEXARCH_TASK_TOOL, mcp.NEXARCH_ROLES_TOOL, mcp.NEXARCH_SETTINGS_TOOL,
                    mcp.NEXARCH_FINISH_TOOL) or (name == mcp.NEXARCH_FINISH_TOOL and arguments.get("action") != "close"):
        raise LendError(422, "tool_not_allowed", "この操作は、任せた側の機械で行います")
    settings = arguments.get("settings")
    if name == mcp.NEXARCH_SETTINGS_TOOL and ("members" in arguments or (isinstance(settings, dict) and not {*settings} <= {*SETTINGS, "name", "reset"})):
        raise LendError(422, "tool_not_allowed", "ほかの機械のチームでは変えられない設定です")
    _headless_only(arguments)
    return arguments


# ---------------------------------------------------------------- 束と成果物
def bundle(session: Session, team_id: str, have: str) -> dict[str, Any]:
    """have（借りる側が持つコミット）から先頭までの束を作る。have を知らなければ、任された時の姿から。"""
    team = _team(session, team_id)
    with _lock(team_id):
        head, work = _head(team), Path(team["workdir"])
        if not head:
            raise LendError(409, "no_changes", "チームのブランチがまだありません")
        have = have if team_bundle.valid_commit(have) and team_bundle.has_commit(work, have) else team["lent"]["base"]
        if have == head:
            raise LendError(409, "no_changes", "新しい変更はありません")
        out = _root(session.id, "files", team_id) / f"bundle-{head[:16]}-{have[:16]}"
        if not out.is_file():
            shutil.rmtree(out.parent, ignore_errors=True)       # 渡し終えた前の束は、作り直せる
            out.parent.mkdir(parents=True, mode=0o700)
            try:
                team_bundle.pack(work, f"refs/heads/{team['git']['team_branch']}", out, have=have)
            except team_git.GitError as exc:
                raise LendError(409, "bundle_failed", _shown(exc, work)) from exc
    return {"file": out.name, "size": out.stat().st_size, "sha256": _digest(out), "head": head, "ref": f"refs/heads/{team['git']['team_branch']}"}


def _digest(path: Path) -> str:
    info = path.stat()
    key = (str(path), info.st_mtime_ns, info.st_size)
    if key not in _hashes:
        if len(_hashes) > 2000:
            _hashes.clear()
        _hashes[key] = team_bundle.sha256(path)
    return _hashes[key]


def open_file(session: Session, team_id: str, file_id: str) -> tuple[Path, dict[str, Any]]:
    """作ってある束か、チームの保管の成果物。保管は一覧にある物だけを開く。"""
    _team(session, team_id)
    folder = _root(session.id, "files", team_id)
    path = next((p for p in folder.iterdir() if p.name == file_id), None) if folder.is_dir() else None
    if path is None:
        row = next((r for r in teams.list_outputs(team_id, limit=10_000) if _output_id(r["path"]) == file_id), None)
        path = teams.outputs_dir(team_id) / row["path"] if row else None
    if path is None or path.is_symlink() or not path.is_file():
        raise LendError(404, "file_not_found", "そのファイルは見つかりません")
    return path, {"content_type": "application/octet-stream", "sha256": _digest(path), "name": path.name}


# ---------------------------------------------------------------- 片付け
def received(session: Session, team_id: str) -> dict[str, Any]:
    """借りる側が、閉じたチームの物を受け取り終えた。もう要らないので片付ける。知らせが 2 度来てもよい。"""
    _need_teams(session)
    team = next((t for t in _lent(session.id) if t["id"] == team_id), None)
    if team is not None:
        if _running(team):
            raise LendError(409, "team_running", "まだ動いているチームは片付けられません")
        _discard(team)
        lending._audit("team.lend.received", borrower=session.id, team=team_id)  # noqa: SLF001
    return {"ok": True}


def _discard(team: dict[str, Any]) -> None:
    teams.delete_team(team["id"])
    place = Path(str(team.get("workdir") or ""))
    if ".lent" in place.parts and place.name == team["lent"]["key"]:
        shutil.rmtree(place, ignore_errors=True)
    shutil.rmtree(_root(team["lent_to"], "files", team["id"]), ignore_errors=True)


async def stop_all(borrower_id: str) -> None:
    """任せる許可が無くなった。作った物は残し、動いているチームだけを止める（何度呼ばれてもよい）。"""
    def stop() -> None:
        for team in filter(_running, _lent(borrower_id)):
            team_leader.stop(team["id"])
            team_runner.stop_team(team["id"])
            leader_mcp.timeline(team["id"], "stop", "ほかの機械からチームを任せる許可が無くなったので止めました")
            lending._audit("team.lend.stop", borrower=borrower_id, team=team["id"], reason="revoked")  # noqa: SLF001

    await asyncio.to_thread(stop)


def _last_moved(team: dict[str, Any]) -> float:
    return max(float(team["lent"].get("at") or 0), *(float(row.get("at") or 0) for row in team.get("timeline") or [{}]))


def sweep(now: float | None = None) -> None:
    """止まってから 14 日過ぎたチームと、どのチームも使わないまま 14 日過ぎた控えを消す。"""
    oldest = (time.time() if now is None else now) - KEEP_SECONDS
    for team in _lent():
        if not _running(team) and _last_moved(team) < oldest:
            _discard(team)
    used = {f"{team['lent_to']}/{team['lent']['project']}.git" for team in _lent()}
    for store in _root().glob("*/*.git"):
        if f"{store.parent.name}/{store.name}" not in used and store.stat().st_mtime < oldest:
            shutil.rmtree(store, ignore_errors=True)


async def sweep_loop() -> None:
    while True:
        try:
            await asyncio.to_thread(sweep)
        except Exception:  # noqa: BLE001 - 掃除の失敗で常駐を止めない
            logger.exception("任されたチームの片付けに失敗しました")
        await asyncio.sleep(3600)


def going() -> list[dict[str, Any]]:
    """任されて動いているチーム。"""
    return [{"id": team["id"], "borrower": team["lent_to"], "what": "チーム", "title": str(team.get("name") or ""), "count": 1,
             "since": float(team["lent"].get("at") or 0)} for team in filter(_running, _lent())]


def in_use(now: float | None = None) -> list[str]:
    """この機械を眠らせると困る理由。答えを待つだけのチームは、聞いてから 30 分だけ数える（起きれば続きから動く）。"""
    now, running, asking = time.time() if now is None else now, 0, 0
    for team in filter(_running, _lent()):
        waiting = [float(q.get("asked_at") or 0) for q in team.get("questions") or [] if q.get("answer") is None]
        if waiting and not any(t.get("status") == "doing" for t in team.get("tasks") or []):
            asking += len(waiting) if now - max(waiting) < ASKING_SECONDS else 0
        else:
            running += 1
    return [f"任されたチーム {running} 件"] * bool(running) + [f"待っている質問 {asking} 件"] * bool(asking)


lending.on_revoke(stop_all)
