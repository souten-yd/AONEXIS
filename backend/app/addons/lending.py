"""Add-on をほかの機械へ貸す側。通信の約束は docs/addon-lending.md。口は lending_router.py。

置き場は data/addon-lending/（0700。中の記録は 0600 の JSON）:
  borrowers.json            借り手。秘密の値はハッシュだけ
  uploads/<借り手>/<id>.*    渡された資料
  runs/<貸し出し>/           run.json（記録）・output.json（答え）・box/（渡す箱: e0.. が書き出し先、assets が asset の写し）

実行は host の Job（addon.lent.<addon>.<contribution>。持ち主は許可した管理者）の中から execution.invoke を呼ぶだけで、
GPU の順番待ち・進み具合・委譲は手元の実行と同じ道を通る。頼まれた中身と答えの本文は、ログと監査に書かない。
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import mimetypes
import os
import re
import secrets
import shutil
import threading
import time
import uuid
from collections.abc import Awaitable, Callable, Iterator
from dataclasses import dataclass
from email.message import Message
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.addon_runtime import grants
from app.addons import execution, registry
from app.addons.execution import AddonExecutionError
from app.addons.schema import CONTRIBUTION_ID_PATTERN, PLUGIN_ID_PATTERN
from app.jobs import service as jobs
from app.jsonfile import write_json
from app.maintenance import shutdown
from app.security import keystore
from app.security.permits import PENDING_SECONDS, Permits, TooMany, digest, manager

logger = logging.getLogger("control_deck.addon_lending")

TERMINAL = ("succeeded", "failed", "canceled")
CHUNK_LIMIT = 4 * 1024 * 1024
AHEAD = 3                            # 資料の送り手が、返事を待たずに送ってよい数
UPLOAD_TOTAL_LIMIT = 8 * 1024 ** 3
UPLOAD_COUNT_LIMIT = 200
UPLOAD_ID = re.compile(r"[0-9a-f]{32}")
ASSET_LIMIT = 2 * 1024 ** 3
FREE_MARGIN = 1024 ** 3               # この機械に残しておく空き
KEEP_SECONDS = 3 * 86400              # 受け取りの知らせが無い物・使われない資料を持つ長さ
AWAITING_SECONDS = 6 * 3600           # 受け取り待ちを「使われている」と数える長さ
MAX_WAIT_SECONDS = 25.0
MAX_ACTIVE_RUNS = 16                  # 借り手ごとの、待ちと実行中の合計
MAX_ASSETS = 5000
SWEEP_SECONDS = 300
_GRANT = re.compile(r"grant:[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
_ASSET = re.compile(r"asset[_:][A-Za-z0-9._:-]{1,128}")
_MEDIA_TYPE = re.compile(r"[a-z0-9][a-z0-9.+-]*/[a-z0-9][a-z0-9.+-]*")

_runs: dict[str, dict[str, Any]] = {}                     # 貸し出しの記録。書くときは必ず run.json へも書く
_runs_root: Path | None = None
_active: dict[str, jobs.Job] = {}                         # 始めた Job。Job の一覧から先に消えても、答えを受け取り終えるまで持つ
_upload_locks: dict[str, threading.Lock] = {}
_upload_hashes: dict[str, tuple[int, Any]] = {}       # 届いた所までの SHA-256（この起動の間だけ。無ければ、終わりに読み直す）
_copies: dict[tuple[str, str], asyncio.Task] = {}         # いま写している asset
PERMITS = ("teams", "work", "desk", "shell", "power")           # Add-on のほかに、別に選んで許すこと（どれも既定は切）。名前は Session の項目にもする
FILES_ONLY = 0                                            # 記録の desk の値。画面の許可はあるが、端末は無い（_kept）
LINK_KEY = ".link"                                        # 6 桁でつないだ相手だけに渡すゲートウェイの鍵の終わり（共通の鍵は「.」を含まないので、取り違えない）
TRIAL_SECONDS = 120                                       # つなぐ相手が確定するまでの、仮の許可の長さ
_revoked: list[tuple[str, Callable[[str], Awaitable[None]]]] = []      # on_revoke で登録した片づけ
_sweepers: list[Callable[[], None]] = []                  # on_sweep で登録した掃除


class LendError(AddonExecutionError):
    def __init__(self, status_code: int, code: str, message: str, **extra: Any) -> None:
        super().__init__(message, code=code, status_code=status_code)
        self.extra = extra

    def public_detail(self) -> dict[str, Any]:
        return {**super().public_detail(), **self.extra}


class RunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    addon: str = Field(pattern=PLUGIN_ID_PATTERN)
    kind: Literal["agent_tools", "workflow_executors", "commands", "context_actions"]
    contribution: str = Field(pattern=CONTRIBUTION_ID_PATTERN)
    payload: dict[str, Any]
    key: str = Field(min_length=1, max_length=200)
    uploads: dict[str, str] = Field(default_factory=dict)
    exports: list[str] = Field(default_factory=list)
    local_only: bool = False


@dataclass(frozen=True)
class Session:
    """許可された借り手と、許可した管理者のいまの権限。"""
    id: str
    name: str
    addons: frozenset[str]
    teams: bool                                           # Nexarch のチームも任せてよいか（docs/remote-teams.md）
    work: bool                                            # コマンドも箱の中で動かしてよいか（docs/distributed-work.md）
    desk: bool                                            # この機械のファイル・プロジェクト・会話をそのまま使わせてよいか（docs/one-desk.md）
    shell: bool                                           # この機械の端末も使わせてよいか。desk がある時だけ
    power: bool                                           # この機械を眠らせる・電源を切ってよいか（docs/connect-machines.md）
    owner_user_id: int
    permissions: set[str]


# ---------------------------------------------------------------- 置き場
def _folder(*parts: str) -> Path:
    path = grants.lending_root().joinpath(*parts)
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    return path


def _run_folder(run_id: str) -> Path:
    return grants.lending_root() / "runs" / run_id


def _sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _need_free(size: int) -> None:
    from app.maintenance.service import disk_state

    if disk_state(grants.lending_root())["level"] == "tight" or shutil.disk_usage(grants.lending_root()).free < size + FREE_MARGIN:
        raise LendError(507, "lender_disk_full", "貸す側の空き容量が足りません")


def _safe_name(name: object) -> str | None:
    """ファイル名としてだけ使える名前。path・制御文字を含む物は None。"""
    if (not isinstance(name, str) or name in {"", ".", ".."} or "/" in name or "\\" in name
            or not name.isprintable() or len(name.encode("utf-8", "surrogatepass")) > 255):
        return None
    return name


def _audit(action: str, *, borrower: str, addon: str = "", result: str = "success", **metadata: Any) -> None:
    """だれに・何を・どうなったか。頼まれた中身と答えの本文は渡さない。"""
    from app.audit import service as audit
    from app.database import SessionLocal

    with SessionLocal() as db:
        audit.record(db, action, username=f"lend:{borrower}", resource_type="addon" if addon else "addon_borrower",
                     resource_id=addon or borrower, result=result, metadata={"borrower_id": borrower, **metadata})


# ---------------------------------------------------------------- 借り手と許可
_permits = Permits(lambda: grants.lending_root() / "borrowers.json")
_LOCK = _permits.lock


def _opened(row: dict[str, Any]) -> dict[str, Any]:
    """記録の行を、使う形にする。desk は画面の許可、shell は端末の許可、carried は「端末を分ける前からの許しで、人がまだ選んでいない」印。

    前の版は、画面の許可（desk: true）に端末を含めていた。その許しは、人が選ぶまで前のまま（端末も使える）にする。"""
    row = {**dict.fromkeys(PERMITS, False), **row}
    desk, chosen = row["desk"], row["shell"] is True
    return {**row, "desk": desk is True or type(desk) is int and desk == FILES_ONLY, "shell": desk is True, "carried": desk is True and not chosen}


def _kept(row: dict[str, Any]) -> dict[str, Any]:
    """使う形の行を、記録の形にする。端末の無い画面の許可は、desk: 0（FILES_ONLY）と書く。

    前の版は 0 を「許していない」と読むので、版を戻しても、端末を許していない相手に端末は開かない（画面の許可も、選び直すまで使えない）。
    別の名前の印にしないのは、前の版で desk を切った後に、その印だけが残って、また許したことになるのを防ぐため。"""
    kept = {key: value for key, value in row.items() if key != "carried"}
    if row["desk"] and not row["shell"]:
        kept["desk"] = FILES_ONLY
    return {**kept, "shell": row["shell"] and not row.get("carried", False)}


def _save_borrowers(rows: list[dict[str, Any]]) -> None:
    _permits.save([_kept(row) for row in rows])


def _borrowers() -> list[dict[str, Any]]:
    return [_opened(row) for row in _permits.rows()]


def _borrower(rows: list[dict[str, Any]], borrower_id: str) -> dict[str, Any]:
    row = next((row for row in rows if row["id"] == borrower_id), None)
    if row is None:
        raise LendError(404, "borrower_not_found", "この頼みは、取り消されたか期限が切れました")
    return row


def ask(name: str, instance_id: str, key: str = "") -> dict[str, Any]:
    """借りたいという頼みを待ちの行にする。秘密の値を返すのはここだけ。"""
    try:
        row, secret = _permits.ask(name, instance_id, key=key, addons=[], **dict.fromkeys(PERMITS, False))
    except TooMany:
        raise LendError(429, "too_many_pending", f"許可を待っている頼みが、もうあります。貸す側の画面で片づけてから、頼み直してください（待たなくなった頼みは {PENDING_SECONDS // 60} 分で消えます）") from None
    _audit("addon.lend.request", borrower=row["id"], name=name)
    from app.alerts.events import notify_event

    notify_event("node_alert", title="ほかの機械から、借りたいという頼みが届きました", body=f"{name}。番号を見くらべて許可してください",
                 url="/settings/nodes", tag="addon-lend-request", permission="settings.manage", cooldown=60)
    return {"borrower_id": row["id"], "secret": secret, "code": row["code"], "state": "pending", "expires_in": PENDING_SECONDS}


def _who(secret: str) -> dict[str, Any]:
    row = _permits.who(secret)
    if row is None:
        raise LendError(403, "lend_not_approved", "この機械への貸し出しは許可されていません")
    return _opened(row)


def me(secret: str) -> dict[str, Any]:
    from app.models_mgmt.node_status import lender_name

    row = _who(secret)
    return {"state": row["state"], "code": row["code"], "addons": row["addons"], **_allowed(row), "lender": lender_name()}


def _allowed(row: dict[str, Any]) -> dict[str, bool]:
    return {name: row[name] for name in PERMITS}


def _owner(row: dict[str, Any]) -> tuple[int, set[str]]:
    """許可した管理者の、いまの権限。無効になった・管理者でなくなったら貸さない。"""
    permissions = manager(row["approved_by"])
    if not permissions:
        raise LendError(403, "lend_owner_unavailable", "許可した管理者が無効になったため、貸し出しを止めています")
    return row["approved_by"], permissions


def _session(row: dict[str, Any]) -> Session:
    if row["state"] != "approved":
        raise LendError(403, "lend_not_approved", "貸す側の画面で、まだ許可されていません")
    owner_user_id, permissions = _owner(row)
    addons = frozenset(row["addons"]) - set(registry.borrowed())        # この機械がほかから借りている物は、又貸ししない
    return Session(id=row["id"], name=row["name"], addons=addons, **_allowed(row), owner_user_id=owner_user_id, permissions=permissions)


async def open_session(secret: str) -> Session:
    row = await asyncio.to_thread(_who, secret)
    await _moved_in(row)
    try:
        return await asyncio.to_thread(_session, row)
    except LendError as exc:
        if exc.code == "lend_owner_unavailable":
            await _halt(row)
        raise


def _need_lent(session: Session, addon: str) -> None:
    if addon not in session.addons:
        raise LendError(403, "addon_not_lent", "この Add-on は貸し出されていません")


def lendable() -> set[str]:
    """貸せる Add-on（この機械に入っている物。ほかから借りている物は、又貸ししない）。"""
    return registry.installed_ids() - set(registry.borrowed())


def _chosen(addons: list[str], permits: dict[str, bool]) -> dict[str, Any]:
    if not addons and not any(permits.values()):
        raise LendError(422, "nothing_to_lend", "貸す物を 1 つ以上選んでください")
    if not set(addons) <= lendable():
        raise LendError(422, "addon_not_found", "貸す Add-on を、入っている物から選んでください")
    return {"addons": list(dict.fromkeys(addons)), **{name: permits.get(name, False) for name in PERMITS}}


async def approve(borrower_id: str, addons: list[str], user_id: int, **permits: bool) -> dict[str, Any]:
    chosen = await asyncio.to_thread(_chosen, addons, permits)

    def save() -> tuple[dict[str, Any], list[dict[str, Any]]]:
        with _LOCK:
            rows = _borrowers()
            row = _borrower(rows, borrower_id)
            if row["state"] != "pending":
                raise LendError(409, "already_approved", "もう許可されています")
            row.update(state="approved", **chosen, carried=False, approved_by=user_id, approved_at=time.time())
            older = _replace(rows, row)
            if kept := next((r["key_hash"] for r in older if r.get("key_hash")), ""):
                row["key_hash"] = kept           # 6 桁でつないだ機械が、許可だけを頼み直した。渡してある鍵はそのまま使える
            _save_borrowers([r for r in rows if r not in older])
        return row, older

    row, older = await asyncio.to_thread(save)
    await _taken_over(older, row["id"])
    return row


async def _taken_over(older: list[dict[str, Any]], borrower_id: str) -> None:
    """同じ機械の前の許しを片づける。触った会話の印は、新しい許しに付け替える。"""
    from app.addons import desk_marks

    for old in older:
        await asyncio.to_thread(desk_marks.moved, old["id"], borrower_id)
        await _forget(old)


def _replace(rows: list[dict[str, Any]], row: dict[str, Any]) -> list[dict[str, Any]]:
    """同じ機械がつなぎ直した。残さない、前の許可の行。"""
    return [r for r in rows if r["instance_id"] == row["instance_id"] and r["id"] != row["id"]]


# ---- 6 桁でつなぐ（link/offer.py）。番号はこちらの画面に出し、相手に入れてもらうので、行は初めから許可済み ----

def link(name: str, instance_id: str, addons: list[str], permits: dict[str, bool], user_id: int) -> tuple[dict[str, Any], str, str]:
    """つなぐ相手を許可する。(行, 秘密の値, この相手だけのゲートウェイの鍵) を返す。相手が確定する（settle）まで、2 分の仮の許可。"""
    key = f"cdk-{secrets.token_urlsafe(32)}{LINK_KEY}"
    chosen = {"addons": [one for one in addons if one in lendable()], **{name: permits.get(name, False) for name in PERMITS}}
    row, secret = _permits.grant(name, instance_id, **_kept(chosen), key_hash=digest(key), approved_by=user_id, approved_at=time.time(),
                                 trial_until=time.time() + TRIAL_SECONDS)
    return _opened(row), secret, key


def proof(secret_hash: str, new_secret: str, side: str) -> str:
    """つなぎ直しで、前の許可を知っている印。相手が名乗る instance_id は、つないだことのある機械ならだれでも言えるので、置き換えはこの印で決める。
    新しい秘密の値と、どちらが作ったかを混ぜるので、受け取っても、ほかの機械や逆の向きでは使えない。前の値もハッシュも渡さない。"""
    return hmac.new(secret_hash.encode(), f"{side}:{new_secret}".encode(), "sha256").hexdigest()


async def settle(secret: str, known: list[str] | None = None) -> tuple[dict[str, Any], list[str]]:
    """つなぐ相手が、これから登録すると言ってきた。仮の許可を本物にする。同じ知らせが 2 度来てもよい。
    known は、相手が持っている前の許可の印。(行, 合った許可を、こちらも知っている印) を返す。
    同じ機械の前の許可は、まだ消さない（この答えが途切れると、相手は前の許可を使い続ける）。消すのは、新しい許可が使われた時（_moved_in）。"""
    def save() -> tuple[dict[str, Any], list[str]]:
        with _LOCK:
            mine, rows = _who(secret), _borrowers()
            row = _borrower(rows, mine["id"])
            others = [old for old in rows if old["id"] != row["id"] and old["state"] == "approved" and not old.get("trial_until")]
            proven = [old for old in others if proof(old["secret_hash"], secret, "borrower") in (known or [])]
            if row["state"] != "approved":
                raise LendError(403, "lend_not_approved", "貸す側の画面で、まだ許可されていません")
            if row.pop("trial_until", None) is not None:
                # 1 度も使われなかった許可（確定の答えが途切れた時の残り）は、だれの役にも立っていないので、名乗りだけで片づける
                row["replaces"] = [old["id"] for old in others if old in proven or old["instance_id"] == row["instance_id"] and "replaces" in old]
                _save_borrowers(rows)
                _audit("addon.lend.linked", borrower=row["id"], name=row["name"])
        return row, [proof(old["secret_hash"], secret, "lender") for old in proven]

    return await asyncio.to_thread(save)


async def _moved_in(row: dict[str, Any]) -> None:
    """つなぎ直した相手が、新しい許可を使い始めた。もう戻らないので、前の許可を片づける。"""
    if "replaces" not in row:
        return

    def save() -> list[dict[str, Any]]:
        with _LOCK:
            rows = _borrowers()
            replaced = next((r.pop("replaces", []) for r in rows if r["id"] == row["id"]), [])
            older = [r for r in rows if r["id"] in replaced]
            _save_borrowers([r for r in rows if r not in older])
        return older

    await _taken_over(await asyncio.to_thread(save), row["id"])


async def hello(secret: str) -> dict[str, Any]:
    """借りる側が、自分の許可を聞いた（`GET /borrowers/me`）。"""
    await _moved_in(await asyncio.to_thread(_who, secret))
    return await asyncio.to_thread(me, secret)


def lent_to(same: Callable[[str], bool]) -> list[dict[str, Any]]:
    """ある機械（instance_id で見分ける）へ、いま貸している許可の行。待ちと仮の物は入れない。"""
    return [row for row in _borrowers() if row["state"] == "approved" and not row.get("trial_until") and same(row["instance_id"])]


def held(borrower_id: str) -> bool:
    """渡した許可を、相手が確定したか。まだなら、いま消す（遅れて届いた確定で、知らないうちに本物にならない）。"""
    with _LOCK:
        rows = _borrowers()
        row = next((row for row in rows if row["id"] == borrower_id), None)
        if row is not None and row.get("trial_until"):
            _save_borrowers([one for one in rows if one is not row])
        return row is not None and not row.get("trial_until")


async def leave(secret: str) -> str:
    """借りる側がやめた（つなぐ途中の失敗など）。許可と、この相手だけの鍵を捨てる。許可の行の id を返す。"""
    row = await asyncio.to_thread(_who, secret)
    await revoke(row["id"])
    await asyncio.to_thread(_audit, "addon.lend.leave", borrower=row["id"], name=row["name"])
    return row["id"]


def key_owner(key: str) -> dict[str, Any] | None:
    """6 桁でつないだ相手だけの鍵の持ち主。許可を取り消せば、鍵も使えなくなる。"""
    return _permits.find("key_hash", key) if key.endswith(LINK_KEY) else None


def key_works(key: str) -> bool:
    """この相手だけの鍵なら、つなぐのを許した管理者がまだ有効か（ほかの鍵は見ない）。"""
    row = key_owner(key)
    return row is None or bool(manager(row["approved_by"]))


async def change(borrower_id: str, addons: list[str], **permits: bool) -> dict[str, Any]:
    """貸す物を選び直す。shell が無ければ（更新の前から開いていた画面の保存）、端末の許しは前のまま。"""
    chosen = await asyncio.to_thread(_chosen, addons, permits)

    def save() -> tuple[dict[str, Any], list[str]]:
        with _LOCK:
            rows = _borrowers()
            row = _borrower(rows, borrower_id)
            if row["state"] != "approved":
                raise LendError(409, "lend_not_approved", "まだ許可していません")
            if "shell" not in permits:
                chosen["shell"] = chosen["desk"] and row["shell"]
            ended = [name for name in PERMITS if row[name] and not chosen[name]]
            row.update(chosen, carried=row["carried"] and chosen["desk"] and "shell" not in permits)
            _save_borrowers(rows)
        return row, ended

    row, ended = await asyncio.to_thread(save)
    await _stop(borrower_id, keep=set(row["addons"]))
    await _end(borrower_id, ended)
    return row


async def revoke(borrower_id: str) -> dict[str, Any]:
    """断る・取り消す。動いている貸し出しを止め、預かった資料と渡す箱も消す。"""
    def drop() -> dict[str, Any]:
        with _LOCK:
            rows = _borrowers()
            row = _borrower(rows, borrower_id)
            _save_borrowers([r for r in rows if r["id"] != borrower_id])
        return row

    row = await asyncio.to_thread(drop)
    await _forget(row)
    return row


def on_revoke(callback: Callable[[str], Awaitable[None]], permit: str = "teams") -> None:
    """チーム・コマンド・画面の許可（PERMITS の 1 つ）が無くなったときに呼ぶ片づけを登録する。引数は借り手の id。

    呼ぶのは、許可の取り消し・同じ機械のつなぎ直し（前の id）・その許可を切ったとき・許可した管理者が無効になったとき。
    最後の場合は、相手が来るたびと 5 分ごとに呼ぶので、何度呼ばれてもよい形にする。
    """
    _revoked.append((permit, callback))


def on_sweep(callback: Callable[[], None]) -> None:
    """5 分ごとの掃除（貸している相手がいる間だけ）で、いっしょに呼ぶ物を登録する。スレッドの中で呼ぶ。"""
    _sweepers.append(callback)


async def _end(borrower_id: str, permits: list[str]) -> None:
    # 画面の許可（desk）の片づけは、端末の分も済ませる。2 度呼ばない
    for callback in [callback for permit, callback in _revoked if permit in permits and not (permit == "shell" and "desk" in permits)]:
        try:
            await callback(borrower_id)
        except Exception:  # noqa: BLE001 - 1 つの失敗で、許可の取り消しと残りの片づけを止めない
            logger.exception("許可を取り消した後の片づけに失敗しました")


async def _halt(row: dict[str, Any]) -> None:
    """この借り手の、動いている物を全部止める。"""
    await _stop(row["id"])
    await _end(row["id"], [name for name in PERMITS if row[name]])


async def _forget(row: dict[str, Any]) -> None:
    borrower_id = row["id"]
    await _halt(row)

    def remove() -> None:
        with _LOCK:
            for run in [run for run in _records().values() if run["borrower_id"] == borrower_id]:
                _delete_run(run)
        shutil.rmtree(grants.lending_root() / "uploads" / borrower_id, ignore_errors=True)

    await asyncio.to_thread(remove)


def going() -> list[dict[str, Any]]:
    """ほかの機械から頼まれて、いま動いている物の全部（Add-on・コマンド・チーム）。許可の一覧の件数と、ホームの「動いているもの」が使う。"""
    from app.commander import lent_teams
    from app.work import lent

    with _LOCK:
        names = {row["id"]: row["name"] for row in _borrowers()}
        runs = [{"id": run["id"], "borrower": run["borrower_id"], "what": run["addon"], "title": run["contribution"], "count": 1, "since": run["created_at"]}
                for run in _records().values() if run["state"] not in TERMINAL]
    return [{**row, "name": names[row["borrower"]]} for row in [*runs, *lent.going(), *lent_teams.going()] if row["borrower"] in names]


def overview() -> dict[str, Any]:
    """管理者の画面。秘密の値もハッシュも出さない。"""
    from app.addons import desk_started
    from app.database import SessionLocal
    from app.models import User

    now, rows, running, opened = time.time(), _borrowers(), going(), desk_started.running()
    pending, approved = [], []
    with SessionLocal() as db:
        for row in rows:
            if row["state"] == "pending":
                pending.append({"id": row["id"], "name": row["name"], "code": row["code"],
                                "expires_in": max(0, int(row["created_at"] + PENDING_SECONDS - now))})
                continue
            if row.get("trial_until"):          # 6 桁でつないでいる途中
                continue
            user = db.get(User, row["approved_by"])
            try:
                _owner(row)
                working = True
            except LendError:
                working = False
            approved.append({
                "id": row["id"], "name": row["name"], "addons": row["addons"], **_allowed(row), "approved_at": row["approved_at"],
                "approved_by": user.username if user is not None else "", "owner_ok": working,
                "last_used_at": row.get("last_used_at"),
                "active_runs": sum(one["count"] for one in running if one["borrower"] == row["id"]),
                "carried": row["carried"],
                "desk_open": opened.get(row["id"], {}).get("desk", {}), "shell_open": opened.get(row["id"], {}).get("shell", {}),
            })
    return {"pending": pending, "borrowers": approved, "addons": [
        {"id": item["id"], "name": item["name"], "enabled": bool(item["enabled"])}
        for item in registry.list_addons() if item["state"] != "incompatible" and not item["machine"]
    ]}


# ---------------------------------------------------------------- 目録
def _schema_paths(manifest: dict[str, Any]) -> list[str]:
    contributions = manifest.get("contributions") or {}
    return list(dict.fromkeys([
        *(item["schema_path"] for item in contributions.get("agent_tools") or []),
        *(item[key] for item in contributions.get("workflow_executors") or [] for key in ("input_schema_path", "output_schema_path")),
    ]))


def catalog(session: Session) -> dict[str, Any]:
    result = []
    for manifest, _warnings in registry.manifests():
        if manifest.id not in session.addons:
            continue
        current = registry.status(manifest.id)
        body = manifest.model_dump(mode="json")
        result.append({"id": manifest.id, "name": manifest.name, "version": body["version"], "state": current["state"],
                       "manifest": body, "health": current["health"], "schema_paths": _schema_paths(body)})
    return {"revision": registry.revision(), "addons": result, **{name: getattr(session, name) for name in PERMITS}}


async def schema(session: Session, addon: str, path: str) -> dict[str, Any]:
    _need_lent(session, addon)
    listed = await asyncio.to_thread(catalog, session)
    item = next((item for item in listed["addons"] if item["id"] == addon), None)
    if item is None or path not in item["schema_paths"]:
        raise LendError(404, "schema_not_found", "この Add-on が宣言した schema ではありません")
    return await execution.schema(addon, path)


# ---------------------------------------------------------------- 渡す資料
def _upload_metas(borrower_id: str | None = None) -> list[dict[str, Any]]:
    pattern = f"{borrower_id}/*.json" if borrower_id else "*/*.json"
    metas = []
    for path in _folder("uploads").glob(pattern):
        value = keystore.read_json(path)
        if value.get("id") == path.stem:
            metas.append({**value, "borrower_id": path.parent.name})
    return metas


def _upload_paths(borrower_id: str, upload_id: str) -> tuple[Path, Path]:
    folder = grants.lending_root() / "uploads" / borrower_id
    return folder / f"{upload_id}.json", folder / f"{upload_id}.bin"


def _drop_upload(meta: dict[str, Any]) -> None:
    for path in _upload_paths(meta["borrower_id"], meta["id"]):
        path.unlink(missing_ok=True)
    _upload_locks.pop(meta["id"], None)
    _upload_hashes.pop(meta["id"], None)


def _uploads_in_use() -> set[str]:
    """動いている貸し出しと、grant の期限がまだ切れていない貸し出しの資料（Add-on が裏で続ける作業が読む）。"""
    fresh = time.time() - grants.GRANT_TTL_SECONDS
    return {upload for run in _records().values() for upload in run["uploads"]
            if run["state"] not in TERMINAL or run["finished_at"] > fresh}


def add_upload(session: Session, name: str, size: int, sha256: str) -> dict[str, Any]:
    if _safe_name(name) is None:
        raise LendError(422, "invalid_name", "資料の名前には、ファイル名だけを使ってください")
    with _LOCK:
        mine = [meta for meta in _upload_metas(session.id) if meta["sha256"] == sha256 and meta["size"] == size]
        half = next((meta["id"] for meta in mine if meta["name"] == name and not meta["done"]), "")
        lock = _upload_locks.setdefault(half, threading.Lock()) if half else None
        for meta in sorted(mine, key=lambda meta: (meta["name"] != name, not meta["done"])):
            if meta["name"] == name or meta["done"]:
                meta_path, data = _upload_paths(session.id, meta["id"])
                if meta["name"] != name:         # 中身は同じで名前だけ違う。送り直させず、同じ実体を指す
                    copy = uuid.uuid4().hex
                    meta_path, linked = _upload_paths(session.id, copy)
                    os.link(data, linked)
                    meta, data = {**meta, "id": copy, "name": name}, linked
                if not meta["done"]:
                    break                        # 送っている途中の物は、下で（書いている最中なら、書き終わってから）続きの位置を答える
                write_json(meta_path, {**meta, "used_at": time.time()}, indent=None)
                return {"upload_id": meta["id"], "received": data.stat().st_size, "ahead": AHEAD}
        else:
            return _new_upload(session, name, size, sha256)
    with lock:
        meta_path, data = _upload_paths(session.id, half)
        meta = keystore.read_json(meta_path)
        if meta and (meta["done"] or data.stat().st_size < size or _finish_upload(session.id, meta)):
            return {"upload_id": half, "received": data.stat().st_size, "ahead": AHEAD}
    with _LOCK:                                  # 待つ間に捨てられた・中身が違った。はじめから受ける
        return _new_upload(session, name, size, sha256)


def _finish_upload(borrower_id: str, meta: dict[str, Any], digest: str = "") -> bool:
    """最後まで届いた資料の SHA-256 を確かめて、済みの印を付ける。違えば捨てて False。資料ごとの鍵を持って呼ぶ。"""
    meta_path, data = _upload_paths(borrower_id, meta["id"])
    _upload_hashes.pop(meta["id"], None)
    if (digest or _sha256(data)) != meta["sha256"]:
        _drop_upload({**meta, "borrower_id": borrower_id})
        return False
    write_json(meta_path, {**meta, "done": True, "used_at": time.time()}, indent=None)
    return True


def _new_upload(session: Session, name: str, size: int, sha256: str) -> dict[str, Any]:
    _make_room(size)
    _need_free(size)
    upload_id = uuid.uuid4().hex
    _folder("uploads", session.id)
    meta_path, data = _upload_paths(session.id, upload_id)
    os.close(os.open(data, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600))
    if size == 0 and sha256 != hashlib.sha256(b"").hexdigest():
        data.unlink()
        raise LendError(422, "upload_checksum", "資料の中身が SHA-256 と一致しません")
    write_json(meta_path, {"id": upload_id, "name": name, "size": size, "sha256": sha256, "done": size == 0, "used_at": time.time()}, indent=None)
    return {"upload_id": upload_id, "received": 0, "ahead": AHEAD}


def _make_room(size: int) -> None:
    """合計と件数の上限。使っていない古い資料から消し、それでも入らなければ断る。"""
    metas = sorted(_upload_metas(), key=lambda meta: meta["used_at"])
    in_use = _uploads_in_use()
    total, count = sum(meta["size"] for meta in metas), len(metas)
    for meta in metas:
        if total + size <= UPLOAD_TOTAL_LIMIT and count < UPLOAD_COUNT_LIMIT:
            return
        # 送っている途中の物は消さない（10 分送られてこない物は、やめたとみなす）
        if meta["id"] in in_use or time.time() - meta["used_at"] < 600:
            continue
        lock = _upload_locks.setdefault(meta["id"], threading.Lock())
        if not lock.acquire(blocking=False):     # ちょうど続きを書いている
            continue
        try:
            if keystore.read_json(_upload_paths(meta["borrower_id"], meta["id"])[0]).get("used_at") != meta["used_at"]:
                continue                         # 一覧を見た後に、続きが届いた
            _drop_upload(meta)
        finally:
            lock.release()
        total, count = total - meta["size"], count - 1
    if total + size > UPLOAD_TOTAL_LIMIT or count >= UPLOAD_COUNT_LIMIT:
        raise LendError(413, "upload_quota", "預かれる資料の上限です。前の貸し出しが終わってから、もう一度送ってください")


def early(session: Session, upload_id: str, offset: int) -> bool:
    """1 つ前がまだ届いていない続きか（返事を待たずに送れるのは AHEAD 個まで。それより先は、待たずに断る）。"""
    if not UPLOAD_ID.fullmatch(upload_id):
        return False
    lock = _upload_locks.get(upload_id)
    writing = lock is not None and not lock.acquire(blocking=False)
    try:
        gap = offset - _upload_paths(session.id, upload_id)[1].stat().st_size
    except OSError:
        return False
    finally:
        if lock is not None and not writing:
            lock.release()
    if writing:                                  # 前の塊を書いている最中。いまの大きさは半端なので、書き終わってから見直す
        return 0 < gap < AHEAD * CHUNK_LIMIT
    return gap in range(CHUNK_LIMIT, AHEAD * CHUNK_LIMIT, CHUNK_LIMIT)        # 前に抜けているのは、丸ごとの塊だけのはず


def put_upload(session: Session, upload_id: str, offset: int, chunk: bytes) -> dict[str, Any]:
    """続きを 1 つ足す。最後まで届いたら SHA-256 を確かめる。"""
    if not UPLOAD_ID.fullmatch(upload_id):
        raise LendError(404, "upload_not_found", "預かった資料が見つかりません")
    meta_path, data = _upload_paths(session.id, upload_id)
    with _LOCK:
        lock = _upload_locks.setdefault(upload_id, threading.Lock())
    with lock:
        meta = keystore.read_json(meta_path)
        if not meta:
            _upload_locks.pop(upload_id, None)
            raise LendError(404, "upload_not_found", "預かった資料が見つかりません")
        received = data.stat().st_size
        if offset != received:
            raise LendError(409, "upload_offset", "続きの位置が違います", received=received)
        if received + len(chunk) > meta["size"]:
            raise LendError(413, "upload_too_large", "届いた資料が、はじめに聞いた大きさを超えています")
        try:
            with data.open("ab") as stream:
                stream.write(chunk)
                if received + len(chunk) == meta["size"]:        # 途中は待たない（電源が落ちて欠けても、終わりの SHA-256 で分かる）
                    stream.flush()
                    os.fsync(stream.fileno())
        except OSError as exc:
            os.truncate(data, received)          # 半端に書けた分を残さない（続きの位置が合わなくなる）
            raise LendError(507, "lender_disk_full", "貸す側で資料を書けませんでした") from exc
        at, digest = _upload_hashes.pop(upload_id, (0, None))
        if at != received or digest is None:
            digest = None if received else hashlib.sha256()
        received += len(chunk)
        if digest is not None:
            digest.update(chunk)
            _upload_hashes[upload_id] = received, digest
        if received == meta["size"] and not meta["done"]:
            if not _finish_upload(session.id, meta, digest.hexdigest() if digest is not None else ""):
                raise LendError(422, "upload_checksum", "資料の中身が SHA-256 と一致しません")
        else:
            write_json(meta_path, {**meta, "used_at": time.time()}, indent=None)
    return {"received": received}


def ready_uploads(borrower_id: str, uploads: dict[str, str]) -> dict[str, tuple[Path, str]]:
    """最後まで届いた資料の {呼ぶ側の印: (実体, 送った側が付けた名前)}。uploads は {呼ぶ側の印: upload_id}。

    貸し出し（runs）の外で使うなら、10 分のうちに写す（預かりの上限に当たると、使っていない古い物から消す）。名前は path に使わない。
    """
    ready = {}
    for grant_id, upload_id in uploads.items():
        meta = next((meta for meta in _upload_metas(borrower_id) if meta["id"] == upload_id), None)
        if meta is None:
            raise LendError(404, "upload_not_found", "預かった資料が見つかりません。もう一度送ってください")
        if not meta["done"]:
            raise LendError(409, "upload_incomplete", "資料がまだ最後まで届いていません")
        meta_path, data = _upload_paths(borrower_id, upload_id)
        write_json(meta_path, {**meta, "used_at": time.time()}, indent=None)
        ready[grant_id] = (data, meta["name"])
    return ready


def drop_uploads(borrower_id: str, name: str) -> list[str]:
    """name で始まる名前の預かりを捨てる（使い終わった・送るのをやめた）。答えは、捨てた id。"""
    mine = [meta for meta in _upload_metas(borrower_id) if meta["name"].startswith(name)]
    for meta in mine:
        with _LOCK:
            lock = _upload_locks.setdefault(meta["id"], threading.Lock())
        with lock:                               # 届いた続きを書いている最中なら、書き終わってから（後から記録だけが戻らないように）
            _drop_upload(meta)
    return [meta["id"] for meta in mine]


# ---------------------------------------------------------------- 貸し出しの記録
def _records() -> dict[str, dict[str, Any]]:
    """貸し出しの記録（_LOCK の中で使う）。最初の 1 回だけディスクから読む。"""
    global _runs_root
    root = _folder("runs")
    if root != _runs_root:
        _runs.clear()
        for path in root.glob("*/run.json"):
            value = keystore.read_json(path)
            if value.get("id") == path.parent.name:
                _runs[value["id"]] = value
        _runs_root = root
    return _runs


def _save_run(run: dict[str, Any]) -> None:
    write_json(_run_folder(run["id"]) / "run.json", run, indent=None)


def _keep_run(run: dict[str, Any]) -> None:
    """動いている貸し出しの記録を書き直す。書けなくても止めない（再起動すると中断として出る）。"""
    try:
        _save_run(run)
    except OSError:
        logger.warning("貸し出しの記録を書けませんでした")


def _delete_run(run: dict[str, Any]) -> None:
    _records().pop(run["id"], None)
    for item in run["files"]:
        grants.forget_committed(item["asset_id"])
    shutil.rmtree(_run_folder(run["id"]), ignore_errors=True)


def _run_of(borrower_id: str, run_id: str) -> dict[str, Any]:
    with _LOCK:
        run = _records().get(run_id)
    if run is None or run["borrower_id"] != borrower_id:
        raise LendError(404, "run_not_found", "貸し出しが見つかりません")
    return run


def _by_key(borrower_id: str, key: str) -> dict[str, Any] | None:
    with _LOCK:
        return next((run for run in _records().values() if run["borrower_id"] == borrower_id and run["key"] == key), None)


def _live_job(run: dict[str, Any]) -> jobs.Job | None:
    """この貸し出しを動かしている Job。Add-on が先に終わりを告げても、答えを受け取り終えるまでは動いている。"""
    job = _active.get(run["id"])
    if job is not None and job.status not in {"queued", "running"} and (job.task is None or job.task.done()):
        _active.pop(run["id"], None)
        return None
    return job


def _finish(run: dict[str, Any], state: str, *, revision: int, error: dict[str, str] | None = None,
            files: list[dict[str, Any]] | None = None, assets: list[str] | None = None) -> bool:
    """終わりを 1 度だけ書く。もう終わっている・取り消しで記録が消えたときは何もしない。"""
    with _LOCK:
        if run["state"] in TERMINAL or _records().get(run["id"]) is not run:
            return False
        run.update(finished_at=time.time(), revision=revision, error=error, files=files or [], assets=assets or [], state=state)
        _keep_run(run)
    return True


def _audit_finish(run: dict[str, Any]) -> None:
    _audit("addon.lend.run.finish", borrower=run["borrower_id"], addon=run["addon"],
           result="success" if run["state"] == "succeeded" else "failure", run_id=run["id"], job_id=run["job_id"],
           contribution_id=run["contribution"], state=run["state"], result_code=(run["error"] or {}).get("code"),
           files=len(run["files"]), assets=len(run["assets"]), duration_s=round(run["finished_at"] - run["created_at"], 1))


async def _settle(run: dict[str, Any]) -> None:
    """Job がもう動いていない貸し出しの終わりを決める（始まる前の取り消し・再起動）。"""
    row = await jobs.get_any(run["job_id"])
    if run["state"] in TERMINAL or _live_job(run) is not None:
        return
    canceled = row is not None and row["status"] == "canceled"
    # 借りる側が最後に見た revision より必ず大きくする（DB の値は、動いていた時より少し遅れている）
    revision = int((row or {}).get("revision") or 0) + 1000
    if _finish(run, "canceled" if canceled else "failed", revision=revision,
               error=None if canceled else {"code": "interrupted", "message": "貸す側が再起動したため、中断しました"}):
        await asyncio.to_thread(_audit_finish, run)


def _view(run: dict[str, Any], job: jobs.Job | None) -> dict[str, Any]:
    done = run["state"] in TERMINAL
    progress = {} if done or job is None else job.progress
    state = run["state"] if done else "queued" if job is not None and job.status == "queued" else "running"
    output = None
    if state == "succeeded":
        output = json.loads((_run_folder(run["id"]) / "output.json").read_text(encoding="utf-8"))
    return {
        "run_id": run["id"], "job_id": run["job_id"], "state": state,
        "revision": run["revision"] if done else job.revision if job is not None else 0,
        "phase": state if done or job is None else job.phase or state,
        "wait_reason": None if done or job is None else job.wait_reason,
        "progress": {key: progress.get(key) for key in ("status", "completed", "total")},
        "output": output, "error": run["error"],
        "files": [{key: value for key, value in item.items() if key != "box"} for item in run["files"]],
        "assets": [{"id": asset_id, "content_type": (run["copies"].get(asset_id) or {}).get("content_type")} for asset_id in run["assets"]],
    }


async def status(borrower_id: str, run_id: str, *, after: int = -1, wait: float = 0) -> dict[str, Any]:
    """様子。revision が after を超えるか、終わるか、wait 秒たつまで待つ。"""
    deadline = time.monotonic() + max(0.0, min(wait, MAX_WAIT_SECONDS))
    while True:
        run = await asyncio.to_thread(_run_of, borrower_id, run_id)
        if run["state"] not in TERMINAL and _live_job(run) is None:
            await _settle(run)
        job = _live_job(run)
        remaining = deadline - time.monotonic()
        if run["state"] in TERMINAL:
            return await asyncio.to_thread(_view, run, None)
        if job is None:
            await asyncio.sleep(0)               # 確かめている間に終わった。記録を読み直す
            continue
        if job.revision > after or remaining <= 0 or jobs.is_shutting_down():
            return _view(run, job)
        job.changed.clear()
        try:
            await asyncio.wait_for(job.changed.wait(), timeout=remaining)
        except TimeoutError:
            pass


# ---------------------------------------------------------------- 始める
def _strings(value: Any) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, (dict, list)):
        for item in value.values() if isinstance(value, dict) else value:
            yield from _strings(item)


def _swap(value: Any, swaps: dict[str, str]) -> Any:
    if isinstance(value, str):
        return swaps.get(value, value)
    if isinstance(value, dict):
        return {key: _swap(item, swaps) for key, item in value.items()}
    if isinstance(value, list):
        return [_swap(item, swaps) for item in value]
    return value


def _check_payload(body: RunRequest) -> None:
    payload = body.payload
    allowed = {"input", "correlation", *(["context"] if body.kind == "context_actions" else [])}
    if (set(payload) - allowed or not isinstance(payload.get("input"), dict)
            or not all(isinstance(payload.get(key) or {}, dict) for key in allowed)):
        raise LendError(422, "invalid_payload", "頼みの形が違います")
    given = [*body.uploads, *body.exports]
    if len(set(given)) != len(given) or not all(_GRANT.fullmatch(value) for value in given):
        raise LendError(422, "invalid_grant", "渡す資料と書き出し先の id が不正です")
    if len(given) > 8:
        raise LendError(422, "too_many_grants", "渡せる資料と書き出し先は、合わせて 8 件までです")
    execution._reject_unscoped_host_paths(payload)
    if not set(execution._delegated_grant_ids(payload)) <= set(given):
        raise LendError(422, "grant_not_provided", "頼みの中に、渡されていない資料か書き出し先があります")


def _refusal(exc: AddonExecutionError, body: RunRequest, permissions: set[str]) -> AddonExecutionError:
    """使えない理由を、借りる側がそのまま出せる code と文にする。"""
    if exc.code != "contribution_unavailable":
        return exc
    current = registry.status(body.addon)
    declared = next(item for item in current["contributions"][body.kind] if item["id"] == body.contribution)
    if declared["permission"] not in permissions:
        return LendError(403, "permission_denied", "許可した管理者に、この機能を使う権限がありません")
    health = current["health"] or {}
    detail = (health.get("contributions") or {}).get(f"{body.kind.removesuffix('s')}:{body.contribution}")
    reason = detail if isinstance(detail, dict) else health
    message = f"（{reason['message']}）" if reason.get("message") else ""
    return LendError(409, reason.get("reason_code") or exc.code, f"貸す側で、この機能はいま使えません{message}")


async def _check_contribution(session: Session, body: RunRequest) -> None:
    """手元の実行（create_agent_tool_job・execute_workflow_node・invoke_context_action）と同じ検査。"""
    try:
        found = await asyncio.to_thread(execution.find_for_user, body.kind, body.addon, body.contribution, session.permissions)
    except AddonExecutionError as exc:
        raise await asyncio.to_thread(_refusal, exc, body, session.permissions) from exc
    value = body.payload["input"]
    if body.kind == "agent_tools":
        execution.validate(await execution.schema(body.addon, found["schema_path"]), value, label="agent tool input")
    elif body.kind == "workflow_executors":
        execution.validate(await execution.schema(body.addon, found["input_schema_path"]), value, label="workflow input")
    elif body.kind == "context_actions":
        # 相手の機械の Project・Workflow・Job の id は、この機械の別の物を指す。file だけを受ける
        context = body.payload.get("context") or {}
        target = context.get("resource_id")
        if (context.get("type") != "file" or "file" not in found["contexts"] or not isinstance(target, str)
                or not (target in body.uploads or target.startswith(("asset_", "asset:")))):
            raise LendError(422, "invalid_context", "ほかの機械からは、ファイルを渡す操作だけを頼めます")


async def start(session: Session, body: RunRequest) -> dict[str, Any]:
    existing = await asyncio.to_thread(_by_key, session.id, body.key)
    if existing is None:
        _need_lent(session, body.addon)
        _check_payload(body)
        await _check_contribution(session, body)
        ready = await asyncio.to_thread(ready_uploads, session.id, body.uploads)
        await asyncio.to_thread(_need_free, 0)
        run, created = _begin(session, body, ready)
        if created:
            await asyncio.to_thread(
                _audit, "addon.lend.run.start", borrower=session.id, addon=body.addon, run_id=run["id"], job_id=run["job_id"],
                kind=body.kind, contribution_id=body.contribution, uploads=len(body.uploads), exports=len(body.exports),
                local_only=body.local_only)
        existing = run
    return await status(session.id, existing["id"])


def _begin(session: Session, body: RunRequest, ready: dict[str, tuple[Path, str]]) -> tuple[dict[str, Any], bool]:
    """Job を作り、記録を書く。event loop の上で途中に待ちを挟まないので、同じ key が同時に届いても 1 つしか始まらない。"""
    with _LOCK:
        existing = _by_key(session.id, body.key)
        if existing is not None:
            return existing, False
        now = next((row for row in _borrowers() if row["id"] == session.id), None)
        if now is None:
            raise LendError(403, "lend_not_approved", "確かめている間に、許可が取り消されました")
        if body.addon not in now["addons"]:
            raise LendError(403, "addon_not_lent", "確かめている間に、この Add-on の貸し出しが取り消されました")
        active = [run for run in _records().values() if run["borrower_id"] == session.id and run["state"] not in TERMINAL]
        if len(active) >= MAX_ACTIVE_RUNS:
            raise LendError(429, "too_many_runs", "この機械で待っている貸し出しが多すぎます")
        kind = f"addon.lent.{body.addon}.{body.contribution}"
        jobs.limit_active(kind, jobs.MAX_CONCURRENT - 1)      # 借りる側の頼みだけで、この機械の会話の枠を埋めない
        activity = execution.agent_tool_activity(body.contribution, body.payload["input"])
        run: dict[str, Any] = {
            "id": uuid.uuid4().hex, "job_id": "", "borrower_id": session.id, "key": body.key, "addon": body.addon, "kind": body.kind,
            "contribution": body.contribution, "state": "queued", "revision": 0, "created_at": time.time(), "finished_at": None,
            "uploads": list(body.uploads.values()), "error": None, "files": [], "assets": [], "copies": {}, "received": [],
        }

        async def runner(job: jobs.Job) -> dict[str, Any]:
            return await _execute(job, run, body, ready)

        try:
            _folder("runs", run["id"])
            _save_run(run)
        except OSError as exc:
            raise LendError(507, "lender_disk_full", "貸す側で記録を書けませんでした") from exc
        job = jobs.create(kind, f"{session.name}: {activity or body.contribution}", runner, owner_user_id=session.owner_user_id)
        job.local_only = body.local_only
        run["job_id"] = job.id
        _records()[run["id"]], _active[run["id"]] = run, job
        _keep_run(run)
    return run, True


def _open_box(job_id: str, run: dict[str, Any], body: RunRequest, ready: dict[str, tuple[Path, str]],
              owner_user_id: int) -> tuple[dict[str, str], dict[str, Path]]:
    """渡された資料と渡す箱を、この Job の grant にする。(借りる側の id → この機械の grant, 借りる側の id → 箱のフォルダ)。"""
    swaps, folders = {}, {}
    for grant_id, (path, name) in ready.items():
        swaps[grant_id] = grants.create_lent(body.addon, owner_user_id, path, "read", job_id=job_id, name=name)
    for index, grant_id in enumerate(body.exports):
        folders[grant_id] = _folder("runs", run["id"], "box", f"e{index}")
        swaps[grant_id] = grants.create_lent(body.addon, owner_user_id, folders[grant_id], "export", job_id=job_id, name="export")
    return swaps, folders


def _own_assets(output: dict[str, Any], files: list[dict[str, Any]]) -> list[str]:
    """答えに出てきた、Add-on 自身の asset。名前の形は Add-on で違う（asset_…・asset:…）。asset:… は Host の書き出しとも同じ形なので、そちらは除く。"""
    exported = {item["asset_id"] for item in files}
    found = dict.fromkeys(value for value in _strings(output) if _ASSET.fullmatch(value) and value not in exported)
    return [value for value in found if not (value.startswith("asset:") and grants.asset_record(value))][:MAX_ASSETS]


def _collect(folders: dict[str, Path], since: float) -> list[dict[str, Any]]:
    """渡す箱へ確定した書き出し。"""
    files = []
    for grant_id, folder in folders.items():
        for value in grants.committed_in(folder, since=since) if any(folder.iterdir()) else []:
            path = folder / value["name"]
            files.append({"id": value["id"], "export": grant_id, "asset_id": f"asset:{value['id']}", "name": value["name"],
                          "size": path.stat().st_size, "sha256": _sha256(path), "content_type": _media_type(value["content_type"]),
                          "box": folder.name})
    return files


async def _execute(job: jobs.Job, run: dict[str, Any], body: RunRequest, ready: dict[str, tuple[Path, str]]) -> dict[str, Any]:
    state, error, files, assets = "failed", None, [], []
    since = time.time() - 5
    try:
        # 順番を待っている間に、許可・管理者の権限が変わっていることがある
        session = await asyncio.to_thread(lambda: _session(_borrower(_borrowers(), run["borrower_id"])))
        _need_lent(session, body.addon)
        swaps, folders = await asyncio.to_thread(_open_box, job.id, run, body, ready, session.owner_user_id)
        payload = _swap(body.payload, swaps)
        if "job_id" in (payload.get("correlation") or {}):
            payload["correlation"]["job_id"] = job.id
        output = await execution.invoke(
            body.kind, body.addon, body.contribution, payload, subject=f"job:{job.id}", actor_user_id=session.owner_user_id,
            grant_ids=tuple(swaps.values()), permissions=session.permissions, local_only=body.local_only,
        )
        if job.status in {"failed", "canceled"}:             # Add-on が Job の側で失敗・取り消しを告げた
            state = job.status
            code = job.error if execution._UPSTREAM_CODE.fullmatch(job.error or "") else "addon_execution_failed"
            raise LendError(502, code, "拡張機能の実行に失敗しました")
        await asyncio.to_thread(write_json, _run_folder(run["id"]) / "output.json", output, indent=None)
        files = await asyncio.to_thread(_collect, folders, since)
        if body.addon in execution.ASSET_CONTENT_PATHS:
            assets = await asyncio.to_thread(_own_assets, output, files)
        state = "succeeded"
        return {"run_id": run["id"], "files": len(files), "assets": len(assets)}
    except asyncio.CancelledError:
        if not shutdown.is_stopping():
            state = "canceled"
        raise
    except AddonExecutionError as exc:
        error = {"code": exc.code, "message": str(exc)} if state == "failed" else None
        raise
    except Exception as exc:
        logger.warning("貸した実行の用意か後始末に失敗しました: %s", type(exc).__name__)
        error = {"code": "lend_failed", "message": "貸す側で、実行の用意か後始末に失敗しました"}
        raise
    finally:
        if state == "failed" and shutdown.is_stopping():
            # 停止の合図の後は、Add-on が先に失敗することがある（upstream_error などになる）。借りる側には、やり直せる中断として伝える
            error = {"code": "interrupted", "message": "貸す側が止まったため、中断しました"}
        finished = _finish(run, state, revision=job.revision + 1, error=error, files=files, assets=assets)
        _active.pop(run["id"], None)
        await asyncio.shield(asyncio.to_thread(_close_box, run, job.id, finished))


def _close_box(run: dict[str, Any], job_id: str, finished: bool) -> None:
    """書き出しの許可を閉じる。うまくいかなかった貸し出しは、読む許可と渡す箱も残さない
    （うまくいったときの読む許可は、Add-on が裏で続ける作業のために期限まで残す）。"""
    succeeded = finished and run["state"] == "succeeded"
    grants.purge_lent(job_id, kind="export" if succeeded else None)
    if not succeeded:
        shutil.rmtree(_run_folder(run["id"]) / "box", ignore_errors=True)
    if finished:
        _audit_finish(run)


async def _stop(borrower_id: str, *, keep: set[str] | None = None, run_id: str | None = None) -> None:
    """動いている貸し出しを止め、止まるまで少し待つ。keep はまだ貸している Add-on。"""
    def targets() -> list[dict[str, Any]]:
        with _LOCK:
            return [run for run in _records().values() if run["borrower_id"] == borrower_id and run["state"] not in TERMINAL
                    and (keep is None or run["addon"] not in keep) and run_id in {None, run["id"]}]

    waiting = []
    stopping = await asyncio.to_thread(targets)
    for run in stopping:
        job = _live_job(run)
        if job is not None and not jobs.cancel(job.id) and job.task is not None:
            job.task.cancel()                    # Add-on が先に終わりを告げた Job は、jobs.cancel では止まらない
        if job is not None and job.task is not None:
            waiting.append(job.task)
    if waiting:
        await asyncio.wait(waiting, timeout=10)
    for run in stopping:
        if run["state"] not in TERMINAL and _live_job(run) is None:
            await _settle(run)


async def cancel(borrower_id: str, run_id: str) -> dict[str, Any]:
    await asyncio.to_thread(_run_of, borrower_id, run_id)
    await _stop(borrower_id, run_id=run_id)
    return await status(borrower_id, run_id)


# ---------------------------------------------------------------- 渡す
def _media_type(value: object) -> str:
    kind = str(value or "").split(";")[0].strip().lower()
    return kind if _MEDIA_TYPE.fullmatch(kind) else "application/octet-stream"


def open_file(borrower_id: str, run_id: str, file_id: str) -> tuple[Path, dict[str, Any]]:
    run = _run_of(borrower_id, run_id)
    item = next((item for item in run["files"] if item["id"] == file_id), None)
    if item is None:
        raise LendError(404, "file_not_found", "書き出した物が見つかりません")
    path = _run_folder(run_id) / "box" / item["box"] / item["name"]
    if not path.is_file():
        raise LendError(410, "already_received", "受け取り済みの物は、もうこの機械に残っていません")
    return path, item


async def open_asset(session: Session, addon: str, asset_id: str) -> tuple[Path, dict[str, Any]]:
    """Add-on 自身の asset。この借り手の答えに出てきた物だけを、渡す箱へ写してから渡す（写すのは最初の 1 回）。"""
    _need_lent(session, addon)

    def newest() -> dict[str, Any]:
        with _LOCK:
            runs = [run for run in _records().values()
                    if run["borrower_id"] == session.id and run["addon"] == addon and asset_id in run["assets"]]
        if not runs:
            raise LendError(404, "asset_not_found", "成果物が見つかりません")
        return max(runs, key=lambda run: run["created_at"])

    run = await asyncio.to_thread(newest)
    path = _asset_path(run, asset_id)
    if asset_id not in run["copies"] or not await asyncio.to_thread(path.is_file):
        key = (run["id"], asset_id)
        if key not in _copies:                   # 途中で切れて頼み直されても、写す作業は 1 つ
            _copies[key] = asyncio.create_task(_copy_asset(run, asset_id, session.owner_user_id))
            _copies[key].add_done_callback(lambda task: (_copies.pop(key, None), task.cancelled() or task.exception()))
        await asyncio.shield(_copies[key])
    return path, run["copies"][asset_id]


def _asset_path(run: dict[str, Any], asset_id: str) -> Path:
    return _run_folder(run["id"]) / "box" / "assets" / hashlib.sha256(asset_id.encode()).hexdigest()


async def _copy_asset(run: dict[str, Any], asset_id: str, owner_user_id: int) -> None:
    path = _asset_path(run, asset_id)
    part = path.with_suffix(".part")

    def prepare() -> None:
        _need_free(0)
        _folder("runs", run["id"], "box", "assets")
        part.unlink(missing_ok=True)

    await asyncio.to_thread(prepare)
    try:
        info = await execution.save_asset(run["addon"], execution.ASSET_CONTENT_PATHS[run["addon"]], asset_id, part,
                                          subject=f"job:{run['job_id']}", actor_user_id=owner_user_id, limit=ASSET_LIMIT)
    except OSError as exc:
        raise LendError(507, "lender_disk_full", "貸す側で成果物を写せませんでした") from exc
    header = Message()
    header["Content-Disposition"] = info["disposition"]
    content_type = _media_type(info["content_type"])
    name = _safe_name(header.get_filename()) or f"{asset_id.replace(':', '_')}{mimetypes.guess_extension(content_type) or ''}"

    def keep() -> None:
        with _LOCK:
            if _records().get(run["id"]) is not run:
                raise LendError(404, "asset_not_found", "成果物が見つかりません")
            os.replace(part, path)
            run["copies"][asset_id] = {"name": name, "size": info["size"], "sha256": info["sha256"], "content_type": content_type}
            _save_run(run)

    await asyncio.to_thread(keep)


def received(borrower_id: str, run_id: str, files: list[str], assets: list[str]) -> dict[str, Any]:
    """受け取りの知らせ。渡す箱の写しだけを消す（Add-on 自身の保管は消さない）。同じ知らせが 2 度来てもよい。"""
    run = _run_of(borrower_id, run_id)
    with _LOCK:
        if run["state"] not in TERMINAL:
            raise LendError(409, "run_not_finished", "まだ終わっていません")
        by_id = {item["id"]: item for item in run["files"]}
        if not set(files) <= set(by_id) or not set(assets) <= set(run["assets"]):
            raise LendError(404, "item_not_found", "この貸し出しに無い物です")
        new = len({*files, *assets} - set(run["received"]))
        run["received"] = sorted({*run["received"], *files, *assets})
        for asset_id in assets:
            run["copies"].pop(asset_id, None)
        _save_run(run)
        remaining = _unreceived(run)
    for file_id in files:
        item = by_id[file_id]
        (_run_folder(run_id) / "box" / item["box"] / item["name"]).unlink(missing_ok=True)
        grants.forget_committed(item["asset_id"])
    for asset_id in assets:
        _asset_path(run, asset_id).unlink(missing_ok=True)
    if new:
        _audit("addon.lend.received", borrower=borrower_id, addon=run["addon"], run_id=run_id, count=new, remaining=remaining)
    return {"remaining": remaining}


def _unreceived(run: dict[str, Any]) -> int:
    return len({*(item["id"] for item in run["files"]), *run["assets"]} - set(run["received"]))


def awaiting(now: float | None = None) -> int:
    """終わってから 6 時間以内で、まだ受け取られていない成果物の数。"""
    oldest = (time.time() if now is None else now) - AWAITING_SECONDS
    with _LOCK:
        return sum(_unreceived(run) for run in _records().values() if run["state"] == "succeeded" and run["finished_at"] > oldest)


# ---------------------------------------------------------------- 掃除
async def sweep() -> None:
    """止まった貸し出しの終わりを決め、管理者が無効になった貸し出しを止め、3 日過ぎた物を消す。"""
    def dead() -> list[dict[str, Any]]:
        with _LOCK:
            return [run for run in _records().values() if run["state"] not in TERMINAL and _live_job(run) is None]

    for run in await asyncio.to_thread(dead):
        await _settle(run)
    for row in await asyncio.to_thread(_borrowers):
        if row["state"] == "approved":
            try:
                await asyncio.to_thread(_owner, row)
            except LendError:
                await _halt(row)
    await asyncio.to_thread(_sweep_files)
    for callback in _sweepers:
        try:
            await asyncio.to_thread(callback)
        except Exception:  # noqa: BLE001 - 1 つの失敗で、残りの掃除を止めない
            logger.exception("貸し出しの掃除に失敗しました")


def _sweep_files() -> None:
    oldest = time.time() - KEEP_SECONDS
    with _LOCK:
        rows = _borrowers()
        if len(rows) != len(keystore.read_json(grants.lending_root() / "borrowers.json").get("borrowers") or []):
            _save_borrowers(rows)                # 期限の切れた待ちを落とす
        known = {row["id"] for row in rows}
        for run in [run for run in _records().values() if run["state"] in TERMINAL and run["finished_at"] < oldest]:
            _delete_run(run)
        in_use = _uploads_in_use()
        for meta in _upload_metas():
            if meta["used_at"] < oldest and meta["id"] not in in_use:
                _drop_upload(meta)
        for folder in _folder("uploads").iterdir():
            if folder.name not in known:
                shutil.rmtree(folder, ignore_errors=True)
        for folder in _folder("runs").iterdir():
            if folder.name not in _records():
                shutil.rmtree(folder, ignore_errors=True)
    grants.purge_lent()


async def sweep_loop() -> None:
    while True:
        try:
            if await asyncio.to_thread(lambda: (grants.lending_root() / "borrowers.json").exists()):
                await sweep()
        except Exception:  # noqa: BLE001 - 掃除の失敗で常駐を止めない
            logger.exception("貸し出しの掃除に失敗しました")
        await asyncio.sleep(SWEEP_SECONDS)


def reset_for_tests() -> None:
    """記録をメモリから落とす（次に使うときディスクから読む＝再起動と同じ）。"""
    global _runs_root
    with _LOCK:
        _runs.clear()
        _runs_root = None
        _active.clear()
        _upload_locks.clear()
        _upload_hashes.clear()
        _copies.clear()
