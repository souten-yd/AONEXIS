"""メインの Noesis — AONEXIS の LLM を使えるのは 1 台だけ（2026-12-23 利用者「LLM を使う Noesis は複数の Noesis があったとしてもメインの Noesis のみ」）。

- **メイン**: 設定 hub.main（空 = 自動: 正本〔hub_link.pick_primary〕。つなぎ先の id なら固定。その 1 台が切れたら自動へ戻る）。正本が入れ替われば自動でついて行く。
- **見分け方**: つなぎ先ごとに専用のゲートウェイの鍵を発行し（保存はハッシュだけ）、封じて渡す。要求の鍵で、どの Noesis かが分かる。
  専用の鍵を持たない古い Noesis（共通の鍵か同じ機械の中から来る）は、名乗り（用途 noesis）と接続元の住所で決める。
- **止める所**: ゲートウェイの LLM の口（chat・embeddings・rerank・モデルの載せ替え）の入口 1 か所（gateway._gate → refuse_other）。つなぎ先が 1 台も無ければ何もしない。
- **メインの AI の設定**（行き先・モデル・作業の入切）は Noesis の `/link/ai`（0.2.35〜）を読み書きするだけで、ここには持たない。鍵と行き先は全部のつなぎ先へ配る
  （正本が落ちて写しが昇格したとき、手を入れずに続くように。メインでない間は 403 で断られ、Noesis の側が OpenRouter へ回る）。
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import secrets
import socket
import time
from ipaddress import ip_address
from urllib.parse import urlsplit

from fastapi import HTTPException, Request

from app.models_mgmt import usage_placement
from app.news import hub_link, hub_route, settings
from app.security import localhost

logger = logging.getLogger("control_deck.news.hub_main")

SECRET_NAME = "gateway"
NEEDS = "この Noesis は AI の設定をここから変えられません。Noesis を 0.2.35 以上に更新してください"
_PER_MACHINE = ("route", "aonexis_model")      # 機械ごとの設定（Noesis の間の同期では写らない）なので、全部のつなぎ先へ配る項目


def ready_links() -> list[dict]:
    return [s for s in hub_link.load_links() if hub_link.ready(s)]


def main_link(links: list[dict] | None = None) -> dict | None:
    links = ready_links() if links is None else links
    fixed = settings.load()["hub"]["main"]
    return next((s for s in links if fixed and s["id"] == fixed), None) or hub_link.pick_primary(links)


# ---- どの Noesis か ----

def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def link_of_key(provided: str) -> dict | None:
    """専用の鍵の持ち主（つないで確かめた相手だけ。切れば鍵も使えなくなる）。"""
    if not provided:
        return None
    mine, found = _digest(provided), None
    for link in ready_links():
        if link["gateway_key_hash"] and hmac.compare_digest(link["gateway_key_hash"], mine):
            found = link
    return found


_resolved: dict[str, tuple[float, frozenset[str]]] = {}


def _addresses(host: str) -> frozenset[str]:
    """つなぎ先の名前の住所（60 秒覚える）。"""
    at, known = _resolved.get(host, (0.0, frozenset()))
    if time.monotonic() - at < 60 and at:
        return known
    try:
        known = frozenset(str(row[4][0]) for row in socket.getaddrinfo(host, None))
    except (OSError, UnicodeError):
        known = frozenset()
    _resolved[host] = (time.monotonic(), known)
    return known


def _links_at(request: Request, links: list[dict]) -> list[dict]:
    """接続元の住所にいるつなぎ先。中継ぎ越しの要求は、住所が中継のものなので分からない（空）。"""
    if request.client is None or localhost._relayed(request):  # noqa: SLF001
        return []
    peer = request.client.host
    try:
        here = ip_address(peer).is_loopback or peer in hub_route.local_addresses()
    except ValueError:
        return []
    return [s for s in links if (hub_route.is_local(s["url"]) if here else peer in _addresses(urlsplit(s["url"]).hostname or ""))]


def bearer_of(request: Request) -> str:
    header = request.headers.get("authorization") or ""
    return header[7:].strip() if header.lower().startswith("bearer ") else ""


def refuse_other(request: Request) -> None:
    """メインでない Noesis からの要求を 403 で断る。Noesis 以外の要求には触れない。同期（ファイルを読む・名前を引く）なので thread から呼ぶ。"""
    links = ready_links()
    if not links:
        return
    owner = link_of_key(bearer_of(request))
    named = usage_placement.noesis_name(request.headers)      # explicit（名乗った）・background（印だけ）・空（Noesis ではない）
    if owner is None and not named:
        return
    main = main_link(links)
    found = [owner] if owner else _links_at(request, links)
    if any(main is not None and s["id"] == main["id"] for s in found):
        return
    if not found and named == "background":
        return                # 名乗らない背景の要求で、つなぎ先の機械からでもない: Noesis とは言い切れない
    if not found:
        raise HTTPException(status_code=403, detail="どの Noesis からの要求か確かめられません。AONEXIS の 設定 → ニュースと Noesis で、メインの Noesis の AI を保存し直してください")
    raise HTTPException(status_code=403, detail="AONEXIS の LLM を使えるのは、メインの Noesis だけです（AONEXIS の 設定 → ニュースと Noesis で変えられます）")


# ---- 専用の鍵を渡す・AI の設定 ----

def _gateway_url(link: dict) -> str:
    from app.models_mgmt import gateway

    if hub_route.is_local(link["url"]):
        return gateway.base_url()
    root = hub_link.ui_url_for(link["url"])
    if not root:
        raise hub_link.HubError("AONEXIS がこの機械の中だけで待ち受けているため、別の機械の Noesis からは使えません（設定 → 接続 の待ち受けを LAN に開いてください）", 409)
    return root + gateway.API_PATH


def _send_key(link: dict) -> str:
    """専用の鍵を作り、相手の公開鍵で封じて渡す。返すのは、相手から見たゲートウェイの URL。鍵の値はどこにも残さない（ハッシュだけ）。"""
    from app.models_mgmt import gateway

    url = _gateway_url(link)
    value = gateway.KEY_PREFIX + "n" + secrets.token_urlsafe(32)
    try:
        hub_link.call("POST", "/link/secret", link_id=link["id"], json_body={"name": SECRET_NAME, "sealed": hub_link.seal(base64.b64decode(link["hub_public_key"]), SECRET_NAME, value)})
        hub_link.update(lambda s: s.update(gateway_key_hash=_digest(value), gateway_sent_at=hub_link.now_iso()), link["id"])
    finally:
        value = ""
    logger.info("ゲートウェイの専用の鍵を %s へ封じて渡しました（値は記録しません）", link["id"])
    return url


def _read_ai(link: dict) -> dict:
    try:
        found = hub_link.call("GET", "/link/ai", link_id=link["id"], timeout=6)
    except hub_link.HubError as exc:
        raise hub_link.HubError(NEEDS, 409) if exc.status in (404, 405) else exc from None
    if not isinstance(found, dict) or not isinstance(found.get("tasks"), list):
        raise hub_link.HubError(NEEDS, 409)
    return found


def _brief(link: dict) -> dict:
    return {**hub_link.link_facts(link), "url": link["url"], "gateway_key": bool(link["gateway_key_hash"])}


def view() -> dict:
    """画面: メインの選び方・候補・メインの AI の設定（読めなければ理由）。"""
    links = ready_links()
    main = main_link(links)
    first = links[0] if links else None
    primaries = [s for s in links if s["role"] == "primary" and s["cluster_id"] and s["cluster_id"] == first["cluster_id"]] if first else []
    out: dict = {"mode": settings.load()["hub"]["main"], "main": _brief(main) if main else None, "links": [_brief(s) for s in links], "two_primaries": len(primaries) > 1, "ai": None, "error": ""}
    if main:
        try:
            out["ai"] = _read_ai(main)
        except hub_link.HubError as exc:
            out["error"] = exc.message
    return out


def set_main(link_id: str) -> None:
    if link_id and not any(s["id"] == link_id for s in ready_links()):
        raise hub_link.HubError("そのつなぎ先はありません", 404)
    cfg = settings.load()
    cfg["hub"]["main"] = link_id
    settings.save(cfg)


def set_ai(patch: dict) -> dict:
    """メインの Noesis の AI の設定を変える。AONEXIS を使う行き先なら、専用の鍵と URL も渡す。鍵・行き先は、ほかのつなぎ先へも配る（できなければ warnings に出す）。"""
    links = ready_links()
    main = main_link(links)
    if main is None:
        raise hub_link.HubError("つないだ Noesis がありません", 409)
    current = _read_ai(main)
    route = patch.get("route", current.get("route"))
    _apply(main, patch, current, route)
    warnings = []
    shared = {k: patch[k] for k in _PER_MACHINE if k in patch}
    for link in links if shared else []:
        if link["id"] == main["id"]:
            continue
        try:
            _apply(link, shared, _read_ai(link), route)
        except hub_link.HubError as exc:
            warnings.append({"id": link["id"], "error": exc.message})
    return {**view(), "warnings": warnings}


def _apply(link: dict, patch: dict, current: dict, route: str) -> None:
    body = dict(patch)
    known = current.get("aonexis") or {}
    if route != "openrouter" and not (link["gateway_key_hash"] and known.get("key_set") and known.get("base_url") == _gateway_url(link)):
        body["base_url"] = _send_key(link)
    hub_link.call("PUT", "/link/ai", link_id=link["id"], json_body=body)
