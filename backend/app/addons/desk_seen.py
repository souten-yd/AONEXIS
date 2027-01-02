"""手元の側: ほかの機械の作業の一覧を覚え、相手が休んでも「最後に見た様子」で残す（docs/design-remote-dev.md の 4 節。相手の口は desk.py の /work、行を作るのは home/work.py の brief）。

- 正しい様子を持つのは、いつも実行している機械。ここは写しと、見た時刻だけを持つ。読めたら丸ごと置き換える。
- 読むのは、健康確認（30 秒ごと）で応答した機械だけと、眠らせる直前の 1 回。休んでいる機械には何も送らない（起こさない）。ホームは、覚えた物を見るだけ。
- 入れるのは、種類・プログラムとフォルダーの名前・様子・時刻・枝。画面の文字・打ったコマンド・会話の文は、相手が渡さないし、知らない欄は捨てる。
- 書くのは中身が変わった時で、1 分に 1 回まで。変わらなければ、見た時刻のためだけに 10 分に 1 回。休んだのを見た時は、すぐ 1 回書く。
- 相手が休んでいる間に消えた行は「終わった」として 1 日残す。起きている間に消えた行は、ただ消す（相手が全部を返していない時も）。
- 許可か登録が無くなったら、控えも捨てる。端末の許可だけが無くなったら、端末の行だけを捨てる。1 週間休んだままの機械の様子も捨てる。
"""
from __future__ import annotations

import asyncio
import json
import logging
import math
import re
import threading
import time
from typing import Any
from urllib.parse import quote

from app.addons import remote
from app.config import data_dir
from app.elapsed import since
from app.jsonfile import write_json
from app.models_mgmt import nodes

logger = logging.getLogger("control_deck.desk")

ASK_S = 4.0                             # 1 台を待つ長さ。過ぎたら、次の回に読む
FRESH_S = 180.0                         # 最後に読んでからこの間は「いまの様子」。過ぎたら、いつの様子かを添える
WRITE_S = 60.0                          # 続けて変わっても、書くのはこの間に 1 回
SEEN_S = 600.0                          # 中身が同じでも、見た時刻を残すために書く間
KEEP_S = 7 * 86400.0                    # 休んだままの機械の様子を残す長さ
LATER_S = 600.0                         # 許していない機械・この口の無い版の機械に、次に頼むまで
ROWS_MAX, GONE_MAX, GONE_S = 30, 6, 24 * 3600
REBOOT_S = 300.0                        # 起動の時刻がこれより違えば、再起動した（時刻合わせのずれは数えない）
KINDS = {"terminal", "code", "chat", "command", "tool"}
LIVE = ("running", "waiting", "queued", "idle")
STATUS = {*LIVE, "done", "failed"}
REFUSED = {"lend_not_approved", "lend_not_allowed", "lend_owner_unavailable"}
_ID = re.compile(r"(terminal|project|job):[A-Za-z0-9_-]{1,80}")
_RUN = re.compile(r"([^/\\\x00-\x1f]{1,128})/(\d{1,12})")

_lock = threading.Lock()
_kept: dict[str, dict[str, Any]] | None = None
_dirty, _wrote = False, -math.inf
_skip: dict[str, float] = {}            # 機械 → この時刻までは頼まない


# ---------------------------------------------------------------- 相手の答えを確かめる
def _name(value: Any, limit: int) -> str:
    if not isinstance(value, str):
        raise ValueError("文字ではない")
    text = " ".join("".join(char if char.isprintable() else " " for char in value).split())
    return text if len(text) <= limit else text[:limit] + "…"


def _time(value: Any) -> int | None:
    """相手の時刻。「いま」より先にはしない（時計のずれた機械の行が、いちばん新しい所に居続けないように）。"""
    return None if value is None else min(int(float(value)), int(time.time()))          # 数でない・無限大なら ValueError か OverflowError


def _place(machine: str, ident: str, ref: str) -> str:
    """押すと開く所。相手の言う道は使わず、番号だけを受け取って組む。"""
    on, kind = f"?on={quote(machine, safe='')}", ident.partition(":")[0]
    if kind == "terminal" and re.fullmatch(r"[0-9a-f]{8}", ref):
        return f"/terminal{on}&session={ref}"
    if kind == "project" and (run := _RUN.fullmatch(ref)):
        return f"/project-lab{on}&project={quote(run[1], safe='')}&run={run[2]}"
    if kind == "project" and not ref:                             # 名前を渡せないプロジェクト
        return f"/project-lab{on}"
    if kind == "job" and re.fullmatch(r"[A-Za-z0-9-]{8,64}", ref):
        return f"/assistant{on}&conversation={ref}"
    if kind == "job" and not ref:
        return f"/files{on}"
    raise ValueError("開く所が分からない")


def _row(raw: Any) -> dict[str, Any] | None:
    """知っている形の行だけを、知っている欄だけで。違えば None。"""
    from app.home.work import WORDS

    try:
        ident, ref, branch = raw["id"], raw["ref"], raw.get("branch")
        if not _ID.fullmatch(ident) or raw["kind"] not in KINDS or raw["status"] not in STATUS:
            return None
        _place("x", ident, ref)
        return {"id": ident, "kind": raw["kind"], "title": _name(raw["title"], 120) or WORDS[raw["kind"]], "status": raw["status"], "ref": ref, "limited": raw.get("limited") is True,
                "started_at": _time(raw.get("started_at")), "finished_at": _time(raw.get("finished_at")),
                "branch": {"repo": _name(branch.get("repo") or "", 80), "name": _name(branch["name"], 80)} if isinstance(branch, dict) else None}
    except (KeyError, TypeError, ValueError, OverflowError, AttributeError):
        return None


def _rows(raw: Any) -> list[dict[str, Any]]:
    found = [row for one in (raw if isinstance(raw, list) else [])[:ROWS_MAX] if (row := _row(one))]
    return list({row["id"]: row for row in found}.values())


# ---------------------------------------------------------------- 控え
def _load() -> dict[str, dict[str, Any]]:
    """控え（1 度だけ読む）。_lock の中で呼ぶ。"""
    global _kept
    if _kept is None:
        try:
            raw = json.loads((data_dir() / "desk-seen.json").read_text(encoding="utf-8"))
            _kept = {str(name): {"rows": _rows(one["rows"]), "gone": [{**row, "reboot": bool(was.get("reboot"))} for was in one["gone"] if (row := _row(was))], "boot": int(one["boot"]), "seen_at": int(one["seen_at"]),
                                 "away": bool(one["away"]), "created_at": one["created_at"]} for name, one in raw.items()}
        except FileNotFoundError:
            _kept = {}
        except (OSError, ValueError, TypeError, KeyError, AttributeError, OverflowError, RecursionError):
            logger.warning("ほかの機械の作業の控えを読めません。次に読めた時に作り直します", exc_info=True)
            _kept = {}
    return _kept


def _save(*, now: bool = False) -> None:
    """変わっていれば書く。now でなければ、前に書いてから WRITE_S たつまで待つ。変わっていなくても、起きている機械の行があれば SEEN_S ごとに書く。"""
    global _dirty, _wrote
    with _lock:
        waited = time.monotonic() - _wrote
        seen = waited >= SEEN_S and any(one["rows"] and not one["away"] for one in _load().values())
        if not seen and not _dirty or not now and waited < WRITE_S:
            return
        write_json(data_dir() / "desk-seen.json", _load())
        _dirty, _wrote = False, time.monotonic()


def _put(machine: str, entry: dict[str, Any] | None) -> None:
    global _dirty, _wrote
    with _lock:
        kept = _load()
        before = kept.pop(machine, None)
        if entry is not None:
            kept[machine] = entry
        elif before is not None:
            _wrote = -math.inf                                                  # 捨てる時は、次の書きを待たせない
        bare = [one and {**one, "seen_at": 0} for one in (before, entry)]
        _dirty = _dirty or bare[0] != bare[1]


def _entry(machine: str) -> dict[str, Any] | None:
    with _lock:
        return _load().get(machine)


def _lasting(gone: list[dict[str, Any]], now: float) -> list[dict[str, Any]]:
    return [row for row in gone if since(row["finished_at"], now) < GONE_S][:GONE_MAX]


def _bare(entry: dict[str, Any]) -> dict[str, Any]:
    """端末の行を除いた控え（端末の許可が無い機械）。"""
    return {**entry, **{name: [row for row in entry[name] if not row["id"].startswith("terminal:")] for name in ("rows", "gone")}}


def _shell(node: dict[str, Any]) -> bool:
    return (remote.permission(node).get("allows") or {}).get("shell") is not False


def _learn(node: dict[str, Any], answer: dict[str, Any]) -> None:
    now, before = time.time(), _entry(node["id"])
    rows, boot, here = _rows(answer.get("rows")), int(answer.get("boot") or 0), set()
    shell = answer.get("terminals") is not False and _shell(node)
    if before is not None and not shell:
        before = _bare(before)
    gone: list[dict[str, Any]] = []
    if before is not None:
        gone = before["gone"]
        here = {row["id"] for row in rows}
        if answer.get("cut") is not True and (before["away"] or since(before["seen_at"], now) > FRESH_S):          # 見ていない間があった（全部を返していないなら、無い行が終わったとは言えない）
            reboot = bool(boot and before["boot"]) and abs(boot - before["boot"]) > REBOOT_S
            gone = [{**row, "status": "done", "finished_at": int(now), "reboot": reboot} for row in before["rows"] if row["status"] in LIVE and row["id"] not in here] + gone
        if abs(boot - before["boot"]) <= REBOOT_S:
            boot = before["boot"]                                               # 時刻合わせのずれでは書き直さない
    _put(node["id"], {"rows": rows, "gone": _lasting([row for row in gone if row["id"] not in here], now), "boot": boot, "seen_at": int(now), "away": False, "created_at": node.get("created_at")})


def _permitted(node: dict[str, Any]) -> bool:
    row = remote.permission(node)
    return row.get("state") == "approved" and (row.get("allows") or {}).get("desk") is not False          # まだ聞いていなければ、頼んでみる（許していなければ相手が断る）


async def _read(node: dict[str, Any]) -> None:
    """応答している 1 台を読む。読めなければ、前の様子のまま（古くなれば、いつの様子かが出る）。"""
    machine = node["id"]
    if _skip.get(machine, 0.0) > time.monotonic():
        return
    try:
        async with asyncio.timeout(ASK_S), remote.Link(node) as link:
            answer = await link.call("GET", "/desk/work")
        await asyncio.to_thread(_learn, node, answer)
    except remote.RemoteError as exc:
        if exc.code in REFUSED:
            await asyncio.to_thread(_put, machine, None)
        if exc.code in REFUSED or exc.code == "lend_unsupported":          # この口の無い版（404 を addons/remote が直した物）
            _skip[machine] = time.monotonic() + LATER_S
        logger.debug("作業の一覧を読めません（%s）: %s", machine, exc.code)
    except Exception:  # noqa: BLE001 - 一覧を読めないだけで、健康確認と眠りを止めない
        logger.debug("作業の一覧を読めません（%s）", machine, exc_info=True)


def _up(machine: str) -> bool:
    state = nodes.state(machine)
    return bool(state.healthy or state.busy)


def _sort_out() -> list[dict[str, Any]]:
    """控えを、いまの登録・許可・応答にそろえる。答えは、いま読む機械。"""
    found = {node["id"]: node for node in nodes.list_nodes() if node.get("enabled", True) and not node.get("provider") and _permitted(node)}
    with _lock:
        kept = dict(_load())
    for machine, entry in kept.items():
        if machine not in found or entry["created_at"] != found[machine].get("created_at"):
            _put(machine, None)
            continue
        if entry["away"] and KEEP_S <= since(entry["seen_at"], time.time()) < math.inf:          # inf は、時計が戻っただけかもしれない
            _put(machine, None)
            continue
        if not _shell(found[machine]):
            _put(machine, entry := _bare(entry))
        if not entry["away"] and nodes.state(machine).healthy is False and not _up(machine):
            _put(machine, {**entry, "away": True})
            _save(now=True)
    return [node for machine, node in found.items() if _up(machine)]


async def tick() -> None:
    """健康確認の後の 1 回（models_mgmt/nodes.health_loop）。"""
    if _kept == {} and not nodes.list_nodes():
        return
    try:
        await asyncio.gather(*(_read(node) for node in await asyncio.to_thread(_sort_out)))
        await asyncio.to_thread(_save)
    except Exception:  # noqa: BLE001 - 控えの不調で、健康確認と眠りを止めない
        logger.warning("ほかの機械の作業の控えを直せません", exc_info=True)


async def before_sleep(node: dict[str, Any]) -> None:
    """眠らせる・電源を切る直前に、1 回読んで覚える（読めなくても、止めるのは待たせない）。"""
    try:
        if _up(node["id"]) and await asyncio.to_thread(_permitted, node):
            await _read(node)
            global _dirty
            _dirty = True                                                       # 見た時刻も残す
            await asyncio.to_thread(_save, now=True)
    except Exception:  # noqa: BLE001
        logger.warning("眠らせる前の様子を覚えられません", exc_info=True)


def rows() -> list[dict[str, Any]]:
    """ホームに出す行。seen_at は、いまの様子でない時だけ（最後に見た時刻）。"""
    now, out = time.time(), []
    with _lock:
        kept = dict(_load())
    here = {node["id"]: node.get("created_at") for node in nodes.list_nodes()} if kept else {}
    for machine, entry in kept.items():
        if machine not in here or here[machine] != entry["created_at"]:          # 登録を消した・作り直した（控えは、次の tick が捨てる）
            continue
        old = entry["seen_at"] if entry["away"] or not _up(machine) or since(entry["seen_at"], now) > FRESH_S else None
        for row in entry["rows"]:
            out.append({**row, "id": f"{machine}:{row['id']}", "machine": machine, "to": _place(machine, row["id"], row["ref"]), "seen_at": old if row["status"] in LIVE else None,
                        "progress": {"done": None, "total": None, "text": "上限が戻るのを待っています"} if row["limited"] else None})
        for row in _lasting(entry["gone"], now):
            out.append({**row, "id": f"{machine}:{row['id']}", "machine": machine, "to": f"/files?on={quote(machine, safe='')}", "seen_at": None, "status": "gone",
                        "progress": {"done": None, "total": None, "text": "機械が再起動しました" if row["reboot"] else "終わりを確かめられません"}})
    return out


def reset() -> None:
    """起動した時の状態に戻す（試験用）。"""
    global _kept, _dirty, _wrote
    with _lock:
        _kept, _dirty, _wrote = None, False, -math.inf
    _skip.clear()
