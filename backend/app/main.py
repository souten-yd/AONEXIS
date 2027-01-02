from __future__ import annotations

import asyncio
import logging
import os
import re as _re
import sys
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from app.security.compression import SelectiveGZipMiddleware
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy.orm import Session

from app import parts
from app.bootstrap import init_db, seed_roles
from app.config import REPO_ROOT, get_config
from app.database import SessionLocal, get_db
from app.security.log_keys import hide
from app.security.rate_limit import api_rate_limiter

logging.basicConfig(
    level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
)
# httpx は INFO で、取りに行った URL を丸ごと書く。query の鍵・署名や user:pass@ が記録に残るので、警告から上だけにする
for _name in ("httpx", "httpcore"):
    logging.getLogger(_name).setLevel(logging.WARNING)
logger = logging.getLogger("control_deck")

# 終了処理の 1 手あたりの上限（秒）。全体は maintenance/shutdown.py の EXIT_GUARD_SECONDS が締める。
SHUTDOWN_STEP_SECONDS = 8.0


@asynccontextmanager
async def lifespan(app: FastAPI):
    if os.geteuid() == 0:
        raise RuntimeError("AONEXIS を root で起動してはいけません（docs/security-model.md 参照）")
    cfg = get_config()
    if cfg.server.host not in ("127.0.0.1", "localhost", "::1"):
        logger.warning(
            "サーバーが %s で待ち受けます。外部公開せず Tailscale/WireGuard/リバースプロキシ+HTTPS を推奨します",
            cfg.server.host,
        )
    from app.config import data_dir
    from app.security import data_perms

    full = not parts.lends()          # 貸す専用の形（server.form: lend）では、下の `if full:` の支度をしない（app/parts.py）
    if full:
        try:   # 記録済みのメールアドレスを消す（Nexarch のアカウントの画面の名前。2026-12-03）
            from app.commander import accounts as commander_accounts

            if commander_accounts.scrub_recorded_emails():
                logger.info("アカウントの名前に入っていたメールアドレスを外しました")
        except Exception:  # noqa: BLE001 - 掃除の失敗で起動を止めない
            logger.warning("アカウントの名前の掃除に失敗しました")

        try:   # 守る資料の関所の規則の表の検査（知らない値・欠けた列は既定へ戻して警告。2026-12-20）
            from app.knowledge import access_gate

            access_gate.check_on_startup()
        except Exception:  # noqa: BLE001 - 検査の失敗で起動を止めない（既定の表で動く）
            logger.warning("守る資料の規則の表の検査に失敗しました")

    from app.work import uses as work_uses

    work_uses.hold_loop()             # 確認のスレッドなどから、配る仕組みをこのループで動かすため
    data_perms.harden(data_dir())     # DB・鍵が他のユーザーから読めないように（0700 / 0600）
    init_db()
    data_perms.harden(data_dir())     # 初回に作られた DB もここで直す
    db = SessionLocal()
    try:
        seed_roles(db)
        if full:
            from app.devdata import auto_seed

            await asyncio.to_thread(auto_seed)   # 検証用インスタンスで DB が空のときだけ、開発用の見本データを入れる（本番は何もしない）
        from app.bootstrap import remove_retired_repair_app

        removed = remove_retired_repair_app(db)
        if removed:
            logger.info("旧Claude修復コンソールを%d件撤去しました", removed)
    finally:
        db.close()
    # 電気代の起動セッション/日別を復元（同一 boot ID なら累積を引き継ぐ）
    from app.monitoring.electricity import accumulator

    accumulator.load()
    # 前回実行中のまま残ったジョブを interrupted にマーク（メモリは再起動で消える）
    from app.jobs import service as jobs_service

    jobs_service.begin_startup()
    jobs_service.recover_on_startup()
    if full and standby_role.is_active():      # 控えの間は Workflow を動かさないので、行にも触らない。貸す専用の形では、初めて使われたとき（app/parts.py の LOOPS）
        try:
            from app.workflows.engine import settle_interrupted_executions

            await asyncio.to_thread(settle_interrupted_executions)
        except Exception:  # noqa: BLE001 - 締められなくても起動は続ける
            logger.exception("実行中のまま残った Workflow を締められませんでした")
    # 再起動前に預かった Add-on のデータ（Job は再起動で消える）を消す
    from app.addon_runtime import grants as addon_runtime_grants

    try:
        addon_runtime_grants.sweep_staged(force=True)
    except Exception:
        logger.warning("staged sweep at startup failed")
    from app.maintenance.watchdog import notify_ready, start_stall_watcher
    from app.resources.broker import broker as resource_broker
    from app.models_mgmt.resource_provider import provider as llama_resource_provider
    from app.resources.addon_provider import provider as addon_residency_provider
    from app.models_mgmt.thinking import migrate_shared_reasoning

    # httpx の SSL コンテキストは作るのが重い。loop の外で先に作って使い回す。
    from app.http_tls import shared_ssl_context

    await asyncio.to_thread(shared_ssl_context)

    # 思考設定を共通設定からモデル個別へ移した際の一度きりの移行。
    # 旧共通値を個別未設定のモデルへ書き、体感が変わらないようにする。
    try:
        result = migrate_shared_reasoning()
        if result.get("migrated") and result.get("models"):
            logger.info("思考設定をモデル個別へ移行しました: mode=%s models=%s",
                        result.get("mode"), ", ".join(result["models"]))
    except Exception:  # noqa: BLE001 - 移行失敗で起動を止めない
        logger.exception("思考設定の移行に失敗しました")

    from app.models_mgmt import splash

    try:
        if adopted := await asyncio.to_thread(splash.adopt_node):
            logger.info("推論ノードとして登録していた Splash を、モデルの登録へ移しました: %s", adopted)
    except Exception:  # noqa: BLE001 - 移行失敗で起動を止めない（次の起動でまた試す）
        logger.exception("Splash の登録を移せませんでした")

    try:
        resource_broker.providers.register(llama_resource_provider())
    except ValueError:
        pass  # repeated TestClient lifespans reuse the same process singleton
    # Add-on も「場所を空けられる側」として参加させる。これが無いと、画像や音の
    # model を降ろす引き金が時計しか無く、短くすれば続けて作るたびに読み直し、
    # 長くすれば他の枠を削る。退くかどうかを決めるのは Add-on 側で、走っている
    # 処理は切らない。
    try:
        resource_broker.providers.register(addon_residency_provider)
    except ValueError:
        pass  # 同上
    from app.config import isolated, updates_itself

    # 診断の画面から本番の隣でテストを流すときは、機械全体に効く常駐（ファン・常駐の復元・自動更新・
    # モデルの自動起動と自動停止）だけを止める（CONTROL_DECK_ISOLATED は他の振る舞いも変えるので使わない）。
    beside = os.environ.get("CONTROL_DECK_NO_MACHINE_TASKS") == "1"
    machine_wide = not isolated() and not beside
    if not machine_wide:
        logger.warning("検証用インスタンス（CONTROL_DECK_ISOLATED=1）: ファン制御・通知・外部プロセスの管理を起動しません")
    from app.diagnostics import recorder as diagnostics_recorder
    from app.platforms import host
    from app.standby.role import owns_machine_rows

    if full:
        if machine_wide:
            from app.skills import watch as skills_watch

            skills_watch.rescan_in_background()   # 検査の決まりの版が変わっていたら、導入済みのスキルを 1 回だけ静的に再検査する（段 7）

        from app.diagnostics import journal as diagnostics_journal
        from app.models_mgmt import content_guard

        diagnostics_journal.warm_in_background()   # 診断の概要の journalctl（3 回で 20 秒）を起動時に裏で読んでおく
        content_guard._rebuild_bg()   # クラウド行きの要求を照らす守るデータの指紋を、起動時に裏で作る（スレッド）

        # 控え（ミラー）: 控えの間は、表だけがする仕事を止める。控えを決めていなければ、いままでどおり全部動く（standby/role.py）
        from app.standby import link as standby_link

        standby_link.on_startup()

    # 常駐の仕事（app/parts.py の LOOPS）を起こす条件
    here = {name for name, holds in {
        "own_rows": owns_machine_rows(),          # よその機械の DB を引き継いでいる間は、登録したアプリと端末の予約を動かさない
        # 本体と機能の更新・使わないモデルの停止。機械全体に効く常駐とは別に決める: 隔離したまま使い続ける本体でも、更新だけを使えるようにしてあれば動かす
        "updates": updates_itself() and not beside,
        # 掲示板の配達。検証用の実体では動かさない（本番の写しの送り箱や受け持ちに触らない）。試しで要るときだけ CONTROL_DECK_BOARD_AUTO=1
        "board": machine_wide or os.environ.get("CONTROL_DECK_BOARD_AUTO") == "1",
        "lend": not full, "machine": machine_wide, "apart": not machine_wide, "no_timers": not host.unit_timers}.items() if holds}
    recorders, loops = diagnostics_recorder.start(), parts.start(app, here)
    stall_watcher = start_stall_watcher()
    notify_ready()
    if full:
        from app.standby import swap as standby_swap

        await asyncio.to_thread(standby_swap.started)   # 入れ替えた後の、初めての起動が終わった
    from app import datahome

    await asyncio.to_thread(datahome.stamp)             # data と鍵の目印（次の起動で、無くなっていたら止めるため）
    logger.info("AONEXIS 起動完了%s", "" if full else "（貸す専用の形）")
    yield
    # これから loop が閉じ、残りの task が cancel される。停止による cancel を
    # 利用者の取り消しと区別し、再開できる Job の記録を残す。
    jobs_service.begin_shutdown()   # 終了の印も立つ（maintenance/shutdown.py）。待つ側・通知の側がこれを見て早く戻る
    from app.maintenance import shutdown as shutdown_state
    from app.maintenance.watchdog import sd_notify

    sd_notify("STOPPING=1")
    # 後始末の途中・その後（thread の join）で詰まっても、上限で記録して落ちる。止まった本体を systemd の
    # watchdog（ABRT）に落とさせない（実測: 72 時間で 18 回）。
    shutdown_state.start_exit_guard()
    import contextlib

    async def bounded(name: str, awaitable) -> None:
        await shutdown_state.bounded(name, awaitable, SHUTDOWN_STEP_SECONDS)

    # 電気代を即時保存（正常終了時。最大 persistence_interval 分の損失を防ぐ）
    from app.monitoring.electricity import accumulator
    from app.diagnostics.load import recorder as _load_recorder
    from app.diagnostics import loadstore as _loadstore

    await bounded("電気代の保存", asyncio.to_thread(accumulator.persist, "shutdown"))
    await bounded("負荷の記録の最後の保存", asyncio.to_thread(_load_recorder.flush))  # 負荷の記録の最後の 1 分
    await bounded("負荷の記録を閉じる", asyncio.to_thread(_loadstore.close))
    if machine_wide and (searxng := sys.modules.get("app.workflows.searxng")):  # 起こしたときだけ止める（検証用・テスト用では読み込んでいない）
        await bounded("SearXNG の停止", searxng.lifecycle_stop())  # SearXNG も一緒に停止
    tasks = [*recorders, *loops]
    for task in tasks:
        task.cancel()
    # 全部の task を同時に取り消して待つ（1 つずつ待つと、取り消しに応じない task の数だけ上限が積み上がる）
    done, pending = await asyncio.wait(tasks, timeout=SHUTDOWN_STEP_SECONDS)
    if pending:
        logger.warning("終了時に取り消しへ応じなかった常駐 task が %d 件。置いて先へ進む", len(pending))
    for task in done:
        with contextlib.suppress(asyncio.CancelledError, Exception):
            task.result()
    if full:      # 貸す専用の形は、控えを持たない
        await bounded("控えへの知らせ", standby_link.leaving())      # 見張りを止めた後（この後に「表だ」と言い直さない）
    # Controllerが再適用しないよう先にタスクを停止してからautoへ戻す。
    # ファン制御を起こしたときだけ戻す（検証用・テスト用のインスタンスが本番のファンを触らない）
    if machine_wide and full:
        from app.monitoring.fan_control import shutdown as fan_control_shutdown
        await bounded("ファンを auto へ戻す", asyncio.to_thread(fan_control_shutdown))
    stall_watcher.set()      # ここから先の詰まりは、終了の見張り（start_exit_guard）が見る


app = FastAPI(title="AONEXIS", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)       # API の一覧は管理者の口だけ（security/hosts_router.py）
# 携帯から使うので、圧縮の有無がそのまま待ち時間になる。逐次流すものは素通しする。
app.add_middleware(SelectiveGZipMiddleware, minimum_size=1024)
# 診断: 要求ごとの所要時間（遅い API を記録する）
from app.diagnostics import recorder as _diag_recorder  # noqa: E402

_diag_recorder.install_middleware(app)


@app.exception_handler(RequestValidationError)
async def _log_validation_error(request: Request, exc: RequestValidationError):
    """422 の理由を残す。

    Add-on は 422 という数字しか受け取れず、手元のログにも何も残らないので、
    どの項目が弾かれたのか誰にも分からなくなる。値は載せない（本文には秘密が
    入りうる）。場所と理由だけを残す。答えにも、送られた値（input・ctx）は返さない。
    """
    found = [{"type": error.get("type"), "loc": [part if isinstance(part, int) else str(part)[:100] for part in error.get("loc", ())],
              "msg": str(error.get("msg"))[:500]} for error in exc.errors()[:50]]
    reasons = [{"loc": ".".join(map(str, error["loc"])), "msg": error["msg"]} for error in found[:10]]
    logger.warning("422 %s %s: %s", request.method, hide(request.url.path), reasons)
    return JSONResponse(status_code=422, content={"detail": found})


def _download_request(path: str) -> bool:
    segments = {segment for segment in path.split("/") if segment}
    return "download" in segments or "artifacts" in segments


@app.middleware("http")
async def api_rate_limit(request: Request, call_next):
    path = request.url.path
    if path.startswith("/api/v1/") and path not in ("/api/v1/health", "/api/v1/meta"):
        cfg = get_config().security
        download = request.method == "GET" and _download_request(path)
        scope = "download" if download else "api"
        limit = cfg.download_rate_limit_per_minute if download else cfg.api_rate_limit_per_minute
        peer = request.client.host if request.client else "unknown"
        allowed, retry_after = api_rate_limiter.check(scope, peer, limit)
        if not allowed:
            return JSONResponse(
                status_code=429,
                content={"detail": "リクエストが多すぎます。しばらく待ってから再試行してください"},
                headers={"Retry-After": str(retry_after)},
            )
    return await call_next(request)


@app.middleware("http")
async def csrf_protect(request: Request, call_next):
    # Cookie セッションのため、状態変更 API はカスタムヘッダーを必須にする。
    # 除外するのはセッションCookieを使わない経路だけ:
    #   /hooks/ 外部 Webhook（トークンで保護）
    #   /llm/   OpenAI互換ゲートウェイ（Bearer APIキーで保護。標準クライアントは
    #           独自ヘッダーを付けられず、Cookieも持たないためCSRFの前提が成立しない）
    #   /companion/device/ コンパニオン機器（Bearer の機器の鍵。Cookie を読まない。画面側 /companion/ は対象のまま）
    #   /addons/agent-mcp/ の Bearer の呼び出し（司令塔の鍵・担い手の短命 token。Cookie を読まない口。
    #           Authorization が Bearer で Cookie が無いときだけ。Cookie が付いていれば従来どおり対象。2026-12-05 実使用で 403 になった）
    csrf_exempt = (f"{API}/hooks/", f"{API}/llm/", f"{API}/addon-runtime/", f"{API}/companion/device/")
    bearer_only = (request.url.path.startswith(f"{API}/addons/agent-mcp/")
                   and request.headers.get("authorization", "").startswith("Bearer ")
                   and not request.headers.get("cookie"))
    if request.url.path.startswith("/api/") and request.method in {"POST", "PUT", "PATCH", "DELETE"}:
        if (not request.url.path.startswith(csrf_exempt) and not bearer_only
                and request.headers.get("x-requested-with") != "ControlDeck"):
            return JSONResponse(status_code=403, content={"detail": "CSRF チェックに失敗しました"})
        if standby_role.refuses(request.method, request.url.path):
            return JSONResponse(status_code=423, content={"detail": "司令塔へ戻している途中なので、いまは書き込めません。数分待ってください"})
    response = await call_next(request)
    if answered := getattr(request.state, "node_chosen", ""):      # 会話の返事に、答えた機械を書くため（node_router.dispatch が入れる）
        response.headers[ANSWERED_BY] = answered
    if stood_in := getattr(request.state, "stood_in", ""):         # 選んだ機械が使えず、この機械が代わりに答えた（node_router.stand_in が入れる）
        response.headers[STAND_IN] = stood_in
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    if response.status_code == 304:
        # ブラウザは、控えの見出しを 304 の見出しで上書きする。既定の物を足すと、控えにある中身の CSP（sandbox）が消える
        return response
    # appview / Project Lab成果物は認証済み同一origin iframeで表示するためDENYにしない。
    project_artifact = request.url.path.startswith(f"{API}/project-lab/projects/") and "/artifacts/" in request.url.path
    if request.url.path.startswith(("/appview/", "/project-view/", "/addon-frame/")) or project_artifact:
        response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
    else:
        response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "same-origin")
    response.headers.setdefault("Content-Security-Policy", "frame-src 'self'")
    return response


# アプリ内Webビュー: /appview/{id}/ を起点に読み込まれたページの絶対パス参照
# （/static 等）を、referer を手掛かりに proxy へ戻す。Control Deck 自身の
# API/資産(/api/v1, /assets)とproxy自身は対象外。
_APPVIEW_REFERER_RE = _re.compile(r"/appview/(\d+)/")
_PROJECT_VIEW_REFERER_RE = _re.compile(r"/project-view/(\d+)/")
_ADDON_FRAME_REFERER_RE = _re.compile(r"/addon-frame/([a-z][a-z0-9-]{0,63})/")


@app.middleware("http")
async def appview_referer_fallback(request: Request, call_next):
    path = request.url.path
    if not path.startswith(("/appview/", "/project-view/", "/addon-frame/", "/api/v1/", "/assets/")):
        referer = request.headers.get("referer", "")
        match = _APPVIEW_REFERER_RE.search(referer)
        project_match = _PROJECT_VIEW_REFERER_RE.search(referer)
        addon_match = _ADDON_FRAME_REFERER_RE.search(referer)
        if match or project_match or addon_match:
            target = (f"/appview/{match.group(1)}{path}" if match
                      else f"/project-view/{project_match.group(1)}{path}" if project_match
                      else f"/addon-frame/{addon_match.group(1)}{path}")
            if request.url.query:
                target += f"?{request.url.query}"
            return RedirectResponse(target, status_code=307)
    return await call_next(request)


from app.addons.desk import CutShort  # noqa: E402
from app.features.registry import follow_switch, is_enabled as feature_enabled  # noqa: E402
from app.models_mgmt.node_router import STAND_IN_HEADER as STAND_IN  # noqa: E402
from app.models_mgmt.runtime_provider import ANSWERED_BY  # noqa: E402
from app.security.body_limit import BodyLimit  # noqa: E402
from app.placement.prefs import ReadSkip  # noqa: E402
from app.security.hosts import KnownHosts  # noqa: E402
from app.standby import role as standby_role  # noqa: E402
from app.terminals.manager import SessionStateError  # noqa: E402


@app.exception_handler(SessionStateError)
async def _terminals_unreadable(_request: Request, exc: SessionStateError):
    """tmux から端末の様子を読めない。どの口でも 503 にする（空の一覧や「無い」と答えると、動いている端末が終わったように見える）。"""
    return JSONResponse(status_code=503, content={"detail": str(exc)})


API = parts.API
parts.install(app)                           # 口の一覧と順番は app/parts.py
app.add_middleware(ReadSkip)
app.add_middleware(CutShort)
app.add_middleware(BodyLimit)
app.add_middleware(KnownHosts)               # いちばん外（後から足した物が外側になる）。知らない名前で来た物は、ほかの処理へ渡さない
_opencode_routes: list = []


def _opencode(enabled: bool) -> None:
    """OpenCode の口を付け外しする。使わない間は読み込まない（約 11 MB）。画面で有効にしたら、起動し直さずに使える。"""
    routes = app.router.routes
    routes[:] = [route for route in routes if route not in _opencode_routes]
    _opencode_routes.clear()
    if enabled:
        rest = list(routes)
        parts.include(app, parts.OPENCODE)
        _opencode_routes.extend(routes[len(rest):])
        routes[:] = [*_opencode_routes, *rest]       # 後ろに付けると、画面の配信（どの path でも受ける）が先に答える
    app.openapi_schema = None


follow_switch("opencode-v2", _opencode)


@app.get("/api/v1/meta")
def meta(request: Request, response: Response, db: Session = Depends(get_db)):
    """画面用のメタ情報。未ログインにはログイン画面に要るもの（名前・色・テーマ）だけを返す。

    有効な機能の id・プラグインのナビ（機能の構成）はログイン済みにだけ返す（2026-11-29 安全の監査 §1.1）。"""
    ui = get_config().ui
    from app.security.sessions import SESSION_COOKIE, resolve_session, set_session_cookie

    token = request.cookies.get(SESSION_COOKIE, "")
    resolved = resolve_session(db, token)
    if resolved is None:
        return {"app_name": ui.app_name, "accent_color": ui.accent_color, "default_theme": ui.default_theme,
                "metric_refresh_seconds": ui.metric_refresh_seconds, "enabled_features": [], "plugin_navigation": []}
    if getattr(resolved[0], "renewed", False):
        set_session_cookie(response, token)
    from app.features.registry import list_features
    from app.platforms import host as platform_host
    from app.plugins.registry import enabled_navigation
    from app.remote_desktop import toggle as remote_toggle

    enabled_features = [item["id"] for item in list_features() if item["enabled"]]
    if remote_toggle.is_enabled():
        enabled_features.append(remote_toggle.FEATURE_ID)

    return {
        "app_name": ui.app_name,
        "accent_color": ui.accent_color,
        "default_theme": ui.default_theme,
        "metric_refresh_seconds": ui.metric_refresh_seconds,
        "enabled_features": enabled_features,
        "plugin_navigation": enabled_navigation(),
        "os": platform_host.name,
    }


@app.get("/api/v1/health")
def health():
    return {"ok": True}


# ---- フロントエンド配信（frontend/dist、SPA fallback）----

DIST = REPO_ROOT / "frontend" / "dist"

if parts.lends():

    @app.get("/", include_in_schema=False)
    def no_screen():
        return JSONResponse({"form": "lend", "detail": "この機械は貸す専用なので、画面はありません。つないだ機械の AONEXIS から使ってください"})
elif DIST.is_dir():
    app.mount("/assets", StaticFiles(directory=DIST / "assets"), name="assets")

    @app.get("/{full_path:path}", include_in_schema=False)
    def spa(full_path: str):
        # 未登録APIをSPAへfallbackするとoptional featureの不存在を隠して200になる。
        if full_path.startswith("api/"):
            return JSONResponse(status_code=404, content={"detail": "Not Found"})
        # 系列ごとに画面を分けているので、無効な系列の path は個別に404にする。
        # CSSで隠すだけにせず、未導入の系列が在るように見せない。
        # /opencode は v1 撤去後も v2 画面へ転送するので、v2 の有効/無効で判断する。
        gate = {"opencode": "opencode-v2", "opencode-v2": "opencode-v2"}.get(full_path.rstrip("/"))
        if gate is not None and not feature_enabled(gate):
            return JSONResponse(status_code=404, content={"detail": "Not Found"})
        candidate = (DIST / full_path).resolve()
        if full_path and candidate.is_file() and candidate.is_relative_to(DIST.resolve()):
            return FileResponse(candidate)
        # index.html はキャッシュさせない（デプロイ後に旧チャンク参照が残るのを防ぐ）
        return FileResponse(DIST / "index.html", headers={"Cache-Control": "no-cache"})
else:

    @app.get("/", include_in_schema=False)
    def no_frontend():
        return JSONResponse(
            {"detail": "フロントエンドが未ビルドです。scripts/setup.sh を実行してください"}
        )
