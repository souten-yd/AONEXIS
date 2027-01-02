from __future__ import annotations

import asyncio
import logging
import re
import time
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.addon_runtime import grants as runtime_grants
from app.addons import desk_marks, execution, inbox, machine_tools, ops_tools, registry, tokens, work_tools
from app.addons.ops_tools import (  # noqa: F401 — *_TOOL は route_map / route_verify が vars() で拾う
    OPS_ADDON_UPDATE_TOOL, OPS_ADDONS_TOOL, OPS_BACKUP_CREATE_TOOL, OPS_BACKUP_LIST_TOOL, OPS_CONFIG_READ_TOOL, OPS_GIT_TOOL,
    OPS_HEALTH_TOOL, OPS_HISTORY_TOOL, OPS_JOB_CANCEL_TOOL, OPS_JOBS_TOOL, OPS_LOGS_TOOL, OPS_RESOURCES_TOOL, OPS_RESTART_TOOL,
    OPS_ROLLBACK_TOOL, OPS_RUNTIME_START_TOOL, OPS_RUNTIME_STOP_TOOL, OPS_RUNTIMES_TOOL, OPS_STATUS_TOOL, OPS_UNIT_START_TOOL,
    OPS_UNIT_STOP_TOOL, OPS_UPDATE_TOOL,
)
from app.audit import service as audit
from app.database import get_db
from app.board import tools as board_tools
from app.knowledge import noesis_tools, patent_tools
from app.knowledge import research as research_store
from app.models import User
from app.platforms import host
from app.project_lab import cast_tools
from app.project_lab import service as project_lab
from app.security.deps import user_permissions
from app.skills import serve as skill_serve

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/addons/agent-mcp", tags=["addons"])
MCP_TOKEN_TTL_SECONDS = 8 * 60 * 60
# OpenCode 側が 1 コールを待つ長さ（ミリ秒）。bridge の待ちに合わせる。
#
# 135 秒だった。当時の bridge が 130 秒で切っていたので、その少し外側という
# 意味だった。bridge を「host が返すまで待つ」へ変えた後もここが残り、client
# 側だけが先に切っていた。実測: 45 秒の曲の生成に 98〜127 秒かかり、
# エージェントは "MCP request timeout" として失敗を受け取りながら、
# SonicForge 側では曲が出来上がっていた。
#
# 終わりを決めるのは host である（wait_agent_tool_job は進捗が止まったときだけ
# 打ち切る）。client はその答えを待つ側なので、正常な処理時間で切らない。
MCP_CLIENT_TIMEOUT_MS = 3_600_000
_SUBJECT = re.compile(r"^opencode:[A-Za-z0-9_-]{1,64}$")
PROJECT_OUTPUT_GRANT_TOOL = "control_deck.project_output_grant"
_OUTPUT_CAPABILITIES = {"projects.pick", "files.export"}
# 逆向きの入口。project の中の file を add-on に「読ませる」ための grant を作る。
#
# 生成された物を参照にするのは出来ていたが、利用者が project へ置いた絵——下描き、
# 既存のキャラ表、UI の当たり——を渡す道が無かった。add-on の取り込み口は Host の
# 画面からしか届かず、agent からは手が出せない。
PROJECT_INPUT_GRANT_TOOL = "control_deck.project_input_grant"
_INPUT_CAPABILITIES = {"projects.pick", "files.pick"}
# Project Lab「声と立ち絵」の道具（project_lab/cast_tools.py）。プロジェクトは token の claims から決める。
CAST_IMPORT_TOOL, CAST_STATUS_TOOL, CAST_REQUEST_TOOL, CAST_LINES_TOOL = (
    cast_tools.IMPORT_TOOL, cast_tools.STATUS_TOOL, cast_tools.REQUEST_TOOL, cast_tools.LINES_TOOL)      # route_map・route_verify が *_TOOL を拾う
CAST_TOOLS = cast_tools.TOOLS
WORK_RUN_TOOL, WORK_STATUS_TOOL = work_tools.TOOLS      # 同じく、route_map・route_verify が拾う
MACHINE_FILES_TOOL = machine_tools.TOOL
# 一覧から外した契約を取りに来るための道具。
#
# 一覧に全部の契約を載せると、使わない道具のぶんまで毎ターン払うことになる。
# 名前と説明だけを載せ、schema は使うと決めてから取らせる。
CONTRACT_TOOL = "control_deck.tool_contract"
# 作業の結果（UI 検証・精密調査・レビュー）を ControlDeck へ渡す道具。画面はこれを
# 幅ごとの写真・指摘・根拠の一覧として出す。自由形式の文章だと画面が読み取れない。
REPORT_TOOL = "control_deck.report"
# ControlDeck の Deep Research を OpenCode から呼ぶ道具。既定はローカル（コード・RAG）だけ。
RESEARCH_TOOL = "control_deck.research"
UI_CHECK_TOOL = "control_deck.ui_check"


def _research_tool() -> dict[str, Any] | None:
    from app.integrations.opencode import provider as opencode
    from app.integrations.opencode.research import RESEARCH_SCHEMA, allowed_sources

    settings = opencode.get_settings()
    if not settings.get("research_tool"):
        return None
    reach = "Web・GitHub・論文も使える" if "web" in allowed_sources(settings) else "このプロジェクトのコードと RAG だけを調べる（外部へ問い合わせない）"
    return {
        "name": RESEARCH_TOOL,
        "description": (
            "根拠付きの精密調査（AONEXIS の Deep Research）。計画→検索→再評価→反証→引用検証を繰り返し、"
            f"出典付きのレポートを返す。{reach}。数分かかる。結果は AONEXIS の画面にも残る。"
        ),
        "inputSchema": execution.model_facing_schema(RESEARCH_SCHEMA),
    }


SANDBOX_HEADER = "x-control-deck-sandbox"
_BOX_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")


def ops_level(request: Request, permissions: set[str], claims: dict[str, Any]) -> str:
    """本番の道具（ops_*）の段階。"write"（読む + 操作）・"read"（読むだけ）・""（使えない）。
    3 つ全部が要る: settings.manage を持つ利用者のトークン・AI チームの担い手ではない・capability `ops` / `ops_read` を持つ箱から中継経由で来た。
    箱の名前は中継が付ける頭（箱からは付けられない）。箱が見つからない・改ざんなら断る。"""
    if "settings.manage" not in permissions or worker_scope(claims) is not None:
        return ""
    name = request.headers.get(SANDBOX_HEADER, "")
    if not _BOX_NAME.fullmatch(name):
        return ""
    # 箱の名前の頭だけでは信じない（同じ機械で管理者の MCP の token を持つ別のもの、例えば AI アシスタントの OpenCode が
    # 頭を偽れる）。中継の token はその箱の名前で発行される（sandbox.py: issue_opencode_token(..., f"sandbox-{name}")）ので、
    # token の持ち主と頭の箱が同じときだけ通す（2026-11-29 Claude のレビュー）。
    if str((claims or {}).get("sub") or "") != f"opencode:sandbox-{name}":
        return ""
    from app.maintenance import sandbox

    try:
        return sandbox.ops_level(sandbox.load(name).capabilities)
    except Exception:  # noqa: BLE001 — 箱を確かめられないときは出さない（安全側）
        return ""


def ops_allowed(request: Request, permissions: set[str], claims: dict[str, Any]) -> bool:
    return bool(ops_level(request, permissions, claims))


def ops_tool_allowed(level: str, name: str) -> bool:
    """段階 level の箱がこの道具を使ってよいか。読むだけの箱は状態を変えない道具だけ。"""
    return name in ops_tools.OPS_TOOLS if level == "write" else name in ops_tools.READ_TOOLS if level == "read" else False


# AI アシスタントの会話と Nexarch の AI チームの間の口（T3c・CT1 2026-11-29）。
# 依頼書の下書きを作る（走らせない。利用者が会話の画面で確かめて始める）・状態・結果と差分・伝言/回答/追加の依頼・
# 止める/続ける・仕事ごとの操作・取り込みと閉じる（confirmed_by_user の 2 段）・チームの設定と役割（同じ 2 段）。
# Nexarch の画面と同じ関数を呼ぶので、どちらで操作しても同じ状態（正本は data/ai-commander/teams.json）。
NEXARCH_REQUEST_TOOL = "control_deck.nexarch_team_request"
NEXARCH_STATUS_TOOL = "control_deck.nexarch_team_status"
NEXARCH_RESULT_TOOL = "control_deck.nexarch_team_result"
NEXARCH_MESSAGE_TOOL = "control_deck.nexarch_team_message"
NEXARCH_LIST_TOOL = "control_deck.nexarch_team_list"
NEXARCH_CONTROL_TOOL = "control_deck.nexarch_team_control"
# 仕事ごとの操作（画面の仕事のカードの「もう一度・取り下げ・止める・担い手を替える」とリーダーの fix_checks）と、
# 結果の取り込み・チームを閉じる（画面の「取り込む」「完了にする」）。2026-11-29 利用者「AI アシスタントから全ての状態に
# アクセスでき、管理できるように」。処理は既存の関数（leader_mcp・team_roles・team_leader）を呼ぶだけ。
NEXARCH_TASK_TOOL = "control_deck.nexarch_team_task"
NEXARCH_FINISH_TOOL = "control_deck.nexarch_team_finish"
# 役割の担い手の変更（司令塔の鍵は確認なし。会話の鍵は利用者の確認つき。2026-12-20 利用者「ネクサークは AI アシスタントで
# 全ての制御ができるか」で司令塔だけをやめた。守りの検査 local_only・箱の外・OpenCode をリーダーにしない、は同じ関数で効く）
NEXARCH_ROLES_TOOL = "control_deck.nexarch_team_roles"
# チームの設定（自走度・並列と上限・通知・local_only・data_class など）・リーダーのモデル・メンバー。画面の
# PUT /teams/{id}・/leader・/members・/notify と同じ関数（teams.update_team・set_leader・set_members）。2026-12-20
NEXARCH_SETTINGS_TOOL = "control_deck.nexarch_team_settings"
NEXARCH_TOOLS = (NEXARCH_REQUEST_TOOL, NEXARCH_STATUS_TOOL, NEXARCH_RESULT_TOOL, NEXARCH_MESSAGE_TOOL,
                 NEXARCH_LIST_TOOL, NEXARCH_CONTROL_TOOL, NEXARCH_TASK_TOOL, NEXARCH_FINISH_TOOL,
                 NEXARCH_ROLES_TOOL, NEXARCH_SETTINGS_TOOL)
# 司令塔の鍵が使える Nexarch の道具（会話の道具と同じ。司令塔は確認なし・作業場所を自分で渡せる）
NEXARCH_ORCHESTRATOR_TOOLS = NEXARCH_TOOLS
# 監査に残す（状態を変える）道具
NEXARCH_MUTATING_TOOLS = (NEXARCH_MESSAGE_TOOL, NEXARCH_CONTROL_TOOL, NEXARCH_TASK_TOOL, NEXARCH_FINISH_TOOL,
                          NEXARCH_ROLES_TOOL, NEXARCH_SETTINGS_TOOL)
# 設定の道具が受ける項目（画面の _TeamUpdate から、fallback・runpod（費用が動く）を除いたもの）
SETTINGS_KEYS = ("name", "brief", "reset_before_dispatch", "on_limit", "max_parallel", "local_parallel", "auto_run",
                 "git_init", "web_research", "notify", "local_only", "auto_resume", "data_class", "autonomy",
                 "opencode_egress", "swarm", "swarm_max", "swarm_day_tokens", "swarm_task_tokens", "reset")
_TEAM_ID = {"type": "string", "pattern": "^t[0-9a-f]{8}$"}

# スウォーム（チームの設定 swarm が入のときだけ、チームの担い手の token にだけ出す。docs/PLAN-nexarch-team.md「スウォーム」）
TEAM_SPLIT_TOOL = "control_deck.team_split_task"
TEAM_HANDOFF_TOOL = "control_deck.team_handoff"
SWARM_TOOLS = (TEAM_SPLIT_TOOL, TEAM_HANDOFF_TOOL)


def _swarm_tools(scope: dict | None) -> list[dict[str, Any]]:
    if not scope:
        return []
    from app.commander import leader_mcp, team_swarm

    try:
        if not team_swarm.enabled(leader_mcp._read(scope["team"])):  # noqa: SLF001
            return []
    except leader_mcp.ToolError:
        return []
    return [
        {"name": TEAM_SPLIT_TOOL,
         "description": ("自分の仕事が大きいとき、小さな仕事に分けて板へ出す（分けられるのは深さ 2・1 回 8 個まで）。"
                         "depends_on は先に書いた子の id。子は依存が済んだものから別の担い手が進め、全部済むと親の仕事が「統合」として戻ってくる。"
                         "呼んだら、自分の仕事はそこで終えて 5 行で報告する（子の中身は自分でやらない）。"),
         "inputSchema": {"type": "object", "additionalProperties": False, "required": ["children"], "properties": {"children": {
             "type": "array", "minItems": 1, "maxItems": 8, "items": {
                 "type": "object", "additionalProperties": False, "required": ["id", "title", "instructions"], "properties": {
                     "id": {"type": "string", "maxLength": 24}, "title": {"type": "string", "maxLength": 120},
                     "instructions": {"type": "string", "maxLength": 4000, "description": "子の担い手への指示（目的・受け入れ条件）"},
                     "files": {"type": "array", "items": {"type": "string"}, "description": "担当ファイル（重なる仕事は同時に走らない）"},
                     "depends_on": {"type": "array", "items": {"type": "string"}, "description": "先に終わらせる子の id（先に書いたものだけ）"},
                     "tier": {"type": "string", "enum": ["explore", "implement", "review", "hard"]}}}}}}},
        {"name": TEAM_HANDOFF_TOOL,
         "description": ("次の役割（explore→implement→review のように）へ成果と引き継ぎの本文を渡す。受け取った担い手が新しい仕事として始める"
                         "（読むだけの役割は、自分が書いた worktree をそのまま読む）。リーダーには知らせるだけ。呼んだら自分の仕事を終えて報告する。"
                         "連なりは 6 回まで・同じ役割へ戻せるのは 2 回まで。"),
         "inputSchema": {"type": "object", "additionalProperties": False, "required": ["to", "handoff"], "properties": {
             "to": {"type": "string", "enum": ["explore", "implement", "review", "hard"]},
             "handoff": {"type": "string", "maxLength": 4000, "description": "分かったこと・やったこと・次にやってほしいこと"},
             "title": {"type": "string", "maxLength": 120}}}},
    ]


def _run_swarm_tool(name: str, arguments: dict[str, Any], scope: dict) -> dict:
    from app.commander import teams, team_dispatch, team_swarm

    try:
        if name == TEAM_SPLIT_TOOL:
            if set(arguments) != {"children"}:
                raise HTTPException(status_code=422, detail="children だけを渡してください")
            out = team_swarm.split_task(scope["team"], scope["task"], arguments["children"])
        else:
            if not set(arguments) <= {"to", "handoff", "title"} or not {"to", "handoff"} <= set(arguments):
                raise HTTPException(status_code=422, detail="to・handoff（と title）だけを渡してください")
            out = team_swarm.handoff_task(scope["team"], scope["task"], arguments["to"], arguments["handoff"], arguments.get("title") or "")
    except teams.TeamError as exc:
        raise HTTPException(status_code=getattr(exc, "status_code", 400), detail=str(exc)) from exc
    team_dispatch.kick(scope["team"])   # 空きがあれば、すぐ配る
    return out


def _nexarch_tools(project_id: object, permissions: set[str], *, orchestrator: bool = False) -> list[dict[str, Any]]:
    # 会話（Project Lab のプロジェクト）に結びつく鍵か、司令塔の鍵だけ。司令塔は作業場所を自分で渡す（画面の「作業場所を選んで頼む」と同じ道）
    if (not isinstance(project_id, str) and not orchestrator) or "terminal.use" not in permissions:
        return []
    text = lambda limit, desc: {"type": "string", "maxLength": limit, "description": desc}  # noqa: E731
    tools = [
        {"name": NEXARCH_REQUEST_TOOL,
         "description": ("Nexarch の AI チーム（チームリーダーが調べ・計画し・担い手へ振り・評価・統合・試験する）への依頼書の下書きを作る。"
                         "この会話で話して決めたことを、一文に潰さず欄ごとに書く。チームは**まだ走らない**: 利用者が会話の画面のカードで"
                         "読んで直し「この内容で任せる」を押すと始まる。利用者が『チームに任せる』と言ったときに使う。"
                         "返り値の team_id で nexarch_team_status を引く。"),
         "inputSchema": {"type": "object", "additionalProperties": False, "required": ["goal"], "properties": {
             "goal": {"type": "string", "minLength": 1, "maxLength": 4000, "description": "目的（何を作る・直すか。1〜数行）"},
             "background": text(6000, "背景・会話で決めたこと（方針・選んだ案と理由・参考にするファイル）"),
             "acceptance": text(6000, "受け入れ条件（何が通れば完了か。試験・画面・数値）"),
             "out_of_scope": text(3000, "やらないこと"),
             "constraints": text(3000, "守ること（触らないファイル・外部取得の禁止・互換など）")}}},
        {"name": NEXARCH_STATUS_TOOL,
         "description": ("頼んだチームの状態: 下書きか・計画・仕事ごとの状態・最近の出来事・待っている質問（id つき）・結果・使用量。"
                         "利用者に進み具合を説明するときに使う。"),
         "inputSchema": {"type": "object", "additionalProperties": False, "required": ["team_id"],
                         "properties": {"team_id": _TEAM_ID}}},
        {"name": NEXARCH_RESULT_TOOL,
         "description": ("チームの結果の中身: まとめ・変更したファイルの一覧（増減の行数）。path を渡すと、そのファイルの差分"
                         "（元のブランチから・一覧にあるファイルだけ）。利用者に何を変えたかを説明するときに使う。"),
         "inputSchema": {"type": "object", "additionalProperties": False, "required": ["team_id"],
                         "properties": {"team_id": _TEAM_ID, "path": {"type": "string", "maxLength": 400}}}},
        {"name": NEXARCH_MESSAGE_TOOL,
         "description": ("チームへ伝える。kind=note: 走っているチームリーダーへの伝言（次の確認で読む）。"
                         "kind=answer: チームの質問（question_id）への回答。kind=request: 終わったチームへの追加・修正の依頼（続きとして走る）。"
                         "answer と request は、利用者がこの会話でそう言ったときだけ、利用者の言ったとおりに送る（自分で決めて答えない）。"),
         "inputSchema": {"type": "object", "additionalProperties": False, "required": ["team_id", "kind", "text"], "properties": {
             "team_id": _TEAM_ID, "kind": {"type": "string", "enum": ["note", "answer", "request"]},
             "text": {"type": "string", "minLength": 1, "maxLength": 4000},
             "question_id": {"type": "string", "maxLength": 40}}}},
        {"name": NEXARCH_LIST_TOOL,
         "description": ("チームの一覧: この会話から頼んだチーム（in_this_conversation）と、この利用者の最近のチーム。"
                         "team_id を見失ったとき・利用者が「前のチーム」「あのチーム」と言ったときに最初に使う。"),
         "inputSchema": {"type": "object", "additionalProperties": False, "properties": {}}},
        {"name": NEXARCH_CONTROL_TOOL,
         "description": ("チームリーダーを止める（stop・走っている仕事も止まる。再起動しても勝手に動かない）・止まったものを"
                         "今の状態から続ける（resume）。利用者がこの会話で止めて・続けてと言ったときだけ使う。"),
         "inputSchema": {"type": "object", "additionalProperties": False, "required": ["team_id", "action"], "properties": {
             "team_id": _TEAM_ID, "action": {"type": "string", "enum": ["stop", "resume"]}}}},
        {"name": NEXARCH_TASK_TOOL,
         "description": ("チームの仕事（task_id は nexarch_team_status の tasks[].id）を 1 つずつ扱う。止まった・やり直したい仕事に使う。"
                         "action=redo: note（指摘・指示）つきでもう一度やらせる。drop: 取り下げる（reason）。"
                         "fix_checks: 確認のコマンド（checks・1 行ずつ）を直して確かめ直す（blocked_reason が check_command_error・same_failure の仕事や確認待ちの仕事）。"
                         "コマンドはこの機械の上でそのまま動くので、confirmed_by_user を付けない呼び出しは何も変えず、動くコマンドだけ返す。"
                         "利用者へそれを見せて、はっきり頼まれた後にだけ confirmed_by_user=true で呼ぶ。"
                         "candidates: 担い手の候補の一覧（choice_id）。reassign: 候補の choice_id の担い手へ替えて再開（止まった仕事だけ）。"
                         "stop: 走っている実行を止める。状態に合わない操作は 409 で断る。利用者がこの会話で頼んだことだけ行う。"),
         "inputSchema": {"type": "object", "additionalProperties": False, "required": ["team_id", "action"], "properties": {
             "team_id": _TEAM_ID,
             "action": {"type": "string", "enum": ["redo", "drop", "fix_checks", "candidates", "reassign", "stop"]},
             "task_id": {"type": "integer", "minimum": 1},
             "note": text(4000, "redo の指示"), "reason": text(200, "drop の理由"),
             "checks": {"type": "array", "maxItems": 8, "items": {"type": "string", "maxLength": 300}},
             "confirmed_by_user": {"type": "boolean", "description": "fix_checks だけ"},
             "choice_id": text(200, "reassign の担い手（candidates の choice_id）")}}},
        {"name": NEXARCH_FINISH_TOOL,
         "description": ("チームの結果を元のブランチへ取り込む（land）・チームを完了にして閉じる（close・残った仕事は取り下げ）。"
                         "どちらも戻しにくいので、confirmed_by_user を付けない呼び出しは何も変えず、内容（変更ファイル数・残る仕事）だけ返す。"
                         "利用者へそれを見せて、利用者がこの会話ではっきり「取り込んで」「閉じて」と言った後にだけ confirmed_by_user=true で呼ぶ。"
                         "close の summary は完了のまとめ。外（PR など）で取り込み済みなら landed_outside=true。"),
         "inputSchema": {"type": "object", "additionalProperties": False, "required": ["team_id", "action"], "properties": {
             "team_id": _TEAM_ID, "action": {"type": "string", "enum": ["land", "close"]},
             "confirmed_by_user": {"type": "boolean"}, "summary": text(4000, "close のまとめ"),
             "landed_outside": {"type": "boolean"}}}},
    ]
    if orchestrator:    # 司令塔だけ: 依頼の役割の上書き・資料・local_only（役割の変更と設定の道具は全員）
        _ep = {"type": "object", "description": "担い手 {cli, account, model, effort}（kind は headless）"}
        tools[0]["inputSchema"]["properties"]["roles"] = {
            "type": "array", "maxItems": 8, "description": (
                "役ごとの担い手の上書き（このチームだけ。既定の割り当て・他のチームは変わらない）。書いていない役・欄は既定のまま。"
                "新しい name は書ける役の新設。explore・review は読むだけのまま"),
            "items": {"type": "object", "additionalProperties": False, "required": ["name"], "properties": {
                "name": {"type": "string", "maxLength": 20}, "primary": _ep, "secondary": {"type": "array", "maxItems": 3, "items": _ep},
                "count": {"type": "integer", "minimum": 1, "maximum": 4}, "note": text(200, "役の説明")}}}
        tools[0]["inputSchema"]["properties"]["inputs"] = {
            "type": "array", "maxItems": 20, "items": {"type": "string", "maxLength": 4096}, "description": (
                "チーム全員へ渡す参考の資料（ホスト上のファイルかフォルダの絶対パス・合計 200MB・1000 ファイルまで）。"
                "Git に入れない私物の絵などはこれで渡す。保管へ写され、担い手の箱では /team-inputs（読むだけ）に見える。"
                "許す場所は作業場所の許可の範囲と data の chat-uploads などだけ。鍵・設定・秘密の置き場は断る。"
                "守る資料（規格・非公開の特許）は local_only=true のチームにだけ渡せる")}
        tools[0]["inputSchema"]["properties"]["local_only"] = {
            "type": "boolean", "description": "ローカル LLM だけのチームにする（守る資料を inputs に渡すとき）"}
    _ep = {"type": "object", "description": "担い手 {cli, account, model, effort}（kind は headless）"}
    tools.append({"name": NEXARCH_ROLES_TOOL, "description": (
        "走っているチームの役割の担い手を変える（changes は 1〜6 件）。op=set_primary（role のプライマリを endpoint に入れ替え）・"
        "add_secondary（セカンダリへ足す）・add_role（書ける役を新設）。explore・review を書ける役にする変更はできない。"
        "利用者が頼んだときだけ使う。まず confirmed_by_user なしで呼ぶと何も変えず、変わる内容だけ返すので、利用者へ見せて"
        "はっきり頼まれた後にだけ confirmed_by_user=true で呼ぶ。変更は監査に残る。"),
        "inputSchema": {"type": "object", "additionalProperties": False, "required": ["team_id", "changes"], "properties": {
            "team_id": _TEAM_ID, "confirmed_by_user": {"type": "boolean"},
            "changes": {"type": "array", "minItems": 1, "maxItems": 6, "items": {
                "type": "object", "required": ["op", "role"], "properties": {
                    "op": {"type": "string", "enum": ["set_primary", "add_secondary", "add_role"]},
                    "role": {"type": "string", "maxLength": 20}, "endpoint": _ep, "primary": _ep,
                    "secondary": {"type": "array", "maxItems": 3, "items": _ep},
                    "count": {"type": "integer", "minimum": 1, "maximum": 4}, "note": text(200, "役の説明")}}}}}})
    tools.append({"name": NEXARCH_SETTINGS_TOOL, "description": (
        "チームの設定を変える。settings: 自走度 autonomy（high=聞かずに進める・ask=聞く）・並列 max_parallel・local_parallel・"
        "上限で止まったときの on_limit（wait・handoff）・通知 notify・auto_run・auto_resume・git_init・web_research・"
        "local_only（ローカル LLM だけ）・data_class・opencode_egress・swarm と上限・前提 brief・name・reset（既定へ戻す項目の名前）。"
        "leader: チームリーダーのモデル（{cli, account, model, effort}。null で既定へ。OpenCode はリーダーにできない）。"
        "members: メンバー一式。守りの検査（local_only・守る資料・RunPod・箱の外）は画面と同じ関数が行い、断られた理由をそのまま返す。"
        "まず confirmed_by_user なしで呼ぶと何も変えず、変わる内容（今の値→新しい値）だけ返すので、利用者へ見せて、"
        "はっきり頼まれた後にだけ confirmed_by_user=true で呼ぶ。利用者が頼んだ変更だけ行う。"),
        "inputSchema": {"type": "object", "additionalProperties": False, "required": ["team_id"], "properties": {
            "team_id": _TEAM_ID, "confirmed_by_user": {"type": "boolean"},
            "settings": {"type": "object", "additionalProperties": False, "properties": {
                **{k: {"type": "boolean"} for k in ("reset_before_dispatch", "auto_run", "git_init", "web_research", "notify",
                                                   "local_only", "auto_resume", "swarm")},
                "name": {"type": "string", "maxLength": 200}, "brief": {"type": "string", "maxLength": 20000},
                "on_limit": {"type": "string", "enum": ["wait", "handoff"]},
                "autonomy": {"type": "string", "enum": ["high", "ask"]},
                "opencode_egress": {"type": "string", "enum": ["default", "on", "off"]},
                "data_class": {"type": "string", "maxLength": 10},
                "max_parallel": {"type": "integer"}, "local_parallel": {"type": "integer"}, "swarm_max": {"type": "integer"},
                "swarm_day_tokens": {"type": "integer"}, "swarm_task_tokens": {"type": "integer"},
                "reset": {"type": "array", "maxItems": 20, "items": {"type": "string", "maxLength": 40}}}},
            "leader": {"type": ["object", "null"], "description": "チームリーダー {cli, account, model, effort}。null で既定へ戻す"},
            "members": {"type": "array", "maxItems": 50, "items": {"type": "object"}, "description": "メンバー一式（丸ごと置き換え）"}}}})
    return tools


def _conversation_of(claims: dict[str, Any]) -> str:
    """道具の鍵の実行（opencode:<job>）から会話を引く（発言の job_id）。引けなければ空。"""
    job_id = str(claims.get("sub") or "").removeprefix("opencode:")
    if not job_id or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", job_id):
        return ""
    from app.database import SessionLocal
    from app.models import ChatMessage

    try:
        with SessionLocal() as db:
            key = job_id.removeprefix("chat-") if job_id.startswith("chat-") else ""
            if key and re.fullmatch(r"[0-9a-f]{12}", key):
                # AI アシスタントの会話の OpenCode は、プロジェクトと利用者ごとに常駐するサーバー（chat_server）で動き、
                # 鍵の主体は chat-<サーバーの番号>。発言の記録の server_key から、いま生成中の回の会話を引く（無ければ最新）。
                # 2026-11-29 の本番の評価: 発言の job_id で引いていたため、会話から作ったチームの origin が空だった。
                pattern = f'%"server_key": "{key}"%'
                q = db.query(ChatMessage.conversation_id).filter(
                    ChatMessage.role == "assistant", ChatMessage.meta_json.like(pattern))
                row = q.filter(ChatMessage.status == "generating").order_by(ChatMessage.created_at.desc()).first() \
                    or q.order_by(ChatMessage.created_at.desc()).first()
            else:
                row = db.query(ChatMessage.conversation_id).filter(ChatMessage.job_id == job_id).first()
    except Exception:  # noqa: BLE001 - 引けなくてもチームは作る（会話のカードに出ないだけ）
        logger.exception("道具の実行から会話を引けませんでした")
        return ""
    return str(row[0]) if row and row[0] else ""


def _holds(team: dict, owner: object) -> bool:
    """この利用者のチームか。持ち主の記録が無いチームは管理者の物（security/deps.py の sight と同じ決まり）。利用者の付かない呼び出し（司令塔の鍵）は今までどおり。"""
    from app.security import permits

    held = team.get("owner_user_id")
    return held == owner if held else not isinstance(owner, int) or bool(permits.manager(owner))


def _team_for(team_id: object, claims: dict[str, Any]) -> dict:
    """道具が触れるチーム: 番号の形・在ること・この利用者が作ったもの（他の利用者のチームは見せない）。"""
    from app.commander import leader_mcp

    if not isinstance(team_id, str) or not re.fullmatch(r"t[0-9a-f]{8}", team_id):
        raise HTTPException(status_code=422, detail="team_id の形が正しくありません")
    try:
        team = leader_mcp._read(team_id)  # noqa: SLF001
    except leader_mcp.ToolError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    owner = claims.get("actor_user_id")
    if not _holds(team, owner):
        raise HTTPException(status_code=404, detail="そのチームは見つかりません")
    return team


def _task_row(team: dict, task: dict) -> dict:
    """status の仕事 1 行。止まった仕事には理由と確認の失敗の出力の末尾を添える（アシスタントが次の手を選べるように）。"""
    from app.commander import leader_mcp

    row = {"id": task.get("id"), "title": str(task.get("title") or "")[:160], "status": task.get("status"), "tier": task.get("tier") or "",
           "assignee": leader_mcp._assignee(team, task)}  # noqa: SLF001
    if task.get("status") not in ("blocked", "rejected", "review"):
        return row
    row["blocked_reason"] = str(task.get("blocked_reason") or "")
    if row["blocked_reason"]:
        row["blocked_note"] = leader_mcp.BLOCKED_NOTES.get(row["blocked_reason"], "")
    checks = task.get("checks_result") if isinstance(task.get("checks_result"), dict) else {}
    failed = next((r for r in checks.get("results", []) if r.get("exit_code") != 0), None)
    if failed:
        row["failed_check"] = {"cmd": str(failed.get("cmd") or "")[:200], "exit_code": failed.get("exit_code"),
                               "tail": str(failed.get("tail") or "")[-600:]}
    elif task.get("status") == "blocked":
        run = task.get("run") if isinstance(task.get("run"), dict) else {}
        row["tail"] = str(run.get("tail") or "")[-600:]
    return row


def _status_of(team: dict) -> dict:
    from app.commander import leader_mcp

    run = team.get("leader_run") or {}
    result = team.get("result") or {}
    draft = team.get("draft") if isinstance(team.get("draft"), dict) else None
    return {
        "team_id": team["id"], "name": team["name"],
        "state": "draft" if draft else (run.get("status") or ""),
        "draft": draft["text"][:6000] if draft else None,
        "goal": str(run.get("goal") or "")[:600],
        "plan": [{"title": str(p.get("title") or "")[:160], "tier": p.get("tier") or "", "state": p.get("state") or p.get("status") or ""}
                 for p in (team.get("plan") or {}).get("items", [])[:30]] if isinstance(team.get("plan"), dict) else [],
        "tasks": [_task_row(team, t) for t in team.get("tasks", []) if t.get("status") != "dropped"][-30:],
        "progress": [r["text"][:300] for r in team.get("timeline", [])[-10:]],
        "pending_questions": [{"id": q["id"], "question": q["question"], **({"options": q["options"][:8]} if q.get("options") else {})} for q in team.get("questions", []) if q.get("answer") is None],
        "result": {k: result.get(k) for k in ("summary", "outcome", "remaining", "checks", "landed")} if result else None,
        "usage": leader_mcp.usage_total(team),
    }


def _run_nexarch(name: str, arguments: dict[str, Any], claims: dict[str, Any], permissions: set[str]) -> dict:
    """同期の処理（下書きを作る・状態・結果・伝える）。呼び出し側が to_thread へ出す。"""
    from app.commander import team_leader, teams

    project_id = claims.get("project_id")
    if not _nexarch_tools(project_id, permissions, orchestrator=is_orchestrator(claims)):
        raise HTTPException(status_code=404, detail="nexarch toolが見つかりません")
    if name == NEXARCH_REQUEST_TOOL and is_orchestrator(claims):
        # 司令塔（利用者が 2026-12-05 に許可）: 下書きを挟まず、画面の「作業場所を選んで頼む」（POST /teams/auto）と同じ
        # create_and_start で始める。作業場所の検査（許可の範囲・git の作業場）は create_and_start が画面と同じに行う
        allowed = {"goal", "name", "workdir", "roles", "inputs", "local_only"}
        if not set(arguments) <= allowed or not isinstance(arguments.get("goal"), str) or not isinstance(arguments.get("workdir"), str):
            raise HTTPException(status_code=422, detail="司令塔は goal（目的）と workdir（作業場所）を渡してください（name は任意）")
        owner = claims.get("actor_user_id")
        try:
            team = team_leader.create_and_start(arguments["goal"], str(arguments.get("name") or ""), arguments["workdir"],
                                                owner_user_id=owner if isinstance(owner, int) else 0,
                                                roles=arguments.get("roles"), inputs=arguments.get("inputs"),
                                                local_only=arguments.get("local_only") is True)
        except (teams.TeamError, ValueError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return {"team_id": team["id"], "state": "started", "name": team["name"]}
    if name == NEXARCH_REQUEST_TOOL:
        allowed = {"goal", "background", "acceptance", "out_of_scope", "constraints"}
        if not set(arguments) <= allowed or not isinstance(arguments.get("goal"), str):
            raise HTTPException(status_code=422, detail="goal（目的）と、依頼書の欄だけを渡してください")
        try:
            folder = project_lab.resolve_project(str(project_id))
            owner = claims.get("actor_user_id")
            team = team_leader.create_draft_for_assistant(
                arguments, str(folder), owner_user_id=owner if isinstance(owner, int) else 0,
                conversation_id=_conversation_of(claims))
        except (project_lab.ProjectLabError, teams.TeamError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return {"team_id": team["id"], "state": "draft",
                "note": "依頼書の下書きを作りました。利用者が会話の画面のカードで確かめて「この内容で任せる」を押すと始まります。"
                        "利用者にそう伝えてください"}
    if name == NEXARCH_LIST_TOOL:
        if arguments:
            raise HTTPException(status_code=422, detail="引数はありません")
        owner = claims.get("actor_user_id")
        conversation = _conversation_of(claims)
        rows = [t for t in teams.list_teams() if _holds(t, owner)]
        rows.sort(key=lambda t: float(t.get("created_at") or 0), reverse=True)

        def brief(t: dict) -> dict:
            st = _status_of(t)
            return {"team_id": t["id"], "name": t["name"], "state": st["state"],
                    "in_this_conversation": bool(conversation) and (t.get("origin") or {}).get("conversation_id") == conversation,
                    "pending_questions": len(st["pending_questions"]),
                    "last": st["progress"][-1] if st["progress"] else ""}

        mine = [brief(t) for t in rows if conversation and (t.get("origin") or {}).get("conversation_id") == conversation]
        recent = [brief(t) for t in rows[:10] if t["id"] not in {m["team_id"] for m in mine}]
        return {"in_this_conversation": mine, "recent": recent}
    team = _team_for(arguments.get("team_id"), claims)
    if name in (NEXARCH_ROLES_TOOL, NEXARCH_SETTINGS_TOOL) and worker_scope(claims):
        # チームの担い手は自分のチームの設定を触れない（チームリーダーの道具で足りる）
        raise HTTPException(status_code=404, detail="nexarch toolが見つかりません")
    if teams.is_remote(team):       # ほかの機械で動いているチーム: 同じ道具を、動いている機械で行う
        from app.commander import remote_teams

        if remote_teams.goes_there(name, arguments):
            return remote_teams.tool(team, name, arguments, trusted=is_orchestrator(claims))
    return team_tool(team, name, arguments, trusted=is_orchestrator(claims))


def team_tool(team: dict, name: str, arguments: dict[str, Any], *, trusted: bool) -> dict:
    """1 つのチームへの道具。会話・司令塔のほか、ほかの機械から任されたチームへの操作（commander/lent_teams.py）も同じ物を通る。"""
    from app.commander import leader_mcp, team_leader, teams
    from app.project_lab import team_view

    if name == NEXARCH_SETTINGS_TOOL:
        return _nexarch_settings(team, arguments, trusted=trusted)
    if name == NEXARCH_ROLES_TOOL:
        return _nexarch_roles(team, arguments, trusted=trusted)
    if name == NEXARCH_CONTROL_TOOL:
        if set(arguments) != {"team_id", "action"} or arguments.get("action") not in ("stop", "resume"):
            raise HTTPException(status_code=422, detail="action は stop か resume です")
        try:
            if arguments["action"] == "stop":
                stopped = team_leader.stop(team["id"])
                return {"ok": True, "stopped": bool(stopped), "note": "止めました。続けるときは action=resume"}
            if isinstance(team.get("draft"), dict):
                raise HTTPException(status_code=409, detail="まだ下書きです。利用者が会話の画面で「この内容で任せる」を押すと始まります")
            team_leader.resume(team["id"])
            return {"ok": True, "note": "今の状態から続けます"}
        except teams.TeamError as exc:
            raise HTTPException(status_code=getattr(exc, "status_code", 422), detail=str(exc)) from exc
    if name == NEXARCH_TASK_TOOL:
        return _nexarch_task(team, arguments, trusted=trusted)
    if name == NEXARCH_FINISH_TOOL:
        return _nexarch_finish(team, arguments)
    if name == NEXARCH_STATUS_TOOL:
        if set(arguments) != {"team_id"}:
            raise HTTPException(status_code=422, detail="team_id だけを渡してください")
        return _status_of(team)
    if name == NEXARCH_RESULT_TOOL:
        if not set(arguments) <= {"team_id", "path"}:
            raise HTTPException(status_code=422, detail="team_id と path だけを渡してください")
        if arguments.get("path"):
            try:
                return team_view.file_diff_of(team, str(arguments["path"]))
            except KeyError as exc:
                raise HTTPException(status_code=404, detail=str(exc).strip("'")) from exc
        summary = team_view.summary_of(team)
        return {k: summary[k] for k in ("id", "name", "leader_status", "summary", "landed", "base_branch",
                                        "team_branch", "files", "files_error", "added", "removed")}
    if not set(arguments) <= {"team_id", "kind", "text", "question_id"} or arguments.get("kind") not in ("note", "answer", "request"):
        raise HTTPException(status_code=422, detail="kind は note・answer・request のどれかです")
    kind, message = arguments["kind"], str(arguments.get("text") or "")
    try:
        if kind == "note":
            leader_mcp.add_note(team["id"], message, "AI アシスタント")
            return {"ok": True, "note": "チームリーダーへ伝えました（次の確認で読みます）"}
        if kind == "answer":
            qid = str(arguments.get("question_id") or "")
            if not qid:
                raise HTTPException(status_code=422, detail="question_id を渡してください")
            leader_mcp.answer_question(team["id"], qid, message)
            return {"ok": True, "note": "質問に答えました"}
        if (team.get("leader_run") or {}).get("status") == "running":
            raise HTTPException(status_code=409, detail="チームリーダーが走っています。走っている間は kind=note で伝えてください")
        if isinstance(team.get("draft"), dict):
            raise HTTPException(status_code=409, detail="まだ下書きです。利用者が会話の画面で「この内容で任せる」を押すと始まります")
        from app.commander import team_defaults

        team_defaults.apply_on_ask(team["id"])   # 次に頼むとき（追加の依頼）: 上書きしていない設定を全体の既定へ
        team_leader.start(team["id"], message)
        return {"ok": True, "note": "追加の依頼として、チームリーダーが続きから進めます"}
    except leader_mcp.ToolError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from exc
    except teams.TeamError as exc:
        raise HTTPException(status_code=getattr(exc, "status_code", 422), detail=str(exc)) from exc


def _nexarch_roles(team: dict, arguments: dict[str, Any], *, trusted: bool) -> dict:
    """役割の担い手の変更（team_roles.change_roles）。司令塔の鍵は確認なし。会話の鍵は confirmed_by_user の 2 段
    （無ければ何も変えず、変わる内容だけ返す）。守りの検査（local_only・読むだけの役を書ける役にしない）は同じ関数が行う。"""
    import copy

    from app.commander import team_roles, teams

    if not set(arguments) <= {"team_id", "changes", "confirmed_by_user"} or "changes" not in arguments:
        raise HTTPException(status_code=422, detail="team_id と changes（と confirmed_by_user）だけを渡してください")
    try:
        if not trusted and arguments.get("confirmed_by_user") is not True:
            notes = team_roles.apply_role_changes(copy.deepcopy(team), arguments["changes"], restrict_to_known=False)
            return {"needs_confirmation": True, "changes": notes,
                    "note": "まだ変えていません。利用者へ内容を見せて、はっきり頼まれたら confirmed_by_user=true で呼ぶ"}
        return team_roles.change_roles(team["id"], arguments["changes"], by="司令塔" if trusted else "AI アシスタント",
                                       restrict_to_known=False)
    except teams.TeamError as exc:
        raise HTTPException(status_code=getattr(exc, "status_code", 422), detail=str(exc)) from exc


def _nexarch_settings(team: dict, arguments: dict[str, Any], *, trusted: bool) -> dict:
    """チームの設定・リーダー・メンバー（画面の PUT /teams/{id}・/leader・/members と同じ teams.update_team・set_leader・
    set_members）。会話の鍵は confirmed_by_user の 2 段（無ければ検証だけして、今の値→新しい値を返す）。"""
    import copy

    from app.commander import team_roles, teams

    allowed = {"team_id", "settings", "leader", "members", "confirmed_by_user"}
    if not set(arguments) <= allowed or not {"settings", "leader", "members"} & set(arguments):
        raise HTTPException(status_code=422, detail="settings・leader・members のどれかを渡してください")
    settings = arguments.get("settings")
    if "settings" in arguments and (not isinstance(settings, dict) or not settings or not set(settings) <= set(SETTINGS_KEYS)):
        raise HTTPException(status_code=422, detail="settings は項目名と値の組です（使える項目: " + "・".join(SETTINGS_KEYS) + "）")
    if "members" in arguments and not isinstance(arguments["members"], list):
        raise HTTPException(status_code=422, detail="members はリストです")
    changes: list[dict] = []
    try:
        if settings:
            trial = copy.deepcopy(team)
            teams.apply_fields(trial, settings)         # 検証だけ（保存しない）。断る理由は画面と同じ
            if settings.get("reset") is not None and not (isinstance(settings["reset"], list)
                                                          and all(isinstance(k, str) for k in settings["reset"])):
                raise teams.TeamError("既定へ戻す項目は名前のリストで指定してください")
            changes += [{"field": k, "from": team.get(k), "to": v} for k, v in settings.items() if k != "reset"]
            if settings.get("reset"):
                changes.append({"field": "reset（既定へ戻す）", "from": None, "to": settings["reset"]})
        if "leader" in arguments:
            team_roles.clean_leader_or_none(arguments["leader"], "チームリーダー")    # OpenCode はリーダーにできない
            changes.append({"field": "leader", "from": team.get("leader"), "to": arguments["leader"]})
        if "members" in arguments:
            changes.append({"field": "members", "from": len(team.get("members") or []), "to": len(arguments["members"])})
        loosen = [c["field"] for c in changes if c["field"] == "local_only" and c["to"] is False and team.get("local_only")]
        if not trusted and arguments.get("confirmed_by_user") is not True:
            return {"needs_confirmation": True, "changes": changes,
                    **({"warning": "ローカル LLM だけの守りを外す変更です。利用者の意図をはっきり確かめる"} if loosen else {}),
                    "note": "まだ変えていません。利用者へ内容を見せて、はっきり頼まれたら confirmed_by_user=true で呼ぶ"}
        if settings:
            teams.update_team(team["id"], settings)
        if "leader" in arguments:
            teams.set_leader(team["id"], arguments["leader"])
        if "members" in arguments:
            teams.set_members(team["id"], arguments["members"])
    except teams.TeamError as exc:
        raise HTTPException(status_code=getattr(exc, "status_code", 422), detail=str(exc)) from exc
    return {"ok": True, "changed": [c["field"] for c in changes], "note": "変えました（Nexarch の画面にも同じ値が出ます）"}


def _nexarch_task(team: dict, arguments: dict[str, Any], *, trusted: bool) -> dict:
    """仕事ごとの操作。画面・チームリーダーと同じ既存の処理を呼ぶ（redo=leader_mcp._redo・drop=tool_drop_task・
    fix_checks=tool_fix_checks・reassign=team_roles.choose_handoff・stop=team_runner.stop_run）。状態の判断も既存の側が持つ。
    fix_checks は、書いたコマンドがこの機械でそのまま動くので、司令塔の鍵のほかは confirmed_by_user の 2 段（無ければ動く物だけ返す）。"""
    from app.commander import leader_mcp, models as model_list, team_actions, team_roles, team_runner, teams

    allowed = {"team_id", "action", "task_id", "note", "reason", "checks", "choice_id", "confirmed_by_user"}
    action = arguments.get("action")
    if not set(arguments) <= allowed or action not in ("redo", "drop", "fix_checks", "candidates", "reassign", "stop"):
        raise HTTPException(status_code=422, detail="action は redo・drop・fix_checks・candidates・reassign・stop のどれかです")
    team_id = team["id"]
    try:
        if action == "candidates":
            rows = model_list.role_choices()["choices"]
            return {"candidates": [{"choice_id": c["id"], "label": c["label"], "group": c["group"]} for c in rows[:40]],
                    "note": "reassign の choice_id に渡す。外部のモデル（openrouter・opencode）は利用者が選んだものだけ"}
        task_id = arguments.get("task_id")
        if not isinstance(task_id, int) or isinstance(task_id, bool):
            raise HTTPException(status_code=422, detail="task_id（nexarch_team_status の tasks[].id）を渡してください")
        task = leader_mcp._find(team, task_id)  # noqa: SLF001 - チームリーダーの仕事だけ
        if action == "drop":
            return team_actions.drop_task(team_id, task_id, arguments.get("reason") or "") \
                | {"note": "取り下げました（画面の警告と段の数から外れます）"}
        if action == "fix_checks":
            if not trusted and arguments.get("confirmed_by_user") is not True:
                leader_mcp.need_fixable(task)
                checks, dropped = leader_mcp.clean_checks(arguments.get("checks"))
                if not checks:
                    raise HTTPException(status_code=422, detail="直した確認のコマンドがありません（1 行・パイプや && なしの形だけ通ります）")
                return {"needs_confirmation": True, "action": "fix_checks", "task_id": task_id, "checks": checks, "dropped": dropped,
                        "note": "まだ変えていません。この確認のコマンドは、チームの作業場所で、この機械の上でそのまま動きます。"
                                "利用者へコマンドを見せて、はっきり頼まれたら confirmed_by_user=true で呼ぶ"}
            return leader_mcp.tool_fix_checks(team_id, {"run_id": task_id, "checks": arguments.get("checks")})
        if action == "stop":
            if not team_runner.stop_run(team_id, task_id):
                raise HTTPException(status_code=409, detail="実行中ではありません")
            return {"ok": True, "note": "走っている実行を止めました"}
        if action == "redo":
            return team_actions.redo_task(team_id, task_id, arguments.get("note") or "")
        # reassign
        choice = next((c for c in model_list.role_choices()["choices"] if c["id"] == arguments.get("choice_id")), None)
        if choice is None:
            raise HTTPException(status_code=422, detail="choice_id が候補にありません（action=candidates で調べる）")
        done = team_roles.choose_handoff(team_id, task_id, choice["endpoint"], False, "AI アシスタント")
        return {"ok": True, "task": {"id": done.get("id"), "status": done.get("status"), "assignee": done.get("assignee")},
                "note": f"{choice['label']} へ替えて再開します"}
    except leader_mcp.ToolError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from exc
    except teams.TeamError as exc:
        raise HTTPException(status_code=getattr(exc, "status_code", 422), detail=str(exc)) from exc


def _nexarch_finish(team: dict, arguments: dict[str, Any]) -> dict:
    """結果の取り込み（team_leader.land）・チームを閉じる（team_leader.close）。画面の操作と同じ処理。
    戻しにくいので、利用者の確認（confirmed_by_user）が無い呼び出しは何も変えず、起きることだけ返す。"""
    from app.commander import team_leader, teams
    from app.project_lab import team_view

    if not set(arguments) <= {"team_id", "action", "confirmed_by_user", "summary", "landed_outside"} \
            or arguments.get("action") not in ("land", "close"):
        raise HTTPException(status_code=422, detail="action は land か close です")
    action, confirmed = arguments["action"], arguments.get("confirmed_by_user") is True
    if isinstance(team.get("draft"), dict):
        raise HTTPException(status_code=409, detail="まだ下書きです。利用者が会話の画面で「この内容で任せる」を押すと始まります")
    open_tasks = [t for t in team.get("tasks", []) if t.get("leader_managed") and t.get("status") in ("todo", "doing", "blocked", "rejected", "review")]
    if not confirmed:
        if action == "land":
            summary = team_view.summary_of(team)
            can = bool((team.get("result") or {}).get("can_land")) and not (team.get("result") or {}).get("landed")
            return {"needs_confirmation": True, "action": "land", "can_land": can, "base_branch": summary.get("base_branch"),
                    "team_branch": summary.get("team_branch"), "files": len(summary.get("files") or []), "files_error": summary.get("files_error") or "",
                    "added": summary.get("added"), "removed": summary.get("removed"),
                    "note": "取り込むとチームのブランチが元のブランチへ入ります。利用者へ内容を見せて、はっきり頼まれたら confirmed_by_user=true で呼ぶ"}
        return {"needs_confirmation": True, "action": "close", "open_tasks": [{"id": t["id"], "status": t["status"]} for t in open_tasks][:30],
                "note": "閉じると残りの仕事 {} 件は取り下げになります。利用者へ見せて、はっきり頼まれたら confirmed_by_user=true で呼ぶ".format(len(open_tasks))}
    try:
        if action == "land":
            done = team_leader.land(team["id"])
            return {"ok": True, "landed": bool((done.get("result") or {}).get("landed")), "note": "チームのブランチを元のブランチへ取り込みました"}
        done = team_leader.close(team["id"], str(arguments.get("summary") or ""), landed=arguments.get("landed_outside") is True)
        return {"ok": True, "state": (done.get("leader_run") or {}).get("status"), "note": "チームを完了にして閉じました"}
    except teams.TeamError as exc:
        raise HTTPException(status_code=getattr(exc, "status_code", 422), detail=str(exc)) from exc


KNOWLEDGE_TOOL = "control_deck.knowledge_search"
KNOWLEDGE_MAX_CHARS = 30_000


def _knowledge_tool() -> dict[str, Any]:
    return {
        "name": KNOWLEDGE_TOOL,
        "description": (
            "資料の串刺し検索（ニュース・特許・規格・論文・一般＋Noesis の物・出来事）。番号・語・言い換え・日本語で英語の資料も。件数＋最大 5 行（種類・日付・題・番号・ref）と上位の骨格。"
            "公開・AI 利用可だけ（機密は返らない）。Noesis の ref は noesis_read で読む。返り値: {count, shown, lines[], text, sources[], noesis_status}。"
        ),
        "inputSchema": {
            "type": "object", "additionalProperties": False, "required": ["query"],
            "properties": {"query": {"type": "string", "minLength": 1, "maxLength": 500,
                                     "description": "探す内容。番号はそのまま。例: JIS C 61000-4-2 試験レベル"}},
        },
    }


async def _run_knowledge(arguments: dict[str, Any]) -> dict:
    """MCP の相手のモデルは分からないので cloud とみなす（統合の決まり 3: 機密・AI 利用不可を返さない）。中身は串刺し検索のエンジン（knowledge/unified_search）。
    返すのは件数＋最大 5 行と、上位の手元の文書の骨格（[D番号] つき）。続きは noesis_read（Noesis の行）。"""
    import asyncio

    from app.knowledge import context, documents, unified_search

    query = arguments.get("query")
    if set(arguments) != {"query"} or not isinstance(query, str) or not query.strip() or len(query) > 500:
        raise HTTPException(status_code=422, detail="query（1〜500 文字）だけを渡してください")
    found = await unified_search.search(unified_search.Params(q=query.strip(), consumer="cloud", per_page=8, rerank=True))
    items = found["items"]
    lines = []
    for it in items[:5]:
        d = it["detail"]
        extra = " ".join(str(x) for x in (d.get("number"), ", ".join(d.get("assignees") or []) or d.get("publisher") or d.get("media")) if x)
        lines.append(f"{it['type']} {it['date']} | {it['title'][:90]}{' | ' + extra if extra else ''} | {it['noesis_ref'] or it['local_ref']}")
    parts, sources = [], []
    for n, it in enumerate([i for i in items if i["local_ref"] and i["type"] != "news"][:3], 1):
        try:
            text = await asyncio.to_thread(documents.document_outline, it["local_ref"], (), 3000)
        except Exception:  # noqa: BLE001 - 骨格が取れなくても一覧は返す
            continue
        parts.append(f"[D{n}] {it['title']}\n{text}")
        sources.append({"label": f"D{n}", "title": it["title"]})
    told = context._preamble("outline") + "\n\n".join(parts) if parts else f"（題名と書誌だけです。{context.NO_ORDERS}）"  # noqa: SLF001
    out = {"count": found["total"], "shown": len(lines), "lines": lines, "text": told, "sources": sources,
           "noesis_status": next((n for n in found["notes"] if "Noesis" in n), "ok")}
    if not items:
        out["text"] = "関係する公開の文書は見つかりませんでした。"
    return out


PATENT_GET_TOOL, PATENT_SEARCH_TOOL = patent_tools.MCP_GET, patent_tools.MCP_SEARCH      # 名前の本体は knowledge/patent_tools
PATENT_TOOLS = (PATENT_GET_TOOL, PATENT_SEARCH_TOOL)
RESEARCH_SAVE_TOOL, RESEARCH_GET_TOOL = research_store.MCP_SAVE, research_store.MCP_GET   # 調査と根拠（knowledge/research.py）
RESEARCH_STORE_TOOLS = research_store.MCP_TOOLS


async def _run_patent_tool(name: str, arguments: dict[str, Any], user: User, db: Session, request: Request) -> dict:
    """特許の道具（番号で取る・語で探す）。MCP の相手は cloud とみなす。語で探すのは approved=true（利用者の承認を得た印）が要る。
    外へ出した検索語は長さと承認の有無だけ監査に残す（語は残さない）。エラーは例外にせず is_error で返す（橋が握りつぶすため）。"""
    allowed = {"number"} if name == patent_tools.MCP_GET else {"query", "approved"}
    if not set(arguments) <= allowed or (name == patent_tools.MCP_GET and not isinstance(arguments.get("number"), str)) or (
            name == patent_tools.MCP_SEARCH and not isinstance(arguments.get("query"), str)):
        return {"is_error": True, "error": "引数が違います", "fix": f"{sorted(allowed)} だけを渡してください"}
    if name == patent_tools.MCP_GET:
        text, record = await patent_tools.get(arguments["number"], consumer="cloud")
    else:
        text, record = await patent_tools.search(arguments["query"], approved=arguments.get("approved") is True, consumer="cloud")
        audit.record(db, "patent.search_tool", user=user, resource_type="patent_search", resource_id="*", request=request,
                     result="denied" if record.get("error") in ("blocked", "confidential") else "success",
                     metadata={"query_chars": record.get("query_chars"), "approved": record.get("approved"), "error": record.get("error")})
    if record.get("error") in ("approval_required", "blocked", "confidential", "bad_number", "empty"):
        return {"is_error": True, "error": text, "fix": "利用者の承認・語の言い換えなど、文のとおりに直して呼び直す"}
    return {"text": text, "count": record.get("count", 0)}


SKILL_LIST_TOOL = "control_deck.skill_list"
SKILL_LOAD_TOOL = "control_deck.skill_load"
SKILL_READ_TOOL = "control_deck.skill_read"
SKILL_TOOLS = (SKILL_LIST_TOOL, SKILL_LOAD_TOOL, SKILL_READ_TOOL)


def _skill_tools() -> list[dict[str, Any]]:
    """箱の外の CLI（Gemini・Grok など）へ、許可の範囲に MCP があるスキルの目録・本文・資料を段階的に出す（台本は出さない）。"""
    name = {"type": "string", "minLength": 1, "maxLength": 64, "description": "skill_list に出たスキルの名前"}
    return [
        {"name": SKILL_LIST_TOOL, "description": skill_serve.DESCRIPTIONS["skill_list"],
         "inputSchema": {"type": "object", "additionalProperties": False,
                         "properties": {"query": {"type": "string", "maxLength": 100, "description": "名前・説明の語で絞る（任意）"}}}},
        {"name": SKILL_LOAD_TOOL, "description": skill_serve.DESCRIPTIONS["skill_load"],
         "inputSchema": {"type": "object", "additionalProperties": False, "required": ["name"], "properties": {"name": name}}},
        {"name": SKILL_READ_TOOL, "description": skill_serve.DESCRIPTIONS["skill_read"],
         "inputSchema": {"type": "object", "additionalProperties": False, "required": ["name", "path"],
                         "properties": {"name": name, "path": {"type": "string", "maxLength": 300, "description": "資料の相対パス"}}}},
    ]


async def _run_skill_tool(name: str, arguments: dict[str, Any], user: User) -> dict:
    """相手のモデルは分からないのでクラウドとみなす（手元のフォルダのスキルは出さない・守る資料の関所を通す）。"""
    import asyncio as _asyncio

    run = f"mcp:{user.username}"
    try:
        if name == SKILL_LIST_TOOL:
            if not set(arguments) <= {"query"} or not isinstance(arguments.get("query", ""), str):
                raise HTTPException(status_code=422, detail="query（文字）だけを渡してください")
            text, _ = await _asyncio.to_thread(skill_serve.list_text, "mcp", local=False, query=arguments.get("query", ""))
            return {"text": text}
        if name == SKILL_LOAD_TOOL:
            if set(arguments) != {"name"}:
                raise HTTPException(status_code=422, detail="name だけを渡してください")
            text, info = await skill_serve.load_text("mcp", arguments["name"], local=False)
            await skill_serve.record("mcp", run, info["name"], local=False, tool="load")
            return {"text": text}
        if set(arguments) != {"name", "path"}:
            raise HTTPException(status_code=422, detail="name と path だけを渡してください")
        text, info = await skill_serve.read_text("mcp", arguments["name"], arguments["path"], local=False)
        await skill_serve.record("mcp", run, info["name"], local=False, tool="read", context={"path": info["path"]})
        return {"text": text}
    except skill_serve.ServeError as exc:
        raise HTTPException(status_code=422 if exc.code in {"bad_name", "bad_path"} else 404, detail=str(exc)) from exc


NOESIS_SEARCH_TOOL, NOESIS_READ_TOOL, NOESIS_CHANGES_TOOL = noesis_tools.SEARCH_TOOL, noesis_tools.READ_TOOL, noesis_tools.CHANGES_TOOL      # route_map・route_verify が *_TOOL を拾う
NOESIS_TOOLS = (NOESIS_SEARCH_TOOL, NOESIS_READ_TOOL, NOESIS_CHANGES_TOOL)
BOARD_POST_TOOL, BOARD_READ_TOOL, BOARD_ASK_TOOL, BOARD_CLAIM_TOOL = board_tools.POST_TOOL, board_tools.READ_TOOL, board_tools.ASK_TOOL, board_tools.CLAIM_TOOL      # route_map・route_verify が *_TOOL を拾う
BOARD_TOOLS = board_tools.TOOLS


def _noesis_tool_definitions() -> list[dict[str, Any]]:
    """Noesis（ハブ）の道具 3 本: 見つける → 開く → 変化を見る。中身は knowledge/noesis_tools.py（旧 news_knowledge を吸収）。公開の区分だけ。"""
    return [
        {
            "name": noesis_tools.SEARCH_TOOL,
            "description": (
                "Noesis（ニュース・技術動向の蓄積）を探す。最近の出来事・記事・物（製品・組織・技術）を日本語・英語で引く最初の入口。"
                "短い一覧を返す: 各行は「ref 日付 出どころ | 題 — 要点」。ref は記事 d123・物 t45・出来事 e6・文書（公開の特許・規格）k:patents_public/12。続きは noesis_read に ref を渡して掘る。変化・数値は noesis_changes。"
                "since は 7d・2w・2026-11-20 の形。誤りのときは is_error と fix（直し方）が返る。公開の区分だけ。返り値: {count, text（一覧）, truncated}。"
            ),
            "inputSchema": {
                "type": "object", "additionalProperties": False, "required": ["query"],
                "properties": {
                    "query": {"type": "string", "minLength": 1, "maxLength": 500, "description": "探す内容。例: llama.cpp の最近のリリース"},
                    "kinds": {"type": "array", "items": {"type": "string", "enum": list(noesis_tools.KINDS)}, "description": "article=記事・thing=物・event=出来事・doc=特許・規格などの文書。省くと全部"},
                    "since": {"type": "string", "description": "この日以降。7d・2w・2026-11-20"},
                    "until": {"type": "string", "description": "この日まで"},
                    "limit": {"type": "integer", "minimum": 1, "maximum": noesis_tools.LIMIT_MAX, "description": f"件数（既定 {noesis_tools.LIMIT_DEFAULT}）"},
                },
            },
        },
        {
            "name": noesis_tools.READ_TOOL,
            "description": (
                "noesis_search などが返した ref の中身を読む。記事 d123=要約・URL・物・出来事・主張（detailed で本文の頭）、物 t45=カード（概要・別名・関係・主張）、出来事 e6=要約と記事の一覧。"
                "記事は日本語の訳があれば訳文を返す（lang=ja が既定・原文は lang=orig）。長い本文は detailed で頭の 4000 字、続きは前回の応答の next_offset を offset に渡して読む。k:分野/id=特許・規格などの文書。"
                "ref の形が違うと is_error と正しい例が返る。detail=concise（既定・短い）か detailed（長い）。公開の区分だけ。返り値: {ref, text, truncated, next_offset?}。"
            ),
            "inputSchema": {
                "type": "object", "additionalProperties": False, "required": ["ref"],
                "properties": {"ref": {"type": "string", "description": "d123・t45・e6 のどれか"},
                               "detail": {"type": "string", "enum": ["concise", "detailed"], "description": "長さ。既定 concise"},
                               "lang": {"type": "string", "enum": ["ja", "orig"], "description": "ja=日本語（訳があれば訳文・既定）／orig=原文"},
                               "offset": {"type": "integer", "minimum": 0, "description": "本文の続き（前回の next_offset）"}},
            },
        },
        {
            "name": noesis_tools.CHANGES_TOOL,
            "description": (
                "物（製品・組織・技術）の「いつから何が変わったか」と「出どころによって言うことが食い違っていないか」を引く: 新しい主張・数値の変化・関係・版・出来事・変化点、"
                "および食い違い（同じ指標で近い時期に別の文書が別の値を述べた組。件数＋最大 5 行。どちらが正しいかは言わない）。since 省略は変化が 7 日前から・食い違いは全期間。"
                "metric（例 tok/s・stars）か cond（例 hw:R9700,quant:Q4_K_M）を渡すと条件つきの数値の比較も付く（条件違いは平均しない）。物は名前か t45。公開の区分だけ。返り値: {thing, name, text, conflicts, numbers?, next}。"
            ),
            "inputSchema": {
                "type": "object", "additionalProperties": False, "required": ["thing"],
                "properties": {"thing": {"type": "string", "description": "物の名前か ref。例: llama.cpp・t6"},
                               "since": {"type": "string", "description": "この日以降。7d・2w・2026-11-20（既定 7d）"},
                               "view": {"type": "string", "enum": list(noesis_tools.VIEWS), "description": "all=変化と食い違い（既定）・changes=変化だけ・conflicts=食い違いだけ"},
                               "metric": {"type": "string", "description": "数値の指標。例: tok/s"},
                               "cond": {"type": "string", "description": "条件。例: hw:R9700,quant:Q4_K_M"}},
            },
        },
    ]


async def _run_noesis_tool(name: str, arguments: dict[str, Any]) -> dict:
    """ハブへは読む API だけ（hub_link.call）。区分は公開のみ。誤りは is_error＋fix の本文で返す（橋が HTTP エラーを握りつぶすため）。"""
    import asyncio as _asyncio

    return await _asyncio.to_thread(noesis_tools.run, name, arguments)


# ---- RunPod（外部の GPU）の道具。費用の守り・「ControlDeck が作った物だけ削除」は models_mgmt/runpod_lifecycle 側で掛かる（ここは薄い） ----
RUNPOD_LIST_TOOL = "control_deck.runpod_list"
RUNPOD_GPUS_TOOL = "control_deck.runpod_gpus"
RUNPOD_CREATE_POD_TOOL = "control_deck.runpod_create_pod"
RUNPOD_POD_ACTION_TOOL = "control_deck.runpod_pod_action"
RUNPOD_DELETE_TOOL = "control_deck.runpod_delete"
RUNPOD_CREATE_ENDPOINT_TOOL = "control_deck.runpod_create_endpoint"
RUNPOD_AUTO_TOOL = "control_deck.runpod_auto"
RUNPOD_TOOLS = (RUNPOD_LIST_TOOL, RUNPOD_GPUS_TOOL, RUNPOD_CREATE_POD_TOOL, RUNPOD_POD_ACTION_TOOL, RUNPOD_DELETE_TOOL,
                RUNPOD_CREATE_ENDPOINT_TOOL, RUNPOD_AUTO_TOOL)
_RUNPOD_MUTATING = {RUNPOD_CREATE_POD_TOOL, RUNPOD_POD_ACTION_TOOL, RUNPOD_DELETE_TOOL, RUNPOD_CREATE_ENDPOINT_TOOL, RUNPOD_AUTO_TOOL}
_STR = {"type": "string", "maxLength": 200}


def _runpod_tool_definitions() -> list[dict[str, Any]]:
    def tool(name: str, text: str, props: dict, required: list[str] | None = None) -> dict[str, Any]:
        return {"name": name, "description": text + " 費用は 1 日の上限・同時の数・見込み額で AONEXIS が守る（超えると断られる）。",
                "inputSchema": {"type": "object", "additionalProperties": False, "required": required or [], "properties": props}}

    return [
        tool(RUNPOD_LIST_TOOL, "RunPod の Pod・Serverless endpoint・今日の使用額・直近の自動操作の一覧（作った物は created=true）。", {}),
        tool(RUNPOD_GPUS_TOOL, "RunPod の GPU の種類・VRAM・時間単価（安い順。作る前に選ぶ）。", {}),
        tool(RUNPOD_CREATE_POD_TOOL, "RunPod の Pod を作る（GPU か CPU。名前は cd- が付く）。dry_run=true なら見込み額だけ返す。",
             {"name": _STR, "image": _STR, "gpu_type_id": _STR, "gpu_count": {"type": "integer", "minimum": 1, "maximum": 8},
              "cpu_id": _STR, "disk_gb": {"type": "integer", "minimum": 10, "maximum": 2000},
              "expected_hours": {"type": "number", "minimum": 0.05, "maximum": 72}, "dry_run": {"type": "boolean"},
              "ports": {"type": "array", "items": {"type": "string"}, "maxItems": 10},
              "serve_model": {"type": "string", "maxLength": 200, "description": "vLLM の推論 Pod にする（Hugging Face の 組織/名前）。鍵は AONEXIS が作り、推論ノードへ自動登録"}},
             ["name", "image"]),
        tool(RUNPOD_POD_ACTION_TOOL, "RunPod の Pod を止める・起動する。", {"pod_id": _STR, "action": {"type": "string", "enum": ["start", "stop"]}},
             ["pod_id", "action"]),
        tool(RUNPOD_DELETE_TOOL, "AONEXIS が作った Pod・endpoint を削除する（利用者が RunPod で作った物は消せない）。",
             {"kind": {"type": "string", "enum": ["pod", "endpoint"]}, "id": _STR}, ["kind", "id"]),
        tool(RUNPOD_CREATE_ENDPOINT_TOOL, "RunPod の Serverless endpoint を vLLM の既製イメージとモデル名（Hugging Face）で作る。worker の最小は常に 0。推論ノードへ自動登録。",
             {"name": _STR, "model": _STR, "gpu_id": _STR, "workers_max": {"type": "integer", "minimum": 1, "maximum": 3},
              "idle_timeout_s": {"type": "integer", "minimum": 1, "maximum": 3600}, "dry_run": {"type": "boolean"}}, ["name", "model", "gpu_id"]),
        tool(RUNPOD_AUTO_TOOL, "お任せ: モデル名と見込みの分数から、形（Serverless か Pod）・GPU を決めて準備する（release=true と id で片付け）。data_class は送る資料の区分（public・open・dev だけ可。空・不明・守る区分は断る）。",
             {"model": _STR, "duration_min": {"type": "number", "minimum": 1, "maximum": 4320}, "data_class": {"type": "string", "maxLength": 40},
              "release": {"type": "boolean"}, "id": _STR}, []),
    ]


async def _run_runpod_tool(name: str, arguments: dict[str, Any]) -> dict:
    """誤りは例外にせず is_error で返す（橋が HTTP エラーを握りつぶすため）。"""
    from app.models_mgmt import runpod
    from app.models_mgmt import runpod_lifecycle as life

    a = dict(arguments)
    try:
        if name == RUNPOD_LIST_TOOL:
            o = await runpod.overview(refresh=True)
            return {"spend_today": o["spend_today"], "remaining_usd": o.get("remaining_usd"), "blocked": o["block_reason"],
                    "pods": [{k: p.get(k) for k in ("id", "name", "status", "gpu", "cost_per_hr", "created")} for p in o["pods"]][:20],
                    "endpoints": [{k: e.get(k) for k in ("id", "name", "state", "models", "created")} for e in o["endpoints"]][:20],
                    "recent_auto": o.get("auto_log", [])[:5], "warnings": o["warnings"][:3]}
        if name == RUNPOD_GPUS_TOOL:
            return {"gpus": [{k: g[k] for k in ("id", "name", "vram_gb", "price_secure", "price_community", "price_serverless", "available")}
                             for g in (await life.gpu_catalog())[:40]]}
        if name == RUNPOD_CREATE_POD_TOOL:
            return await life.create_pod(**a)
        if name == RUNPOD_POD_ACTION_TOOL:
            return await runpod.pod_action(str(a.get("pod_id")), str(a.get("action")))
        if name == RUNPOD_DELETE_TOOL:
            if a.get("kind") == "pod":
                return await life.delete_pod(str(a.get("id")))
            return await life.delete_endpoint(str(a.get("id")))
        if name == RUNPOD_CREATE_ENDPOINT_TOOL:
            return await life.create_endpoint(**a)
        if a.pop("release", False):
            return await life.release(str(a.get("id")))
        from app.models_mgmt.runpod_auto import DATA_CLASS_HEADER

        out = await life.prepare(**a)       # Nexarch の一括処理: prepare → 使う → release（id で片付け）。期限を過ぎた Pod は見張りも消す
        return {**out, "use": {"model": a.get("model"), "header": {DATA_CLASS_HEADER: str(a.get("data_class") or "").strip().lower()},
                               "then": "終わったら release=true と id で片付ける"}}
    except (runpod.RunpodError, TypeError) as exc:
        return {"is_error": True, "error": str(exc)[:400], "fix": "理由を読んで条件（見込み時間・GPU・上限）を直してください。守りの断りは回避できません"}


# ---- Project Lab の実行の道具（P2a）。中身は project_lab の既存の関数を呼ぶだけ ----
LAB_PROJECTS_TOOL = "control_deck.lab_projects"
LAB_RUN_START_TOOL = "control_deck.lab_run_start"
LAB_RUN_STATUS_TOOL = "control_deck.lab_run_status"
LAB_RUN_LOGS_TOOL = "control_deck.lab_run_logs"
LAB_RUN_STOP_TOOL = "control_deck.lab_run_stop"
LAB_TOOLS = (LAB_PROJECTS_TOOL, LAB_RUN_START_TOOL, LAB_RUN_STATUS_TOOL, LAB_RUN_LOGS_TOOL, LAB_RUN_STOP_TOOL)
LAB_LOG_TAIL_DEFAULT_KB = 32
LAB_LOG_TAIL_MAX_KB = 256


def _lab_tools(permissions: set[str]) -> list[dict[str, Any]]:
    """権限ごとに出す。見る道具は project_lab.view、始める・止めるは project_lab.run（router.py と同じ）。"""
    tools: list[dict[str, Any]] = []
    run_id = {"run_id": {"type": "integer", "minimum": 1, "description": "実行の id。例: 12"}}
    if "project_lab.view" in permissions:
        tools.append({
            "name": LAB_PROJECTS_TOOL,
            "description": (
                "Project Lab のプロジェクトの一覧と、実行できる設定（profiles の id・label・type）を返す。"
                "実行を始める前に呼んで project_id と profile_id を確かめる。引数は無い。"
            ),
            "inputSchema": {"type": "object", "additionalProperties": False, "properties": {}},
        })
    if "project_lab.run" in permissions:
        tools.append({
            "name": LAB_RUN_START_TOOL,
            "description": (
                "プロジェクトの実行（cli・test・web）を始める。同時 3 本まで、同じプロジェクトは 1 本まで。"
                "返り値の id で状態とログを読む。web なら preview の URL も返る（準備ができるまで数秒かかる）。"
                "例: {\"project_id\": \"my-app\", \"profile_id\": \"dev\", \"timeout_seconds\": 600}"
            ),
            "inputSchema": {
                "type": "object", "additionalProperties": False, "required": ["project_id", "profile_id"],
                "properties": {
                    "project_id": {"type": "string", "minLength": 1, "maxLength": 128,
                                   "description": "プロジェクトの id（lab_projects で調べる）。例: my-app"},
                    "profile_id": {"type": "string", "minLength": 1, "maxLength": 64,
                                   "description": "実行の設定の id。例: dev"},
                    "timeout_seconds": {"type": "integer", "minimum": 1, "maximum": 3600,
                                        "description": "最長の実行時間（秒）。既定 600"},
                },
            },
        })
    if "project_lab.view" in permissions:
        tools.append({
            "name": LAB_RUN_STATUS_TOOL,
            "description": (
                "実行の状態（status・result・終了コード）、増えた・変わった成果物、web なら preview の URL を返す。"
                "例: {\"run_id\": 12}"
            ),
            "inputSchema": {"type": "object", "additionalProperties": False, "required": ["run_id"],
                            "properties": run_id},
        })
        tools.append({
            "name": LAB_RUN_LOGS_TOOL,
            "description": (
                "実行のログの末尾を返す（秘密は伏せ済み）。"
                f"tail_kb は 1〜{LAB_LOG_TAIL_MAX_KB}（既定 {LAB_LOG_TAIL_DEFAULT_KB}）。"
                "例: {\"run_id\": 12, \"tail_kb\": 32}"
            ),
            "inputSchema": {"type": "object", "additionalProperties": False, "required": ["run_id"],
                            "properties": {**run_id,
                                           "tail_kb": {"type": "integer", "minimum": 1,
                                                       "maximum": LAB_LOG_TAIL_MAX_KB,
                                                       "description": "末尾から読む量（KB）。例: 32"}}},
        })
    if "project_lab.run" in permissions:
        tools.append({
            "name": LAB_RUN_STOP_TOOL,
            "description": "動いている実行を止める。終わった実行は止められない。例: {\"run_id\": 12}",
            "inputSchema": {"type": "object", "additionalProperties": False, "required": ["run_id"],
                            "properties": run_id},
        })
    return tools


def _lab_int(arguments: dict[str, Any], key: str, *, low: int, high: int, default: int | None = None) -> int:
    value = arguments.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise HTTPException(status_code=422, detail=f"{key} は {low}〜{high} の整数です")
    return value


def _lab_str(arguments: dict[str, Any], key: str, max_length: int) -> str:
    value = arguments.get(key)
    if not isinstance(value, str) or not value or len(value) > max_length:
        raise HTTPException(status_code=422, detail=f"{key} は 1〜{max_length} 文字の文字列です")
    return value


def _lab_run_for(db: Session, run_id: int, user: User, permissions: set[str]):
    """他人の run は見えない（管理者 = settings.manage は全員分）。無い run と区別しない。"""
    from app.models import ProjectRun

    row = db.get(ProjectRun, run_id)
    if row is None or ("settings.manage" not in permissions and row.created_by != user.id):
        raise HTTPException(status_code=404, detail="Project runが見つかりません")
    return row


def _lab_out(db: Session, row) -> dict[str, Any]:
    """run_out に、箱や外から開ける絶対の preview URL（ControlDeck の 127.0.0.1）を足す。"""
    from app.config import get_config
    from app.project_lab import runs

    out = runs.run_out(db, row)
    if row.profile_type == "web":
        out["previewPath"] = runs.preview_base(row)
        out["previewUrlAbsolute"] = f"http://127.0.0.1:{int(get_config().server.port)}{runs.preview_base(row)}"
    return out


def _run_lab_tool(name: str, arguments: dict[str, Any], user: User, permissions: set[str],
                  db: Session, request: Request) -> Any:
    """同期の処理（subprocess・DB）。呼び出し側が asyncio.to_thread へ出す。"""
    from app.project_lab import runs

    needed = "project_lab.run" if name in (LAB_RUN_START_TOOL, LAB_RUN_STOP_TOOL) else "project_lab.view"
    if needed not in permissions:
        raise HTTPException(status_code=403, detail=f"権限がありません: {needed}")
    allowed_keys = {
        LAB_PROJECTS_TOOL: set(), LAB_RUN_START_TOOL: {"project_id", "profile_id", "timeout_seconds"},
        LAB_RUN_STATUS_TOOL: {"run_id"}, LAB_RUN_LOGS_TOOL: {"run_id", "tail_kb"}, LAB_RUN_STOP_TOOL: {"run_id"},
    }[name]
    if not set(arguments) <= allowed_keys:
        raise HTTPException(status_code=422, detail=f"引数は {sorted(allowed_keys)} だけです")
    if name == LAB_PROJECTS_TOOL:
        rows = []
        for item in project_lab.list_projects():
            profiles: list[dict[str, str]] = []
            try:
                manifest, _ = project_lab._read_manifest(project_lab.resolve_project(item["id"]))
            except project_lab.ProjectLabError:
                manifest = None
            if manifest is not None:
                profiles = [{"id": p.id, "label": p.label, "type": p.type} for p in manifest.profiles]
            rows.append({"id": item["id"], "name": item["name"], "profiles": profiles})
        return {"projects": rows}
    if name == LAB_RUN_START_TOOL:
        project_id = _lab_str(arguments, "project_id", 128)
        profile_id = _lab_str(arguments, "profile_id", 64)
        timeout = _lab_int(arguments, "timeout_seconds", low=1, high=3600, default=600)
        try:
            row = runs.start_run(db, project_id=project_id, profile_id=profile_id,
                                 timeout_seconds=timeout, created_by=user.id)
        except project_lab.ProjectLabError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except runs.ProjectRunError as exc:
            audit.record(db, "project_lab.run.start", user=user, resource_type="project",
                         resource_id=project_id, request=request, result="failure",
                         metadata={"profile_id": profile_id, "via": "agent_mcp"})
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        audit.record(db, "project_lab.run.start", user=user, resource_type="project_run",
                     resource_id=str(row.id), request=request,
                     metadata={"project_id": project_id, "profile_id": profile_id, "via": "agent_mcp"})
        return _lab_out(db, row)
    row = _lab_run_for(db, _lab_int(arguments, "run_id", low=1, high=2**31 - 1), user, permissions)
    if name == LAB_RUN_STATUS_TOOL:
        return _lab_out(db, row)
    if name == LAB_RUN_LOGS_TOOL:
        tail_kb = _lab_int(arguments, "tail_kb", low=1, high=LAB_LOG_TAIL_MAX_KB, default=LAB_LOG_TAIL_DEFAULT_KB)
        runs.refresh_run(db, row)
        text = runs.run_logs(row)  # 秘密の伏せは run_logs（service.redact_text）が済ませている
        limit = tail_kb * 1024
        return {"run_id": row.id, "status": row.status, "truncated": len(text) > limit, "logs": text[-limit:]}
    try:
        runs.cancel_run(db, row)
    except runs.ProjectRunError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    audit.record(db, "project_lab.run.cancel", user=user, resource_type="project_run",
                 resource_id=str(row.id), request=request, metadata={"via": "agent_mcp"})
    return _lab_out(db, row)


DIAGNOSTICS_TOOL = "control_deck.diagnostics"


def _diagnostics_tool() -> dict[str, Any]:
    return {
        "name": DIAGNOSTICS_TOOL,
        "description": (
            "AONEXIS 自身の診断レポート（Markdown、秘密は伏せ済み）を返す。自己診断の結果、本体の再起動と"
            "その理由、OOM で強制終了されたプロセス、管理下の常駐の異常終了、event loop の詰まり（塞いだ関数の"
            "stack つき）、遅い API、警告・エラーのまとめ（traceback つき）、メモリ、失敗したジョブ。"
            "AONEXIS の不具合や遅さ・落ちる原因を調べるときに最初に呼ぶ。"
        ),
        "inputSchema": {
            "type": "object", "additionalProperties": False,
            "properties": {"hours": {"type": "number", "minimum": 1, "maximum": 168,
                                     "description": "遡る時間（既定 24）"}},
        },
    }


def _ui_check_tool() -> dict[str, Any] | None:
    """画面の機械検査（LLM を使わない台本）。設定で切れる・Chrome が無ければ出さない。"""
    from app.integrations.opencode import provider as opencode
    from app.integrations.opencode import ui_check

    if not opencode.get_settings().get("ui_check") or not ui_check._chrome():  # noqa: SLF001
        return None
    return {
        "name": UI_CHECK_TOOL,
        "description": (
            "開発中の画面（手元の URL）を 320・390・768・1280 とダークで撮影し、機械で判定できる検査を一度に行う: "
            "横スクロール・はみ出し・小さい押せる要素・切れた文字・文字の重なり・console の error・失敗した要求・"
            "alt の無い画像・ダークのコントラスト。LLM を使わないので数秒で終わる。結果は短い要約（上位 5 件）で、"
            "全件と画面写真は AONEXIS の画面の「結果」に報告として残る。画面を変えたら、これを呼んで結果を読み、"
            "問題があれば自分で直してもう一度呼ぶ。ダイアログを開く・フォームに入れるなど撮る前の操作は steps で渡す。"
            "箱で動いている会話は自動で箱の中から検査するので、箱の中の開発サーバーの URL（127.0.0.1:ポート）をそのまま渡せばよい。"
        ),
        "inputSchema": execution.model_facing_schema(ui_check_schema()),
    }


def ui_check_schema() -> dict[str, Any]:
    from app.integrations.opencode.ui_check import UI_CHECK_SCHEMA

    return UI_CHECK_SCHEMA


_UI_CHECK_LOCK: Any = None


def _ui_check_pod(claims: dict[str, Any]) -> tuple[str, set[int]]:
    """呼んだ会話が箱（podman の pod）で動いていれば、その pod の名前と開けないポート。ホストで動く会話は ("", 空)。

    AI アシスタントの箱は設定フォルダから決まる名前（cli_box.assistant_name）、開発の作業場（sandbox）は claims の
    `opencode:sandbox-<名前>`。pod が動いていなければホスト扱い（箱のつもりで見つからないときは、ホストの画面だけを検査する）。"""
    import subprocess

    from app.integrations.opencode import provider
    from app.maintenance import cli_box, sandbox

    subject = str(claims.get("sub") or "").removeprefix("opencode:")
    pod, blocked = "", set()
    if subject.startswith("sandbox-"):
        try:
            box = sandbox.load(subject[len("sandbox-"):], verify=False)
        except Exception:  # noqa: BLE001 - 箱が見つからなければホスト扱い
            return "", set()
        pod, blocked = sandbox.pod_name(box), {box.gateway_port, box.serve_port}
    elif subject and provider.isolation_mode() == "box":
        pod = cli_box.assistant_pod(cli_box.assistant_name(provider._config_dir_for(subject)))  # noqa: SLF001
    if not pod:
        return "", set()
    podman = host.tool("podman")
    if not podman:
        return "", set()
    running = subprocess.run([podman, "ps", "-q", "--filter", f"pod={pod}"], capture_output=True, text=True, timeout=20, check=False)
    return (pod, blocked) if running.returncode == 0 and running.stdout.strip() else ("", set())


async def _run_ui_check(arguments: dict[str, Any], user: User, claims: dict[str, Any], db: Session, request: Request) -> dict:
    import asyncio

    from app.config import get_config
    from app.integrations.opencode import provider as opencode
    from app.integrations.opencode import reports, ui_check

    global _UI_CHECK_LOCK
    if not opencode.get_settings().get("ui_check"):
        raise HTTPException(status_code=404, detail="ui_check toolが見つかりません")
    session = str(claims.get("sub") or "").removeprefix("opencode:")
    port = int(get_config().server.port)
    out_dir = opencode.ui_verify_dir(session or "session")
    if _UI_CHECK_LOCK is None:
        _UI_CHECK_LOCK = asyncio.Semaphore(2)      # Chrome を何本も起こさない
    pod, extra_blocked = _ui_check_pod(claims)
    try:
        async with _UI_CHECK_LOCK:
            if pod:      # 箱の会話: 開発サーバーは箱の 127.0.0.1 にある。同じ pod の中で検査する（ホストの口は広げない）
                done = await ui_check.run_in_pod(arguments, out_dir, pod=pod,
                                                 blocked_ports=ui_check.box_blocked_ports({port, *extra_blocked}))
            else:
                done = await ui_check.run(arguments, out_dir, blocked_ports={port})
    except ui_check.UiCheckRefused as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except asyncio.TimeoutError as exc:
        raise HTTPException(status_code=504, detail=f"画面の検査が {ui_check.TOTAL_TIMEOUT_S} 秒で終わりませんでした") from exc
    body = reports.ReportBody.model_validate(ui_check.report_body(
        done["agg"], urls=done["planned"]["urls"], title=done["planned"]["title"], elapsed=done["elapsed"]))
    record = reports.save(body, owner_user_id=user.id, session=session, images_from=out_dir)
    audit.record(db, "opencode.ui_check", user=user, resource_type="opencode_report", resource_id=record["id"],
                 request=request, metadata={"verdict": body.verdict, "pages": len(done["planned"]["urls"]),
                                            "findings": len(body.findings), "seconds": round(done["elapsed"], 1)})
    return ui_check.short_result(done["agg"], report_id=record["id"], screenshots=done["screenshots"], elapsed=done["elapsed"])


def _report_tool() -> dict[str, Any]:
    from app.integrations.opencode.reports import REPORT_SCHEMA

    return {
        "name": REPORT_TOOL,
        "description": (
            "UI 検証・精密調査・コードレビューの結果を AONEXIS の画面へ渡す。作業の最後に 1 回呼ぶ。"
            "画面写真は撮ったときのファイル名で指す（AONEXIS が取り込む）。返り値の id を利用者へ伝える。"
        ),
        "inputSchema": execution.model_facing_schema(REPORT_SCHEMA),
    }


def _contract_threshold() -> int:
    from app.config import get_config

    try:
        return int(get_config().addons.agent_tool_contract_threshold)
    except Exception:  # noqa: BLE001 - 設定の都合で MCP を止めない
        return 0


def _contract_tool() -> dict[str, Any]:
    return {
        "name": CONTRACT_TOOL,
        "description": (
            "道具の引数の契約（入力 schema）を取り出す。一覧の説明に"
            "「契約はこの一覧に載せていない」と書かれている道具は、"
            "これで契約を読んでから呼ぶこと。name には一覧に出ている道具の名前を渡す。"
        ),
        "inputSchema": execution.model_facing_schema({
            "type": "object",
            "properties": {"name": {"type": "string"}},
            "required": ["name"],
            "additionalProperties": False,
        }),
    }


class AgentMcpCall(BaseModel):
    name: str = Field(min_length=1, max_length=192)
    arguments: dict[str, Any] = Field(default_factory=dict, max_length=64)


def _save_report(arguments: dict[str, Any], user: User, claims: dict[str, Any], db: Session, request: Request) -> dict:
    from pydantic import ValidationError

    from app.integrations.opencode import provider as opencode
    from app.integrations.opencode import reports

    try:
        body = reports.ReportBody.model_validate(arguments)
    except ValidationError as exc:
        first = exc.errors()[0] if exc.errors() else {}
        where = ".".join(str(part) for part in first.get("loc", ()))
        raise HTTPException(status_code=422, detail=f"報告の形が不正です: {where} {first.get('msg', '')}".strip()) from exc
    session = str(claims.get("sub") or "").removeprefix("opencode:")
    record = reports.save(body, owner_user_id=user.id, session=session,
                          images_from=opencode.ui_verify_dir(session) if session else None)
    audit.record(db, "opencode.report", user=user, resource_type="opencode_report",
                 resource_id=record["id"], request=request,
                 metadata={"kind": body.kind, "verdict": body.verdict, "findings": len(body.findings)})
    return {"id": record["id"], "missing_images": record["missing_images"],
            "message": "AONEXIS の OpenCode 画面の「結果」に表示しました"}


async def _run_research(arguments: dict[str, Any], user: User, claims: dict[str, Any], db: Session, request: Request) -> dict:
    from app.integrations.opencode import provider as opencode
    from app.integrations.opencode import reports, research
    from app.workflows.chat_router import SearchBody, _deep_search

    settings = opencode.get_settings()
    if not settings.get("research_tool"):
        raise HTTPException(status_code=404, detail="精密調査の道具は無効です")
    project_path: Path | None = None
    project_id = claims.get("project_id")
    if isinstance(project_id, str) and project_id:
        try:
            project_path = _resolve_project_directory(project_id, ".")
        except HTTPException:
            project_path = None
    if project_path is None:
        project_path = research.resolve_project(arguments.get("project_dir"), codedev=opencode.codedev_root())
    try:
        planned = research.plan(arguments, settings, project_path=project_path)
    except research.ResearchRefused as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    block = _team_research_block(worker_scope(claims), planned["sources"])
    if block:
        raise HTTPException(status_code=403, detail=block)
    body = SearchBody(
        query=planned["question"], mode="deep", level=planned["level"], shape=planned["shape"],
        base_url=str(settings.get("base_url") or ""), model=str(settings.get("model") or ""),
        source_types=planned["sources"], local_project_path=planned["project_path"],
    )
    try:
        result = await _deep_search(body)
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001 - 調査の失敗を道具の失敗として返す
        raise HTTPException(status_code=502, detail=f"調査に失敗しました: {str(exc)[:300]}") from exc
    report_body = reports.ReportBody.model_validate(
        research.to_report(planned["question"], result, refused=planned["refused"]))
    session = str(claims.get("sub") or "").removeprefix("opencode:")
    record = reports.save(report_body, owner_user_id=user.id, session=session, images_from=None)
    audit.record(db, "opencode.research", user=user, resource_type="opencode_report",
                 resource_id=record["id"], request=request,
                 metadata={"sources": planned["sources"], "level": planned["level"], "shape": planned["shape"],
                           "external": any(item in research.EXTERNAL_SOURCES for item in planned["sources"])})
    report_text = str(result.get("report") or "")
    from app.integrations.opencode import research as _research
    from app.workflows.research_verify import save_deep_result

    saved_research = save_deep_result(str(planned["question"]), result, created_by="mcp",
                                      local_sources=any(item in _research.LOCAL_SOURCES for item in planned["sources"]))
    return {
        "report_id": record["id"],
        **({"research_ref": saved_research["ref"]} if saved_research and saved_research.get("ref") else {}),
        "report": report_text[:research.REPORT_INLINE_CHARS],
        "truncated": len(report_text) > research.REPORT_INLINE_CHARS,
        "sources": [{"title": item["title"], "url": item["url"]} for item in report_body.model_dump()["sources"][:40]],
        "unverified": report_body.unverified,
        "used_sources": planned["sources"],
    }


def issue_opencode_token(user_id: int, correlation_id: str, *, project_id: str | None = None, lent: list[str] | tuple[str, ...] = ()) -> str:
    """lent は、この会話に触った借り手（desk_marks）。端末を許していない借り手なら、この鍵の道具が減る（_permissions）。"""
    safe = re.sub(r"[^A-Za-z0-9_-]", "", correlation_id)[:64]
    if not safe:
        raise ValueError("OpenCode correlation IDが不正です")
    from app.models_mgmt import node_router

    return tokens.issue(
        "control-deck",
        subject=f"opencode:{safe}",
        kind="agent-mcp",
        actor_user_id=user_id,
        project_id=project_id,
        lent=lent,
        unattended=node_router.is_background(),
        ttl_seconds=MCP_TOKEN_TTL_SECONDS,
    )


# 司令塔（Claude Code の Opus）の token（2026-12-05 利用者が許可「司令塔用の鍵を作る」）。Nexarch の道具だけを通し、
# ほかの道具はサーバー側で断る。呼ぶたびに監査へ残す。発行は本番の venv の中だけ（./deck.sh nexarch-orchestrator-token は作らない）。
ORCHESTRATOR_SUBJECT = "opencode:claude-orchestrator"


def issue_orchestrator_token(user_id: int) -> str:
    """司令塔の token（期限は OpenCode の会話と同じ 8 時間・作成した利用者に結びつく・Nexarch の道具だけ）。"""
    return issue_opencode_token(user_id, "claude-orchestrator")


# 端末から使う口（./deck.sh addon。Claude Code・Codex の MCP も同じ）。Add-on の道具と、プロジェクトの資料の受け渡しだけを通す。
CLI_SUBJECT = "opencode:cli"
CLI_TOOLS = frozenset({CONTRACT_TOOL, PROJECT_OUTPUT_GRANT_TOOL, PROJECT_INPUT_GRANT_TOOL})


# 端末の口に、頼まれたときだけ足す道具（./deck.sh addon mcp --with board,work）。コンソールで開いた Claude Code・Codex が、
# 掲示板で伝え合い、コマンドをほかの機械へ配れるようにする。本体の操作・診断・知識の道具は、ここからは出さない。
CLI_EXTRA = {"board": frozenset(board_tools.TOOLS), "work": frozenset({work_tools.RUN_TOOL, work_tools.STATUS_TOOL})}
CLI_EXTRA_PREFIX = "opencode:cli-with-"


def issue_cli_token(user_id: int, *, project_id: str | None = None, extra: tuple[str, ...] = ()) -> str:
    unknown = sorted(set(extra) - set(CLI_EXTRA))
    if unknown:
        raise ValueError(f"--with に使えるのは {', '.join(sorted(CLI_EXTRA))} です（{', '.join(unknown)}）")
    name = "cli" + ("-with-" + "-".join(sorted(set(extra))) if extra else "")
    return issue_opencode_token(user_id, name, project_id=project_id)


def is_cli(claims: dict[str, Any]) -> bool:
    sub = str(claims.get("sub") or "")
    return sub == CLI_SUBJECT or sub.startswith(CLI_EXTRA_PREFIX)


def cli_extra_tools(claims: dict[str, Any]) -> frozenset[str]:
    """端末の鍵が、Add-on の道具のほかに使える道具の名前（--with で頼んだ分だけ）。"""
    sub = str(claims.get("sub") or "")
    if not sub.startswith(CLI_EXTRA_PREFIX):
        return frozenset()
    names: set[str] = set()
    for part in sub.removeprefix(CLI_EXTRA_PREFIX).split("-"):
        names |= CLI_EXTRA.get(part, frozenset())
    return frozenset(names)


def is_orchestrator(claims: dict[str, Any] | None) -> bool:
    return str((claims or {}).get("sub") or "") == ORCHESTRATOR_SUBJECT


# Nexarch の AI チームの担い手の token（brief C・2026-11-28）。subject が opencode:team-<team>-<task>[-ro] なら
# チームと仕事に結びつく担い手で、-ro は読み取りの役割（explore・review）。サーバー側で書く道具を断るのに使う。
TEAM_WORKER_SUBJECT = re.compile(r"^opencode:team-(t[0-9a-f]{8})-(\d{1,6})(-ro)?$")


def agent_mcp_url() -> str:
    """ControlDeck の MCP の口（担い手の橋渡しが指す先。本番のポート）。"""
    from app.config import get_config

    return f"http://127.0.0.1:{get_config().server.port}/api/v1/addons/agent-mcp"


def issue_worker_token(user_id: int, team_id: str, task_id: int, *, readonly: bool = False) -> str:
    """担い手の短命 token（期限は OpenCode の会話と同じ・作成した利用者に結びつく・チームと仕事が subject に入る）。"""
    return issue_opencode_token(user_id, f"team-{team_id}-{task_id}" + ("-ro" if readonly else ""))


def worker_scope(claims: dict[str, Any] | None) -> dict | None:
    """チームの担い手の token なら {team, task, readonly}。そうでなければ None（ふつうの OpenCode の会話）。"""
    match = TEAM_WORKER_SUBJECT.fullmatch(str((claims or {}).get("sub") or ""))
    if match is None:
        return None
    return {"team": match.group(1), "task": int(match.group(2)), "readonly": match.group(3) is not None}


# 読み取りの担い手（explore・review）には渡さない・呼んでも断る道具（サーバー側で拒否）。
# report・research・knowledge・lab の見る道具は結果を出すだけなので渡す。
_WORKER_WRITE_TOOLS = frozenset({
    NEXARCH_REQUEST_TOOL, NEXARCH_TASK_TOOL, NEXARCH_FINISH_TOOL, LAB_RUN_START_TOOL, LAB_RUN_STOP_TOOL,
    PROJECT_OUTPUT_GRANT_TOOL, PROJECT_INPUT_GRANT_TOOL, NEXARCH_ROLES_TOOL, NEXARCH_SETTINGS_TOOL,
    CAST_IMPORT_TOOL, CAST_REQUEST_TOOL, CAST_LINES_TOOL, WORK_RUN_TOOL, WORK_STATUS_TOOL,
})


def _reject_readonly_worker(scope: dict | None, name: str) -> None:
    """読み取りの担い手（explore・review）には書く道具を渡さない（サーバー側で断る）。"""
    if scope and scope["readonly"] and name in _WORKER_WRITE_TOOLS:
        raise HTTPException(status_code=404, detail=f"読み取りの担い手には提供していない道具です: {name}")


def _team_research_block(scope: dict | None, sources: list) -> str:
    """チームの担い手の調査で、外へ出る情報源がチームの設定に反するときの理由。空なら通す。

    チームの設定（web_research・local_only）はチームリーダーの research(web) と同じ決まりを担い手にも適用する。
    チームが消えた後の token は、ふつうの会話と同じ扱い（グローバルの許可だけ見る）。"""
    if not scope:
        return ""
    from app.integrations.opencode.research import EXTERNAL_SOURCES

    if not any(source in EXTERNAL_SOURCES for source in sources or []):
        return ""
    try:
        from app.commander import leader_mcp

        team = leader_mcp._read(scope["team"])  # noqa: SLF001
    except Exception:  # noqa: BLE001
        return ""
    if team.get("local_only"):
        return "このチームは閉じたチーム（ローカルだけ）なので、Web の調査はできません"
    if team.get("web_research", True) is False:
        return "このチームでは Web の調査が禁止されています（設定 web_research が false）"
    return ""


RENEW_HEADER = "X-Control-Deck-MCP-Token"


def _renewed_token(claims: dict[str, Any]) -> str | None:
    """残りが半分を切っていたら、同じ範囲で新しいトークンを返す。

    OpenCode の session は何日も開いたままになる。TTL を切ると 8 時間で MCP が
    使えなくなり、利用者からは「トークンが無い」としか見えない。かといって TTL を
    伸ばすと、設定ファイルが漏れたときの露出が延びる。使われている限り更新する
    形にして、放置された session は従来どおり期限で切れるようにする。
    """
    expires_at = claims.get("exp")
    if not isinstance(expires_at, int):
        return None
    if expires_at - int(time.time()) > MCP_TOKEN_TTL_SECONDS // 2:
        return None
    subject = str(claims.get("sub") or "")
    correlation = subject.removeprefix("opencode:")
    actor_user_id = claims.get("actor_user_id")
    if not correlation or not isinstance(actor_user_id, int):
        return None
    project_id = claims.get("project_id")
    try:
        return issue_opencode_token(
            actor_user_id, correlation,
            project_id=project_id if isinstance(project_id, str) else None,
            lent=claims.get("lent") or (),
        )
    except ValueError:
        return None


def _offer_renewal(response: Response, claims: dict[str, Any]) -> None:
    token = _renewed_token(claims)
    if token is not None:
        response.headers[RENEW_HEADER] = token


def _bearer_user(
    authorization: str | None,
    db: Session,
    request: Request | None = None,
) -> tuple[User, dict[str, Any]]:
    # 期限切れの token は loopback からでも通さない（漏れた古い token が永続的に使えてしまうため。
    # 2026-11-29 安全の監査 6）。何日も開く session は、橋が定期的に問い合わせて token を更新し続ける
    # （addon_mcp_bridge._keepalive_loop。host は期限の半分を切ると RENEW_HEADER で新しい token を返す）。
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="OpenCode Add-on MCP tokenが必要です")
    try:
        claims = tokens.verify(
            authorization.removeprefix("Bearer ").strip(),
            addon_id="control-deck",
            kind="agent-mcp",
            max_ttl_seconds=MCP_TOKEN_TTL_SECONDS,
        )
    except tokens.AddonTokenError as exc:
        raise HTTPException(status_code=401, detail="OpenCode Add-on MCP tokenが無効です") from exc
    subject = claims.get("sub")
    actor_user_id = claims.get("actor_user_id")
    if not isinstance(subject, str) or _SUBJECT.fullmatch(subject) is None or not isinstance(actor_user_id, int):
        raise HTTPException(status_code=401, detail="OpenCode Add-on MCP tokenが無効です")
    user = db.get(User, actor_user_id)
    if user is None or not user.is_active or "workflows.run" not in user_permissions(user):
        raise HTTPException(status_code=403, detail="Add-on agent toolを利用できません")
    _attend(claims)
    return user, claims


# 端末を許していない機械が触った会話・作業場の AI から外す力。terminal.use は、AI チーム（作業場所と確認のコマンドが箱の外で動く）。
# settings.manage は、本番の操作・診断・有料の計算機・ほかの機械のファイル（許した相手の、そのまた先の機械）
_NEEDS_SHELL = frozenset({"terminal.use", "settings.manage"})


def _asked_by(claims: dict[str, Any]) -> set[str]:
    """この鍵の仕事に触った、ほかの機械。鍵に書いた物と、いま付いている印の両方。"""
    job = str(claims.get("sub") or "").removeprefix("opencode:")
    if is_cli(claims) or is_orchestrator(claims):           # この機械の端末から使う鍵
        return set()
    if re.fullmatch(r"chat-[0-9a-f]{12}", job):
        now = desk_marks.who(desk_marks.SERVER + job.removeprefix("chat-"))
    elif job.startswith("sandbox-"):
        now = desk_marks.who(desk_marks.BOX + job.removeprefix("sandbox-"))
    else:
        scope = worker_scope(claims)
        talk = _team_conversation(scope["team"]) if scope else _conversation_of(claims)
        now = desk_marks.who(desk_marks.TALK + talk) if talk else []
    return {*(claims.get("lent") or ()), *now}


def _team_conversation(team_id: str) -> str:
    """チームを頼んだ会話。"""
    from app.commander import leader_mcp

    try:
        return str((leader_mcp._read(team_id).get("origin") or {}).get("conversation_id") or "")  # noqa: SLF001
    except leader_mcp.ToolError:
        return ""


def _permissions(user: User, claims: dict[str, Any]) -> set[str]:
    """この鍵の道具が持つ権限。一覧も呼び出しも、必ずここを通す。許しは毎回見るので、外すと動いている会話にもすぐ効く。"""
    allowed = user_permissions(user)
    return allowed - _NEEDS_SHELL if desk_marks.limited(_asked_by(claims)) else allowed


def _attend(claims: dict[str, Any]) -> None:
    """この呼び出しは、だれの頼みか。チームの担い手なら板の記録、ほかは鍵を作った時の印（鍵の更新でも引き継ぐ）。"""
    from app.commander import teams
    from app.models_mgmt import node_router

    scope = worker_scope(claims)
    team = next((t for t in teams.load_all() if t["id"] == scope["team"]), {}) if scope else {}
    node_router.attend(claims.get("unattended") is not True and team.get("unattended") is not True)


def _eligible_output_addons(permissions: set[str]) -> list[str]:
    if not {"project_lab.view", "files.edit"}.issubset(permissions):
        return []
    addon_ids = {str(item["addon_id"]) for item in execution.discover("agent_tools", permissions)}
    eligible: list[str] = []
    for addon_id in sorted(addon_ids):
        try:
            current = registry.status(addon_id)
        except registry.AddonRegistryError:
            continue
        if current.get("enabled") and _OUTPUT_CAPABILITIES.issubset(current.get("granted_capabilities", [])):
            eligible.append(addon_id)
    return eligible


def _project_output_tool(project_id: object, permissions: set[str]) -> dict[str, Any] | None:
    if not isinstance(project_id, str):
        return None
    addons = _eligible_output_addons(permissions)
    if not addons:
        return None
    return {
        "name": PROJECT_OUTPUT_GRANT_TOOL,
        "description": "現在のAONEXIS project内に、選択したAdd-on用の短期output grantを作成します。",
        # Add-on由来のtoolと同じく、制約付きデコーダが展開できない長さ制約は落とす。
        # 実際の上限は _resolve_project_directory が引き続き強制する。
        "inputSchema": execution.model_facing_schema({
            "type": "object",
            "properties": {
                "addon_id": {"type": "string", "enum": addons},
                "relative_directory": {"type": "string", "minLength": 1, "maxLength": 512,
                                       "description": "A folder inside the project, e.g. assets/images. Created if missing. Not '.' and not an absolute path."},
            },
            "required": ["addon_id", "relative_directory"],
            "additionalProperties": False,
        }),
    }


def _eligible_input_addons(permissions: set[str]) -> list[str]:
    # 読むだけなので、書く側（files.edit）は要らない。project を見られる人が
    # 既に見られる file を、その project の add-on に渡すだけである。
    if "project_lab.view" not in permissions:
        return []
    addon_ids = {str(item["addon_id"]) for item in execution.discover("agent_tools", permissions)}
    eligible: list[str] = []
    for addon_id in sorted(addon_ids):
        try:
            current = registry.status(addon_id)
        except registry.AddonRegistryError:
            continue
        if current.get("enabled") and _INPUT_CAPABILITIES.issubset(current.get("granted_capabilities", [])):
            eligible.append(addon_id)
    return eligible


def _project_input_tool(project_id: object, permissions: set[str]) -> dict[str, Any] | None:
    if not isinstance(project_id, str):
        return None
    addons = _eligible_input_addons(permissions)
    if not addons:
        return None
    return {
        "name": PROJECT_INPUT_GRANT_TOOL,
        "description": (
            "現在のAONEXIS project内のfileを、選択したAdd-onに読ませるための短期grantを"
            "作成します。返ったgrant_idは、そのAdd-onのtoolで参照画像などとして渡せます。"
        ),
        "inputSchema": execution.model_facing_schema({
            "type": "object",
            "properties": {
                "addon_id": {"type": "string", "enum": addons},
                "relative_path": {"type": "string", "minLength": 1, "maxLength": 512},
            },
            "required": ["addon_id", "relative_path"],
            "additionalProperties": False,
        }),
    }


def _resolve_project_file(project_id: str, relative_path: object) -> Path:
    """project の中の file を指す。指せなければ理由を言って断る。

    directory 版と同じ道筋を通す——`..` も絶対 path も symlink での抜けも、
    解決した後に project の中かどうかで見る。
    """
    resolved = _resolve_project_member(project_id, relative_path)
    if not resolved.is_file():
        raise HTTPException(status_code=422, detail="project内のfileを指定してください")
    return resolved


def _resolve_project_member(project_id: str, relative_directory: object) -> Path:
    """project の中の一点を指す。file か directory かはここでは見ない。"""
    if not isinstance(relative_directory, str) or len(relative_directory) > 512:
        raise HTTPException(status_code=422, detail="project内のpathが不正です")
    if "\\" in relative_directory:
        raise HTTPException(status_code=422, detail="project内のpathが不正です")
    normalized = relative_directory
    parts = normalized.split("/")
    if (
        not normalized or normalized.startswith(("/", "~")) or normalized in {".", "./"}
        or any(part in {"", ".", ".."} for part in parts) or "\x00" in normalized
    ):
        raise HTTPException(status_code=422, detail="project directoryが不正です")
    try:
        project = project_lab.resolve_project(project_id)
        resolved = (project / normalized).resolve(strict=True)
    except (project_lab.ProjectLabError, FileNotFoundError, OSError) as exc:
        raise HTTPException(status_code=422, detail="project内のpathが見つかりません") from exc
    if not resolved.is_relative_to(project):
        raise HTTPException(status_code=422, detail="project外は指定できません")
    return resolved


def _resolve_project_directory(project_id: str, relative_directory: object) -> Path:
    resolved = _resolve_project_member(project_id, relative_directory)
    if not resolved.is_dir():
        raise HTTPException(status_code=422, detail="project内のdirectoryを指定してください")
    return resolved


def _output_directory(project_id: str, relative_directory: object) -> Path:
    """書き出し先のフォルダ。まだ無ければ、project の中にだけ作る（無いと断ると、agent が作り方を探して何度も頼み直す）。"""
    try:
        return _resolve_project_directory(project_id, relative_directory)
    except HTTPException as exc:
        if not isinstance(exc.__cause__, FileNotFoundError):
            raise
    project = project_lab.resolve_project(project_id).resolve()
    target = (project / str(relative_directory)).resolve()          # 途中の symlink が外を指していれば、ここで外に出る
    if not target.is_relative_to(project):
        raise HTTPException(status_code=422, detail="project directoryが不正です")
    try:
        target.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise HTTPException(status_code=422, detail=f"フォルダを作れません: {exc.strerror}") from exc
    return _resolve_project_directory(project_id, relative_directory)


# 生成物を project へ置くツールは project_output_grant を必須にしている。agent は
# その grant を自分で作ってから呼ぶ必要があり、手順が1つ増えるぶん「生成はできた
# のに置けない」で止まりやすい。
#
# 自動で作っても境界は変わらない。作るのは呼ばれている add-on のぶんだけで、置き先は
# token が指している今の project の中に限られ、必要な権限も明示発行と同じものを見る。
# つまり agent が自分で control_deck.project_output_grant を呼べば得られるものと同じで、
# 省けるのは手順だけである。置き先を選びたいときは今までどおり明示的に呼べばよい。
AUTO_OUTPUT_DIRECTORY = project_lab.OUTPUT_DIRECTORY


def _auto_output_grant(
    addon_id: str, project_id: object, permissions: set[str], user: User,
) -> str | None:
    """置き先の grant を自動で作る。作れないときは None を返す。

    ここで例外にしない。grant が無いまま進めば add-on 側の入力検証が
    「grant が要る」と言うので、そちらの方が理由が伝わる。
    """
    if not isinstance(project_id, str) or addon_id not in _eligible_output_addons(permissions):
        return None
    try:
        directory = project_lab.output_directory(project_lab.resolve_project(project_id))
        grant = runtime_grants.create(addon_id, user.id, str(directory), "export")
    except (OSError, project_lab.ProjectLabError, runtime_grants.GrantError):
        return None
    # 公開用の metadata は grant_id を返す（内部の id ではない）。
    value = grant.get("grant_id")
    return value if isinstance(value, str) else None


@router.get("/tools")
async def list_tools(
    request: Request,
    response: Response,
    authorization: str | None = Header(default=None),
    db: Session = Depends(get_db),
):
    user, claims = _bearer_user(authorization, db, request)
    _offer_renewal(response, claims)
    permissions = await asyncio.to_thread(_permissions, user, claims)
    scope = worker_scope(claims)
    readonly_worker = bool(scope and scope["readonly"])
    threshold = _contract_threshold()
    # Add-on の道具（動的）は読み取りの担い手へは出さない（書く・重い処理が多いので、役割に合わない）
    tools = [] if readonly_worker or is_orchestrator(claims) else await execution.agent_mcp_tools(permissions, contract_threshold=threshold)
    for factory in (_project_output_tool, _project_input_tool):
        if readonly_worker:
            continue
        project_tool = factory(claims.get("project_id"), permissions)
        if project_tool is not None:
            tools.append(project_tool)
    if is_cli(claims):
        extra = cli_extra_tools(claims)
        more = [*(board_tools.definitions() if "workflows.run" in permissions else []), *work_tools.definitions(permissions, worker=False)] if extra else []
        return {"tools": [*tools, *([_contract_tool()] if threshold > 0 and tools else []), *(t for t in more if t["name"] in extra)]}
    for cast_tool in cast_tools.definitions(claims.get("project_id"), permissions):
        if not (readonly_worker and cast_tool["name"] in cast_tools.WRITE_TOOLS):
            tools.append({**cast_tool, "inputSchema": execution.model_facing_schema(cast_tool["inputSchema"])})
    if threshold > 0 and tools:
        tools.append(_contract_tool())
    tools.append(_report_tool())
    ui_check_tool = None if readonly_worker else _ui_check_tool()
    if ui_check_tool is not None:
        tools.append(ui_check_tool)
    research = _research_tool()
    if research is not None:
        tools.append(research)
    if "settings.manage" in permissions:
        tools.append(_diagnostics_tool())
    if "workflows.run" in permissions:
        tools.append(_knowledge_tool())
        tools.extend(_noesis_tool_definitions())
        tools.extend(board_tools.definitions())
        tools.extend(patent_tools.mcp_tool_definitions())
        tools.extend(research_store.mcp_tool_definitions())
    if skill_serve.has_any("mcp"):
        tools.extend(_skill_tools())
    if "settings.manage" in permissions and not readonly_worker:
        tools.extend(_runpod_tool_definitions())
    tools.extend(t for t in _lab_tools(permissions) if not (readonly_worker and t["name"] in _WORKER_WRITE_TOOLS))
    if not readonly_worker:
        tools.extend(work_tools.definitions(permissions, worker=scope is not None))
    if scope is None:
        tools.extend(await asyncio.to_thread(machine_tools.definitions, permissions))
    tools.extend(_nexarch_tools(claims.get("project_id"), permissions, orchestrator=is_orchestrator(claims)))
    tools.extend(_swarm_tools(scope))
    level = ops_level(request, permissions, claims)
    if level:
        tools.extend(t for t in ops_tools.tool_definitions() if ops_tool_allowed(level, t["name"]))
    if is_orchestrator(claims):      # 司令塔には Nexarch の道具だけを見せる（呼び出しも call_tool で断る）
        tools = [t for t in tools if t.get("name") in NEXARCH_ORCHESTRATOR_TOOLS]
    return {"tools": tools}


async def _call_ops(body: "AgentMcpCall", user: User, permissions: set[str], claims: dict[str, Any], db: Session,
                    request: Request) -> dict:
    """本番の道具。許可が無ければ「道具が無い」と同じ 404（有無を教えない）。操作は成否とも監査に残す。"""
    if not ops_tool_allowed(ops_level(request, permissions, claims), body.name):
        raise HTTPException(status_code=404, detail="ops toolが見つかりません")
    mutating = body.name in ops_tools.MUTATING_TOOLS
    target = next((body.arguments[key] for key in ("unit", "addon_id", "alias", "job_id") if isinstance(body.arguments.get(key), str)), None)
    metadata = {"tool": body.name.rsplit(".", 1)[-1], "sandbox": request.headers.get(SANDBOX_HEADER, ""),
                "unit": target[:100] if target else None,
                "dry_run": body.arguments.get("dry_run") is True,
                "reason": ops_tools._redact(str(body.arguments.get("reason") or ""))[:200]}
    try:
        out = await ops_tools.run_async(body.name, body.arguments, user.id)
    except ops_tools.OpsError as exc:
        if mutating:
            audit.record(db, "ops.tool", user=user, resource_type="system", resource_id=metadata["tool"], result="failure",
                         request=request, metadata={**metadata, "error": exc.detail[:200]})
        raise HTTPException(status_code=exc.status, detail=exc.detail) from exc
    if mutating:
        audit.record(db, "ops.tool", user=user, resource_type="system", resource_id=metadata["tool"], request=request, metadata=metadata)
    return out


async def _with_dev_context(arguments: dict[str, Any]) -> dict[str, Any]:
    """依頼書の下書き（AI アシスタントの nexarch_team_request）へ、完了の条件（受け入れ条件の後ろ）と関連する知識（背景の後ろ）を足す。
    依頼の文（目的＋背景）を串刺し検索に通し、点数が近いものだけ（knowledge/dev_context.py）。下書きなので利用者がカードで直せる。
    設定 dev_context が切・失敗・近いものが無いときは何も足さない。"""
    from app.integrations.opencode import provider as opencode_provider
    from app.knowledge import dev_context

    try:
        if not isinstance(arguments.get("goal"), str):
            return arguments
        import asyncio as _asyncio

        if not (await _asyncio.to_thread(opencode_provider.get_settings)).get("dev_context", True):
            return arguments
        task = " ".join(str(arguments.get(k) or "") for k in ("goal", "background"))
        ctx = await dev_context.build(task, consumer="cloud")
        return dev_context.enrich_brief(arguments, ctx) if ctx.text else arguments
    except Exception:  # noqa: BLE001 - 足せなくても下書きは作る
        logger.info("依頼書への知識の追加に失敗しました（足さずに続けます）", exc_info=True)
        return arguments


@router.post("/call")
async def call_tool(
    body: AgentMcpCall,
    request: Request,
    response: Response,
    authorization: str | None = Header(default=None),
    db: Session = Depends(get_db),
):
    user, claims = _bearer_user(authorization, db, request)
    _offer_renewal(response, claims)
    permissions = await asyncio.to_thread(_permissions, user, claims)
    scope = worker_scope(claims)
    if scope and scope["readonly"]:
        _reject_readonly_worker(scope, body.name)
    if is_cli(claims) and body.name.startswith("control_deck.") and body.name not in CLI_TOOLS | cli_extra_tools(claims):
        raise HTTPException(status_code=404, detail="端末からは、Add-on の道具だけを使えます")
    if is_orchestrator(claims):
        # 司令塔は Nexarch の道具だけ。読む道具も含めて呼ぶたびに監査へ残す
        if body.name not in NEXARCH_ORCHESTRATOR_TOOLS:
            raise HTTPException(status_code=403, detail="司令塔の鍵では Nexarch の道具だけを使えます")
        audit.record(db, "nexarch.orchestrator_tool", user=user, resource_type="commander_team",
                     resource_id=str(body.arguments.get("team_id") or "-")[:16], request=request,
                     metadata={"tool": body.name.rsplit(".", 1)[-1],
                               **({"inputs": len(body.arguments["inputs"])} if isinstance(body.arguments.get("inputs"), list) else {})})
    if body.name == CONTRACT_TOOL:
        if _contract_threshold() <= 0 or set(body.arguments) != {"name"}:
            raise HTTPException(status_code=404, detail="tool contract toolが見つかりません")
        requested = body.arguments.get("name")
        if not isinstance(requested, str):
            raise HTTPException(status_code=422, detail="道具の名前を渡してください")
        contract = await execution.agent_contract(requested, permissions)
        if contract is None:
            raise HTTPException(status_code=404, detail="Add-on agent toolが見つかりません")
        return {"name": requested, "inputSchema": contract}
    if body.name == REPORT_TOOL:
        return _save_report(body.arguments, user, claims, db, request)
    if body.name == UI_CHECK_TOOL:
        if scope and scope["readonly"]:
            raise HTTPException(status_code=404, detail="ui_check toolが見つかりません")
        return await _run_ui_check(body.arguments, user, claims, db, request)
    if body.name in ops_tools.OPS_TOOLS:
        return await _call_ops(body, user, permissions, claims, db, request)
    if body.name == DIAGNOSTICS_TOOL:
        if "settings.manage" not in permissions or not set(body.arguments) <= {"hours"}:
            raise HTTPException(status_code=404, detail="diagnostics toolが見つかりません")
        hours = body.arguments.get("hours", 24)
        if not isinstance(hours, (int, float)) or not 1 <= hours <= 168:
            raise HTTPException(status_code=422, detail="hours は 1〜168 です")
        import asyncio as _asyncio

        from app.diagnostics import report as diagnostics_report

        data = await _asyncio.to_thread(diagnostics_report.build, float(hours))
        audit.record(db, "diagnostics.report", user=user, resource_type="system", resource_id="diagnostics",
                     request=request, metadata={"hours": hours, "via": "agent_mcp"})
        return {"report_markdown": diagnostics_report.to_markdown(data)}
    if body.name in SWARM_TOOLS:
        import asyncio as _asyncio

        if not scope or body.name not in {t["name"] for t in _swarm_tools(scope)}:
            raise HTTPException(status_code=404, detail="swarm toolが見つかりません")
        out = await _asyncio.to_thread(_run_swarm_tool, body.name, body.arguments, scope)
        audit.record(db, "nexarch.worker_tool", user=user, resource_type="commander_team", resource_id=scope["team"], request=request,
                     metadata={"tool": body.name.rsplit(".", 1)[-1], "task_id": scope["task"]})
        return out
    if body.name in NEXARCH_ORCHESTRATOR_TOOLS:
        import asyncio as _asyncio

        arguments = body.arguments
        if body.name == NEXARCH_REQUEST_TOOL and not is_orchestrator(claims):
            arguments = await _with_dev_context(arguments)      # 依頼書の下書きへ第二の脳の知識と検証の基準を足す
        out = await _asyncio.to_thread(_run_nexarch, body.name, arguments, claims, permissions)
        if body.name in NEXARCH_MUTATING_TOOLS:
            audit.record(db, "nexarch.assistant_tool", user=user, resource_type="commander_team",
                         resource_id=str(body.arguments.get("team_id") or ""), request=request,
                         metadata={"tool": body.name.rsplit(".", 1)[-1], "action": body.arguments.get("action") or body.arguments.get("kind"),
                                   "task_id": body.arguments.get("task_id"), "confirmed": body.arguments.get("confirmed_by_user") is True,
                                   **({"fields": [k for k in ("settings", "leader", "members") if k in body.arguments]}
                                      if body.name == NEXARCH_SETTINGS_TOOL else {})})
        return out
    if body.name in LAB_TOOLS:
        import asyncio as _asyncio

        return await _asyncio.to_thread(_run_lab_tool, body.name, body.arguments, user, permissions, db, request)
    if body.name in work_tools.TOOLS:
        return await work_tools.run(body.name, body.arguments, user=user, claims=claims, scope=scope, permissions=permissions, db=db, request=request)
    if body.name == MACHINE_FILES_TOOL and scope is None:
        return await machine_tools.run(body.arguments, user=user, claims=claims, permissions=permissions, db=db, request=request)
    if body.name in RUNPOD_TOOLS:
        if "settings.manage" not in permissions:
            raise HTTPException(status_code=404, detail="runpod toolが見つかりません")
        out = await _run_runpod_tool(body.name, body.arguments)
        if body.name in _RUNPOD_MUTATING:
            audit.record(db, "runpod.mcp_tool", user=user, resource_type="runpod", resource_id=body.name.rsplit(".", 1)[-1], request=request,
                         result="denied" if out.get("is_error") else "success",
                         metadata={"tool": body.name.rsplit(".", 1)[-1], "id": str(body.arguments.get("id") or body.arguments.get("pod_id") or "")[:64]})
        return out
    if body.name == RESEARCH_TOOL:
        return await _run_research(body.arguments, user, claims, db, request)
    if body.name in SKILL_TOOLS:
        if not skill_serve.has_any("mcp"):
            raise HTTPException(status_code=404, detail="skill toolが見つかりません")
        return await _run_skill_tool(body.name, body.arguments, user)
    if body.name == KNOWLEDGE_TOOL:
        if "workflows.run" not in permissions:
            raise HTTPException(status_code=404, detail="knowledge toolが見つかりません")
        return await _run_knowledge(body.arguments)
    if body.name in PATENT_TOOLS:
        if "workflows.run" not in permissions:
            raise HTTPException(status_code=404, detail="patent toolが見つかりません")
        return await _run_patent_tool(body.name, body.arguments, user, db, request)
    if body.name in RESEARCH_STORE_TOOLS:
        if "workflows.run" not in permissions:
            raise HTTPException(status_code=404, detail="research toolが見つかりません")
        import asyncio as _asyncio

        return await _asyncio.to_thread(research_store.run_mcp, body.name, body.arguments)
    if body.name in NOESIS_TOOLS:
        if "workflows.run" not in permissions:
            raise HTTPException(status_code=404, detail="noesis toolが見つかりません")
        return await _run_noesis_tool(body.name, body.arguments)
    if body.name in BOARD_TOOLS:
        if "workflows.run" not in permissions:
            raise HTTPException(status_code=404, detail="board toolが見つかりません")
        return await board_tools.run_async(body.name, body.arguments)
    if body.name in CAST_TOOLS:
        out = await cast_tools.run(body.name, body.arguments, project_id=claims.get("project_id"), user=user,
                                   permissions=permissions, db=db, request=request)
        return out
    if body.name == PROJECT_OUTPUT_GRANT_TOOL:
        project_id = claims.get("project_id")
        available = _project_output_tool(project_id, permissions)
        addon_id = body.arguments.get("addon_id")
        relative_directory = body.arguments.get("relative_directory")
        allowed = (
            available is not None
            and isinstance(addon_id, str)
            and addon_id in available["inputSchema"]["properties"]["addon_id"]["enum"]
            and set(body.arguments) == {"addon_id", "relative_directory"}
        )
        if not allowed or not isinstance(project_id, str):
            raise HTTPException(status_code=404, detail="project output grant toolが見つかりません")
        directory = _output_directory(project_id, relative_directory)
        try:
            result = runtime_grants.create(addon_id, user.id, str(directory), "export")
        except runtime_grants.GrantError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        audit.record(
            db,
            "addon.agent_mcp.project_output_grant",
            user=user,
            resource_type="addon",
            resource_id=addon_id,
            request=request,
            metadata={"project_id": project_id, "directory_depth": len(Path(str(relative_directory)).parts)},
        )
        return result
    if body.name == PROJECT_INPUT_GRANT_TOOL:
        project_id = claims.get("project_id")
        available = _project_input_tool(project_id, permissions)
        addon_id = body.arguments.get("addon_id")
        relative_path = body.arguments.get("relative_path")
        allowed = (
            available is not None
            and isinstance(addon_id, str)
            and addon_id in available["inputSchema"]["properties"]["addon_id"]["enum"]
            and set(body.arguments) == {"addon_id", "relative_path"}
        )
        if not allowed or not isinstance(project_id, str):
            raise HTTPException(status_code=404, detail="project input grant toolが見つかりません")
        target_file = _resolve_project_file(project_id, relative_path)
        try:
            result = runtime_grants.create(addon_id, user.id, str(target_file), "read")
        except runtime_grants.GrantError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        audit.record(
            db,
            "addon.agent_mcp.project_input_grant",
            user=user,
            resource_type="addon",
            resource_id=addon_id,
            request=request,
            metadata={"project_id": project_id, "path_depth": len(Path(str(relative_path)).parts)},
        )
        return result
    if scope and scope["readonly"]:
        # Add-on の道具（動的）はすべて書く・重い処理なので、読み取りの担い手には断る
        raise HTTPException(status_code=404, detail=f"読み取りの担い手には Add-on の道具は使えません: {body.name}")
    target = await execution.agent_mcp_target(body.name, permissions)
    if target is None:
        raise HTTPException(status_code=404, detail="Add-on agent toolが見つかりません")
    addon_id, contribution_id = target
    arguments = dict(body.arguments)
    if "project_output_grant" not in arguments:
        schema = await execution.agent_schema(addon_id, contribution_id, permissions=permissions)
        if "project_output_grant" in (schema.get("required") or []):
            issued = _auto_output_grant(addon_id, claims.get("project_id"), permissions, user)
            if issued is not None:
                arguments["project_output_grant"] = issued
                audit.record(
                    db,
                    "addon.agent_mcp.auto_output_grant",
                    user=user,
                    resource_type="addon",
                    resource_id=addon_id,
                    request=request,
                    metadata={
                        "project_id": str(claims.get("project_id")),
                        "directory": AUTO_OUTPUT_DIRECTORY,
                        "contribution_id": contribution_id,
                    },
                )
    try:
        job = await execution.create_agent_tool_job(
            addon_id,
            contribution_id,
            arguments,
            owner_user_id=user.id,
            permissions=permissions,
        )
        job.project_id = claims.get("project_id")
        if addon_id == "media-forge" and contribution_id == "media.generate":
            job.mcp_subject = claims.get("sub")
        result = await execution.wait_agent_tool_job(job)
    except execution.AddonExecutionError as exc:
        audit.record(
            db,
            "addon.agent_mcp",
            user=user,
            resource_type="addon",
            resource_id=addon_id,
            result="failure",
            request=request,
            metadata={"contribution_id": contribution_id, "result_code": exc.code},
        )
        raise HTTPException(status_code=exc.status_code, detail=exc.public_detail()) from exc
    audit.record(
        db,
        "addon.agent_mcp",
        user=user,
        resource_type="addon",
        resource_id=addon_id,
        request=request,
        metadata={"contribution_id": contribution_id, "job_id": job.id},
    )
    received = await asyncio.to_thread(inbox.of_job, job.id) if await asyncio.to_thread(registry.machine_of, addon_id) else []
    return {**result, "received": received} if received else result          # ほかの機械で作って、この機械に届いた物
