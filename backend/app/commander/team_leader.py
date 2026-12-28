"""Nexarch の AI チームのチームリーダーの実行（T3c。T3b の「1 回だけ計画を返す」を、MCP で Nexarch を動かす長い実行へ置き換えた）。

「頼む」（一文＋任意で作業場所）→ チームを作り → チームリーダーの endpoint（T3b で任命）をヘッドレスで長く動かす。
チームリーダーは MCP の道具 `nexarch_team`（leader_mcp.py）で、調べる・計画を書く・段（explore・implement・review・hard）で仕事を振る・
待つ・差分と結果を見る・確認を流す・統合する・利用者に聞く・終える。計画・仕事・実行・結果はすべて Nexarch が持つ。

- 起動の引数（`--help` で確かめた 2026-11-27 の版）: claude は `--mcp-config <0600 の設定ファイル> --strict-mcp-config --permission-mode dontAsk
  --allowedTools mcp__nexarch_team__*,Read,Glob,Grep`、codex は `exec -s read-only -c mcp_servers.nexarch_team.command=… args=… env_vars=…`
  （token は環境変数で渡し env_vars で橋渡しへ転送する）、opencode は provider の payload["mcp"]（設定の mcp に nexarch_team を足す）。
  どれも stdio の橋渡し（integrations/opencode/addon_mcp_bridge.py）が token つきで Nexarch の HTTP の口を呼ぶ。
- 上限: チームリーダーの endpoint が上限なら、チームリーダーのセカンダリ（チームのチームリーダー → hard 役割の primary・secondary の順）で
  `team_status` から再開（本文に「再開です。team_status を最初に読む」）。止めた endpoint は回復の時刻まで使わない。
  プロセスが落ちたら 1 回だけ同じ endpoint で再開。finish せずに終わったら「まだ終わっていない」として再開（最大 3 回。超えたら止めて通知）。
- 終わったら結果（何をしたか・確認の結果・変更ファイルと行数・残り・使用量の合計）を team["result"] へ。元から git の作業場所なら
  「取り込む」（land）でチームのブランチを元のブランチへ。Nexarch が git init した作業場所は終わりに元のブランチへ fast-forward。
- 実行の記録（team["leader_runs"]）・監査ログ commander.team.leader（本文・出力・鍵・token は入れない）。
根拠: 利用者（2026-11-27）「一文リーダーに依頼したら、調査・計画・振り分け・個別の実装と評価・統合して評価・試験してソフトを開発する
イメージ。従来 Claude がやっている Haiku や Sonnet を使って Opus が作業している流れを模倣。ただし LLM は横断的に。司令塔も Claude だけでなく
Codex・OpenRouter・OpenCode・ローカル LLM が使えるように」。
"""
from __future__ import annotations

import logging
import re
import shlex
import threading
import time

from app.commander import accounts, leader_mcp, team_attachments, team_git, team_inputs, team_roles, team_runner, teams, workdir
from app.config import get_config
from app.maintenance import sandbox
from app.platforms import host
from app.security.permissions import ALL_PERMISSIONS

logger = logging.getLogger(__name__)

GOAL_MAX = 20000   # 依頼の上限（API の入口と同じ。2026-11-28 本番で 5000 字の仕様が「4000 文字以内」で断られた）
RUNS_KEPT = 30
MAX_RESUMES = 3
MAX_CRASH_RETRIES = 1
REQUESTS_KEPT = 20
SHELL_OPERATORS = {"|", "||", "&&", "&", ";", ">", ">>", "<", "<<", "2>", "2>&1"}
# 再起動からの自動再開の上限（brief D・2026-11-28）: 1 時間に 6 回まで（teams.json へ永続）。
# 目的: チームリーダーを再開すると ControlDeck が落ちる、を繰り返して使用量（費用）を空回りさせない。本体の更新の
# 再起動は数えない（_planned_update_restart）。2026-11-28 利用者「安全のためなら上限を上げて」で 30 分 2 回から上げた。
AUTO_RESUME_WINDOW = 60 * 60
AUTO_RESUME_MAX = 6


def mcp_url() -> str:
    return f"http://127.0.0.1:{get_config().server.port}/api/v1/commander/leader-mcp"


# ---------------------------------------------------------------- 検証（確認のコマンド）

def valid_check(cmd: object) -> str | None:
    """確認のコマンドが T2b の許す形か。通れば整えた文字列、通らなければ None。"""
    try:
        text = teams.normalize_check_command(teams.clean_line(cmd, "確認のコマンド", teams.CHECK_MAX))
        argv = shlex.split(text)
    except (teams.TeamError, ValueError):
        return None
    if not argv or any(token in SHELL_OPERATORS for token in argv):
        return None
    return text


# ---------------------------------------------------------------- 本文

PROMPT = """あなたは Nexarch のチームリーダーです。利用者の依頼を、チームを動かして完成させます。
**自分で大きな実装はしません。** 費用を抑えるため、次の流れ（Opus が Haiku・Sonnet を使う流れ）で進めてください。

【段（tier）】delegate の tier に渡すだけで、担い手は Nexarch が決めます。
- explore: 探す・読む・調べる（安い担い手。読むだけ）
- implement: ふつうの実装・試験を書く（worktree とブランチで書く）
- review: 評価・レビュー（強い担い手。読むだけ）
- hard: 難しい設計・判断の要る不具合だけ（自分でやるより hard へ）
- prove: Lean 4 の証明を書く検証の段（下の【検証の段】。worktree で書く・仕様は書き換えられない）

【検証の段（Lean 4）】合否を LLM でなく Lean の照合器が決める段です。**小さく大事な純粋な判断の関数**（状態機械・電源断からの復帰・
消してよい物の判定・境界の計算など、入力から出力だけが決まるもの）に限って使い、普通のコード全般には使いません（仕様の証明は難しく、成功率はまだ低い）。
手順: ①仕様（定理の主張）を **自分で** `def foo_spec : Prop := ∀ …` の形で書き、lean_spec で固定する（担い手が主張を書き換えたら不合格）。
②delegate(tier=prove, checks=[{"kind":"lean","spec":"Spec.lean","proof":"Proof.lean","theorems":["foo"]}]) で証明を書かせる
（証明は `import Spec` して `theorem foo : foo_spec := …`。Lean の誤りの出力は担い手へ自動で返って直させる）。③lean_check で自分でも流せる。
sorry・admit・axiom・native_decide・マクロ・#eval・Mathlib の import は不合格。**模型と本物は突き合わせの試験でつなぐ**: C++ などの本物のコードと
Lean の模型は、implement に「同じ入力で同じ結果」を確かめる試験（模型の出力を固定した入力の表）を書かせてつなぐ（Lean の証明は模型についての保証）。

【読むだけの段に書く仕事を振らない】explore・review は読むだけです（ファイルを作る・保存する・コミットする仕事は振らない）。
作る・保存する・コミットが要る仕事は implement（か hard）へ振ります。

【要る能力（needs）】担い手によってできることが違います。仕事に特別な能力が要るときは、delegate・write_plan の項目に needs を付けます。
- needs: ["image_generation"]: 画像を作る仕事（今は Codex の担い手だけが作れる）。付けると、その能力のある担い手へだけ振られます。
- 画像生成は、同じ担い手が作って保存・コミットまでします。別の担い手へ受け渡さないこと（別の担い手の箱からは作った画像が見えません）。
  そのため「画像を作る」と「リポジトリへ入れる」は 1 つの仕事（needs 付きの implement）にまとめます。
- 能力のある担い手が書ける役にいないと delegate が理由つきで断ります。その理由を report と ask_user で利用者へ伝え
  （設定の役割に Codex を足す）、できないことを別の担い手でごまかさないこと。

【役割の変更】仕事の中身に合わせて、update_roles で自分のチームの役割の担い手を変えられます（プライマリの入れ替え・セカンダリの追加・
書ける役の新設）。このチームがいま使っている CLI・アカウントの中だけです。それ以外が要るときは ask_user で利用者に頼む。
explore・review を書ける役にはできません（書く仕事が要るなら書ける役を新設する）。変えたら report に理由を 1 行残すこと。

【進め方】
1. team_status を最初に呼ぶ（状態・計画・質問が分かる。再開のときも同じ）。
2. 調べる: 作業場所のファイルは読める（書かない）。広い調べものは explore へ振る。Web・資料・コードの検索は research。
3. write_plan で計画を書く（利用者の画面に出る）。項目ごとに tier・depends_on・files・checks（確認のコマンド。1 行・パイプや && なし）。
4. delegate で仕事を振る。独立した implement は同時に振ってよい（worktree で隔離される）。wait で結果を待つ。
   他の担い手（review・explore を含む）が作った絵などの成果物は、Nexarch がチームの保管へ写し、後の担い手の箱では /team-outputs（読むだけ）に見える。
   リポジトリに入れたいときは、implement への指示に「/team-outputs から写してコミットする」と書くこと。
   依頼に添えられた参考の資料（依頼文に一覧がある）は /team-inputs にあり、全部の担い手の箱から読むだけで見える（Git には入っていない）。
   担い手への指示には「/team-inputs/<名前> を参考にする」と書く（作業場所には置かない）。
5. 結果を確かめる: wait の 5 行の報告と確認の合否・変更ファイル、必要なら read_result(diff)。足りなければ note つきで delegate して直させる。
6. integrate で終わった implement をチームのブランチへ統合する。競合は implement へ戻す。
7. run_checks(where="team") で統合後の全体を確かめ、review の担い手に全体を評価させる。
8. 作業場所が AONEXIS（./deck.sh がある）なら、7 の確認に `./deck.sh dev-check --base origin/main --skip-visual` を入れ、最後の行が「合格」になるまで直させる。
9. 最後に finish（何をしたか・確認の結果・残りを書く。完成できなければ outcome=blocked）。
仕事が blocked で blocked_reason が check_command_error（確認のコマンドの誤り。コードの不合格ではない）か same_failure（同じ失敗の繰り返し）のときは、担い手へ「もう一度」を送らず、fix_checks で確認のコマンドを直して確かめ直す（deck.sh test の引数は backend/ を付けない）。
進み具合は report で 1 行ずつ残す。利用者への質問は ask_user（聞かずに進める設定のときは、最善の判断で進めて判断を report に残す）。
外部からの取得・本番データの変更・秘密に関わることは、設定にかかわらず ask_user(required=true) で聞く。"""


WORKER_TOOLS_NAMES_MAX = 12


def _addon_tool_names() -> list[str]:
    """担い手の ControlDeck の MCP に載る Add-on の道具の名前（取れなければ空。説明が増えすぎないよう上限つき）。"""
    try:
        from app.addons import execution

        items = execution.discover("agent_tools", set(ALL_PERMISSIONS))
    except Exception:  # noqa: BLE001 - 名前が取れなくても説明の本体は出す
        return []
    return sorted({str(i["id"]) for i in items})[:WORKER_TOOLS_NAMES_MAX]


def worker_tools_note(team: dict | None) -> str:
    """書ける担い手の会話に ControlDeck の MCP（Add-on の道具）が付くことをリーダーへ伝える（橋が渡るときだけ）。

    リーダーの道具（Nexarch の MCP と読むだけ）に Add-on の道具は無いので、知らないと「道具が無い」と諦める
    （2026-12-09 ChaosDiving の素材生成）。橋の条件は担い手と同じ（team_runner.tools_mcp_for）。
    """
    if not team or team_runner.tools_mcp_for(team, {"id": 0}) is None:
        return ""
    names = _addon_tool_names()
    listed = f"（例: {', '.join(names)}。権限により変わる）" if names else ""
    return ("\n\n【担い手の道具（AONEXIS の MCP）】書ける担い手（implement・hard）の会話には、AONEXIS の MCP が付き、"
            f"Add-on の道具（MediaForge の画像・スプライトの生成、SonicForge の音など）を呼べます{listed}。"
            "自分の道具の一覧に無くても「道具が無い」「呼べない」と終わらせず、delegate の指示に「<道具名> を実際に呼んで作る」と書いて"
            "担い手に呼ばせること（担い手は Code Mode の tools.controldeck_addons.<道具名の . を _ にした名前> から呼ぶ。例: media.sprite.generate → tools.controldeck_addons.media_sprite_generate）。"
            "読むだけの担い手（explore・review）には書く道具・重い道具は渡らず断られるので、振らないこと。")


def build_prompt(goal: str, *, resume: bool, follow_up: bool, team: dict | None = None) -> str:
    head = PROMPT + worker_tools_note(team) + f"\n\n【依頼】\n{goal}"
    if resume:
        head += "\n\n【再開です】前の実行が途中で止まりました。team_status を最初に読み、ここまでの計画と状態の続きから進めてください。やり直さないこと。"
    elif follow_up:
        head += "\n\n【続きの依頼です】このチームには前の依頼の計画と結果があります。team_status で状態を読んでから、この依頼を足してください。"
    return head


# ---------------------------------------------------------------- 状態

def _chain(team: dict) -> list[dict]:
    """チームリーダーの chain: チームのチームリーダー（無ければ既定）→ hard 役割の primary・secondary（同じものは省く）。"""
    first = team_roles.leader_endpoint(team)
    out = [first]
    hard = team_roles.tier_role(team, "hard")
    keys = {team_roles.endpoint_key(first)}
    for ep in team_roles.chain(hard) if hard else []:
        ep = {**ep, "kind": "headless"}
        if team_roles.leader_blocked(ep):     # OpenCode は箱の外で動くのでリーダーの引き継ぎ先にも使わない
            continue
        if team_roles.endpoint_key(ep) not in keys:
            keys.add(team_roles.endpoint_key(ep))
            out.append(ep)
    return out


def unavailable(team: dict) -> str:
    """このチームのチームリーダーを、この機械で動かせない理由（空なら動かせる）。CLI が入っていて、ログインしているかを見る。"""
    chain = _chain(team)
    if team.get("local_only"):
        chain = [ep for ep in chain if not teams.endpoint_local_problem(ep)]
        if not chain:
            return "守る会話・守る資料のチームはローカル LLM だけで動かしますが、ローカル LLM のチームリーダーがいません"
    if not host.tool("podman"):
        return sandbox.no_box("Claude・Codex ")
    if any(accounts.can_open(str(ep.get("cli")), str(ep.get("account") or accounts.DEFAULT_ACCOUNT)) for ep in chain):
        return ""
    names = "・".join(dict.fromkeys(accounts.CLIS[str(ep["cli"])].name for ep in chain if ep.get("cli") in accounts.CLIS))
    return f"チームリーダーになる {names} が入っていないか、ログインしていません"


def _begin(team_id: str, goal: str, *, resume: bool, ep: dict, carry: dict | None = None) -> int:
    """チームリーダーの 1 回の起動を記録して、その番号 n を返す。"""
    with teams._lock:  # noqa: SLF001
        all_teams = teams._load()  # noqa: SLF001
        team = teams._find_team(all_teams, team_id)  # noqa: SLF001
        run = team.get("leader_run") if isinstance(team.get("leader_run"), dict) else {}
        n = int(run.get("n") or 0) + 1
        team["leader_run"] = {**run, "status": "running", "n": n, "goal": goal[:GOAL_MAX], "endpoint": team_roles.endpoint_label(ep), "model_label": teams.model_label(ep.get("cli", ""), ep.get("account", ""), ep.get("model", "")),
                              "notice": team_roles.leader_resolution(team)[1],
                              "started_at": run.get("started_at") if resume and run.get("started_at") else teams._now(),  # noqa: SLF001
                              "attempt_started_at": teams._now(), "resumes": int((carry or run).get("resumes") or 0),  # noqa: SLF001
                              "crashes": int((carry or run).get("crashes") or 0), "finish": None if not resume else run.get("finish")}
        teams._save(all_teams)  # noqa: SLF001
    return n


def _record(team_id: str, status: str, ep: dict, seconds: float, usage: dict | None, reason: str = "") -> None:
    def save(team: dict) -> None:
        runs = team.setdefault("leader_runs", [])
        runs.append({"status": status, "started_at": (team.get("leader_run") or {}).get("attempt_started_at"), "ended_at": teams._now(),  # noqa: SLF001
                     "endpoint": team_roles.endpoint_label(ep), "model_label": teams.model_label(ep.get("cli", ""), ep.get("account", ""), ep.get("model", "")), "seconds": seconds, "usage": usage, "reason": reason[:200]})
        del runs[:-RUNS_KEPT]

    try:
        leader_mcp._mutate(team_id, save)  # noqa: SLF001
    except leader_mcp.ToolError:
        pass


def _set_status(team_id: str, status: str, reason: str = "", notify: str = "") -> None:
    notify_text = ""

    def save(team: dict) -> None:
        nonlocal notify_text
        run = team.setdefault("leader_run", {})
        run.update({"status": status, "ended_at": teams._now(), "reason": reason[:200]})  # noqa: SLF001
        run.pop("stop_requested", None)  # 止めた印は状態が確定したので外す
        if notify and team.get("notify", True) is not False:
            notify_text = f"Nexarch: チーム『{team['name'][:40]}』{notify}"
        if status in ("failed", "stopped"):
            leader_mcp.add_timeline(team, "stop", {"failed": "チームリーダーが止まりました: ", "stopped": "止めました: "}[status] + reason[:100])

    try:
        leader_mcp._mutate(team_id, save)  # noqa: SLF001
    except leader_mcp.ToolError:
        return
    if status == "done":
        release_worktrees(team_id)
    if notify_text:
        team_runner._notify([{"title": "Nexarch", "message": notify_text, "notify_kind": "team_finish", "team": team_id}])  # noqa: SLF001


def release_worktrees(team_id: str) -> None:
    """完了（done）したチームの worktree を片付ける。結果のブランチは残す（取り込む・見るのはブランチで足りる）。
    blocked・stopped・failed は続きがあり得るので片付けない。2026-12-05: 終わったチームの worktree が残り、次のチームの邪魔をした。"""
    try:
        team = leader_mcp._read(team_id)  # noqa: SLF001
        if (team.get("git") or {}).get("enabled") and team.get("workdir"):
            with leader_mcp._git_lock:  # noqa: SLF001
                done = team_git.release(str(team["workdir"]), team_id)
            if done.kept or done.notes:
                leader_mcp._mutate(team_id, lambda t: _note_cleared(t, done))  # noqa: SLF001
    except Exception:  # noqa: BLE001 - 片付けの失敗でチームの完了を止めない
        logger.exception("チームの worktree を片付けられませんでした")


def _note_cleared(team: dict, done: team_git.Cleared) -> None:
    """片付けずに残した作業フォルダと理由・一緒に消えた .gitignore の成果を、結果と時系列（画面）へ出す。"""
    if isinstance(team.get("result"), dict):
        team["result"].update({name: rows[:20] for name, rows in (("kept", done.kept), ("cleared_notes", done.notes)) if rows})
    if done.kept:
        leader_mcp.add_timeline(team, "git", "作業フォルダの一部を片付けずに残しました: " + " / ".join(done.kept))
    if done.notes:
        leader_mcp.add_timeline(team, "git", " / ".join(done.notes))


def _attempt(team_id: str, ep: dict, text: str, cwd, token: str) -> dict:
    key = (team_id, 0)
    with team_runner._active_lock:  # noqa: SLF001
        team_runner._active[key] = {"proc": None, "stop": False, "live": {}, "started": time.monotonic()}  # noqa: SLF001
    try:
        result = team_runner._execute(key, ep, text, cwd, mcp={"url": mcp_url(), "token": token},  # noqa: SLF001
                                      timeout=team_runner.LEADER_TIMEOUT)
    except team_runner.LaunchError as exc:
        result = {"launch_error": str(exc)[:200]}
    with team_runner._active_lock:  # noqa: SLF001
        entry = team_runner._active.pop(key, None)  # noqa: SLF001
    result["stopped"] = bool(entry and entry.get("stop"))
    return result


def _finalize(team_id: str) -> None:
    """finish を受けた後の仕上げ: 結果をまとめる（確認の結果・変更ファイル・残り・使用量）・git の反映・通知。"""
    notify = ""

    def save(team: dict) -> None:
        nonlocal notify
        finish = (team.get("leader_run") or {}).get("finish") or {}
        info = team.get("git") or {}
        changes, unread = None, ""
        if info.get("enabled"):
            try:
                changes = team_git.team_numstat(info)
            except team_git.GitError as exc:        # 「変更なし」にしない。直した後に取り込めるよう「取り込む」も残す
                unread = str(exc)[:300]
                leader_mcp.add_timeline(team, "git", "変更ファイルを読めませんでした: " + unread)
        plan_items = (team.get("plan") or {}).get("items", [])
        remaining = [i["title"] for i in plan_items if i.get("status") not in ("integrated", "done")]
        landed = False
        if info.get("enabled") and not info.get("origin_was_git") and finish.get("outcome") == "done":
            try:
                team_git.fast_forward_base(str(team.get("workdir") or ""), info)
                landed = True
            except team_git.GitError as exc:
                leader_mcp.add_timeline(team, "git", str(exc))
        team["result"] = {
            "summary": str(finish.get("summary") or ""), "outcome": finish.get("outcome") or "done", "finished_at": teams._now(),  # noqa: SLF001
            "checks": team.get("last_team_checks"), "changes": changes, "remaining": remaining,
            "usage": leader_mcp.usage_total(team), "can_land": bool(info.get("enabled") and info.get("origin_was_git")
                                                                   and finish.get("outcome") == "done" and (unread or changes and changes["count"])),
            **({"changes_error": unread} if unread else {}),
            "landed": landed, "team_branch": info.get("team_branch") or "", "base_branch": info.get("base_branch") or "",
        }
        kept = teams.outputs_dir(team_id)   # 担い手・リーダーの成果物（箱の home から写した画像など）。blocked でも残す
        rows = teams.list_outputs(team_id)
        if rows:
            team["result"]["outputs_dir"] = str(kept)
            team["result"]["outputs"] = rows
            if finish.get("outcome") != "done":   # 止まったときも、利用者・司令塔が拾えるよう summary に道と一覧を必ず書く
                team["result"]["summary"] = (team["result"]["summary"] + "\n\n" + teams.outputs_text(team_id, rows)).strip()
        if team.get("notify", True) is not False:
            ok = finish.get("outcome") == "done"
            notify = f"Nexarch: チーム『{team['name'][:40]}』" + ("が完了しました" if ok else "が止まりました（結果を見てください）")

    leader_mcp._mutate(team_id, save)  # noqa: SLF001
    if notify:
        team_runner._notify([{"title": "Nexarch", "message": notify, "notify_kind": "team_finish", "team": team_id}])  # noqa: SLF001


def _worker(team_id: str, goal: str, follow_up: bool, resume: bool = False) -> None:
    try:
        _loop(team_id, goal, follow_up, resume)
    except Exception:  # noqa: BLE001 - スレッドの失敗で落とさない
        logger.exception("Nexarch のチームリーダーの実行に失敗しました")
        _set_status(team_id, "failed", "内部エラー", "のチームリーダーが内部エラーで止まりました")
    try:
        from app.commander import team_dispatch

        team_dispatch.kick(team_id)
    except Exception:  # noqa: BLE001
        logger.exception("配り手を動かせませんでした")


def _loop(team_id: str, goal: str, follow_up: bool, resume: bool = False) -> None:
    crashes = 0
    resumes = 0
    while True:
        team = leader_mcp._read(team_id)  # noqa: SLF001
        now = time.time()
        chain = _chain(team)
        if team.get("local_only"):  # 閉じたチーム: ローカル LLM の endpoint だけ（brief C・2026-11-28）
            chain = [e for e in chain if not teams.endpoint_local_problem(e)]
            if not chain:
                _set_status(team_id, "failed", "閉じたチームですが、ローカル LLM のチームリーダーがいません",
                            "のチームリーダーを動かせるローカルの担い手がありません（閉じたチーム）")
                return
        ep = next((e for e in chain if team_roles.cooling_until(team, e, now) is None), None)
        if ep is None:
            _set_status(team_id, "failed", "チームリーダーの担い手が全部上限です", "のチームリーダーを動かせる担い手がありません（上限）")
            return
        try:
            cwd = workdir.resolve_dir(teams.ensure_workdir(team_id))
        except (OSError, ValueError) as exc:
            _set_status(team_id, "failed", f"作業場所を使えません: {exc}", "の作業場所を使えません")
            return
        n = _begin(team_id, goal, resume=resume, ep=ep, carry={"resumes": resumes, "crashes": crashes})
        text = build_prompt(goal, resume=resume, follow_up=follow_up and n == 1, team=team)
        started = time.monotonic()
        result = _attempt(team_id, ep, text, cwd, leader_mcp.issue_token(team_id, n))
        seconds = round(time.monotonic() - started, 1)
        state = result.get("state")
        usage = dict(state.usage) if state else None
        if "launch_error" in result:
            _record(team_id, "failed", ep, seconds, usage, result["launch_error"])
            _audit(team_id, ep, seconds, "launch_error")
            _set_status(team_id, "failed", result["launch_error"], "のチームリーダーを起動できませんでした")
            return
        finish = (leader_mcp._read(team_id).get("leader_run") or {}).get("finish")  # noqa: SLF001
        if result.get("stopped"):
            _record(team_id, "stopped", ep, seconds, usage)
            _audit(team_id, ep, seconds, "stopped")
            _set_status(team_id, "stopped", "利用者が止めました")
            return
        if result.get("stalled") and not finish:
            minutes = max(1, round(float(result.get("idle_seconds") or 0) / 60))
            _record(team_id, "failed", ep, seconds, usage, f"出力が {minutes} 分止まった")
            _audit(team_id, ep, seconds, "stalled")
            if not _stall_resume(team_id, minutes):
                return
            resume = True
            continue
        failing = result.get("exit") != 0 or bool(state and state.is_error) or result.get("timed_out") or result.get("too_large")
        if finish:
            _record(team_id, "done", ep, seconds, usage)
            _audit(team_id, ep, seconds, "finished")
            _finalize(team_id)
            _set_status(team_id, "done" if finish.get("outcome") == "done" else "blocked")
            return
        if failing:
            limited, reset_at = team_runner.detect_limit(((state.errors if state else []) + [result.get("stderr", ""), result.get("final", "")]))
            if limited:
                def mark(t: dict, ep=ep, reset_at=reset_at) -> None:
                    team_roles.mark_limited(t, ep, reset_at, time.time())
                    leader_mcp.add_timeline(t, "handoff", f"チームリーダー（{team_roles.endpoint_label(ep)}）が上限で止まりました。次の担い手で再開します")

                leader_mcp._mutate(team_id, mark)  # noqa: SLF001
                _record(team_id, "limited", ep, seconds, usage, "上限")
                _audit(team_id, ep, seconds, "limited")
                resume = True
                continue  # 次のループで chain の次の endpoint（セカンダリ）が選ばれる。無ければ上で失敗
            _record(team_id, "failed", ep, seconds, usage, team_runner.failure_reason(result))
            _audit(team_id, ep, seconds, "crashed")
            crashes += 1
            if crashes > MAX_CRASH_RETRIES:
                _set_status(team_id, "failed", f"実行が落ちました（{team_runner.failure_reason(result)}）", "のチームリーダーが落ちました")
                return
            resume = True
            continue
        _record(team_id, "no_finish", ep, seconds, usage, "finish されずに終わった")
        _audit(team_id, ep, seconds, "no_finish")
        resumes += 1
        if resumes > MAX_RESUMES:
            _set_status(team_id, "failed", "finish されないまま 3 回再開しました", "のチームリーダーが finish しないまま止まりました")
            return
        leader_mcp.timeline(team_id, "resume", f"チームリーダーがまだ終わっていないので再開します（{resumes}/{MAX_RESUMES}）")
        resume = True


def _stall_resume(team_id: str, minutes: int) -> bool:
    """固まって止めたリーダーを続きから再開してよいか。再起動の自動再開と同じ回数（AUTO_RESUME_MAX・窓）に数え、
    印（stalled）を auto_resume_log に残す。上限なら failed にして通知し False。"""
    outcome = {"ok": True, "count": 0}

    def save(team: dict) -> None:
        log = [row for row in team.get("auto_resume_log", []) if isinstance(row, dict)]
        now = time.time()
        recent = sum(1 for row in log if now - float(row.get("at") or 0) < AUTO_RESUME_WINDOW and not row.get("planned"))
        team["stall_total"] = int(team.get("stall_total") or 0) + 1
        outcome["count"] = recent + 1
        if recent >= AUTO_RESUME_MAX or team.get("auto_resume", True) is False:
            outcome["ok"] = False
            leader_mcp.add_timeline(team, "stop", f"チームリーダーの出力が {minutes} 分止まったので止めました。"
                                    + ("自動の再開をやめている設定です" if team.get("auto_resume", True) is False
                                       else f"自動で再開できる回数の上限（{AUTO_RESUME_WINDOW // 60} 分で {AUTO_RESUME_MAX} 回）に達しました"))
            return
        log.append({"at": now, "stalled": True})
        del log[:-20]
        team["auto_resume_log"] = log
        leader_mcp.add_timeline(team, "stall", f"チームリーダーの出力が {minutes} 分止まったので止めました。続きから再開します"
                                f"（{AUTO_RESUME_WINDOW // 60} 分で {AUTO_RESUME_MAX} 回のうち {recent + 1} 回目）")

    leader_mcp._mutate(team_id, save)  # noqa: SLF001
    team_runner.audit_stall(team_id, "leader", minutes, outcome["count"])
    if not outcome["ok"]:
        _set_status(team_id, "failed", f"出力が {minutes} 分止まったまま、自動で再開できませんでした",
                    f"のチームリーダーの出力が止まり、自動の再開もできません（結果を見てください）")
    return bool(outcome["ok"])


def _audit(team_id: str, ep: dict, seconds: float, result: str) -> None:
    try:
        from app.audit import service as audit
        from app.database import SessionLocal

        with SessionLocal() as db:
            audit.record(db, "commander.team.leader", username="nexarch", resource_type="commander_team",
                         resource_id=team_id, metadata={"cli": ep.get("cli"), "account": ep.get("account"), "model": ep.get("model"),
                                                       "effort": ep.get("effort"), "seconds": seconds, "result": result})
    except Exception:  # noqa: BLE001 - 監査の失敗で結果を失わない
        logger.exception("チームリーダーの監査ログを書けませんでした")


# ---------------------------------------------------------------- 入口

INPUTS_HEAD = "【資料】次の資料は作業場所の .nexarch/inputs に置いてあります（読むだけ・書き換えない）:"
# 2026-12-04 より前は、再開のたびにこの 1 行を依頼の本文へ足していた（依頼の欄に何行も積み重なった）。
# 今は足さない（再開は build_prompt の【再開です】で伝える）。古い記録から外すためにだけ残す。
OLD_RESUME_MARK = "（再開: team_status の状態の続きから）"


def request_text(goal: str) -> str:
    """leader_run.goal・requests の文から、利用者の依頼の本文だけを取り出す（資料の一覧・古い再開の印より前）。"""
    text = goal
    for mark in ("\n\n" + INPUTS_HEAD, "\n\n【依頼に添えられた参考の資料】", "\n" + OLD_RESUME_MARK):
        pos = text.find(mark)
        if pos >= 0:
            text = text[:pos]
    return text.rstrip()


def goal_with_inputs(goal: str, rows: list[dict]) -> str:
    """チームリーダーへ渡す依頼に、資料のパスの一覧を足す（中身は展開しない・brief E）。"""
    if not rows:
        return goal
    lines = [INPUTS_HEAD]
    lines += [f"- {row['path']}" for row in rows if isinstance(row, dict) and isinstance(row.get("path"), str)]
    return goal + "\n\n" + "\n".join(lines)


def start(team_id: str, goal: object, *, resume: bool = False, input_paths: object = None) -> dict:
    """チームリーダーを別スレッドで始める（画面は一覧を見て進み具合を知る）。走っている間は断る。

    既にこのチームに計画・結果があれば「続きの依頼」（頼み足し）として、team_status から読ませる。
    input_paths があれば資料を作業場所の .nexarch/inputs へ写し、リーダーにはパスの一覧だけを渡す。
    resume=True は同じ依頼の再開（resume() から）: 依頼の履歴・時系列へ「依頼」を足さず、本文も変えない。
    リーダーへは build_prompt の【再開です】で続きからと伝える。"""
    text = teams.clean_text(goal, "依頼", GOAL_MAX)
    if not text:
        raise teams.TeamError("依頼を入力してください")
    with teams._lock:  # noqa: SLF001
        all_teams = teams._load()  # noqa: SLF001
        team = teams._find_team(all_teams, team_id)  # noqa: SLF001
        teams.refuse_remote(team)
        run = team.get("leader_run")
        if isinstance(run, dict) and run.get("status") == "running":
            raise teams.TeamError("チームリーダーは実行中です", 409)
        existing_inputs = list(team.get("inputs") or [])
    # コピーは板のロックの外で（大きな資料で他のチームの操作を止めない）
    rows = existing_inputs
    if input_paths is not None or existing_inputs:
        workdir_path = teams.ensure_workdir(team_id)
        rows = team_inputs.publish(workdir_path, text, input_paths, existing=existing_inputs)
    with teams._lock:  # noqa: SLF001
        all_teams = teams._load()  # noqa: SLF001
        team = teams._find_team(all_teams, team_id)  # noqa: SLF001
        run = team.get("leader_run")
        if isinstance(run, dict) and run.get("status") == "running":
            raise teams.TeamError("チームリーダーは実行中です", 409)
        ep = team_roles.leader_endpoint(team)
        follow_up = bool(team.get("plan") or team.get("result"))
        requests = team.setdefault("requests", [])
        if resume:
            # 同じ依頼の続き: 履歴へ足さない。古い版が積み重ねた再開の印は、ここで外して直す（画面の「依頼」はこの文を出す）
            for row in requests:
                if isinstance(row, dict) and isinstance(row.get("text"), str):
                    row["text"] = request_text(row["text"])
        else:
            requests.append({"at": teams._now(), "text": text[:600]})  # noqa: SLF001
            del requests[:-REQUESTS_KEPT]
        goal_text = goal_with_inputs(text, rows)
        attached = team_attachments.note_text(team_id, [r for r in team.get("attachments") or [] if isinstance(r, dict)])
        if attached:    # 依頼に添えられた参考の資料（司令塔の inputs）。再開でも同じ一覧を付ける
            goal_text += "\n\n" + attached
        if rows:
            team["inputs"] = rows
        team["leader_run"] = {"status": "running", "n": int((run or {}).get("n") or 0), "goal": goal_text,  # noqa: SLF001
                              "started_at": teams._now(), "endpoint": team_roles.endpoint_label(ep), "model_label": teams.model_label(ep.get("cli", ""), ep.get("account", ""), ep.get("model", "")),
                              "notice": team_roles.leader_resolution(team)[1],
                              "resumes": 0, "crashes": 0, "finish": None}
        team.pop("result", None)
        if not resume:
            leader_mcp.add_timeline(team, "request", "依頼: " + text[:200])
        teams._save(all_teams)  # noqa: SLF001
        view = dict(team)
    team_runner._spawn(_worker, team_id, goal_text, follow_up, resume)  # noqa: SLF001
    return view


def create_and_start(goal: object, name: object = "", work_path: object = "", *, owner_user_id: int = 0,
                     input_paths: object = None, roles: object = None, inputs: object = None, local_only: bool = False) -> dict:
    """「頼む」: チームを作り（役割・チームリーダーは既定を写す。名前は依頼から短く）、チームリーダーを走らせる。"""
    goal_text = teams.clean_text(goal, "依頼", GOAL_MAX)
    if not goal_text:
        raise teams.TeamError("依頼を入力してください")
    title = name if isinstance(name, str) and name.strip() else " ".join(goal_text.split())[:teams.NAME_MAX]
    path = ""
    if work_path not in (None, ""):
        if not isinstance(work_path, str):
            raise teams.TeamError("作業場所は文字列で指定してください")
        try:
            path = str(workdir.resolve_dir(work_path))
        except (OSError, ValueError) as exc:
            raise teams.TeamError(f"作業場所を使えません: {exc}") from exc
    merged = None
    if roles is not None:    # 司令塔の依頼の役割の上書き（このチームだけ。既定の割り当て・他のチームは変えない）
        merged = team_roles.merge_role_overrides(team_roles.new_team_roles(), roles)
        team_roles.clean_roles(merged)    # 作る前に検査する（不正ならチームを作らない）
    # 司令塔の依頼に添える参考の資料（Git の外・保管から全部の箱へ /team-inputs）。チームを作る前に検証して断る
    items = team_attachments.classify(inputs)
    if items:
        from app.commander import team_defaults
        team_attachments.require_closed_team(items, bool(local_only) or bool(team_defaults.new_team_values().get("local_only")))
    team = teams.create_team(title, workdir_path=path, owner_user_id=owner_user_id)
    try:
        if merged is not None:
            teams.set_roles(team["id"], merged)
        if local_only:
            teams.update_team(team["id"], {"local_only": True})
        if items:
            rows = team_attachments.stage(team["id"], items)
            with teams._lock:  # noqa: SLF001
                all_teams = teams._load()  # noqa: SLF001
                teams._find_team(all_teams, team["id"])["attachments"] = rows  # noqa: SLF001
                teams._save(all_teams)  # noqa: SLF001
    except Exception:
        teams.delete_team(team["id"])    # 資料を渡せないままチームだけ残さない
        raise
    return start(team["id"], goal_text, input_paths=input_paths)


def create_for_assistant(goal: object, work_path: str, *, owner_user_id: int = 0) -> dict:
    """AI アシスタントの会話の OpenCode の作業場所でチームを作って頼む（保存先は会話の作業場所そのまま）。"""
    goal_text = teams.clean_text(goal, "依頼", GOAL_MAX)
    if not goal_text:
        raise teams.TeamError("依頼を入力してください")
    team = teams.create_team(" ".join(goal_text.split())[:teams.NAME_MAX], workdir_path=work_path, created_by="assistant",
                             owner_user_id=owner_user_id)
    return start(team["id"], goal_text)


# 会話からチームへ（CT1・2026-11-29）。アシスタントは会話の文脈から依頼書を書き、チームは下書きとして作る。
# 利用者が会話の画面のカードで読んで直し、「この内容で任せる」を押して初めて走る（費用のかかる仕事を確認なしに始めない）。
BRIEF_FIELDS = (("goal", "目的"), ("background", "背景・会話で決めたこと"), ("acceptance", "受け入れ条件"),
                ("out_of_scope", "やらないこと"), ("constraints", "守ること"))
CONVERSATION_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def compose_brief(fields: dict) -> str:
    """依頼書の各欄を 1 つの文にする（見出しつき）。目的は必須。"""
    if not isinstance(fields, dict):
        raise teams.TeamError("依頼書の形が正しくありません")
    goal = teams.clean_text(fields.get("goal"), "目的", 4000)
    if not goal:
        raise teams.TeamError("依頼書の目的を書いてください")
    parts = []
    for key, label in BRIEF_FIELDS:
        value = teams.clean_text(fields.get(key), label, 6000) if fields.get(key) else ""
        if value:
            parts.append(f"## {label}\n{value}")
    return "\n\n".join(parts)[:GOAL_MAX]


def create_draft_for_assistant(fields: dict, work_path: str, *, owner_user_id: int = 0,
                               conversation_id: str = "") -> dict:
    """会話の作業場所で、依頼書の下書きのチームを作る（走らせない）。会話と結び付ける（origin）。"""
    text = compose_brief(fields)
    title = teams.clean_line(" ".join(str(fields.get("goal") or "").split())[:teams.NAME_MAX], "チーム名", teams.NAME_MAX)
    origin = {"conversation_id": conversation_id} if conversation_id and CONVERSATION_ID.fullmatch(conversation_id) else {}
    # 同じ会話にまだ始めていない下書きがあれば、新しく作らずに書き直す（2026-11-29 の本番の評価: 依頼書を
    # 直すたびに下書きのチームが増え、どれを任せるのか分かりにくかった）
    if origin:
        current = next((t for t in reversed(teams._load()) if (t.get("origin") or {}).get("conversation_id") == conversation_id  # noqa: SLF001
                        and isinstance(t.get("draft"), dict) and not t.get("leader_run") and not t.get("tasks")), None)
        if current is not None:
            def rewrite(t: dict) -> None:
                t["draft"] = {"text": text, "at": teams._now()}  # noqa: SLF001
                t["name"] = title
                leader_mcp.add_timeline(t, "progress", "AI アシスタントが依頼書の下書きを書き直しました（利用者の確認を待っています）")

            leader_mcp._mutate(current["id"], rewrite)  # noqa: SLF001
            return leader_mcp._read(current["id"])  # noqa: SLF001
    team = teams.create_team(title, workdir_path=work_path, created_by="assistant", owner_user_id=owner_user_id)

    def save(t: dict) -> None:
        t["draft"] = {"text": text, "at": teams._now()}  # noqa: SLF001
        if origin:
            t["origin"] = origin
        leader_mcp.add_timeline(t, "progress", "AI アシスタントが依頼書の下書きを作りました（利用者の確認を待っています）")

    leader_mcp._mutate(team["id"], save)  # noqa: SLF001
    return leader_mcp._read(team["id"])  # noqa: SLF001


def start_draft(team_id: str, text: object = None) -> dict:
    """利用者が下書きを確かめて「この内容で任せる」を押した。直した文があればそれで始める。"""
    team = leader_mcp._read(team_id)  # noqa: SLF001
    draft = team.get("draft")
    if not isinstance(draft, dict):
        raise teams.TeamError("このチームに依頼書の下書きはありません", 409)
    body = text if isinstance(text, str) and text.strip() else draft.get("text")
    started = start(team_id, body)

    def clear(t: dict) -> None:
        t.pop("draft", None)

    leader_mcp._mutate(team_id, clear)  # noqa: SLF001
    return {**started, "draft": None}


def discard_draft(team_id: str) -> dict:
    """下書きのまま「やめる」。一度も走っていないチームだけを消す（作業場所は会話のものなので消さない）。"""
    team = leader_mcp._read(team_id)  # noqa: SLF001
    if not isinstance(team.get("draft"), dict) or team.get("leader_run") or team.get("tasks"):
        raise teams.TeamError("下書きのチームではありません", 409)
    return teams.delete_team(team_id)


def close(team_id: str, summary: str, *, landed: bool = False) -> dict:
    """チームを「完了」にして閉じる（外で引き取って仕上げたチームなど）。走っているチームリーダーは先に止める。
    残った待ち・止まった仕事は取り下げる。2026-11-28: Claude が引き取って仕上げたチームが「止まった」のまま残っていた。"""
    text = teams.clean_text(summary, "まとめ", teams.TEXT_MAX) or "完了にしました"
    # 走っているリーダー・担い手の実行は、閉じる前に止める（既存の stop と stop_run を使い回す）。
    # 2026-11-29 本番: 閉じても担い手の実行（箱の podman）が止まらず動き続け、手で止めた（docs/ISSUES.md）。
    stop(team_id)
    if not team_runner.stop_team_and_wait(team_id):
        raise teams.TeamError("走っている実行が止まりませんでした。少し待ってからもう一度閉じてください", 409)
    with teams._lock:  # noqa: SLF001
        team = teams._find_team(teams._load(), team_id)  # noqa: SLF001
        if (team.get("leader_run") or {}).get("status") == "running":
            raise teams.TeamError("チームリーダーが走っています。先に止めてください", 409)

    def save(team: dict) -> None:
        run = team.setdefault("leader_run", {})
        run.update({"status": "done", "ended_at": teams._now(), "reason": ""})  # noqa: SLF001
        run["finish"] = {"summary": text, "outcome": "done", "at": teams._now()}  # noqa: SLF001
        left = leader_mcp.drop_tasks(team, None, "チームを完了にしたとき残っていた", "利用者")
        # 結果は画面が読む形（summary・remaining・usage など）を必ずそろえる。チームリーダーの finish が無いまま閉じた
        # チーム（Claude が引き取ったもの）で result が {landed} だけになり、画面が落ちた（2026-11-28 利用者の報告）
        team["result"] = teams.result_shape({**(team.get("result") or {}), "summary": text, "outcome": "done"}, team)
        if landed:   # 外（GitHub の PR など）で元のブランチへ取り込み済み。画面は「取り込み済み」と言う
            team["result"].update({"landed": True, "can_land": False, "landed_outside": True})
        leader_mcp.add_timeline(team, "finish", "完了: " + text[:150] + (f"（残りの仕事 {len(left)} 件を取り下げ）" if left else ""))

    leader_mcp._mutate(team_id, save)  # noqa: SLF001
    release_worktrees(team_id)
    return leader_mcp._read(team_id)  # noqa: SLF001


def stop(team_id: str) -> bool:
    """チームリーダー（と走っている仕事）を止める。

    印（stop_requested）を先に板へ残す: 止めた直後に ControlDeck が再起動しても、自動の再開で
    利用者が止めたはずのものが動き出さないように（brief D・2026-11-28）。"""
    teams.refuse_remote(teams._find_team(teams._load(), team_id))  # noqa: SLF001

    def mark(team: dict) -> None:
        if isinstance(team.get("leader_run"), dict):
            team["leader_run"]["stop_requested"] = True

    try:
        leader_mcp._mutate(team_id, mark)  # noqa: SLF001
    except leader_mcp.ToolError:
        pass
    stopped = team_runner.stop_run(team_id, 0)
    if not stopped and not team_runner.is_active(team_id, 0):
        # 実行が無いのに記録だけ「実行中」のもの（再起動の直後・実行のスレッドが先に落ちた）は、記録を止めたにする。
        # 2026-11-29: 会話から「止めて」と頼んでも running のまま抜けられなかった（試験で見つけた）。
        def settle(team: dict) -> None:
            run = team.get("leader_run")
            if isinstance(run, dict) and run.get("status") == "running":
                run.update({"status": "stopped", "ended_at": teams._now(), "reason": "利用者が止めました"})  # noqa: SLF001
                run.pop("stop_requested", None)
                leader_mcp.add_timeline(team, "stop", "利用者が止めました")

        try:
            leader_mcp._mutate(team_id, settle)  # noqa: SLF001
        except leader_mcp.ToolError:
            pass
        return True
    return stopped


def land(team_id: str) -> dict:
    """「取り込む」: チームのブランチを元のブランチへ（元から git の作業場所だけ）。"""
    with teams._lock:  # noqa: SLF001
        team = teams._find_team(teams._load(), team_id)  # noqa: SLF001
        result = team.get("result")
        info = team.get("git") or {}
        path = str(team.get("workdir") or "")
    if not isinstance(result, dict) or not result.get("can_land") or result.get("landed"):
        raise teams.TeamError("取り込めるチームのブランチがありません（元から git の作業場所で、完了した結果だけ）", 409)
    with leader_mcp._git_lock:  # noqa: SLF001
        done = team_git.land(path, info)
    if not done["ok"]:
        raise teams.TeamError(done["message"], 409)

    def save(t: dict) -> None:
        t["result"]["landed"] = True
        t["result"]["can_land"] = False
        leader_mcp.add_timeline(t, "land", "チームのブランチを元のブランチへ取り込みました")

    leader_mcp._mutate(team_id, save)  # noqa: SLF001
    return leader_mcp._read(team_id)  # noqa: SLF001


def _planned_update_restart(now: float | None = None) -> bool:
    """直前の再起動が本体の更新か（app.maintenance.restarts）。更新の再起動は自動の再開の回数に数えない。"""
    from app.maintenance.restarts import planned_update_restart

    return planned_update_restart(now)


def recover_interrupted() -> dict:
    """ControlDeck の起動時: 再起動で中断されたチームリーダーを記録し、自動で続きから再開する（brief D・2026-11-28）。

    - running のままプロセスが無いものを interrupted にする（画面の「再開」でも続けられる）。
    - チームの設定 auto_resume（既定入）なら resume と同じ道で続きから。1 時間に 6 回まで（teams.json へ永続）。
      超えたら failed にして通知（連続失敗で止める）。利用者が止めたもの（stop_requested）は再開しない。
    - 返り値: {"leaders", "resumed", "capped", "stopped"}（集計。見張りの loop のログ・試験で使う）。
    """
    out = {"leaders": 0, "resumed": 0, "capped": 0, "stopped": 0}
    notify_capped: list[dict] = []
    planned_update = _planned_update_restart()
    with teams._lock:  # noqa: SLF001
        all_teams = teams._load()  # noqa: SLF001
        for team in teams.here(all_teams):
            run = team.get("leader_run")
            if not (isinstance(run, dict) and run.get("status") == "running") or team_runner.is_active(team["id"], 0):
                continue
            out["leaders"] += 1
            if run.pop("stop_requested", None):  # 利用者が止めた → 再開しない
                run.update({"status": "stopped", "ended_at": teams._now(), "reason": "利用者が止めました"})  # noqa: SLF001
                leader_mcp.add_timeline(team, "stop", "利用者が止めたので、再起動後も自動では再開しません")
                out["stopped"] += 1
                continue
            run.update({"status": "interrupted", "ended_at": teams._now(),  # noqa: SLF001
                        "reason": "AONEXIS の再起動で中断されました"})
            leader_mcp.add_timeline(team, "stop", "AONEXIS の再起動でチームリーダーが中断されました")
            if team.get("auto_resume", True) is False:
                continue
            log = [row for row in team.get("auto_resume_log", []) if isinstance(row, dict)]
            now = time.time()
            # 更新の再起動（計画どおり）は回数に数えない（落ちて繰り返す再起動だけを数える）
            planned = planned_update if planned_update is not None else False
            recent = sum(1 for row in log if now - float(row.get("at") or 0) < AUTO_RESUME_WINDOW and not row.get("planned"))
            if recent >= AUTO_RESUME_MAX:
                run.update({"status": "failed", "reason": f"自動で再開できる回数の上限（{AUTO_RESUME_WINDOW // 60} 分で {AUTO_RESUME_MAX} 回）に達しました"})  # noqa: SLF001
                leader_mcp.add_timeline(team, "stop", f"再起動からの自動再開が続いたので止めました（{AUTO_RESUME_WINDOW // 60} 分で {AUTO_RESUME_MAX} 回）")
                out["capped"] += 1
                if team.get("notify", True) is not False:
                    notify_capped.append({"title": "Nexarch", "notify_kind": "team_finish", "team": team["id"],
                                          "message": f"Nexarch: チーム『{team['name'][:40]}』のチームリーダーが再起動後に続けて止まるので、自動の再開をやめました（結果を見てください）"})
                continue
            log.append({"at": now, **({"planned": True} if planned else {})})
            del log[:-20]
            team["auto_resume_log"] = log
            run["startup_pending"] = True  # 排他の外で resume する（下）
            leader_mcp.add_timeline(team, "resume", "本体の更新で再起動したので、自動で再開します" if planned
                                    else f"再起動があったので自動で再開します（{AUTO_RESUME_WINDOW // 60} 分で {AUTO_RESUME_MAX} 回のうち {recent + 1} 回目）")
            out["resumed"] += 1
        if out["leaders"]:
            teams._save(all_teams)  # noqa: SLF001
    # 再開は排他の外で（resume が板を読み書きし、実行のスレッドも始まる）
    for team in teams.here(teams._load()):  # noqa: SLF001
        run = team.get("leader_run") or {}
        if not run.pop("startup_pending", None):
            continue
        try:
            resume(team["id"])
        except teams.TeamError as exc:
            logger.info("中断したチームリーダーを自動で再開できませんでした（画面の「再開」で続けられます）: %s", exc)
    if notify_capped:
        team_runner._notify(notify_capped)  # noqa: SLF001
    return out


def resume(team_id: str) -> dict:
    """止まったチームリーダーを、今の状態（team_status）から再開する。"""
    team = leader_mcp._read(team_id)  # noqa: SLF001
    run = team.get("leader_run") or {}
    if run.get("status") == "running":
        raise teams.TeamError("チームリーダーは実行中です", 409)
    # 依頼の本文だけを渡す。以前は goal（資料の一覧つき）に再開の 1 行を足して start へ渡し、それが goal・依頼の履歴に
    # 保存されたので、再開のたびに 1 行ずつ（資料があれば一覧も）積み重なった（2026-12-04 利用者の画面で 10 回以上）。
    goal = request_text(str(run.get("goal") or ""))
    if not goal:
        raise teams.TeamError("再開する依頼がありません", 409)
    return start(team_id, goal, resume=True)
