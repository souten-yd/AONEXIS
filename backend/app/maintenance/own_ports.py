"""この機械の中で AONEXIS が使う番号（port）の一覧。箱の中の処理に、待ち受けを横取りさせないために使う（macOS）。

Linux の箱は 127.0.0.1 が別なので要らない。番号を決めている所（設定・ランタイムの登録・アプリの登録）を読むだけで、ここに台帳は持たない。
"""
from __future__ import annotations

import os
from urllib.parse import urlsplit


def _local_port(url: str) -> int:
    parts = urlsplit(url or "")
    return (parts.port or 0) if parts.hostname in ("127.0.0.1", "localhost", "::1") else 0


def own_ports() -> set[int]:
    from app.addons import registry
    from app.config import get_config
    from app.database import engine
    from app.integrations.opencode import chat_server, provider
    from app.maintenance import cli_box, devices, sandbox
    from app.model_share import settings as model_share
    from app.models import ManagedApplication
    from app.models_mgmt import local_llm, node_pair, nodes
    from app.news import hub_discovery
    from app.remote_desktop import guacd
    from app.workflows import searxng

    config = get_config()
    ports = {config.server.port, int(os.environ.get("CONTROL_DECK_PORT") or 0), model_share.load().port, node_pair.PAIR_PORT, hub_discovery.HUB_PORT,
             guacd.GUACD_DEFAULT_PORT, devices.ADB_PORT, _local_port(searxng.DEFAULT_URL), _local_port(provider.get_settings()["base_url"])}
    ports |= local_llm.endpoint_ports() | {_local_port(str(node.get("base_url") or "")) for node in nodes.list_nodes()}
    ports |= {_local_port(manifest.runtime.base_url) for manifest, _ in registry.manifests(local=True)}        # add-on へは鍵を付けて送る
    ports |= _registered_apps(engine, ManagedApplication)
    for base, span in ((sandbox.MIRROR_PORT_BASE, sandbox.MIRROR_PORT_SPAN), (sandbox.GATEWAY_PORT_BASE, sandbox.GATEWAY_PORT_SPAN),
                       (sandbox.SERVE_PORT_BASE, sandbox.SERVE_PORT_SPAN), (chat_server.PORT_BASE, chat_server.PORT_SPAN),
                       (cli_box.ASSISTANT_PORT_BASE, cli_box.ASSISTANT_PORT_SPAN)):       # 中継・会話サーバー・作業場の公開
        ports |= set(range(base, base + span))
    return {port for port in ports if 0 < port < 65536}


def _registered_apps(engine, table) -> set[int]:
    from sqlalchemy import inspect, select

    if not inspect(engine).has_table(table.__tablename__):       # まだ作っていない DB
        return set()
    with engine.connect() as connection:
        return {int(port) for port in connection.scalars(select(table.web_port).where(table.web_port.is_not(None)))}
