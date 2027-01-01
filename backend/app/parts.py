"""AONEXIS の組み立ての表。どの口（ROUTERS）と常駐の仕事（LOOPS）を、どの形で読み込むかを、ここ 1 か所で決める（docs/design-one-code.md）。

形は 2 つ（設定 server.form。環境変数 CONTROL_DECK_FORM が優先）:
- full  画面もふくめて全部。表の全部を、書いた順に読み込む（既定）
- lend  貸す専用。画面を持たず、ほかの機械へ貸す物だけ。各行の lend の欄に従う:
          （空）   読み込まない。部品の import もしないので、その分のメモリを使わない
          NOW      起動と同時
          "/chat"  つながっている機械が、その道を初めて使ったとき（Later）。よそから使われない間は読み込まない
          TOOLS    この機械の中のプログラム（OpenCode・担い手・道具の命令）が、道具の口を初めて使ったとき（Later）
起動の支度のうち full だけの物は、main.py の lifespan の `if full:` にある。
"""
from __future__ import annotations

import asyncio
import logging
import os
from collections.abc import Callable, Coroutine
from functools import lru_cache
from importlib import import_module
from operator import attrgetter
from typing import Any, NamedTuple

from fastapi import Depends, FastAPI
from starlette.responses import JSONResponse
from starlette.routing import BaseRoute, Match
from starlette.types import Receive, Scope, Send
from starlette.websockets import WebSocketClose

logger = logging.getLogger("control_deck.parts")

API = "/api/v1"
NOW = "now"
TOOLS = "/addons/agent-mcp"


@lru_cache
def lends() -> bool:
    """貸す専用の形か。控えの組にいる機械（司令塔と、その代わりになる機械）は全部の機能が要るので、いつも full。"""
    from app.config import get_config
    from app.standby import role

    if (os.environ.get("CONTROL_DECK_FORM") or get_config().server.form) != "lend":
        return False
    if role.load()["peer"]:
        logger.warning("控えの組にいる機械なので、貸す専用の形（server.form: lend）にせず、全部の形で起動します")
        return False
    return True


# ---------------------------------------------------------------- 口
class Router(NamedTuple):
    where: str                       # "部品" か "部品:名前"（名前が無ければ router）
    lend: str = ""
    prefix: str = API
    chat_space: bool = False         # 会話の添付の置き場の番（会話の持ち主だけ）を付ける。名前か参照を要求に書ける口の全部に付ける


ROUTERS: tuple[Router, ...] = (
    Router("app.auth.router", NOW),
    Router("app.auth.passkeys"),
    Router("app.access.router"),
    Router("app.applications.router"),
    Router("app.applications.webview", prefix=""),                    # 同じ origin の iframe で見せる物は API の prefix を持たない
    Router("app.project_lab.webview", "/project-view", prefix=""),
    Router("app.addons.proxy", "/addon-frame", prefix=""),           # 貸した Add-on の画面を、借りた機械が出すとき（通す道は addons/desk.py）
    Router("app.logs.router", NOW),
    Router("app.monitoring.router", NOW),
    Router("app.monitoring.fan_router"),
    Router("app.monitoring.gpu_tuning_router"),
    Router("app.power.router", NOW),
    Router("app.audit.router", NOW),
    Router("app.files.router", NOW),
    Router("app.terminals.router", NOW),
    Router("app.terminals.run", NOW),
    Router("app.terminals.automation_router"),
    Router("app.commander.router", "/commander"),                     # つないだ機械の Nexarch の画面が、この機械の CLI を並べる・開く（通す道は addons/desk.py）
    Router("app.commander.leader_mcp", NOW),                          # チームリーダーの MCP（token 認証・loopback だけ）
    Router("app.workflows.samplebook"),                               # /workflows/samples は /workflows/{id} より先
    Router("app.workflows.runner_router"),
    Router("app.flow_app.router"),
    Router("app.project_lab.router", "/project-lab"),
    Router("app.workflows.router", "/workflows"),
    Router("app.alerts.router"),
    Router("app.alerts.push_router"),
    Router("app.alerts.home_notice"),
    Router("app.home.summary"),
    Router("app.news.router"),
    Router("app.remote_desktop.router"),
    Router("app.remote_desktop.settings_router"),
    Router("app.display_power.router"),
    Router("app.server_mode.router"),
    Router("app.gitrepos.router", NOW),
    # OpenAI 互換の口。認証は Cookie ではなく専用の API キー（OpenAI 互換のクライアントは Cookie を持てない）
    Router("app.models_mgmt.gateway", NOW),
    Router("app.workflows.knowledge_router", chat_space=True),
    Router("app.patents.router", chat_space=True),
    Router("app.web_collector.router"),
    Router("app.knowledge.router", chat_space=True),
    Router("app.knowledge.search_router", chat_space=True),
    Router("app.settings_keys"),
    Router("app.security.hosts_router"),                              # 貸す専用の形では config.yaml の server.public_url に書く
    Router("app.memory.router"),
    Router("app.workflows.chat_router", chat_space=True),
    Router("app.workflows.chat_router:socket_router"),
    Router("app.workflows.chat_persist", "/chat"),
    Router("app.workflows.asr"),
    Router("app.speech.router"),
    Router("app.companion.router"),                                   # コンパニオン機器。機器の側は Bearer の鍵
    Router("app.workflows.hooks_router"),
    Router("app.jobs.router", NOW),
    Router("app.models_mgmt.router", NOW),
    Router("app.models_mgmt.nodes_api", NOW),                         # この機械の中で動く実行環境（loopback）の登録に使う
    Router("app.model_share.api", NOW),
    Router("app.models_mgmt.runpod_api"),
    Router("app.features.router", NOW),
    Router("app.diagnostics.router", NOW),
    Router("app.route_map_api"),
    Router("app.feature_map_api"),
    Router("app.skills.router"),
    Router("app.plugins.router"),
    Router("app.addons.router", NOW),
    Router("app.commander.lent_teams_router", NOW),
    Router("app.work.lent_router", NOW),
    Router("app.addons.inbox_router"),
    Router("app.addons.borrow_api"),
    Router("app.addons.agent_mcp", TOOLS),
    Router("app.addons.desk_tree", NOW),
    Router("app.addons.lending_router", NOW),
    Router("app.addons.lending_router:admin_router", NOW),
    Router("app.link.router", NOW),
    Router("app.link.router:admin_router", NOW),
    Router("app.link.router:lent_router", NOW),
    Router("app.addons.desk", NOW),
    Router("app.addons.desk_grants", NOW),
    Router("app.addons.at"),
    Router("app.placement.router"),
    Router("app.standby.router"),
    Router("app.standby.router:admin_router"),
    Router("app.resources.router", NOW),
    Router("app.addon_runtime.router", NOW),
)
# 使う設定のときだけ付ける口（main.py の _opencode）
OPENCODE: tuple[Router, ...] = (Router("app.integrations.opencode.router", NOW),)


# ---------------------------------------------------------------- 常駐の仕事
def _active(run: Callable) -> Coroutine:
    """控えの間は止める（表だけの仕事）。"""
    from app.standby.role import only_active

    return only_active(run)


def _pulsed(name: str) -> Callable:
    """_active と同じ。自己点検（watchdog）へ心拍を打つ仕事は、休む間は心拍も消す。"""
    def make(run: Callable) -> Coroutine:
        from app.maintenance.watchdog import rest

        async def steady() -> None:
            try:
                await run()
            finally:
                rest(name)

        return _active(steady)

    return make


def _thread(run: Callable) -> Coroutine:
    return asyncio.to_thread(run)


def _devices(run: Callable) -> Coroutine:
    from app.resources.broker import broker

    return run(broker.devices)


class Loop(NamedTuple):
    where: str
    lend: str = ""
    on: str = ""                     # 起こす条件（main.py の lifespan が決める。空白で区切った全部が当てはまるとき）
    make: Callable[[Any], Coroutine] = lambda run: run()
    first: bool = False              # 1 回で終わる直し。初めて使われたときに読み込むなら、済んでから最初の要求に答える


LOOPS: tuple[Loop, ...] = (
    Loop("app.standby.link:loop"),
    # 再起動で中断された取得などの Job を、起動後に裏で続きから作り直す（保存した引数と登録済みの種類だけ。歯止めは jobs/service.py）
    Loop("app.jobs.service:resume_after_startup", NOW),
    # 再起動で中断した AI アシスタントの回を、利用者の設定（既定は入）に従って裏で再開する
    Loop("app.workflows.chat_resume:resume_after_startup", "/chat", make=_active),
    # Job が無いのに generating のまま残った発言を 60 秒おきに探して締める（再開の記録があれば再開へ渡す）
    Loop("app.workflows.chat_resume:orphan_watch_loop", "/chat", make=_active),
    # Project Lab「声と立ち絵」: 再起動で止まった作業を直す（途中は失敗・待ちは再開）
    Loop("app.project_lab.cast_flow:recover_all", "/project-lab", first=True),
    Loop("app.monitoring.collector:collector.run", NOW),
    # 資料の全文の翻訳・手元の本の Atlas の台帳（手元の LLM だけ・対話に道を譲る）。待ちが無ければ数秒ごとに見るだけ
    Loop("app.knowledge.translate_queue:queue_loop", make=_active),
    Loop("app.knowledge.atlas_queue:queue_loop", make=_active),
    # 実行中のまま残った Workflow を、失敗（中断）として締める。全部の形では、予約が動き出すより前に main.py の lifespan が締める
    Loop("app.workflows.engine:settle_interrupted_executions", "/workflows", on="lend", make=_thread, first=True),
    Loop("app.workflows.engine:scheduler_loop", make=_pulsed("scheduler")),
    Loop("app.workflows.engine:pause_recovery_loop", make=_active),
    Loop("app.workflows.engine:system_event_loop", make=_active),
    Loop("app.workflows.business_events:delivery_loop", make=_active),
    # Add-on へ貸した GPU を、生成が終わったら LLM へ返す
    Loop("app.models_mgmt.resource_provider:provider", NOW, make=lambda provider: provider().lending_loop()),
    Loop("app.maintenance.watchdog:watchdog_loop", NOW),
    Loop("app.maintenance.watchdog:_loop_ticker", NOW),
    Loop("app.maintenance.memory_guard:trim_loop", NOW),              # glibc の空きを定期に OS へ返す
    Loop("app.applications.health:health_check_loop", on="own_rows"),
    Loop("app.addons.health:health_loop", NOW),
    # ほかの機械へ貸した Add-on: 止まった貸し出しを締め、期限の切れた資料と渡す箱を消す
    Loop("app.addons.lending:sweep_loop", NOW),
    Loop("app.commander.lent_teams:sweep_loop", NOW),                 # ほかの機械から任されたチームの、済んだ作業場所を消す
    Loop("app.commander.remote_teams:watch_loop"),                    # ほかの機械で動いているチームの様子・変更を受け取る
    Loop("app.resources.addon_provider:provider.refresh_loop", NOW),
    Loop("app.resources.broker:broker.reaper_loop", NOW),
    # 登録した推論ノードを 30 秒ごとに確かめる（貸す専用の形では、この機械の中で動く実行環境のため）
    Loop("app.models_mgmt.nodes:health_loop", NOW),
    # RunPod（外部の GPU）: 1 日の上限の見張り・使わない Pod の停止・endpoint の同期（鍵が無ければ何もしない）
    Loop("app.models_mgmt.runpod:guard_loop", make=_active),
    Loop("app.resources.devices:refresh_loop", NOW, make=_devices),
    # 正式 Release を、使われていない時間に自動適用する（L1、docs/POLICY-autonomous-development.md）
    Loop("app.maintenance.auto_update:auto_update_loop", NOW, on="updates"),
    # オプション機能を 1 日 1 回、決めた時刻に更新する（設定 → 機能と拡張）
    Loop("app.features.auto_update:feature_auto_update_loop", NOW, on="updates"),
    # 使っていないモデルを、決めた時間で手放す（設定 → モデル）。止めるのは、この本体が登録したモデルだけ
    Loop("app.models_mgmt.llama:idle_unload_loop", NOW, on="updates"),
    Loop("app.models_mgmt.large_model_lifecycle:idle_unload_loop", NOW, on="updates"),
    # 全部の復元は下で起こす。隔離したまま使い続ける本体では、導入済みの機能のサービスだけを起こし直す
    Loop("app.features.registry:restore_feature_services", NOW, on="updates apart", make=_thread),
    Loop("app.features.registry:restore_enabled_services", NOW, on="machine", make=_thread),
    Loop("app.monitoring.fan_control:run", on="machine"),
    # サーバーモードが入のまま再起動したとき、ControlDeck 側の設定とデスクトップの常駐を入に揃える
    Loop("app.server_mode.service:reconcile", on="machine", make=_thread),
    Loop("app.maintenance.service:maintenance_loop", NOW, on="machine"),
    Loop("app.alerts.engine:alert_loop", on="machine", make=_pulsed("alerts")),
    Loop("app.models_mgmt.large_model_lifecycle:autostart", NOW, on="machine"),
    Loop("app.speech.updates:speech_auto_update_loop", on="machine"),
    # Project Run の終わりを見つけて、起動した人へ通知する（画面を閉じていても）
    Loop("app.project_lab.runs:watch_runs_loop", "/project-lab", on="machine"),
    # 端末の予約（.timer の無い OS だけ、本体が時刻を見る）
    Loop("app.terminals.automation_clock:schedule_clock_loop", on="machine own_rows no_timers"),
    # 使われていない OpenCode の会話サーバー（箱）を止める
    Loop("app.integrations.opencode.chat_server:idle_reap_loop", NOW, on="machine"),
    # 掲示板の送り箱の送信と、取得中の仕事の期限の延長。控えの機械・貸す専用の機械でも動かす（箱にある物を運ぶだけ。uid が同じ物は 2 度載らない）
    Loop("app.board.delivery:loop", NOW, on="board"),
    # ニュースの専門ページ: 30 分ごとに各ソースを取り直す（外へ通信するので検証用インスタンスでは動かさない）
    Loop("app.news.service:news_loop", on="machine", make=_active),
    # AI Commander: 上限で止まったコンソールを回復の時刻に「続けて」で再開する（LLM なし）
    Loop("app.commander.resume:resume_loop", NOW, on="machine"),
    # Nexarch の AI チーム: 担当が入力待ちに戻ったら報告を取り込み、止まった・上限を通知する
    Loop("app.commander.team_watch:watch_loop", NOW, on="machine"),
    # SearXNG は基本停止・検索時に自動起動。自動起動分はアイドルで自動停止する
    Loop("app.workflows.searxng:idle_stop_loop", NOW, on="machine"),
)


# ---------------------------------------------------------------- 組み立てる
def load(where: str) -> Any:
    module, _, name = where.partition(":")
    return attrgetter(name or "router")(import_module(module))


def include(app: FastAPI, rows: tuple[Router, ...] | list[Router]) -> None:
    for row in rows:
        guards = []
        if row.chat_space:
            from app.knowledge.chat_space import guard

            guards = [Depends(guard)]
        app.include_router(load(row.where), prefix=row.prefix, dependencies=guards)


def install(app: FastAPI) -> None:
    """この形の口を付ける。"""
    if not lends():
        include(app, ROUTERS)
        return
    include(app, [row for row in ROUTERS if row.lend == NOW])
    for path in dict.fromkeys(row.lend for row in ROUTERS if row.lend not in ("", NOW)):
        app.router.routes.append(Later(app, path))


def start(app: FastAPI, here: set[str]) -> list[asyncio.Task]:
    """この形の常駐の仕事を起こす。here は、いま当てはまる条件（Loop.on）。返す一覧には、後から起こした物（Later）も入る。"""
    app.state.here, app.state.loops = here, []
    _start(app, [row for row in LOOPS if not lends() or row.lend == NOW])
    if lends():
        app.state.loops.append(asyncio.create_task(_left_behind(app)))
    return app.state.loops


def _start(app: FastAPI, rows: list[Loop]) -> list[asyncio.Task]:
    """起こして、最初の要求より先に済ませる物（Loop.first）を返す。"""
    made = [(row, asyncio.create_task(row.make(load(row.where)))) for row in rows if set(row.on.split()) <= app.state.here]
    app.state.loops += [task for _, task in made]
    return [task for row, task in made if row.first]


async def _left_behind(app: FastAPI) -> None:
    """前の起動から動き続けている Project Lab の実行があれば、見張りのために、使われる前から読み込む。"""
    from sqlalchemy import select

    from app.database import SessionLocal
    from app.models import ProjectRun

    def running() -> bool:
        with SessionLocal() as db:
            return db.scalar(select(ProjectRun.id).where(ProjectRun.status.in_(ProjectRun.RUNNING)).limit(1)) is not None

    if await asyncio.to_thread(running):
        for route in list(app.router.routes):
            if isinstance(route, Later) and route.path == "/project-lab":
                await route.ready()


def _from_inside(scope: Scope) -> bool:
    """この機械の中から、鍵を付けて呼ばれたか。決めるのは読み込むかどうかだけで、鍵が正しいかは読み込んだ口が見る。"""
    return (scope.get("client") or ("",))[0] in ("127.0.0.1", "::1") and any(k == b"authorization" and v.startswith(b"Bearer ") for k, v in scope["headers"])


class Later(BaseRoute):
    """貸す専用の形で、まだ読み込んでいない口。つながっている機械が初めて使ったら、読み込んでから答える。

    読み込むのは、許可を確かめた後の要求（addons/desk.py が中へ渡す物）と、道具の口ならこの機械の中からの要求だけ。ほかの要求には、無い口として答える。"""

    def __init__(self, app: FastAPI, path: str) -> None:
        self.app, self.path = app, path
        self.routers = [row for row in ROUTERS if row.lend == path]
        self.start = self.routers[0].prefix + path
        self.loading: asyncio.Task | None = None

    def matches(self, scope: Scope) -> tuple[Match, Scope]:
        ours = scope["type"] in ("http", "websocket") and f"{scope['path']}/".startswith(f"{self.start}/")
        return (Match.FULL if ours else Match.NONE), {}

    async def handle(self, scope: Scope, receive: Receive, send: Send) -> None:
        from app.addons.desk import ACTING

        if ACTING not in scope and not (self.path == TOOLS and _from_inside(scope)):
            await (WebSocketClose() if scope["type"] == "websocket" else JSONResponse({"detail": "Not Found"}, 404))(scope, receive, send)
            return
        await self.ready()
        await self.app.router(scope, receive, send)

    async def ready(self) -> None:
        """1 度だけ読み込む。待っている要求が途中でやめても、読み込みは最後まで進める（半端に止めると、常駐の仕事が二重になる）。失敗したら、次の要求でやり直す。"""
        if self.loading is None or self.loading.done() and (self.loading.cancelled() or self.loading.exception()):
            self.loading = asyncio.create_task(self._load())
        await asyncio.shield(self.loading)

    async def _load(self) -> None:
        loops = [row for row in LOOPS if row.lend == self.path]
        await asyncio.to_thread(lambda: [load(row.where) for row in (*self.routers, *loops)])      # 0.1〜1 秒。その間も、ほかの要求に答える
        if first := _start(self.app, loops):
            await asyncio.wait(first)
        include(self.app, self.routers)
        self.app.router.routes.remove(self)
        logger.info("%s を読み込みました（初めて使われたか、前の起動の続きがあるため）", self.start)
