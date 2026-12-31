"""LLMランタイムを共通形式で検出するproviderカタログ。"""
from __future__ import annotations

import asyncio
import logging
from urllib.parse import urlsplit

import httpx

from app.http_tls import shared_ssl_context
from app.models_mgmt.container_runtime import MODULE_RUNTIMES

logger = logging.getLogger(__name__)

_KNOWN_LOCAL = {
    8080: ("llama.cpp", "llama.cpp"),
    1234: ("lm-studio", "LM Studio"),
    8000: ("openai-compatible", "OpenAI互換"),
    5001: ("openai-compatible", "OpenAI互換"),
}


def capabilities(kind: str, *, managed: bool, available: bool = True) -> list[str]:
    generation = ["chat", "stream", "cancel"] if available else []
    if managed and kind == "maya-s":
        # Model lifecycle is administered only through the explicit, authenticated
        # feature prepare/start/stop endpoints (with GPU conflict checks).
        return generation + ["list", "health"]
    if managed and kind in ("llama.cpp", "strata", *MODULE_RUNTIMES):
        return generation + ["list", "load", "unload", "delete", "configure", "health", "start", "stop"]
    return generation + ["list"]


def _openai_base(url: str) -> str:
    base = url.rstrip("/")
    return base if base.endswith("/v1") else base + "/v1"


def _provider_id(kind: str, base_url: str, *, managed: bool) -> str:
    parsed = urlsplit(base_url)
    host = parsed.hostname or "unknown"
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    return kind if managed and kind in ("llama.cpp", "strata", "maya-s", *MODULE_RUNTIMES) else f"{kind}-{host}-{port}"


# ゲートウェイへ集約するローカルランタイム。個別ポートを候補から外す判定に使う。
GATEWAY_RUNTIMES = ("llama.cpp", "strata", "maya-s", *MODULE_RUNTIMES)


async def _candidates() -> list[dict]:
    from app.models_mgmt import llama, strata, strata_gateway, maya_s, mlx, radiance, sly_radiance, splash

    candidates: dict[str, dict] = {}

    def add(base_url: str, kind: str, name: str, *, managed: bool = False,
            installed: bool | None = None, experimental: bool = False) -> None:
        base = _openai_base(base_url)
        current = candidates.get(base, {})
        effective_managed = managed or current.get("managed", False)
        effective_kind = current.get("provider", kind) if current.get("managed") else kind
        candidates[base] = {
            "id": _provider_id(effective_kind, base, managed=effective_managed),
            "provider": effective_kind, "name": current.get("name", name) if current.get("managed") else name,
            "base_url": base, "managed": effective_managed,
            "installed": installed if installed is not None else current.get("installed"),
            "experimental": experimental or current.get("experimental", False),
        }

    # systemctl の subprocess を呼ぶので event loop の外で走らせる
    llama_status = await asyncio.to_thread(llama.runtime_status)
    if llama_status.get("base_url"):
        add(str(llama_status["base_url"]), "llama.cpp", "llama.cpp", managed=True,
            installed=bool(llama_status.get("installed")), experimental=True)
    else:
        port = int(llama_status.get("port") or 8080)
        add(f"http://127.0.0.1:{port}", "llama.cpp", "llama.cpp", managed=True,
            installed=False, experimental=True)
    # エンドポイント（=port）が独立したOpenAI endpoint。1エンドポイントに複数モデルを
    # 束ねられるため、base_urlをキーにすると同居モデルが1件へ潰れる。エンドポイント単位で
    # 1候補を作り、所属aliasは後段でmodelsとして列挙する。
    # embedding/rerankerはチャット先ではないため候補に出さない。
    endpoint_members: dict[str, list[str]] = {}
    for instance in llama_status.get("instances", []):
        if str(instance.get("role", "llm")) != "llm":
            continue
        base = _openai_base(
            str(instance.get("base_url") or f"http://127.0.0.1:{instance.get('port', 8080)}")
        )
        endpoint_members.setdefault(base, []).append(str(instance.get("alias")))
    for base, aliases in endpoint_members.items():
        label = aliases[0] if len(aliases) == 1 else f"{aliases[0]} ほか{len(aliases) - 1}件"
        add(base, "llama.cpp-instance", f"llama.cpp · {label}",
            installed=bool(llama_status.get("installed")), experimental=True)
        candidates[base]["aliases"] = aliases

    # Strata is opt-in: only installed, ControlDeck-registered models appear here.
    if await asyncio.to_thread(strata.installed):
        strata_instances = await asyncio.to_thread(strata_gateway.list_instances)
        if strata_instances:
            first = strata_instances[0]
            add(first["base_url"], "strata", "Strata", managed=True,
                installed=True, experimental=True)
            candidates[_openai_base(first["base_url"])]["aliases"] = [
                str(instance["alias"]) for instance in strata_instances
            ]

    # Maya-S is listed only after explicit HIP preparation. Never start it on discovery.
    if await asyncio.to_thread(maya_s.installed):
        maya_items = await asyncio.to_thread(maya_s.list_instances)
        if maya_items:
            first = maya_items[0]
            add(first["base_url"], "maya-s", "Maya", managed=True,
                installed=True, experimental=True)
            candidates[_openai_base(first["base_url"])]["aliases"] = [str(i["alias"]) for i in maya_items]

    # Radiance / Sly-Radiance / MLX / Splash: one server per registered model; list them under one provider like Strata.
    for module, kind, label in ((radiance, "radiance", "Radiance"), (sly_radiance, "sly-radiance", "Sly-Radiance"),
                                (mlx, "mlx", "MLX"), (splash, "splash", "Splash")):
        if await asyncio.to_thread(module.installed):
            container_items = await asyncio.to_thread(module.list_instances)
            if container_items:
                first = container_items[0]
                add(first["base_url"], kind, label, managed=True, installed=True, experimental=True)
                candidates[_openai_base(first["base_url"])]["aliases"] = [str(i["alias"]) for i in container_items]

    for port, (kind, name) in _KNOWN_LOCAL.items():
        add(f"http://127.0.0.1:{port}", kind, name)

    try:
        from app.applications import service as apps
        from app.database import SessionLocal
        from app.models import ManagedApplication

        def managed_ports() -> set[int]:
            db = SessionLocal()
            try:
                found: set[int] = set()
                for app in db.query(ManagedApplication).all():
                    found.update(apps.runtime_info(app).listening_ports or [])
                return found
            finally:
                db.close()

        for port in await asyncio.to_thread(managed_ports):
            add(f"http://127.0.0.1:{port}", "openai-compatible", "管理アプリ")
    except Exception:
        logger.exception("failed to collect managed application ports for LLM discovery")

    return list(candidates.values())


def _gateway_candidate() -> dict | None:
    """ControlDeck ゲートウェイ自身を接続先候補にする。

    llama.cpp の各ポートを直接指す代わりにこの1アドレスへ集約すると、モデル解決・
    オンデマンド起動・KVの受け入れ制御がゲートウェイ側の規則へ一元化され、OpenCode
    などの外部クライアントと内部のチャットが同じ経路を通る。
    自ポート宛のため疎通確認はせず、登録済みLLMをそのままモデル一覧として返す。
    """
    from app.models_mgmt import gateway, local_llm, nodes

    models = [str(i["alias"]) for i in local_llm.llm_instances()]
    # 手元の別の機械（ノード）だけが持つモデルも、この機械のモデルの後ろに並べる（ゲートウェイがそのノードへ振る）。眠っていて起こせる物も残す。
    models += [m for m in nodes.hand_models(asleep=True) if m not in models]
    external = _external_models()
    if not models and not external:
        return None
    # 先頭は仮想モデル。どれを使うかをControlDeckに任せると、停止中の別モデルを
    # 起こさずに済む（起動中があればそれを使う）。
    models = [gateway.AUTO_MODEL, *models] if models else []
    return {
        "id": "control-deck-gateway", "provider": "control-deck-gateway",
        "name": "AONEXIS ゲートウェイ", "base_url": gateway.base_url(),
        "managed": True, "installed": True, "experimental": False,
        # 外部のフロンティアモデルはローカルの後ろに並べ、画面が見分けられるよう別に名前を渡す。
        "available": True, "models": [*models, *(item["id"] for item in external)], "gateway": True,
        "external_models": external,
        # 画面が「Models の選択が変わった」ことに気づくための値。ゲートウェイの
        # アドレスはランタイムを変えても同じなので、アドレスだけでは追従できない。
        "selected_runtime": _selected_runtime(),
        "capabilities": capabilities("control-deck-gateway", managed=True),
    }


def _external_models() -> list[dict]:
    """AI アシスタントが選べる外部モデル（利用者が送信を許可したときだけ）。"""
    try:
        from app.models_mgmt import cloud

        return [{"id": item["id"], "name": item["name"], "provider": item["provider"]}
                for item in cloud.models_for("assistant")]
    except Exception:  # noqa: BLE001 - 外部モデルの都合でローカルの一覧を止めない
        logger.exception("外部モデルの一覧を読めませんでした")
        return []


def _selected_runtime() -> str:
    from app.models_mgmt.runtime_policy import get_policy

    try:
        return str(get_policy().selected_runtime)
    except Exception:
        return "llama.cpp"


async def list_providers(*, include_unavailable: bool = True, exclude_port: int | None = None,
                         include_gateway: bool = False) -> list[dict]:
    """候補の `/v1/models` を並列確認し、共通provider形式で返す。

    ⚙️で選択中のruntimeには selected=true を付け、チャット等の既定接続先が
    ランタイム選択に追従できるようにする。選択中のmanaged providerは停止中でも
    一覧へ残す（llama.cppは生成時にオンデマンド起動されるため選択肢として有効）。
    接続先を選ぶ用途では include_gateway=True を渡す。llama.cpp運用時は個別ポートを
    ゲートウェイへ集約し、全クライアントの接続先を1つの管理アドレスへ揃える。
    """
    candidates = await _candidates()
    selected_runtime = _selected_runtime()
    # llama.cpp運用時の既定接続先はゲートウェイ。個別ポートも選べるよう一覧には残す。
    # モデル管理画面のようにランタイム自体を扱う用途では出さない（保有モデルはllama.cpp側）。
    # 登録モデルと外部モデルの設定はファイルから読む。event loop を止めないよう thread へ出す。
    gateway_item = (await asyncio.to_thread(_gateway_candidate)
                    if include_gateway and selected_runtime in GATEWAY_RUNTIMES else None)
    for item in candidates:
        item["selected"] = (
            gateway_item is None
            and bool(item.get("managed"))
            and item.get("provider") == selected_runtime
        )

    async def probe(item: dict) -> dict | None:
        parsed = urlsplit(item["base_url"])
        if exclude_port and parsed.hostname in ("127.0.0.1", "localhost", "::1") and parsed.port == exclude_port:
            return None
        try:
            async with httpx.AsyncClient(timeout=1.5, verify=shared_ssl_context()) as client:
                response = await client.get(item["base_url"] + "/models")
            if response.status_code != 200:
                raise httpx.HTTPStatusError("unexpected status", request=response.request, response=response)
            payload = response.json()
            models = [m.get("id", "") for m in payload.get("data", []) if isinstance(m, dict)]
            return {**item, "available": True, "models": [m for m in models if m][:50],
                    "capabilities": capabilities(item["provider"], managed=item["managed"])}
        except (httpx.HTTPError, ValueError, TypeError):
            if item.get("managed") and (include_unavailable or item.get("selected")):
                models: list[str] = []
                if item.get("provider") in GATEWAY_RUNTIMES:
                    # 停止中でも登録済みaliasを提示する（起動時のモデル名になる）
                    from app.models_mgmt import local_llm

                    models = [str(inst["alias"])
                              for inst in await asyncio.to_thread(local_llm.list_instances, runtime=str(item["provider"]))]
                # エンドポイント候補は、そこに束ねた全モデルを選択肢として出す。
                models = item.get("aliases") or models
                return {**item, "available": False, "models": models,
                        "capabilities": capabilities(item["provider"], managed=item["managed"], available=False)}
            return None

    results = await asyncio.gather(*(probe(item) for item in candidates))
    found = [item for item in results if item is not None]
    if gateway_item is not None:
        # llama.cpp の個別ポートはゲートウェイへ集約する。同じモデルが接続先違いで
        # 二重に並ぶと、どちらを選んだかでモデル解決も受け入れ制御も変わってしまう。
        found = [item for item in found
                 if not str(item.get("provider") or "").startswith(GATEWAY_RUNTIMES)]
        gateway_item["selected"] = True
        found.append(gateway_item)
    elif include_gateway:
        # ゲートウェイを既定にしないときも、外部モデルの入口はゲートウェイだけ。
        # 既定の接続先（selected）は変えず、選択肢として足す。
        external = await asyncio.to_thread(_external_models)
        if external:
            from app.models_mgmt import gateway

            found.append({
                "id": "control-deck-gateway", "provider": "control-deck-gateway",
                "name": "AONEXIS ゲートウェイ（外部モデル）", "base_url": gateway.base_url(),
                "managed": True, "installed": True, "experimental": False, "available": True,
                "models": [item["id"] for item in external], "gateway": True, "selected": False,
                "external_models": external, "selected_runtime": selected_runtime,
                "capabilities": capabilities("control-deck-gateway", managed=True),
            })
    return sorted(found,
                  key=lambda x: (not x.get("selected"), not x["managed"], x["name"], x["base_url"]))
