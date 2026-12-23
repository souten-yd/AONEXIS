"""Nexarch の AI チームのスウォーム（担い手の自動の増減・仕事の分割・fanout・受け渡し・守り）。コード・LLM なし。

利用者（2026-12-03）「swarm 機能をつけて。今は推論 PC しか使っていないが、今後は司令塔を分離し、Mac mini M5 とゲーム用の PC を増強する。
チャットは Mac で処理し、実質 2 台の API サーバとなる」。チームの設定 swarm（既定は切）を入れたときだけ働く。切なら今までと同じ。

1. 担い手の増減: 雛形は今の役割（role。primary・secondary の chain = CLI・モデル・アカウントの候補）。待ちの仕事が増えれば、配り手が
   役割の chain の「空いている枠のある」担い手を起こし（team_roles.pick_for_task）、空けば reap が畳む。上限は swarm_max（既定 6）・
   ローカル LLM はノードの空き枠（models_mgmt/capacity.py の node_slots・free_by_node。今は推論 PC 1 台）・定額のアカウントは
   ACCOUNT_PARALLEL と回復待ち（5 時間の上限で止まったものは使わない）。閉じたチーム（local_only）は外のモデルを起こさない。
2. 分割（team_split_task）: 担い手が自分の仕事を子の仕事に分ける（親子・depends_on・担当ファイル）。配り手は依存の済んだ子だけを配り、
   子が全部済めば親を「統合」の仕事として元の担い手へ戻す（子のブランチを親の worktree へ取り込む）。深さ・数の上限つき。
3. fanout（best-of-N）: 仕事の fanout=N（1〜4）。N 人が別々の worktree で解き、試験（team_checks）とレビュー役の判定で 1 つを採り、
   残りは取り下げる（理由を記録。リーダーが元の run_id で待っていても採った仕事へ付け替わる）。
4. 受け渡し（team_handoff）: 調べる→実装→レビューのように次の役割へ成果と引き継ぎの本文を渡す。リーダーは時系列で知るだけ。
5. 守り: 1 日・1 仕事のトークンの上限（超えたら増やさない）・分割の深さと数・同じ仕事の分割の回数・受け渡しの回数と往復。
状態は teams.json の仕事・チームの欄に持つので、再起動のあとも続きから（resume と同じ）。
"""
from __future__ import annotations

import logging
import re
import time

from app.commander import teams
from app.models_mgmt import capacity

logger = logging.getLogger(__name__)

DEFAULT_MAX = 6
ACCOUNT_PARALLEL = 3          # 定額アカウント 1 つ（CLI・アカウント・モデルの組）で同時に走らせる数の上限
SPLIT_DEPTH_MAX = 2           # 分割の深さ（子の子まで）
SPLIT_CHILDREN_MAX = 8        # 1 回の分割で出せる子の数
SPLIT_REPEAT_MAX = 2          # 同じ仕事を分割できる回数
FAMILY_MAX = 24               # 1 つの元の仕事から増える仕事の合計
HANDOFF_MAX = 6               # 受け渡しの連なりの長さ
HANDOFF_ROLE_MAX = 2          # 連なりに同じ役割が入れる回数（往復の止め）
FANOUT_MAX = 4
DAY = 24 * 3600
VERDICT_RE = re.compile(r"採用\s*[:：]\s*#?(\d+)")
FINAL = ("done", "dropped")


class SwarmError(teams.TeamError):
    pass


def enabled(team: dict) -> bool:
    return bool(team.get("swarm"))


def swarm_max(team: dict) -> int:
    return max(1, min(teams.PARALLEL_MAX, int(team.get("swarm_max") or DEFAULT_MAX)))


# ---------------------------------------------------------------- トークンの見積り（守り）

def _tokens(usage: object) -> int:
    return int(usage.get("input_tokens") or 0) + int(usage.get("output_tokens") or 0) if isinstance(usage, dict) else 0


def day_tokens(team: dict, now: float | None = None) -> int:
    since = (now or time.time()) - DAY
    return sum(_tokens(r.get("usage")) for t in team.get("tasks", []) for r in t.get("runs") or []
               if float(r.get("started_at") or 0) >= since)


def _family(team: dict, task: dict) -> list[dict]:
    root = task.get("swarm_root") or task["id"]
    return [t for t in team.get("tasks", []) if t["id"] == root or t.get("swarm_root") == root]


def task_tokens(team: dict, task: dict) -> int:
    """その仕事（元の仕事から分かれた・受け渡した全部を含む）の実行で使ったトークン。"""
    return sum(_tokens(r.get("usage")) for t in _family(team, task) for r in t.get("runs") or [])


def day_over(team: dict, now: float | None = None) -> bool:
    return day_tokens(team, now) >= int(team.get("swarm_day_tokens") or 3_000_000)


def task_over(team: dict, task: dict) -> bool:
    return task_tokens(team, task) >= int(team.get("swarm_task_tokens") or 600_000)


def budget_block(team: dict, task: dict | None = None) -> str:
    """増やしてはいけない理由（空なら増やしてよい）。超えても今走っている 1 つは止めない（増やさないだけ）。"""
    if day_over(team):
        return f"チームの 1 日のトークンの上限（{int(team.get('swarm_day_tokens') or 3_000_000):,}）に達したので、増やしません"
    if task is not None and task_over(team, task):
        return f"この仕事のトークンの上限（{int(team.get('swarm_task_tokens') or 600_000):,}）に達したので、増やしません"
    return ""


# ---------------------------------------------------------------- 空き枠（ノードごと）

def _ep_member(ep: dict) -> dict:
    return {"kind": "headless", "cli": ep.get("cli"), "account": ep.get("account") or "default", "model": ep.get("model") or ""}


def _running_local() -> int:
    """全チームで走っているローカルの担い手の数。"""
    count = 0
    try:
        all_teams = teams._load()  # noqa: SLF001
    except Exception:  # noqa: BLE001
        return 0
    for each in all_teams:
        for t in each.get("tasks", []):
            if t.get("status") == "doing":
                m = teams.find_member(each, str(t.get("assignee") or ""))
                if m and teams.member_is_local(m):
                    count += 1
    return count


def nodes(extra: list[dict] | None = None) -> list[dict]:
    """ノードごとの枠（models_mgmt/capacity.py の free_by_node）。スウォームの仕事が使っている分を使用中に数える。"""
    return capacity.free_by_node(extra, in_use={capacity.LOCAL_NODE_ID: _running_local()})


def local_limit(node_list: list[dict] | None = None) -> int:
    """ローカルの担い手を同時に走らせてよい数（ノードの枠の合計。ほかの要求が使う分は引かれている）。"""
    ours = _running_local()
    total = 0
    for node in node_list if node_list is not None else nodes():
        if node["trust"] == "external" or not node["healthy"]:
            continue
        others = max(0, node["slots_busy"] - ours) if node["node_id"] == capacity.LOCAL_NODE_ID else node["slots_busy"]
        total += max(0, node["slots_total"] - others)
    return max(1, total)


def endpoint_room(team: dict, ep: dict, now: float, node_list: list[dict] | None = None) -> int:
    """その担い手（endpoint）をもう 1 つ起こせる枠。0 なら起こさない（次の候補へ）。"""
    from app.commander import team_roles

    problem = teams.endpoint_local_problem(ep)
    if team.get("local_only") and problem:
        return 0                                   # 閉じたチームは外のモデルを起こさない
    if team_roles.cooling_until(team, ep, now) is not None:
        return 0                                   # 5 時間の上限などで止まったものは使わない
    running = sum(1 for t in team.get("tasks", []) if t.get("status") == "doing"
                  and (m := teams.find_member(team, str(t.get("assignee") or ""))) and team_roles.member_endpoint(m)
                  and team_roles.endpoint_key(team_roles.member_endpoint(m)) == team_roles.endpoint_key(ep))
    if teams.member_is_local(_ep_member(ep)):
        return max(0, local_limit(node_list) - _running_local())
    return max(0, ACCOUNT_PARALLEL - running)


def parallel_cap(team: dict) -> int:
    return swarm_max(team) if enabled(team) else int(team.get("max_parallel") or 3)


def role_cap(team: dict, role: dict) -> int:
    return swarm_max(team) if enabled(team) else int(role.get("count") or 1)


def mark_spawned(team: dict, member: dict, now: float) -> None:
    """雛形（役割）から起きた担い手に印を付ける（画面の「スウォームで増えた」）。"""
    member["swarm"] = True
    member["spawned_at"] = now
    st = team.setdefault("swarm_state", {})
    st["spawned"] = int(st.get("spawned") or 0) + 1
    note(team, f"担い手を増やしました（{member.get('label') or member.get('role')}）", now)


def note(team: dict, text: str, now: float | None = None) -> None:
    st = team.setdefault("swarm_state", {})
    st["last"] = {"at": now or time.time(), "text": text[:200]}


def reap(team_id: str) -> int:
    """使われていない、スウォームで起きた担い手を畳む（待ちの仕事の役割には残す）。畳んだ数。"""
    with teams._lock:  # noqa: SLF001
        all_teams = teams._load()  # noqa: SLF001
        team = next((t for t in all_teams if t["id"] == team_id), None)
        if team is None or not enabled(team) and not any(m.get("swarm") for m in team.get("members", [])):
            return 0
        waiting_roles = {t.get("role") for t in team.get("tasks", []) if t.get("status") == "todo"}
        busy = {str(t.get("assignee") or "") for t in team.get("tasks", []) if t.get("status") in ("todo", "doing", "review")}
        keep, gone = [], []
        for m in team.get("members", []):
            idle = m.get("swarm") and teams.is_headless(m) and teams.member_key(m) not in busy
            (gone if idle and m.get("role_id") not in waiting_roles else keep).append(m)
        if not gone:
            return 0
        team["members"] = keep
        st = team.setdefault("swarm_state", {})
        st["reaped"] = int(st.get("reaped") or 0) + len(gone)
        note(team, f"空いた担い手を畳みました（{len(gone)} 人）")
        teams._save(all_teams)  # noqa: SLF001
        return len(gone)


# ---------------------------------------------------------------- 依存・親子

def _by_id(team: dict, tid: object) -> dict | None:
    task = next((t for t in team.get("tasks", []) if t.get("id") == tid), None)
    seen = 0
    while task is not None and task.get("fanout_redirect") and seen < 5:   # fanout で負けた仕事は採った仕事へ
        task = next((t for t in team.get("tasks", []) if t.get("id") == task["fanout_redirect"]), None)
        seen += 1
    return task


def settled(task: dict) -> bool:
    status = task.get("status")
    if status in FINAL:
        return True
    return status == "review" and (task.get("checks_result") or {}).get("status") not in ("running", "failed")


def dep_ids(task: dict) -> list[int]:
    ids = list(task.get("depends_on") or [])
    split = task.get("split")
    if isinstance(split, dict) and not split.get("integrated"):
        ids += [i for i in split.get("children", []) if i not in ids]
    return ids


def dep_block(team: dict, task: dict) -> str:
    """依存が済んでいないので配れない理由（空なら配ってよい）。"""
    for tid in dep_ids(task):
        dep = _by_id(team, tid)
        if dep is None or settled(dep):
            continue
        if dep.get("status") in ("blocked", "rejected"):
            return f"#{dep['id']} が止まっています（先に直す必要があります）"
        return f"#{dep['id']} の終わりを待っています"
    return ""


def needs_integration(task: dict) -> bool:
    split = task.get("split")
    return isinstance(split, dict) and not split.get("integrated") and bool(split.get("children"))


def park_for_children(team: dict, task: dict, report: dict) -> bool:
    """分割した親の実行が終わったとき: 報告は取り込まず、子の完了を待つ待ちへ戻す（team_runner の排他の中）。"""
    if not needs_integration(task):
        return False
    task["split_report"] = report
    task["status"] = "todo"
    teams._event(task, f"子の仕事 {', '.join('#' + str(i) for i in task['split']['children'])} の完了を待つ", "Nexarch")  # noqa: SLF001
    return True


def prepare_integration(team_id: str, task_id: int) -> bool:
    """子が全部済んだ親を「統合」の仕事として元の担い手へ戻す。子のブランチを親の worktree へ取り込み、本文を作る。"""
    from app.commander import team_git

    with teams._lock:  # noqa: SLF001
        team = teams._find_team(teams._load(), team_id)  # noqa: SLF001
        task = teams._find_task(team, task_id)  # noqa: SLF001
        if not needs_integration(task) or dep_block(team, task):
            return False
        kids = [c for c in (_by_id(team, i) for i in task["split"]["children"]) if c]
        parent_cwd, kid_info = str(task.get("cwd") or ""), [(k["id"], k["title"], k.get("branch") or "", str(k.get("cwd") or ""),
                                                             (k.get("report") or {}).get("summary") or "", k.get("status")) for k in kids]
    conflicts: list[str] = []
    failed: list[str] = []
    merged: list[int] = []
    if parent_cwd:
        for kid, _title, branch, kcwd, _summary, status in kid_info:
            if not branch or status == "dropped":
                continue
            try:
                team_git.commit_all(kcwd, f"Nexarch: #{kid} 途中")
                team_git.commit_all(parent_cwd, f"Nexarch: #{task_id} 途中")
                files = team_git.start_conflict_merge(parent_cwd, branch)
            except team_git.GitError as exc:
                failed.append(f"#{kid}（ブランチ {branch}）: {str(exc)[:200]}")
                continue
            merged.append(kid)
            conflicts += files
    text = (f"【統合】分けた子の仕事がすべて終わりました。ここからは親の仕事 #{task_id} の仕上げです。"
            + ("子のブランチは、この worktree へ取り込み済みです。" if merged else "") + "\n"
            + "\n".join(f"- #{i}「{t}」: {s or '（報告なし）'}" for i, t, _b, _c, s, _st in kid_info)
            + ("\n【競合】印を直して git add・コミットまで終えてください: " + ", ".join(dict.fromkeys(conflicts)) if conflicts else "")
            + ("\n【取り込めなかった子】git の理由を確かめてください: " + " / ".join(failed) if failed else "")
            + "\nつなぎ合わせて全体が動くことを確かめ、同じ 5 行で報告してください。")
    with teams._lock:  # noqa: SLF001
        all_teams = teams._load()  # noqa: SLF001
        team = teams._find_team(all_teams, team_id)  # noqa: SLF001
        task = teams._find_task(team, task_id)  # noqa: SLF001
        if not needs_integration(task):
            return False
        task["split"]["integrated"] = True
        task["resume_note"] = text[:teams.TEXT_MAX]
        task["integration"] = True
        for kid, *_ in kid_info:
            child = _by_id(team, kid)
            if child and child.get("status") == "review":
                child["status"] = "done"
                teams._event(child, f"親 #{task_id} へ統合", "Nexarch")  # noqa: SLF001
        if not teams.find_member(team, str(task.get("assignee") or "")):    # 担い手が畳まれていたら役割から選び直す
            task["assignee"] = ""
            if not task.get("role"):
                from app.commander import leader_mcp

                role = None
                task["assignee"] = teams.member_key(leader_mcp._leader_member(team, role, str(task.get("tier") or "implement")))  # noqa: SLF001
        teams._event(task, "子がそろったので統合の仕事として戻す", "Nexarch")  # noqa: SLF001
        teams._save(all_teams)  # noqa: SLF001
    return True


# ---------------------------------------------------------------- 分割（担い手の道具 team_split_task）

def _tier_of(task: dict) -> str:
    from app.commander import leader_mcp

    tier = str(task.get("tier") or "")
    return tier if tier in leader_mcp.TIERS else "implement"


def split_task(team_id: str, task_id: int, children: object, by: str = "担い手") -> dict:
    """自分の仕事を子の仕事に分けて板へ出す。children は {id, title, instructions, files, depends_on（先に書いた子の id）, tier} のリスト。"""
    from app.commander import leader_mcp

    if not isinstance(children, list) or not 1 <= len(children) <= SPLIT_CHILDREN_MAX:
        raise SwarmError(f"子の仕事は 1〜{SPLIT_CHILDREN_MAX} 個のリストで渡してください")
    with teams._lock:  # noqa: SLF001
        team = teams._find_team(teams._load(), team_id)  # noqa: SLF001
        parent = teams._find_task(team, task_id)  # noqa: SLF001
        if not enabled(team):
            raise SwarmError("このチームはスウォームが切です", 403)
        if parent.get("status") != "doing":
            raise SwarmError("走っている仕事だけ分けられます", 409)
        if int(parent.get("split_depth") or 0) + 1 > SPLIT_DEPTH_MAX:
            raise SwarmError(f"分割の深さの上限（{SPLIT_DEPTH_MAX}）です。これ以上は分けず、自分で仕上げてください", 409)
        if int((parent.get("split") or {}).get("count") or 0) >= SPLIT_REPEAT_MAX:
            raise SwarmError(f"同じ仕事の分割は {SPLIT_REPEAT_MAX} 回までです", 409)
        if len(_family(team, parent)) + len(children) > FAMILY_MAX:
            raise SwarmError(f"1 つの仕事から増やせる数（{FAMILY_MAX}）を超えます", 409)
        why = budget_block(team, parent)
        if why:
            raise SwarmError(why, 409)
        root = parent.get("swarm_root") or parent["id"]
        depth = int(parent.get("split_depth") or 0) + 1
        tier = _tier_of(parent)
    made: dict[str, int] = {}
    rows: list[dict] = []
    for item in children:
        if not isinstance(item, dict):
            raise SwarmError("子の仕事の形が正しくありません")
        key = str(item.get("id") or "").strip()
        title = " ".join(str(item.get("title") or "").split())[:teams.TITLE_MAX]
        text = str(item.get("instructions") or "").strip()
        if not key or key in made or not title or not text:
            raise SwarmError("子の仕事には、重ならない id・title・instructions が要ります")
        deps = item.get("depends_on") or []
        if not isinstance(deps, list) or any(d not in made for d in deps):
            raise SwarmError("depends_on は先に書いた子の id だけ指定できます（循環は作れません）")
        child_tier = str(item.get("tier") or tier)
        if child_tier not in leader_mcp.TIERS:
            raise SwarmError("tier は explore・implement・review・hard のどれかです")
        extra = {"parent_id": task_id, "depends_on": [made[d] for d in deps], "split_depth": depth, "swarm_root": root, "swarm_child": True}
        created = leader_mcp._make_task(team_id, item=None, title=title,  # noqa: SLF001
                                        instructions=text + f"\n（親の仕事 #{task_id} の一部です。担当のファイルの外は触らない）",
                                        tier=child_tier, files=teams.clean_files(item.get("files") or []), checks=[], extra=extra)
        made[key] = created["id"]
        rows.append({"id": key, "run_id": str(created["id"])})
    with teams._lock:  # noqa: SLF001
        all_teams = teams._load()  # noqa: SLF001
        team = teams._find_team(all_teams, team_id)  # noqa: SLF001
        parent = teams._find_task(team, task_id)  # noqa: SLF001
        split = parent.setdefault("split", {"children": [], "count": 0})
        split["children"] += list(made.values())
        split["count"] = int(split.get("count") or 0) + 1
        parent["swarm_root"] = root
        teams._event(parent, f"分割: 子 {', '.join('#' + str(i) for i in made.values())}", by)  # noqa: SLF001
        leader_mcp.add_timeline(team, "split", f"仕事 #{task_id} を {len(made)} 個に分けました")
        teams._save(all_teams)  # noqa: SLF001
    return {"children": rows, "note": "分けたら、自分の仕事はここで終えて 5 行で報告してください。子が済むと統合の仕事として戻ります"}


# ---------------------------------------------------------------- 受け渡し（担い手の道具 team_handoff）

def handoff_task(team_id: str, task_id: int, to: object, text: object, title: object = "", by: str = "担い手") -> dict:
    """次の役割へ成果と引き継ぎの本文を渡す（新しい仕事を板へ出す）。リーダーには時系列で知らせるだけ。"""
    from app.commander import leader_mcp, team_git, team_roles

    body = str(text or "").strip()
    if not body:
        raise SwarmError("引き継ぎの本文（handoff）を書いてください")
    with teams._lock:  # noqa: SLF001
        team = teams._find_team(teams._load(), team_id)  # noqa: SLF001
        src = teams._find_task(team, task_id)  # noqa: SLF001
        if not enabled(team):
            raise SwarmError("このチームはスウォームが切です", 403)
        if to not in leader_mcp.TIERS or team_roles.tier_role(team, str(to)) is None:
            raise SwarmError("to はこのチームにある役割（explore・implement・review・hard）から選んでください")
        chain = list(src.get("handoff_chain") or [_tier_of(src)])
        if len(chain) >= HANDOFF_MAX:
            raise SwarmError(f"受け渡しは {HANDOFF_MAX} 回までです。ここで止めてリーダーへ報告してください", 409)
        if chain.count(str(to)) >= HANDOFF_ROLE_MAX:
            raise SwarmError(f"{to} へは何度も戻しています（往復の上限）。リーダーへ報告してください", 409)
        why = budget_block(team, src)
        if why:
            raise SwarmError(why, 409)
        src_tier, src_cwd, src_branch = _tier_of(src), str(src.get("cwd") or ""), str(src.get("branch") or "")
        src_title, root = src["title"], src.get("swarm_root") or src["id"]
        report = (src.get("report") or {}).get("summary") or ""
    extra: dict = {"handoff_from": task_id, "handoff_chain": chain + [str(to)], "swarm_root": root}
    if to in leader_mcp.READONLY_TIERS and src_cwd:
        extra["cwd"] = src_cwd            # 読むだけの役割は、前の担い手が書いた worktree をそのまま読む
    instructions = (f"【引き継ぎ】前の担当（#{task_id}「{src_title}」・{src_tier}）から: {body}\n"
                    + (f"前の報告: {report}\n" if report else "")
                    + (f"前の担当のブランチ: {src_branch}\n" if src_branch else ""))[:leader_mcp.INSTR_MAX]
    created = leader_mcp._make_task(team_id, item=None,  # noqa: SLF001
                                    title=" ".join(str(title or f"{src_title}（{to}）").split())[:teams.TITLE_MAX],
                                    instructions=instructions, tier=str(to), files=[], checks=[], extra=extra)
    if src_branch and to in leader_mcp.WRITE_TIERS and created.get("cwd"):
        try:
            team_git.commit_all(src_cwd, f"Nexarch: #{task_id} 途中")
            team_git.start_conflict_merge(created["cwd"], src_branch)
        except team_git.GitError as exc:
            logger.info("受け渡しで前のブランチを取り込めませんでした: %s", exc)
            leader_mcp.timeline(team_id, "git", f"#{created['id']} へ前のブランチ {src_branch} を取り込めませんでした: {exc}")
    with teams._lock:  # noqa: SLF001
        all_teams = teams._load()  # noqa: SLF001
        team = teams._find_team(all_teams, team_id)  # noqa: SLF001
        src = teams._find_task(team, task_id)  # noqa: SLF001
        src.setdefault("handed_off_to", []).append(created["id"])
        teams._event(src, f"受け渡し → #{created['id']}（{to}）", by)  # noqa: SLF001
        leader_mcp.add_timeline(team, "handoff", f"仕事 #{task_id} から #{created['id']}（{to}）へ受け渡しました")
        teams._save(all_teams)  # noqa: SLF001
    return {"run_id": str(created["id"]), "note": "渡したら、自分の仕事はここで終えて報告してください"}


# ---------------------------------------------------------------- fanout（best-of-N）

def _pending(task: dict) -> bool:
    return task.get("status") in ("todo", "doing") or (task.get("status") == "review" and (task.get("checks_result") or {}).get("status") == "running")


def _score(task: dict) -> tuple:
    checks = (task.get("checks_result") or {}).get("status")
    return (-{"passed": 2}.get(checks, 1), len((task.get("report") or {}).get("changed_files") or []), task["id"])


def expand_fanout(team_id: str, task_id: int) -> int:
    """fanout=N の仕事の、残り N-1 人分の候補を作る（別の worktree）。作った数。予算・上限で減らす。"""
    from app.commander import leader_mcp

    with teams._lock:  # noqa: SLF001
        team = teams._find_team(teams._load(), team_id)  # noqa: SLF001
        task = teams._find_task(team, task_id)  # noqa: SLF001
        if not enabled(team) or task.get("fanout_state") or int(task.get("fanout") or 1) < 2 or task.get("status") != "todo":
            return 0
        want = min(int(task["fanout"]), FANOUT_MAX, swarm_max(team))
        why = budget_block(team, task)
        want = 1 if why else min(want, FAMILY_MAX - len(_family(team, task)) + 1)
        title, goal, tier, files = task["title"], task.get("goal") or task["title"], _tier_of(task), list(task.get("files") or [])
        checks, root = list(task.get("checks") or []), task.get("swarm_root") or task["id"]
    ids = [task_id]
    for k in range(2, want + 1):
        made = leader_mcp._make_task(team_id, item=None, title=f"{title}（案 {k}）"[:teams.TITLE_MAX], instructions=goal[:leader_mcp.INSTR_MAX],  # noqa: SLF001
                                     tier=tier, files=files, checks=checks,
                                     extra={"fanout_of": task_id, "fanout_index": k, "swarm_root": root})
        ids.append(made["id"])

    def save(t: dict) -> None:
        orig = teams._find_task(t, task_id)  # noqa: SLF001
        orig["fanout_state"] = {"n": len(ids), "ids": ids, "requested": int(task.get("fanout") or 1), "limited_by": why}
        orig["fanout_index"] = 1
        orig["swarm_root"] = root
        teams._event(orig, f"fanout: {len(ids)} 人で解く" + (f"（{why}）" if why else ""), "Nexarch")  # noqa: SLF001
        leader_mcp.add_timeline(t, "fanout", f"仕事 #{task_id} を {len(ids)} 人で解きます")

    leader_mcp._mutate(team_id, save)  # noqa: SLF001
    return len(ids) - 1


def _verdict(team: dict, state: dict, viable: list[dict]) -> tuple[dict | None, str]:
    """レビュー役の判定（採用: #番号）。まだなら (None, "wait")。判定が読めない・止まったなら点数の順へ。"""
    review = _by_id(team, state.get("review_task"))
    if review is None:
        return None, ""
    if _pending(review):
        return None, "wait"
    if review.get("status") not in ("review", "done"):
        return None, ""
    run = review.get("run") if isinstance(review.get("run"), dict) else {}
    found = VERDICT_RE.findall(" ".join(str(x) for x in ((review.get("report") or {}).get("summary"), run.get("head"), run.get("tail")) if x))
    wanted = {t["id"]: t for t in viable}
    for raw in reversed(found):
        if int(raw) in wanted:
            return wanted[int(raw)], "レビュー役の判定"
    return None, ""


def advance(team_id: str) -> None:
    """配るたびに呼ぶ（べき等）: fanout の候補を作る・揃ったら採る。スウォームが切なら何もしない。"""
    from app.commander import leader_mcp, team_roles

    with teams._lock:  # noqa: SLF001
        team = next((t for t in teams._load() if t["id"] == team_id), None)  # noqa: SLF001
        if team is None or not enabled(team):
            return
        todo_expand = [t["id"] for t in team.get("tasks", []) if int(t.get("fanout") or 1) > 1 and not t.get("fanout_state") and t.get("status") == "todo"]
        leaders = [t["id"] for t in team.get("tasks", []) if isinstance(t.get("fanout_state"), dict) and not t["fanout_state"].get("decided")]
    for tid in todo_expand:
        try:
            expand_fanout(team_id, tid)
        except (teams.TeamError, leader_mcp.ToolError) as exc:
            logger.info("fanout の候補を作れませんでした: %s", exc)
    for lid in leaders:
        plan = _plan_decision(team_id, lid)
        if plan[0] == "review":
            made = leader_mcp._make_task(team_id, item=None, title=f"#{lid} の候補を比べる", instructions=plan[1],  # noqa: SLF001
                                         tier="review", files=[], checks=[], extra={"fanout_review_for": lid})
            leader_mcp._mutate(team_id, lambda t, m=made: teams._find_task(t, lid)["fanout_state"].update({"review_task": m["id"]}))  # noqa: SLF001
        elif plan[0] == "decide":
            _decide(team_id, lid, plan[1], plan[2])


def _plan_decision(team_id: str, lid: int) -> tuple:
    """候補がそろっていれば次の手を返す。("wait",) / ("review", 本文) / ("decide", 採る仕事 or None, 理由)。"""
    from app.commander import leader_mcp, team_roles

    with teams._lock:  # noqa: SLF001
        team = teams._find_team(teams._load(), team_id)  # noqa: SLF001
        state = teams._find_task(team, lid)["fanout_state"]  # noqa: SLF001
        cands = [t for t in (next((x for x in team["tasks"] if x["id"] == i), None) for i in state["ids"]) if t]
        if any(_pending(c) for c in cands):
            return ("wait",)
        viable = [c for c in cands if c.get("status") == "review" and (c.get("checks_result") or {}).get("status") != "failed"]
        if not viable:
            return ("decide", None, "")
        if len(viable) == 1:
            return ("decide", viable[0], "唯一の合格")
        winner, how = _verdict(team, state, viable)
        if how == "wait":
            return ("wait",)
        if winner is not None:
            return ("decide", winner, how)
        role = team_roles.tier_role(team, "review")
        if role is not None and team_roles.chain(role) and not state.get("review_task") and not budget_block(team):
            summaries = "\n".join(f"- #{c['id']}「{c['title']}」試験: {(c.get('checks_result') or {}).get('status') or 'なし'}・"
                                  f"報告: {(c.get('report') or {}).get('summary') or ''}" for c in viable)
            return ("review", ("同じ問題を別々に解いた候補です。各候補の worktree（ブランチ）の差分を読み、1 つだけ選んでください。"
                               "最後の行に必ず `採用: #番号` と書いてください。\n" + summaries)[:leader_mcp.INSTR_MAX])
        return ("decide", sorted(viable, key=_score)[0], "試験の結果と変更の小ささ")


def _decide(team_id: str, lid: int, winner: dict | None, how: str) -> None:
    from app.commander import leader_mcp

    def save(team: dict) -> None:
        orig = teams._find_task(team, lid)  # noqa: SLF001
        state = orig["fanout_state"]
        if state.get("decided"):
            return
        cands = [t for t in team["tasks"] if t["id"] in state["ids"]]
        won = next((t for t in cands if winner and t["id"] == winner["id"]), None)
        if won is None:
            state["decided"] = {"winner": None, "reason": "全部の候補が不合格か止まりました", "at": time.time()}
            teams._event(orig, "fanout: 採れる候補がありませんでした", "Nexarch")  # noqa: SLF001
            return
        losers = [t for t in cands if t["id"] != won["id"]]
        label = {"passed": "試験が合格", "failed": "試験が不合格"}
        reason = f"採用 #{won['id']}（{how}・{label.get((won.get('checks_result') or {}).get('status'), '試験なし')}）"
        won["fanout_selected"] = True
        teams._event(won, "fanout: 採用", "Nexarch")  # noqa: SLF001
        for t in losers:
            t["status"] = "dropped"
            t["dropped_reason"] = f"fanout: {reason}"[:200]
            t["fanout_redirect"] = won["id"]
            t.pop("queued_note", None)
            teams._event(t, f"fanout: 捨てた（{reason}）", "Nexarch")  # noqa: SLF001
        state["decided"] = {"winner": won["id"], "reason": reason, "at": time.time(),
                            "dropped": [t["id"] for t in losers]}
        leader_mcp.add_timeline(team, "fanout", f"仕事 #{lid} の候補から #{won['id']} を採りました（{how}）")

    leader_mcp._mutate(team_id, save)  # noqa: SLF001


# ---------------------------------------------------------------- 画面へ

def view(team: dict) -> dict:
    """チームの画面に出すスウォームの状態（ノードごとの枠・今日のトークン・最後の判断）。"""
    st = team.get("swarm_state") or {}
    try:
        node_list = [{k: n[k] for k in ("node_id", "trust", "kind", "slots_total", "slots_busy", "free", "healthy", "provider") if k in n} for n in nodes()]
    except Exception:  # noqa: BLE001 - 枠が読めなくても画面は出す
        node_list = []
    return {"nodes": node_list, "day_tokens": day_tokens(team), "spawned": int(st.get("spawned") or 0),
            "reaped": int(st.get("reaped") or 0), "active": sum(1 for m in team.get("members", []) if m.get("swarm")),
            "last": st.get("last")}
