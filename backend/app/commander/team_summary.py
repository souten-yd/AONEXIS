"""Nexarch の管制室: チーム 1 つを「一覧の 1 行」にまとめる（状態・要対応・進み・担い手の数・使用量）。

管制室（全チームの一覧）は 15 秒ごとに取り直すので、全文（報告・実行の記録・MCP の履歴。240KB 超）は返さず、
1 行に要る物だけを返す。ここは保存された形（teams.json の 1 チーム）だけを読み、tmux も外部も見ない
（ナビの印・ホームの要対応からも呼ぶので軽くしておく）。画面の同じ判定（`TeamMission.missionProgress`・
`TeamPlanFlow.flowState`）と揃えてある。

状態（state）は 4 つ:
- attention: 人を待っている（質問・チームリーダーが止まった・仕事が止まった・取り込み待ち・下書きの確認待ち）
- running:   動いている（チームリーダーか担い手が実行中）
- done:      終わった（結果がある・利用者が止めた）
- idle:      まだ何も頼んでいない・手で動かす板だけのチーム
"""
from __future__ import annotations

TEXT_MAX = 400
OPTIONS_MAX = 6
_LEADER_STOPPED = ("failed", "blocked")   # 利用者が止めた（stopped）は「終わった」へ。要対応にはしない


def _short(value: object, limit: int = TEXT_MAX) -> str:
    text = " ".join(str(value or "").split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _live_tasks(team: dict) -> list[dict]:
    return [t for t in team.get("tasks") or [] if isinstance(t, dict) and t.get("status") != "dropped"]


def _running(task: dict) -> bool:
    run = task.get("run")
    return task.get("status") == "doing" or (isinstance(run, dict) and run.get("status") == "running")


def progress(team: dict) -> dict:
    """済み／全体。計画があれば計画の項目、無ければ仕事の数（取り下げは数えない）。"""
    tasks = {t.get("id"): t for t in team.get("tasks") or [] if isinstance(t, dict)}
    plan = team.get("plan") if isinstance(team.get("plan"), dict) else {}
    items = [i for i in plan.get("items") or [] if isinstance(i, dict) and not i.get("removed")]
    if items:
        done = total = 0
        for item in items:
            task = tasks.get(item.get("task_id")) if item.get("task_id") is not None else None
            if task is not None and task.get("status") == "dropped":
                continue
            total += 1
            if (task is not None and task.get("status") == "done") or (
                    (task is None or task.get("status") not in ("blocked", "doing", "review", "todo", "rejected"))
                    and item.get("status") in ("done", "integrated")):
                done += 1
        return {"done": done, "total": total}
    live = _live_tasks(team)
    return {"done": sum(1 for t in live if t.get("status") == "done"), "total": len(live)}


def phase(team: dict) -> str:
    """いまの段: plan（調べて計画中）・explore・implement・review。動いていなければ空。"""
    run = team.get("leader_run") if isinstance(team.get("leader_run"), dict) else {}
    doing = [t for t in _live_tasks(team) if _running(t)]
    if doing:
        tiers = {str(t.get("tier") or "implement") for t in doing}
        for tier, name in (("review", "review"), ("implement", "implement"), ("hard", "implement"), ("explore", "explore")):
            if tier in tiers:
                return name
    if run.get("status") == "running":
        return "implement" if team.get("plan") else "plan"
    return ""


def attention(team: dict) -> list[dict]:
    """人を待っている物（重い順）。管制室の要対応の行・ナビの印・ホームの要対応が同じ一覧を使う。"""
    out: list[dict] = []
    for q in team.get("questions") or []:
        if isinstance(q, dict) and q.get("answer") is None:
            out.append({"kind": "question", "id": str(q.get("id") or ""), "text": _short(q.get("question")),
                        "options": [_short(o, 80) for o in (q.get("options") or [])[:OPTIONS_MAX] if isinstance(o, str)],
                        "at": float(q.get("asked_at") or 0)})
    run = team.get("leader_run") if isinstance(team.get("leader_run"), dict) else {}
    if run.get("status") in _LEADER_STOPPED:
        out.append({"kind": "stopped", "status": run.get("status"), "text": _short(run.get("reason"), 200)})
    for task in _live_tasks(team):
        if task.get("status") == "blocked" or task.get("blocked_reason") == "no_handoff":
            out.append({"kind": "stuck", "task": task.get("id"), "text": _short(task.get("title"), 120),
                        "reason": "no_handoff" if task.get("blocked_reason") == "no_handoff" else "blocked"})
    if team.get("draft"):
        origin = team.get("origin") if isinstance(team.get("origin"), dict) else {}
        out.append({"kind": "draft", "conversation_id": str(origin.get("conversation_id") or "")})
    result = team.get("result") if isinstance(team.get("result"), dict) else None
    if result and result.get("can_land") and not result.get("landed"):
        changes = result.get("changes") if isinstance(result.get("changes"), dict) else {}
        checks = result.get("checks") if isinstance(result.get("checks"), dict) else team.get("last_team_checks")
        out.append({"kind": "land", "text": _short(result.get("summary"), 200), "changes": int(changes.get("count") or 0),
                    "checks": (checks or {}).get("status") if isinstance(checks, dict) else None})
    return out


def state(team: dict, waiting: list[dict] | None = None) -> str:
    waiting = attention(team) if waiting is None else waiting
    if waiting:
        return "attention"
    run = team.get("leader_run") if isinstance(team.get("leader_run"), dict) else {}
    if run.get("status") == "running" or any(_running(t) for t in _live_tasks(team)):
        return "running"
    if team.get("result") or run.get("status") in ("done", "stopped"):
        return "done"
    live = _live_tasks(team)
    if live and all(t.get("status") == "done" for t in live):
        return "done"
    return "idle"


_ACTIVITY_KINDS = ("progress", "integrate", "delegate", "checks", "resume", "decision", "ask", "answer", "note")


def latest_activity(team: dict) -> str:
    """一番新しい動きの 1 行（進行の行だけ。担い手の報告・引き継ぎは入れない）。会話のカードの 2 行目に出す。"""
    for row in reversed(team.get("timeline") or []):
        if isinstance(row, dict) and row.get("kind") in _ACTIVITY_KINDS and row.get("text"):
            return _short(row["text"], 120)
    return ""


def conversation_id(team: dict) -> str:
    origin = team.get("origin") if isinstance(team.get("origin"), dict) else {}
    return str(origin.get("conversation_id") or "")


def summarize(team: dict, usage: dict | None = None) -> dict:
    """一覧の 1 行。usage は `leader_mcp.usage_total(team)`（呼び出し側が持っていれば渡す）。
    会話のカード（ConversationTeams）も同じ要約を読む: conversation_id・last（最新の動き 1 行）・summary（結果の要約）・
    can_land・draft（下書きの本文。下書きのときだけ）・tasks の止まった理由は一覧側が持つ。"""
    waiting = attention(team)
    run = team.get("leader_run") if isinstance(team.get("leader_run"), dict) else {}
    result = team.get("result") if isinstance(team.get("result"), dict) else {}
    draft = team.get("draft") if isinstance(team.get("draft"), dict) else None
    requests = [r for r in team.get("requests") or [] if isinstance(r, dict)]
    usage = usage or {}
    return {
        "state": state(team, waiting), "attention": waiting, "phase": phase(team), "progress": progress(team),
        "active": sum(1 for t in _live_tasks(team) if _running(t)),
        "leader_status": str(run.get("status") or ""),
        "outcome": str(result.get("outcome") or ""), "landed": bool(result.get("landed")),
        "request": _short(requests[-1].get("text") if requests else run.get("goal"), 160),
        "started_at": float(run.get("started_at") or 0), "finished_at": float(result.get("finished_at") or 0),
        "tokens": int(usage.get("input_tokens") or 0) + int(usage.get("output_tokens") or 0),
        "cost_usd": float(usage.get("cost_usd") or 0),
        "conversation_id": conversation_id(team), "last": latest_activity(team),
        "summary": _short(result.get("summary"), 400), "can_land": bool(result.get("can_land")),
        "draft": str(draft.get("text") or "")[:20000] if draft else "", "draft_error": str(draft.get("error") or "") if draft else "",
        "draft_machine": str(draft.get("machine") or "") if draft else "", "local_only": bool(team.get("local_only")),
    }


def waiting_count(teams: list[dict]) -> dict:
    """ナビの印: 人を待っているチームの数と、その内訳（チームごとに一番重い 1 件）。"""
    rows = []
    for team in teams:
        waiting = attention(team)
        if waiting:
            rows.append({"team_id": team.get("id"), "name": team.get("name"), "kind": waiting[0]["kind"], "count": len(waiting),
                         "conversation_id": conversation_id(team)})
    return {"teams": len(rows), "items": rows}


_NOTICE = {
    "question": ("attention", "チームリーダーが質問で待っています"),
    "stopped": ("warning", "チームリーダーが止まりました"),
    "stuck": ("warning", "仕事が止まっています"),
    "land": ("info", "完了しました（取り込み待ち）"),
}


def notices(teams: list[dict]) -> list[dict]:
    """ホームの要対応へ出す行（チームごとに一番重い 1 件。下書きは会話の画面が出すので入れない）。
    片付けば（答えた・再開した・取り込んだ）元の状態が変わって消える。鍵には種類を含め、別の件はまた出る。"""
    out: list[dict] = []
    for team in teams:
        for item in attention(team):
            if item["kind"] not in _NOTICE:
                continue
            level, title = _NOTICE[item["kind"]]
            ident = item.get("id") or item.get("task") or ""
            out.append({"key": f"nexarch:{team.get('id')}:{item['kind']}:{ident}"[:80], "level": level, "owner": team.get("owner_user_id"),
                        "title": title, "message": _short(f"{team.get('name')}: {item.get('text') or ''}".rstrip(": "), 120),
                        "to": f"/commander?view=team&team={team.get('id')}",
                        "at": float(item.get("at") or team.get("updated_at") or team.get("created_at") or 0)})
            break
    return out


# 会話に出す知らせは、人を待つ 5 種（attention）と完了だけ。進行の行・担い手の報告・引き継ぎは会話へ流さない
KIND_LABEL = {"question": "質問", "stopped": "リーダー停止", "stuck": "仕事の停止", "draft": "下書きの確認待ち", "land": "取り込み待ち"}


def conversation_brief(teams: list[dict], conversation: str) -> str:
    """その会話から頼んだチームの「いま待っている件数と種類」を短い文にする（会話の LLM へ回ごとに差す）。
    待っているものが無ければ空（LLM へ余計な文を足さない）。チーム 5 つまで。"""
    if not conversation:
        return ""
    lines: list[str] = []
    for team in teams:
        if conversation_id(team) != conversation:
            continue
        waiting = attention(team)
        if not waiting:
            continue
        counts: dict[str, int] = {}
        for item in waiting:
            counts[item["kind"]] = counts.get(item["kind"], 0) + 1
        kinds = "・".join(f"{KIND_LABEL.get(k, k)} {n}" for k, n in counts.items())
        lines.append(f"- 「{_short(team.get('name'), 40)}」（{team.get('id')}）: {kinds}")
        for item in waiting:
            if item["kind"] == "question":
                lines.append(f"  - 質問 {item['id']}: {_short(item['text'], 80)}")
    if not lines:
        return ""
    return ("## この会話のチームが利用者の判断を待っています\n" + "\n".join(lines[:12])
            + "\n利用者が話題にしたら nexarch_team_status で詳しく見て案内する（答えは利用者が言ったときだけ送る）。")
