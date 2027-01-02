"""推論ノードの代理（node-agent）を、メインサーバーから遠隔で操作する（2026-12-19 利用者「メインサーバーと事前に接続済みの場合は、
WOL や、電源操作、terminal からの API サーバアプリの開発や更新などの自動化や、メインサーバーからの操作もできるようにして」）。

約束（API の形・鍵・証明書・出来事・診断の形）は ControlDeckNode の CONTRACT.md。ここはその約束の ControlDeck 側。
- **ペア済みのノードだけ**: 鍵があり、https は証明書の sha256 のピン留めがある（http は Tailscale・WireGuard・loopback の中だけ）。RunPod は対象外。
  通信は nodes.http_client（ピン留めの照合・egress の検査つき）だけを使う。鍵の値はログ・応答・監査に出さない。
- **決まった操作だけ**: 電源（suspend・poweroff・reboot）・更新（署名つきのパッケージを送る）・戻し・ログの末尾・診断・モデルの一覧・登録・消去・
  載せる・外す・出来事。任意のシェルを動かす口は代理にも、ここにも無い（開発でシェルが要るときは利用者が自分で用意する SSH を使う）。
- 出来事（代理の /control/events）は健康確認のたびに拾い（メインサーバーから代理へ。代理がメインサーバーへ出られなくても届く）、
  掲示板（node_board・送り箱）と通知（node_alert）へ出す。代理の出来事はディスクに残るので、メインサーバーが止まっていても後で拾える。
- 代理の無い AONEXIS で、電源を任せてくれた機械（6 桁でつないだ）には、電源だけを貸し借りの口で頼む（lent_power）。
- 使われていないノードを自動で眠らせる・電源を切る（power.idle_action・idle_suspend_min。既定は切。起こせるノードだけ）。
  相手が AONEXIS の機械なら、止める前に「いま使われている理由」を本体に聞き、あれば待つ（in_use）。
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import time
from pathlib import Path
from typing import Any

from app.elapsed import since
from app.models_mgmt import nodes
from app.power import policy

logger = logging.getLogger("control_deck.models.node_ops")
_audit_log = logging.getLogger("control_deck.audit")

POWER_ACTIONS = ("suspend", "poweroff", "reboot")
DOWN_WAIT_S = 180.0            # 止めるよう頼んでから、応答が切れるのを待つ長さ（健康確認は 30 秒ごと・外すのは 2 回続けて失敗したとき）
SEEN_KEEP_S = 3600.0           # 起きている機械の「最後に見た時刻」を書き直す間隔（応答が切れたときは、すぐ書く）
IDLE_ASK_TIMEOUT_S = 5.0       # 使用中かを聞く上限。健康確認の中で聞くので、返事の遅い機械を長く待たない
LOG_SOURCES = ("agent", "server", "audit", "events", "starts")
NODE_REPO_DEFAULT = "/data1tb/ControlDeck/ControlDeckNode"
PKG = "controldeck-node-agent"
# 知らせる（通知・要対応）出来事。ほかは掲示板の記録だけ
ALERT_KINDS = ("child_giveup", "loop_rollback", "loop_no_lkg", "start_limit", "update_rolled_back", "update_failed", "power_failed",
               "memory_low")
ALERT_TEXT = {
    "child_giveup": "推論の子が繰り返し止まったので、しばらく起こしません",
    "loop_rollback": "代理が再起動を繰り返したので、最後に正常だった版へ戻しました",
    "loop_no_lkg": "代理が再起動を繰り返していますが、戻す版がありません",
    "start_limit": "代理が起動の上限に達して止まりました",
    "update_rolled_back": "更新した版が起きなかったので、前の版へ戻しました",
    "update_failed": "更新に失敗しました",
    "power_failed": "電源の操作が断られました",
    "memory_low": "メモリが足りないので、モデルを外しました",
    "wake_failed": "起こせませんでした",
}
_recent: dict[str, list[dict]] = {}          # ノードごとの最近の異常（診断・selftest 用。メモリだけ）
_idle_since: dict[str, float] = {}
_idle_wait: dict[str, list[str]] = {}        # 自動で止めるのを待っている理由（画面へ出す）
_idle_refused: dict[str, list[str]] = {}     # 前に止めようとして断られた理由（次に試すまで画面に残す）
_up_since: dict[str, float] = {}             # 起きているのを見た時刻（monotonic。起こしてすぐ眠らせないため）
_rest: dict[str, policy.Rest] = {}           # 見張りの最後の判断（画面へ出す）


def _clock() -> float:
    """記録に書く時刻（試験が差し替える）。"""
    return time.time()


class OpsError(Exception):
    def __init__(self, status: int, message: str, code: str = "") -> None:
        super().__init__(message)
        self.status, self.message, self.code = status, message, code


def lent_power(node: dict) -> bool | None:
    """代理の無い AONEXIS が、電源を任せてくれたか（許可は貸し借りの `power`。docs/connect-machines.md）。貸し借りをしていない機械は None。"""
    from app.addons import remote

    return (remote.permission(node).get("allows") or {}).get("power") if nodes.is_hand(node) and not is_agent(node) else None


def paired(node: dict) -> tuple[bool, str]:
    """遠隔の操作をしてよいノードか（ペア済み）。(可否, 理由)。"""
    if node.get("provider"):
        return False, "外部の GPU（RunPod）は遠隔の操作の対象外です"
    if not node.get("key"):
        return False, "鍵がありません（ペアしていません）"
    try:
        base = nodes.base_of(node)
    except ValueError as exc:
        return False, f"宛先が許可されていません: {exc}"
    if base.startswith("https://"):
        if not node.get("tls_fingerprint") and not (node.get("linked") and nodes.secure_transport(node)):      # 6 桁でつないだ AONEXIS の https は、CA で確かめる
            return False, "証明書の指紋（sha256）を固定していません（ペアしていません）"
        return True, ""
    if nodes.secure_transport(node):
        return True, ""
    return False, "暗号化した通信ではありません（https と証明書の固定、または Tailscale・WireGuard の中だけ）"


def is_agent(node: dict) -> bool:
    return bool((nodes.state(node["id"]).info or {}).get("agent_version"))


def _root(node: dict) -> str:
    return nodes._root(nodes.base_of(node))  # noqa: SLF001


async def call(node: dict, method: str, path: str, *, json_body: Any = None, content: bytes | None = None,
               headers: dict | None = None, timeout: float = 20.0) -> tuple[int, Any]:
    """代理へ 1 回の要求（ペア済みだけ・ピン留めの照合つき）。(状態, 本文)。届かなければ OpsError(502)。"""
    ok, why = paired(node)
    if not ok:
        raise OpsError(409, why, "not_paired")
    hdrs = {**nodes.auth_headers(node), **(headers or {})}
    try:
        async with nodes.http_client(node, _root(node), timeout=timeout) as client:
            resp = await client.request(method, _root(node) + path, json=json_body, content=content, headers=hdrs)
    except Exception as exc:  # noqa: BLE001 - httpx・ピン留めの失敗をまとめて
        msg = nodes.note_connect_error(node, exc) if nodes.PIN_MISMATCH in str(exc) else exc.__class__.__name__
        code = "tls_mismatch" if msg == "証明書が違う" else "unreachable"
        raise OpsError(502, f"代理に届きません（{msg}）", code) from None
    try:
        body = resp.json()
    except ValueError:
        body = {}
    if resp.status_code == 401:
        raise OpsError(502, "代理が鍵を受け付けません（鍵が違う）", "bad_key")
    return resp.status_code, body


def _check(status: int, body: Any, ok=(200, 202)) -> dict:
    if status in ok:
        return body if isinstance(body, dict) else {}
    err = (body or {}).get("error") if isinstance(body, dict) else None
    msg = (err or {}).get("message") if isinstance(err, dict) else ""
    raise OpsError(status if 400 <= status < 600 else 502, str(msg or f"代理が HTTP {status} を返しました")[:300],
                   str((err or {}).get("code") or "") if isinstance(err, dict) else "")


# ---------------------------------------------------------------- 操作
def log_power(node_id: str, what: str, by: str, at: float | None = None) -> None:
    """眠った・起こした・起きていた、を機械の覚えに残す（power/policy.py が回数を数える。直近 32 件）。"""
    node = nodes.get(node_id)
    if node is not None:
        nodes.remember(node_id, "power_log", policy.note(node.get("power_log"), _clock() if at is None else at, what, by))


def _asked(node_id: str) -> dict[str, Any]:
    """止めるよう頼んで、まだ応答が切れたのを見ていない印（無ければ空）。機械の覚えに置くので、この AONEXIS が再起動しても残る。"""
    asked = (nodes.get(node_id) or {}).get("sleep_asked")
    return asked if isinstance(asked, dict) else {}


def going_down(node_id: str, within: float) -> bool:
    """止めるよう頼んでから within 秒たっていないか（眠りかけかもしれない）。応答が切れたのを見た後も、同じ秒の間は眠りかけとみなす。"""
    log = (nodes.get(node_id) or {}).get("power_log") or []
    last = log[-1] if log and log[-1].get("what") == "sleep" else {}
    return min(since(_asked(node_id).get("at"), _clock()), since(last.get("at"), _clock())) <= within


def rests_by_us(node_id: str) -> bool:
    """この AONEXIS が自動で止めて、その後に起きたのをまだ見ていないか（人が止めた機械は数えない）。"""
    if asked := _asked(node_id):
        return asked.get("by") == "auto"
    log = (nodes.get(node_id) or {}).get("power_log") or []
    return bool(log) and log[-1].get("what") == "sleep" and log[-1].get("by") == "auto"


def went_down(node_id: str) -> None:
    """応答が切れたのを見た。頼んでいたなら「眠った」と数える（頼みが受け付けられただけでは数えない。眠れない機械が、眠った回数の上限に達するため）。"""
    if asked := _asked(node_id):
        log_power(node_id, "sleep", str(asked.get("by") or "hand"), float(asked["at"]))
        nodes.remember(node_id, "sleep_asked", None)


def _still_up(node_id: str) -> None:
    """応答が続いている。相手がやめたと知らせてきたら、そう出す。知らせが無いまま DOWN_WAIT_S たっていたら、止まらなかったとして理由を画面に残す。"""
    asked = _asked(node_id)
    if asked.get("ask") and asked["ask"] == nodes.state(node_id).stayed:
        nodes.remember(node_id, "sleep_asked", None)
        _idle_refused[node_id] = ["使い始めたので、休むのをやめました"]
        _audit_log.warning("audit action=inference_node.power node=%s result=stayed", node_id)
        return
    if asked and not since(asked.get("at"), _clock()) < DOWN_WAIT_S:
        nodes.remember(node_id, "sleep_asked", None)
        _idle_refused[node_id] = ["止めるよう頼みましたが、動いたままです（その機械の OS が止めている物がないか確かめてください）"]
        _audit_log.warning("audit action=inference_node.power node=%s result=still_up", node_id)


def reports_use(node: dict) -> bool:
    """使用中かを知らせてくる機械か（後ろに AONEXIS がいる。人が画面の前にいるかまで分かる）。"""
    return bool(lent_power(node)) or (nodes.state(node["id"]).info or {}).get("upstream") == "controldeck"


async def power(node: dict, action: str, force: bool = False, by: str = "hand") -> dict:
    if action not in POWER_ACTIONS:
        raise OpsError(400, "action は suspend・poweroff・reboot のどれかです", "bad_action")
    if action != "reboot":
        from app.addons import desk_seen

        await desk_seen.before_sleep(node)                  # 何が開いていたかを、止める前に覚える
    if await asyncio.to_thread(lent_power, node):
        body = await _ask_lender(node, action)
    else:
        body = _check(*await call(node, "POST", "/control/power", json_body={"action": action, "force": bool(force)}))
    _audit_log.warning("audit action=inference_node.power node=%s power=%s force=%s result=accepted", node["id"], action, bool(force))
    from app.models_mgmt import node_board

    node_board.emit(node, f"power_{action}", {"force": bool(force)})
    _idle_since.pop(node["id"], None)
    asked = {"at": round(_clock(), 1), "by": by, "ask": str(body.get("ask") or "")[:64]} if action != "reboot" else None
    await asyncio.to_thread(nodes.remember, node["id"], "sleep_asked", asked)      # 「眠った」と数えるのは、応答が切れてから（went_down）
    return body


async def _ask_lender(node: dict, action: str) -> dict:
    """相手の AONEXIS に頼む（power/lent.py）。使用中・OS が許していないなら、相手の言う理由で断られる。押し切る方法は無い。"""
    from app.addons import remote
    from app.placement.machines import theirs

    if action == "reboot":
        raise OpsError(400, "この機械に頼めるのは、眠らせる・電源を切るだけです", "bad_action")
    try:
        async with remote.Link(node) as link:
            return await link.call("POST", "/power", json={"action": action})
    except remote.RemoteError as exc:
        raise OpsError(exc.status, theirs(node, exc), exc.code) from exc


async def diag(node: dict) -> dict:
    return _check(*await call(node, "GET", "/diag", timeout=40.0), ok=(200,))


async def logs(node: dict, source: str = "agent", lines: int = 200) -> dict:
    if source not in LOG_SOURCES:
        raise OpsError(400, f"source は {'・'.join(LOG_SOURCES)} のどれかです", "bad_source")
    lines = max(1, min(500, int(lines)))
    return _check(*await call(node, "GET", f"/control/logs?source={source}&lines={lines}", timeout=40.0), ok=(200,))


async def rollback(node: dict) -> dict:
    body = _check(*await call(node, "POST", "/control/rollback"))
    _audit_log.warning("audit action=inference_node.agent_rollback node=%s result=accepted", node["id"])
    return body


def node_repo() -> Path:
    """ControlDeckNode（別のリポジトリ souten-yd/ControlDeckNode）の手元の写し。deck.sh node-agent package が dist/ へ作る。環境変数 CONTROLDECK_NODE_REPO で変える。"""
    return Path(os.environ.get("CONTROLDECK_NODE_REPO") or NODE_REPO_DEFAULT)


def package_files(version: str | None = None, dev: bool = False, root: Path | None = None) -> dict:
    """送るパッケージ（deck.sh node-agent package が ControlDeckNode の写しの dist/node-agent に、--dev は dist/node-agent-dev に作った物）。
    署名つきは manifest と署名が揃う物だけ。開発用は版に dev の印がある物だけ。"""
    folder = (root or node_repo()) / "dist" / ("node-agent-dev" if dev else "node-agent")
    if version:
        tar = folder / f"{PKG}-{version}.tar.gz"
    else:
        cands = sorted(folder.glob(f"{PKG}-*.tar.gz"), key=lambda p: p.stat().st_mtime, reverse=True)
        tar = cands[0] if cands else folder / "（なし）"
    if not tar.is_file():
        raise OpsError(404, f"パッケージがありません: {tar}（./deck.sh node-agent package{' --dev' if dev else ''} で作る）", "no_package")
    ver = tar.name[len(PKG) + 1:-len(".tar.gz")]
    out = {"path": tar, "version": ver, "manifest_b64": "", "sig_b64": "", "dev": dev}
    if dev:
        if "dev" not in ver:
            raise OpsError(400, "開発用として送れるのは版に dev を含む物だけです", "not_dev_version")
        return out
    manifest, sig = Path(str(tar) + ".manifest.json"), Path(str(tar) + ".manifest.sig")
    if not (manifest.is_file() and sig.is_file()):
        raise OpsError(400, "署名つきの manifest と署名がありません（署名の鍵で作り直す。開発中の版は --dev）", "unsigned")
    out["manifest_b64"] = base64.b64encode(manifest.read_bytes()).decode()
    out["sig_b64"] = sig.read_text().strip()
    return out


async def update(node: dict, version: str | None = None, dev: bool = False, allow_bad: bool = False) -> dict:
    pkg = await asyncio.to_thread(package_files, version, dev)
    data = await asyncio.to_thread(pkg["path"].read_bytes)
    headers = {"Content-Type": "application/gzip", "X-Manifest": pkg["manifest_b64"], "X-Signature": pkg["sig_b64"]}
    if dev:
        headers["X-Dev"] = "1"
    if allow_bad:
        headers["X-Allow-Bad"] = "1"
    body = _check(*await call(node, "POST", "/control/update", content=data, headers=headers, timeout=120.0))
    _audit_log.warning("audit action=inference_node.agent_update node=%s version=%s dev=%s result=accepted", node["id"], pkg["version"], dev)
    from app.models_mgmt import node_board

    node_board.emit(node, "update_requested", {"to": pkg["version"], "dev": dev})
    return {**body, "sent_version": pkg["version"]}


async def models(node: dict, action: str, args: dict | None = None) -> dict:
    """モデルの一覧・登録・消去・載せる・外す（代理の /control/models/*）。"""
    if action == "list":
        return _check(*await call(node, "GET", "/control/models", timeout=60.0), ok=(200,))
    if action not in ("add", "remove", "load", "unload"):
        raise OpsError(400, "action は list・add・remove・load・unload のどれかです", "bad_action")
    args = dict(args or {})
    if action in ("add", "remove") and not args.get("alias") and args.get("model"):
        args["alias"] = args.pop("model")          # 画面は名前を model で送る。代理の add・remove は alias で受ける
    if action == "add" and not args.get("alias") and args.get("file"):
        args["alias"] = Path(str(args["file"])).name.removesuffix(".gguf")[:64]     # 名前が無ければファイル名から
    body = _check(*await call(node, "POST", f"/control/models/{action}", json_body=args, timeout=60.0))
    _audit_log.warning("audit action=inference_node.models node=%s op=%s result=ok", node["id"], action)
    return body


# ---------------------------------------------------------------- 出来事（健康確認のたびに拾う）
async def pull_events(node: dict) -> list[dict]:
    """代理の出来事を拾う（前回の位置より後）。板と通知へ出し、位置を保存する。"""
    after = int(node.get("agent_events_after") or 0)
    status, body = await call(node, "GET", f"/control/events?after={after}", timeout=10.0)
    if status != 200 or not isinstance(body, dict):
        return []
    events = [e for e in body.get("events") or [] if isinstance(e, dict) and isinstance(e.get("ts"), int)]
    if not events:
        return []
    from app.models_mgmt import node_board

    for ev in events:
        kind = str(ev.get("kind") or "")[:40]
        node_board.emit(node, kind, {k: ev[k] for k in ("reason", "from", "to", "crashes", "app_id", "name", "action", "model", "abnormal",
                                                          "restarts", "available_mb", "lkg", "version") if k in ev},
                        uid=f"node-{node['id']}-{ev['ts']}")
        if kind in ALERT_KINDS or (kind == "agent_start" and ev.get("abnormal")):
            _alert(node, kind, ev)
    await asyncio.to_thread(nodes.remember, node["id"], "agent_events_after", max(e["ts"] for e in events))
    return events


def _alert(node: dict, kind: str, ev: dict) -> None:
    text = ALERT_TEXT.get(kind, "代理が異常で再起動しました")
    detail = "・".join(f"{k}={ev[k]}" for k in ("from", "to", "reason", "action") if ev.get(k))
    row = {"at": ev.get("at") or time.strftime("%Y-%m-%dT%H:%M:%S"), "kind": kind, "text": text, "detail": detail[:200]}
    _recent.setdefault(node["id"], []).append(row)
    _recent[node["id"]] = _recent[node["id"]][-20:]
    _audit_log.warning("audit action=inference_node.alert node=%s event=%s", node["id"], kind)
    try:
        from app.alerts.events import notify_event

        notify_event("node_alert", title=f"{node.get('name') or node['id']}: {text}", body=detail[:120], url="/settings",
                     tag=f"node-{node['id']}-{kind}", permission="settings.manage", cooldown=600)
    except Exception:  # noqa: BLE001 - 通知の失敗で健康確認を止めない
        logger.exception("ノードの異常を通知できませんでした")


def recent_alerts(node_id: str | None = None, within_s: float = 86400) -> list[dict]:
    now = time.time()
    rows = [dict(r, node=n) for n, lst in _recent.items() if node_id in (None, n) for r in lst]
    out = []
    for r in rows:
        try:
            at = time.mktime(time.strptime(r["at"][:19], "%Y-%m-%dT%H:%M:%S"))
        except (ValueError, TypeError):
            at = now
        if now - at <= within_s:
            out.append(r)
    return out


async def after_probe(node: dict, parsed: dict) -> None:
    """健康確認のあと（代理のノードだけ）: 出来事を拾う。ペア済みでなければ何もしない。失敗は握らずログだけ（健康確認は続ける）。"""
    if not paired(node)[0]:
        return
    try:
        await pull_events(node)
        if not parsed.get("busy") and (parsed.get("info") or {}).get("upstream") != "controldeck":      # AONEXIS の機械は、自分で知らせてくる
            _ask_network(node)
    except OpsError as exc:
        logger.info("代理の出来事を拾えませんでした（%s）: %s", node["id"], exc.message[:120])
    except Exception:  # noqa: BLE001
        logger.exception("代理の出来事の取り込みに失敗しました（%s）", node["id"])


NETWORK_EVERY_S, NETWORK_RETRY_S = 86400.0, 3600.0
_network_due: dict[tuple[str, str], float] = {}
_network_asking: set[asyncio.Task] = set()


def _ask_network(node: dict) -> None:
    """代理の機械の MAC・送り先を、健康確認を待たせずに読む（診断の network。1 日に 1 回。宛先を替えたら聞き直す）。"""
    now, key = time.monotonic(), (node["id"], str(node.get("base_url") or ""))
    if now < _network_due.get(key, 0.0):
        return
    _network_due[key] = now + NETWORK_RETRY_S
    task = asyncio.get_running_loop().create_task(_learn_network(node, key), name="node-network")
    _network_asking.add(task)
    task.add_done_callback(_network_asking.discard)


async def _learn_network(node: dict, key: tuple[str, str]) -> None:
    try:
        status, body = await call(node, "GET", "/diag", timeout=40.0)
        if status == 200 and isinstance(body, dict):
            from app.models_mgmt import node_pair

            await asyncio.to_thread(node_pair.learn, node["id"], body.get("network"), key[1])
        if status in (200, 401, 403, 404):              # 診断を見せない役割の鍵・古い代理にも、何度も聞かない
            _network_due[key] = time.monotonic() + NETWORK_EVERY_S
    except OpsError as exc:
        logger.info("代理のネットワークを読めませんでした（%s）: %s", node["id"], exc.message[:120])
    except Exception:  # noqa: BLE001
        logger.exception("代理のネットワークの取り込みに失敗しました（%s）", node["id"])


# ---------------------------------------------------------------- 使われていないときの自動の眠り（既定は切）
def idle_wait(node_id: str) -> list[str]:
    """自動で止めるのを待っている理由。無ければ、前に止めようとして断られた理由（画面に出す。どちらも無ければ空）。"""
    return list(_idle_wait.get(node_id) or _idle_refused.get(node_id) or [])


async def in_use(node: dict, action: str) -> list[str]:
    """相手の機械がいま使われている理由（空なら止めてよい）。後ろに AONEXIS がいる機械（upstream=controldeck）は、本体に聞く（node_status.in_use）。
    代理だけの機械（ゲーム用 PC など）は、眠らせる前に代理が自分で断る（ゲーム中・配信中・推論中）。電源を切ると作業が消えるので、答えが無い機械では切らない。"""
    st = nodes.state(node["id"])
    if (st.fetch or {}).get("running"):
        return ["モデルの取得中"]
    direct = await asyncio.to_thread(lent_power, node)
    if direct or (st.info or {}).get("upstream") == "controldeck":
        status, body = await _own_words(node) if direct else await call(node, "GET", "/v1/node", timeout=IDLE_ASK_TIMEOUT_S)
        reasons = body.get("in_use") if status == 200 and isinstance(body, dict) else None
        if action == "poweroff" and isinstance(reasons, list) and isinstance(body.get("left_open"), list):      # 眠りでは残るが、電源を切ると消える物
            reasons = reasons + body["left_open"]
        return [str(r)[:200] for r in reasons][:8] if isinstance(reasons, list) else ["使用中かを確かめられません（相手の AONEXIS が古いか、応答しません）"]
    return ["使用中かを知らせてこない機械なので、電源は自動で切りません（眠らせる方は選べます）"] if action == "poweroff" else []


async def _own_words(node: dict) -> tuple[int, Any]:
    base = nodes.base_of(node)
    async with nodes.http_client(node, base) as client:
        return (await nodes._get(client, f"{base}/node", nodes.auth_headers(node), IDLE_ASK_TIMEOUT_S))[:2]  # noqa: SLF001


def rest_view(node_id: str) -> dict | None:
    """見張りの最後の判断（画面の札。見張っていない機械は None）。"""
    rest = _rest.get(node_id)
    return rest and {"count": rest.count, "limit": policy.DAILY_LIMIT, "wait_min": rest.wait_min, "left_min": -(-int(rest.left_s) // 60), "reason": rest.reason}


def _seen(node: dict, every: float) -> None:
    """最後に答えた時刻を機械の覚えに残す（再起動の後も「最後に見た時刻」を言うため）。起きている間は every 秒に 1 回だけ書く。"""
    at = nodes.state(node["id"]).answered_at
    if at - float(node.get("seen_at") or 0) >= every:
        nodes.remember(node["id"], "seen_at", round(at, 1))


def _note_up() -> None:
    """健康確認の結果から、頼んだとおりに止まったかを確かめ、起きている機械を見つけた時刻を持つ。この機械が起こしたのでなければ「起きていた」と記録する（人が電源を入れた回）。"""
    from app.models_mgmt import node_wake

    now = time.monotonic()
    for node in nodes.list_nodes():
        st, node_id = nodes.state(node["id"]), node["id"]
        if not (st.healthy or st.busy):
            _up_since.pop(node_id, None)
            if st.healthy is False:                         # None は、まだ確かめ終わっていない
                went_down(node_id)
                _seen(node, 1.0)
            continue
        _still_up(node_id)
        _seen(node, SEEN_KEEP_S)
        if node.get("wake_fails"):                          # 起きているのを見た。前に起こせなかったことは、次に眠ったときに起こさない理由にしない
            node_wake.forget_failures(node_id)
        if node_id not in _up_since:
            _up_since[node_id] = now
            log = node.get("power_log") or []
            if log and log[-1].get("what") == "sleep" or not log and (node.get("power") or {}).get("idle_action") in ("suspend", "poweroff"):
                log_power(node_id, "up", "other")


def idle_watched() -> list[dict]:
    """自動で止めてよいかを見張るノード: power.idle_action が眠らせる・電源を切る・起こせる（wol・homehub）・ペア済みの代理か、
    電源を任せてくれた AONEXIS・起きていて busy でない・推論なし。
    外れたノードは、数えていた時間と画面の理由を消す（起きてから・使い終わってから数え直す）。"""
    out = []
    for node in nodes.list_nodes():
        try:
            power = nodes.normalize_power(None, node.get("power"))
        except nodes.NodeError:                             # 保存した値が検査に通らない機械は見張らない（ほかの機械は続ける）
            continue
        watched = node.get("enabled", True) and power["idle_action"] != "none" and nodes.can_wake(power) and (
            is_agent(node) and paired(node)[0] or lent_power(node))
        if watched:
            view = nodes.view(node)
            watched = view["status"] == "up" and not nodes.state(node["id"]).inflight and not view["slots_busy"]
        if watched:
            out.append(node)
        else:
            _idle_since.pop(node["id"], None)
            _idle_wait.pop(node["id"], None)
            _idle_refused.pop(node["id"], None)
            _rest.pop(node["id"], None)
    return out


async def _idle_one(node: dict) -> None:
    """見張りの 1 回（健康確認のたび）。使われている理由があれば数え直し、無いまま待ち時間がたったら止める。
    時間がたった瞬間に 1 回だけ聞くと、使い終わった直後の機械を切ってしまう。
    待ち時間は idle_suspend_min を元に、起きてからの時間と、この 24 時間に止めた回数で延びる（power/policy.py。機械を傷めないため）。"""
    node_id, setting = node["id"], nodes.normalize_power(None, node.get("power"))
    action = setting["idle_action"]
    try:
        from app.models_mgmt import node_status
        from app.standby import link as standby_link

        if standby_link.sending_to(node_id):               # 控えへ写している間は、使っていない時間を数え直さずに待つ
            return
        waiting = await in_use(node, action)
        now = time.monotonic()
        if waiting:
            _idle_wait[node_id], _idle_since[node_id] = waiting, now
            return
        unused = _idle_since.setdefault(node_id, now)
        waiting = await asyncio.to_thread(node_status.booked_for, node_id)
        if waiting:                                        # すぐ後に使うかもしれない。使っていない時間は数え続ける（予約がくり返しても、過ぎれば眠れる）
            _idle_wait[node_id] = waiting
            return
        _idle_wait.pop(node_id, None)
        rest = _rest[node_id] = policy.decide(
            _clock(), base_min=setting["idle_suspend_min"], log=(nodes.get(node_id) or node).get("power_log"),
            idle_s=now - max(nodes.state(node_id).last_used, unused), up_s=now - _up_since.get(node_id, now),
            reports_use=await asyncio.to_thread(reports_use, node))
        if not rest.sleep:
            if not rest.left_s:                             # 待っても止めない（回数の上限・人が起こした機械）。理由を画面に残す
                _idle_wait[node_id] = [rest.reason]
            return
        _idle_refused.pop(node_id, None)
        if standby_link.before_sleep(node_id):             # 眠らせる前に、控えへ 1 回写す（失敗しても、次は眠らせる）
            return
        try:
            await power(node, action, force=False, by="auto")
        except OpsError as exc:                             # 断られた（ゲーム中・代理の設定で切ってある など）。次に試すまで画面に残す
            _idle_refused[node_id] = [exc.message[:200]]
            raise
        _idle_since.pop(node_id, None)
        logger.info("使われていないので、止めるよう頼みました（%s）: %s", action, node_id)
    except OpsError as exc:                                 # 届かない・断られた。また idle_suspend_min 待つ
        _idle_wait[node_id], _idle_since[node_id] = [exc.message[:200]], time.monotonic()
        logger.info("自動で止めるのを断られました（%s）: %s", node_id, exc.message[:120])
    except Exception:  # noqa: BLE001 - 1 台の失敗で、ほかの機械の見張りと健康確認を止めない
        _idle_since[node_id] = time.monotonic()
        logger.exception("自動で止める見張りに失敗しました（%s）", node_id)


async def idle_tick() -> None:
    from app.addons import wants

    await asyncio.to_thread(_note_up)
    await wants.tick()                                      # Add-on の頼みで、計算する機械を起こす
    await asyncio.gather(*(_idle_one(node) for node in idle_watched()))


def reset() -> None:
    _recent.clear()
    _idle_since.clear()
    _idle_wait.clear()
    _idle_refused.clear()
    _up_since.clear()
    _rest.clear()


def _json(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False)
