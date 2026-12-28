"""呼び手の区分（唯一の源）。「この呼び手は手元か外か」はここだけが決める。

利用者の決まり（2026-12-20）: ローカルの LLM（この PC と home_lan の推論の機械）は資料を無制限に引ける。外部のモデル
（cloud:・RunPod などの VPS・手元と確認できない機械・クラウドの CLI の担い手）は守る資料を引けない。
- tier_of_target(base_url, model): LLM の接続先 → ``local`` | ``external``（解決できない・分からないものは external＝守る側）。
- tier_of_actor(kind): 呼び手の種類 → ``human`` | ``local`` | ``external``。
- 資料の関所（knowledge/access_gate）は consumer（human / local / cloud）ではなくこの区分で判定する。
  旧 consumer 語彙との対応は ``tier_of_consumer``（cloud は external の旧名）。
- hand_url / leaves_machine: 宛先の URL の区分（LLM の出口 runtime_provider.check_destination もこれを使う）。
- outside_model(model): 接続先の URL を持たないモデルの名前（OpenCode の Zen・Go、cloud:、RunPod）が外部か。Nexarch の閉じたチームが使う。
- registered / serving / require_local_choice / local_target: 実行元の本人確認と、手元の行き先への差し替え。中身は chat_local・offline に
  あり、**各所はここだけを呼ぶ**（`./deck.sh route-verify` の knowledge-gate:judge-exception が、直に呼ぶ所を不合格にする）。
"""
from __future__ import annotations

import ipaddress
from urllib.parse import urlsplit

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

    from app.models_mgmt import gateway, runtime_provider, usage_placement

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
        # 解決しても自分のゲートウェイを指すのは、別の機械のノードだけが持つモデルか、用途の割り当てが別の機械を指すとき。行き先が全部手元のときだけ local
        return LOCAL if name and usage_placement.stays_in_hand(str(name)) else EXTERNAL
    try:
        return LOCAL if hand_url(url) else EXTERNAL
    except Exception:  # noqa: BLE001
        return EXTERNAL


def is_local_target(base_url: str, model: str) -> bool:
    return tier_of_target(base_url, model) == LOCAL


def tier_of_endpoint(base_url: str, model: str = "") -> str:
    """解決せずに、宛先の URL だけで見る区分（埋め込み・並べ直しなど、モデルの名前をゲートウェイで解決しない呼び出し用）。
    cloud: は外部。loopback の http（ポートあり）か、手元と確認できたノードの URL は local。ほかは external。"""
    if str(model or "").startswith("cloud:"):
        return EXTERNAL
    try:
        return LOCAL if hand_url(base_url) else EXTERNAL
    except Exception:  # noqa: BLE001
        return EXTERNAL


# ---- 宛先の URL の区分（LLM の出口の検査と、上の区分が同じものを使う） ----

def _loopback_http(base_url: str) -> bool:
    """http の loopback（ポートあり・資格情報・クエリなし）か。機密・ローカル専用の要求の宛先の条件。"""
    try:
        url = urlsplit(base_url)
        return not (url.scheme != "http" or not ipaddress.ip_address(url.hostname or "").is_loopback
                    or not url.port or url.username or url.password or url.query or url.fragment)
    except ValueError:
        return False


def hand_url(base_url: str) -> bool:
    """機密・ローカル専用の要求の宛先として通してよいか: loopback、または登録済みで手元の条件を満たすノード
    （鍵あり・暗号化した通信・利用者が手元と明示。models_mgmt/nodes.py の判定 1 か所）。"""
    from app.models_mgmt import nodes

    node = nodes.node_for_url(base_url)
    if node is not None:
        # 登録のある宛先は loopback（SSH のトンネルなど）でも、登録の区分で見る（external は手元に数えない）
        return nodes.is_hand(node)
    return _loopback_http(base_url)


def leaves_machine(base_url: str, model: str = "") -> bool:
    """この要求が手元の機械の外へ出うるか（cloud: ・loopback 以外の宛先・解決できない宛先）。手元のノードは外へ数えない。
    hand_url の裏返しではない: 形の整っていない loopback（localhost の名前・ポートなし）は外へは出ないが、機密の宛先としては通さない。"""
    if str(model or "").startswith("cloud:"):
        return True
    from app.models_mgmt import nodes

    node = nodes.node_for_url(base_url)
    if node is not None:
        return not nodes.is_hand(node)       # 登録のある宛先は区分で決める（手元は外へ数えない・external は外）
    try:
        host = (urlsplit(base_url).hostname or "").lower()
        return not (host == "localhost" or ipaddress.ip_address(host).is_loopback)
    except ValueError:
        return True


def outside_model(model: str) -> str:
    """名前だけで外部と分かるモデルの種類（``zen``＝OpenCode の Zen・Go / ``cloud`` / ``runpod``）。空なら名前では外部と言えない。
    OpenCode のモデルは接続先の URL を持たないので、tier_of_target ではなくここで見る。"""
    from app.integrations.opencode import model_choice
    from app.models_mgmt import runpod

    name = str(model or "")
    if model_choice.is_zen(name):
        return "zen"
    if name.startswith("cloud:"):
        return "cloud"
    return "runpod" if runpod.is_runpod_model(name) else ""


# ---- 実行元の本人確認と、手元の行き先（中身は chat_local・offline。呼ぶ窓口はここだけ） ----

def registered(base_url: str, model: str) -> bool:
    """確認済みのローカルか（この PC の登録済みのユニット、または手元と確認できた home_lan のノード）。"""
    from app.security import chat_local

    return chat_local.registered(base_url, model)


def serving(base_url: str, model: str) -> bool:
    """いまその宛先で待ち受けているのが、登録済みの実行元そのものか（送る直前に確かめる）。"""
    from app.security import chat_local

    return chat_local.serving(base_url, model)


def require_local_choice(base_url: str, model: str) -> tuple[str, str]:
    """鍵の会話の送り先。外部のモデルを選んでいたら、置き換えずに断る（offline.ExternalModelRefused）。"""
    from app.security import chat_local

    return chat_local.require_local_choice(base_url, model)


def local_target(base_url: str, model: str) -> tuple[str, str]:
    """手元の LLM の行き先。外部を指していたら手元の既定へ替え、無ければ offline.LocalModelUnavailable（外部へは流さない）。"""
    from app.security import offline

    return offline.local_target(base_url, model)
