"""オプション機能の自動更新（1 日 1 回、決めた時刻に）。

2026-11-20 利用者「設定の機能と拡張のオプション機能を、1 日 1 回ぐらい時間を決めて自動でバージョンアップできるように。
ボタンと時間設定を付けて」。

- 決めた時刻（サーバーの時計）を過ぎたら、その日のうちに 1 回だけまとめて更新する
- 使われている間（推論中・Job・OpenCode のセッション・Add-on の GPU）は待ち、空いたら始める
  （判定は本体の自動更新と同じ maintenance.auto_update.busy_reasons と、ほかの機械から任された仕事）
- そのために眠っている機械を起こさない。眠っている間に時刻を過ぎたら、次に起きた日のうちに、起きて SETTLE_S たち、空いてから始める
  （仕事のために起こされた直後に、使う物を入れ替えない）。時刻の AHEAD_S 前からと、済むまでの間は、眠らせない（awaited）
- 更新するのは ControlDeck が導入した（managed）もので、壊れていないもの。音声エンジンは開発終了なので除く。
  GPU ランタイムと release bundle は新しい Release があるときだけ。npm は各自の更新（最新を取得）に任せる
- 1 つが失敗しても残りは続ける。結果は保存して設定画面に出し、通知先へも送る
- 「今すぐ更新」は時刻を待たずに同じ処理を Job で走らせる

検証用インスタンス（CONTROL_DECK_ISOLATED）では自動では動かない。隔離したまま更新だけを使う起動
（CONTROL_DECK_ISOLATED_UPDATE=1）では、本体の自動更新と同じく動く。
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
from datetime import datetime, timedelta
from pathlib import Path

from app.config import data_dir

logger = logging.getLogger("control_deck.feature_auto_update")

DEFAULTS = {"enabled": False, "time": "04:00"}
JOB_KIND = "feature.auto_update"
AHEAD_S = 10 * 60
SETTLE_S = 10 * 60
HOLD_S = SETTLE_S + 5 * 60      # 始められるのに始まらない（更新の仕組みが壊れている など）とき、眠らせないのはここまで
SLEPT_S = 120                   # 60 秒の待ちがこれより長くかかったら、機械が眠っていた
_awake_since: float | None = None       # 起きた・起動した時刻（monotonic。見張りが動いていなければ None）
_free_since: float | None = None        # ほかに使う人がいなくなった時刻（monotonic。使われている間と、まだ見ていない間は None）
_TIME = re.compile(r"([01][0-9]|2[0-3]):[0-5][0-9]")


def _settings_path() -> Path:
    return data_dir() / "updates" / "features-auto.json"


def _state_path() -> Path:
    return data_dir() / "updates" / "features-auto-state.json"


def _read(path: Path) -> dict:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def _write(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def valid_time(value: object) -> bool:
    return isinstance(value, str) and bool(_TIME.fullmatch(value))


def get_settings() -> dict:
    raw = _read(_settings_path())
    return {
        "enabled": bool(raw.get("enabled", DEFAULTS["enabled"])),
        "time": raw["time"] if valid_time(raw.get("time")) else DEFAULTS["time"],
    }


def save_settings(patch: dict) -> dict:
    values = get_settings()
    if "enabled" in patch:
        values["enabled"] = bool(patch["enabled"])
    if "time" in patch:
        if not valid_time(patch["time"]):
            raise ValueError("時刻は HH:MM（00:00〜23:59）で指定してください")
        values["time"] = patch["time"]
    _write(_settings_path(), values)
    return get_settings()


def get_state() -> dict:
    """前回の実行（日付・始めた/終えた時刻・各機能の結果）。"""
    return _read(_state_path())


def due(settings: dict, state: dict, now: datetime) -> bool:
    """今日の時刻を過ぎていて、今日まだ自動で走らせていなければ True。"""
    if not settings["enabled"]:
        return False
    if now.strftime("%H:%M") < settings["time"]:
        return False
    return state.get("scheduled_date") != now.strftime("%Y-%m-%d")


def awaited(now: datetime) -> str:
    """この機械を眠らせない理由（node_status.in_use が足す）。時刻の少し前と、過ぎてから始まるまで。無ければ空。"""
    settings, state = get_settings(), get_state()
    if not settings["enabled"] or _awake_since is None:
        return ""
    if due(settings, state, now):
        return "" if _free_since is not None and time.monotonic() - max(_awake_since, _free_since) >= HOLD_S else "もうすぐ予約がある（オプション機能の自動更新。空いたら始めます）"
    hour, minute = map(int, settings["time"].split(":"))
    start = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if start < now:
        start += timedelta(days=1)
    left = (start - now).total_seconds()
    if left > AHEAD_S or state.get("scheduled_date") == start.strftime("%Y-%m-%d"):
        return ""
    return f"もうすぐ予約がある（オプション機能の自動更新。{int(left // 60)} 分後）"


def _busy() -> list[str]:
    """更新を始めずに待つ理由。"""
    from app.maintenance.auto_update import busy_reasons
    from app.models_mgmt import node_status

    return busy_reasons() + node_status.lent_out()


def running() -> bool:
    from app.jobs import service as jobs

    return any(job.kind == JOB_KIND and job.status in ("queued", "running") for job in list(jobs._jobs.values()))


def targets() -> list[dict]:
    """更新の対象（ControlDeck が導入した・壊れていない・更新の仕組みがある・この OS で更新できる）。"""
    from app.features.registry import invalidate_feature_cache, list_features

    invalidate_feature_cache()
    return [item for item in list_features()
            if item.get("installed") and item.get("managed") and not item.get("error") and not item.get("host_note")
            and item.get("kind") not in ("speech-engine", "playwright-browsers", "system-packages", "android-sdk", "box-playwright", "lean-toolchain")
            and not item.get("pinned")             # 版を固定した物（RustXNG）は、利用者が押したときだけ取りに行く
            and not item.get("keep_running")]      # 止まっては困る常駐は、更新で止まる時を人が選ぶ


async def _update_one(item: dict, job=None) -> dict:
    from app.features import gpu_runtime, registry, release_bundle

    feature_id = str(item["id"])
    before = str(item.get("version") or "")
    entry = {"id": feature_id, "name": str(item.get("name") or feature_id), "before": before,
             "after": before, "status": "current", "message": ""}
    try:
        if item.get("kind") == "gpu-runtime":
            release = await gpu_runtime.release_status(feature_id)
            if release.get("error"):
                return {**entry, "status": "failed", "message": str(release["error"])}
            if not release.get("update_available"):
                return entry
            if release.get("held"):                # 前に失敗して戻した版。次の版が出るまで、毎日は試さない（人が押せば試す）
                return {**entry, "message": f"{release.get('latest_tag')} は見送りました: {release['held']}"}
            result = await gpu_runtime.update(feature_id, job)
        else:
            if item.get("kind") == "release-bundle" and before == await asyncio.to_thread(
                release_bundle.published_version, registry.FEATURES[feature_id]
            ):
                return entry                       # 同じ版を入れ直すと、動いているサービスが止まる
            result = await asyncio.to_thread(registry.update, feature_id)
        after = str(result.get("version") or registry.status(feature_id).get("version") or "")
        return {**entry, "after": after, "status": "updated" if after and after != before else "current"}
    except Exception as exc:  # noqa: BLE001 - 1 つの失敗で残りを止めない
        logger.warning("オプション機能 %s の自動更新に失敗しました: %s", feature_id, exc)
        return {**entry, "status": "failed", "message": str(exc)[:300]}


async def run_all(job=None, *, trigger: str = "manual") -> dict:
    """対象を 1 つずつ更新し、結果を保存して返す。"""
    from app.features.registry import invalidate_feature_cache

    state = get_state()
    state.update({"started_at": time.time(), "trigger": trigger, "finished_at": None, "results": []})
    _write(_state_path(), state)
    items = await asyncio.to_thread(targets)
    results = []
    for index, item in enumerate(items):
        if job:
            job.set_progress(f"{item.get('name') or item['id']} を確認・更新中", index, len(items))
        results.append(await _update_one(item, job))
        state["results"] = results
        _write(_state_path(), state)
    invalidate_feature_cache()
    state["finished_at"] = time.time()
    _write(_state_path(), state)
    if job:
        job.set_progress("完了", len(items), len(items))
    await _report(results, trigger)
    return {"results": results}


async def _report(results: list[dict], trigger: str) -> None:
    updated = [r for r in results if r["status"] == "updated"]
    failed = [r for r in results if r["status"] == "failed"]
    if not updated and not failed:
        return
    from app.maintenance.auto_update import notify

    lines = [f"{r['name']}: {r['before'] or '?'} → {r['after']}" for r in updated]
    lines += [f"{r['name']}: 失敗（{r['message']}）" for r in failed]
    title = "オプション機能を更新しました" if not failed else "オプション機能の更新で失敗がありました"
    if trigger == "schedule":
        title = "（自動）" + title
    await notify(title, "\n".join(lines))


def start_job(owner_user_id: int | None = None, *, trigger: str = "manual"):
    from app.jobs import service as jobs

    async def run(job: jobs.Job) -> dict:
        return await run_all(job, trigger=trigger)

    return jobs.create(JOB_KIND, "オプション機能の一括更新", run, owner_user_id=owner_user_id)


async def tick(now: datetime) -> bool:
    """1 回分の判断。自動の更新を始めたら True。"""
    global _free_since
    settings = get_settings()
    state = get_state()
    if not due(settings, state, now) or running():
        _free_since = None
        return False
    from app.maintenance import self_update

    reasons = await asyncio.to_thread(_busy)
    if reasons:
        _free_since = None
        logger.info("オプション機能の自動更新を待っています: %s", "、".join(reasons))
        return False
    _free_since = _free_since or time.monotonic()
    if _awake_since is not None and time.monotonic() - _awake_since < SETTLE_S:
        return False
    # 本体の更新が予定・実行中なら重ねない（本体の再起動でこちらの Job が途中で切れる）
    try:
        phase = str(((await asyncio.to_thread(self_update._saved_state)) or {}).get("phase") or "")
    except Exception:  # noqa: BLE001
        phase = ""
    if phase in ("scheduled", "running"):
        return False
    state["scheduled_date"] = now.strftime("%Y-%m-%d")
    _write(_state_path(), state)
    start_job(trigger="schedule")
    return True


async def feature_auto_update_loop() -> None:
    from app.config import updates_itself

    if not updates_itself():
        return
    global _awake_since, _free_since
    _awake_since = time.monotonic()
    while True:
        before = time.time()
        await asyncio.sleep(60)
        if time.time() - before > SLEPT_S:
            _awake_since, _free_since = time.monotonic(), None
        try:
            await tick(datetime.now())
        except Exception:  # noqa: BLE001 - 判断の失敗で service を止めない
            _free_since = _free_since or time.monotonic()       # 確かめられないまま、いつまでも眠れなくしない（awaited）
            logger.exception("オプション機能の自動更新の判断に失敗しました")
