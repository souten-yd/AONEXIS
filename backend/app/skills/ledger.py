"""スキルの台帳の置き場の切り替え（段 3）。設計は docs/design-skill-ledger.md。

今まで ControlDeck は導入・出どころ・検査の要約・許可・自動無効・停止スイッチの記録を `<data>/skills/state.json` に持っていた（registry の `_read_state/_write_state`）。
利用者の決定（2026-12-03）で、**台帳は Noesis の中**（正本は QNAP・写しは PC）へ移す。この文書の部品は、その読み書きの向き先を 1 か所で切り替える。

- **切り替えのフラグ**: `<data>/skills/ledger.json` の `mode`（`local`＝今まで・`noesis`＝Noesis の台帳）。**無ければ local（既定は今のまま）**。移行が済むまでは何も変わらない。
- **local**: 今までの state.json（変更なし）。
- **noesis**: 読むのは Noesis の `GET /skills/ledger/state`（短い間は覚える）。書くのは変えた分だけ `PUT`（読んだ rev との比較・ずれたら読み直して失敗を返す）。
  - Noesis が止まっている間: 読みは最後に読めた写し（`ledger-cache.json`）で続ける（**今入っているスキルは使い続ける**・計画 10 の 7）。書き込みは断る（新しい導入・許可・更新は止まる）。
    ただし**守りを弱める方向には倒さない**: 停止スイッチと「中身が合わない／止められたので無効にする」だけは、手元の `ledger-overlay.json` に先に書いて効かせ、Noesis が戻ったら台帳へ写す。
  - ここに残る物は台帳ではない: 読みの写し（消してよい）と、Noesis へ届くまでの手元の上書きだけ。**独自の台帳として持たない**。
- **置かないもの（手元に残る）**: スキルの本文・隔離の置き場（取り込んだ中身と検査の所見の全文・record.json）・検査の箱・配り・外への通信の許可リストの強制・動いている実行の印（watch）。
- **使った記録**: 渡したとき（`record_use`）と、終わったときの客観の結果（`record_result`）を、板の `skill_use` として送り箱へ入れる（Noesis が止まっていても書ける・同じ uid は 1 件）。noesis のときだけ。
- **移行**（`migrate`→`switch`→`finalize`）: 一度だけ・やり直せる・戻せる。本番では司令塔が行う。`migrate` は dry-run が既定で、写して照合するまで（フラグは変えない）。`switch` が向きを変え、手元の state.json は
  `state.json.migrated` へ**退避**する（消さない）。`switch to=local` は台帳の中身を state.json へ書き戻して戻す。`finalize` で初めて退避の写しを消す（独自の台帳を残さない）。
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

logger = logging.getLogger(__name__)

SECTIONS = ("installed", "custom", "candidates", "deep_ng")
MODES = ("local", "noesis")
READ_TTL = 3.0           # 読みを覚える秒数（1 回の画面の中で何度も読むため）
DOWN_BACKOFF = 30.0      # 届かなかったあと、写しだけで続ける秒数（遅い待ちを繰り返さない）
CALL_TIMEOUT = 8.0
BODY_LIMIT = 24_000
USE_TOOLS = ("skill_use",)

_cache: dict = {"at": 0.0, "state": None, "rev": None, "down_until": 0.0}


class LedgerError(RuntimeError):
    pass


def _root() -> Path:
    from app.skills import registry      # 置き場は registry と同じ 1 か所（symlink の検査も同じ。試験が data_dir を差し替えても揃う）

    return registry.skills_root()


def _file(name: str) -> Path:
    return _root() / name


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _read_json(path: Path) -> dict:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else {}
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return {}


def _write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    # 一時ファイルの名前は書き手ごとに変える（同時に 2 つの要求が同じ .tmp を使い、先に置き換えた側のあとで
    # もう一方の os.replace が FileNotFoundError になっていた。2026-12-20 本番の ledger-cache.json）
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False, indent=1)
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink(missing_ok=True)


# ---- フラグ ----

def mode() -> str:
    value = str(_read_json(_file("ledger.json")).get("mode") or "local")
    return value if value in MODES else "local"


def _set_mode(value: str, by: str, **extra) -> None:
    cur = _read_json(_file("ledger.json"))
    _write_json(_file("ledger.json"), {**cur, **extra, "mode": value, "switched_at": _now(), "by": by})
    _cache.update(at=0.0, state=None, rev=None, down_until=0.0)


def noesis_mode() -> bool:
    return mode() == "noesis"


# ---- 形の変換（registry の state ⇔ Noesis の区画） ----

def to_sections(state: dict) -> dict[str, dict]:
    """registry の state を台帳の区画へ。停止スイッチは 1 件の文書（キー global）にする。"""
    out: dict[str, dict] = {s: {k: _compact(v) for k, v in (state.get(s) or {}).items() if isinstance(v, dict)} for s in SECTIONS}
    ks = state.get("kill_switch")
    out["kill_switch"] = {"global": dict(ks)} if isinstance(ks, dict) and ks else {}
    return out


def from_sections(sections: dict) -> dict:
    state: dict = {s: dict(sections.get(s) or {}) for s in SECTIONS}
    ks = (sections.get("kill_switch") or {}).get("global")
    if isinstance(ks, dict):
        state["kill_switch"] = ks
    return state


def _compact(value: dict) -> dict:
    """台帳へ置くのは記録の要約だけ。長い所見・返事の本文は切る（全文は手元の隔離の置き場）。"""
    if len(json.dumps(value, ensure_ascii=False)) <= BODY_LIMIT:
        return value

    def cut(v, depth=0):
        if isinstance(v, str):
            return v if len(v) <= 400 else v[:400] + "…"
        if isinstance(v, list):
            return [cut(x, depth + 1) for x in v[:30]]
        if isinstance(v, dict):
            return {k: cut(x, depth + 1) for k, x in list(v.items())[:60]} if depth < 6 else {}
        return v
    return cut(value)


def digest_of(sections: dict) -> str:
    keys = (*SECTIONS, "kill_switch")
    return hashlib.sha256(json.dumps({s: sections.get(s) or {} for s in keys}, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


# ---- local の state.json（今まで） ----

def _local_path() -> Path:
    return _file("state.json")


def local_read() -> dict:
    try:
        raw = json.loads(_local_path().read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else {}
    except FileNotFoundError:
        return {}
    except (OSError, json.JSONDecodeError) as exc:
        raise LedgerError("skillの導入記録を読み込めません") from exc


def local_write(state: dict) -> None:
    root = _root()
    root.mkdir(parents=True, exist_ok=True)
    temp = _local_path().with_suffix(".tmp")
    temp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temp, _local_path())


# ---- Noesis ----

def _hub():
    from app.news import hub_link
    return hub_link


def _remote_read() -> dict:
    """台帳を読む（{rev, sections}）。届かなければ LedgerError。"""
    hub = _hub()
    if not hub.ready():
        raise LedgerError("Noesis とつながっていません")
    try:
        return hub.call("GET", "/skills/ledger/state", timeout=CALL_TIMEOUT)
    except hub.HubError as exc:
        raise LedgerError(f"Noesis の台帳を読めません: {exc.message}") from exc


def _remember(remote: dict) -> None:
    _write_json(_file("ledger-cache.json"), {"rev": remote.get("rev"), "sections": remote.get("sections") or {}, "at": _now()})
    _cache.update(at=time.monotonic(), state=remote.get("sections") or {}, rev=remote.get("rev"), down_until=0.0)


def _overlay() -> dict:
    return _read_json(_file("ledger-overlay.json"))


def _apply_overlay(sections: dict) -> dict:
    """Noesis へ届くまでの手元の上書き（停止スイッチ・無効化）を重ねる。守りを弱める向きには働かない。"""
    ov = _overlay()
    if not ov:
        return sections
    out = {k: dict(v) if isinstance(v, dict) else v for k, v in sections.items()}
    if isinstance(ov.get("kill_switch"), dict):
        out["kill_switch"] = {"global": ov["kill_switch"]}
    installed = dict(out.get("installed") or {})
    for sid, why in (ov.get("disabled") or {}).items():
        if sid in installed:
            installed[sid] = {**installed[sid], "enabled": False, "disabled_reason": why.get("reason", ""), "disabled_at": why.get("at", "")}
    out["installed"] = installed
    return out


def _sections_now(fresh: bool = False) -> tuple[dict, int | None]:
    """今の台帳の区画と rev。届かないときは最後の写し（rev は None＝書けない）。"""
    now = time.monotonic()
    if not fresh and _cache["state"] is not None and now - _cache["at"] < READ_TTL:
        return _cache["state"], _cache["rev"]
    if not fresh and now < _cache["down_until"]:
        cached = _read_json(_file("ledger-cache.json"))
        return cached.get("sections") or {}, None
    try:
        remote = _remote_read()
    except LedgerError:
        _cache["down_until"] = now + DOWN_BACKOFF
        cached = _read_json(_file("ledger-cache.json"))
        if not cached:
            raise
        logger.warning("Noesis の台帳に届かないので、最後に読めた写しで続けます（読み取りだけ）")
        return cached.get("sections") or {}, None
    _remember(remote)
    return remote.get("sections") or {}, remote.get("rev")


def read_state() -> dict:
    if not noesis_mode():
        return local_read()
    sections, _ = _sections_now()
    return from_sections(_apply_overlay(sections))


def _diff(old: dict, new: dict) -> dict:
    changes: dict[str, dict] = {}
    for section in (*SECTIONS, "kill_switch"):
        a, b = old.get(section) or {}, new.get(section) or {}
        d = {k: v for k, v in b.items() if a.get(k) != v}
        d.update({k: None for k in a if k not in b})
        if d:
            changes[section] = d
    return changes


def _only_safe_direction(changes: dict, old: dict) -> bool:
    """届かなくても手元で効かせてよい変更か（停止スイッチ・無効にする向きだけ）。"""
    for section, items in changes.items():
        if section == "kill_switch":
            continue
        if section != "installed":
            return False
        for sid, body in items.items():
            prev = (old.get("installed") or {}).get(sid)
            if body is None or prev is None or body.get("enabled") or not prev.get("enabled"):
                return False
    return True


def write_state(state: dict) -> None:
    if not noesis_mode():
        local_write(state)
        return
    new = to_sections(state)
    try:
        remote = _remote_read()
    except LedgerError as exc:
        old, _ = _sections_now()
        changes = _diff(_apply_overlay(old), new)
        if changes and _only_safe_direction(changes, _apply_overlay(old)):
            _save_overlay(changes)
            return
        if not changes:
            return
        raise LedgerError(f"Noesis の台帳に届かないため、変更できません（読むのと、今入っているスキルを使うのは続けられます）: {exc}") from exc
    cur = remote.get("sections") or {}
    changes = _diff(_apply_overlay(cur) if _overlay() else cur, new)
    ov_changes = _diff(cur, _apply_overlay(cur))
    changes = {**ov_changes, **changes} if ov_changes else changes
    if changes:
        try:
            _hub().call("PUT", "/skills/ledger/state", json_body={"base_rev": int(remote.get("rev") or 0), "changes": changes, "by": "controldeck"}, timeout=CALL_TIMEOUT)
        except _hub().HubError as exc:
            _cache.update(at=0.0, state=None)
            if exc.status == 409 and "stale_rev" in exc.message:
                raise LedgerError("台帳が同時に変わりました。もう一度やり直してください") from exc
            if exc.status == 403:
                raise LedgerError("この機械には台帳へ書く権限（skills）がありません。Noesis の管理者が与えます") from exc
            raise LedgerError(f"Noesis の台帳へ書けません: {exc.message}") from exc
    if _file("ledger-overlay.json").exists():
        _file("ledger-overlay.json").unlink()
    _cache.update(at=0.0, state=None, rev=None)


def _save_overlay(changes: dict) -> None:
    ov = _overlay()
    if "kill_switch" in changes:
        ks = (changes["kill_switch"] or {}).get("global")
        if ks is not None:
            ov["kill_switch"] = ks
    for sid, body in (changes.get("installed") or {}).items():
        if body is not None:
            ov.setdefault("disabled", {})[sid] = {"reason": body.get("disabled_reason", ""), "at": body.get("disabled_at", "")}
    _write_json(_file("ledger-overlay.json"), ov)
    logger.error("Noesis の台帳に届かないため、停止・無効化を手元に先に書きました（届いたら台帳へ写します）")


def preflight() -> None:
    """書き換えを始める前に、台帳へ書けるかを確かめる（ファイルを動かしてから失敗しないため）。local なら何もしない。"""
    if not noesis_mode():
        return
    try:
        _remote_read()
    except LedgerError as exc:
        raise LedgerError(f"Noesis の台帳に届かないため、変更できません（読むのと、今入っているスキルを使うのは続けられます）: {exc}") from exc


# ---- 使った記録（板の skill_use） ----

def _enqueue(body: dict, *, agent: str, task_uid: str | None = None) -> None:
    from app.board import guard, outbox

    try:
        guard.check_secret(guard.strings(body))
    except guard.Refused:
        return
    post = {"uid": outbox.new_uid("skill_use"), "kind": "skill_use", "sens": "public", "schema_v": 1, "body": body,
            "author": {"cli": agent[:60], "role": "worker"}, "ts": _now()}
    if task_uid:
        post["task_uid"] = task_uid
    outbox.enqueue(post)


def record_use(agent: str, run: str, deliveries: list, *, context: dict | None = None) -> None:
    """渡したことを台帳の使った記録へ（noesis のときだけ）。失敗しても実行は止めない。"""
    if not deliveries or not noesis_mode():
        return
    try:
        sections, _ = _sections_now()
        installed = sections.get("installed") or {}
        task_uid = str((context or {}).get("task_uid") or "") or None
        for item in deliveries:
            rec = installed.get(item.skill_id) or {}
            _enqueue({"skill": item.skill_id, "version": str(rec.get("version") or "?")[:100], "run": str(run or "")[:64] or uuid.uuid4().hex[:12], "agent": agent[:40],
                      "outcome": "delivered", "tool": str((context or {}).get("tool") or "")[:30], "scripts": bool(item.scripts)}, agent=agent, task_uid=task_uid)
    except Exception:  # noqa: BLE001 - 記録の失敗で実行を止めない
        logger.exception("スキルの使った記録を送り箱へ入れられませんでした")


def record_result(agent: str, run: str, skill_ids: list[str], outcome: str, *, stumble: str = "", task_uid: str | None = None) -> None:
    """終わった実行の客観の結果を残す（outcome: success｜failure｜blocked｜ended）。自己申告でなく、関門・箱の断り・仕事の状態など客観の信号から呼ぶ。"""
    if not skill_ids or not noesis_mode() or outcome not in ("success", "failure", "blocked", "ended"):
        return
    try:
        sections, _ = _sections_now()
        installed = sections.get("installed") or {}
        for sid in skill_ids:
            body = {"skill": sid, "version": str((installed.get(sid) or {}).get("version") or "?")[:100], "run": str(run or "")[:64], "agent": agent[:40], "outcome": outcome}
            if stumble:
                body["stumble"] = stumble[:64]
            _enqueue(body, agent=agent, task_uid=task_uid)
    except Exception:  # noqa: BLE001
        logger.exception("スキルの結果を送り箱へ入れられませんでした")


# ---- 移行（一度だけ・やり直せる・戻せる） ----

def status() -> dict:
    cache = _read_json(_file("ledger-cache.json"))
    flag = _read_json(_file("ledger.json"))
    out = {"mode": mode(), "switched_at": flag.get("switched_at"), "by": flag.get("by"), "local_state": _local_path().exists(), "backup": _file("state.json.migrated").exists(),
           "cache_at": cache.get("at"), "overlay": bool(_overlay())}
    if noesis_mode():
        try:
            remote = _remote_read()
            out.update(reachable=True, rev=remote.get("rev"), migrated=remote.get("migrated"))
        except LedgerError as exc:
            out.update(reachable=False, error=str(exc))
    return out


def migrate(*, apply: bool = False, replace: bool = False, by: str = "") -> dict:
    """今の state.json を Noesis の台帳へ写す。apply=False は計画だけ（何も書かない）。写したあとは台帳から読み直して照合する。フラグは変えない（switch が変える）。"""
    if noesis_mode():
        raise LedgerError("もう noesis に切り替わっています（やり直すなら先に local へ戻してください）")
    src = local_read()
    sections = to_sections(src)
    digest = digest_of(sections)
    plan = {"digest": digest, "counts": {s: len(v) for s, v in sections.items()}, "apply": apply}
    hub = _hub()
    if not hub.ready():
        raise LedgerError("Noesis とつながっていません")
    try:
        remote = hub.call("GET", "/skills/ledger/state", timeout=CALL_TIMEOUT)
    except hub.HubError as exc:
        raise LedgerError(f"Noesis の台帳を読めません: {exc.message}") from exc
    plan["remote_rev"] = remote.get("rev")
    plan["remote_counts"] = {s: len(v) for s, v in (remote.get("sections") or {}).items()}
    plan["remote_same"] = digest_of(remote.get("sections") or {}) == digest
    if not apply:
        return {**plan, "status": "dry-run"}
    try:
        res = hub.call("POST", "/skills/ledger/migrate", json_body={"state": sections, "digest": digest, "by": by or "controldeck", "replace": replace}, timeout=30.0)
    except hub.HubError as exc:
        raise LedgerError(f"移行できませんでした: {exc.message}") from exc
    back = _remote_read()
    if digest_of(back.get("sections") or {}) != digest:
        raise LedgerError("写したあとの照合が合いません。台帳の中身を確かめてください（フラグは変えていません）")
    _remember(back)
    return {**plan, "status": res.get("status"), "verified": True, "rev": back.get("rev")}


def switch(to: str, *, by: str = "") -> dict:
    """向きを変える。noesis へ: 台帳が今の state.json と一致するときだけ（照合）。state.json は退避。local へ: 台帳の中身を state.json へ戻す。"""
    if to not in MODES:
        raise LedgerError("to は local か noesis です")
    if to == mode():
        return status()
    if to == "noesis":
        sections = to_sections(local_read())
        back = _remote_read()
        if digest_of(back.get("sections") or {}) != digest_of(sections):
            raise LedgerError("台帳が今の記録と一致しません。先に migrate（apply）で写してください")
        backup = _file("state.json.migrated")
        if _local_path().exists():
            os.replace(_local_path(), backup)
        _remember(back)
        _set_mode("noesis", by)
    else:
        sections = _sections_now(fresh=True)[0]
        state = from_sections(sections)
        if _local_path().exists():
            os.replace(_local_path(), _file("state.json.before-rollback"))
        local_write(state)
        _set_mode("local", by)
        for name in ("ledger-overlay.json",):
            if _file(name).exists():
                _file(name).unlink()
    return status()


def finalize() -> dict:
    """noesis に切り替えたあと、退避した古い state.json を消す（独自の台帳を残さない）。消すと local への戻しは台帳からの書き戻しだけになる。"""
    if not noesis_mode():
        raise LedgerError("noesis に切り替えてから行います")
    removed = []
    for name in ("state.json.migrated", "state.json.before-rollback"):
        if _file(name).exists():
            _file(name).unlink()
            removed.append(name)
    return {"removed": removed}
