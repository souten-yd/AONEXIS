"""ホームの「作業と分岐」の区画: 動いている作業 1 件を 1 本の幹、分かれた仕事を parts にして返す（docs/design-home-three-machines.md 4）。

元は既存の記録だけ: Job（メモリ）・会話の途中の記録・Nexarch の板・配ったコマンドの記録・貸し借りの記録・ワークフローと Project Lab の実行・端末。
本人の物だけを返す。だれの物でもない物（貸した仕事・予定・端末）は、管理者にだけ見せる（summary._not_jobs と同じ線引き）。
分からない物は null。機械が決まっていない仕事の machine は空の文字にする。秘密の会話は、題も、道具や予定の文も出さない。
"""
from __future__ import annotations

import json
import logging
import time
from collections.abc import Callable, Iterable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import psutil

from app.home.branches import Reader
from app.models_mgmt import nodes
from app.models_mgmt.nodes import LOCAL_ID

logger = logging.getLogger("control_deck.home.work")

RECENT_S, RECENT_MAX = 30 * 60, 3          # 直前に終わった物（動いている物があるとき）
DAY_S, DAY_MAX = 24 * 3600, 6              # 動いている物が無いときに見せる、終わった物
ITEMS_MAX, PARTS_MAX = 30, 24              # 超えた分は数だけ返す
TITLE_MAX, TEXT_MAX = 120, 120
NO_HANDS = "引き継ぐ担い手がありません"
SECRET = "秘密の会話"
ASKS = ("許可を待っています", "答えを待っています")
ORDER = {"running": 0, "waiting": 1, "queued": 2, "idle": 3, "failed": 4, "done": 5, "gone": 5}          # idle = 開いたままで、次のひとことを待っている CLI（答えの要る waiting とは別）、gone = ほかの機械で、見ていない間に終わった物
OVER = ("done", "failed", "gone")
JOB_STATUS = {"running": "running", "queued": "queued", "succeeded": "done", "failed": "failed", "interrupted": "failed"}          # 取り消した物は出さない
TASK_STATUS = {"doing": "running", "todo": "queued", "rejected": "queued", "review": "waiting", "blocked": "waiting", "done": "done"}
UNIT_STATUS = {"waiting": "queued", "preparing": "running", "running": "running", "passed": "done", "failed": "failed", "error": "failed"}
TOOL_STATUS = {"running": "running", "pending": "queued", "completed": "done", "failed": "failed", "error": "failed"}
RUN_STATUS = {"RUNNING": "running", "CANCELING": "running", "QUEUED": "queued", "WAITING": "waiting"}
CLOUD_NAMES = {"zen": "OpenCode", "runpod": "RunPod"}
MEDIA = ("image", "picture", "3d", "video", "music", "audio", "sound", "voice", "sonic", "画像", "動画", "音楽")
# Job の種類の頭 → (区画の kind, 押すと開く画面)。ここに無い種類は道具
JOB_KINDS = {"opencode.": ("code", "/opencode-v2"), "workflow.": ("workflow", "/workflows"), "knowledge.": ("tool", "/knowledge"), "rag.": ("tool", "/knowledge"),
             "web.": ("tool", "/knowledge"), "patents.": ("tool", "/patents"), "news.": ("tool", "/news"), "model.": ("tool", "/models"), "llama.": ("tool", "/models"),
             "addon.": ("tool", "/apps"), "work.run": ("command", "/terminal"), "diagnostics.": ("tool", "/system")}


def _text(value: Any, limit: int = TITLE_MAX) -> str:
    text = " ".join(str(value or "").split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _whole(value: Any) -> int | None:
    return int(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _at(value: datetime | None) -> int | None:
    return int((value if value.tzinfo else value.replace(tzinfo=timezone.utc)).timestamp()) if value else None


def _progress(done: Any, total: Any, text: Any = "") -> dict[str, Any] | None:
    out = {"done": _whole(done), "total": _whole(total) or None, "text": _text(text, TEXT_MAX)}
    return out if out["text"] or out["total"] else None


def _item(ident: str, kind: str, title: Any, status: str, to: str, *, machine: str = LOCAL_ID, model: str | None = None, via: str | None = None, started: Any = None,
          finished: Any = None, progress: dict | None = None, branch: dict | None = None, ask: str | None = None, parts: Iterable[dict] = ()) -> dict[str, Any]:
    rows = sorted(parts, key=lambda part: ORDER[part["status"]])
    return {"id": ident, "kind": kind, "title": _text(title) or "作業", "status": status, "machine": machine, "model": model or None, "via": via,
            "started_at": _whole(started) or None, "finished_at": _whole(finished) or None, "progress": progress, "branch": branch, "ask": ask, "to": to,
            "parts": rows[:PARTS_MAX], "parts_total": len(rows)}


def _part(ident: Any, title: Any, status: str, to: str, *, machine: str = LOCAL_ID, model: str | None = None, via: str | None = None, started: Any = None, finished: Any = None,
          branch: dict | None = None, progress: dict | None = None, ask: str | None = None) -> dict[str, Any]:
    return {"id": str(ident), "title": _text(title) or "仕事", "status": status, "machine": machine, "model": model or None, "via": via, "started_at": _whole(started) or None,
            "finished_at": (_whole(finished) or None) if status in ("done", "failed") else None, "branch": branch, "progress": progress, "ask": ask, "to": to}


def placed(model: str, usage: str, since: float | None = None, until: float | None = None) -> tuple[str, str | None]:
    """(作業が動いている機械, 機械の外で動くならその名前)。since からの間に送った機械の記録があれば、それ（動いている依頼が枠を使うので、次の依頼の行き先とは違うことがある）。
    無ければ、いま頼むと行く所を、ゲートウェイと同じ部品で決める node_router.look に聞く。断られる依頼は、機械が決まっていない（空の文字）。"""
    from app.models_mgmt import cloud, node_router, swap_scheduler
    from app.security import caller_tier

    name = model.removeprefix("controldeck/")
    if kind := caller_tier.outside_model(name):
        provider = cloud.PROVIDERS.get(name.removeprefix(cloud.PREFIX).partition("/")[0]) if kind == "cloud" else None
        return LOCAL_ID, (provider or {}).get("name") or CLOUD_NAMES.get(kind, "クラウド")
    if not name:
        return LOCAL_ID, None
    # 始まりが分からなくても、決めたばかりの行き先は記録で見る（その間は、送った依頼の分だけ枠が埋まって見える）
    if machine := node_router.answering(usage, name, since or time.time() - swap_scheduler.EXPECT_S, until):
        return _spot(None if machine == LOCAL_ID else nodes.get(machine))
    seen = node_router.look(name, usage)
    return ("", None) if seen.how == "refuse" else _spot(seen.node)


def runs_as(model: str, usage: str, since: float | None = None, until: float | None = None, *, going: bool = True) -> str | None:
    """作業で動くモデルの名前。用途の割り当てが別のモデルへ替えるときは、その名前（記録、無ければ いま頼むと動く物）。
    終わっていて記録が無い・断られるなど、替わった先が分からなければ None（頼んだ名前を、動いた名前と見せない）。"""
    from app.models_mgmt import node_router, swap_scheduler, usage_placement
    from app.security import caller_tier

    name = model.removeprefix("controldeck/")
    if not name or caller_tier.outside_model(name) or not usage_placement.wants_nodes(usage):
        return name or None
    if seen := node_router.answered(usage, name, since or time.time() - swap_scheduler.EXPECT_S, until):
        ran = seen[1]
    else:
        ran = node_router.look(name, usage).model if going else ""
    return ran or (name if all(target == name for _, target in node_router.placed_target(usage, name)) else None)


def _spot(node: dict[str, Any] | None) -> tuple[str, str | None]:
    if node is None or nodes.on_this_machine(node):
        return LOCAL_ID, None
    return (LOCAL_ID, "RunPod") if node.get("provider") else (node["id"], None)


class _Look:
    """1 人分の要約を作る間の、共通の控え。"""

    def __init__(self, user_id: int, admin: bool) -> None:
        self.user_id, self.admin, self.now, self.git = user_id, admin, time.time(), Reader()
        self.machines = {node["name"]: node["id"] for node in nodes.list_nodes()}
        self._placed: dict[tuple[Any, ...], tuple[str, str | None]] = {}
        self._runs: dict[tuple[Any, ...], str | None] = {}

    def placed(self, *asked: Any) -> tuple[str, str | None]:
        """placed の控え（子エージェントが多くても、同じ問いは 1 回だけ）。"""
        if asked not in self._placed:
            self._placed[asked] = placed(*asked)
        return self._placed[asked]

    def runs_as(self, *asked: Any, going: bool) -> str | None:
        """runs_as の控え。"""
        if (*asked, going) not in self._runs:
            self._runs[(*asked, going)] = runs_as(*asked, going=going)
        return self._runs[(*asked, going)]

    def mine(self, owner: int | None) -> bool:
        return owner == self.user_id or owner is None and self.admin

    def recent(self, finished: Any) -> bool:
        return bool(finished) and self.now - float(finished) <= DAY_S


# ---------------------------------------------------------------- Job（会話・道具・コマンド）


def _shown_jobs(look: _Look) -> list[Any]:
    from app.jobs import service as jobs

    rows = [job for job in jobs.list_jobs(limit=10_000) if look.mine(job.owner_user_id) and job.status in JOB_STATUS and not job.kind.startswith("addon.lent.")
            and (job.status in ("queued", "running") or look.recent(job.finished_at))
            # メモリが空くまで始めない自動の Job は、いつ始まるか分からない（auto_update.job_reasons と同じ）
            and not (job.status == "queued" and job.wait_reason == jobs.MEMORY_WAIT and job.owner_user_id is None)]
    tools = {(job.owner_user_id, job.kind.split(".")[2]) for job in rows if job.kind.startswith("addon.agent_tool.")}
    # 道具を呼ぶと、Add-on の側も Job を 1 つ作る。同じ仕事を 2 つに見せない
    return [job for job in rows if not (job.kind.startswith("addon.runtime.") and (job.owner_user_id, job.kind.split(".", 2)[2]) in tools)]


def _job_item(look: _Look, job: Any) -> dict[str, Any]:
    from app.addons import registry

    kind, to = next((value for head, value in JOB_KINDS.items() if job.kind.startswith(head)), ("tool", "/system"))
    machine, title, seen = LOCAL_ID, job.title, job.progress or {}
    if job.kind.startswith("addon."):
        addon = job.kind.split(".", 3)[2]
        kind = "media" if any(word in f"{job.kind} {title}".lower() for word in MEDIA) else "tool"
        machine = registry.machine_of(addon) or LOCAL_ID
        try:
            pages = registry.status(addon).get("contributions", {}).get("navigation") or []
        except registry.AddonRegistryError:
            pages = []
        to = next((page.get("route") or f"/x/{addon}/{page['id']}" for page in pages), to)
    return _item(f"job:{job.id}", kind, title, JOB_STATUS[job.status], to, machine=machine, started=job.created_at, finished=job.finished_at,
                 progress=_progress(seen.get("completed"), seen.get("total"), seen.get("status")))


def _jobs(look: _Look) -> list[tuple[dict[str, Any], Callable[[], dict[str, Any]] | None]]:
    """(作業, 出すと決まってから詳しく作る関数)。会話の記録は大きいので、出す物だけを読む。"""
    from app.work import run

    rows, chats, found = _shown_jobs(look), [], []
    runs = {view.get("job_id"): view for view in run.saved()} if any(job.kind == "work.run" for job in rows) else {}
    for job in rows:
        base = _job_item(look, job)
        if job.kind == "chat.completion":
            chats.append(job.id)
            base.update(kind="chat", to="/assistant")
            found.append((base, lambda job=job, base=base: _chat(look, job, base)))
        elif view := runs.get(job.id):
            found.append((base, lambda base=base, view=view: {**base, **_run_detail(look, view, base["to"])}))
        else:
            found.append((base, None))
    return found


def _run_detail(look: _Look, view: dict[str, Any], to: str) -> dict[str, Any]:
    units = [unit for unit in view.get("units") or [] if unit.get("state") in UNIT_STATUS]
    parts = [_part(unit["id"], unit.get("name"), UNIT_STATUS[unit["state"]], to, machine=str(unit.get("machine") or ""), started=unit.get("started_at"),
                   finished=unit["started_at"] + (unit.get("seconds") or 0) if unit.get("started_at") else None) for unit in units]
    parts.sort(key=lambda part: ORDER[part["status"]])
    return {"branch": look.git.of(str(view.get("project") or "")) if view.get("state") == "running" else None, "parts": parts[:PARTS_MAX], "parts_total": len(parts)}


def _loads(text: str | None) -> dict[str, Any]:
    try:
        value = json.loads(text or "{}")
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def _chat(look: _Look, job: Any, base: dict[str, Any]) -> dict[str, Any]:
    from sqlalchemy import select

    from app.database import SessionLocal
    from app.models import ChatMessage, Conversation

    with SessionLocal() as db:
        row = db.execute(select(ChatMessage.model, ChatMessage.meta_json, Conversation.id, Conversation.title, Conversation.confidential_at)
                         .join(Conversation, Conversation.id == ChatMessage.conversation_id)
                         .where(ChatMessage.id == (job.idempotency_key or ""), Conversation.owner_user_id == job.owner_user_id)).first()
    if row is None:                    # 会話が消えた・まだ書かれていない。題に発言の頭が入っているので、そのままは出さない
        return {**base, "title": "会話"}
    model, raw, conversation, title, secret = row
    meta, running = _loads(raw), base["status"] in ("running", "queued")
    code, answered = meta.get("mode") == "code", meta.get("answered") or {}
    usage = "opencode" if code else "assistant"
    ref = str(answered.get("model") or meta.get("model_ref") or model or "").removeprefix("controldeck/")
    if answered.get("machine") and not look.placed(ref, usage)[1]:
        machine, via = look.machines.get(str(answered["machine"]), LOCAL_ID) if answered.get("away") else LOCAL_ID, None
    else:
        machine, via = look.placed(ref, usage, job.created_at, job.finished_at)
    tools = [tool for tool in meta.get("tools") or [] if isinstance(tool, dict)]
    asks = next((one for one in meta.get("permissions") or [] if isinstance(one, dict) and one.get("status") == "pending"), None) if running else None
    question = next((tool for tool in tools if tool.get("name") == "question" and tool.get("status") in ("running", "pending")), None) if running else None
    todos = [todo for todo in meta.get("todos") or [] if isinstance(todo, dict)]
    doing = next((str(todo.get("content") or "") for todo in todos if todo.get("status") == "in_progress"), "")
    stage = next((str(step.get("label") or "") for step in reversed(meta.get("progress") or []) if isinstance(step, dict)), "")
    said = ASKS[0] if asks else ASKS[1] if question else "" if secret or not running else doing or stage
    to = f"/assistant?conversation={conversation}"
    return {**base, "kind": "code" if code else "chat", "title": SECRET if secret else _text(title), "to": to, "ask": _ask(asks, question, secret=bool(secret)),
            "status": "waiting" if asks or question else base["status"], "machine": machine, "via": via, "model": None if ref == "auto" else ref or None,
            "progress": _progress(sum(todo.get("status") == "completed" for todo in todos), len(todos), said),
            "branch": look.git.of(str(meta.get("project_path") or "")) if running and code else None,
            **_children(look, tools, to, running=running, secret=bool(secret), parent=ref)}


def _ask(permission: dict[str, Any] | None, question: dict[str, Any] | None, *, secret: bool) -> str | None:
    """人を待っている中身の短い文。許可は操作の名前だけ（命令や道は出さない）。"""
    if permission:
        action = _text(permission.get("action"), 40)
        return f"{action} の許可を待っています" if action and not secret else ASKS[0]
    if question is None:
        return None
    asked = (question.get("input") or {}).get("questions") if isinstance(question.get("input"), dict) else None
    first = asked[0] if isinstance(asked, list) and asked and isinstance(asked[0], dict) else {}
    return ASKS[1] if secret else _text(first.get("question"), TEXT_MAX) or ASKS[1]


def _children(look: _Look, tools: list[dict[str, Any]], to: str, *, running: bool, secret: bool, parent: str) -> dict[str, Any]:
    """OpenCode が起こした子エージェント。"""
    from app.integrations.opencode.child_steps import SUBAGENT_TOOLS

    parts = []
    for tool in tools:
        if tool.get("name") not in SUBAGENT_TOOLS:
            continue
        status = TOOL_STATUS.get(str(tool.get("status")), "done")
        if not running and status in ("running", "queued"):          # 親が終わった後に、動いたままの印が残ることがある
            status = "done"
        spec, child = tool.get("input") if isinstance(tool.get("input"), dict) else {}, tool.get("child") or {}
        role = str(spec.get("agent") or spec.get("subagent_type") or "子エージェント")
        model = str(tool.get("model") or "").removeprefix("controldeck/") or parent
        asked = (model, "subagent", _whole(tool.get("started_at")), _whole(tool.get("ended_at")))
        machine, via = look.placed(*asked)          # ゲートウェイも、子の依頼をこの用途で振り分ける
        todos = [todo for todo in child.get("todos") or [] if isinstance(todo, dict)]
        step = next((f"{one.get('name') or ''} {one.get('title') or ''}" for one in reversed(child.get("steps") or []) if one.get("status") == "running"), "")
        parts.append(_part(tool.get("id"), role if secret else spec.get("description") or role, status, to, machine=machine, via=via, model=look.runs_as(*asked, going=status in ("running", "queued")),
                           started=tool.get("started_at"), finished=tool.get("ended_at"),
                           progress=_progress(sum(todo.get("status") == "completed" for todo in todos), len(todos), "" if secret or status != "running" else step)))
    parts.sort(key=lambda part: ORDER[part["status"]])
    return {"parts": parts[:PARTS_MAX], "parts_total": len(parts)}


# ---------------------------------------------------------------- Nexarch のチーム


def _secret_conversations(ids: set[str]) -> set[str]:
    from sqlalchemy import select

    from app.database import SessionLocal
    from app.models import Conversation

    if not ids:
        return set()
    with SessionLocal() as db:
        return set(db.scalars(select(Conversation.id).where(Conversation.id.in_(ids), Conversation.confidential_at.is_not(None))))


def _team_status(team: dict[str, Any], look: _Look) -> tuple[str, float | None] | None:
    """(様子, 終わった時刻)。出さない物（下書き・前に終わった物・まだ頼んでいない板）は None。"""
    from app.commander import team_summary

    waiting = team_summary.attention(team)
    run, result = team.get("leader_run") or {}, team.get("result") or {}
    busy = run.get("status") == "running" or any(task.get("status") == "doing" for task in team.get("tasks") or [])
    if team.get("draft"):
        return None
    if any(one["kind"] == "question" for one in waiting) or busy and any(one["kind"] == "stuck" for one in waiting):
        return "waiting", None
    if busy:
        return "running", None
    ended = result.get("finished_at") or run.get("ended_at")
    if not look.recent(ended) or run.get("status") == "stopped":
        return None
    return "failed" if run.get("status") in ("failed", "blocked") or result.get("outcome") == "failed" else "done", ended


def _team_to(team: dict[str, Any]) -> str:
    return f"/commander?view=team&team={team['id']}"


def _task_part(look: _Look, team: dict[str, Any], task: dict[str, Any], *, machine: str, secret: bool) -> dict[str, Any]:
    from app.commander import team_summary

    git, runs = team.get("git") or {}, [run for run in task.get("runs") or [] if isinstance(run, dict)]
    status = "running" if team_summary._running(task) else TASK_STATUS.get(str(task.get("status")), "queued")  # noqa: SLF001 - 「動いている」の数え方は 1 つ
    last, name = runs[-1] if runs else {}, str(task.get("branch") or "")
    branch = look.git.of(str(task.get("cwd") or ""), str(git.get("team_branch") or "")) if name and status == "running" and machine == LOCAL_ID else None
    if name and branch is None:
        branch = {"repo": str(team.get("workdir_name") or ""), "name": name, "base": str(git.get("team_branch") or "") or None, "changes": None}
    return _part(task.get("id"), f"仕事 {task.get('id')}" if secret else task.get("title"), status, _team_to(team), machine=machine, started=(runs[0] if runs else {}).get("started_at"),
                 finished=last.get("ended_at"), ask=NO_HANDS if task.get("blocked_reason") == "no_handoff" else None, model=str(last.get("model_label") or "") or None,
                 via=_via(look, last), branch=branch)


def _via(look: _Look, run: dict[str, Any]) -> str | None:
    """担い手のモデルが、機械の外で動くか（契約の CLI か、名前で外と分かるモデル）。"""
    cli = str(run.get("cli") or "")
    if cli in ("claude", "codex", "gemini"):
        return {"claude": "Claude Code", "codex": "Codex", "gemini": "Gemini CLI"}[cli]
    return look.placed(str(run.get("model") or ""), "nexarch")[1] if run.get("model") else None


def _teams(look: _Look) -> list[tuple[dict[str, Any], Callable[[], dict[str, Any]] | None]]:
    from app.commander import team_summary, teams

    found = []
    for team in teams.load_all():
        lent = bool(team.get("lent_to"))
        if not look.mine(None if lent else team.get("owner_user_id")) or (seen := _team_status(team, look)) is None:
            continue
        status, ended = seen
        run, step = team.get("leader_run") or {}, team_summary.progress(team)
        machine = str(team.get("machine") or LOCAL_ID)
        base = _item(f"team:{team['id']}", "lent" if lent else "team", team.get("name"), status, _team_to(team), machine=machine,
                     model=str(run.get("model_label") or "") or None, started=run.get("started_at") or team.get("created_at"), finished=ended,
                     progress=_progress(step["done"], step["total"], team_summary.latest_activity(team) if ended is None else ""))

        def detail(team: dict = team, base: dict = base, machine: str = machine) -> dict[str, Any]:
            secret = bool(_secret_conversations({team_summary.conversation_id(team)} - {""}))
            parts = [_task_part(look, team, task, machine=machine, secret=secret) for task in team_summary._live_tasks(team)]  # noqa: SLF001
            parts.sort(key=lambda part: ORDER[part["status"]])
            git = team.get("git") or {}
            live = base["status"] in ("running", "waiting")
            branch = look.git.of(str(git.get("team_wt") or ""), str(git.get("base_branch") or "")) if live and machine == LOCAL_ID else None
            if branch is None and git.get("team_branch"):
                branch = {"repo": str(team.get("workdir_name") or ""), "name": str(git["team_branch"]), "base": str(git.get("base_branch") or "") or None, "changes": None}
            asked = next((one for one in team_summary.attention(team) if one["kind"] in ("question", "stuck")), None) if base["status"] == "waiting" else None
            base["ask"] = (None if asked is None else NO_HANDS if asked.get("reason") == "no_handoff" else "止まっている仕事があります" if asked["kind"] == "stuck"
                           else ASKS[1] if secret else _text(asked["text"], TEXT_MAX) or ASKS[1])
            if secret:
                base.update(title=f"{SECRET}のチーム", progress=base["progress"] and {**base["progress"], "text": ""})
            return {**base, "branch": branch, "parts": parts[:PARTS_MAX], "parts_total": len(parts)}

        found.append((base, detail))
    return found


# ---------------------------------------------------------------- だれの Job でもない物


def _runs(look: _Look) -> list[tuple[dict[str, Any], None]]:
    """端末・チームの確認・ワークフローが、機械へ配ったコマンド。頼んだ人の記録が無いので、管理者にだけ見せる。"""
    from app.work import run, uses

    views = {view["id"]: view for view in run.going()} if look.admin else {}
    return [(_item(f"work:{row['id']}", "command", row["title"], "running", "/terminal", started=row["created_at"],
                   progress=_progress(row["progress"]["completed"], row["progress"]["total"], row["progress"]["status"])) | _run_detail(look, views[row["id"]], "/terminal"), None)
            for row in (uses.going() if look.admin else []) if row["id"] in views]


def _lent(look: _Look) -> list[tuple[dict[str, Any], None]]:
    from app.addons import lending

    return [(_item(f"lent:{row['id']}", "lent", row["title"], "running", "/settings/nodes", started=row["since"], progress=_progress(None, None, f"{row['name']} から · {row['what']}")), None)
            for row in (lending.going() if look.admin else []) if row["what"] != "チーム"]          # チームは、板の方から分岐つきで出す


def _workflows(look: _Look) -> list[tuple[dict[str, Any], None]]:
    """ワークフローの実行。自動で始まる物が多く、だれが始めたかの記録が無いので、管理者にだけ見せる。"""
    from sqlalchemy import select

    from app.database import SessionLocal
    from app.models import Workflow, WorkflowPause
    from app.models import WorkflowExecution as Run

    if not look.admin:
        return []
    with SessionLocal() as db:
        rows = db.execute(select(Run.id, Run.status, Run.started_at, Run.context_json, Run.workflow_id, Workflow.name, Workflow.definition_json)
                          .join(Workflow, Workflow.id == Run.workflow_id).where(Run.status.in_(("QUEUED", "RUNNING", "WAITING"))).order_by(Run.id.desc()).limit(ITEMS_MAX)).all()
        held = {row[0]: _text(row[1], TEXT_MAX) or ASKS[1] for row in db.execute(
            select(WorkflowPause.execution_id, WorkflowPause.message).where(WorkflowPause.execution_id.in_([row[0] for row in rows]), WorkflowPause.status == "PENDING",
                                                                            WorkflowPause.pause_type.in_(("approval", "form"))))} if rows else {}          # 時間を待つだけの物は、人を待っていない
    out = []
    for ident, status, started, context, workflow, name, definition in rows:
        steps = [step for step in _loads(context).values() if isinstance(step, dict) and step.get("status")]
        done = sum(str(step["status"]).upper() in ("SUCCEEDED", "SKIPPED") for step in steps)
        out.append((_item(f"workflow:{ident}", "workflow", name, RUN_STATUS[status], f"/workflows/{workflow}", started=_at(started), ask=held.get(ident),
                          progress=_progress(done, max(len(_loads(definition).get("nodes") or []), done))), None))
    return out


def _projects(look: _Look) -> list[tuple[dict[str, Any], None]]:
    from sqlalchemy import select

    from app.database import SessionLocal
    from app.models import ProjectRun as Run

    with SessionLocal() as db:
        rows = db.execute(select(Run.id, Run.status, Run.started_at, Run.project_id, Run.project_name, Run.profile_id, Run.working_directory, Run.created_by)
                          .where(Run.status.in_(Run.RUNNING)).order_by(Run.id.desc()).limit(ITEMS_MAX)).all()
    return [(_item(f"project:{row.id}", "command", f"{row.project_name or 'プロジェクト'}（{row.profile_id}）", RUN_STATUS[row.status], f"/project-lab?project={row.project_id}&run={row.id}",
                   started=_at(row.started_at), branch=look.git.of(row.working_directory)), None) for row in rows if look.mine(row.created_by)]


def _terminals(look: _Look) -> list[tuple[dict[str, Any], None]]:
    """端末。返事を待っているだけの AI の CLI は idle、開いたままのエディターなどは出さない。見分けは眠らせない理由と同じ 1 つ（terminals/activity.py）。"""
    from app.terminals import activity
    from app.terminals.manager import IDLE_COMMANDS, manager

    rows = [row for row in manager.list_sessions() if row.get("alive", True) and (look.admin or look.mine(row.get("owner") or None))]
    seen, out = activity.look() if rows else None, []
    for row in rows:
        ident, program = str(row["id"]), str(row.get("program") or "")
        cli, state = seen.clis.get(ident, ""), seen.terminals.get(ident, "")
        if not state or state == activity.WAITING and not cli:
            continue
        folder = str(row.get("cwd") or "")
        place, going = "ホーム" if folder == "~" else Path(folder).name, state == activity.WORKING
        out.append((_item(f"terminal:{ident}", "code" if cli else "terminal", f"{cli or ('スクリプト' if program in IDLE_COMMANDS else program)}（{place}）", "running" if going else "idle",
                          f"/terminal?session={ident}", started=row.get("created_at"), branch=look.git.of(folder),
                          progress=_progress(None, None, "上限が戻るのを待っています") if state == activity.LIMITED else None), None))
    return out


def _far(look: _Look) -> list[tuple[dict[str, Any], None]]:
    """ほかの機械の作業（覚えてある物だけ。聞きに行かない）。seen_at があれば、いまの様子ではなく、最後に見た様子。"""
    from app.addons import desk_seen

    return [({**_item(row["id"], row["kind"], row["title"], row["status"], row["to"], machine=row["machine"], started=row["started_at"], finished=row["finished_at"], branch=row["branch"], progress=row["progress"]),
              "seen_at": row["seen_at"]}, None) for row in (desk_seen.rows() if look.admin else [])]


SOURCES = (_jobs, _teams, _runs, _lent, _projects, _workflows, _terminals, _far)


def _order(row: dict[str, Any]) -> tuple[bool, int, float]:
    """並べる順。最後に見た様子は、いまの物の後ろ。"""
    return bool(row.get("seen_at")), ORDER[row["status"]], -(row["started_at"] or 0)


def collect(user_id: int, *, admin: bool) -> dict[str, Any]:
    look, found = _Look(user_id, admin), []
    for source in SOURCES:
        try:
            found += source(look)
        except Exception:  # noqa: BLE001 - 1 つの元が読めなくても、ほかの作業は見せる
            logger.warning("作業の一覧の元を読めません: %s", source.__name__, exc_info=True)
    going = [pair for pair in found if pair[0]["status"] not in OVER]
    ended = sorted((pair for pair in found if pair[0]["status"] in OVER), key=lambda pair: -(pair[0]["finished_at"] or 0))
    ended = [pair for pair in ended if look.now - (pair[0]["finished_at"] or 0) <= RECENT_S][:RECENT_MAX] if any(pair[0]["status"] != "idle" and not pair[0].get("seen_at") for pair in going) else ended[:DAY_MAX]
    going.sort(key=lambda pair: _order(pair[0]))
    rows = []
    for base, detail in [*going[:ITEMS_MAX], *ended]:
        try:
            rows.append(detail() if detail else base)
        except Exception:  # noqa: BLE001 - 形の壊れた記録 1 つで、全部を消さない。題は、秘密かどうかが分からないので出さない
            logger.warning("作業の中身を読めません: %s", base["id"], exc_info=True)
            rows.append({**base, "title": "作業", "progress": None})
    live = [row for row in rows if row["status"] not in OVER]
    live.sort(key=_order)           # 会話は、読んで初めて「待っている」と分かる
    counted = [row["status"] for row in (*live, *(pair[0] for pair in going[ITEMS_MAX:])) if not row.get("seen_at")]
    talking = {row["to"] for row in live if row["kind"] in ("chat", "code")}
    return {"items": [*live, *(row for row in rows if row["status"] in OVER and row["to"] not in talking)],
            "running": counted.count("running"), "waiting": counted.count("waiting") + counted.count("queued")}


# ---------------------------------------------------------------- ほかの機械へ渡す一覧（addons/desk.py の /work。受け取るのは addons/desk_seen.py）
WORDS = {"chat": "会話", "code": "コードの作業", "command": "実行", "terminal": "端末", "tool": "作業"}
JOB_WORDS = {"opencode.": WORDS["code"], "files.": "ファイルの作業", "work.run": "コマンドの実行"}
NAMES_KEEP_S, NAMES_MAX = 3600.0, 500
_names: dict[tuple[str, ...], tuple[float, bool]] = {}


def _sayable(*names: str) -> bool:
    """フォルダーと枝の名前に、秘密らしい値・守る資料が入っていないか（掲示板へ書く時と同じ確かめ。確かめられなければ、入っているとみなす）。"""
    from app.board import guard

    at, fine = _names.get(names, (-NAMES_KEEP_S, False))
    if time.monotonic() - at < NAMES_KEEP_S:
        return fine
    try:
        guard.check_secret(list(names))
        guard.check_content_sync(list(names))
        fine = True
    except guard.Refused:
        fine = False
    if len(_names) >= NAMES_MAX:
        _names.clear()
    _names[names] = time.monotonic(), fine
    return fine


def brief(user_id: int, *, admin: bool, terminals: bool, shown: Callable[[dict[str, Any]], bool]) -> dict[str, Any]:
    """この機械の作業の、名前と様子だけ。会話の題・Job の題・進みの文・聞かれている事は渡さない。terminals は、端末の行も返すか（相手に shell の許可がある時だけ）。shown は、見せてよい仕事か。
    cut は、動いている行を全部は返せなかった時（無い行が終わったとは限らない）。チームとワークフローは、守る資料を扱うことがあるので渡さない。"""
    look, out = _Look(user_id, admin), []

    def add(row: dict[str, Any], title: str, ref: str = "", plain: str = "") -> None:
        branch = row["branch"] and {"repo": str(row["branch"].get("repo") or ""), "name": str(row["branch"]["name"])}
        if not _sayable(title, *(branch or {}).values()):
            title, branch = plain or WORDS[row["kind"]], None
            ref = "" if row["id"].startswith("project:") else ref                 # プロジェクトは、開く所にも名前が入る
        out.append({**{name: row[name] for name in ("id", "kind", "status", "started_at", "finished_at")}, "title": title, "ref": ref, "branch": branch, "limited": False})

    for job in _shown_jobs(look):
        if job.status not in ("queued", "running") and look.now - float(job.finished_at or 0) > RECENT_S or not shown({"id": job.id, "kind": job.kind}):
            continue
        row = _job_item(look, job)
        if job.kind == "chat.completion":
            row = _chat(look, job, row)
            add(row, WORDS[row["kind"]], row["to"].partition("?conversation=")[2])
        else:
            add(row, next(word for head, word in JOB_WORDS.items() if job.kind.startswith(head)))
    for row, _detail in _projects(look):
        project, _, run = row["to"].removeprefix("/project-lab?project=").rpartition("&run=")
        add(row, f"{project} の実行", f"{project}/{run}")
    for row, _detail in _terminals(look) if terminals else ():
        add(row, row["title"], row["id"].removeprefix("terminal:"), "AI の CLI" if row["kind"] == "code" else "")
        out[-1]["limited"] = row["progress"] is not None
    live = sorted((row for row in out if row["status"] not in OVER), key=_order)
    over = sorted((row for row in out if row["status"] in OVER), key=lambda row: -(row["finished_at"] or 0))
    most = ITEMS_MAX - RECENT_MAX
    return {"boot": int(psutil.boot_time()), "rows": [*live[:most], *over[:RECENT_MAX]], "cut": len(live) > most, "terminals": terminals}
