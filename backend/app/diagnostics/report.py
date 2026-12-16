"""診断の一式を 1 つにまとめる。AI に渡す前提で、秘密は伏せる。"""
from __future__ import annotations

import json
import os
import platform
import re
import subprocess
import time
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

from app.diagnostics import journal, recorder, research, selftest, store

_KEYWORD = (r"(?:[\w.-]*(?:token|secret|passw(?:or)?d|passwd|api[_-]?key|apikey|auth|cookie|session|credential|"
            r"private[_-]?key|signature|key)[\w.-]*|sig)")
_SECRETS = [
    # Authorization: Bearer/Basic/Token <値>
    (re.compile(r"(?i)\b(bearer|basic|token)\s+[A-Za-z0-9._~+/=-]{8,}"), r"\1 ***"),
    # 既知の形の鍵（ControlDeck のゲートウェイ cdk-、OpenAI/OpenRouter sk-、GitHub、Slack）
    (re.compile(r"\b(?:cdk|sk|pk|rk|ghp|gho|ghs|ghu|github_pat|xox[abprs])[-_][A-Za-z0-9_-]{8,}"), "***"),
    # Hugging Face のトークンは hf_ + 英数字。Job の種類名（model.hf_download の
    # download は 8 字）まで伏せないよう、下線を許さず十分に長いものだけ拾う。
    (re.compile(r"\bhf_[A-Za-z0-9]{10,}"), "***"),
    # JWT
    (re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{4,}"), "***"),
    # 鍵らしい名前の後の値: key=v / key: v / "key": "v" / 'key': 'v' / ?sig=v
    # （区切りは : か = だけ。空白区切りまで拾うと「SIGTERM received」のような文まで伏せてしまう）
    (re.compile(r"(?i)(?<![A-Za-z])(" + _KEYWORD + r")([\"']?\s*[:=]\s*[\"']?)(?!\*\*\*)[^\s\"',;&}]{4,}"), r"\1\2***"),
    # コマンドの引数: --api-key v / --token v / --password v
    (re.compile(r"(?i)(--[\w-]*(?:token|secret|password|passwd|api-key|apikey|key)\b)(\s+)(?!\*\*\*)[^\s\"']{4,}"), r"\1\2***"),
    # メールアドレス
    (re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"), "<email>"),
]


def redact(text: str) -> str:
    for pattern, replacement in _SECRETS:
        text = pattern.sub(replacement, text)
    return text


def redact_value(value):
    """dict / list をたどって文字列の値ごとに伏せる（JSON 文字列にかけると引用符の escape を壊す）。"""
    if isinstance(value, str):
        return redact(value)
    if isinstance(value, dict):
        return {key: ("***" if isinstance(key, str) and re.fullmatch("(?i)" + _KEYWORD, key)
                      and key not in _SAFE_KEYS and isinstance(item, str) else redact_value(item))
                for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact_value(item) for item in value]
    return value


# 名前に key/session などを含むが、値が秘密でない欄
_SAFE_KEYS = {"kind", "key", "route", "session_key", "monkey"}


def redact_event(event: dict) -> dict:
    return redact_value(event)


def _fmt(ts: float | None) -> str:
    return datetime.fromtimestamp(ts).astimezone().strftime("%m-%d %H:%M:%S%z") if ts else "-"


def _version() -> dict:
    repo = Path(__file__).resolve().parents[3]
    def git(*args: str) -> str:
        try:
            return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True,
                                  timeout=5, check=False).stdout.strip()
        except (OSError, subprocess.TimeoutExpired):
            return ""
    return {"commit": git("rev-parse", "--short", "HEAD"), "describe": git("describe", "--tags", "--always"),
            "branch": git("rev-parse", "--abbrev-ref", "HEAD"), "python": platform.python_version(),
            "kernel": platform.release(), "pid": os.getpid()}


def _failed_jobs(limit: int = 20) -> list[dict]:
    from sqlalchemy import select

    from app.database import SessionLocal
    from app.models import Job as JobRecord

    with SessionLocal() as db:
        rows = db.execute(select(JobRecord).where(JobRecord.status == "failed")
                          .order_by(JobRecord.created_at.desc()).limit(limit)).scalars().all()
        def ts(value):  # DB の時刻はタイムゾーン無しの UTC
            return value.replace(tzinfo=value.tzinfo or timezone.utc).timestamp() if value else None

        return [{"ts": ts(row.created_at), "kind": row.kind,
                 "title": row.title, "error": (row.error or "")[:400]} for row in rows]


def _pct(values: list[float], q: float) -> float:
    ordered = sorted(values)
    return round(ordered[min(len(ordered) - 1, int(len(ordered) * q))], 1) if ordered else 0.0


def _client_timing(events: list[dict]) -> list[dict]:
    """画面ごと・計測点ごとの p50 / p95、遅かった API（画面側から見た時間）。"""
    pages: dict[str, dict] = {}
    for event in events:
        page = pages.setdefault(event.get("page", "?"), {"count": 0, "marks": defaultdict(list), "api": defaultdict(list)})
        page["count"] += 1
        for key, value in (event.get("marks") or {}).items():
            page["marks"][key].append(float(value))
        for row in event.get("api") or []:
            page["api"][row.get("path", "")].append(float(row.get("ms", 0)))
    out = []
    for name, page in pages.items():
        out.append({"page": name, "count": page["count"],
                    "marks": {k: {"p50": _pct(v, 0.5), "p95": _pct(v, 0.95)} for k, v in page["marks"].items()},
                    "slow_api": sorted(({"path": k, "p50": _pct(v, 0.5), "p95": _pct(v, 0.95), "count": len(v)}
                                        for k, v in page["api"].items()), key=lambda r: r["p95"], reverse=True)[:8]})
    return out


def _fan_summary(hours: float) -> dict | None:
    try:
        from app.monitoring import fan_control

        return fan_control.log_summary(min(hours, 48.0)) if fan_control._load().enabled else None
    except Exception:  # noqa: BLE001 - 報告はファンの不調で止めない
        return None


def _console_locks() -> dict:
    """Nexarch のコンソールの鍵: 今の状態（locks.summary）と監査の履歴（外部消失・復旧失敗・上限）。

    保存と監査を読むだけ（重い処理はしない）。ラベル・CLI の名前だけを出す。
    根拠: 2026-11-28 利用者の要望（brief-console-lock.md）。外から消された・復旧できない
    場合に気づけるように。
    """
    from sqlalchemy import select

    from app.database import SessionLocal
    from app.models import AuditLog

    def summary() -> dict:
        try:
            from app.commander import locks

            return locks.summary()
        except Exception:  # noqa: BLE001 - 報告は鍵の不調で止めない
            return {"locked": 0, "vanished": 0, "attempts_10min": 0, "gave_up_10min": 0, "consoles": [],
                    "error": "ロックの診断を読めませんでした", "stopped": True}

    actions = ("commander.console.vanished", "commander.console.restored",
               "commander.console.restore_failed", "commander.console.restore_gave_up")
    events: list[dict] = []
    try:
        with SessionLocal() as db:
            rows = db.execute(select(AuditLog).where(AuditLog.action.in_(actions))
                              .order_by(AuditLog.timestamp.desc()).limit(15)).scalars().all()
        for row in reversed(rows):
            meta = json.loads(row.metadata_json or "{}")
            events.append({"ts": (row.timestamp.replace(tzinfo=timezone.utc)
                                  if row.timestamp.tzinfo is None else row.timestamp).timestamp(),
                           "action": row.action,
                           "name": str(meta.get("label") or f"{meta.get('cli', '?')}/{meta.get('account', '')}"),
                           "session_id": str(meta.get("session_id") or row.resource_id),
                           "detail": str(meta.get("reason") or "")[:120]})
    except Exception:  # noqa: BLE001
        pass
    return {"summary": summary(), "events": events}


def _nexarch_stalls() -> dict:
    """Nexarch の実行が「出力も CPU も動かず固まった」と見て止めた記録（監査 commander.team.stalled）。

    根拠: 2026-11-29 更新で OpenCode がモデルの返事を待ったまま固まり、打ち切りの 2〜6 時間まで止まって見えた。"""
    from sqlalchemy import select

    from app.database import SessionLocal
    from app.models import AuditLog

    events: list[dict] = []
    try:
        with SessionLocal() as db:
            rows = db.execute(select(AuditLog).where(AuditLog.action == "commander.team.stalled")
                              .order_by(AuditLog.timestamp.desc()).limit(15)).scalars().all()
        for row in reversed(rows):
            meta = json.loads(row.metadata_json or "{}")
            events.append({"ts": (row.timestamp.replace(tzinfo=timezone.utc)
                                  if row.timestamp.tzinfo is None else row.timestamp).timestamp(),
                           "team": row.resource_id, "who": str(meta.get("who") or ""),
                           "minutes": meta.get("minutes"), "count": meta.get("count")})
    except Exception:  # noqa: BLE001 - 報告は監査の不調で止めない
        pass
    return {"events": events}


def _strata_starts() -> list[dict]:
    """Strata の起動の段ごとの時間（準備・launch・確認・仕上げ）。長く待った原因の見分け用。

    根拠: 2026-11-29 launch が 37 分かかったが、Strata のログが消えて原因が分からなかった。"""
    try:
        from app.models_mgmt import strata_start_trace

        return strata_start_trace.recent(8)
    except Exception:  # noqa: BLE001
        return []


def _malware_scan() -> dict | None:
    """最後のマルウェア検査と、見つかった物。記録が無い・読めないときは None。"""
    try:
        from app.security import malware_scan

        data = malware_scan.summary(30)
        return data if data["last"] else None
    except Exception:  # noqa: BLE001
        return None


def _load_summary(hours: float) -> dict | None:
    """負荷の記録（長く残す集計）の要約。記録が無い・読めないときは None（報告は止めない）。"""
    try:
        from app.diagnostics import loadstore

        data = loadstore.summary(hours)
        return data if data["minutes"] else None
    except Exception:  # noqa: BLE001
        return None


def _llm_usage(hours: float) -> dict | None:
    """LLM の使われ方（呼び出し元ごと）・鎖の段ごとの時間・アイドル解放の影。記録が無い・読めないときは None。"""
    try:
        from app.models_mgmt import llm_trace

        data = llm_trace.usage_summary(hours)
        return data if data["by_caller"] or data["stages"] or data["idle"]["releases"] else None
    except Exception:  # noqa: BLE001
        return None


def build(hours: float = 24.0, include_tests: bool = False) -> dict:
    since = time.time() - hours * 3600
    events = store.read(since=since, limit=None)
    logs = [e for e in events if e.get("kind") == "log"]
    grouped: dict[str, dict] = {}
    for event in logs:
        key = f"{event.get('level')}|{event.get('logger')}|{re.sub(r'[0-9a-f]{8,}|\\d+', '#', event.get('message', ''))[:160]}"
        row = grouped.setdefault(key, {"level": event.get("level"), "logger": event.get("logger"),
                                       "message": event.get("message", "")[:300], "count": 0,
                                       "first": event["ts"], "last": event["ts"], "traceback": ""})
        row["count"] += 1
        row["first"] = min(row["first"], event["ts"])
        row["last"] = max(row["last"], event["ts"])
        if event.get("traceback") and not row["traceback"]:
            row["traceback"] = event["traceback"]
    stalls = [e for e in events if e.get("kind") == "loop_stall"]
    stall_groups: dict[str, dict] = defaultdict(lambda: {"count": 0, "total_seconds": 0.0, "max_seconds": 0.0})
    for stall in stalls:
        stack = stall.get("stack") or []
        key = next((line for line in reversed(stack) if "/backend/app/" in line), stack[-1] if stack else "(不明)")
        group = stall_groups[key]
        group["count"] += 1
        group["total_seconds"] += stall.get("seconds", 0)
        group["max_seconds"] = max(group["max_seconds"], stall.get("seconds", 0))
        group["stack"] = stack
    slow = Counter(e.get("route") for e in events if e.get("kind") == "slow_request")
    data = {
        "generated_at": time.time(), "hours": hours, "version": _version(),
        "selftest": selftest.latest() or selftest.run(record=False),
        "journal": journal.cached_summary(hours=max(hours, 72.0)),
        "errors": sorted(grouped.values(), key=lambda row: row["count"], reverse=True)[:40],
        "loop_stalls": sorted(({"where": k, **v} for k, v in stall_groups.items()),
                              key=lambda row: row["total_seconds"], reverse=True)[:15],
        "slow_requests": [{"route": route, "count": count} for route, count in slow.most_common(20)],
        "route_stats": recorder.route_stats()[:25],
        "memory_now": recorder.memory_sample(top=10),
        "memory_low": [e for e in events if e.get("kind") == "memory_low"][-10:],
        "failed_jobs": _failed_jobs(),
        "client_timing": _client_timing([e for e in events if e.get("kind") == "client_timing" and e.get("page") != "viewport"]),
        # 画面の寸法は平均に意味が無いので、新しいものをそのまま
        "viewport": [{"ts": e["ts"], "standalone": e.get("standalone"), "path": e.get("connection"), **(e.get("marks") or {})}
                     for e in events if e.get("kind") == "client_timing" and e.get("page") == "viewport"][:8],
        "tests": next((e for e in events if e.get("kind") == "tests"), None),
        "fan": _fan_summary(hours),
        "console_locks": _console_locks(),
        "nexarch_stalls": _nexarch_stalls(),
        "strata_starts": _strata_starts(),
        "malware_scan": _malware_scan(),
        "load": _load_summary(min(hours, 24.0)),
        "llm_usage": _llm_usage(min(hours, 24.0)),
        "deep_research": research.summarize(events),
    }
    if include_tests:
        data["tests"] = selftest.run_tests()
    return redact_value(json.loads(json.dumps(data, ensure_ascii=False, default=str)))


def to_markdown(data: dict) -> str:
    v = data["version"]
    out = [f"# ControlDeck 診断レポート（{_fmt(data['generated_at'])}、直近 {data['hours']:.0f} 時間）", "",
           f"- 版: {v.get('describe')}（{v.get('branch')} {v.get('commit')}）、Python {v.get('python')}、kernel {v.get('kernel')}", ""]
    st = data["selftest"]
    out += [f"## 自己診断: {st['overall']}", ""]
    out += [f"- [{c['status']}] {c['name']}: {c['detail']}" for c in st["checks"]] + [""]
    j = data["journal"]
    out += [f"## 本体の再起動（直近 {j['hours']:.0f} 時間、{len(j['restarts'])} 回）", ""]
    causes = Counter(r["cause"] for r in j["restarts"])
    out += [f"- 内訳: " + "、".join(f"{k} {n}" for k, n in causes.most_common())] if causes else ["- なし"]
    out += [f"- {_fmt(r['ts'])} {r['cause']}：{' / '.join(r.get('details', [])[-2:])}"
            for r in j["restarts"] if r["cause"] not in ("更新", "手動・通常の再起動")][-10:] + [""]
    out += ["## OOM で強制終了されたプロセス", ""]
    out += [f"- {_fmt(o['ts'])} {o['process']}（{o['unit']}）anon {o['anon_rss_gb']} GiB / shmem {o['shmem_rss_gb']} GiB"
            for o in j["oom_kills"]] or ["- なし"]
    out += ["", "## 管理下の常駐の異常終了", ""]
    real = [f for f in j["unit_failures"] if f["kind"] in ("failed", "oom", "watchdog") and not f.get("requested_stop")]
    fails = Counter((f["unit"], f["kind"]) for f in real)
    out += [f"- {unit}: {kind} × {n}" for (unit, kind), n in fails.most_common(15)] or ["- なし"]
    # 止める指示に伴う終了は正常。ただし停止が間に合わず SIGKILL になったもの（読み込み中の停止など）は別に数える
    asked = [f for f in j["unit_failures"] if f["kind"] == "failed" and f.get("requested_stop")]
    if asked:
        killed = Counter(f["unit"] for f in asked if f.get("stop_timeout"))
        out += [f"- （正常）止める指示に伴う終了 {len(asked)} 件は数えていません"
                + (f"。うち停止が間に合わず強制終了: " + "、".join(f"{u} × {n}" for u, n in killed.most_common(5)) if killed else "")]
    fan = data.get("fan")
    if fan is not None:
        out += ["", "## ファン制御（1 分ごとの記録: data/diagnostics/fan-*.csv）", ""]
        out += [f"- 記録 {fan['minutes']} 分・目標超え（+2°C が 1 分以上）{fan['deviations']} 回・計 {fan['deviation_seconds']} 秒"
                f"・緊急の最大回転 {fan['emergency_minutes']} 分・最高 hotspot {fan['peak_c'].get('hot')}°C / VRAM {fan['peak_c'].get('mem')}°C"]
    out += ["", "## event loop の詰まり（画面が遅くなる原因）", ""]
    for s in data["loop_stalls"]:
        out += [f"- {s['where']}: {s['count']} 回、計 {s['total_seconds']:.1f} 秒、最長 {s['max_seconds']:.1f} 秒",
                "  ```", *("  " + line for line in s.get("stack", [])[-8:]), "  ```"]
    if not data["loop_stalls"]:
        out += ["- 記録なし"]
    out += ["", "## 遅い API（p95 の大きい順）", ""]
    out += [f"- {r['route']}: p50 {r['p50']}s / p95 {r['p95']}s / max {r['max']}s（{r['count']} 回）"
            for r in data["route_stats"][:15]] or ["- 記録なし"]
    out += ["", "## 警告・エラー（まとめ）", ""]
    for e in data["errors"][:25]:
        out.append(f"- [{e['level']}] {e['logger']}: {e['message']}（{e['count']} 回、最後 {_fmt(e['last'])}）")
        if e.get("traceback"):
            out += ["  ```", *("  " + line for line in e["traceback"].strip().splitlines()[-12:]), "  ```"]
    if not data["errors"]:
        out += ["- 記録なし"]
    m = data["memory_now"]
    out += ["", f"## メモリ（いま）: 空き {m['available_gb']} GiB / {m['total_gb']} GiB、swap {m['swap_used_gb']} GiB", ""]
    out += [f"- VRAM {g['card']}: {g['used_gb']} / {g['total_gb']} GiB" for g in m["vram"]]
    out += [f"- {p['rss_gb']} GiB {p['name']}（{p['unit'] or '-'}）" for p in m["top"]]
    if data["memory_low"]:
        out += ["", "### 空きが少なかったとき", ""]
        for low in data["memory_low"]:
            top = "、".join(f"{p['name']} {p['rss_gb']}GiB" for p in low.get("top", [])[:4])
            out.append(f"- {_fmt(low['ts'])} 空き {low['available_gb']} GiB: {top}")
    out += ["", "## 画面側の時間（携帯などで測ったもの、ms）", ""]
    for page in data.get("client_timing") or []:
        marks = "、".join(f"{k} p50 {v['p50']} / p95 {v['p95']}" for k, v in page["marks"].items())
        out.append(f"- {page['page']}（{page['count']} 回）: {marks}")
        out += [f"  - {a['path']}: p50 {a['p50']} / p95 {a['p95']}（{a['count']} 回）" for a in page["slow_api"][:5]]
    if not data.get("client_timing"):
        out.append("- 記録なし")
    if data.get("viewport"):
        out += ["", "## 画面の寸法（新しい順、CSS px）", ""]
        for v in data["viewport"]:
            fields = " ".join(f"{k}={v[k]}" for k in v if k not in ("ts",))
            out.append(f"- {_fmt(v['ts'])} {fields}")
    out += ["", "## 失敗したジョブ（新しい順）", ""]
    out += [f"- {_fmt(jb['ts'])} {jb['kind']} {jb['title']}: {jb['error'][:200]}" for jb in data["failed_jobs"]] or ["- なし"]
    cl = data.get("console_locks")
    if cl is not None:
        s = cl["summary"]
        out += ["", "## Nexarch のコンソールのロック（外部消失・復旧・上限）", ""]
        out.append(f"- ロック中 {s['locked']}・消失のまま {s['vanished']}・10 分の復旧試み {s['attempts_10min']} 回"
                   f"・上限で諦め {s['gave_up_10min']} 件")
        if s.get("error"):
            out.append(f"- 異常: {s['error']}")
        for row in s.get("consoles", []):
            out.append(f"- {row['name']}: {row['state']}（復旧 {row['restored_count']} 回・"
                       f"10 分の試み {row['attempts_10min']} 回・セッション {row['session_id']}）")
        out += [f"- {_fmt(e['ts'])} {e['action'].removeprefix('commander.console.')}: {e['name']}"
                + (f"（{e['detail']}）" if e["detail"] else "")
                for e in cl["events"][-10:]] or ["- 出来事なし"]
    ns = data.get("nexarch_stalls")
    if ns and ns["events"]:
        out += ["", "## Nexarch の固まり（出力も CPU も動かず止めた実行）", ""]
        out += [f"- {_fmt(e['ts'])} {e['who']}: {e['minutes']} 分止まって止めた（続けて {e['count']} 回目・チーム {e['team']}）"
                for e in ns["events"][-10:]]
    starts = data.get("strata_starts")
    if starts:
        out += ["", "## Strata の起動の段ごとの時間（新しい 8 件）", ""]
        for r in starts[-8:][::-1]:
            stages = " / ".join(f"{k} {v:.0f}秒" for k, v in (r.get("stages") or {}).items())
            out.append(f"- {_fmt(r['at'])} {r['alias']}: {'成功' if r.get('ok') else '失敗'}・合計 {r.get('total_seconds')} 秒"
                       f"（{stages}）・メモリ空き {r.get('mem_available_gib_start')}→{r.get('mem_available_gib_end')} GiB"
                       + (f"・{r['error'][:80]}" if r.get("error") else ""))
    scan = data.get("malware_scan")
    if scan:
        last = scan["last"]
        out += ["", "## マルウェア検査（取り込んだファイル）", "",
                f"- 最後の検査: {_fmt(last['ts'])} {last['source']}・{last['files']} 件・{last['seconds']} 秒・判定 {last['verdict']}"
                f"（ClamAV: {scan['clamav']}）",
                f"- 30 日以内: 危険 {scan['blocked']} 件・注意 {scan['warned']} 件"]
        out += [f"- {_fmt(f['ts'])} {f['source']} {f['name']} [{f['verdict']}] "
                + "; ".join(x["detail"][:100] for x in f["findings"][:2]) + (f" → 隔離 {f['quarantined_to']}" if f.get("quarantined_to") else "")
                for f in scan["found"][:10]]
    load = data.get("load")
    if load:
        out += ["", f"## 負荷の記録（直近 {load['hours']:.0f} 時間、{load['minutes']} 分、平均 / 95 パーセンタイル（1 分平均の）/ 最大）", ""]
        m = load["metrics"]
        rows = [("CPU 使用率 %", "cpu.percent"), ("コア最大 %", "cpu.core_max"), ("iowait %", "cpu.iowait"),
                ("load 1 分", "cpu.load1"), ("PSI cpu some %", "psi.cpu_some"), ("PSI io some %", "psi.io_some"),
                ("PSI io full %", "psi.io_full"), ("PSI memory some %", "psi.mem_some"),
                ("PSI memory full %", "psi.mem_full"), ("メモリ正味 %", "mem.used_pct"),
                ("available GiB", "mem.available_gb"), ("swap 使用 GiB", "mem.swap_used_gb"),
                ("swap out byte/s", "mem.swap_out_bps"), ("major fault /s", "mem.major_faults_ps"),
                ("GPU 使用率 %", "gpu.util"), ("VRAM %", "gpu.vram_pct"), ("GPU 温度 °C", "gpu.temp_c"),
                ("GPU 電力 W", "gpu.power_w"), ("LLM 生成 tok/s", "app.llm_tps"), ("event loop 遅れ ms", "app.loop_lag_ms")]
        out += [f"- {label}: {m[k]['avg']} / {m[k]['p95']} / {m[k]['max']}" for label, k in rows if k in m]
        disks = sorted({k.split(".")[1] for k in m if k.startswith("disk.nvme") or k.startswith("disk.sd")})
        out += [f"- ディスク {d}: busy {m[f'disk.{d}.busy_pct']['avg']}%（最大 {m[f'disk.{d}.busy_pct']['max']}%）"
                f"・待ち {m.get(f'disk.{d}.await_ms', {}).get('avg', '-')} ms"
                f"・読み {m.get(f'disk.{d}.rd_bps', {}).get('avg', 0) / 2**20:.1f} MiB/s・書き {m.get(f'disk.{d}.wr_bps', {}).get('avg', 0) / 2**20:.1f} MiB/s"
                for d in disks if f"disk.{d}.busy_pct" in m]
        if load["busy_hours"]:
            out += ["- 詰まり（PSI）の多い時間帯: " + "、".join(f"{_fmt(h['ts'])[:11]}時 平均 {h['psi_avg']}% 最大 {h['psi_max']}%" for h in load["busy_hours"])]
        if load["groups"]:
            out += ["", "### 負荷の上位の組（CPU は 1 コア = 100%）", ""]
            out += [f"- {g['group']}: CPU 平均 {g['cpu_avg']}% 最大 {g['cpu_max']}%・RSS {g['rss_gb_avg']} GiB・書き {(g['wr_bps_avg'] or 0) / 2**20:.2f} MiB/s" for g in load["groups"]]
        if load["top_services"]:
            out += ["- サービス上位: " + "、".join(f"{s['service']} {s['cpu_avg']}%" for s in load["top_services"])]
        out += [f"- 計測自体: CPU {m.get('self.cpu_pct', {}).get('avg', '-')}%・書き込み {m.get('self.write_kb', {}).get('avg', '-')} KB/分・記録の大きさ {load['db_mb']} MB"]
    usage = data.get("llm_usage")
    if usage:
        out += ["", f"## LLM の使われ方（呼び出し元ごと・直近 {usage['hours']:.0f} 時間）", ""]
        out += [f"- {r['caller']}（{r['kind']}）: {r['calls']} 回・入力 {r['tok_in']} / 出力 {r['tok_out']} トークン・"
                f"平均 {r['avg_ms']} ms・待ち合計 {r['wait_s']} 秒・載せ替えを伴った {r['swaps']} 回" for r in usage["by_caller"][:20]]
        if usage["stages"]:
            out += ["", "### ゲートウェイの鎖の段ごとの時間（ms。1 分ごとの中央値の中央 / 95 パーセンタイルの最大 / 数）", ""]
            out += [f"- {name}: {v['p50']} / {v['p95']} / {v['n']}" for name, v in sorted(usage["stages"].items())]
            out += [f"- list_instances の全呼び出し: {usage['list_instances_calls']} 回"]
        idle = usage["idle"]
        if idle["releases"] or idle["reread_30m"]:
            out += ["", f"### アイドル解放の影（解放はそのまま。{idle['releases']} 回解放・うち伸ばすべきだった {idle['would_extend']} 回・"
                        f"5 分以内に読み直し {idle['reread_5m']} 回・30 分以内 {idle['reread_30m']} 回）"]
    deep = data.get("deep_research")
    if deep and deep["records"]:
        out += ["", "## Deep Research 追加探索（内容なし）", "",
                f"- 記録 {deep['records']} 件、追加の台帳消費 {deep['additional_calls']}、"
                f"充足率改善 {deep['improved_runs']} 件"]
        for title, field in (("実施結果", "dispositions"), ("検索を試した資料種別", "source_kinds"),
                             ("不足の種類", "gap_kinds")):
            if deep[field]:
                out.append(f"- {title}: " + "、".join(
                    f"{key} {count}" for key, count in sorted(deep[field].items())))
        for row in deep["recent"][:10]:
            out.append(f"- {row['disposition']}: 充足率 {row['before_percent']}% → {row['after_percent'] if row['after_percent'] is not None else '未評価'}"
                       f"、必須不足 {row['required_gaps']}、矛盾 {row['conflicts']}"
                       f"、追加 {row['additional_calls']}")
    if data.get("tests"):
        t = data["tests"]
        out += ["", f"## テスト: {t.get('summary') or t.get('exit_code')}", ""] + [f"- {line}" for line in t.get("failed", [])[:20]]
    return redact("\n".join(out)) + "\n"
