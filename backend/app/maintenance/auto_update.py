"""ControlDeck 本体の自動適用（docs/POLICY-autonomous-development.md の L1）。

正式 Release が出ていて、ControlDeck が使われていない時間が続いたら、管理者が押すのと同じ
更新（self_update.start）を始める。更新そのもの（バックアップ・build・再起動・確認・失敗時の
巻き戻し）は self_update が行う。ここが決めるのは「いつ始めるか」と「結果を知らせる」だけ。

使われているとみなすもの（どれか 1 つでもあれば待つ）:
- ゲートウェイの推論中（OpenCode・チャット・Add-on の AI）、Add-on へ GPU を貸している最中
- 実行中・待機中の Job（Workflow・Add-on の生成・OpenCode の headless 実行）
- 開いている OpenCode の対話セッション（再起動で LLM への接続が切れる）
- Add-on が持っている GPU の lease

検証用インスタンス（CONTROL_DECK_ISOLATED）では動かない。隔離したまま更新だけを使う起動（CONTROL_DECK_ISOLATED_UPDATE=1）では動く。

強制（force・既定は入。利用者 2026-11-28「本体の更新は 5 分ごとにチェックして、強制的に更新する機能を入れて。
使われている時でも更新する。既定 On」）: 上の「使われている」を待たず、新しい Release を見つけたらすぐ適用する。
走っている AI チーム・Job は再起動で中断される（AI チームは起動のときに再開する）。切れば従来どおり待つ。
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from pathlib import Path

from app.config import data_dir

logger = logging.getLogger("control_deck.auto_update")

# hold_on_rollback: 前の版へ戻したとき、そのときの最新 Release を自動更新の対象から外す（戻した版を保留にする。
# 2026-11-30。外さないと、戻した直後の次の確認で自動更新が最新へ上げ直す）。新しい Release が出たら保留は自動で解ける。
DEFAULTS = {"enabled": True, "idle_minutes": 10, "check_interval_minutes": 5, "force": True, "hold_on_rollback": True}
OPENCODE_COMMANDS = {"opencode", "opencode2", "podman"}


def _settings_path() -> Path:
    return data_dir() / "updates" / "auto.json"


def get_settings() -> dict:
    values = dict(DEFAULTS)
    try:
        raw = json.loads(_settings_path().read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            values.update({key: raw[key] for key in DEFAULTS if key in raw})
            if "force" not in raw:
                # 強制の項目が無い古い保存（確認は 30 分ごとが既定だった）は、新しい既定（5 分ごと）へ移す
                values["check_interval_minutes"] = min(int(values["check_interval_minutes"]), DEFAULTS["check_interval_minutes"])
    except (OSError, ValueError):
        pass
    values["enabled"] = bool(values["enabled"])
    values["force"] = bool(values["force"])
    values["hold_on_rollback"] = bool(values["hold_on_rollback"])
    values["idle_minutes"] = max(1, min(240, int(values["idle_minutes"])))
    values["check_interval_minutes"] = max(5, min(1440, int(values["check_interval_minutes"])))
    return values


def save_settings(patch: dict) -> dict:
    values = get_settings()
    for key in DEFAULTS:
        if key in patch:
            values[key] = patch[key]
    path = _settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(values), encoding="utf-8")
    os.replace(tmp, path)
    return get_settings()


def _hold_path() -> Path:
    return data_dir() / "updates" / "hold.json"


def get_hold() -> dict | None:
    """保留中の Release（戻したときの最新）。無ければ None。"""
    try:
        value = json.loads(_hold_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) and isinstance(value.get("sha"), str) and value["sha"] else None


def set_hold(sha: str, release_tag: str = "") -> None:
    """この Release を自動更新の対象から外す（戻した版を保留にする）。"""
    path = _hold_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"sha": sha, "release_tag": release_tag, "at": int(time.time())}), encoding="utf-8")
    os.replace(tmp, path)


def clear_hold() -> None:
    _hold_path().unlink(missing_ok=True)


GIVE_UP_AFTER = 2     # 同じ Release の自動の更新が、続けてこの回数だけ失敗したら、自動では試さない


def gave_up() -> str:
    """自動で試すのをやめた Release のコミット。無ければ空。

    起動しない版を確認のたび（5 分ごと）に試すと、そのたびに 2 回再起動する。新しい Release が出るか、手動で更新すれば解ける。
    履歴の新しい順に、同じ Release への自動の失敗が続いた数を見る（使用中で見送った回は数えない）。"""
    from app.maintenance import self_update

    target, count = "", 0
    for item in self_update.history():
        if item.get("postponed"):
            continue
        sha = str(item.get("target_sha") or "")
        if item.get("phase") != "failed" or not item.get("automatic") or not sha or (target and sha != target):
            break
        target, count = sha, count + 1
    return target if count >= GIVE_UP_AFTER else ""


def _prompt_path() -> Path:
    return data_dir() / "updates" / "apply-now.json"


def request_prompt_apply(release_tag: str) -> None:
    """利用者が承認した Release は、使われていなければ待たずに適用する（10 分の待ちを飛ばす）。"""
    path = _prompt_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"release_tag": release_tag, "at": time.time()}), encoding="utf-8")


def _prompt_requested(release_tag: str) -> bool:
    try:
        value = json.loads(_prompt_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return value.get("release_tag") == release_tag and time.time() - float(value.get("at") or 0) < 86400


# 安全網: 実際の相手（OpenCode serve）に問い、止まっていると確かめられた chat.completion だけを閉じる。
# serve が「動いていない」と答え、10 分以上イベントが無い Job だけを閉じる。serve が動いていると答える回は、どれだけ無音でも閉じない。
# 利用者の許可・質問の答えを待っている回、状態が分からない回、プローブの無い Job は対象にしない（迷えば待つ）
STALLED_IDLE_SECONDS = 600.0
STALLED_ACTIVE_SECONDS = 3600.0   # 診断が「要対応」に出す無音の長さ（閉じる条件ではない）


def _span(seconds: float) -> str:
    minutes = max(0, int(seconds // 60))
    return f"{minutes // 60} 時間 {minutes % 60} 分" if minutes >= 60 else f"{minutes} 分"


def job_reasons(*, titles: bool = True) -> list[str]:
    """動いている・順番待ちの Job があるか（強制の更新でも待つ理由。2026-12-04）。

    強制（force）は「LLM の推論中・OpenCode が開いている」などの使用中を待たない設定だが、Job は別。
    取り込み・取得・生成の Job は再起動で途中が消える（再開できる種類でも、途中の 1 手分は失われる）。
    利用者が手で押した更新ではなく自動で再起動する以上、Job が動いている間は必ず待つ。
    理由には Job の名前・経過・最後の動きからの時間を添える（画面の「待っている理由」で何が止めているか分かるように）。
    メモリの圧迫で始めていない自動の Job は数えない: いつ始まるか分からず、数えると更新も、使っていない機械を眠らせるのも止まり続ける（次の回に作り直される）。
    題名には会話の書き出しや文書の名前が入るので、ほかの機械へ渡すときは titles=False（件数だけ）。
    """
    try:
        from app.jobs import service as jobs

        now = time.time()
        waiting = [job for job in list(jobs._jobs.values()) if job.status in ("queued", "running")
                   and not (job.status == "queued" and job.wait_reason == jobs.MEMORY_WAIT and job.owner_user_id is None)]
        if waiting and not titles:
            return [f"実行中の Job {len(waiting)} 件"]
        if waiting:
            shown = "・".join(
                f"{job.title}（{_span(now - job.created_at)}・最後の動き {_span(now - job.last_activity_at())}前）"
                if job.status == "running" else f"{job.title}（{'メモリの空き待ち' if job.wait_reason == jobs.MEMORY_WAIT else '順番待ち'}）"
                for job in waiting[:3])
            return [f"実行中の Job: {shown}" + (f" ほか {len(waiting) - 3} 件" if len(waiting) > 3 else "")]
    except Exception:  # noqa: BLE001 - 判定できないものは待つ
        return ["Job の状態を確認できない"]
    return []


LENT_MAX_S = 3600.0       # ほかの機械から頼まれた推論を待つ上限。頼みが切れ目なく続いても、更新が止まり続けないように
_lent_since: float | None = None


def lent_reasons(now: float) -> list[str]:
    """ほかの機械から頼まれた推論の途中か（強制の更新でも待つ）。推論のほかに待つ物が無くなってから数えて LENT_MAX_S まで。"""
    global _lent_since
    from app.models_mgmt import gateway

    count = gateway.lending()
    if not count:
        _lent_since = None
        return []
    _lent_since = now if _lent_since is None else _lent_since
    return [f"ほかの機械から頼まれた推論 {count} 件（長くても {_span(LENT_MAX_S)}で更新します）"] if now - _lent_since < LENT_MAX_S else []


def stalled_chat_jobs(now: float | None = None, min_silent: float = STALLED_IDLE_SECONDS) -> list[tuple[str, str, str]]:
    """止まったように見える chat.completion（Job の ID・名前・経過の説明）。診断と画面が使う。
    イベントが min_silent 秒以上無い running の chat.completion（相手の状態は問わない。閉じてよいかは reap_stalled_chat_jobs が決める）。"""
    now = time.time() if now is None else now
    try:
        from app.jobs import service as jobs

        return [(job.id, job.title, _span(now - job.last_activity_at()))
                for job in list(jobs._jobs.values())
                if job.kind == "chat.completion" and job.status == "running"
                and now - job.last_activity_at() >= STALLED_IDLE_SECONDS]
    except Exception:  # noqa: BLE001
        return []


async def reap_stalled_chat_jobs(now: float | None = None) -> list[str]:
    """更新を待たせている、止まった chat.completion を閉じる。閉じた Job の ID を返す。"""
    from app.jobs import service as jobs

    now = time.time() if now is None else now
    closed: list[str] = []
    for job in list(jobs._jobs.values()):
        if job.kind != "chat.completion" or job.status != "running" or job.stall_probe is None:
            continue
        silent = now - job.last_activity_at()
        if silent < STALLED_IDLE_SECONDS:
            continue
        try:
            state = await job.stall_probe()
        except Exception:  # noqa: BLE001 - 確かめられなければ待つ
            continue
        if state != "idle":
            continue                               # active（どれだけ長くても待つ）・waiting_user・unknown は閉じない
        if job.status != "running":
            continue                               # 確かめている間に終わった
        job.log(f"自動更新の安全網: {_span(silent)}動きが無く、OpenCode も動いていないため閉じました")
        if jobs.cancel(job.id):
            closed.append(job.id)
            logger.warning("自動更新を止めていた Job を閉じました: %s（%s・%s動きなし・OpenCode=%s）",
                           job.id, job.title, _span(silent), state)
    return closed


def busy_reasons(*, titles: bool = True, sessions: bool = True) -> list[str]:
    """いま本番が使われている理由。空なら使われていない。titles=False なら Job の題名を入れない。
    sessions=False は、機械を眠らせる前に聞く時（node_status）: 開いているだけの OpenCode は、再起動では消えても、眠っても残る。働いているかは terminals/activity が見る。"""
    reasons: list[str] = []
    try:
        from app.models_mgmt.resource_provider import provider

        llm = provider()
        if llm._active_requests > 0:
            reasons.append("LLM の推論中")
        if llm.lending():
            reasons.append("Add-on へ GPU を貸出中")
    except Exception:  # noqa: BLE001 - 判定できないものは使用中とみなす
        reasons.append("LLM の状態を確認できない")
    reasons.extend(job_reasons(titles=titles))
    try:
        from app.terminals.manager import manager as terminals

        for session in terminals.list_sessions() if sessions else ():
            if str(session.get("program") or "") in OPENCODE_COMMANDS:
                reasons.append("OpenCode のセッションが開いている")
                break
    except Exception:  # noqa: BLE001
        reasons.append("ターミナルの状態を確認できない")
    try:
        from app.resources.broker import broker

        if any(lease.owner.startswith("addon:") for lease in broker.leases.current()):
            reasons.append("Add-on が GPU を使用中")
    except Exception:  # noqa: BLE001
        reasons.append("GPU の状態を確認できない")
    return reasons


async def notify(title: str, message: str, *, kind: str = "update") -> None:
    """有効な通知先すべてへ送る。届かなくても更新は止めない。"""
    try:
        from app.alerts.notify import send_notification
        from app.database import SessionLocal
        from app.models import NotificationChannel
        from app.security.crypto import decrypt_text

        def channels() -> list[tuple[str, str]]:
            with SessionLocal() as db:
                rows = db.query(NotificationChannel).filter(NotificationChannel.enabled.is_(True)).all()
                result = []
                for row in rows:
                    try:
                        result.append((row.channel_type, decrypt_text(row.url_encrypted)))
                    except Exception:  # noqa: BLE001
                        continue
                return result

        for channel_type, url in await asyncio.to_thread(channels):
            await send_notification(channel_type, url, title, message, kind=kind)
    except Exception:  # noqa: BLE001 - 通知の失敗で更新を止めない
        logger.exception("更新の通知を送れませんでした")


async def report_result_once() -> None:
    """直前の自動更新の結果を一度だけ知らせる。"""
    from app.maintenance import self_update

    state = await asyncio.to_thread(self_update._saved_state)
    if not state.get("automatic") or state.get("reported") or state.get("phase") not in ("succeeded", "failed"):
        return
    if state["phase"] == "succeeded":
        await notify("AONEXIS を更新しました",
                     f"{state.get('release_tag') or ''} を自動で適用しました（{str(state.get('new_sha', ''))[:12]}）。")
    else:
        # 途中で止まったときは、どちらの版で動いているか分からない
        after = "" if state.get("interrupted") else "前の版で動いています。"
        if state.get("target_sha") and await asyncio.to_thread(gave_up) == state["target_sha"]:
            after += f"{GIVE_UP_AFTER} 回続けて失敗したため、新しい Release が出るまで自動では更新しません。"
        await notify("AONEXIS の自動更新に失敗しました", f"{state.get('error') or '原因不明'}。{after}")
    state["reported"] = True
    await asyncio.to_thread(self_update._write_state, state)


# 最後に確かめた時刻と結果（画面に出す。設定が「入」でも動いていなければ、時刻が無い・古いことで分かる）
last_check: dict = {}


def _checked(note: str) -> None:
    last_check.update(at=int(time.time()), note=note)


def stopped() -> str:
    """設定が「入」でも、この起動では自動の更新が動かない理由。動くなら空。"""
    from app.config import updates_itself

    if os.environ.get("CONTROL_DECK_NO_MACHINE_TASKS") == "1":
        return "常駐処理を停止した起動のため、自動では更新しません"
    return "" if updates_itself() else "検証用に隔離した起動のため、自動では更新しません"


async def tick(idle_since: float | None, now: float) -> float | None:
    """1 回分の判断。戻り値は「使われていない状態がいつから続いているか」。"""
    from app.maintenance import self_update

    settings = get_settings()
    if not settings["enabled"]:
        return None
    current = await asyncio.to_thread(self_update.status)
    release = str(current.get("release_tag") or "新しい Release")
    if current.get("error") or not current.get("update_available"):
        _checked(str(current.get("error") or "") or "最新です")
        return None
    _checked(f"{release} が出ています")
    if str((current.get("job") or {}).get("phase")) in ("scheduled", "running"):
        return None
    hold = get_hold()
    if hold:
        if settings["hold_on_rollback"] and str(current.get("remote_sha")) == hold["sha"]:
            logger.info("更新 %s は、前の版へ戻したため保留しています（新しい Release が出るか、手動の更新で解けます）",
                        current.get("release_tag"))
            _checked(f"{release} は、前の版へ戻したため保留しています")
            return None
        clear_hold()          # 新しい Release が出た・保留を使わない設定: 保留を解く
    if (await asyncio.to_thread(gave_up) == str(current.get("remote_sha"))
            and not _prompt_requested(str(current.get("release_tag") or ""))):      # 利用者が承認した Release は試す
        logger.info("更新 %s は続けて失敗したため、自動では試しません（新しい Release が出るか、手動の更新で解けます）", current.get("release_tag"))
        return None
    await reap_stalled_chat_jobs()      # 止まった chat.completion だけ閉じる（条件は reap_stalled_chat_jobs）
    if settings["force"]:
        # 強制でも Job が動いている間は待つ（2026-12-04 本の取り込みが更新の再起動で中断された）
        waiting = await asyncio.to_thread(job_reasons) or lent_reasons(now)
        if waiting:
            logger.info("更新 %s を待っています（強制の設定でも Job と、頼まれた推論は待ちます）: %s", current.get("release_tag"), "、".join(waiting))
            _checked(f"{release} を待っています: {'、'.join(waiting)}")
            return None
        target = str(current["remote_sha"])
        _prompt_path().unlink(missing_ok=True)
        await asyncio.to_thread(self_update.start, target, automatic=True, release_tag=str(current.get("release_tag") or ""))
        await notify("AONEXIS を自動更新します",
                     f"{current.get('release_tag')} を適用します（使用中でも更新する設定）。数分で再起動し、異常があれば自動で前の版へ戻します。")
        return None
    reasons = await asyncio.to_thread(busy_reasons)
    if reasons:
        logger.info("更新 %s を待っています: %s", current.get("release_tag"), "、".join(reasons))
        _checked(f"{release} を待っています: {'、'.join(reasons)}")
        return None
    idle_since = idle_since or now
    prompt = _prompt_requested(str(current.get("release_tag") or ""))
    if not prompt and now - idle_since < settings["idle_minutes"] * 60:
        return idle_since
    if prompt:
        _prompt_path().unlink(missing_ok=True)
    target = str(current["remote_sha"])
    await asyncio.to_thread(self_update.start, target, automatic=True, release_tag=str(current.get("release_tag") or ""))
    await notify("AONEXIS を自動更新します",
                 f"{current.get('release_tag')} を適用します。数分で再起動し、異常があれば自動で前の版へ戻します。")
    return None


async def auto_update_loop() -> None:
    if reason := stopped():
        logger.info("%s", reason)
        return
    idle_since: float | None = None
    while True:
        try:
            # 起動した時点では、更新の仕事がまだ応答を確かめている（結果は書かれていない）ので、起動時の 1 回だけでは届かない
            await report_result_once()
        except Exception:  # noqa: BLE001
            logger.exception("更新結果の通知に失敗しました")
        try:
            # 使われていない時間を数えるため、確認は短い間隔で行う。Release の取得は
            # self_update.status が行うので、GitHub への問い合わせは check_interval に合わせる。
            idle_since = await tick(idle_since, time.time())
        except Exception:  # noqa: BLE001 - 判断の失敗で service を止めない
            logger.exception("自動更新の判断に失敗しました")
            _checked("確かめられませんでした（記録に理由があります）")
            idle_since = None
        # 承認された Release が待っていれば 1 分ごとに見る（使われていなくなったらすぐ適用）。
        # 長く眠っている間に承認されても気づけるよう、眠りは 1 分ずつに分ける。
        waiting = idle_since or _prompt_path().exists()
        interval = 60 if waiting else get_settings()["check_interval_minutes"] * 60
        for _ in range(max(1, interval // 60)):
            await asyncio.sleep(60)
            if not waiting and _prompt_path().exists():
                break
