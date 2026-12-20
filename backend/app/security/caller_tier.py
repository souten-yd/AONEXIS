"""呼び手の区分（唯一の源）。「この呼び手は手元か外か」はここだけが決める。

利用者の決まり（2026-12-20）: ローカルの LLM（この PC と home_lan の推論の機械）は資料を無制限に引ける。外部のモデル
（cloud:・RunPod などの VPS・手元と確認できない機械・クラウドの CLI の担い手）は守る資料を引けない。
- tier_of_target(base_url, model): LLM の接続先 → ``local`` | ``external``（解決できない・分からないものは external＝守る側）。
- tier_of_actor(kind): 呼び手の種類 → ``human`` | ``local`` | ``external``。
- 資料の関所（knowledge/access_gate）は consumer（human / local / cloud）ではなくこの区分で判定する。
  旧 consumer 語彙との対応は ``tier_of_consumer``（cloud は external の旧名）。
既存の「ローカルか」の判定（chat_local.registered・offline.is_local_endpoint・context.is_local_model・access_gate.is_local_endpoint・
runtime_provider._hand_http）は、この関数を呼ぶ窓口にする。
"""
from __future__ import annotations

HUMAN, LOCAL, EXTERNAL = "human", "local", "external"
TIERS = (HUMAN, LOCAL, EXTERNAL)

# 呼び手の種類（actor）→ 区分。モデルの接続先が分かる呼び手は tier_of_target を使う。
ACTORS: dict[str, str] = {
    "human": HUMAN,                 # 画面（Knowledge の検索・資料の閲覧）
    "local_model": LOCAL,           # ローカルのモデルの担い手
    "external_model": EXTERNAL,     # cloud: ・RunPod の担い手
    "mcp_external": EXTERNAL,       # MCP の外部の呼び手（相手のモデルは分からない）
    "nexarch_cli": EXTERNAL,        # Nexarch のクラウドの CLI の担い手（Claude・Codex・Gemini・Grok）
    "nexarch_local": LOCAL,         # 箱の中でもモデルがローカルのもの
}

_CONSUMER = {"human": HUMAN, "local": LOCAL, "cloud": EXTERNAL, "external": EXTERNAL}


def tier_of_consumer(consumer: str) -> str:
    """旧 consumer（human / local / cloud）→ 区分。知らない値は external（守る側）。"""
    return _CONSUMER.get(str(consumer or ""), EXTERNAL)


def consumer_of_tier(tier: str) -> str:
    return {HUMAN: "human", LOCAL: "local"}.get(tier, "cloud")


def tier_of_actor(kind: str) -> str:
    return ACTORS.get(str(kind or ""), EXTERNAL)


def tier_of_target(base_url: str, model: str) -> str:
    """LLM の接続先の区分。local＝この PC のループバックのランタイム、または手元と確認できたノード（home_lan＝鍵あり・暗号化・
    利用者が明示。models_mgmt/nodes.is_hand）。external＝cloud:・RunPod・手元と確認できない機械・外部 URL・解決できないもの。"""
    from fastapi import HTTPException

    from app.models_mgmt import gateway, nodes, runtime_provider

    if str(model or "").startswith("cloud:"):
        return EXTERNAL
    try:
        url, name = runtime_provider.resolve_target(base_url, model)
    except HTTPException:
        return EXTERNAL
    except Exception:  # noqa: BLE001 - 解決できないものは守る側
        return EXTERNAL
    if str(name or "").startswith("cloud:"):
        return EXTERNAL
    if gateway.is_gateway_url(url):
        # 解決しても自分のゲートウェイを指すのは、別の機械のノードだけが持つモデル。手元のノードだけが持つときだけ local
        return LOCAL if name and nodes.hand_serves(str(name)) else EXTERNAL
    try:
        return LOCAL if runtime_provider._hand_http(url) else EXTERNAL
    except Exception:  # noqa: BLE001
        return EXTERNAL


def is_local_target(base_url: str, model: str) -> bool:
    return tier_of_target(base_url, model) == LOCAL


def tier_of_endpoint(base_url: str, model: str = "") -> str:
    """解決せずに、宛先の URL だけで見る区分（埋め込み・並べ直しなど、モデルの名前をゲートウェイで解決しない呼び出し用）。
    cloud: は外部。loopback の http（ポートあり）か、手元と確認できたノードの URL は local。ほかは external。"""
    from app.models_mgmt import runtime_provider

    if str(model or "").startswith("cloud:"):
        return EXTERNAL
    try:
        return LOCAL if runtime_provider._hand_http(base_url) else EXTERNAL
    except Exception:  # noqa: BLE001
        return EXTERNAL
