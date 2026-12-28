"""Nexarch の全体の既定（チームの設定の既定）と、チームごとの上書き（案 E の段 3）。

それまでは、新しいチームのたびにコードの既定で始まり、変えたければチームごとに 1 つずつ変えていた（全体の既定を
持つのはチームリーダー・役割・保存先だけ）。ここで、設定を「全体の既定」と「このチームだけ」に分ける。

**保存の形（前の版でも読める・戻しても壊れない）**:
- チームの各項目（autonomy・local_only など）には、これまでどおり**実際に効く値**を書いておく。動かす側のコードは
  今までと同じ項目を読むだけで、既定を引きに行かない。前の版に戻しても、その値でそのまま動く。
- 足すのは 2 つだけ: チームの `overrides`（このチームだけ変えた項目の名前の一覧）と、全体の設定の `team_defaults`
  （既定の値）。前の版はどちらも読まない（知らない鍵として保存の往復で残るだけ）。
- `overrides` が無いチーム（この段より前に作ったチーム）は、組み込みの既定と違う値の項目を「このチームだけ」とみなす
  （利用者が手で変えた値を、既定の変更で上書きしない）。最初に値を書き換えるときに `overrides` を保存する。

**届き方（2026-12-04 利用者の判断「項目で分ける」）**:
- LIVE（進め方・通知）: 既定を変えたら、上書きしていない全チームへすぐ書く。動いているチームにも届く。
- ON_ASK（守り・担い手・上限と並列）: 既定を変えても、動いているチームは変えない。上書きしていないチームへは、
  **次に頼むとき**（頼み足し・下書きの開始・アシスタントからの追加の依頼）に書く。再開は「次に頼む」に数えない。
  新しいチームは作るときに既定を写す。
- チームリーダーは今までどおり（チームに任命が無ければ、走り出すときの既定を使う）。役割は、全体の既定の役割が
  設定されていて、チームが役割を上書きしていないときだけ、次に頼むときに既定へそろえる（同じ名前の役割は id を引き継ぐ）。
"""
from __future__ import annotations

import logging

from app.commander import settings as commander_settings
from app.commander import teams

logger = logging.getLogger("control_deck.commander.team_defaults")

# 組み込みの既定（この段より前の create_team の値と同じ）
BUILTIN: dict[str, object] = {
    "autonomy": "high", "web_research": True, "auto_resume": True, "notify": True,
    "local_only": False, "git_init": True,
    "on_limit": "handoff", "max_parallel": 3, "local_parallel": 1,
    "swarm": False, "swarm_max": 6, "swarm_day_tokens": 3_000_000, "swarm_task_tokens": 600_000,
}
LIVE = ("autonomy", "web_research", "auto_resume", "notify")
ON_ASK = ("local_only", "git_init", "on_limit", "max_parallel", "local_parallel",
          "swarm", "swarm_max", "swarm_day_tokens", "swarm_task_tokens")
KEYS = LIVE + ON_ASK
ROLES = "roles"   # 上書きの印だけ（値は settings.default_roles）


def _clean(values: object) -> dict:
    """既定の値の検証。チームの設定と同じ決まり（`teams.apply_fields`）を、空のチームに当てて確かめる。"""
    if not isinstance(values, dict):
        raise teams.TeamError("既定は項目と値の組で指定してください")
    unknown = sorted(set(values) - set(KEYS))
    if unknown:
        raise teams.TeamError(f"既定にできない項目です: {', '.join(unknown)}")
    scratch = dict(BUILTIN)
    teams.apply_fields(scratch, {k: v for k, v in values.items() if v is not None})
    return {k: scratch[k] for k in values if values[k] is not None}


def defaults() -> dict:
    """いまの全体の既定（組み込みに、保存された値を重ねる。壊れた値は組み込みへ戻す）。"""
    out = dict(BUILTIN)
    saved = commander_settings.team_default_values()
    for key in KEYS:
        if key in saved:
            try:
                out.update(_clean({key: saved[key]}))
            except teams.TeamError:
                logger.warning("全体の既定 %s が正しくないので組み込みの値を使います", key)
    return out


def overrides_of(team: dict) -> list[str]:
    """このチームだけ変えた項目。`overrides` が無い（前からある）チームは、組み込みの既定と違う値の項目。"""
    saved = team.get("overrides")
    if isinstance(saved, list):
        return [k for k in saved if k in KEYS or k == ROLES]
    return [k for k in KEYS if k in team and team[k] != BUILTIN[k]]


def _own(team: dict) -> list[str]:
    """値を書き換える前に、上書きの一覧をチームへ保存しておく（前からあるチームの手で変えた値を守る）。"""
    team["overrides"] = overrides_of(team)
    return team["overrides"]


def mark(team: dict, keys: list[str] | tuple[str, ...]) -> None:
    """利用者がこのチームだけ変えた（`teams.update_team`・通知・役割の保存から呼ぶ）。"""
    own = _own(team)
    for key in keys:
        if (key in KEYS or key == ROLES) and key not in own:
            own.append(key)


def _roles_plain(roles: object) -> list[dict]:
    return [{k: v for k, v in r.items() if k not in ("id", "last_index")} for r in roles or [] if isinstance(r, dict)]


def _follow_roles(team: dict) -> bool:
    """既定の役割へそろえる（全体の既定の役割が設定されていて、違うときだけ）。同じ名前の役割は id を引き継ぐ。"""
    from app.commander import team_roles

    source = commander_settings.default_roles()
    if not source:
        return False
    ids = {r.get("name"): r.get("id") for r in team.get("roles", []) if isinstance(r, dict)}
    try:
        cleaned = team_roles.clean_roles([{**r, "id": ids.get(r.get("name")), "last_index": 0} for r in source],
                                         previous=team.get("roles", []))
    except teams.TeamError:
        logger.warning("既定の役割が正しくないので、チーム %s の役割は変えません", team.get("id"))
        return False
    if _roles_plain(cleaned) == _roles_plain(team.get("roles")):
        return False
    kept = {r["id"] for r in cleaned}
    for task in team.get("tasks", []):
        if task.get("role") and task["role"] not in kept:
            task["role"] = ""
    team["roles"] = cleaned
    return True


def follow(team: dict, keys: tuple[str, ...], values: dict | None = None, *, roles: bool = False) -> list[str]:
    """上書きしていない項目を既定の値にする。変えた項目の名前を返す。"""
    values = defaults() if values is None else values
    own = _own(team)
    changed = [k for k in keys if k not in own and team.get(k) != values[k]]
    for key in changed:
        team[key] = values[key]
    if roles and ROLES not in own and _follow_roles(team):
        changed.append(ROLES)
    return changed


def reset(team: dict, keys: list[str]) -> None:
    """「既定へ戻す」: このチームだけの値をやめ、いまの既定の値にする（利用者がこのチームで押した操作なので、すぐ効かせる）。"""
    bad = sorted(set(keys) - set(KEYS) - {ROLES})
    if bad:
        raise teams.TeamError(f"既定へ戻せない項目です: {', '.join(bad)}")
    team["overrides"] = [k for k in _own(team) if k not in keys]
    follow(team, tuple(k for k in keys if k in KEYS), roles=ROLES in keys)


def new_team_values() -> dict:
    """新しいチームに写す値（作るときが「次に頼むとき」）。"""
    return {**defaults(), "overrides": []}


def apply_on_ask(team_id: str) -> list[str]:
    """次に頼むとき: 守り・担い手・上限と並列を、上書きしていなければ既定にそろえる。走っている間は変えない。"""
    with teams._lock:  # noqa: SLF001
        rows = teams._load()  # noqa: SLF001
        team = teams._find_team(rows, team_id)  # noqa: SLF001
        if teams.is_remote(team) or (team.get("leader_run") or {}).get("status") == "running":
            return []
        had = isinstance(team.get("overrides"), list)
        changed = follow(team, ON_ASK, roles=True)
        if changed or not had:
            teams._save(rows)  # noqa: SLF001
    return changed


def set_defaults(values: object) -> dict:
    """全体の既定を変える（送った項目だけ）。進め方・通知は、上書きしていない全チームへすぐ届ける。"""
    cleaned = _clean(values)
    commander_settings.set_team_default_values(cleaned)
    live = tuple(k for k in cleaned if k in LIVE)
    reached = 0
    if live:
        now = defaults()
        with teams._lock:  # noqa: SLF001
            rows = teams._load()  # noqa: SLF001
            for team in teams.here(rows):
                if follow(team, live, now):
                    reached += 1
            if reached:
                teams._save(rows)  # noqa: SLF001
    return {"values": defaults(), "reached": reached}


def view() -> dict:
    """画面へ渡す形: 既定の値・組み込みの値・届き方。"""
    return {"values": defaults(), "builtin": dict(BUILTIN), "live": list(LIVE), "on_ask": list(ON_ASK)}
