"""`./deck.sh node <名前> <操作>` の中身（メインサーバーのターミナルから、ペア済みのノードの代理を操作する）。

この機械の ControlDeck と同じ設定（data の nodes.json・暗号の鍵）を読み、Web の API と同じ部品（node_ops・node_wake）を呼ぶ。
操作は監査に残す（利用者名は cli）。鍵の値は出さない。--json で機械の読みやすい形にする（自動化用）。

  ./deck.sh node list [--json]
  ./deck.sh node <名前> status|diag|wake|suspend|poweroff|reboot [--force]|logs [--source agent|server|audit|events|starts] [--lines N]
  ./deck.sh node <名前> deploy [--version X] [--dev] [--allow-bad]|rollback
  ./deck.sh node <名前> models [list|add <名前> <ファイル> [--ctx N] [--ngl N]|remove <名前> [--delete-file]|load <名前>|unload]
  ./deck.sh node <名前> mode api-first|normal   （段 3。設計だけ: docs/design-machine-roles.md「API サーバー優先の動き方」）
"""
from __future__ import annotations

import asyncio
import json
import sys
from typing import Any

from app.models_mgmt import node_ops, node_wake, nodes

USAGE = __doc__.split("\n\n", 2)[2] if __doc__ else ""


def _find(name: str) -> dict:
    rows = nodes.list_nodes()
    node = next((n for n in rows if n["id"] == name), None) or next((n for n in rows if n.get("name") == name), None)
    if node is None:
        raise SystemExit(f"ノードがありません: {name}（./deck.sh node list）")
    return node


def _audit(action: str, node_id: str, result: str = "success", metadata: dict | None = None) -> None:
    try:
        from app.audit import service as audit
        from app.database import SessionLocal

        with SessionLocal() as db:
            audit.record(db, action, username="cli", resource_type="inference_node", resource_id=node_id, result=result,
                         metadata=metadata or {})
    except Exception:  # noqa: BLE001 - 監査の DB が無い環境（試験）でも操作の結果は返す
        pass


def _opt(args: list[str], name: str, default: Any = None) -> Any:
    if name in args:
        i = args.index(name)
        val = args[i + 1] if i + 1 < len(args) else default
        del args[i:i + 2]
        return val
    return default


def _flag(args: list[str], name: str) -> bool:
    if name in args:
        args.remove(name)
        return True
    return False


async def run(argv: list[str]) -> tuple[int, Any]:
    args = list(argv)
    as_json = _flag(args, "--json")
    if not args or args[0] in ("-h", "--help", "help"):
        return 2, USAGE
    if args[0] == "list":
        return 0, [{k: v for k, v in nodes.view(n).items() if k in ("id", "name", "kind", "status", "effective_trust", "remote", "power")}
                   for n in nodes.list_nodes()]
    node = _find(args.pop(0))
    op = args.pop(0) if args else "status"
    nid = node["id"]
    try:
        if op == "status":
            await nodes.probe(node)
            return 0, nodes.view(nodes.get(nid) or node)
        if op == "diag":
            return 0, {"diag": await node_ops.diag(node), "alerts": node_ops.recent_alerts(nid)}
        if op == "wake":
            node_wake.target_of(node)
            _audit("inference_node.wake", nid)
            return 0, await node_wake.wake(node)
        if op in node_ops.POWER_ACTIONS:
            force = _flag(args, "--force")
            res = await node_ops.power(node, op, force)
            _audit("inference_node.power", nid, metadata={"action": op, "force": force})
            return 0, res
        if op == "logs":
            return 0, await node_ops.logs(node, _opt(args, "--source", "agent"), int(_opt(args, "--lines", "200")))
        if op == "deploy":
            version, dev, allow_bad = _opt(args, "--version"), _flag(args, "--dev"), _flag(args, "--allow-bad")
            res = await node_ops.update(node, version, dev, allow_bad)
            _audit("inference_node.agent_update", nid, metadata={"version": res.get("sent_version"), "dev": dev})
            return 0, res
        if op == "rollback":
            res = await node_ops.rollback(node)
            _audit("inference_node.agent_rollback", nid)
            return 0, res
        if op == "models":
            sub = args.pop(0) if args else "list"
            if sub == "list":
                return 0, await node_ops.models(node, "list")
            if sub == "add":
                if len(args) < 2:
                    return 2, "使い方: models add <名前> <models_dir の中の *.gguf> [--ctx N] [--ngl N] [--parallel N]"
                body = {"alias": args[0], "file": args[1]}
                for key in ("ctx", "ngl", "parallel"):
                    v = _opt(args, f"--{key}")
                    if v is not None:
                        body[key] = int(v)
            elif sub == "remove":
                if not args:
                    return 2, "使い方: models remove <名前> [--delete-file]"
                body = {"alias": args[0], "delete_file": _flag(args, "--delete-file")}
            elif sub == "load":
                if not args:
                    return 2, "使い方: models load <名前>"
                body = {"model": args[0]}
            elif sub == "unload":
                body = {}
            else:
                return 2, "models は list・add・remove・load・unload のどれかです"
            res = await node_ops.models(node, sub, body)
            _audit(f"inference_node.models_{sub}", nid, metadata={"model": body.get("alias") or body.get("model") or ""})
            return 0, res
        if op == "mode":
            return 3, ("API サーバー優先の動き方（gamescope を合図まで起こさない）は段 3 の設計だけで、まだ作っていません。"
                       "設計と危うさは docs/design-machine-roles.md「API サーバー優先の動き方」")
    except node_ops.OpsError as exc:
        _audit(f"inference_node.{op}", nid, "denied", {"reason": exc.code or exc.message[:100]})
        return 1, {"error": exc.message, "code": exc.code}
    except node_wake.WakeError as exc:
        return 1, {"error": str(exc), "code": "wake"}
    _ = as_json
    return 2, f"知らない操作です: {op}\n{USAGE}"


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    as_json = "--json" in args
    code, out = asyncio.run(run(args))
    if isinstance(out, str):
        print(out, file=sys.stderr if code else sys.stdout)
    elif as_json:
        print(json.dumps(out, ensure_ascii=False))
    else:
        print(json.dumps(out, ensure_ascii=False, indent=2))
    return code


if __name__ == "__main__":
    sys.exit(main())
