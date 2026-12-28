from __future__ import annotations

import asyncio
import logging
import os
import re as _re
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, Request, Response
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from app.security.compression import SelectiveGZipMiddleware
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy.orm import Session

from app.bootstrap import init_db, seed_roles
from app.config import REPO_ROOT, get_config
from app.database import SessionLocal, get_db
from app.monitoring.collector import collector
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
    from app.standby import role as standby_role

    if standby_role.is_active():         # 控えの間は Workflow を動かさないので、行にも触らない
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
    from app.monitoring.fan_control import run as fan_control_loop
    from app.alerts.engine import alert_loop
    from app.maintenance.service import maintenance_loop
    from app.maintenance.auto_update import auto_update_loop
    from app.features.auto_update import feature_auto_update_loop
    from app.speech.updates import speech_auto_update_loop
    from app.platforms import host
    from app.project_lab.runs import watch_runs_loop as project_run_watch_loop
    from app.terminals.automation_clock import schedule_clock_loop
    from app.integrations.opencode.chat_server import idle_reap_loop as opencode_chat_idle_reap_loop
    from app.news.service import news_loop
    from app.knowledge import atlas_queue, translate_queue
    from app.commander.resume import resume_loop as commander_resume_loop
    from app.commander.team_watch import watch_loop as commander_team_watch_loop
    from app.maintenance import memory_guard
    from app.maintenance.watchdog import (
        _loop_ticker,
        notify_ready,
        start_stall_watcher,
        watchdog_loop,
    )
    from app.workflows import chat_resume
    from app.workflows.engine import pause_recovery_loop, scheduler_loop, system_event_loop
    from app.workflows.business_events import delivery_loop as business_event_delivery_loop
    from app.models_mgmt.llama import idle_unload_loop as llama_idle_unload_loop
    from app.models_mgmt import large_model_lifecycle
    from app.models_mgmt import nodes as inference_nodes
    from app.models_mgmt.runpod import guard_loop as runpod_guard_loop
    from app.server_mode import service as server_mode_service
    from app.applications.health import health_check_loop
    from app.addons.health import health_loop as addon_health_loop
    from app.addons.lending import sweep_loop as addon_lending_sweep_loop
    from app.commander.lent_teams import sweep_loop as lent_teams_sweep_loop
    from app.commander.remote_teams import watch_loop as remote_teams_watch_loop
    from app.resources.broker import broker as resource_broker
    from app.resources.devices import refresh_loop as resource_device_refresh_loop
    from app.models_mgmt.resource_provider import provider as llama_resource_provider
    from app.resources.addon_provider import provider as addon_residency_provider
    from app.models_mgmt.thinking import migrate_shared_reasoning
    from app.features.registry import restore_enabled_services, restore_feature_services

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
    from app.models_mgmt import content_guard

    if machine_wide:
        from app.skills import watch as skills_watch

        skills_watch.rescan_in_background()   # 検査の決まりの版が変わっていたら、導入済みのスキルを 1 回だけ静的に再検査する（段 7）

    from app.diagnostics import journal as diagnostics_journal

    diagnostics_journal.warm_in_background()   # 診断の概要の journalctl（3 回で 20 秒）を起動時に裏で読んでおく

    content_guard._rebuild_bg()   # クラウド行きの要求を照らす守るデータの指紋を、起動時に裏で作る（スレッド）

    from app.project_lab.cast_flow import recover_all as project_cast_recover

    # 控え（ミラー）: 控えの間は、表だけがする仕事を止める。控えを決めていなければ、いままでどおり全部動く（standby/role.py）
    from app.standby import link as standby_link
    from app.standby.role import only_active, owns_machine_rows

    standby_link.on_startup()
    own_rows = owns_machine_rows()       # よその機械の DB を引き継いでいる間は、登録したアプリと端末の予約を動かさない

    tasks = [
        *diagnostics_recorder.start(),
        asyncio.create_task(standby_link.loop()),
        # 再起動で中断された取得などの Job を、起動後に裏で続きから作り直す
        # （保存した引数と登録済みの種類だけ。回数と期限の歯止めは jobs/service.py）。
        asyncio.create_task(jobs_service.resume_after_startup()),
        # 再起動で中断した AI アシスタントの回を、利用者の設定（既定は入）に従って裏で再開する（workflows/chat_resume.py）
        asyncio.create_task(only_active(chat_resume.resume_after_startup)),
        # Job が無いのに generating のまま残った発言を 60 秒おきに探して締める（再開の記録があれば再開へ渡す）
        asyncio.create_task(only_active(chat_resume.orphan_watch_loop)),
        # Project Lab「声と立ち絵」: 再起動で止まった作業を直す（途中は失敗・待ちは再開）
        asyncio.create_task(project_cast_recover()),
        asyncio.create_task(collector.run()),
        # 資料の全文の翻訳キュー（順番に・止まっても続きから・対話に道を譲る）。待ちが無ければ 2 秒ごとに見るだけ
        asyncio.create_task(only_active(translate_queue.queue_loop)),
        # 手元の本の Atlas の台帳（選別→分割・現代語の層→知識の項目。手元の LLM だけ・結果は文書の meta.atlas・対話に道を譲る）。待ちが無ければ 5 秒ごとに見るだけ
        asyncio.create_task(only_active(atlas_queue.queue_loop)),
        asyncio.create_task(only_active(scheduler_loop)),
        asyncio.create_task(only_active(pause_recovery_loop)),
        asyncio.create_task(only_active(system_event_loop)),
        asyncio.create_task(only_active(business_event_delivery_loop)),
        # Add-on へ貸した GPU を、生成が終わったら LLM へ返す。
        asyncio.create_task(llama_resource_provider().lending_loop()),
        asyncio.create_task(watchdog_loop()),
        asyncio.create_task(_loop_ticker()),
        asyncio.create_task(memory_guard.trim_loop()),   # glibc の空きを定期に OS へ返す（thread ごとの arena の肥大を抑える）
        *([asyncio.create_task(health_check_loop())] if own_rows else []),
        asyncio.create_task(addon_health_loop()),
        # ほかの機械へ貸した Add-on: 再起動で止まった貸し出しを締め、期限の切れた資料と渡す箱を消す（貸していなければ何もしない）
        asyncio.create_task(addon_lending_sweep_loop()),
        asyncio.create_task(lent_teams_sweep_loop()),   # ほかの機械から任されたチームの、済んだ作業場所を消す
        asyncio.create_task(remote_teams_watch_loop()),   # ほかの機械で動いているチームの様子・変更を受け取る
        asyncio.create_task(addon_residency_provider.refresh_loop()),
        asyncio.create_task(resource_broker.reaper_loop()),
        # 登録した推論ノード（別の機械）を 30 秒ごとに確かめる（登録が無ければ何もしない）
        asyncio.create_task(inference_nodes.health_loop()),
        # RunPod（外部の GPU）: 1 日の上限の見張り・使わない Pod の停止・endpoint の同期（鍵が無ければ何もしない）
        asyncio.create_task(only_active(runpod_guard_loop)),
        asyncio.create_task(resource_device_refresh_loop(resource_broker.devices)),
    ]
    if updates_itself() and not beside:
        # 正式 Release を、使われていない時間に自動適用する（L1、docs/POLICY-autonomous-development.md）。
        # 機械全体に効く常駐とは別に決める: 隔離したまま使い続ける本体でも、更新だけを使えるようにしてあれば動かす。
        tasks.append(asyncio.create_task(auto_update_loop()))
        # オプション機能を 1 日 1 回、決めた時刻に更新する（設定 → 機能と拡張）。
        tasks.append(asyncio.create_task(feature_auto_update_loop()))
        # 使っていないモデルを、決めた時間で手放す（設定 → モデル）。止めるのは、この本体が登録したモデルだけ。
        tasks.append(asyncio.create_task(llama_idle_unload_loop()))
        tasks.append(asyncio.create_task(large_model_lifecycle.idle_unload_loop()))
        if not machine_wide:       # 全部の復元は下で起こす。隔離したまま使い続ける本体では、導入済みの機能のサービスだけを起こし直す
            tasks.append(asyncio.create_task(asyncio.to_thread(restore_feature_services)))
    if machine_wide:
        tasks += [
            asyncio.create_task(asyncio.to_thread(restore_enabled_services)),
            asyncio.create_task(fan_control_loop()),
            # サーバーモードが入のまま再起動したとき、ControlDeck 側の設定とデスクトップの常駐を入に揃える。
            asyncio.create_task(asyncio.to_thread(server_mode_service.reconcile)),
            asyncio.create_task(maintenance_loop()),
            asyncio.create_task(only_active(alert_loop)),
            asyncio.create_task(large_model_lifecycle.autostart()),
            asyncio.create_task(speech_auto_update_loop()),
            # Project Run の終わりを見つけて、起動した人へ通知する（画面を閉じていても）。
            asyncio.create_task(project_run_watch_loop()),
            # 端末の予約（.timer の無い OS だけ、本体が時刻を見る）。
            *([asyncio.create_task(schedule_clock_loop())] if own_rows and not host.unit_timers else []),
            # 使われていない OpenCode の会話サーバー（箱）を止める（前は次の会話を始めたときだけ止めていた）。
            asyncio.create_task(opencode_chat_idle_reap_loop()),
            # ニュースの専門ページ: 30 分ごとに各ソースを取り直す（外へ通信するので検証用インスタンスでは動かさない）。
            asyncio.create_task(only_active(news_loop)),
            # AI Commander: 上限で止まったコンソールを回復の時刻に「続けて」で再開する（LLM なし）。
            asyncio.create_task(commander_resume_loop()),
            # Nexarch の AI チーム: 作業中のタスクの担当が入力待ちに戻ったら報告を取り込み、止まった・上限を通知する。
            asyncio.create_task(commander_team_watch_loop()),
        ]
        # SearXNG は基本停止・検索時に自動起動。自動起動分はアイドルで自動停止する
        from app.workflows import searxng

        tasks.append(asyncio.create_task(searxng.idle_stop_loop()))
    start_stall_watcher()
    notify_ready()
    from app.standby import swap as standby_swap

    await asyncio.to_thread(standby_swap.started)       # 入れ替えた後の、初めての起動が終わった
    from app import datahome

    await asyncio.to_thread(datahome.stamp)             # data と鍵の目印（次の起動で、無くなっていたら止めるため）
    logger.info("AONEXIS 起動完了")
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
    if machine_wide:  # 起こしたときだけ止める（検証用・テスト用では読み込んでいない）
        await bounded("SearXNG の停止", searxng.lifecycle_stop())  # SearXNG も一緒に停止
    for task in tasks:
        task.cancel()
    # 全部の task を同時に取り消して待つ（1 つずつ待つと、取り消しに応じない task の数だけ上限が積み上がる）
    done, pending = await asyncio.wait(tasks, timeout=SHUTDOWN_STEP_SECONDS)
    if pending:
        logger.warning("終了時に取り消しへ応じなかった常駐 task が %d 件。置いて先へ進む", len(pending))
    for task in done:
        with contextlib.suppress(asyncio.CancelledError, Exception):
            task.result()
    # Controllerが再適用しないよう先にタスクを停止してからautoへ戻す。
    # ファン制御を起こしたときだけ戻す（検証用・テスト用のインスタンスが本番のファンを触らない）
    if machine_wide:
        from app.monitoring.fan_control import shutdown as fan_control_shutdown
        await bounded("ファンを auto へ戻す", asyncio.to_thread(fan_control_shutdown))


app = FastAPI(title="AONEXIS", lifespan=lifespan, docs_url=None, redoc_url=None)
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
    入りうる）。場所と理由だけを残す。
    """
    reasons = [
        {"loc": ".".join(str(part) for part in error.get("loc", ())), "msg": error.get("msg")}
        for error in exc.errors()[:10]
    ]
    logger.warning("422 %s %s: %s", request.method, request.url.path, reasons)
    return JSONResponse(status_code=422, content={"detail": jsonable_encoder(exc.errors())})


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


from app.applications.router import router as apps_router  # noqa: E402
from app.audit.router import router as audit_router  # noqa: E402
from app.auth.router import router as auth_router  # noqa: E402
from app.access.router import router as access_router  # noqa: E402
from app.files.router import router as files_router  # noqa: E402
from app.logs.router import router as logs_router  # noqa: E402
from app.monitoring.router import router as system_router  # noqa: E402
from app.monitoring.fan_router import router as fan_router  # noqa
from app.monitoring.gpu_tuning_router import router as gpu_tuning_router  # noqa: E402
from app.power.router import router as power_router  # noqa: E402
from app.terminals.router import router as terminals_router  # noqa: E402
from app.terminals.run import router as terminal_run_router  # noqa: E402
from app.terminals.automation_router import router as terminal_automation_router  # noqa: E402
from app.commander.router import router as commander_router  # noqa: E402
from app.workflows.router import router as workflows_router  # noqa: E402
from app.workflows.runner_router import router as workflow_runner_router  # noqa: E402
from app.flow_app.router import router as flow_app_router  # noqa: E402
from app.project_lab.router import router as project_lab_router  # noqa: E402
from app.alerts.router import router as alerts_router  # noqa: E402
from app.alerts.push_router import router as push_router  # noqa: E402
from app.alerts.home_notice import router as home_notice_router  # noqa: E402
from app.home.summary import router as home_summary_router  # noqa: E402
from app.news.router import router as news_router  # noqa: E402
from app.remote_desktop.router import router as remote_router  # noqa: E402
from app.remote_desktop.settings_router import router as remote_desktop_settings_router  # noqa: E402
from app.display_power.router import router as display_power_router  # noqa: E402
from app.server_mode.router import router as server_mode_router  # noqa: E402
from app.gitrepos.router import router as gitrepos_router  # noqa: E402
from app.workflows.knowledge_router import router as knowledge_router  # noqa: E402
from app.patents.router import router as patents_router  # noqa: E402
from app.web_collector.router import router as web_collector_router  # noqa: E402
from app.knowledge.router import router as knowledge_v2_router  # noqa: E402
from app.knowledge.search_router import router as search_router  # noqa: E402
from app.settings_keys import router as settings_keys_router  # noqa: E402
from app.memory.router import router as memory_router  # noqa: E402
from app.workflows.chat_router import router as chat_router, socket_router as chat_socket_router  # noqa: E402
from app.workflows.samplebook import router as samplebook_router  # noqa: E402
from app.workflows.hooks_router import router as hooks_router  # noqa: E402
from app.workflows.chat_persist import router as chat_persist_router  # noqa: E402
from app.workflows.asr import router as chat_asr_router  # noqa: E402
from app.speech.router import router as speech_router  # noqa: E402
from app.companion.router import router as companion_router  # noqa: E402
from app.jobs.router import router as jobs_router  # noqa: E402
from app.models_mgmt.gateway import router as llm_gateway_router
from app.models_mgmt.runtime_provider import ANSWERED_BY
from app.models_mgmt.router import router as models_router  # noqa: E402
from app.models_mgmt.nodes_api import router as inference_nodes_router  # noqa: E402
from app.model_share.api import router as model_share_router  # noqa: E402
from app.models_mgmt.runpod_api import router as runpod_router  # noqa: E402
from app.features.router import router as features_router  # noqa: E402
from app.skills.router import router as skills_router  # noqa: E402
from app.features.registry import follow_switch, is_enabled as feature_enabled  # noqa: E402
from app.plugins.router import router as plugins_router  # noqa: E402
from app.addons.router import router as addons_router  # noqa: E402
from app.commander.lent_teams_router import router as lent_teams_router  # noqa: E402
from app.work.lent_router import router as lent_work_router  # noqa: E402
from app.addons.desk import CutShort, router as desk_router  # noqa: E402
from app.addons.at import router as at_router  # noqa: E402
from app.addons.inbox_router import router as addon_inbox_router  # noqa: E402
from app.addons.agent_mcp import router as addon_agent_mcp_router  # noqa: E402
from app.addons.borrow_api import router as addon_borrow_router  # noqa: E402
from app.addons.desk_tree import router as desk_tree_router  # noqa: E402
from app.addons.lending_router import admin_router as addon_lending_admin_router, router as addon_lending_router  # noqa: E402
from app.placement.router import router as placement_router  # noqa: E402
from app.standby import role as standby_role  # noqa: E402
from app.link.router import admin_router as link_admin_router, lent_router as link_lent_router, router as link_router  # noqa: E402
from app.standby.router import admin_router as standby_admin_router, router as standby_router  # noqa: E402
from app.addons.proxy import router as addon_frame_router  # noqa: E402
from app.resources.router import router as resources_router  # noqa: E402
from app.addon_runtime.router import router as addon_runtime_router  # noqa: E402

API = "/api/v1"
app.include_router(auth_router, prefix=API)
from app.auth.passkeys import router as passkey_router
app.include_router(passkey_router, prefix=API)
app.include_router(access_router, prefix=API)
app.include_router(apps_router, prefix=API)
# アプリ内Webビュー proxy（同一オリジン・iframe用のためAPI prefixなし）
from app.applications.webview import router as appview_router  # noqa: E402
from app.project_lab.webview import router as project_view_router  # noqa: E402

app.include_router(appview_router)
app.add_middleware(CutShort)                 # いちばん外（後から足した物が外側になる）
app.include_router(project_view_router)
app.include_router(addon_frame_router)
app.include_router(logs_router, prefix=API)
app.include_router(system_router, prefix=API)
app.include_router(fan_router, prefix=API)
app.include_router(gpu_tuning_router, prefix=API)
app.include_router(power_router, prefix=API)
app.include_router(audit_router, prefix=API)
app.include_router(files_router, prefix=API)
app.include_router(terminals_router, prefix=API)
app.include_router(terminal_run_router, prefix=API)
app.include_router(terminal_automation_router, prefix=API)
app.include_router(commander_router, prefix=API)
from app.commander.leader_mcp import router as commander_leader_mcp_router  # noqa: E402

app.include_router(commander_leader_mcp_router, prefix=API)  # チームリーダーの MCP（token 認証・loopback だけ）
app.include_router(samplebook_router, prefix=API)  # /workflows/samples は /workflows/{id} より先に登録
app.include_router(workflow_runner_router, prefix=API)
app.include_router(flow_app_router, prefix=API)
app.include_router(project_lab_router, prefix=API)
app.include_router(workflows_router, prefix=API)
app.include_router(alerts_router, prefix=API)
app.include_router(push_router, prefix=API)
app.include_router(home_notice_router, prefix=API)
app.include_router(home_summary_router, prefix=API)
app.include_router(news_router, prefix=API)
app.include_router(remote_router, prefix=API)
app.include_router(remote_desktop_settings_router, prefix=API)
app.include_router(display_power_router, prefix=API)
app.include_router(server_mode_router, prefix=API)
app.include_router(gitrepos_router, prefix=API)
# OpenAI互換ゲートウェイ。OpenCode等の直結クライアントにもKV受け入れ制御を効かせる。
# 認証はセッションCookieではなく専用APIキー（OpenAI互換クライアントはCookieを持てない）。
app.include_router(llm_gateway_router, prefix=API)
from app.knowledge.chat_space import guard as _chat_space_guard  # noqa: E402

# 会話の添付の置き場は、会話の持ち主だけ。名前か参照を要求に書ける router の全部に付ける
_CHAT_SPACE = [Depends(_chat_space_guard)]
app.include_router(knowledge_router, prefix=API, dependencies=_CHAT_SPACE)
app.include_router(patents_router, prefix=API, dependencies=_CHAT_SPACE)
app.include_router(web_collector_router, prefix=API)
app.include_router(knowledge_v2_router, prefix=API, dependencies=_CHAT_SPACE)
app.include_router(search_router, prefix=API, dependencies=_CHAT_SPACE)
app.include_router(settings_keys_router, prefix=API)
app.include_router(memory_router, prefix=API)
app.include_router(chat_router, prefix=API, dependencies=_CHAT_SPACE)
app.include_router(chat_socket_router, prefix=API)
app.include_router(chat_persist_router, prefix=API)
app.include_router(chat_asr_router, prefix=API)
app.include_router(speech_router, prefix=API)
app.include_router(companion_router, prefix=API)  # コンパニオン機器（M5Stack StopWatch）。機器側は Bearer の鍵
app.include_router(hooks_router, prefix=API)
app.include_router(jobs_router, prefix=API)
app.include_router(models_router, prefix=API)
app.include_router(inference_nodes_router, prefix=API)
app.include_router(model_share_router, prefix=API)
app.include_router(runpod_router, prefix=API)
app.include_router(features_router, prefix=API)
from app.diagnostics.router import router as diagnostics_router  # noqa: E402

app.include_router(diagnostics_router, prefix=API)
from app.route_map_api import router as route_map_router  # noqa: E402
from app.feature_map_api import router as feature_map_router  # noqa: E402

app.include_router(route_map_router, prefix=API)
app.include_router(feature_map_router, prefix=API)
app.include_router(skills_router, prefix=API)
app.include_router(plugins_router, prefix=API)
app.include_router(addons_router, prefix=API)
app.include_router(lent_teams_router, prefix=API)
app.include_router(lent_work_router, prefix=API)
app.include_router(addon_inbox_router, prefix=API)
app.include_router(addon_borrow_router, prefix=API)
app.include_router(addon_agent_mcp_router, prefix=API)
app.include_router(desk_tree_router, prefix=API)
app.include_router(addon_lending_router, prefix=API)
app.include_router(addon_lending_admin_router, prefix=API)
app.include_router(link_router, prefix=API)
app.include_router(link_admin_router, prefix=API)
app.include_router(link_lent_router, prefix=API)
app.include_router(desk_router, prefix=API)
app.include_router(at_router, prefix=API)
app.include_router(placement_router, prefix=API)
app.include_router(standby_router, prefix=API)
app.include_router(standby_admin_router, prefix=API)
app.include_router(resources_router, prefix=API)
app.include_router(addon_runtime_router, prefix=API)
_opencode_routes: list = []


def _opencode(enabled: bool) -> None:
    """OpenCode の口を付け外しする。使わない間は読み込まない（約 11 MB）。画面で有効にしたら、起動し直さずに使える。"""
    routes = app.router.routes
    routes[:] = [route for route in routes if route not in _opencode_routes]
    _opencode_routes.clear()
    if enabled:
        from app.integrations.opencode.router import router as opencode_router

        rest = list(routes)
        app.include_router(opencode_router, prefix=API)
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

if DIST.is_dir():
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
