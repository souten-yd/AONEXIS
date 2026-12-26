"""動いている間の守り（設計書 9 章・段 7）。おかしな動きのスキルを見つけて知らせる。

検知は 4 種（どれも**記録 `<data>/skills/watch.json` の 1 行に集める**。同じ種類・同じスキルは 1 行にまとめ、宛先などの細部は中に持つ）:

| 種類 | 何を見つけたか | 結び付け方 |
|---|---|---|
| `egress_denied` | 箱が断った宛先（許可リストの外） | 断った記録（egress/denied.jsonl）と、その実行に渡したスキル。専用の proxy を起こした実行は `run` で正確に、共有の proxy は実行の間の時刻で |
| `gate_denied` | 守る資料の関所（content_guard など）が断った | そのとき動いていた実行（`active.json`）に渡していたスキル。**因果は断定しない**（「この実行で使われていた」とだけ出す） |
| `integrity` | 導入のときとハッシュが合わない（自動で無効にした） | 段 1 の自動無効の記録から |
| `rescan_worse` | 検査の決まりを変えたあとの静的な再検査で、判定が悪くなった | 再検査の結果。不合格になった外のスキルは自動で無効にする |

知らせは診断の「スキル」欄と、ホームの要対応（`notices()`）。既読にでき、既読のあとに新しい宛先が出たとき・1 日たってまた起きたときだけ開き直す。
監査は `skill.block`（見つけたとき）・`skill.kill_switch`（全部止めるスイッチ）。ここは記録して知らせるだけで、実行は止めない（止めるのは無効・スイッチ）。
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import threading
import time
from pathlib import Path

from app.skills import registry, scan

logger = logging.getLogger(__name__)

KINDS = {
    "egress_denied": ("warning", "許可していない宛先へ出ようとした"),
    "gate_denied": ("attention", "守る資料の関所が断った実行で使われていた"),
    "integrity": ("error", "中身が導入したときと変わっていたため無効にした"),
    "rescan_worse": ("warning", "検査の決まりを変えたら判定が悪くなった"),
}
MAX_DETAILS = 12
MAX_SIGNALS = 200
REOPEN_AFTER = 24 * 3600       # 既読のあと、同じものがまた起きたら開き直すまで（秒）
RUN_TTL = 3600                 # 動いている実行の印を残す上限（秒。終わりの印が来ない OpenCode のため）
GATE_WINDOW = 1800             # 守る資料の関所の断りを結ぶ実行の新しさ（秒）
_LOCK = threading.RLock()


def _dir() -> Path:
    root = registry.skills_root()
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    return root


def _read(name: str) -> dict:
    try:
        raw = json.loads((_dir() / name).read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else {}
    except (OSError, ValueError):
        return {}


def _write(name: str, data: dict) -> None:
    path = _dir() / name
    tmp = path.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        json.dump(data, handle, ensure_ascii=False)
    os.replace(tmp, path)


# ---------------------------------------------------------------- 動いている実行（関所の断りを結ぶため）
def begin_run(agent: str, run: str, skill_ids: list[str]) -> None:
    """スキルを渡した実行の印（`record_use` から）。失敗しても実行は止めない。"""
    if not skill_ids:
        return
    try:
        now = time.time()
        with _LOCK:
            data = _read("active.json")
            runs = {k: v for k, v in (data.get("runs") or {}).items() if now - float(v.get("at", 0)) < RUN_TTL}
            key = f"{agent}:{run or hashlib.sha1(str(now).encode()).hexdigest()[:8]}"
            old = runs.get(key) or {}
            runs[key] = {"agent": agent, "run": run, "at": now, "skills": sorted({*(old.get("skills") or []), *skill_ids})}
            _write("active.json", {"runs": runs})
    except Exception:  # noqa: BLE001
        logger.exception("動いている実行の印を書けませんでした")


def end_run(agent: str, run: str) -> None:
    try:
        with _LOCK:
            data = _read("active.json")
            runs = dict(data.get("runs") or {})
            if runs.pop(f"{agent}:{run}", None) is not None:
                _write("active.json", {"runs": runs})
    except Exception:  # noqa: BLE001
        logger.exception("動いている実行の印を消せませんでした")


def active_skills(window: float = GATE_WINDOW) -> list[str]:
    now = time.time()
    found: set[str] = set()
    for value in (_read("active.json").get("runs") or {}).values():
        if now - float(value.get("at", 0)) < window:
            found.update(value.get("skills") or [])
    return sorted(found)


# ---------------------------------------------------------------- 記録（1 行にまとめる）
def _key(kind: str, skill_id: str) -> str:
    return "sk-" + hashlib.sha1(f"{kind}\0{skill_id}".encode()).hexdigest()[:12]


def record_signal(kind: str, skill_id: str, detail: str, *, run: str = "", agent: str = "", at: float | None = None,
                  audit_it: bool = True) -> dict:
    """検知を 1 件足す。同じ（種類・スキル）は 1 行にまとめ、宛先などは `details` に回数つきで持つ。"""
    if kind not in KINDS:
        raise ValueError(f"未知の検知です: {kind}")
    now = at or time.time()
    detail = str(detail)[:160]
    key = _key(kind, skill_id)
    with _LOCK:
        data = _read("watch.json")
        rows = dict(data.get("signals") or {})
        row = dict(rows.get(key) or {"key": key, "kind": kind, "skill_id": skill_id, "count": 0, "first_at": now,
                                      "details": {}, "acked_at": 0, "runs": []})
        details = dict(row.get("details") or {})
        new_detail = detail not in details
        if new_detail and len(details) >= MAX_DETAILS:
            details.pop(next(iter(details)))
        details[detail] = int(details.get(detail, 0)) + 1
        row.update(count=int(row["count"]) + 1, last_at=now, details=details,
                   runs=[*(row.get("runs") or []), run][-5:] if run else row.get("runs") or [])
        acked = float(row.get("acked_at") or 0)
        if acked and (new_detail or now - acked > REOPEN_AFTER):
            row["acked_at"] = 0        # 新しい宛先・1 日たってまた起きた → もう一度知らせる
        rows[key] = row
        if len(rows) > MAX_SIGNALS:
            for stale in sorted(rows, key=lambda k: rows[k].get("last_at", 0))[: len(rows) - MAX_SIGNALS]:
                rows.pop(stale)
        _write("watch.json", {**data, "signals": rows})
    if audit_it:
        _audit("skill.block", skill_id, {"kind": kind, "detail": detail, "run": run, "agent": agent})
    return row


def _audit(action: str, resource_id: str, metadata: dict, *, username: str = "skills", user=None, request=None, db=None) -> None:
    try:
        from app.audit import service as audit
        from app.database import SessionLocal

        if db is not None:
            audit.record(db, action, user=user, resource_type="skill", resource_id=resource_id, request=request, metadata=metadata)
            return
        with SessionLocal() as session:
            audit.record(session, action, username=username, resource_type="skill", resource_id=resource_id, metadata=metadata)
    except Exception:  # noqa: BLE001 - 監査の失敗で実行・検知を止めない
        logger.exception("%s の監査記録に失敗しました", action)


def _without_vendor(row: dict) -> dict | None:
    """前の版が数えた「CLI の作り元の宛先」を外す（全部がそれなら None）。"""
    from app.maintenance import egress_proxy

    if row.get("kind") != "egress_denied":
        return row
    details = {h: n for h, n in (row.get("details") or {}).items() if not egress_proxy.is_vendor_host(h)}
    return {**row, "details": details, "count": sum(details.values())} if details else None


def signals(*, include_acked: bool = True) -> list[dict]:
    """新しい順。導入していない（消した）スキルの検知は出さない。"""
    sync_disabled()
    installed = set((registry._read_state().get("installed") or {}))      # noqa: SLF001
    rows = [r for r in (_read("watch.json").get("signals") or {}).values() if r.get("skill_id") in installed]
    rows = [r for r in map(_without_vendor, rows) if r is not None]
    if not include_acked:
        rows = [r for r in rows if not r.get("acked_at")]
    names = {e.id: e.name for e in registry.all_entries()}
    for row in rows:
        row["skill_name"] = names.get(row["skill_id"], row["skill_id"])
        row["label"] = KINDS[row["kind"]][1]
        row["level"] = KINDS[row["kind"]][0]
    return sorted(rows, key=lambda r: r.get("last_at", 0), reverse=True)


def acknowledge(key: str | None = None) -> int:
    """既読にする（key が None なら全部。ホームで 1 行にまとめた `sg-…` なら、その中身を全部）。数を返す。"""
    now = time.time()
    keys = None if key is None else {key}
    if key and key.startswith("sg-"):
        keys = {r["key"] for same in _groups() if _group_key(same) == key for r in same}
    done = 0
    with _LOCK:
        data = _read("watch.json")
        rows = dict(data.get("signals") or {})
        for k, row in rows.items():
            if (keys is None or k in keys) and not row.get("acked_at"):
                row["acked_at"] = now
                done += 1
        _write("watch.json", {**data, "signals": rows})
    return done


def sync_disabled() -> None:
    """段 1 の自動無効の記録（`disabled_reason`）のうち、まだ検知に載っていないものを載せる（この段より前の記録も拾う）。"""
    state = registry._read_state()                                      # noqa: SLF001
    known = (_read("watch.json").get("signals") or {})
    for skill_id, record in (state.get("installed") or {}).items():
        reason = str(record.get("disabled_reason") or "")
        kind = {"integrity": "integrity", "rescan": "rescan_worse"}.get(reason)
        if kind and _key(kind, skill_id) not in known:
            at = _iso_ts(record.get("disabled_at"))
            record_signal(kind, skill_id, "導入のときのハッシュと合わない" if kind == "integrity" else "検査の決まりを変えたら不合格になった",
                          at=at, audit_it=False)


def _iso_ts(value) -> float | None:
    from datetime import datetime

    try:
        return datetime.fromisoformat(str(value)).timestamp()
    except ValueError:
        return None


# ---------------------------------------------------------------- 検知 (a)(b)
def note_egress_denials(skill_ids: list[str], rows: list[dict], *, run: str, agent: str) -> int:
    """箱が断った宛先と、その実行に渡していたスキルを結ぶ。宛先は host だけ記録する。"""
    from app.maintenance import egress_proxy

    hosts = sorted({host for r in rows if (host := str(r.get("target", "")).rsplit(":", 1)[0] or str(r.get("target", "")))
                    and not egress_proxy.is_vendor_host(host, str(r.get("profile") or agent))})      # CLI が自分の作り元へ出そうとしたものは、スキルのせいにしない（遮断と記録はそのまま）
    for skill_id in skill_ids:
        for host in hosts:
            record_signal("egress_denied", skill_id, host, run=run, agent=agent)
    return len(hosts) * len(skill_ids)


def collect_egress(skill_ids: list[str], *, run: str, profile: str, started: float, agent: str, dedicated: bool) -> int:
    """終わった実行の間に断られた宛先を、渡していたスキルへ結ぶ。専用の proxy を起こした実行は `run` で、共有の proxy は時刻の窓で拾う。"""
    if not skill_ids:
        return 0
    try:
        from app.maintenance import cli_box

        rows = [r for r in cli_box.denied_recent(2000) if float(r.get("ts", 0)) >= started - 1]
        rows = [r for r in rows if (r.get("run") == run if dedicated else (not r.get("run") and r.get("profile") == profile))]
        return note_egress_denials(skill_ids, rows, run=run, agent=agent) if rows else 0
    except Exception:  # noqa: BLE001
        logger.exception("断った宛先とスキルを結べませんでした")
        return 0


def note_gate_denied(gate: str, detail: str = "", *, skills: list[str] | None = None) -> int:
    """守る資料の関所が断った。そのとき動いていた実行に渡していたスキル（または skills）へ印を付ける。"""
    try:
        targets = list(skills) if skills is not None else active_skills()
        for skill_id in targets:
            record_signal("gate_denied", skill_id, f"{gate}{(' ' + detail) if detail else ''}"[:160])
        return len(targets)
    except Exception:  # noqa: BLE001 - 関所の断りを邪魔しない
        logger.exception("関所の断りをスキルへ結べませんでした")
        return 0


def note_integrity(skill_id: str) -> None:
    record_signal("integrity", skill_id, "導入のときのハッシュと合わない")


# ---------------------------------------------------------------- 外への通信の許可（スキルごと）
def clean_hosts(hosts: list[str]) -> list[str]:
    """許可する宛先の検証。名前だけ（ワイルドカード・IP・ポートは不可）。最大 10。"""
    from app.maintenance import egress_proxy

    out: list[str] = []
    for host in hosts:
        host = str(host).strip().lower().rstrip(".")
        if not host:
            continue
        if egress_proxy.parse_target(f"{host}:443") is None or "*" in host:
            raise registry.SkillError(f"許可できない宛先です（名前だけ。ワイルドカード・IP・ポートは不可）: {host[:80]}")
        if host not in out:
            out.append(host)
    if len(out) > 10:
        raise registry.SkillError("許可する宛先は 10 個までです")
    return out


def candidate_hosts(skill_id: str) -> list[str]:
    """検査で見つかった外への宛先（許可の候補）。取り込みの検査結果（capabilities）から。"""
    try:
        entry = registry._entry(skill_id)                                # noqa: SLF001
        record = registry._read_record(registry._quarantine_dir(entry))   # noqa: SLF001
    except Exception:  # noqa: BLE001
        return []
    hosts = (record.get("capabilities") or {}).get("通信先（読めた分）") or []
    from app.maintenance import egress_proxy

    return [h for h in hosts if isinstance(h, str) and egress_proxy.parse_target(f"{h}:443")][:30]


# ---------------------------------------------------------------- (d) 検査の決まりを変えたあとの再検査
def rules_version() -> str:
    """静的な検査・合成の決まりのハッシュ（scan/*.py）。変わったら導入済みを 1 回再検査する。"""
    digest = hashlib.sha256()
    for path in sorted(Path(scan.__file__).parent.glob("*.py")):
        digest.update(path.name.encode())
        digest.update(path.read_bytes())
    return digest.hexdigest()[:12]


_RANK = {"合格": 0, "要確認": 1, "不合格": 2}


def rescan(*, force: bool = False) -> dict:
    """導入済みの外のスキル（同梱・adapter は除く）を静的に検査し直す。判定が悪くなったら知らせ、不合格になったら無効にする。
    決まりが前回と同じで force でなければ何もしない。LLM・箱は使わない（重く、同じ入力なら結果が変わらないため）。"""
    version = rules_version()
    state = registry._read_state()                                      # noqa: SLF001
    last = state.get("rescan") or {}
    if not force and last.get("rules_version") == version:
        return {"ran": False, "rules_version": version, "checked": 0, "worse": []}
    worse: list[dict] = []
    checked = 0
    for entry in registry.all_entries():
        record = (state.get("installed") or {}).get(entry.id) or {}
        version_dir = registry._install_dir(entry.id, str(record.get("version") or "")) if record.get("version") else None  # noqa: SLF001
        if not record or entry.source == "bundled" or entry.adapter or not version_dir or not version_dir.is_dir():
            continue
        try:
            report = scan.scan(version_dir, collection=entry.source in ("git", "folder"), name=entry.id)
        except Exception:  # noqa: BLE001 - 1 つ読めなくても残りを検査する
            logger.exception("再検査できません: %s", entry.id)
            continue
        checked += 1
        before = str((record.get("scan") or {}).get("static_verdict") or (record.get("scan") or {}).get("verdict") or "要確認")
        if _RANK.get(report.verdict, 1) > _RANK.get(before, 1):
            worse.append({"id": entry.id, "before": before, "after": report.verdict})
            record_signal("rescan_worse", entry.id, f"{before} → {report.verdict}")
            if report.verdict == "不合格" and record.get("enabled"):
                registry._auto_disable(entry.id, "rescan")               # noqa: SLF001
    _save_rescan(version, checked, worse)
    return {"ran": True, "rules_version": version, "checked": checked, "worse": worse}


@registry._mutating                                                      # noqa: SLF001
def _save_rescan(version: str, checked: int, worse: list[dict]) -> None:
    state = registry._read_state()                                      # noqa: SLF001
    registry._write_state({**state, "rescan": {"rules_version": version, "at": registry._now(),   # noqa: SLF001
                                                "checked": checked, "worse": [w["id"] for w in worse]}})


def rescan_in_background() -> None:
    """起動のとき、検査の決まりの版が変わっていれば 1 回だけ再検査する（別スレッド。失敗しても起動を止めない）。"""
    def run() -> None:
        try:
            rescan()
        except Exception:  # noqa: BLE001
            logger.exception("検査の決まりの変更後の再検査に失敗しました")

    threading.Thread(target=run, name="skills-rescan", daemon=True).start()


# ---------------------------------------------------------------- 画面へ
def summary() -> dict:
    """診断の「スキル」欄。要対応（未読）・既読の数・全部止めるスイッチ・再検査の記録・スキルごとの状態。"""
    state = registry._read_state()                                      # noqa: SLF001
    rows = signals()
    skills = []
    for entry in registry.all_entries():
        record = (state.get("installed") or {}).get(entry.id)
        if not record:
            continue
        skills.append({"id": entry.id, "name": entry.name, "source": entry.source, "enabled": bool(record.get("enabled")),
                       "integrity": registry.integrity(entry.id), "disabled_reason": str(record.get("disabled_reason") or ""),
                       "egress": list((record.get("grants") or {}).get("egress") or [])})
    last = state.get("rescan") or {}
    return {"kill_switch": registry.kill_switch(), "open": [r for r in rows if not r.get("acked_at")],
            "acked": sum(1 for r in rows if r.get("acked_at")), "skills": skills,
            "rules_version": rules_version(), "rescan": last, "rescan_needed": last.get("rules_version") != rules_version()}


STOPPED = {"egress_denied": "外へは出ていません。", "gate_denied": "外へは出ていません。"}


def _group_key(rows: list[dict]) -> str:
    return rows[0]["key"] if len(rows) == 1 else "sg-" + hashlib.sha1("\0".join(sorted(r["key"] for r in rows)).encode()).hexdigest()[:12]


def _groups() -> list[list[dict]]:
    """未読の検知。1 つの実行に渡した全部のスキルへ同じ検知が付くので、中身が同じものをまとめる。"""
    groups: dict[tuple, list[dict]] = {}
    for row in signals(include_acked=False):
        groups.setdefault((row["kind"], tuple(sorted(row["details"])), row["count"] if row["kind"] != "integrity" else row["key"]), []).append(row)
    return list(groups.values())


def notices() -> list[dict]:
    """ホームの要対応へ出す行（中身が同じ検知は 1 行）。"""
    out: list[dict] = []
    for same in _groups():
        row = same[0]
        names = "・".join(r["skill_name"] for r in same[:3]) + (f" ほか {len(same) - 3} 本" if len(same) > 3 else "")
        top = sorted(row["details"], key=lambda d: -row["details"][d])
        shown = "・".join(top[:3]) + (f" ほか {len(top) - 3} 件" if len(top) > 3 else "")
        title = {"egress_denied": f"許可していない宛先への通信を止めた（使っていたスキル: {names}）" if len(same) > 1 else f"スキル {names} が許可していない宛先へ出ようとした",
                 "gate_denied": f"守る資料が外の AI へ送られるのを止めた（動いていたスキル: {names}）",
                 "integrity": f"スキル {row['skill_name']} の中身が変わっていたため無効にした",
                 "rescan_worse": f"スキル {row['skill_name']} は検査の決まりを変えると判定が悪くなった"}[row["kind"]]
        out.append({"key": f"skill:{_group_key(same)}:{int(min(r.get('first_at', 0) for r in same))}"[:80], "level": row["level"], "title": title[:100],
                    "message": f"{shown}（{row['count']} 回）。{STOPPED.get(row['kind'], '')}診断の「スキル」で中身を確かめられます。× で既読にします",
                    "to": "/diagnostics#skills", "at": float(row.get("last_at", 0))})
    return out


__all__ = ["begin_run", "end_run", "record_signal", "signals", "acknowledge", "note_gate_denied", "note_integrity",
           "collect_egress", "clean_hosts", "candidate_hosts", "rescan", "rescan_in_background", "summary", "notices", "rules_version"]
