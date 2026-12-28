from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import json
import logging
import time
from urllib.parse import urlsplit

import httpx

from app.addons import night_judge, registry, remote
from app.addons.contract import AddonHealthState, AddonReasonCode
from app.addons.schema import AddonHealthReport
from app.config import get_config
from app.http_tls import shared_ssl_context

logger = logging.getLogger("control_deck.addons.health")
HEALTH_RESPONSE_LIMIT = 64 * 1024
HEALTH_TIMEOUT_SECONDS = 3.0
POLL_INTERVAL_SECONDS = 15.0
MAX_BACKOFF_SECONDS = 120.0
FAILURES_BEFORE_UNAVAILABLE = 3
# 続いたら知らせる異常。準備待ち（モデル・worker の未導入など）は利用者の選択なので知らせない。
TROUBLE_REASONS = {AddonReasonCode.HEALTH_CHECK_FAILED, AddonReasonCode.SERVICE_UNREACHABLE,
                   AddonReasonCode.SERVICE_NOT_RUNNING}
# お休み中も、利用者が「緊急はお休み中も送る」を選んでいれば届ける異常（役目が止まっている）。
URGENT_REASONS = {AddonReasonCode.SERVICE_NOT_RUNNING, AddonReasonCode.SERVICE_UNREACHABLE}
TROUBLE_PERMISSION = "settings.manage"   # 異常の知らせを受ける人
TROUBLE_SECONDS = 180.0  # 更新・再起動の一瞬の切断では鳴らさない
_trouble: dict[str, dict] = {}
_kept: dict[str, tuple[str, float]] = {}   # 正常なときに拡張機能が message で伝えた預かり物と、その時刻
_judging: dict[str, asyncio.Task] = {}
_failure_counts: dict[str, int] = {}
_healthy_streaks: dict[str, int] = {}
_next_checks: dict[str, float] = {}


def _origin(url: str) -> str:
    parsed = urlsplit(url)
    return f"{parsed.scheme}://{parsed.netloc}"


def _loopback_host(host: str | None) -> bool:
    if host == "localhost":
        return True
    try:
        return bool(host and ipaddress.ip_address(host).is_loopback)
    except ValueError:
        return False


def approved_health_url(base_url: str, health_path: str) -> str:
    parsed = urlsplit(base_url)
    allowed = set(get_config().addons.allowed_origins)
    if not _loopback_host(parsed.hostname) and _origin(base_url) not in allowed:
        raise registry.AddonRegistryError("runtime originがaddons.allowed_originsにありません")
    return f"{base_url.rstrip('/')}{health_path}"


def _failure_report(unavailable: bool) -> AddonHealthReport:
    return AddonHealthReport.model_validate({
        "status": "unavailable" if unavailable else "degraded",
        "contract_version": "2.0",
        "reason_code": AddonReasonCode.SERVICE_UNREACHABLE,
        "message": "拡張機能serviceへ接続できません",
        "action": {"kind": "retry"},
    })


async def fetch_health(addon_id: str, client: httpx.AsyncClient | None = None) -> AddonHealthReport:
    current = await asyncio.to_thread(registry.status, addon_id)
    if current["machine"]:
        return await remote.health(addon_id, current["machine"])
    url = approved_health_url(current["runtime"]["base_url"], current["runtime"]["health_path"])
    owns_client = client is None
    if client is None:
        client = httpx.AsyncClient(timeout=HEALTH_TIMEOUT_SECONDS, follow_redirects=False,
                                   verify=shared_ssl_context())
    try:
        response = await client.get(url, headers={"Accept": "application/json"})
        response.raise_for_status()
        if len(response.content) > HEALTH_RESPONSE_LIMIT:
            raise ValueError("health responseは64KiB以下にしてください")
        raw = json.loads(response.content)
        return AddonHealthReport.model_validate(raw)
    finally:
        if owns_client:
            await client.aclose()


def _watch(current: dict, report: AddonHealthReport) -> None:
    """異常が TROUBLE_SECONDS 続いたら 1 度だけ知らせる。治れば忘れる（ホームの行もここから出るので一緒に消える）。
    お休み中で届けられなかった人には、明けてもまだ治っていなければ、そのときに 1 度だけ届ける。
    役目が止まった異常（URGENT_REASONS）は、そのまえに起こすかを AI に聞く（_judge）。"""
    addon_id = current["id"]
    if report.status == AddonHealthState.HEALTHY:
        if report.message:
            _kept[addon_id] = (report.message, time.time())
        else:
            _kept.pop(addon_id, None)
    if report.reason_code not in TROUBLE_REASONS or report.status == AddonHealthState.HEALTHY:
        _trouble.pop(addon_id, None)
        return
    row = _trouble.get(addon_id)
    if row is None or row["reason"] != report.reason_code.value:
        kept, at = _kept.get(addon_id, ("", 0.0))
        row = _trouble[addon_id] = {"reason": report.reason_code.value, "since": time.time(), "told": False, "resting": [],
                                    "kept": kept, "kept_at": at, "waits": 0, "ask_at": None, "judged": ""}
    screens = (current.get("contributions") or {}).get("navigation") or []
    # 自分で異常を伝えられる拡張機能はその画面へ、つながらないものは管理の画面へ
    reported = report.reason_code != AddonReasonCode.SERVICE_UNREACHABLE and screens
    row.update(name=current["name"], message=report.message or "状態を確認してください",
               url=screens[0]["route"] if reported else f"/settings?extension={addon_id}")
    if time.time() - row["since"] < TROUBLE_SECONDS or (row["told"] and not row["resting"]):
        return
    from app.alerts import events

    send = dict(title=f"{row['name']} に異常があります", body=row["message"][:120], url=row["url"],
                tag=f"addon-{addon_id}-{row['reason']}", permission=TROUBLE_PERMISSION,
                urgent=report.reason_code in URGENT_REASONS)
    if not row["told"]:
        row["told"] = True
        row["resting"] = events.notify_event("addon_alert", **send, cooldown=3600)["resting"]
        if row["resting"] and send["urgent"]:
            row["ask_at"] = time.time()
    else:
        row["resting"] = events.notify_event("addon_alert", **send, user_ids=row["resting"], again=True)["resting"]


async def _judge(addon_id: str, row: dict) -> None:
    """お休み中の人を起こすかを聞き、答えに従う。聞いている間に治っていたら何もしない。"""
    try:
        await _judge_once(addon_id, row)
    except Exception as exc:  # noqa: BLE001 - 聞くこと自体に失敗しても、朝まで黙らずにもう一度聞く
        logger.error("夜の判断に失敗しました id=%s type=%s", addon_id, type(exc).__name__)      # 例外の文には拡張機能の文が混ざりうる
        row["ask_at"] = time.time() + 60


def _entrusted(addon_id: str, row: dict) -> list[int]:
    """いま、この異常で起こすかを AI に任せている人。異常が治った・拡張機能が無効になった・任せるのをやめたら空。"""
    from app.alerts import events

    if _trouble.get(addon_id) is not row or not registry.status(addon_id)["enabled"]:
        return []
    return events.judged_users(row["resting"], TROUBLE_PERMISSION)


async def _judge_once(addon_id: str, row: dict) -> None:
    from app.alerts import events

    users = await asyncio.to_thread(_entrusted, addon_id, row)
    if not users:
        return
    verdict = await night_judge.ask(row, time.time(), await asyncio.to_thread(events.minutes_to_morning, users[0]),
                                    lambda: bool(_entrusted(addon_id, row)))
    await asyncio.to_thread(night_judge.remember, verdict)
    users = await asyncio.to_thread(_entrusted, addon_id, row)      # 聞いている間に治った・朝になった・任せるのをやめた人を除く
    if not users:
        return
    said = f"{'起こす' if verdict.wake else '様子を見る'}（{verdict.text}）"
    row["judged"] = f"{'決まり' if verdict.by == 'rule' else 'AI'}の判断: {said}"
    logger.info("夜の判断 id=%s wake=%s reason=%s by=%s model=%s", addon_id, verdict.wake, verdict.reason, verdict.by, verdict.model or "-")
    if not verdict.wake:
        row["waits"] += 1
        # 預かり物が無ければ、聞くのは 1 度だけ（朝に知らせる）。待てるのは合わせて LONGEST まで
        row["ask_at"] = min(time.time() + night_judge.AGAIN, row["since"] + night_judge.LONGEST) if night_judge.held(row) else None
        return
    result = await asyncio.to_thread(
        events.notify_event, "addon_alert", title=f"{row['name']} に異常があります", body=f"{row['message'][:120]}\n{row['judged']}",
        url=row["url"], tag=f"addon-{addon_id}-{row['reason']}", permission=TROUBLE_PERMISSION, user_ids=users, again=True, wake=True)
    row["resting"] = [uid for uid in row["resting"] if uid not in users or uid in result["resting"]]


def _judge_when_due(addon_id: str) -> None:
    """返事に数分かかりうるので、健康確認を待たせず横で聞く。1 件ずつ。"""
    row, task = _trouble.get(addon_id), _judging.get(addon_id)
    if row and row["resting"] and row["ask_at"] and time.time() >= row["ask_at"] and (task is None or task.done()):
        row["ask_at"] = None
        _judging[addon_id] = asyncio.create_task(_judge(addon_id, row))


def notices() -> list[dict]:
    """ホームの要対応に出す行（知らせた異常のうち、まだ治っていないもの）。"""
    return [{"key": f"addon:{addon_id}:{row['reason']}"[:80], "level": "warning", "title": f"{row['name']} に異常があります",
             "message": " ".join(x for x in (row["message"][:120], row.get("judged")) if x), "to": row["url"], "at": row["since"]}
            for addon_id, row in list(_trouble.items()) if row["told"]]


async def recheck(addon_id: str, client: httpx.AsyncClient | None = None) -> dict:
    current = await asyncio.to_thread(registry.status, addon_id)
    if not current["enabled"]:
        raise registry.AddonRegistryError("無効な拡張機能は再確認できません")
    failed = False
    try:
        fetched = await fetch_health(addon_id, client)
    except (httpx.HTTPError, ValueError, json.JSONDecodeError, registry.AddonRegistryError) as exc:
        failed = True
        count = _failure_counts.get(addon_id, 0) + 1
        _failure_counts[addon_id] = count
        _healthy_streaks[addon_id] = 0
        fetched = _failure_report(count >= FAILURES_BEFORE_UNAVAILABLE)
        logger.info("addon health失敗 id=%s count=%d type=%s", addon_id, count, type(exc).__name__)
    else:
        _failure_counts[addon_id] = 0
        previous = await asyncio.to_thread(registry.health_observation, addon_id)
        if fetched.status == AddonHealthState.HEALTHY and previous and previous.report.status == AddonHealthState.DEGRADED:
            streak = _healthy_streaks.get(addon_id, 0) + 1
            _healthy_streaks[addon_id] = streak
            if streak < 2:
                fetched = previous.report
        else:
            _healthy_streaks[addon_id] = 0
    result = await asyncio.to_thread(registry.update_health, addon_id, fetched, failed=failed)
    if current["machine"]:
        _trouble.pop(addon_id, None)       # 借りている物の異常は、動いている機械の側が知らせる
    else:
        await asyncio.to_thread(_watch, current, fetched)
    _judge_when_due(addon_id)
    failures = _failure_counts.get(addon_id, 0)
    interval = min(MAX_BACKOFF_SECONDS, POLL_INTERVAL_SECONDS * (2 ** max(0, failures - 1))) if failed else POLL_INTERVAL_SECONDS
    _next_checks[addon_id] = time.monotonic() + interval
    return result


async def poll_once(client: httpx.AsyncClient | None = None) -> None:
    now = time.monotonic()
    # 全 Add-on の manifest・state を読むので、event loop の外で走らせる
    listed = await asyncio.to_thread(registry.list_addons)
    enabled_ids = {item["id"] for item in listed if item["enabled"]}
    for addon_id in list(_next_checks):
        if addon_id not in enabled_ids:
            _next_checks.pop(addon_id, None)
            _failure_counts.pop(addon_id, None)
            _healthy_streaks.pop(addon_id, None)
            _trouble.pop(addon_id, None)
            _kept.pop(addon_id, None)
    for addon_id in sorted(enabled_ids):
        if now < _next_checks.get(addon_id, 0):
            continue
        with contextlib.suppress(registry.AddonRegistryError):
            await recheck(addon_id, client)


async def health_loop() -> None:
    while True:
        try:
            await poll_once()
        except Exception:  # noqa: BLE001 - one bad add-on must not stop the host loop
            logger.exception("addon health pollingに失敗しました")
        await asyncio.sleep(1)


def reset_for_tests() -> None:
    _failure_counts.clear()
    _healthy_streaks.clear()
    _next_checks.clear()
    _trouble.clear()
    _kept.clear()
    _judging.clear()
