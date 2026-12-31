"""その場で確かめる自己診断。どれも読むだけで、数秒で終わる。"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app.config import data_dir
from app.diagnostics import store
from app.platforms import host


def _check(name: str, fn) -> dict:
    started = time.monotonic()
    try:
        ok, detail = fn()
        status = "ok" if ok is True else "warn" if ok == "warn" else "fail"
    except Exception as exc:  # noqa: BLE001
        status, detail = "fail", f"{type(exc).__name__}: {exc}"[:300]
    return {"name": name, "status": status, "detail": detail, "seconds": round(time.monotonic() - started, 2)}


def _database():
    from sqlalchemy import text

    from app.database import engine

    with engine.connect() as conn:
        result = conn.execute(text("PRAGMA quick_check")).scalar()
    return result == "ok", f"quick_check: {result}"


def _disk():
    usage = shutil.disk_usage(data_dir())
    free = usage.free / usage.total
    detail = f"空き {usage.free / 2**30:.0f} GiB（{free:.0%}）"
    return (True if free >= 0.10 else "warn" if free >= 0.05 else False), detail


def _memory():
    import psutil

    vm = psutil.virtual_memory()
    detail = f"空き {vm.available / 2**30:.1f} GiB / {vm.total / 2**30:.1f} GiB、swap {psutil.swap_memory().used / 2**30:.1f} GiB"
    return (True if vm.available > 8 * 2**30 else "warn" if vm.available > 3 * 2**30 else False), detail


def _event_loop():
    recent = store.read(since=time.time() - 600, kinds={"loop_stall"})
    worst = max((event.get("seconds", 0) for event in recent), default=0)
    if not recent:
        return True, "直近 10 分に詰まりなし"
    return (True if worst < 3 else "warn"), f"直近 10 分に {len(recent)} 回、最長 {worst} 秒"


def _failed_units():
    units = host.failed_services()
    if units is None:
        return "warn", "常駐の状態を読めません"
    return (not units) or "warn", ("失敗した unit なし" if not units else "失敗: " + ", ".join(units[:8]))


HOLD_WARN_DAYS = 3


def _update_hold():
    """前の版へ戻したあと、自動更新が最新の Release を見送り続けていないか（戻した版の保留。気づかないと本番が古い版のまま残る）。"""
    from app.maintenance import auto_update

    hold = auto_update.get_hold()
    if not hold:
        return True, "保留なし"
    days = (time.time() - float(hold.get("at") or 0)) / 86400
    label = f"{hold.get('release_tag') or str(hold['sha'])[:12]} を {days:.1f} 日保留中（戻した版のまま。解くには ops_update か更新の画面から手動で更新）"
    return (days < HOLD_WARN_DAYS) or "warn", label


def _llms():
    from app.models_mgmt import local_llm

    rows = local_llm.list_instances()
    loaded = [row.get("alias") for row in rows if row.get("loaded")]
    return True, f"登録 {len(rows)}、読み込み中 {', '.join(map(str, loaded)) or 'なし'}"


def _home_summary():
    """ホームの要約の区画: 計算が遅い（1 秒超）・使い回しが効いていない（1 分の計算回数が上限超え）。
    ホームを作り直した理由（端末の数だけ重い読み取りが増えていた・イベントループが止まっていた）の再発を見張る。"""
    from app.home import summary

    return summary.diagnose()


def _frontend():
    dist = Path(__file__).resolve().parents[3] / "frontend" / "dist" / "index.html"
    return dist.is_file(), "画面の build あり" if dist.is_file() else f"{dist} がありません"


def _tools():
    missing = [tool for tool in host.needed_tools if not shutil.which(tool)]
    return (not missing) or "warn", "そろっています" if not missing else "見つからない: " + ", ".join(missing)


def _collector():
    from app.maintenance.watchdog import heartbeat_age

    age = heartbeat_age("collector")
    if age is None:
        return "warn", "メトリクス収集の記録なし"
    return age < 120, f"メトリクス収集の最終更新 {age:.0f} 秒前"


# 冷えているのに高回転の分がこれ以上あれば知らせる（1 日に数分の負荷の始まりは数えない）
LOUD_COLD_WARN = 5


def _fan():
    """ファン制御が目標から外れていないか（直近 24 時間の記録）。外れていたら「記録から作り直す」を勧める。"""
    from app.monitoring import fan_control

    if not fan_control._load().enabled:
        return True, "無効（GPU 標準の自動制御）"
    s = fan_control.log_summary(24.0)
    if not s["minutes"]:
        return "warn", "制御中の記録がありません"
    peak = s["peak_c"].get("hot")
    text = (f"直近 {s['minutes']} 分: 目標超え（+{fan_control.fan_log.DEVIATION_C:.0f}°C が 1 分以上）{s['deviations']} 回・"
            f"緊急の最大回転 {s['emergency_minutes']} 分・hotspot 最高 {peak if peak is not None else '—'}°C")
    if s.get("loud_cold_minutes", 0) >= LOUD_COLD_WARN:
        return "warn", (text + f"・冷えているのに回転 {fan_control.fan_log.LOUD_PERCENT:.0f}% 以上 "
                        f"{s['loud_cold_minutes']} 分。先読み（熱モデル）が回しすぎています。"
                        "設定のファン制御で「記録から作り直す」を試してください")
    if s["emergency_minutes"] or s["deviations"] >= DEVIATION_WARN:
        return "warn", text + "。設定のファン制御で「記録から作り直す」を試してください"
    return True, text


def _opencode_box():
    """OpenCode のプロジェクトの箱が、別のプロジェクトを見せていないか（/tmp が専用・CodeDEV を覆う）。
    2026-11-18: 全部の箱が /tmp を共有し、前に開いたプロジェクトのつなぎ口も見えていた（気付かれずに残っていた）。"""
    from app.integrations.opencode import provider
    from app.maintenance import sandbox

    if provider.isolation_mode() != "box":
        return True, "箱を使わない設定（isolation: host）"
    if problem := provider.box_problem():
        return False, problem
    root = provider.codedev_root().resolve()
    probe = root / "selftest-probe"
    argv = sandbox.container_argv(["true"], workdir=probe, writable=[], binds=[(provider.project_tmp_dir(probe), Path("/tmp"))],
                                  hide=provider._sibling_projects(probe))
    shutil.rmtree(provider.project_tmp_dir(probe), ignore_errors=True)
    if not any(a.endswith(":/tmp:rw") for a in argv) or "--tmpfs" not in argv:
        return False, "箱の /tmp か CodeDEV の覆いが付いていません（別のプロジェクトが見えます）"
    tmp_root = data_dir() / "sandboxes" / "project-tmp"
    folders = [p for p in tmp_root.iterdir() if p.is_dir()] if tmp_root.is_dir() else []
    size = sum(f.stat().st_size for d in folders for f in d.rglob("*") if f.is_file())
    text = f"/tmp はプロジェクトごと・他のプロジェクトは見えない。下書きの置き場 {len(folders)} 個・{size / 2**30:.1f} GiB"
    if size > 10 * 2**30:
        return "warn", text + "（大きい。使われていない物は maintenance が 1 時間ごとに片付けます: maintenance/project_tmp.py）"
    return True, text


def _opencode_background():
    """終わった回答に「実行中」のままの裏のエージェントが残っていないか（結果を受け取り損ねた印）。
    2026-11-18: レビューを裏で依頼した後、親のターンの終わりで聞くのをやめ、結果が画面に出なかった。"""
    import json

    from sqlalchemy import select

    from app.database import SessionLocal
    from app.models import ChatMessage

    db = SessionLocal()
    try:
        rows = db.execute(select(ChatMessage).where(ChatMessage.role == "assistant", ChatMessage.status == "completed")
                          .order_by(ChatMessage.created_at.desc()).limit(50)).scalars().all()
        lost = 0
        for row in rows:
            try:
                tools = json.loads(row.meta_json or "{}").get("tools") or []
            except ValueError:
                continue
            lost += sum(1 for t in tools if t.get("name") in ("subagent", "task") and t.get("status") == "running")
    finally:
        db.close()
    if lost:
        return "warn", f"終わった回答に、実行中のままの裏のエージェントが {lost} 件あります（結果を受け取れていない可能性）"
    return True, "裏のエージェントの結果は受け取れています"


def _voice_input():
    """音声入力: 選んだエンジンで動いているか、失敗して控えへ回っていないか、入力フィルターが働いているか。"""
    from app.speech import settings
    from app.workflows import asr

    names = {"haas": "Haas-ja", "whisper": "whisper", "parakeet-en": "Parakeet（英語）", "auto-ja-en": "日英自動"}
    chosen = names[asr.selected_engine()]
    if asr.last_fallback:
        how = "控えのエンジンで動きました" if asr.fallback_worked else "文字にできませんでした"
        return "warn", f"音声認識が失敗し、{how}: {asr.last_fallback}"
    if asr.last_install_error:
        return "warn", f"音声認識・入力フィルターを導入できませんでした: {asr.last_install_error}"
    if not asr.is_ready():
        return True, "音声入力は未導入（初回に導入します）"
    order = asr.engine_order()
    if not order:
        return "warn", f"選んだ {chosen} が未導入で、同じ言語を聞けるエンジンもありません（Models の TTS / ASR から導入）"
    active = names[order[0]]
    if active != chosen:
        return "warn", f"選んだ {chosen} が未導入のため {active} で動いています（Models の TTS / ASR から導入）"
    flt = settings.input_filter()
    if flt["enabled"] and flt["vad"] and not asr.filter_ready():
        return "warn", f"音声入力のエンジン: {active}。入力フィルター（声の判定）が未導入で、雑音も文字にします（次の音声入力で導入）"
    gate = asr.gate_counts
    dropped = gate["no_speech"] + gate["too_quiet"]
    return True, (f"音声入力のエンジン: {active}。入力フィルター: " + ("切" if not flt["enabled"] else
                  f"{flt['preset']}（起動後 {gate['passed']} 区切りを通し、声の無い {gate['no_speech']}・小さすぎる {gate['too_quiet']} を捨てた）"
                  if dropped or gate["passed"] else f"{flt['preset']}"))


def _speech_updates():
    """音声の更新: 直近の自動更新の失敗（元へ戻した）・確認の失敗・新しい版の放置。確認は保存した結果を読むだけ（外へ問い合わせない）。"""
    from app.speech import updates

    state = updates._read(updates._state_path())
    failed = [row for row in state.get("results", []) if row.get("status") == "failed"]
    if failed:
        return "warn", "音声モデルの更新に失敗しました（元の版で動いています）: " + "、".join(f"{r['name']}（{r['message'][:80]}）" for r in failed)
    view = updates.view()
    errors = [row["label"] for row in view["components"] if row["error"]]
    if errors:
        return "warn", f"新しい版の確認に失敗しました: {'、'.join(errors)}"
    rejected = [f"{row['label']}（{(row['evaluation']['reasons'] or ['評価に落ちた'])[0][:80]}）" for row in view["components"]
                if row["available"] and row["evaluation"] and not row["evaluation"]["ok"] and row["evaluation"]["version"] == row["latest"]]
    if rejected:
        return "warn", "新しい版は手元の評価に落ちたので入れていません（元の版で動いています）: " + "、".join(rejected)
    # 別のリポジトリの新しい世代（2026-12-19）: 形式が同じ世代が評価に落ちたまま・旧版の保管が大きいときに知らせる
    failed_gen = [row["label"] for row in view["components"] if (row.get("successor") or {}).get("auto") and row["evaluation"]
                  and not row["evaluation"]["ok"] and row["evaluation"]["version"] == row["successor"]["newest"]["repo"]]
    if failed_gen:
        return "warn", "新しい世代は手元の評価に落ちたので入れていません（元の版で動いています）: " + "、".join(failed_gen)
    kept = sum(v["bytes"] for row in view["components"] for v in row.get("versions", []) if not v["active"])
    if kept > 20 * 1024 ** 3:
        return "warn", f"残してある旧版が {kept // 1024 ** 3} GB あります。要らなければ Models の「この版を消す」で消せます"
    stale = view["checked_at"] and time.time() - view["checked_at"] > 3 * updates.CHECK_MAX_AGE
    news = [row["label"] for row in view["components"] if row["available"]]
    suffix = "（確認が 3 日以上前です）" if stale else ""
    if news:
        return True, f"新しい版があります: {'、'.join(news)}。自動更新は " + ("入" if view["auto"]["enabled"] else "切") + suffix
    return True, "音声モデルは最新です" + suffix if view["checked_at"] else "音声モデルの更新は未確認です"


def _noesis_replica():
    """Noesis の PC の写し: 守る資料の写しが平文で置かれていないか・同期の失敗・遅れ・大きさの上限（既定は切で何もしない）。"""
    from app.knowledge import noesis_replica

    return noesis_replica.diagnose()


def _research_store():
    """調査の保存と紐付け: 調査・主張・根拠のある主張・判定の内訳・未検証の数。判定の無い主張が残っていれば知らせる。"""
    from app.knowledge import research

    return research.diagnose()


def _compare_guard():
    """表の守り: 指した文に無い値・別の対象の値が表に入らないか（偽物の資料と返事で毎回確かめる。外へは出ない）。"""
    from app.workflows import research_compare as rc
    from app.workflows.research_sentences import Shelf

    price = rc.Item("価格", ("価格",), ("円",))
    scope = rc.Scope([rc.Thing("機種 A", ("機種 A",)), rc.Thing("機種 B", ("機種 B",))], [price])
    shelf = Shelf([{"title": "価格の一覧", "url": "https://example.com/", "snippet": "機種 A の標準価格は 198,000円 で、どの店でも同じです。\n機種 B の値段は、まだ発表されていません。発売の日も決まっていません。"}])
    reply = "1.1 | A | 198,000円 | 標準価格 | 製品\n1.1 | A | 99,000円 | 標準価格 | 製品\n1.1 | B | 198,000円 | 標準価格 | 製品\n1.2 | B | 150,000円 | | 製品"
    got = [(v.thing, v.text) for v in rc.read_values(reply, price, rc.Finder(shelf, scope), {(1, 1), (1, 2)})]
    if got != [("機種 A", "198,000円")]:
        return False, "表の値の検査が効いていません（指した文に無い値か、別の対象の値が表に入る）"
    return True, "表の値の検査: 指した文に無い値と、別の対象の値は捨てる"


def _dig_guard():
    """つながりの図の守り: 指した文に無い言葉のつながりが図に入らないか、どの深さと形も時間の上限が 10 分以内か（偽物で毎回確かめる。外へは出ない）。"""
    from app.workflows import research_budget as rb
    from app.workflows import research_concepts as rcon
    from app.workflows.research_sentences import Shelf

    shelf = Shelf([{"title": "劣化の原因", "url": "https://example.com/", "snippet": "水分が入ると、膜の劣化が進む。封止がこれを防ぐ。"}])
    _, edges = rcon.read_edges("主題 | 膜の寿命\n1.1 | 水分 | 起こす | 膜の劣化\n1.1 | 紫外線 | 起こす | 膜の劣化\n1.1 | 水分 | 関係する | 膜の劣化", shelf, [(1, 1)], {})
    if [e.text() for e in edges] != ["水分が膜の劣化を起こす"]:
        return False, "つながりの図の検査が効いていません（指した文に無い言葉か、中身の無い関係が図に入る）"
    for b in rb.TABLE.values():
        if not (0 < b.limit_s <= 600 and b.verify_s + b.shape_s < b.limit_s):
            return False, f"深さ「{b.level}」・形「{b.shape}」の時間の上限が 10 分を超えるか、照合と形の段で使い切ります"
    return True, "つながりの図の検査: 指した文に無い言葉のつながりは捨てる／どの深さと形も 10 分以内で打ち切る"


def _noesis_links():
    """Noesis の複数のつなぎ先（正本・写しの使い分け）: 届かない・写しの遅れ・手元が続けて遅い・書く先が決まらない。1 台なら何も言わない。"""
    from app.news import hub_route

    return hub_route.diagnose()


def _chat_rerank():
    """会話の資料の再ランク: 時間切れで打ち切っていないか（GPU が埋まって reranker が CPU で遅いと起きる）。

    2026-11-20 本番: Radiance が VRAM を使い切っていて reranker が CPU で動き、挨拶 1 つで 22.6 秒待たせていた。"""
    from app.workflows import cpu_reranker, rag

    stats = rag.rerank_stats
    picked = cpu_reranker.choose(fast=True)
    engine = (f"CPU（{cpu_reranker.MODELS[picked]['name']}）" if picked in cpu_reranker.MODELS
              else "並べ替えなし" if picked == "none" else "GPU の reranker（llama.cpp）")
    if cpu_reranker.ready() and cpu_reranker.last_error:
        # 2026-11-20 CPU の reranker を足した。失敗すると並べ替えずに検索の順で入れるので、気づけるようにする
        return "warn", f"CPU の reranker が失敗し、検索の順のまま使いました: {cpu_reranker.last_error}"
    if stats["timeouts"]:
        return "warn", (f"会話の資料の再ランク（{engine}）が {stats['timeouts']} 回、時間切れで打ち切られました"
                        f"（最長 {stats['slowest_seconds']} 秒）。GPU の reranker は、GPU が他のモデルで埋まっていると遅くなります")
    if not stats["calls"]:
        return True, f"会話の資料の再ランク（{engine}）はまだ使われていません"
    return True, f"会話の資料の再ランク（{engine}）: 起動してから {stats['calls']} 回、最長 {stats['slowest_seconds']} 秒"


def _speech_output():
    """音声合成（Supertonic 3）: 合成が失敗していないか、保管庫（上流は開発終了）が欠けていないか。

    保管庫は上流が消えた後の唯一の入手元なので、欠けたら気づけるようにする（2026-11-19）。サイズだけを見る（常駐で軽い）。"""
    from app.speech import supertonic

    if not supertonic.ready():
        archive = supertonic.archive_status()
        if archive["model_files"]:
            return True, f"Supertonic 3 は未導入（保管庫に重み {archive['model_files']}/{archive['model_files_total']}）"
        return True, "音声合成（Supertonic 3）は未導入"
    if supertonic.last_error:
        return "warn", f"Supertonic 3 の合成が失敗しました: {supertonic.last_error}"
    archive = supertonic.archive_status()
    if not archive["complete"]:
        missing = ", ".join(archive["missing"][:5]) or ", ".join(k for k, v in archive["git"].items() if not v)
        return "warn", f"Supertonic 3 の保管庫が欠けています（{missing}）。設定の機能追加から再導入すると取り直します"
    return True, f"音声合成: Supertonic 3（保管庫 {archive['path']} は揃っています）"


def _chat_tool_text():
    """道具の無い回答に、呼び出しの文字（<tool_call>）が出ていないか（実行されたように見えて何も起きない）。"""
    import json

    from sqlalchemy import select

    from app.database import SessionLocal
    from app.models import ChatMessage

    db = SessionLocal()
    try:
        rows = db.execute(select(ChatMessage).where(ChatMessage.role == "assistant", ChatMessage.status == "completed")
                          .order_by(ChatMessage.created_at.desc()).limit(50)).scalars().all()
        count = 0
        for row in rows:
            try:
                mode = json.loads(row.meta_json or "{}").get("mode")
            except ValueError:
                mode = None
            count += int(mode != "code" and "<tool_call>" in (row.content or ""))
    finally:
        db.close()
    if count:
        return "warn", f"直近の回答 {count} 件で、実行されない道具の呼び出しが文字のまま出ています"
    return True, "道具の呼び出しの文字は出ていません"


TODO_HOURS = 72


def _opencode_todos():
    """OpenCode のアクションリストが、作業の進みに合わせて更新されているか。"""
    import json

    from sqlalchemy import select

    from app.database import SessionLocal
    from app.models import ChatMessage

    db = SessionLocal()
    try:
        rows = db.execute(select(ChatMessage).where(ChatMessage.role == "assistant", ChatMessage.status == "completed")
                          .order_by(ChatMessage.created_at.desc()).limit(50)).scalars().all()
    finally:
        db.close()
    stale = 0
    seen: set[tuple] = set()
    horizon = datetime.now(timezone.utc) - timedelta(hours=TODO_HOURS)
    for row in rows:
        # 会話の複製で同じ回答が 2 つの会話に残る（同じ時刻・同じ内容）。1 件と数える。古い回答（3 日より前）は数えない
        # （2026-11-29 本番: 11-26 の同じ回答が 2 件と数えられ、3 日たっても出続けた）
        made = row.created_at.replace(tzinfo=timezone.utc) if row.created_at and row.created_at.tzinfo is None else row.created_at
        if made and made < horizon:
            continue
        key = (row.created_at, len(row.content or ""), len(row.meta_json or ""))
        if key in seen:
            continue
        seen.add(key)
        try:
            meta = json.loads(row.meta_json or "{}")
        except ValueError:
            continue
        todos = meta.get("todos") or []
        updated = max((t.get("updated_at") or 0 for t in todos), default=0)
        if updated and any(t.get("status") in ("pending", "in_progress") for t in todos) \
                and sum((t.get("started_at") or 0) > updated for t in meta.get("tools") or []) >= 20:
            stale += 1
    if stale:
        return "warn", f"直近の回答 {stale} 件で、アクションリストが更新されないまま作業が進みました"
    return True, "アクションリストは作業に合わせて更新されています"


def _chat_queue():
    """送信待ちの要望が、送られるはずなのに残っていないか（回答が正常に終わり、生成中のものも無いのに 2 分以上）。
    2026-11-18 生成中に送った要望をサーバーが貯めて、回答の後に送るようにした。送り損ねると気付けないため。"""
    from datetime import timedelta

    from sqlalchemy import select

    from app.database import SessionLocal
    from app.models import ChatMessage, ChatQueuedRequest, utcnow

    db = SessionLocal()
    try:
        cutoff = utcnow() - timedelta(minutes=2)
        waiting = db.execute(select(ChatQueuedRequest).where(ChatQueuedRequest.status == "queued")).scalars().all()
        stuck: set[str] = set()
        failed = db.query(ChatQueuedRequest).filter(ChatQueuedRequest.status == "failed").count()
        for item in waiting:
            created = item.created_at if item.created_at.tzinfo else item.created_at.replace(tzinfo=cutoff.tzinfo)
            if created > cutoff or item.conversation_id in stuck:
                continue
            last = db.execute(select(ChatMessage).where(
                ChatMessage.conversation_id == item.conversation_id, ChatMessage.role == "assistant",
            ).order_by(ChatMessage.created_at.desc()).limit(1)).scalar_one_or_none()
            if last is not None and last.status == "completed":
                stuck.add(item.conversation_id)
        if stuck:
            return "warn", f"回答が終わったのに送られていない送信待ちが {len(stuck)} 会話にあります（画面の「今すぐ送る」で送れます。続くなら不具合）"
        return True, f"送信待ち {len(waiting)} 件（送り損ねなし）" + (f"・送れなかった {failed} 件" if failed else "")
    finally:
        db.close()


def _maya_vision():
    """動いている Maya が画像を読めるかと、ControlDeck の判定（設定ファイル）が合っているか。
    2026-11-18: DeepSeek の画像を「読めない」と判定し続け、ゲートウェイの画像の解析が断っていた（気付かれずに残った）。"""


    import httpx

    from app.models_mgmt import maya_s

    rows = []
    for instance in maya_s.list_instances():
        if not instance.get("loaded"):
            continue
        try:
            state = httpx.get(f"http://127.0.0.1:{instance['port']}/health", timeout=3, trust_env=False).json()
        except (httpx.HTTPError, ValueError):
            continue
        engine = state.get("images")
        if isinstance(engine, bool) and engine != bool(instance.get("vision")):
            rows.append(f"{instance['alias']}: エンジン {'読める' if engine else '読めない'}・判定 {'読める' if instance.get('vision') else '読めない'}")

    if rows:
        return "warn", "画像の読み取りが食い違っています（起動し直すと揃います。揃わなければ不具合）: " + "、".join(rows)
    return True, "動いている Maya の画像の読み取りと判定は一致"


def _test_leftovers():
    """試験（pytest・duo）が起こして、試験の後も残っているプロセス。作業場（wt-*）の中の 1 時間より古いものだけ数える。
    本番の Noesis-linux は対象外。片付けは設定 → サーバーモードの「片付ける」（利用者の判断）。"""
    from app.server_mode import leftovers

    if not host.has_systemd:
        return True, "この機械では調べません（片付けはサーバーモードの機能で、Linux だけ）"
    s = leftovers.summary()
    if not s["count"]:
        return True, "試験の残りのプロセスなし"
    return "warn", f"試験の残りのプロセスが {s['count']} 個・約 {s['rss_mb']} MB（作業場の 1 時間より古いもの。設定 → サーバーモードで片付けられます）"


def _malware_scan():
    """取り込んだファイルのマルウェア検査: 最後の検査と、30 日以内に見つかった物（読むだけ）。"""
    from app.security import malware_scan

    data = malware_scan.summary(30)
    if data["blocked"]:
        first = data["found"][0]
        return "warn", f"30 日以内に危険と判定して隔離した物 {data['blocked']} 件（{first['name']}）。診断の「マルウェア検査」を見てください"
    last = data["last"]
    if not last:
        return True, f"まだ取り込みの検査の記録なし（ClamAV: {data['clamav']}）"
    return True, f"最後の検査 {time.strftime('%m/%d %H:%M', time.localtime(last['ts']))}・{last['source']}・{last['files']} 件・異常なし（ClamAV: {data['clamav']}）"


SEARCH_HEALTH_MIN = 10      # これ未満の回数では判定しない
SEARCH_HEALTH_WARN = 0.5    # 間に合った割合がこれ未満の段があれば警告


def _search_health():
    """串刺し検索の段（意味の検索・並べ直し・Noesis）が、直近の検索で時間内に間に合っているか（unified_search.health。メモリだけ）。"""
    from app.knowledge import unified_search

    h = unified_search.health()
    names = {"embed": "意味の検索", "rerank": "並べ直し", "noesis": "Noesis"}
    rated = {k: v for k, v in h.items() if isinstance(v, dict) and v["n"] >= SEARCH_HEALTH_MIN}
    if not rated:
        return True, f"判定に足りる検索がまだありません（直近 {h['searches']} 回）"
    text = "・".join(f"{names[k]} {round(v['ok_rate'] * 100)}%" for k, v in rated.items())
    slow = [names[k] for k, v in rated.items() if v["ok_rate"] < SEARCH_HEALTH_WARN]
    if slow:
        return "warn", f"直近の検索で時間内に間に合った割合: {text}。{'・'.join(slow)}が半分以上落ちています（埋め込み・reranker のサーバーの重さ・スレッド数・Noesis の応答を見てください）"
    return True, f"直近の検索で時間内に間に合った割合: {text}"


def _strata_provenance():
    """生成の証明（require_provenance）を取れない Strata の登録モデルが無いか（読むだけ）。
    系列ごとの置き方に依らず、Strata の起動の記録から対象のファイルとエンジンを解決できるかを見る。
    一度も起動していないモデルは「起動後に取れる」ので警告にしない。"""
    from app.models_mgmt import strata_provenance

    rows = strata_provenance.diagnose()
    bad = [f"{alias}（{reason}）" for alias, state, reason in rows if state == "fail"]
    if bad:
        return "warn", "証明を取れないモデル: " + "、".join(bad)
    return True, f"有効な {len(rows)} 件のうち、証明を取れない登録はありません"


def _strata_catalog():
    """Strata 本体の目録の読み取りが失敗したままでないか（読み直さず、直近の結果だけを見る）。
    失敗すると画面は手の表へ戻り、同じ原因（GPU の道具の応答の遅さ）でモデルの起動も時間切れになりうる。"""
    from app.models_mgmt import strata_live

    if problem := strata_live.last_problem():
        return "warn", f"Strata 本体の目録を読めず、AONEXIS の手の表を使っています（{problem}）。GPU の道具（rocminfo・nvidia-smi）の応答と、Strata の導入の状態を見てください"
    return True, "直近の読み取りに失敗はありません"


def _gpu_admission():
    """GPU の受け入れが永久に通らない形（見積りが総量を超える・CPU だけのモデルの予約が GPU を塞ぐ・残った lease）になっていないか。"""
    from app.models_mgmt import resource_provider

    r = resource_provider.admission_report()
    bad = []
    if r["never_fits"]:
        bad.append("下限が GPU の総量を超える: " + "、".join(r["never_fits"]))
    if r["blocked"]:
        bad.append("GPU を使わないモデルの予約で載せられない: " + "、".join(r["blocked"]))
    if r["cpu_reserved"]:
        bad.append("GPU を使わないのに予約がある: " + "、".join(r["cpu_reserved"]))
    if r["stale_lease"]:
        bad.append("載っていないモデルの lease が残っている: " + "、".join(r["stale_lease"]))
    if bad:
        return "warn", "。".join(bad) + "（「モデルの載せ替えに失敗」が続くときの原因。docs/ISSUES.md 2026-12-19）"
    return True, f"登録のモデル {r['checked']} 件の受け入れの下限は、いずれも GPU の総量に収まります"


def _guard_redactions():
    """守る資料の関所が、クラウド行きの要求の一部を伏せて送った件数（起動以降・メモリだけ。本文は持たない）。
    連続一致が短い当たり（一般句の集まり）は断らず伏せる。件数が多いときは索引の公開の差し引きを見直す材料。"""
    from app.models_mgmt import content_guard

    r = content_guard.redaction_summary()
    if not r["requests"]:
        return True, "起動以降、守りで伏せた要求はありません"
    return True, f"守りで {r['spans']} か所（{r['chars']} 字）を伏せました（{r['requests']} 要求・起動以降）"


# 目標超えがこの回数を超えたら警告（全力の始まりの 1 回ずつは起こりうるので、数回までは許す）
DEVIATION_WARN = 3


def _stalled_jobs():
    """止まったように見える Job（1 時間以上イベントが無い OpenCode のチャット）。本番の自動更新を待たせる（2026-12-18）。"""
    from app.maintenance import auto_update

    found = auto_update.stalled_chat_jobs(min_silent=auto_update.STALLED_ACTIVE_SECONDS)
    if not found:
        return True, "止まったように見える Job なし"
    names = "・".join(f"{title}（{span}イベント無し）" for _, title, span in found[:3])
    return "warn", f"要対応: {names}。自動更新は、OpenCode が動いていなければ自動で閉じます（利用者の許可待ちは閉じません）"


def _addon_staged():
    """Add-on が Job の中で預けたデータ（参照音声など）の残り。Job の終わり・30 分で消える。残りは掃除の漏れ（2026-12-19）。"""
    from app.addon_runtime import grants

    stats = grants.staged_stats()
    mib = round(stats["bytes"] / (1024 * 1024), 1)
    if stats["stale"]:
        return "warn", f"期限切れ・Job の終わった預かり物が {stats['stale']} 件残っています（{mib} MiB）。次の掃除で消えます"
    return True, f"Add-on の預かり物 {stats['count']} 件（{mib} MiB）"


def _web_crawls():
    """Web から集める（サイトの巡回）。くり返しが起きていない・サイトに止められたままの物を出す（2026-12-26）。記録を読むだけ（外へは出ない）。"""
    from urllib.parse import urlsplit

    from app.web_collector import crawl, site_policy

    if not site_policy.db_path().exists():
        return True, "集めているサイトはありません"
    h = crawl.CrawlQueue(site_policy.db_path()).health(time.time())
    opened = [r["host"] for r in site_policy.rules() if r["mode"] == "allow"]
    note = f"。断りの既定を外しているサイト {len(opened)}: {'・'.join(opened[:3])}" if opened else ""

    def names(roots: list[str]) -> str:
        return "・".join(urlsplit(r).hostname or r for r in roots[:3])

    if h["overdue"]:
        return "warn", f"時刻を過ぎても始まらない巡回が {len(h['overdue'])} 件（{names(h['overdue'])}）。保守の周期が止まっていないか確かめてください{note}"
    if h["stopped"]:
        return "warn", f"途中で止まったままのくり返しの巡回が {len(h['stopped'])} 件（{names(h['stopped'])}）。Knowledge の「Web から集める」で理由を見られます{note}"
    return True, f"巡回 {h['total']} 件・くり返し {h['repeating']} 件{note}"


def _gh_login():
    """gh がトークンを返さないまま（鍵束がロックされている）になっていないか。直近の結果だけを見て、gh は動かさない。
    2026-12-26、解錠を待つ gh のために、オプション機能の一覧が開くたびに 30 秒返らなかった。"""
    from app.features import private_catalog

    if problem := private_catalog.keyring_problem():
        return "warn", (f"この PC の鍵束（GNOME Keyring など）がロックされていて、gh が GitHub のログインをすぐに返しません。{problem}。"
                        "PC の画面でログインして鍵束を開けると直ります（非公開の Add-on の確認だけに使います）")
    return True, "直近の問い合わせで、返らなかったものはありません"


def _github_rate():
    """GitHub の API の上限（認証なし 1 時間 60 回）。残りが少ない・使い切って古い返事で凌いだ・使い切って失敗した、を出す。記録を読むだけ（外へ問い合わせない）。
    2026-12-19、更新の確認（本体・Add-on・ランタイム・音声）が同じ 60 回を使い切り、一斉に失敗した。"""
    from app.web_collector import github_api

    state = github_api.status()
    problems, notes = [], []
    for mode, row in state["modes"].items():
        label = "トークンあり" if mode == "token" else "認証なし"
        if row["limited"]:
            problems.append(f"{label}の上限に当たりました（{row['reset_at']} に戻ります"
                            + ("。古い返事で凌いでいます" if row["stale_served"] else "。更新の確認は失敗します") + "）")
        elif row["live"] and row["remaining"] is not None and row["remaining"] <= github_api.LOW_REMAINING:
            problems.append(f"{label}の残りが {row['remaining']}/{row['limit']} 回です（{row['reset_at']} に戻ります）")
        elif row["live"]:
            notes.append(f"{label} 残り {row['remaining']}/{row['limit']}")
    if problems:
        hint = "" if state["has_token"] else "。設定の「GitHub のトークン」を入れると 1 時間 5000 回になります"
        return "warn", "GitHub の問い合わせ: " + "、".join(problems) + hint
    return True, "GitHub の問い合わせの上限は余裕があります" + (f"（{'・'.join(notes)}）" if notes else "（まだ記録なし）")


def _inference_nodes():
    """推論ノード（ゲーム用 PC などの代理）の異常: 最近の異常の出来事（再起動のループで前の版へ戻した・更新を戻した・推論の子を諦めた・
    電源の操作を断られた）と、証明書が違う・鍵が違う（2026-12-19 利用者「異常状態を上位サーバーへ通知する」）。記録を読むだけ（代理へ問い合わせない）。"""
    from app.models_mgmt import node_ops, nodes

    rows = [n for n in nodes.list_nodes() if n.get("enabled", True) and not n.get("provider")]
    if not rows:
        return True, "登録した推論ノードなし"
    problems = []
    for n in rows:
        v = nodes.view(n)
        alerts = node_ops.recent_alerts(n["id"])
        if alerts:
            problems.append(f"{v['name']}: {alerts[-1]['text']}（24 時間で {len(alerts)} 件）")
        elif v["last_error"] in ("証明書が違う", "鍵が受け付けられません"):
            problems.append(f"{v['name']}: {v['last_error']}")
    if problems:
        return "warn", "要対応: " + "、".join(problems[:3]) + "。詳細は ./deck.sh node <名前> diag"
    return True, f"推論ノード {len(rows)} 台に異常の記録なし"


def _orphan_generating():
    """Job が無いのに generating のまま残った AI アシスタントの発言（2026-12-20 本番: 画面が生成中のまま・次の送信が断られた）。
    見張り（chat_resume.orphan_watch_loop）が 60 秒おきに締めるので、残っていれば見張りが動いていない。"""
    from app.database import SessionLocal
    from app.workflows import chat_persist

    with SessionLocal() as db:
        ids = chat_persist.orphan_candidates(db)
    if not ids:
        return True, "孤立した生成中の発言なし"
    return "warn", f"Job が無いまま生成中の発言が {len(ids)} 件（見張りが 1〜2 分で締めます）: {', '.join(ids[:3])}"


CHECKS = [("マルウェア検査", _malware_scan), ("データベース", _database), ("ディスク", _disk), ("メモリ", _memory), ("応答（event loop）", _event_loop),
          ("常駐サービス", _failed_units), ("戻した版の保留", _update_hold), ("ローカル LLM", _llms), ("ホームの要約", _home_summary), ("画面の build", _frontend),
          ("必要なコマンド", _tools), ("メトリクス収集", _collector), ("ファン制御", _fan), ("OpenCode の箱", _opencode_box),
          ("Maya の画像の読み取り", _maya_vision),
          ("AI アシスタントの送信待ち", _chat_queue),
          ("道具の呼び出しの文字", _chat_tool_text),
          ("OpenCode のアクションリスト", _opencode_todos),
          ("OpenCode の裏のエージェント", _opencode_background),
          ("孤立した生成中の発言", _orphan_generating),
          ("止まったように見える Job", _stalled_jobs), ("Add-on の預かり物", _addon_staged),
          ("音声入力", _voice_input),
          ("音声合成", _speech_output), ("音声モデルの更新", _speech_updates), ("GitHub の問い合わせの上限", _github_rate), ("GitHub のログイン（gh）", _gh_login),
          ("会話の資料の再ランク", _chat_rerank), ("検索の速さ", _search_health), ("Web から集める", _web_crawls), ("Noesis の PC の写し", _noesis_replica), ("Noesis のつなぎ先", _noesis_links), ("調査の保存と紐付け", _research_store), ("表の値の検査", _compare_guard), ("つながりの図の検査と予算", _dig_guard), ("試験の残りのプロセス", _test_leftovers), ("守りの伏せ", _guard_redactions), ("生成の証明（Strata）", _strata_provenance), ("Strata の目録", _strata_catalog), ("GPU の受け入れ", _gpu_admission), ("推論ノード", _inference_nodes)]


_latest: dict | None = None
_tests_lock = threading.Lock()


def latest(max_age: float = 300.0) -> dict | None:
    """直近の自己診断（5 分以内）。概要を開くたびに走らせない。"""
    if _latest and time.time() - _latest["ts"] < max_age:
        return _latest
    return None


def run(record: bool = True) -> dict:
    global _latest
    results = [_check(name, fn) for name, fn in CHECKS]
    overall = "fail" if any(r["status"] == "fail" for r in results) else \
        "warn" if any(r["status"] == "warn" for r in results) else "ok"
    if record:
        store.record("selftest", overall=overall, failed=[r["name"] for r in results if r["status"] != "ok"])
    _latest = {"ts": time.time(), "overall": overall, "checks": results, "pid": os.getpid()}
    return _latest


_SELECTION = re.compile(r"tests/[A-Za-z0-9_/]+\.py(?:::[A-Za-z0-9_\[\]-]+)*")


def check_selection(selection: str) -> list[str]:
    """テストの指定は tests/ の下のファイル（::テスト名 つき可）だけ。pytest のオプションは通さない
    （--basetemp に本番の data を渡すと pytest がそこを消す）。"""
    parts = selection.split()
    for part in parts:
        if not _SELECTION.fullmatch(part) or ".." in part:
            raise ValueError(f"テストの指定は tests/… の .py（::テスト名 つき可）だけです: {part[:60]}")
    return parts


def tests_running() -> bool:
    return _tests_lock.locked()


def run_tests(selection: str = "", timeout: int = 1200) -> dict:
    """backend のテストを、本番のデータに触らない形で流す（CONTROL_DECK_CONFIG を外す）。"""
    backend = Path(__file__).resolve().parents[2]
    venv_python = backend.parent / ".venv" / "bin" / "python"
    python = str(venv_python if venv_python.exists() else Path(os.sys.executable))
    args = [python, "-m", "pytest", "-q", "-p", "no:cacheprovider", "--maxfail=30", *check_selection(selection)]
    if not _tests_lock.acquire(blocking=False):
        raise RuntimeError("テストはもう実行中です")
    import tempfile

    sandbox = tempfile.mkdtemp(prefix="cd-diag-tests-")
    # 本番と同じ機械で動くので、機械全体に効く処理（ファン制御・常駐の復元・自動更新・モデルの自動起動）を
    # 止める CONTROL_DECK_NO_MACHINE_TASKS を付け、HOME や tmux・systemd の置き場も一時の場所へ向ける。
    env = {key: value for key, value in os.environ.items()
           if key not in ("CONTROL_DECK_CONFIG", "NOTIFY_SOCKET", "WATCHDOG_USEC", "WATCHDOG_PID",
                          "DBUS_SESSION_BUS_ADDRESS", "TMUX", "TMUX_PANE")}
    env.update({"CONTROL_DECK_NO_MACHINE_TASKS": "1", "HOME": sandbox, "TMUX_TMPDIR": sandbox,
                "XDG_RUNTIME_DIR": sandbox, "XDG_CONFIG_HOME": f"{sandbox}/.config",
                "XDG_DATA_HOME": f"{sandbox}/.local/share", "XDG_STATE_HOME": f"{sandbox}/.local/state",
                # 添付の RAM 置き場（/dev/shm）も本番と分ける。無指定だと本プロセス（本番）と
                # 同じ場所をテストの import が掃除しにいく（attachments.py の AttachmentStore.__init__）。
                "CONTROL_DECK_ATTACHMENTS_DIR": f"{sandbox}/attachments"})
    started = time.monotonic()
    try:
        result = subprocess.run(args, cwd=backend, env=env, capture_output=True, text=True, timeout=timeout, check=False)
        output, code = result.stdout + result.stderr, result.returncode
    except subprocess.TimeoutExpired as exc:
        raw = exc.stdout or b""
        output, code = (raw.decode("utf-8", "replace") if isinstance(raw, bytes) else raw), -1
    finally:
        _tests_lock.release()
        import shutil as _shutil
        _shutil.rmtree(sandbox, ignore_errors=True)
    lines = output.strip().splitlines()
    summary = next((line for line in reversed(lines) if " passed" in line or " failed" in line or " error" in line), "")
    failed = [line for line in lines if line.startswith(("FAILED", "ERROR"))][:50]
    report = {"ts": time.time(), "exit_code": code, "summary": summary, "failed": failed,
              "seconds": round(time.monotonic() - started, 1), "tail": "\n".join(lines[-80:])}
    store.record("tests", exit_code=code, summary=summary, failed=failed[:20])
    return report
