"""ほかの機械で動くチームの「写し」（docs/remote-teams.md の「写す欄」）。

貸す側は `view()` で、見せてよい欄だけを取り出して渡す。貸す側の道（作業場所・データ・HOME）と CLI のアカウントの名前は、
どの欄の文に入っていても伏せる（アカウントは決まった別名にし、選び直しで返ってきたら `reveal()` で元の名前へ戻す）。
借りる側は `adopt()` で、自分の板の 1 チームへ重ねる。画面・要約・会話の道具は、手元のチームと同じ記録を同じ部品で読む。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sys
from pathlib import Path

from app.commander import accounts, team_defaults, teams

LISTS = ("tasks", "timeline", "questions", "requests", "roles", "members", "leader_runs")
DICTS = ("leader_run", "plan", "result", "leader", "limits", "last_team_checks")
# 利用者が画面・会話から変える設定。通知は借りる側の利用者の物なので写さない
SETTINGS = ("brief", "reset_before_dispatch", "auto_run", "opencode_egress", "data_class", *(k for k in team_defaults.KEYS if k != "notify"))
# そのうち、借りる側が決められる物。守り（local_only・箱の関所・区分）は頼むときに決まり、後から弱められない
REQUESTED = tuple(k for k in SETTINGS if k not in ("local_only", "opencode_egress", "data_class", "git_init"))
_LEADER_RUN = ("status", "n", "started_at", "ended_at", "endpoint", "tasks", "reason", "dropped", "goal", "resumes", "finish", "model_label", "notice")
_LEADER_RUNS = ("status", "started_at", "ended_at", "endpoint", "model_label", "seconds", "usage", "reason")
_RESULT = ("summary", "outcome", "finished_at", "checks", "changes", "changes_error", "remaining", "usage", "can_land", "cleared_notes")
_MEMBER = ("id", "kind", "cli", "account", "label", "role", "model", "effort", "auto", "role_id", "swarm", "runpod")
_RUN = ("run_id", "status", "member", "cli", "model_label", "started_at", "ended_at", "last_output_at", "last_line", "progress", "usage", "tail",
        "exit_code", "reset_at", "failed_ops", "failed_note", "reason")
_RUNS = ("n", "kind", "member", "cli", "account", "label", "model_label", "started_at", "ended_at", "seconds", "result", "usage", "reason")
_TASK = ("id", "title", "goal", "acceptance", "files", "checks", "checks_result", "attempts", "assignee", "status", "report", "created_at", "updated_at",
         "history", "stalled_at", "limited_at", "wait_until", "role", "blocked_reason", "leader_managed", "tier", "item_id", "branch", "parent_id",
         "depends_on", "split", "integration", "fanout", "fanout_of", "fanout_index", "fanout_selected", "fanout_redirect", "fanout_state",
         "dropped_reason", "handoff_from", "handed_off_to")
_ALIAS = re.compile(r"acct-[0-9a-f]{8}")


def _alias(name: str) -> str:
    return "acct-" + hashlib.sha256(name.encode()).hexdigest()[:8]


def _names() -> dict[str, str]:
    """別名 → この機械の CLI のアカウントの名前（既定の接続と、番号だけの OpenCode の接続は名前と数えない）。"""
    root = accounts.accounts_root()
    return {_alias(item.name): item.name for cli in ("claude", "codex") if (root / cli).is_dir() for item in (root / cli).iterdir()
            if item.is_dir() and accounts.ACCOUNT_NAME_RE.fullmatch(item.name) and item.name != accounts.DEFAULT_ACCOUNT}


def _walk(value: object, text) -> object:
    if isinstance(value, str):
        return text(value)
    if isinstance(value, dict):
        return {text(str(k)): _walk(v, text) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_walk(v, text) for v in value]
    return value


def _places() -> list[str]:
    """この機械の、借りる側に名前を見せない場所。"""
    from app import config

    conf = config.get_config()
    named = (config.data_dir(), Path.home(), config.codedev_dir(), config.REPO_ROOT, config.install_root(), sys.prefix, conf.git_apps_dir,
             *conf.files.allowed_roots, *conf.files.mount_roots)
    places = [os.path.abspath(os.path.expanduser(str(place))) for place in named if place]
    return [place for place in places if place not in ("/", "/usr", "/tmp", "/etc", "/opt", "/var", "/private")]       # どの機械にもある名前


def hide(value: object, team: dict) -> object:
    """貸す側の道とアカウントの名前を伏せる。"""

    def forms(*raw: str) -> str:
        return "|".join(re.escape(p) for p in sorted({f for path in raw if path for f in (path, os.path.realpath(path))}, key=len, reverse=True)) or r"(?!)"

    # 作業場所と保管は、その中の道を残す（どのファイルの話か分かるように）。ほかの場所は、途中で切れた道も含めて丸ごと伏せる
    paths = re.compile(rf"(?P<out>{forms(str(teams.outputs_dir(str(team['id']))))})|(?P<work>{forms(str(team.get('workdir') or ''))})(?![\w.-])"
                       rf"|(?:{forms(*_places())})(?![\w.-])[^\s\"'`、。）)」]*")
    known = {name: alias for alias, name in _names().items()}
    names = re.compile(r"(?<=[（(:・])(?:" + "|".join(map(re.escape, known)) + r")(?=[）):・])") if known else None

    def text(raw: str) -> str:
        if raw in known:                                     # 欄の値そのもの（endpoint の account）
            return known[raw]
        out = paths.sub(lambda m: "（保管）" if m["out"] else "（作業場所）" if m["work"] else "（貸す側の場所）", raw)
        return names.sub(lambda m: known[m.group()], out) if names else out

    return _walk(value, text)


def reveal(value: object) -> object:
    """借りる側が選び直した担い手の別名を、この機械のアカウントの名前へ戻す。"""
    known = _names()
    return _walk(value, lambda raw: _ALIAS.sub(lambda m: known.get(m.group(), m.group()), raw))


def _pick(value: object, keys: tuple[str, ...]) -> dict:
    return {k: value[k] for k in keys if k in value} if isinstance(value, dict) else {}


def _task(team: dict, task: dict) -> dict:
    view = teams._task_view(team, task)  # noqa: SLF001 - 実行中の最後の行を重ねる（画面の一覧と同じ）
    out = _pick(view, _TASK)
    if isinstance(view.get("run"), dict):
        out["run"] = _pick(view["run"], _RUN)
    if view.get("runs"):
        out["runs"] = [_pick(run, _RUNS) for run in view["runs"]]
    return out


def view(team: dict) -> dict:
    """貸す側: 借りる側へ見せる欄だけの写し（伏せ終わった形）。"""
    from app.commander import team_roles

    out: dict = {"name": team.get("name") or "", **_pick(team, SETTINGS), **_pick(team, tuple(k for k in (*LISTS, *DICTS) if k in team))}
    out["tasks"] = [_task(team, task) for task in team.get("tasks") or []]
    out["members"] = [_pick(m, _MEMBER) for m in team.get("members") or [] if teams.is_headless(m)]
    for key, keys in (("leader_run", _LEADER_RUN), ("result", _RESULT)):
        if isinstance(team.get(key), dict):
            out[key] = _pick(team[key], keys)
    out["leader_runs"] = [_pick(run, _LEADER_RUNS) for run in team.get("leader_runs") or []]
    out["leader_effective"], out["leader_notice"] = team_roles.leader_endpoint(team), team_roles.leader_resolution(team)[1]
    return hide(json.loads(json.dumps(out, ensure_ascii=False)), team)  # type: ignore[return-value]


def revision(state: dict) -> str:
    return hashlib.sha256(json.dumps(state, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:24]


def _sound(key: str, value: object) -> bool:
    """手元の画面と要約が読める形か（相手の版が違っても、手元の一覧を壊さない）。"""
    if key == "tasks":
        return isinstance(value, list) and all(isinstance(t, dict) and isinstance(t.get("id"), int) and isinstance(t.get("status"), str) for t in value)
    if key == "questions":
        return isinstance(value, list) and all(isinstance(q, dict) and isinstance(q.get("id"), str) and isinstance(q.get("question"), str) for q in value)
    if key == "members":
        return isinstance(value, list) and all(isinstance(m, dict) and isinstance(m.get("id"), str) and m.get("kind") == "headless" for m in value)
    if key == "timeline":
        return isinstance(value, list) and all(isinstance(r, dict) and isinstance(r.get("text"), str) for r in value)
    if key in LISTS:
        return isinstance(value, list) and all(isinstance(r, dict) for r in value)
    return isinstance(value, dict) or (key == "leader" and value is None)


def adopt(team: dict, state: dict, *, theirs: str) -> None:
    """借りる側: 受け取った写しを自分の記録へ重ねる。相手のチームの番号（ブランチの名前など）は自分の番号へ読み替える。

    取り込めるか（can_land）と、取り込んだ印（landed）は手元の git が決めるので、ここでは手元の値を残す。"""
    shown = _walk(state, lambda raw: raw.replace(theirs, str(team["id"])) if theirs else raw)
    before = team.get("result") if isinstance(team.get("result"), dict) else {}
    for key in (*LISTS, *DICTS):
        if key in shown and _sound(key, shown[key]):
            team[key] = shown[key]
        elif key in ("result", "plan", "last_team_checks", "leader") and key not in shown:
            team.pop(key, None)                                # 追加の依頼で前の結果が消えたら、手元でも消える
    for key in SETTINGS:
        if key in shown and not isinstance(shown[key], (dict, list)):
            team[key] = bool(shown[key] or team.get(key)) if key == "local_only" else shown[key]
    if isinstance(shown.get("name"), str) and shown["name"]:
        team["name"] = shown["name"][:teams.NAME_MAX]
    remote = team.setdefault("remote", {})
    if isinstance(shown.get("leader_effective"), dict):
        remote["leader_effective"], remote["leader_notice"] = shown["leader_effective"], str(shown.get("leader_notice") or "")
    if isinstance(team.get("result"), dict):
        git, result = team.get("git") or {}, team["result"]
        result["landable"] = bool(result.pop("can_land", False)) and bool(git.get("origin_was_git"))
        same = before.get("finished_at") == result.get("finished_at")
        result.update({"can_land": bool(same and before.get("can_land")), "landed": bool(same and before.get("landed")),
                       "team_branch": git.get("team_branch") or "", "base_branch": git.get("base_branch") or ""})
