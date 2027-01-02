"""ほかの機械の AONEXIS から Add-on を借りる側の、許可・目録・様子（約束は docs/addon-lending.md）。

- 相手は「別の機械」に登録したノードだけ。通信は nodes.http_client（証明書のピン留め・egress の検査）と nodes.auth_headers を使い、
  宛先はノードの住所の `/lend/…` だけ。向きはいつもこちらから。
- 許可の秘密の値は keystore で封じて data/addon-borrow.json（0600）へ置く。ノードの登録（created_at）に結び、同じ id で登録し直した別の機械へは送らない。
- 借りた Add-on は registry に machine（ノードの id）つきで載る。実行・受け取りは remote_run.py。
"""
from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import re
import socket
import threading
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path
from typing import Any

import httpx
from pydantic import ValidationError

from app import http_body, jsonfile
from app.addons import registry
from app.addons.schema import AddonHealthReport, AddonManifestV2, parse_manifest
from app.config import data_dir
from app.models_mgmt import node_ops, node_router, node_wake, node_words, nodes
from app.placement import asks, wake
from app.security import keystore
from app.web_collector import egress

logger = logging.getLogger("control_deck.addons.remote")

SECRET_HEADER = "X-Control-Deck-Lend"
TIMEOUT = httpx.Timeout(60.0, connect=5.0)
RECONNECT_S = 180.0            # 通信が切れても、最後に通じてからこれだけは待ち直す
RETRY_S = 1.0                  # つなぎ直しの最初の間（だんだん延ばして 5 秒まで）
WATCH_S = 6                    # 様子が変わるのを待ってもらう長さ（貸す側の上限は 25 秒）。黙って切れた線に、この倍の時間で気づく
WATCH_TIMEOUT = httpx.Timeout(2 * WATCH_S, connect=5.0)
HEALTH_TIMEOUT_S = 10.0        # 様子の確認で、ほかの Add-on の確認まで待たせない
CATALOG_TTL_S = 10.0           # 様子の確認（Add-on ごとに 15 秒おき）を、機械ごとに 1 回の問い合わせへまとめる
WAITING_S, LAPSED_S = 3.0, 30.0        # 許可を待っている間・番号の期限が過ぎた後に、相手へ聞き直す間
WAITING_ASK_S = 4.0            # その 1 回にかけてよい長さ
ALIVE_S = 1.5                  # 機械そのものが動いているかを見る長さ（寝ている機械をつなぐ時間切れまで待たない）
WAITING_LOOK_S = 0.5           # 読む口がその答えを待つ長さ（遅い相手の答えは、次に読んだときに効く）
JSON_LIMIT = 8 * 1024 * 1024
MAX_SCHEMAS = 256
TRANSIENT_STATUS = frozenset({502, 503, 504})
CODE = re.compile(r"[a-z][a-z0-9_]{2,63}")
_OPAQUE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,199}")

_LOCK = threading.RLock()
_catalogs: dict[str, tuple[float, dict[str, dict[str, Any]]]] = {}
_catalog_locks: dict[str, asyncio.Lock] = {}
_waited: dict[str, float] = {}         # 許可を待っている機械へ、最後に聞いた時刻
_asks: set[asyncio.Task] = set()       # 答えを待っている問い合わせ


class RemoteError(Exception):
    """借りる側の失敗。transient は、待てば通じるかもしれない失敗（切れた・まだ起きていない）。"""

    def __init__(self, code: str, message: str, status: int = 502, *, transient: bool = False,
                 data: dict[str, Any] | None = None, upstream_job_id: str | None = None) -> None:
        super().__init__(message)
        self.code, self.status, self.transient = code, status, transient
        self.data = data or {}
        self.upstream_job_id = upstream_job_id


def opaque(value: object) -> str:
    """貸す側が決めた id。道（URL）と記録に使うので、形の決まった物だけ。"""
    if not isinstance(value, str) or not _OPAQUE.fullmatch(value) or ".." in value:
        raise RemoteError("lender_invalid_response", "貸す側の答えの形が違います")
    return value


# ---- 許可の記録 ----

def _path() -> Path:
    return data_dir() / "addon-borrow.json"


def load() -> dict[str, Any]:
    return keystore.read_json(_path())


def update(change: Callable[[dict[str, Any]], Any]) -> Any:
    """記録を読んで書き換え、置き直す。change の答えを返す。本体のほかのプロセス（./deck.sh work run など）も書くので、ファイルの錠も取る。"""
    with _LOCK, jsonfile.locked(_path()):
        raw = load()
        result = change(raw)
        keystore.write_json(_path(), raw)
        return result


def permission(node: dict) -> dict[str, Any]:
    """この機械の許可の記録（state は pending・approved・revoked）。頼んでいなければ空。"""
    row = load().get("machines", {}).get(node["id"])
    return row if isinstance(row, dict) and row.get("node_created_at") == node.get("created_at") else {}


def _set_permission(node: dict, **values: Any) -> dict[str, Any]:
    def change(raw: dict[str, Any]) -> dict[str, Any]:
        row = raw.setdefault("machines", {}).setdefault(node["id"], {})
        row.update(values)
        return dict(row)
    return update(change)


def held() -> dict[str, str]:
    """持っている、秘密の値（機械の id → 値）。登録を消した機械の物も残っている。"""
    rows = {name: keystore.unseal(row.get("secret") or "") for name, row in load().get("machines", {}).items() if isinstance(row, dict)}
    return {name: secret for name, secret in rows.items() if secret}


def adopt(node: dict, borrower_id: str, secret: str) -> None:
    """もう許可された秘密の値を記録する（link/join.py。番号を入れてつないだとき）。中身（貸してくれる物）は note が写す。"""
    _set_permission(node, borrower_id=opaque(borrower_id), secret=keystore.seal(secret), code="", state="approved", expires_at=0,
                    node_created_at=node.get("created_at"), lender={}, allows={}, denied=False)
    _catalogs.pop(node["id"], None)


def put_back(node: dict, row: dict[str, Any]) -> None:
    """許可の記録を、前の物（無ければ空）へ戻す。"""
    def change(raw: dict[str, Any]) -> None:
        raw.setdefault("machines", {}).pop(node["id"], None)
        if row:
            raw["machines"][node["id"]] = row
    update(change)


def note(node: dict, me: dict[str, Any]) -> dict[str, Any]:
    """`/borrowers/me` の答えを記録へ写す（どの画面・どの仕事が聞いても、許可はここで有効になる）。答えは、いまの記録。"""
    from app.addons.lending import PERMITS

    row, approved = permission(node), me.get("state") == "approved"
    values: dict[str, Any] = {"state": "approved" if approved else "pending", **({"code": ""} if approved else {}),
                              "allows": {key: approved and me[key] is True for key in PERMITS if key in me}}
    if isinstance(me.get("lender"), dict):
        values["lender"] = {key: str(me["lender"].get(key) or "")[:80] for key in ("name", "version")}
    return _set_permission(node, **values, noted_at=time.time()) if row and any(row.get(key) != value for key, value in values.items()) else row


def _revoked(node: dict, sealed: str) -> None:
    """許可が取り消された（知らないと言われた）。秘密の値は捨てる。登録は残し、もう一度許可されれば続きから使える。"""
    def change(raw: dict[str, Any]) -> None:
        row = raw.get("machines", {}).get(node["id"], {})
        if row.get("secret") == sealed:              # 断られている間に頼み直した、新しい許可は消さない
            row.update(state="revoked", secret="", code="", allows={}, denied=row.get("state") == "pending")
    logger.warning("Add-on を借りる許可がありません node=%s", node["id"])
    _catalogs.pop(node["id"], None)
    update(change)


def purge(machine: str) -> None:
    """許可の記録を捨てる（機械の登録を消したとき・利用者がやめたとき）。借りている Add-on の登録は残り、使うと理由が出る。"""
    from app.addons import remote_run

    _catalogs.pop(machine, None)
    if machine in load().get("machines", {}):
        update(lambda raw: raw["machines"].pop(machine, None))
        remote_run.abandon(machine)


# ---- 通信 ----

def cut(name: str) -> str:
    """通信が切れて、つなぎ直している間の文（どの画面でも同じ）。"""
    return f"{name} とつながりません（つなぎ直しています）"


class Link:
    """貸す側 1 台への通信。`async with` の間、接続を使い回す。控え（standby/link.py）は、道・見出し・許可の記録だけを替えて使う。"""

    prefix, header, refused = "/lend", SECRET_HEADER, "lend_not_approved"
    who = ""                           # だれの頼みか（起こしてよいかの表 placement/wake.py。空なら、いまの仕事から分かる）

    def record(self) -> dict[str, Any]:
        return permission(self.node)

    def forget(self) -> None:
        _revoked(self.node, self._sealed)

    def not_allowed(self, row: dict[str, Any]) -> RemoteError:
        return not_allowed(self.node, row)

    def __init__(self, node: dict, *, asking: bool = False) -> None:
        self.node = node
        self.name = str(node["name"])
        self.reconnect_s: float | None = None        # 切れてから待ち直す長さ（None なら RECONNECT_S）
        self.rouses = True             # 種類ごとの「起こしてよい」（設定「休んでいる機械」を選ぶ前だけ効く）
        self.wakes = True              # 途中で眠ったと分かったら、起こしてよいかの表に聞くか（切れば、起こさず、聞きもしない）
        self.owner: int | None = None  # 起こす前に聞く相手
        self._asking = asking          # 最初に頼むときだけ、秘密の値がまだ無い
        self._sealed = self._secret = ""
        self._client: httpx.AsyncClient | None = None

    async def __aenter__(self) -> "Link":
        if not self._asking:
            row = await asyncio.to_thread(self.record)
            self._sealed = str(row.get("secret") or "")
            self._secret = await asyncio.to_thread(keystore.unseal, self._sealed)
            if not self._secret:
                raise self.not_allowed(row)
        try:
            self._base = nodes.base_of(self.node) + self.prefix
        except ValueError as exc:
            raise RemoteError("lender_address", f"{self.name} の住所が使えません: {exc}", 409) from exc
        self._headers = {"Accept": "application/json", "Accept-Encoding": "gzip", **nodes.auth_headers(self.node)}
        if self._secret:
            self._headers[self.header] = self._secret
        self._client = nodes.http_client(self.node, self._base, timeout=TIMEOUT)
        return self

    async def __aexit__(self, *_exc: object) -> None:
        if self._client is not None:
            await self._client.aclose()

    async def send(self, method: str, path: str, **request: Any) -> httpx.Response:
        """1 回だけ頼む。断られた・切れた・大きすぎたら RemoteError。"""
        assert self._client is not None
        try:
            async with self._client.stream(method, self._base + path, headers=self._headers, **request) as answer:
                response = await self.whole(answer)
        except (httpx.HTTPError, egress.EgressRejected) as exc:
            raise self._lost(exc) from exc
        if response.status_code >= 300:
            raise await self._refused(response)
        return response

    async def whole(self, answer: httpx.Response) -> httpx.Response:
        """流れのままの答えを読み終える。溜めて読むのはここだけで、JSON_LIMIT を超えたら断る。"""
        try:
            return await http_body.whole(answer, JSON_LIMIT)
        except http_body.TooLarge:
            raise RemoteError("response_too_large", f"{self.name} の答えが大きすぎます") from None

    async def call(self, method: str, path: str, **request: Any) -> dict[str, Any]:
        """1 回だけ頼む。答えは JSON の object。"""
        value = http_body.json_of((await self.send(method, path, **request)).content)
        if not isinstance(value, dict):
            raise RemoteError("lender_invalid_response", f"{self.name} の答えの形が違います")
        return value

    async def patiently(self, method: str, path: str, *, say: Callable[[str], None] | None = None,
                        through_busy: bool = False, once: Callable[..., Awaitable[Any]] | None = None, **request: Any) -> Any:
        """通信が切れても、RECONNECT_S までは待ち直す。through_busy は、始めた後の一時的な「使用中」も待つ
        （ゲーム・配信は待たない。貸した仕事が GPU を使い続けないよう、すぐ取り消しへ進む）。once は 1 回分の頼み方（既定は call）。
        この AONEXIS が休ませた機械なら、起こしてよいかの表に聞き、よければ 1 回だけ起こす。だめなら切れた線として待ち、訳を say と終わりの文に出す。
        wakes を切った通信（やめたことを伝えるだけ。addons/stops.py）は、起こさず、聞きもしない。"""
        hold = asks.Hold()
        try:
            return await self._patiently(hold, method, path, say, through_busy, once or self.call, request)
        finally:
            asks.release(hold)                 # 待ち終わったら、この頼みだけが使っていた問いを閉じる

    async def _patiently(self, hold: asks.Hold, method: str, path: str, say: Callable[[str], None] | None, through_busy: bool,
                         once: Callable[..., Awaitable[Any]], request: dict[str, Any]) -> Any:
        lost_at: float | None = None
        delay, roused, why = RETRY_S, False, ""
        while True:
            try:
                return await once(method, path, **request)
            except RemoteError as exc:
                if not exc.transient and not (through_busy and exc.code == "lender_busy" and exc.data.get("reason") not in PLAYING):
                    raise
                now = time.monotonic()
                lost_at = lost_at or now
                if now - lost_at >= (self.reconnect_s or RECONNECT_S):
                    raise RemoteError("lender_lost", f"{self.name} との通信が切れたまま戻りません（{exc}）{why}") from exc
                resting = self.wakes and not roused and exc.code == "lender_unreachable" and await self._resting()
            if resting:
                answer, why = await asyncio.to_thread(self._may_wake, say is not None, hold)
                if answer.ok:
                    roused = True
                    if say is not None:
                        say(_waking(answer))
                    woken = await node_wake.wake(self.node, **({"why": answer.need} if answer.need else {}))
                    if woken["ok"]:
                        lost_at, delay = None, RETRY_S
                        continue
                    why = f"。起こせませんでした: {woken['error']}"
            elif not roused:
                why = ""
            if say is not None:
                say(cut(self.name) + why)
            await asyncio.sleep(delay)
            delay = min(delay * 2, 5.0)

    async def _resting(self) -> bool:
        """この AONEXIS が自動で休ませた機械で、いま応答が無いか。眠る直前に受けた仕事は、起こせば続きから動くので、切れた線として長く待たない。"""
        node = await asyncio.to_thread(nodes.get, self.node.get("id") or "")
        if node is None or not await asyncio.to_thread(node_ops.rests_by_us, node["id"]):
            return False
        try:
            return not await nodes.machine_alive(node, ALIVE_S)
        except egress.EgressRejected:
            return False

    def _may_wake(self, heard: bool, hold: asks.Hold) -> tuple[wake.Answer, str]:
        """起こしてよいかの表の答えと、起こさない訳の文（よければ空）。聞く決まりなら問いを残す。heard は、様子を伝える相手がいるか（いない片づけの頼みでは聞かない）。"""
        node = nodes.get(self.node["id"]) or self.node
        answer = wake.ask(node, self.who or node_router.work_for(), wake.WORK, allowed=self.rouses, need=f"受けた仕事が、{self.name} にしかありません")
        if answer.ok:
            return answer, ""
        if not (answer.ask and heard):
            return answer, f"。{answer.text}"
        asked = asks.wake(node, answer, owner=self.owner, hold=hold)
        return answer, f"。{answer.text}。よければ、その機械の「起こす」を押してください" if asked else f"。{node_words.NO_WAKE['declined']}"

    @contextlib.asynccontextmanager
    async def fetch(self, path: str, offset: int) -> AsyncIterator[httpx.Response]:
        """中身を offset から読む応答。状態コードも切れたことも、そのまま伝える（続きから取り直すのは、受け取る側）。"""
        assert self._client is not None
        headers = {**self._headers, "Accept-Encoding": "identity", **({"Range": f"bytes={offset}-"} if offset else {})}
        try:
            async with self._client.stream("GET", self._base + path, headers=headers) as response:
                packed = response.headers.get("content-encoding", "identity").strip().lower()
                if response.status_code in (200, 206) and packed != "identity":          # 開くと際限なく膨らむ。頼んでいないので断る
                    raise RemoteError("lender_invalid_response", f"{self.name} が、頼んでいない圧縮で答えました")
                yield response
        except egress.EgressRejected as exc:
            raise httpx.ConnectError(str(exc)) from exc

    @contextlib.asynccontextmanager
    async def through(self, method: str, path: str, *, mark: str, headers: dict[str, str], content: bytes | None, timeout: httpx.Timeout) -> AsyncIterator[httpx.Response]:
        """相手の画面の API の答えを、溜めずに読む（docs/one-desk.md）。mark の見出しがある答えは、断りの番号でもそのまま渡す。無ければ、手前で断られた。"""
        assert self._client is not None
        request = self._client.build_request(method, self._base + path, headers={**self._headers, "Accept-Encoding": "identity", **headers}, content=content, timeout=timeout)
        try:
            response = await self._client.send(request, stream=True)
        except (httpx.HTTPError, egress.EgressRejected) as exc:
            raise self._lost(exc) from exc
        except httpx.InvalidURL as exc:                     # 転送先（Location）が住所として読めない。httpx は、転送を追わなくても行き先を組もうとして、ここで投げる
            raise RemoteError("machine_redirect", f"{self.name} が、読めない宛先へ移そうとしました。通しません", 502) from exc
        try:
            if mark not in response.headers:
                try:
                    refusal = await self.whole(response)
                except httpx.HTTPError as exc:              # 読んでいる途中で切れた
                    raise self._lost(exc) from exc
                raise await self._refused(refusal)
            yield response
        finally:
            await response.aclose()

    async def check(self, response: httpx.Response) -> None:
        """fetch の応答が中身でなければ、理由を上げる（一時的な失敗は httpx の失敗のまま）。"""
        if response.status_code not in (200, 206):
            refusal = await self.whole(response)
            if refusal.status_code in TRANSIENT_STATUS:
                refusal.raise_for_status()
            raise await self._refused(refusal)

    def _lost(self, exc: Exception) -> RemoteError:
        if nodes.PIN_MISMATCH in str(exc):
            nodes.note_connect_error(self.node, exc)
            return RemoteError("lender_certificate", f"{self.name} の証明書が、登録したときと違います", 409)
        if isinstance(exc, egress.EgressRejected) and not isinstance(exc, egress.NameNotFound):
            return RemoteError("lender_address", f"{self.name} へはつなげません: {exc}", 409)
        return RemoteError("lender_unreachable", f"{self.name} が応答しません", transient=True)

    async def _refused(self, response: httpx.Response) -> RemoteError:
        body = http_body.json_of(response.content)
        busy = nodes.is_busy_error(response.status_code, body, response.headers)
        status = body.get("status") if isinstance(body, dict) else None
        if busy:                           # 使用中でない代理が断るのは、後ろの AONEXIS に届かず、まだ止まったと決めていない間（10 秒ほど）
            return busy_error(self.name, "server_down" if isinstance(status, dict) and status.get("busy") is False else busy)
        detail = body.get("detail") if isinstance(body, dict) else None
        data = {**(body if isinstance(body, dict) else {}), **(detail if isinstance(detail, dict) else {})}
        code = str(data.get("code") or "")
        if code == self.refused and self._secret:
            await asyncio.to_thread(self.forget)
            return self.not_allowed({**await asyncio.to_thread(self.record), "state": "revoked"})
        if response.status_code in TRANSIENT_STATUS and not code:
            return RemoteError("lender_unreachable", f"{self.name} の AONEXIS が応答しません（{response.status_code}）", transient=True)
        if response.status_code == 404 and not code:
            return RemoteError("lend_unsupported", f"{self.name} の AONEXIS は Add-on を貸せません。更新してください", 409)
        if response.status_code == 401:
            from app.addons.lending import LINK_KEY

            if nodes.api_key_of(self.node).endswith(LINK_KEY):          # 6 桁でつないだ相手だけの鍵。相手の画面で、許可と一緒に取り消された
                if self._secret:
                    await asyncio.to_thread(_revoked, self.node, self._sealed)
                return RemoteError("lender_key", f"{self.name} の画面で、つながりが取り消されています。設定「別の機械」の「機械を追加」から、もう一度つないでください", 409)
            return RemoteError("lender_key", f"{self.name} の鍵が違います。別の機械の登録を確かめてください", 409)
        if not CODE.fullmatch(code):
            return RemoteError("lender_error", f"{self.name} が断りました（{response.status_code}）")
        return RemoteError(code, str(data.get("message") or f"{self.name} が断りました")[:300], response.status_code if response.status_code >= 400 else 502, data=data)


class Reconnect:
    """fetch で受け取っている間に切れたとき、最後に進んでから RECONNECT_S までは、間を空けてつなぎ直す。"""

    def __init__(self, link: Link) -> None:
        self._link = link
        self.moved()

    def moved(self) -> None:
        self._at, self._delay = time.monotonic(), RETRY_S

    async def again(self, exc: Exception) -> None:
        if time.monotonic() - self._at >= (self._link.reconnect_s or RECONNECT_S):
            raise RemoteError("lender_lost", f"{self._link.name} との通信が切れたまま戻りません") from exc
        await asyncio.sleep(self._delay)
        self._delay = min(self._delay * 2, 5.0)


PLAYING = ("gaming", "streaming")
BUSY_SAID = {"gaming": "ゲーム中", "streaming": "配信中", "manual": "使わない設定", "power": "電源の操作中", "loading": "モデルを読み込み中", "slow": "応答が遅い"}


def busy_error(name: str, reason: str) -> RemoteError:
    if reason == "server_down":            # 代理だけが答えた。後ろの AONEXIS は、再起動の途中なら戻ってくる
        return RemoteError("lender_unreachable", f"{name} の AONEXIS が動いていません", 503, transient=True)
    said = {**BUSY_SAID, "busy": "", "node_busy": ""}.get(reason, reason)
    return RemoteError("lender_busy", f"{name} は使用中です{f'（{said}）' if said else ''}。空いてからもう一度頼んでください", 409, data={"reason": reason})


def lapsed(row: dict[str, Any]) -> bool:
    """待っている許可の、番号の期限が過ぎたか。"""
    return row.get("state") == "pending" and float(row.get("expires_at") or 0) <= time.time()


def standing(row: dict[str, Any]) -> str:
    """画面へ返す許可の様子（none・pending・lapsed・approved・revoked）。"""
    return "lapsed" if lapsed(row) else row.get("state") or "none"


def lacking(row: dict[str, Any]) -> str:
    """許可が無いことの短い言い方（「仕事の配り方」の行。頼むボタンが横にある）。許可されていれば空。"""
    if row.get("state") == "pending":
        return "番号の期限が切れました" if lapsed(row) else "許可を待っています"
    if row.get("state") == "revoked":
        return "許可を頼みましたが、断られたか、番号の期限が切れました" if row.get("denied") else "許可が取り消されています"
    return "" if row.get("state") == "approved" else "まだ許可をもらっていません"


def not_allowed(node: dict, row: dict[str, Any]) -> RemoteError:
    """許可が無いので頼めない（設定の外にも出る文なので、行き先まで書く）。"""
    name, state = node["name"], row.get("state")
    if state == "pending":
        return RemoteError("lend_pending", f"{name} の許可を待っています（番号 {row.get('code', '')}）", 409)
    if state == "revoked":
        return RemoteError("lend_not_approved", f"{name}: {lacking(row)}。設定の「仕事の配り方」から、もう一度頼んでください", 409)
    return RemoteError("lend_not_requested", f"{name} の許可がありません。設定の「仕事の配り方」から頼んでください", 409)


async def lender(machine: str) -> dict:
    """貸す側のノード。登録が消えていたら、この機械で代わりに動かさず、理由を出す。"""
    node = await asyncio.to_thread(nodes.get, machine)
    if node is None or node.get("provider"):
        raise RemoteError("lender_missing", "借りている機械の登録が消えています。別の機械を登録し直すか、設定の「仕事の配り方」で借りるのをやめてください", 409)
    if not node.get("enabled", True):
        raise RemoteError("lender_disabled", f"{node['name']} の登録が無効です", 409)
    return node


def _waking(answer: wake.Answer) -> str:
    return f"起こしています（{answer.need}）" if answer.need else "起こしています"


async def rouse(node: dict, reason: str, say: Callable[[str], None], *, who: str = "", owner: int | None = None, need: str = "") -> None:
    """応答しない機械を、寝ていれば起こす。使用中・起こせない・起こす前に聞く決まりなら理由を上げる。who はだれの頼みか（wake の表。空なら、いまの仕事から分かる）。
    need は、ゲームをする機械が要る訳。"""
    probed = await nodes.probe(node)
    state = nodes.state(node["id"])
    if state.busy:
        raise busy_error(node["name"], state.busy_reason)
    # healthy は 2 回続けて失敗するまで変わらない。眠った直後の機械を「起きている」と読むと、起こさずに待ち続ける
    if not state.healthy or not probed.get("ok") and not await nodes.machine_alive(node, ALIVE_S):
        answer = await asyncio.to_thread(lambda: wake.ask(nodes.get(node["id"]) or node, who or node_router.work_for(), wake.BORROW, need=need))
        if answer.ask:
            if (question := await asyncio.to_thread(lambda: (asked := asks.wake(node, answer, owner=owner)) and asks.shown(asked))) is None:
                raise RemoteError("lender_unreachable", f"{reason}。{node_words.NO_WAKE['declined']}", 503)
            raise RemoteError(asks.CODE, f"{node['name']}: {answer.text}。{asks.HOW}", 409, data={"ask": question})
        if answer.code == "failed":
            raise RemoteError("lender_wake_failed", f"{node['name']} をさっき起こせませんでした: {node_wake.last_result(node['id']).get('error', '')}", 503)
        if not answer.ok:
            raise RemoteError("lender_unreachable", f"{reason}。{answer.text}", 503)
        say(_waking(answer))
        result = await node_wake.wake(node, **({"why": answer.need} if answer.need else {}))
        if not result["ok"]:
            raise RemoteError("lender_wake_failed", f"{node['name']} を起こせませんでした: {result['error']}", 503)
        _catalogs.pop(node["id"], None)


async def ready(link: Link, say: Callable[[str], None], *, owner: int | None = None, need: str = "") -> None:
    """頼める状態にする。寝ていれば起こして待つ。使用中なら待たずに理由を返す。need は、ゲームをする機械が要る訳。"""
    node, link.owner = link.node, owner
    say("つないでいます")
    try:
        await _confirm(link)
        return
    except RemoteError as exc:
        if not exc.transient:
            raise
        await rouse(node, str(exc), say, owner=owner, need=need)
    # 起きた直後は、代理だけが先に答える。後ろの AONEXIS が答えるまで待つ
    await _confirm(link, say)
    try:
        await catalog(node)            # 起きたので、変わった manifest・schema を読み直す。読めなくても、前に読んだ物で続ける
    except RemoteError as exc:
        logger.info("借りている Add-on の目録を読み直せません node=%s code=%s", node["id"], exc.code)


async def _confirm(link: Link, say: Callable[[str], None] | None = None) -> None:
    """通じて、許可されているか。say を渡したときは、通じるまで待ち直す。"""
    me = await (link.patiently("GET", "/borrowers/me", say=say) if say else link.call("GET", "/borrowers/me"))
    row = await asyncio.to_thread(note, link.node, me)
    if me.get("state") != "approved":
        raise not_allowed(link.node, row)


# ---- 許可 ----

def own_name() -> str:
    name = nodes.self_name()
    return socket.gethostname() if name == nodes.DEFAULT_SELF_NAME else name


def _instance_id() -> str:
    return update(lambda raw: raw.setdefault("instance_id", uuid.uuid4().hex))


async def request_permission(machine: str) -> dict[str, Any]:
    """「借りたい」と頼む。両方の画面で見くらべる 6 桁の番号を返す（待っている間に押し直しても、同じ番号のまま）。"""
    node = await lender(machine)
    row = await asyncio.to_thread(permission, node)
    if row.get("state") in ("pending", "approved"):
        with contextlib.suppress(RemoteError):         # 断られた・時間切れなら、新しく頼む
            held = await check_permission(machine)
            if held["permission"] == "approved" or not lapsed(row):
                return held
    async with Link(node, asking=True) as link:
        body = await link.call("POST", "/borrowers", json={"name": own_name(), "instance_id": await asyncio.to_thread(_instance_id)})
    secret, code = body.get("secret"), str(body.get("code") or "")
    if not isinstance(secret, str) or not 16 <= len(secret) <= 512 or not re.fullmatch(r"\d{6}", code):
        raise RemoteError("lender_invalid_response", f"{node['name']} の答えの形が違います")
    expires_in = body.get("expires_in")
    await asyncio.to_thread(
        _set_permission, node, borrower_id=opaque(body.get("borrower_id")), secret=await asyncio.to_thread(keystore.seal, secret),
        code=code, state="pending", expires_at=time.time() + (expires_in if isinstance(expires_in, (int, float)) else 600),
        node_created_at=node.get("created_at"), lender={}, allows={}, denied=False)
    return await machine_view(node)


async def check_permission(machine: str) -> dict[str, Any]:
    """許可されたかを聞く。許可されていれば、貸している Add-on も読む。"""
    node = await lender(machine)
    async with Link(node) as link:
        body = await link.call("GET", "/borrowers/me")
    await asyncio.to_thread(note, node, body)
    offered = await catalog(node, fresh=True) if body.get("state") == "approved" else {}
    return {**await machine_view(node), "offered": [
        {"id": addon_id, "name": str(item.get("name") or addon_id)[:80], "version": str(item.get("version") or "")[:40],
         "state": str(item.get("state") or "")[:40]} for addon_id, item in sorted(offered.items())]}


async def refresh_waiting() -> bool:
    """許可を待っている機械へ、許可されたかを聞き直す。答えは、まだ待っているか（画面は、その間だけ短い間で読み直す）。

    読む口（機械の一覧・チームの機械・仕事の配り方）が呼ぶ。待っていなければ何もせず、寝ている機械へは聞かない。"""
    asked = await asyncio.to_thread(lambda: [
        (node, row) for node in nodes.list_nodes() if not node.get("provider") and node.get("enabled", True)
        and (row := permission(node)).get("state") == "pending" and nodes.view(node)["status"] in ("up", "unknown", "cooldown")])

    async def ask(node: dict) -> None:
        with contextlib.suppress(RemoteError, TimeoutError):
            async with asyncio.timeout(WAITING_ASK_S), Link(node) as link:
                await _confirm(link)

    now, sent = time.monotonic(), []
    for node, row in asked:
        if now - _waited.get(node["id"], -LAPSED_S) >= (LAPSED_S if lapsed(row) else WAITING_S):
            _waited[node["id"]] = now
            sent.append(task := asyncio.create_task(ask(node)))
            _asks.add(task)
            task.add_done_callback(_asks.discard)
    if sent:
        await asyncio.wait(sent, timeout=WAITING_LOOK_S)
    return await asyncio.to_thread(lambda: any(not lapsed(row) and permission(node).get("state") == "pending" for node, row in asked))


# ---- 目録 ----

def _digest(item: dict[str, Any]) -> str:
    seen = {"manifest": item.get("manifest"), "schema_paths": sorted(map(str, item.get("schema_paths") or []))}
    return hashlib.sha256(json.dumps(seen, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


async def catalog(node: dict, *, fresh: bool = False) -> dict[str, dict[str, Any]]:
    """貸している Add-on（id → 項目）。借りている物の manifest が変わっていれば、schema も合わせて読み直す。"""
    async with _catalog_locks.setdefault(node["id"], asyncio.Lock()):
        held = _catalogs.get(node["id"])
        if held is not None and not fresh and time.monotonic() - held[0] < CATALOG_TTL_S:
            return held[1]
        async with Link(node) as link:
            body = await link.call("GET", "/addons")
            offered = {str(item["id"]): item for item in body.get("addons") or [] if isinstance(item, dict) and item.get("id")}
            for addon_id, mine in (await asyncio.to_thread(registry.borrowed)).items():
                item = offered.get(addon_id)
                if mine["machine"] != node["id"] or item is None or mine["digest"] == _digest(item):
                    continue
                try:
                    await _adopt(link, item)
                    logger.info("借りている Add-on の manifest を読み直しました id=%s version=%s", addon_id, item.get("version"))
                except (RemoteError, registry.AddonRegistryError) as exc:
                    logger.warning("借りている Add-on の manifest を読み直せません id=%s: %s", addon_id, exc)
        _catalogs[node["id"]] = (time.monotonic(), offered)
    from app.addons import remote_run, screen

    remote_run.resume_waiting(node)
    screen.resume(node)
    return offered


async def _adopt(link: Link, item: dict[str, Any]) -> dict[str, Any]:
    """貸している Add-on の manifest と schema を読み、この機械の Add-on として登録する。"""
    try:
        parsed = parse_manifest(item.get("manifest"))
    except (ValidationError, ValueError, TypeError) as exc:
        raise RemoteError("contract_incompatible", f"{link.name} の Add-on の manifest を、この版では読めません", 409) from exc
    paths = [path for path in item.get("schema_paths") or [] if isinstance(path, str)]
    if not isinstance(parsed.manifest, AddonManifestV2) or parsed.manifest.id != item["id"] or len(paths) > MAX_SCHEMAS:
        raise RemoteError("contract_incompatible", f"{link.name} の Add-on の manifest を、この版では読めません", 409)
    schemas: dict[str, dict[str, Any]] = {}
    for path in paths:
        try:
            schemas[path] = await link.call("GET", f"/addons/{parsed.manifest.id}/schema", params={"path": path})
        except RemoteError as exc:              # 形の誤った 1 つの道具で、ほかの道具まで借りられなくしない（使えないのは、その道具だけ。貸す側でも同じ）
            if exc.code != "invalid_schema":
                raise
            logger.warning("借りる Add-on の入力の形が正しくないので、その道具だけ使えません id=%s path=%s", parsed.manifest.id, path[:200])
    return await asyncio.to_thread(registry.borrow, parsed, link.node["id"], schemas, _digest(item))


async def use(addon_id: str, machine: str) -> dict[str, Any]:
    """Add-on を、これからは machine で動かす（この機械にも入っていれば、そちらは設定ごと残しておく）。"""
    node = await lender(machine)
    item = (await catalog(node, fresh=True)).get(addon_id)
    if item is None:
        raise RemoteError("lend_not_offered", f"{node['name']} はこの Add-on を貸していません", 404)
    async with Link(node) as link:
        return await _adopt(link, item)


# ---- 様子 ----

def _report(status: str, message: str, reason: str = "") -> AddonHealthReport:
    return AddonHealthReport.model_validate({
        "status": status, "contract_version": "2.0", "message": message[:300],
        **({"reason_code": reason, "action": {"kind": "retry"}} if reason else {}),
    })


async def health(addon_id: str, machine: str) -> AddonHealthReport:
    """借りている Add-on の様子。寝ている機械を起こさず、起きていれば貸す側の様子をそのまま出す。

    寝ていて起こせるなら「使える」。ここで使えないとすると、起こす入口（道具・ワークフロー）まで消えて、二度と起こせない。"""
    try:
        node = await lender(machine)
        row = await asyncio.to_thread(permission, node)
        if not row.get("secret"):
            raise not_allowed(node, row)
        name, status = node["name"], nodes.view(node)["status"]
        if status == "busy":
            raise busy_error(name, nodes.state(node["id"]).busy_reason)
        if status not in ("up", "unknown", "cooldown"):
            return _asleep(node)
        try:
            async with asyncio.timeout(HEALTH_TIMEOUT_S):
                if row.get("state") != "approved":
                    async with Link(node) as link:
                        await _confirm(link)
                item = (await catalog(node)).get(addon_id)
        except TimeoutError:
            return _asleep(node)
        except RemoteError as exc:
            if not exc.transient:
                raise
            return _asleep(node)
    except RemoteError as exc:
        denied = exc.code.startswith("lend_")
        return _report("degraded" if exc.code == "lender_busy" else "unavailable", str(exc), "permission_denied" if denied else "resource_unavailable")
    if item is None:
        return _report("unavailable", f"{name} がこの Add-on を貸すのをやめています", "permission_denied")
    if item.get("state") in ("installed_disabled", "disable_pending", "incompatible", "not_installed"):
        return _report("unavailable", f"{name} で無効になっています", "resource_unavailable")
    if item.get("health") is None:
        return _report("degraded", f"{name} が様子を確かめています", "resource_unavailable")
    return AddonHealthReport.model_validate(item["health"])


def _asleep(node: dict) -> AddonHealthReport:
    name = node["name"]
    if node_wake.is_waking(node["id"]):
        return _report("healthy", f"{name} を起こしています")
    answer, rest = wake.ask(node, wake.PERSON, wake.BORROW, need=wake.CHOSEN), node_words.rest(node, nodes.state(node["id"]).answered_at)
    if answer.ok or answer.code == "ask":
        return _report("healthy", f"{name}: {node_words.say(rest, node_words.WAKES if answer.ok else node_words.ASKS)}")
    if answer.code == "failed":
        return _report("degraded", f"{name} をさっき起こせませんでした: {node_wake.last_result(node['id']).get('error', '')}", "resource_unavailable")
    return _report("unavailable", f"{name}: {node_words.say(rest, answer.text)}", "resource_unavailable")


# ---- 画面 ----

def screen_url(node: dict, addon_id: str) -> str:
    """その機械の、Add-on の画面の住所。AONEXIS をじかに登録したときだけ分かる（代理の後ろの住所は、登録からは作れない）。"""
    from app.models_mgmt import gateway

    info = nodes.state(node["id"]).info or {}
    if info.get("kind") != "controldeck" or info.get("agent_version"):
        return ""
    try:
        root = nodes.base_of(node)
        for path in (gateway.API_PATH, "/v1"):                 # 登録は、ゲートウェイの口（…/api/v1/llm/v1）でも、その短い名前（…/v1）でもある
            if root.endswith(path):
                return f"{root.removesuffix(path)}/x/{addon_id}"
        return f"{root}/x/{addon_id}"
    except ValueError:
        return ""


async def machine_view(node: dict) -> dict[str, Any]:
    from app.placement import machines              # 「仕事の配り方」が確かめた覚え（LLM だけを貸す機械には、頼むボタンを出さない）

    row = await asyncio.to_thread(permission, node)
    view = nodes.view(node)
    return {"id": node["id"], "name": node["name"], "status": view["status"], **nodes.mood(view), "busy_reason": view["busy_reason"], "llm_only": await asyncio.to_thread(machines.llm_only, node),
            "can_wake": nodes.can_wake(view["power"]), "hand": nodes.is_hand(node), "permission": standing(row),
            "code": row.get("code", ""), "expires_at": row.get("expires_at") if row.get("state") == "pending" else None,
            "why": lacking(row), "allows": row.get("allows") or {}, "lender": row.get("lender") or {}}


async def overview() -> dict[str, Any]:
    """借りられる機械と、いま借りている Add-on。"""
    await refresh_waiting()
    machines = [await machine_view(node) for node in await asyncio.to_thread(nodes.list_nodes)
                if not node.get("provider") and node.get("enabled", True)]
    borrowed, own = await asyncio.gather(asyncio.to_thread(registry.borrowed), asyncio.to_thread(registry.installed_ids))
    return {"machines": machines, "borrowed": [
        {"id": addon_id, "machine": item["machine"], "installed_here": addon_id in own} for addon_id, item in sorted(borrowed.items())]}


async def where(addon_id: str) -> dict[str, Any]:
    """借りている Add-on の画面の代わりに出す案内の中身。"""
    machine = await asyncio.to_thread(registry.machine_of, addon_id)
    node = await asyncio.to_thread(nodes.get, machine) if machine else None
    if node is None:
        return {"machine": machine, "name": "", "status": "missing" if machine else "here", "can_wake": False, "screen_url": ""}
    view = nodes.view(node)
    return {"machine": machine, "name": node["name"], "status": view["status"], **nodes.mood(view), "can_wake": nodes.can_wake(view["power"]),
            "screen_url": screen_url(node, addon_id)}


def screen_refusal(addon_id: str) -> str:
    """借りている Add-on の画面・機器の中継を断る文。この機械の Add-on なら空。"""
    machine = registry.machine_of(addon_id)
    if not machine:
        return ""
    node = nodes.get(machine)
    return f"{node['name'] if node else '貸している機械'} の画面で開きます"


def reset_for_tests() -> None:
    _catalogs.clear()
    _catalog_locks.clear()
    _waited.clear()
