"""OpenAI互換ゲートウェイ。

OpenCode のようにローカルランタイムを直接叩くクライアントにも、GPUリースと
KVの受け入れ制御（models_mgmt/llama.py の endpoint_capacity / await_capacity）を
効かせるための薄いリバースプロキシ。

転送先は llama.cpp と Strata の両方。クライアントから見ると1つのアドレスに
両ランタイムのモデルが並び、モデル名（alias）だけで切り替わる。どちらへ流れても
GPUリース確保 → オンデマンド起動 → 受け入れ制御、という同じ手順を通る。

共有KV(kv_unified)は総量が尽きると待たずに 500 を返し、実行中の他リクエストごと
失敗させる。slot不足は llama.cpp が queue に逃がすが、KV不足は逃がしてくれない。
そのため「投げる前に空くまで待つ」層をクライアントとllama.cppの間に挟む。

認証はセッションCookieではなく専用APIキー（Authorization: Bearer）。
OpenAI互換クライアントはCookieを持てないため。
"""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager, contextmanager
import json
import logging
import re
import secrets
import time
import uuid
from weakref import WeakValueDictionary
from typing import Any, AsyncIterator, Callable

import httpx
from app.http_tls import shared_ssl_context
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse
from starlette.background import BackgroundTask

from app.config import data_dir
from app.models_mgmt import llm_trace, vram_gate, weights
from app.models_mgmt.container_runtime import PROCESS_RUNTIMES
from app.security.crypto import decrypt_text, encrypt_text
from app.security.localhost import is_loopback

router = APIRouter(prefix="/llm", tags=["llm-gateway"])

# 待受は既存Webサービス内。新しいポートもプロセスも増やさない。
# OpenCode 側は base_url に http://127.0.0.1:8765/api/v1/llm/v1 を設定する。
_SETTINGS = "llm-gateway.json"
KEY_PREFIX = "cdk-"
# main.py が付ける API prefix を含めた実パス。接続先の判定にも使う。
API_PATH = "/api/v1/llm/v1"
# クライアントにモデルを固定させないための仮想モデル。転送先はControlDeckが決める。
AUTO_MODEL = "auto"


def _path():
    return data_dir() / _SETTINGS


def _load() -> dict:
    try:
        return json.loads(_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _save(data: dict) -> None:
    path = _path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    try:
        path.chmod(0o600)  # APIキーを含むので他ユーザーから読ませない
    except OSError:
        pass


def get_api_key(*, create: bool = False) -> str:
    """ゲートウェイ用APIキー。保存は既存の暗号化ユーティリティを使う。"""
    data = _load()
    token = str(data.get("api_key") or "")
    if token:
        try:
            return decrypt_text(token)
        except Exception:  # noqa: BLE001 - 壊れていたら作り直す
            pass
    if not create:
        return ""
    plain = KEY_PREFIX + secrets.token_urlsafe(32)
    data["api_key"] = encrypt_text(plain)
    _save(data)
    return plain


def rotate_api_key() -> str:
    data = _load()
    data.pop("api_key", None)
    _save(data)
    return get_api_key(create=True)


def _authorize(request: Request) -> None:
    # 同じ機械の中からは鍵を要らないことにする。OpenCode も MediaForge も
    # SonicForge も 127.0.0.1 へ繋ぐので、手元で使うだけなら鍵の受け渡しは邪魔でしかない。
    # tailnet や LAN から届いたものは従来どおり鍵を見る。
    if is_loopback(request):
        return
    from app.addons import lending
    from app.news import hub_main

    if hub_main.link_of_key(hub_main.bearer_of(request)) is not None:
        return            # つないだ Noesis ごとの専用の鍵。使ってよいのがメインだけなのは _gate が見る
    if (bearer := hub_main.bearer_of(request)).endswith(lending.LINK_KEY):      # 6 桁でつないだ AONEXIS ごとの専用の鍵（link/offer.py）
        if lending.key_owner(bearer) is not None:
            return        # 許可した管理者がまだ有効かは _gate が見る
        raise HTTPException(status_code=401, detail="この鍵のつながりは取り消されています")
    expected = get_api_key()
    if not expected:
        raise HTTPException(status_code=503, detail="ゲートウェイのAPIキーが未発行です")
    header = request.headers.get("authorization") or ""
    provided = header[7:].strip() if header.lower().startswith("bearer ") else ""
    if not provided or not secrets.compare_digest(provided, expected):
        raise HTTPException(status_code=401, detail="APIキーが正しくありません")


async def _gate(request: Request, *, task: bool = True) -> None:
    """LLM の口の関所: メインでない Noesis を断る・切にした用途を断る（task=False は埋め込みなど、用途の切では止めない部品）。"""
    from app.addons import lending
    from app.models_mgmt import llm_tasks, usage_placement
    from app.news import hub_main

    await asyncio.to_thread(hub_main.refuse_other, request)
    bearer = hub_main.bearer_of(request)
    if bearer.endswith(lending.LINK_KEY) and not await asyncio.to_thread(lending.key_works, bearer):
        raise HTTPException(status_code=403, detail="この機械をつないだ管理者が無効になったため、使えません")
    reason = await asyncio.to_thread(llm_tasks.off_reason, usage_placement.usage_of_headers(request.headers)) if task else ""
    if reason:
        raise HTTPException(status_code=403, detail=reason)


def base_url() -> str:
    """ゲートウェイのOpenAI互換 base_url。全クライアントの共通接続先。"""
    from app.config import get_config

    return f"http://127.0.0.1:{int(get_config().server.port)}{API_PATH}"


# 撤去したランタイム（Ollama）の既定の宛先。古いワークフロー・会話の設定・保存済みの画面の値に残っていても、
# ControlDeck 内部の生成ではゲートウェイ（Models で選んだランタイム）へ読み替える。
RETIRED_LOCAL_PORTS = frozenset({11434})
# 同じ頃の既定のモデル名。古い設定・ワークフロー・モデル名を省いた要求に残っている。登録が無ければ「自動」と同じに扱う
RETIRED_DEFAULT_MODEL = "llama3.2"


def is_retired_runtime_url(url: str) -> bool:
    """撤去したランタイムの loopback の宛先（既定は 127.0.0.1:11434）か。"""
    from urllib.parse import urlsplit

    try:
        parts = urlsplit(str(url or ""))
        port = parts.port
    except ValueError:
        return False
    return (parts.hostname or "").lower() in ("127.0.0.1", "localhost", "::1") and port in RETIRED_LOCAL_PORTS


def default_llm_url() -> str:
    """設定が無いときの LLM の宛先。ゲートウェイ（Models で選んだランタイムへ解決される）。"""
    return base_url()


def is_gateway_url(url: str) -> bool:
    return API_PATH in str(url or "")


def is_own_gateway(url: str) -> bool:
    """この AONEXIS 自身のゲートウェイ（ミラーでは上流の中継）か。発行済みの鍵を付けてよい宛先。"""
    from ipaddress import ip_address
    from urllib.parse import urlsplit

    from app.config import get_config

    base = str(url or "").rstrip("/")
    if base and base == upstream_base():
        return True
    try:
        parts = urlsplit(base)
        name = parts.hostname or ""
        return (parts.scheme == "http" and "@" not in parts.netloc and parts.port == int(get_config().server.port)
                and parts.path.startswith(API_PATH) and (name == "localhost" or _is_own_address(ip_address(name))))
    except ValueError:
        return False


def _is_own_address(address) -> bool:
    """この機械に割り当てられた住所か（LAN・tailnet の自分の住所で書いた宛先も、通信は機械の外へ出ない）。"""
    if address.is_loopback or address.is_unspecified:
        return True
    import psutil

    return any(item.address.partition("%")[0] == str(address) for items in psutil.net_if_addrs().values() for item in items)


def upstream_base() -> str:
    """ミラー（CONTROL_DECK_ISOLATED=1）の「上流の LLM」。無ければ空。

    ミラーはモデルの登録が空なので、設定 llm_upstream（箱の中の中継）へ LLM を送る。本番では読まない。
    箱の外へ出る URL を設定ミスで掴まないよう、loopback の http だけを受ける。
    """
    from urllib.parse import urlsplit

    from app.config import get_config, isolated

    if not isolated():
        return ""
    value = str(get_config().llm_upstream or "").strip().rstrip("/")
    if not value:
        return ""
    try:
        parts = urlsplit(value)
        import ipaddress

        if (parts.scheme != "http" or not parts.port or parts.username or parts.password
                or not ipaddress.ip_address(parts.hostname or "").is_loopback or API_PATH not in parts.path):
            return ""
    except ValueError:
        return ""
    return value


def _upstream_headers(request: Request) -> dict[str, str]:
    """上流（中継）へ渡す要求のヘッダ。機密の印と呼び出し元は落とさない。"""
    out = {"content-type": "application/json"}
    for name in (CONFIDENTIAL_HEADER, CLIENT_HEADER, "accept"):
        if request.headers.get(name):
            out[name] = request.headers[name]
    return out


async def _relay_to_upstream(request: Request, upstream: str, method: str, path: str, body: bytes = b""):
    """ミラーのゲートウェイ → 上流のゲートウェイ（中継）。ストリームもそのまま流す。"""
    client = httpx.AsyncClient(verify=shared_ssl_context(), timeout=httpx.Timeout(20, read=900), follow_redirects=False)
    try:
        response = await client.send(
            client.build_request(method, f"{upstream}{path}", headers=_upstream_headers(request), content=body),
            stream=True)
    except httpx.HTTPError:
        await client.aclose()
        raise HTTPException(status_code=502, detail="上流のゲートウェイへ接続できません") from None

    async def stream():
        try:
            async for chunk in response.aiter_raw():
                yield chunk
        finally:
            await response.aclose()
            await client.aclose()

    headers = {k: v for k, v in response.headers.items()
               if k.lower() in ("content-type", "cache-control", "retry-after")}
    return StreamingResponse(stream(), status_code=response.status_code, headers=headers)


def _selected_runtime() -> str:
    """Models で選択中のランタイム。読めなければ空（従来の選び方になる）。"""
    try:
        from app.models_mgmt.runtime_policy import get_policy

        return str(get_policy().selected_runtime)
    except Exception:  # noqa: BLE001 - 選択が読めなくても転送は続ける
        return ""


def resolve_instance(model: str, *, eligible: Callable[[dict], bool] | None = None) -> dict:
    """モデル名(alias)から転送先インスタンスを決める。llama.cpp / Strata を区別しない。

    AUTO_MODEL・未指定・未登録のときは、Models で選んだランタイム（共通設定の
    「既定のランタイム」）のモデルを使う。その中で起動中のものを優先し、いなければ
    登録順（=優先度順）の先頭。選択中のランタイムに使えるモデルが無いときだけ、
    起動中のLLM → 登録順の先頭へ落とす。

    以前は選択を見ずに「起動中 → 登録順の先頭」で選んでいたため、Strata を選んでいても
    何も載っていないと先頭の llama.cpp モデルを起こし、選択までそちらへ移っていた。
    """
    from app.models_mgmt import local_llm

    instances = local_llm.list_instances()
    if model == AUTO_MODEL:
        model = ""
    match = next((i for i in instances if str(i.get("alias")) == model), None) or next(
        (i for i in instances if local_llm.answers_to(i, model)), None)
    if match is None and model:
        from app.models_mgmt import nodes as inference_nodes

        # 別の機械のモデルの名指し。使えないからといって、黙ってこの機械の既定のモデルに替えない
        owner = inference_nodes.holder(model)
        if owner is not None:
            state = "切にしてある" if not owner.get("enabled", True) else "いまは使えない"
            from app.models_mgmt import node_router

            raise node_router.MachineDown(status_code=409, detail=f"モデル {model} は、{state}機械「{owner['name']}」の物です。機械を使えるようにするか、別のモデルを選んでください")
    if match is None:
        # Never choose a merely registered, never-activated Strata model by
        # default; it may require a massive first download requiring consent.
        selected = _selected_runtime()
        llms = [
            i for i in instances
            if str(i.get("role", "llm")) == "llm"
            and (i.get("runtime") != "strata" or i.get("activated"))
            # 重みのファイルが無い登録は auto の候補にしない（載せようとして失敗し通知が出ていた）
            and weights.usable(i)
            # Maya-S is only woken when it is the selected runtime.
            and (i.get("runtime") != "maya-s" or i.get("loaded") or selected == "maya-s")
        ]
        if eligible is not None:
            llms = [i for i in llms if eligible(i)]
        preferred = [i for i in llms if i.get("runtime") == selected]
        from app.models_mgmt.runtime_policy import prefer_models
        preferred = prefer_models(preferred, selected)
        match = (next((i for i in preferred if i.get("loaded")), None)
                 or (preferred[0] if preferred else None)
                 or next((i for i in llms if i.get("loaded")), None)
                 or (llms[0] if llms else None))
    if match is None:
        raise HTTPException(status_code=404, detail="転送先のモデルが登録されていません")
    if not weights.usable(match):
        # 名指しされたモデルの重みが無い。載せようとせず、理由の分かる 4xx を返す（503 や通知の連発にしない）
        announce_weights_missing(str(match.get("alias") or model), match)
        raise HTTPException(status_code=409, detail=f"モデル {match.get('alias')}: {match.get('weights_reason')}")
    if not int(match.get("port") or 0):
        raise HTTPException(status_code=503, detail="転送先ポートが解決できません")
    return match


def resolve_endpoint(model: str) -> tuple[str, int]:
    """モデル名(alias)から転送先の (alias, port) を返す。"""
    match = resolve_instance(model)
    return str(match["alias"]), int(match["port"])


def settle_auto(model: str) -> str:
    """「自動」（未指定を含む）のとき、この機械に使えるモデルが無ければ、手元のノードのモデル名に読み替える。

    この機械に使えるモデルがあれば何も変えない（従来どおり resolve_instance が選ぶ）。手元でないノード・クラウドへは決して読み替えない。"""
    from app.models_mgmt import nodes as inference_nodes

    if model and model != AUTO_MODEL and (model != RETIRED_DEFAULT_MODEL or inference_nodes.has_remote_alias(model)):
        return model
    try:
        resolve_instance(model)
    except HTTPException as exc:
        if exc.status_code == 404:
            return next(iter(inference_nodes.hand_models()), model)
    return model


def _local_has(model: str) -> bool:
    from app.models_mgmt import local_llm

    return local_llm.find(model) is not None


def resolve_internal_target(base: str, model: str) -> tuple[str, str]:
    """ゲートウェイ宛の (base_url, model) を実エンドポイントへ解決する。

    ControlDeck 内部の生成はゲートウェイへHTTPで戻らず、同じ解決規則で実インスタンスを
    直接叩く。往復のホップを増やさずに、受け入れ制御・thinking・キャンセルといった
    provider側の既存処理をそのまま効かせるため。
    """
    if is_retired_runtime_url(base):
        base = base_url()   # 撤去した Ollama の宛先は、ゲートウェイ（既定のランタイム）へ読み替える
    if not is_gateway_url(base):
        return base, model
    upstream = upstream_base()
    if upstream:
        # ミラー: 実インスタンスは無い。上流のゲートウェイ（中継）へ、モデル名も cloud: もそのまま送る
        # （外部のモデルを断るのは中継と本番のゲートウェイ）。
        return upstream, model
    if str(model or "").startswith("cloud:"):
        # 外部のフロンティアモデルに実インスタンスは無い。ゲートウェイ自身へ送り、
        # 送ってよいか（呼び出し元の許可・上限額・データの扱い）をそこで判定させる。
        return base, model
    from app.models_mgmt import nodes as inference_nodes

    from app.models_mgmt import node_only

    from app.models_mgmt import usage_placement

    if usage_placement.has_active() and usage_placement.wants_nodes(usage_placement.current_usage()):
        return base, model      # 用途の割り当てが機械（ノード）を先に・だけにする: ゲートウェイ（node_router）の振り分けに任せる
    named, model = model, settle_auto(model)
    if model and ((inference_nodes.has_remote_alias(model) and not _local_has(model)) or node_only.is_on(model)):
        # 別の機械のノードだけが持つモデル: この機械の実インスタンスは無い。ゲートウェイ自身へ送り、振り分け（node_router）に任せる
        return base, model
    instance = resolve_instance(model)
    from app.models_mgmt import auto_spread

    if auto_spread.crowded(named, usage_placement.current_usage()):
        return base, "auto"      # この機械が埋まっている間の「自動」は、空いている手元の機械へ（選ぶのは node_router の入口）
    from app.models_mgmt import llm_adapters

    adapter = llm_adapters.get(str(instance.get("runtime")))
    if adapter is None:  # 登録の無いランタイムは従来どおり alias 宛て
        return f"http://127.0.0.1:{int(instance['port'])}/v1", str(instance["alias"])
    return adapter.chat_endpoint(instance)


def instance_sees_images(instance: dict) -> bool:
    """このインスタンスが画像を読めるか（Models の「画像」表示と同じ判定。provider_adapters）。"""
    runtime = str(instance.get("runtime") or "")
    if runtime == "llama.cpp" or instance.get("mmproj_path"):
        return bool(instance.get("mmproj_path"))
    if runtime == "strata":
        return str(instance.get("vision") or "on") != "off"
    if runtime == "radiance":
        return True   # 公開されている Qwen3.8-27B の .rad は視覚の塔を含む
    return bool(instance.get("vision"))


def target_sees_images(base: str, model: str, usage: str = "") -> tuple[bool | None, str]:
    """(base_url, model) の転送先が画像を読めるかと、その名前。外部のモデルなど分からなければ None。

    2026-11-20 利用者「VLM が使えないものはモデルの判定で分かるので、使えませんと示して」。"""
    if not is_gateway_url(base) or str(model or "").startswith("cloud:"):
        return None, str(model or "")
    from app.models_mgmt import node_router, nodes as inference_nodes, usage_placement

    try:
        found = node_router.destination(model, usage)
        if found is not None:                # 別の機械で動く: そのモデルの申告（無ければ「分からない」）
            sees = inference_nodes.fact_of(*found).get("vision")
            if sees is not False or found[1] == model or usage_placement.resolve(usage or usage_placement.current_usage())["last"] != "auto":
                return sees, found[1]        # 割り当て先が画像を読めない時は、振り分け（dispatch）が次の候補（この機械）へ回す
        instance = resolve_instance(model)
    except Exception:  # noqa: BLE001 - 登録が無いなどは「分からない」
        return None, str(model or "")
    return instance_sees_images(instance), str(instance.get("display_name") or instance.get("alias") or model)


# クライアント側のtimeoutより長く待たないよう、既定は控えめにする。
CAPACITY_TIMEOUT_SECONDS = 300

# ControlDeck が生成する OpenCode の runtime config だけが付ける識別ヘッダ。
# 汎用の User-Agent では OpenCode と利用者の自作クライアントを区別できない。
# 現在はログ・診断用で、サンプリング方針の判断には使わない（下記参照）。
CLIENT_HEADER = "x-control-deck-client"
OPENCODE_CLIENT = "opencode"
ASSISTANT_CLIENT = "assistant"

# 発明の内容を含む要求の印（2026-11-21 利用者「知財の、私の方から出したアイデアは、ローカル LLM 以外の
# LLM へのアクセスを拒否する形に」）。ControlDeck 内部の呼び出しが付け、ゲートウェイは cloud: へ出す前に
# 必ず拒否する。二重の守りの最後の層で、呼び出し元の許可（egress）より優先する。
CONFIDENTIAL_HEADER = "x-control-deck-confidential"
CONFIDENTIAL_REFUSAL = "発明の内容を含むため、外部のモデルへは送れません"
logger = logging.getLogger("control_deck.gateway")
_audit_log = logging.getLogger("control_deck.audit")


def is_confidential_request(request: Request) -> bool:
    return request.headers.get(CONFIDENTIAL_HEADER, "").strip().lower() in ("1", "true", "yes")


def refuse_confidential_cloud(request: Request, model: str) -> None:
    """機密の印がある要求を外部のモデルへ出さない。本文は残さず、呼び出し元とモデル名だけを記録する。"""
    if not is_confidential_request(request):
        return
    _audit_log.warning("audit action=gateway.confidential_cloud_blocked caller=%s model=%s result=denied",
                       request.headers.get(CLIENT_HEADER, "")[:32], str(model)[:120])
    raise HTTPException(status_code=403, detail=CONFIDENTIAL_REFUSAL)


def internal_api_key(base: str, api_key: str | None = None) -> str:
    """ControlDeck 内部からゲートウェイへ送るときの鍵。

    ローカルのモデルは解決の段階で各ランタイムへ直結するので鍵が要らないが、外部の
    フロンティアモデル（cloud:）はゲートウェイを通る。鍵が無いと 401 になるため、
    ゲートウェイ宛で鍵が渡されていなければ発行済みの鍵を使う。宛先は Workflow などで利用者が書けるので、
    鍵を付けるのは自分のゲートウェイだけ（道の形が同じだけの、よその機械へは送らない）。
    """
    from app.models_mgmt import container_runtime

    if (server := container_runtime.process_module_at(base)) is not None:
        return server[0].server_key()      # この機械の MLX・Splash のサーバーは鍵が要る。呼び手の持つ鍵（ゲートウェイの鍵など）は渡さない
    if api_key:
        return api_key
    return (get_api_key(create=True) or "sk-no-key") if is_own_gateway(base) else "sk-no-key"


def _runtime_headers(instance: dict) -> dict[str, str]:
    """実インスタンスのサーバーが求める鍵のヘッダー（MLX・Splash だけ。ほかは空）。"""
    from app.models_mgmt import llm_adapters

    adapter = llm_adapters.get(str(instance.get("runtime")))
    return adapter.auth_headers() if adapter else {}


def client_headers(base: str, caller: str) -> dict[str, str]:
    """ControlDeck 内部からゲートウェイへ送るときの呼び出し元ヘッダ。

    外部モデルへ送ってよいかは呼び出し元ごとに決まる。付けないと「外部クライアント」
    （api）として扱われ、AI アシスタントの許可が効かない。ゲートウェイ以外の接続先
    （利用者が指定した外部の OpenAI 互換 endpoint など）へは付けない。
    """
    if not is_gateway_url(base):
        return {}
    from app.models_mgmt import node_router, usage_placement
    from app.placement import prefs

    # 人が待っていない仕事（予約で始まったワークフローなど）は、そう名乗る（眠っている機械を起こさない）
    return {CLIENT_HEADER: caller, **usage_placement.header_for_current(), **({PRIORITY_HEADER: "background"} if node_router.is_background() else {}),
            **prefs.skip_header(), **node_router.turn_header()}      # どの会話の回の依頼か（「今すぐ答える」と来歴のため。署名つき）


def confidential_headers(base: str, confidential: bool) -> dict[str, str]:
    """機密の印。ゲートウェイ宛にだけ付ける（外部の endpoint へ内部の印を出さない）。"""
    return {CONFIDENTIAL_HEADER: "1"} if confidential and is_gateway_url(base) else {}


async def _admit(alias: str, port: int, payload: dict[str, Any]) -> dict:
    """KVに空きが出るまで待つ。空くまで待って必ず通す方針。

    Strataは共有KVプールを公開しないため待たずに通す（local_llm 側で判定）。
    """
    from app.models_mgmt import local_llm

    messages = payload.get("messages") or []
    prompt_chars = sum(len(str(m.get("content") or "")) for m in messages if isinstance(m, dict))
    # 見積りは概算。厳密さより「混雑時に待つ」ことが目的。
    needed = prompt_chars // 4 + int(payload.get("max_tokens") or 0)
    return await local_llm.await_capacity(
        alias, port, needed, timeout_seconds=CAPACITY_TIMEOUT_SECONDS
    )


def _route_ablate(payload: dict[str, Any], instance: dict) -> None:
    """拒否の除去（`ablate`）は Maya にだけ通す。ほかのランタイムへは送らず落とす。
    Maya では、対応するモデルなら要求の指定（無ければモデルの既定）を明示して載せる。対応しないモデルで入を求められたら 400。"""
    if "ablate" not in payload and instance.get("runtime") != "maya-s":
        return
    requested = payload.pop("ablate", None)
    if instance.get("runtime") != "maya-s":
        return
    from app.models_mgmt import maya_s

    try:
        flag = maya_s.ablate_for_request(instance, requested)
    except maya_s.MayaError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if flag is not None:
        payload["ablate"] = flag


async def _fit_maya_output(payload: dict[str, Any], port: int) -> None:
    """Maya-S rejects prompt + output over its context; shrink only the output budget.

    A prompt that alone exceeds the context is left for Maya's own clear 400.
    """
    from app.models_mgmt import maya_s

    _clamp_output(payload, await maya_s.prompt_room(payload.get("messages") or [], port=port))


async def _fit_sly_output(payload: dict[str, Any], alias: str) -> None:
    """Sly-Radiance (vLLM) also refuses prompt + output over its context: same fit as Maya-S."""
    from app.models_mgmt import sly_radiance

    _clamp_output(payload, await sly_radiance.prompt_room(alias, payload.get("messages") or []))


def _clamp_output(payload: dict[str, Any], counted: tuple[int, int] | None) -> None:
    if counted is None:
        return
    room = counted[1] - counted[0]
    if room < 1:
        return
    for key in ("max_tokens", "max_completion_tokens"):
        value = payload.get(key)
        if isinstance(value, int) and value > room:
            payload[key] = room


async def _wait_for_client(task: asyncio.Task, request: Request):
    while not task.done():
        done, _ = await asyncio.wait((task,), timeout=0.25)
        if done:
            break
        if await request.is_disconnected():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            raise HTTPException(status_code=499, detail="クライアントが切断しました")
    return await task


async def _renew_gateway_lease(lease_id: str) -> None:
    from app.resources.broker import broker

    try:
        while True:
            await asyncio.sleep(10)
            await broker.renew(lease_id)
    except asyncio.CancelledError:
        raise


_model_startup_locks: WeakValueDictionary[tuple[asyncio.AbstractEventLoop, str], asyncio.Lock] = WeakValueDictionary()


@asynccontextmanager
async def _model_startup(alias: str, request: Request) -> AsyncIterator[None]:
    """Serialize estimation through readiness, not inference, for one model.

    A second cold estimate can remain queued after the first call loads the
    same model: the Broker correctly retains the original request's budget.
    Wait before estimating so the second call sees the resident model instead.
    Different aliases retain independent Broker admission and startup.
    """
    key = (asyncio.get_running_loop(), alias)
    lock = _model_startup_locks.setdefault(key, asyncio.Lock())
    with llm_trace.stage("startup_lock"):
        while True:
            try:
                await asyncio.wait_for(lock.acquire(), timeout=0.25)
                break
            except TimeoutError:
                if await request.is_disconnected():
                    raise HTTPException(status_code=499, detail="クライアントが切断しました") from None
    try:
        yield
    finally:
        lock.release()


def _admission_failure_detail(alias: str, requirement, status) -> str:
    """GPU の受け入れを断った理由を、必要量・上限つきで返す（「rejected」だけでは利用者に分からない）。"""
    gib = 1024**3
    state = status.state.value
    reason = status.reason.value if status.reason else ""
    try:
        from app.resources.broker import broker

        need = requirement.vram.floor_bytes
        total = max((d.total_bytes for d in broker.devices.list() if d.id == requirement.device), default=0)
        parts = [f"{alias} に必要な GPU メモリの見積り {need / gib:.1f} GiB"]
        if total:
            parts.append(f"GPU の総量 {total / gib:.1f} GiB")
        hint = ("このプロセスに GPU の割り当ての機器が登録されていません（CLI など、サーバーの外から呼んでいる可能性）"
                if not any(d.id == requirement.device for d in broker.devices.list()) else
                "見積りが総量を超えています。実際に載る量がこれより小さい場合は、"
                "モデルの設定『GPU へ載る量の見積り（GB）』で上書きしてください" if total and need > total
                else "他の処理が GPU を使っています。終わってから再実行してください")
        return f"GPU resource admission failed: {state}（{reason}）。{'、'.join(parts)}。{hint}"
    except Exception:  # noqa: BLE001 - 説明のために本来の断りを隠さない
        return f"GPU resource admission failed: {state}"


async def _prepare_switch(alias: str) -> None:
    """ほかの大きなモデルを降ろす。待っても空かないとき（相手が答えている途中など）は、理由つきの 503。"""
    from app.models_mgmt import large_model_lifecycle, model_turn

    try:
        await large_model_lifecycle.prepare_switch(alias)
    except model_turn.TurnRefused as exc:
        raise HTTPException(status_code=503, detail=f"モデル {alias} を起動できませんでした: {exc}",
                            headers={"Retry-After": "30"}) from exc


async def _acquire_gateway_lease(alias: str, request: Request):
    from app.models_mgmt.resource_provider import provider
    from app.resources.broker import broker
    from app.resources.schema import RequestState

    # Maya-S and Strata cannot both be resident and the broker cannot release them.
    with llm_trace.stage("prepare_switch"):
        await _prepare_switch(alias)
    adapter = provider()
    await adapter.enter_request()
    status = None
    lease_stage = llm_trace.stage("lease")
    lease_stage.__enter__()
    try:
        requirement = adapter.resource_request(alias, f"gateway-{uuid.uuid4().hex[:16]}")
        status = await broker.submit(requirement)
        if status.state == RequestState.WAITING:
            status = await _wait_for_client(
                asyncio.create_task(broker.wait(status.request_id)), request
            )
        if status.state != RequestState.GRANTED or not status.lease_id:
            raise HTTPException(
                status_code=503,
                detail=_admission_failure_detail(alias, requirement, status),
                headers={"Retry-After": "5"},
            )
        await broker.activate(status.lease_id)
        renew = asyncio.create_task(_renew_gateway_lease(status.lease_id))
        lease_stage.__exit__(None, None, None)
        return adapter, status.lease_id, renew
    except (Exception, asyncio.CancelledError):
        lease_stage.__exit__(None, None, None)
        if status is not None:
            try:
                await broker.cancel_request(status.request_id)
            except Exception:  # noqa: BLE001 - original admission error wins
                pass
            if status.lease_id:
                try:
                    await broker.release(status.lease_id)
                except Exception:  # noqa: BLE001 - original admission error wins
                    pass
        await adapter.leave_request()
        from app.models_mgmt import model_turn

        model_turn.give_back(only_mine=True)   # 載せ替えの相手を起動しないまま終わる: 止めた Splash を戻す
        raise


_released_leases: set[str] = set()


async def _release_gateway_lease(adapter, lease_id: str, renew: asyncio.Task) -> None:
    """lease を返し、この要求ぶんの「使用中」を降ろす。

    クライアントが途中で切ると、この後始末は取り消された task の中で走る。そこでは
    最初の await が即座に CancelledError を再送出するので、leave_request まで
    届かない。届かないと LLM は「使用中」のまま固定され、以後どの画像生成も
    退去要求が通らなくなり、ControlDeck を再起動するまで直らない（実際そうなった）。
    そのため後始末そのものを shield して、取り消しの影響を受けないようにする。
    """
    # 二重に返すと leave_request が余計に減り、使用中の要求があるのに LLM が
    # 退いてしまう。返した lease は覚えておく。無制限に増やさないよう、溜まったら捨てる。
    if lease_id in _released_leases:
        return
    if len(_released_leases) > 4096:
        _released_leases.clear()
    _released_leases.add(lease_id)
    await asyncio.shield(_release_gateway_lease_now(adapter, lease_id, renew))


async def _release_gateway_lease_now(adapter, lease_id: str, renew: asyncio.Task) -> None:
    from app.resources.broker import broker
    from app.resources.leases import LeaseError

    renew.cancel()
    await asyncio.gather(renew, return_exceptions=True)
    try:
        await broker.release(lease_id)
    except LeaseError:
        pass
    finally:
        # ここだけは必ず通す。通らないと LLM が使用中のまま残る。
        await adapter.leave_request()
        from app.models_mgmt import model_turn

        model_turn.give_back(only_mine=True)   # 借り受けた後、起動の前に要求が去った（起動できていれば何もしない）


def _record_gateway_oom(alias: str, lease_id: str, response: httpx.Response) -> None:
    if response.status_code < 500:
        return
    try:
        detail = response.text.casefold()
    except Exception:  # noqa: BLE001 - malformed provider response is not an OOM signal
        return
    if not (
        any(token in detail for token in ("out of memory", "out_of_memory", "cannot allocate"))
        or re.search(r"\boom\b", detail) is not None
    ):
        return
    from app.models_mgmt import local_llm
    from app.resources.broker import broker

    lease = broker.leases.get(lease_id)
    device = broker.devices.get(lease.device_id) if lease else None
    if lease:
        broker.telemetry.record_oom(
            local_llm.residency_key_for_alias(alias),
            lease.device_id,
            observed_peak_bytes=device.observed_used_bytes if device else lease.reserved_bytes,
            requested_bytes=lease.reserved_bytes,
        )


# 転送先のエラー本文をクライアントへ渡す上限。llama.cpp は失敗した文法全体を
# 返すことがあり、そのまま流すと数百KBになる。
UPSTREAM_ERROR_CHARS = 2000
SWAP_LOAD_TIMEOUT_SECONDS = 600


def _upstream_error(alias: str, body: bytes) -> dict:
    """転送先の失敗を OpenAI 互換のエラー形へ整える。

    ここはループバックのllama.cppであり資格情報を含まないため、原因究明に必要な
    本文をそのまま渡す。握り潰すとクライアント側は「空の応答」しか見えない。
    """
    text = body.decode("utf-8", errors="replace").strip()
    try:
        parsed = json.loads(text)
    except ValueError:
        parsed = None
    if isinstance(parsed, dict) and isinstance(parsed.get("error"), dict):
        detail = parsed["error"]
        message = str(detail.get("message") or "")[:UPSTREAM_ERROR_CHARS]
        return {"error": {**detail, "message": f"{alias}: {message}"}}
    return {"error": {"type": "upstream_error", "code": "upstream_error",
                      "message": f"{alias}: {text[:UPSTREAM_ERROR_CHARS]}"}}


class _Detached:
    """クライアントに紐づかない載せ替え（調停役が行う）用の request の代わり。切断は起きない。"""

    async def is_disconnected(self) -> bool:
        return False


class SwapLoadError(RuntimeError):
    pass


def announce_weights_missing(alias: str, item: dict | None = None) -> None:
    """重みのファイルが無いことを管理者へ 1 回だけ知らせる（同じモデルは 24 時間に 1 回。要求のたびには出さない）。"""
    from app.alerts.events import notify_event

    reason = str((item or {}).get("weights_reason") or weights.MISSING_MESSAGE)
    notify_event("model_error", title="モデルの重みのファイルがありません", body=f"{alias}: {reason}",
                 url="/models", tag=f"model-weights-missing-{alias}", permission="settings.manage", cooldown=86400)


def _announce_load_failed(alias: str) -> None:
    """モデルを起動できなかったことを管理者へ知らせる（同じモデルは 10 分に 1 回）。"""
    from app.alerts.events import notify_event
    from app.models_mgmt import local_llm

    item = local_llm.find(alias)
    if item is not None and not weights.usable(item):
        announce_weights_missing(alias, item)     # 重みが無いのは「起動の失敗」ではない
        return

    notify_event("model_error", title="モデルを起動できませんでした", body=f"{alias}: " + vram_gate.why(alias, "読み込みに失敗しました"),
                 url="/models", tag=f"model-error-{alias}", permission="settings.manage", cooldown=600)


async def _swap_load(alias: str, request=None) -> None:
    """調停役が呼ぶ載せ替え: 他の大きなモデルを降ろし（prepare_switch）、GPU の lease の中で起動する。

    今までは要求ごとにこの順で行っていた（lease → ensure_ready）。調停役が実行中 0 のときに 1 回だけ行い、
    その後の要求は載っているモデルとして通る。lease を使うので broker の見積り・退避はそのまま効く。
    """
    from app.models_mgmt import local_llm

    req = request if request is not None else _Detached()
    ready = False
    async with _model_startup(alias, req):
        adapter, lease_id, renew = await _acquire_gateway_lease(alias, req)
        try:
            ready = await _wait_for_client(
                asyncio.create_task(local_llm.ensure_ready(alias, timeout_seconds=SWAP_LOAD_TIMEOUT_SECONDS)), req)
        finally:
            await _release_gateway_lease(adapter, lease_id, renew)
    if not ready:
        _announce_load_failed(alias)
        raise SwapLoadError(vram_gate.why(alias, "モデルの起動に失敗しました（起動の操作が通らなかったか、時間内に応答しませんでした）"))


@router.get("/v1/models")
async def gateway_models(request: Request):
    """OpenAI互換のモデル一覧。登録済みLLMを優先度順で返す。

    llama.cpp、Strata、明示準備済みMaya-Sのモデルが1つの一覧に並ぶ。どちらのランタイムかは
    OpenAI 仕様には無い項目なので、互換性を壊さない追加フィールドで示す。
    """
    _authorize(request)
    if request.query_params.get("kind") == "infer":
        # 埋め込み・reranker・音声認識・音声合成（他の機械のゲートウェイが、振り分けの候補を知るため。チャットの一覧には混ぜない）
        from app.models_mgmt import gateway_infer

        return {"object": "list", "data": await asyncio.to_thread(gateway_infer.local_models)}
    upstream = upstream_base()
    if upstream:
        return await _relay_to_upstream(request, upstream, "GET", "/models")
    from app.models_mgmt import compaction, local_llm, runtime_provider

    llms = await asyncio.to_thread(local_llm.llm_instances)
    from app.models_mgmt import nodes

    # autoを先頭に置く。クライアントが特定モデルを名指ししない限り、Models で選んだランタイムのモデルへ流れる。
    data = [{"id": AUTO_MODEL, "object": "model", "owned_by": "control-deck",
             "runtime": "auto"}] if llms or await asyncio.to_thread(lambda: nodes.hand_models(asleep=True)) else []
    # vision（画像を読めるか。Models の「画像」と同じ判定）と loaded は互換性を壊さない追加項目。
    # 画面の見た目の関門（maintenance/visual_review.py）が、画像を読めるローカルのモデルを選ぶのに使う。
    data += [{"id": str(i["alias"]), "object": "model", "owned_by": "control-deck",
              "runtime": str(i.get("runtime") or ""), "vision": instance_sees_images(i),
              "loaded": bool(i.get("loaded")), "ctx": compaction.window_of(i),      # ctx（1 要求で使える窓）は代理と同じ約束の名前。0 は不明
              "tools": runtime_provider.tools_of(str(i.get("runtime") or ""))} for i in llms]
    # 登録した推論ノードのモデル（この機械に同じ名前があれば重ねない）。外れているノードのものは出さない（眠っていて起こせるものは state つきで残す）。
    from app.models_mgmt import nodes as inference_nodes

    seen = {str(i["alias"]) for i in llms}
    for node in await asyncio.to_thread(inference_nodes.list_nodes):
        managed = bool(node.get("provider"))
        # RunPod（外部の GPU）は上限の未設定・到達の間も一覧には並べる（ローカルと同じ並び。使えない理由は state に出す）
        available = inference_nodes.is_available(node)
        asleep = not available and inference_nodes.is_wakeable(node)
        if not (available or asleep or (managed and node.get("enabled", True))):
            continue
        for model_id in node.get("models") or []:
            if model_id not in seen:
                seen.add(model_id)
                fact = inference_nodes.fact_of(node, model_id)
                row = {"id": model_id, "object": "model", "owned_by": node["id"], "runtime": f"node:{node['id']}",
                       "vision": bool(fact.get("vision")), "loaded": not asleep and inference_nodes.has_loaded(node, model_id),
                       "ctx": int(fact.get("ctx") or 0), "tools": bool(fact.get("tools")), "node": node["id"]}
                if asleep:
                    row["state"] = "asleep"          # 使うと起こす
                if inference_nodes.on_this_machine(node) and inference_nodes.is_hand(node):
                    row["here"] = True               # この機械の中の実行環境。ここを登録した別の機械は、この機械の物とみなしてよい
                if managed:
                    row.update(provider=node["provider"], external=True, on_demand=True,
                               state=inference_nodes.view(node)["status"])
                data.append(row)
    # 外部のフロンティアモデル。使ってよいかは呼び出しのときに呼び出し元ごとに判定する。
    from app.models_mgmt import cloud

    data += [{"id": item["id"], "object": "model", "owned_by": item["provider"], "runtime": "cloud",
              "external": True} for item in await asyncio.to_thread(cloud.enabled_models)]
    return {"object": "list", "data": data}


@router.post("/v1/models/{model}/load")
async def gateway_load_model(model: str, request: Request):
    """モデルの切り替え要請。指定のモデルを載せ、応答できるようになったら返す。

    レビューの前に Maya-S へ、開発に戻るときに Flash-Next へ、のように使い手が
    切り替えを先回りできる。通常の要求でも同じ切り替えは自動で起きるので、これは
    待ち時間を先に払うための入口である。推論中のモデルは止めない（解放は推論が
    終わるまで待ち、待ちきれなければ見送る）。
    """
    _authorize(request)
    await _gate(request)
    import time
    from app.models_mgmt import local_llm, swap_scheduler

    instance = await asyncio.to_thread(resolve_instance, model)
    alias = str(instance["alias"])
    if not local_llm.answers_to(instance, model):
        raise HTTPException(status_code=404, detail=f"登録されていないモデルです: {model}")
    started = time.monotonic()
    already = bool(instance.get("loaded"))
    # 載せ替えは調停役が順番に行う（実行中の要求は切らない。待たせて 503 にしない）。
    ticket = await swap_scheduler.acquire(alias, request=request, kind="load")
    try:
        if ticket.needs_load:
            # 載せ替えを要さないモデル（並べて起動できる llama.cpp など）は、従来どおりこの要求が起動する。
            from app.models_mgmt import model_turn

            async with _model_startup(alias, request):
                try:
                    await _prepare_switch(alias)
                    ready = await _wait_for_client(
                        asyncio.create_task(local_llm.ensure_ready(alias, timeout_seconds=900)), request)
                finally:
                    model_turn.give_back(only_mine=True)
            if not ready:
                logger.warning("モデルの起動に失敗したため 503 を返します（/load）: model=%s", alias)
                _announce_load_failed(alias)
                raise HTTPException(status_code=503, detail=vram_gate.why(alias, f"モデル {alias} の起動に失敗しました"),
                                    headers={"Retry-After": "10"})
    finally:
        ticket.release()
    return {"model": alias, "ready": True, "already_loaded": already,
            "seconds": round(time.monotonic() - started, 1)}


def _sse_usage(buffer: bytearray, chunk: bytes) -> dict | None:
    """SSE の流れから最後の usage を拾う（本文は見ない）。"""
    buffer.extend(chunk)
    usage = None
    while b"\n" in buffer:
        line, _, rest = bytes(buffer).partition(b"\n")
        buffer[:] = rest
        if line.startswith(b"data:") and b'"usage"' in line:
            try:
                value = json.loads(line[5:].strip())
                if isinstance(value.get("usage"), dict):
                    usage = value["usage"]
            except ValueError:
                continue
    return usage


def _redaction_headers(request: Request) -> dict:
    """守りが要求の一部を伏せたとき、その数を返す（本文は無い）。呼び出し側（調査の進捗など）が「N か所伏せました」と出せる。"""
    got = getattr(getattr(request, "state", None), "content_guard_redacted", None)
    return {"X-Control-Deck-Redacted": f"spans={got[0]};chars={got[1]}"} if got else {}


async def _keep_in_hand(request: Request, payload: dict) -> bool:
    """クラウドへ送る前に聞く決まりなら、聞く（409 needs_ask）。人の待っていない仕事は聞けないので、手元の「自動」に替えて True。"""
    from app.models_mgmt import cloud, node_router, usage_placement

    model, header = str(payload["model"]), request.headers.get(CLIENT_HEADER, "")
    caller = header if header in cloud.CALLERS else "api"
    if not await asyncio.to_thread(cloud.usable, model, caller=caller):          # もともと送れない頼みは、聞かずに元の理由を返す
        return False
    node_router.mark_background(request, usage_placement.usage_of_headers(request.headers))
    node_router.mark_turn(node_router.read_turn(request))
    held = await asyncio.to_thread(node_router.outside_held, model, caller)
    if held is None:
        return False
    if held.status_code != 503:
        raise held
    node_router._record(model=model, chosen=None, skipped="家の外の AI は、聞いてから使う設定です。人の待っていない仕事なので、手元のモデルで続けます")  # noqa: SLF001
    payload["model"] = "auto"
    return True


async def _cloud_chat(request: Request, payload: dict):
    """外部のフロンティアモデルへ転送する（docs/PLAN-frontier-models.md）。GPU の受け入れ制御は通らない。"""
    from app.models_mgmt import cloud, content_guard

    refuse_confidential_cloud(request, str(payload.get("model") or ""))
    # 最後の関所: 機密の印が無くても、本文が守るデータの写しなら断る（どの道から来た要求でも）
    await content_guard.refuse_protected_content(request, payload)
    header = request.headers.get(CLIENT_HEADER, "")
    caller = header if header in cloud.CALLERS else "api"
    try:
        target = await asyncio.to_thread(cloud.resolve, str(payload["model"]), caller=caller)
    except cloud.CloudError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from None
    body = dict(payload, model=target.model)
    headers = {"Authorization": f"Bearer {target.api_key}"}
    if target.provider == "openrouter":
        # 費用を応答に含めてもらう（月の上限の計算に使う）。
        body["usage"] = {"include": True}
        headers["X-Title"] = "ControlDeck"
        # データの扱い（利用者の設定）。呼び出し元が付けた provider の指定より強く、緩めさせない。
        routing = target.routing()
        if routing:
            body["provider"] = {**(body.get("provider") if isinstance(body.get("provider"), dict) else {}), **routing}
    url = f"{target.base_url}/chat/completions"
    timer = cloud.begin_call(target, caller)
    if body.get("stream"):
        body.setdefault("stream_options", {"include_usage": True})
        client = httpx.AsyncClient(verify=shared_ssl_context(), timeout=httpx.Timeout(600, connect=20), follow_redirects=False)
        try:
            upstream = await client.send(client.build_request("POST", url, json=body, headers=headers), stream=True)
        except (Exception, asyncio.CancelledError) as exc:
            await client.aclose()
            await asyncio.to_thread(cloud.record_usage, target, caller, None, status_code=502, timer=timer)
            raise HTTPException(status_code=502, detail="外部のプロバイダに接続できませんでした") from exc
        if upstream.status_code >= 400:
            await upstream.aread()
            await upstream.aclose()
            await client.aclose()
            await asyncio.to_thread(cloud.record_usage, target, caller, None, status_code=upstream.status_code,
                                    timer=timer, headers=upstream.headers)
            raise HTTPException(status_code=502 if upstream.status_code >= 500 else upstream.status_code,
                                detail=f"外部のプロバイダがエラーを返しました（HTTP {upstream.status_code}）")

        async def relay():
            pending = bytearray()
            usage = None
            try:
                async for chunk in upstream.aiter_bytes():
                    usage = _sse_usage(pending, chunk) or usage
                    cloud.note_stream(timer, chunk)
                    yield chunk
            finally:
                await upstream.aclose()
                await client.aclose()
                await asyncio.to_thread(cloud.record_usage, target, caller, usage, status_code=200, timer=timer,
                                        headers=upstream.headers)

        async def finish() -> None:
            # relay が一度も始まらない（クライアントが先に切れた等）と、relay の finally は走らない。
            # 応答の終わりで必ず走るこの後始末が、上流の接続を返す（二重に呼んでよい）。
            # クラウドには GPU の lease・調停役の枠が無いので release_all は呼ばない（ローカルの処理の中だけにある関数。
            # 2026-11-29 本番: クラウドの流し込みの応答が終わるたびに NameError: release_all が出ていた）。
            try:
                await upstream.aclose()
            finally:
                await client.aclose()

        return StreamingResponse(relay(), media_type="text/event-stream", background=BackgroundTask(finish),
                                 headers=_redaction_headers(request))
    try:
        async with httpx.AsyncClient(verify=shared_ssl_context(), timeout=httpx.Timeout(600, connect=20), follow_redirects=False) as client:
            response = await client.post(url, json=body, headers=headers)
    except httpx.HTTPError as exc:
        await asyncio.to_thread(cloud.record_usage, target, caller, None, status_code=502, timer=timer)
        raise HTTPException(status_code=502, detail="外部のプロバイダに接続できませんでした") from exc
    except asyncio.CancelledError:
        cloud.abandon_call(timer)  # 呼び出し元が切れた。実行中の表示に残さない
        raise
    try:
        data = response.json()
    except ValueError:
        data = {}
    await asyncio.to_thread(cloud.record_usage, target, caller,
                            data.get("usage") if isinstance(data, dict) else None, status_code=response.status_code,
                            timer=timer, headers=response.headers)
    if response.status_code >= 400:
        raise HTTPException(status_code=502 if response.status_code >= 500 else response.status_code,
                            detail=f"外部のプロバイダがエラーを返しました（HTTP {response.status_code}）")
    return JSONResponse(content=data, headers=_redaction_headers(request))


# 「いま前景で使われているか」を数える（Noesis など背景の利用者が、空いているときだけ流すため）。
# 要求ヘッダー X-LLM-Priority: background の要求は背景、無ければ前景。時刻は前景の開始と終了の両方で更新する。
PRIORITY_HEADER = "x-llm-priority"
_usage: dict[str, Any] = {"foreground": 0, "background": 0, "last_foreground_at": None}
_lent: set[object] = set()               # ほかの機械から回ってきて、いま動かしている推論（自動の更新が、途中で再起動しないため）


def lending() -> int:
    return len(_lent)


def _lend_mark(request: Request) -> object:
    """ほかの機械から回ってきた依頼なら、動いている間の印を付ける。終わったら _lent.discard へ。"""
    from app.models_mgmt import node_router

    mark = object()
    if node_router.is_relayed(request):
        _lent.add(mark)
    return mark


@contextmanager
def _lend(request: Request):
    mark = _lend_mark(request)
    try:
        yield
    finally:
        _lent.discard(mark)


def _clean_caller(request: Request) -> str:
    """使用の記録の呼び出し元（識別ヘッダ。無ければ api。visual-review など CALLERS に無い名乗りもそのまま記録する）。"""
    return re.sub(r"[^A-Za-z0-9_\-]", "_", request.headers.get(CLIENT_HEADER, "")[:32]) or "api"


def _is_background(request: Request) -> bool:
    return (request.headers.get(PRIORITY_HEADER) or "").strip().lower() == "background"


def _usage_begin(background: bool, mark: object = None) -> list[Any]:
    """処理中の数を 1 つ増やす（mark は _lend_mark の印）。返す札は _usage_end に渡す（二重に呼んでも 1 回しか戻らない）。"""
    _usage["background" if background else "foreground"] += 1
    if not background:
        _usage["last_foreground_at"] = time.time()
    return [background, False, mark]


def _usage_end(token: list[Any]) -> None:
    if token[1]:
        return
    token[1] = True
    _lent.discard(token[2])
    background = token[0]
    key = "background" if background else "foreground"
    _usage[key] = max(0, _usage[key] - 1)
    if not background:
        _usage["last_foreground_at"] = time.time()


@router.get("/v1/status")
async def gateway_status(request: Request):
    """ゲートウェイがいま前景で使われているか。背景（X-LLM-Priority: background）の要求は数えない。"""
    _authorize(request)
    upstream = upstream_base()
    if upstream:
        return await _relay_to_upstream(request, upstream, "GET", "/status")
    from app.models_mgmt import local_llm

    llms = await asyncio.to_thread(local_llm.llm_instances)
    return {"active_requests": _usage["foreground"], "background_requests": _usage["background"],
            "last_foreground_at": _usage["last_foreground_at"],
            "loaded": [str(i["alias"]) for i in llms if i.get("loaded")], "now": time.time()}


@router.post("/v1/embeddings")
async def gateway_embeddings(request: Request):
    """OpenAI 互換の埋め込み。鍵・受け入れ・ノードへの振り分け（次元の違うノードへは振らない）は gateway_infer。"""
    _authorize(request)
    await _gate(request, task=False)
    from app.models_mgmt import gateway_infer

    with _lend(request):
        return await gateway_infer.http_embeddings(request)


@router.post("/v1/rerank")
async def gateway_rerank(request: Request):
    """Cohere／Jina 互換の rerank（model・query・documents・top_n → results[{index, relevance_score}]）。"""
    _authorize(request)
    await _gate(request, task=False)
    from app.models_mgmt import gateway_infer

    with _lend(request):
        return await gateway_infer.http_rerank(request)


@router.post("/v1/audio/transcriptions")
async def gateway_transcriptions(request: Request):
    """OpenAI 互換の音声認識（multipart: file・model・language → {text}）。25MiB まで。"""
    _authorize(request)
    from app.models_mgmt import gateway_infer

    with _lend(request):
        return await gateway_infer.http_transcriptions(request)


@router.post("/v1/audio/speech")
async def gateway_speech(request: Request):
    """OpenAI 互換の音声合成（model・input・voice・speed・response_format → 音声のバイト）。"""
    _authorize(request)
    from app.models_mgmt import gateway_infer

    with _lend(request):
        return await gateway_infer.http_speech(request)


@router.get("/v1/node")
async def gateway_node(request: Request):
    """ノードの自己紹介と状態（機械・版・役割・モデル・GPU・空き枠・仕事の数・電源）。形は node-agent の /status と同じ語（node_status.py）。
    司令塔（別の機械の ControlDeck）の健康確認が読む。鍵はゲートウェイの鍵（他の口と同じ _authorize）。"""
    _authorize(request)
    from app.models_mgmt import node_status

    return await asyncio.to_thread(node_status.build, dict(_usage))


@router.post("/v1/chat/completions")
async def gateway_chat(request: Request):
    """処理中の数を数えてから _gateway_chat へ渡す。ストリームは送り終わり・切断で戻す。"""
    chain = llm_trace.begin_chain()          # 鎖の段ごとの時間（記録だけ。振る舞いは変えない）
    with llm_trace.stage("auth"):
        _authorize(request)
        await _gate(request)
    token = _usage_begin(_is_background(request), _lend_mark(request))
    try:
        response = await _answer_or_hold(request)
    except BaseException:
        _usage_end(token)
        if chain is not None:
            chain.finish()
        raise
    if not isinstance(response, StreamingResponse):
        _usage_end(token)
        if chain is not None:
            chain.finish()
        return response
    inner = response.body_iterator

    async def counted():
        try:
            async for chunk in inner:
                yield chunk
        finally:
            _usage_end(token)
            if chain is not None:
                chain.finish()

    response.body_iterator = counted()
    previous = response.background

    async def finish_count() -> None:
        # 本文が一度も流れずに切れても、応答の終わりで必ず戻す。
        try:
            if previous is not None:
                await previous()
        finally:
            _usage_end(token)
            if chain is not None:
                chain.finish()

    response.background = BackgroundTask(finish_count)
    return response


def _model_gone(alias: str, exc: Exception) -> HTTPException:
    """転送の途中でモデルの側が切れた（止めた・落ちた）。理由の分からない 500 にしない。"""
    logger.warning("モデル %s との接続が答えの途中で切れました: %s", alias, type(exc).__name__)
    return HTTPException(status_code=502, detail=f"モデル {alias} が答えの途中で止まりました。もう一度送ってください")


async def _retry_after_connect_failure(alias: str) -> bool:
    """P1: 使い回した一覧が古くて接続に失敗したとき、一覧を捨てて起動の確認をやり直す（1 要求につき 1 回だけ呼ぶ）。

    設定 gateway_reuse_instances が切なら何もしない（今までどおり、接続の失敗はそのまま返す）。"""
    from app.models_mgmt import local_llm

    if not local_llm._reuse_enabled():
        return False
    local_llm.invalidate_instances()
    logger.warning("転送先へ接続できないため、一覧を引き直して 1 回だけやり直します: model=%s", alias)
    return bool(await local_llm.ensure_ready(alias, timeout_seconds=420))


# 答えの頭（ヘッダー）を待つ時間。これより長くかかるストリームの要求には先に 200 を返し、待ちの合図を流す。
# OpenAI 互換のクライアントは頭が来ないと打ち切って送り直す（OpenCode は 300 秒）。大きいモデルの起動・順番待ち・
# 長い入力の読み込みはそれを超えるので、送り直しが列に積まれ、いつまでも答えが返らなかった（2026-12-31）。
HOLD_AFTER_SEC = 45.0
HOLD_EVERY_SEC = 10.0


def _hold_error(status: int, detail: object) -> bytes:
    """200 を返した後の失敗。空の応答に見せず、OpenAI 互換の error の塊として流す。"""
    error = detail.get("error") if isinstance(detail, dict) and isinstance(detail.get("error"), dict) else None
    error = error or {"message": detail if isinstance(detail, str) else json.dumps(detail, ensure_ascii=False),
                      "type": "server_error" if status >= 500 else "invalid_request_error"}
    return ("data: " + json.dumps({"error": {**error, "code": error.get("code") or status}}, ensure_ascii=False)
            + "\n\n").encode()


async def _client_left(request: Request) -> None:
    """相手が切るまで待つ。is_disconnected() は middleware の下では切断後も False のままなので、受け口そのものを待つ。"""
    try:
        while (await request.receive())["type"] != "http.disconnect":
            pass
    except Exception:  # noqa: BLE001 - 読めない受け口を「切れた」とはみなさない
        await asyncio.Event().wait()


_cleanups: set[asyncio.Task] = set()


def _dropper(task: asyncio.Task):
    """転送を取り消し、接続・GPU の借り受け・順番の枠を返す後始末。何度呼んでも 1 回だけ走る。

    切断の後の応答は、終わるまで繰り返し取り消される。後始末がその取り消しを受けると、途中で止まって借り受けが残り、
    以後の載せ替えがずっと待つので、別の task で最後まで動かす。
    """
    cleaning: asyncio.Task | None = None

    async def clean() -> None:
        if not task.done():
            task.cancel()
        await asyncio.wait((task,))
        if not task.cancelled() and task.exception() is None and (after := task.result().background) is not None:
            await after()

    async def drop() -> None:
        nonlocal cleaning
        if cleaning is None:
            cleaning = asyncio.create_task(clean())
            _cleanups.add(cleaning)
            cleaning.add_done_callback(_cleanups.discard)
        await asyncio.shield(cleaning)

    return drop


async def _answer_or_hold(request: Request):
    """_gateway_chat を動かす。答えの頭が HOLD_AFTER_SEC で来ないストリームの要求は、合図を流しながら待つ。

    待っている間に相手が切ったら転送も取り消す（切れた要求のためにモデルを動かし続けない）。
    別の機械から回ってきた要求は先送りしない。手前の機械が「だめなら次の機械へ」を選べるよう、失敗は状態の番号で返す。
    """
    from app.models_mgmt import node_router

    try:
        payload = await request.json()          # 本文は Request が覚えるので、中でもう一度読める
        stream = isinstance(payload, dict) and bool(payload.get("stream"))
    except ValueError:
        stream = False                          # 形の誤りは中で 400 にする
    task = asyncio.create_task(_gateway_chat(request))
    left = asyncio.create_task(_client_left(request))
    drop = _dropper(task)
    try:
        await asyncio.wait((task, left), return_when=asyncio.FIRST_COMPLETED,
                           timeout=HOLD_AFTER_SEC if stream and not node_router.is_relayed(request) else None)
        if task.done():
            return await task
        if left.done():
            raise HTTPException(status_code=499, detail="クライアントが切断しました")
    except BaseException:
        await drop()
        raise
    finally:
        left.cancel()

    async def held():
        try:
            while not task.done():
                yield b": waiting\n\n"          # SSE の注釈。中身としては読まれない
                await asyncio.wait((task,), timeout=HOLD_EVERY_SEC)
            try:
                response = await task
            except HTTPException as exc:
                yield _hold_error(exc.status_code, exc.detail)
                return
            except Exception as exc:  # noqa: BLE001 - 200 を返した後なので、500 の代わりに理由を流す
                logger.exception("待たせた要求に答えられませんでした")
                yield _hold_error(500, f"モデルが答えられませんでした（{type(exc).__name__}）")
                return
            if isinstance(response, StreamingResponse):
                # 頭（200）はもう返したので、答えた機械・代わりに答えた印は、見出しの代わりに注釈の行で伝える（runtime_provider が読む）
                state = getattr(request, "state", None)
                yield f": answered {getattr(state, 'node_chosen', '') or '-'} {getattr(state, 'stood_in', '') or '-'}\n\n".encode()
                async for chunk in response.body_iterator:
                    yield chunk
                return
            try:
                detail = json.loads(response.body)
            except ValueError:
                detail = "モデルの答えを読めませんでした"
            yield _hold_error(response.status_code, detail)
        finally:
            await drop()

    # 本文が一度も流れずに切れたときも、応答の終わりで必ず返す。
    return StreamingResponse(held(), media_type="text/event-stream", background=BackgroundTask(drop))


# 答えの終わりの印。どれも無いまま閉じたら、モデルが途中で止まっている。
_STREAM_END = re.compile(rb'\[DONE\]|"finish_reason"\s*:\s*"|"error"\s*:')


async def _gateway_chat(request: Request):
    """受け入れ制御を挟んでローカルランタイムへ転送する。stream もそのまま中継する。"""
    upstream = upstream_base()
    if upstream:
        return await _relay_to_upstream(request, upstream, "POST", "/chat/completions", await request.body())
    from app.models_mgmt import llm_admission, local_llm

    try:
        with llm_trace.stage("parse"):
            payload = await request.json()
    except ValueError:
        raise HTTPException(status_code=400, detail="JSONボディが不正です") from None
    if str(payload.get("model") or "").startswith("cloud:"):
        chain = llm_trace.current_chain()
        if chain is not None:
            chain.done = True        # 外部への転送は鎖の記録の対象外（クラウドの使用は cloud-usage.jsonl）
        refuse_confidential_cloud(request, str(payload.get("model") or ""))
        payload.pop("ablate", None)          # 拒否の除去は手元の Maya だけ（クラウドへは送らない）
        if not await _keep_in_hand(request, payload):
            return await _cloud_chat(request, payload)
        if chain is not None:
            chain.done = False
    asked = str(payload.get("model") or "")
    settled = await asyncio.to_thread(settle_auto, asked)
    if settled != asked:
        payload["model"] = settled
    # 推論ノード（登録した別の機械）へ振る（models_mgmt/node_router.py）。先頭の候補がこの機械なら従来の経路へ進む。
    # 守る資料の要求は手元のノードだけ。全部落ちていればクラウドへ逃がさず 503。
    from app.models_mgmt import auto_spread, node_router, runpod_auto

    confidential = is_confidential_request(request)
    data_class = runpod_auto.class_of(request.headers)        # 要求が名乗る資料の区分（付けない経路は「分からない」）
    if runpod_auto.is_protected(data_class):
        confidential = True                                    # 守る区分を名乗る要求は手元のノードだけ（クラウド・RunPod へは出さない）
    intent = node_router.intent_of(request)
    from app.models_mgmt import usage_placement

    usage = usage_placement.usage_of_headers(request.headers)        # 用途ごとの「どの機械で動かすか」（usage_placement）
    node_router.mark_background(request, usage)                      # 背景の仕事は、眠っている機械を起こさない
    stands = await asyncio.to_thread(node_router.will_stand, request, asked, usage)      # 選んだ機械が使えなければ、この機械で答える依頼か
    node_router.expect_stand(stands, node_router.read_turn(request))
    if not confidential:
        # RunPod を要る要求（目録の印・手元に載らない大きさ）は、区分が public・open・dev のときだけ自動で準備する。
        # 区分が分からない要求は準備せず 403（費用の守りは prepare の中）。
        await runpod_auto.ensure_for_request(str(payload.get("model") or ""), data_class)
    try:
        plan = await node_router.plan_with_wake(str(payload.get("model") or ""), intent, confidential, data_class, usage=usage, asked=asked,
                                                here=node_router.is_relayed(request))      # 別の機械から回ってきた依頼は、この機械の中だけで動かす
        if not node_router.is_relayed(request):
            plan = await auto_spread.reach(payload, plan, asked=asked, usage=usage)      # 「自動」は、空いている手元の機械へも分ける
        plan = await node_router.guard_external(request, payload, plan)
        if plan is not None:
            node_response = await node_router.dispatch(request, payload, plan, confidential=confidential, usage=usage)
            if node_response is not None:
                node_router.note_answer(usage, asked, getattr(request.state, "node_chosen", ""), getattr(request.state, "node_model", ""))
                chain = llm_trace.current_chain()
                if chain is not None:
                    chain.done = True        # ノードへの転送は鎖の記録の対象外（この機械の GPU の調停・起動を通らない）
                return node_response
        with llm_trace.stage("resolve"):
            instance = await asyncio.to_thread(resolve_instance, str(payload.get("model") or ""))
    except node_router.MachineDown as exc:
        # 選んだモデルの機械が使えない（落ちている・寝ている・切れた・ゲーム中）ときだけ、代わりが答える（node_router.stand_in）。
        # 設定の食い違い・枠の満杯などの 409/503 は MachineDown ではないので、そのまま返る
        if not stands:
            if node_router.is_background() and exc.status_code == 503:
                raise HTTPException(status_code=503, headers={"Retry-After": "300"},
                                    detail=f"{exc.detail}。背景の仕事なので、この機械では代わりに答えません（次の回に回します）") from exc
            raise
        stood = await asyncio.to_thread(node_router.stand_in, request, payload, asked=asked, usage=usage, confidential=confidential)
        if stood is None:
            raise
        instance, others = stood
        if others:
            # この機械のモデルも使えない（メモリーが足りない・収まらない など）: 起きている手元の別の機械を先に試す。全部だめなら、この機械で空きを待つ
            here = [node_router.Candidate(node_router.nodes.LOCAL_ID, None, False, 1, 0.0, False, 0.0, True)] if instance is not None else []
            try:
                node_response = await node_router.dispatch(request, payload, [*others, *here], confidential=confidential, usage=usage)
            except HTTPException as failed:
                raise node_router.nothing_left(request) from failed
            if node_response is not None:
                chosen = next((c for c in others if c.id == getattr(request.state, "node_chosen", "")), others[0])
                node_router.settle_stand(request, chosen, chosen.model)
                node_router.note_answer(usage, asked, chosen.id, chosen.model)
                return node_response
        if instance is None:
            raise node_router.nothing_left(request) from exc
    alias, port = str(instance["alias"]), int(instance["port"])
    caller = _clean_caller(request)
    # 載せ替えの調停 → 起動の直列 → GPU の借り受け → 起動の確認は llm_admission.admit に 1 つにまとめた
    # （中身は gateway_chat から移しただけ。内部の直結・Add-on 用 AI ゲートウェイも同じものを呼べる）。
    # 載せ替え = 要求の時点でそのモデルが載っていなかったとき「だけ」。順番待ち（ticket.waited）は wait_ms に
    # 入るので、載せ替えとは数えない（並列で待たされただけのものを載せ替えと数えていた誤りを直した）。
    try:
        admission = await llm_admission.admit(alias, request, loaded=bool(instance.get("loaded")))
    except HTTPException as exc:
        if exc.status_code == 503 and getattr(getattr(request, "state", None), "stand_trouble", ""):      # 選んだ機械が使えず、この機械も空きを待ち切れなかった
            raise node_router.nothing_left(request) from exc
        raise
    adapter, lease_id, renew, ticket, swapped = (
        admission.adapter, admission.lease_id, admission.renew, admission.ticket, admission.swapped)
    if getattr(getattr(request, "state", None), "stood_in", ""):
        node_router.settle_stand(request, None, alias)          # この機械が代わりに答えると決まった（受け入れを通った）。その回の来歴に残す
    node_router.note_answer(usage, asked, node_router.nodes.LOCAL_ID, alias)
    release_all = admission.release

    try:
        with llm_trace.stage("admit"):
            await _admit(alias, port, payload)
            payload["model"] = "strata" if instance.get("runtime") == "strata" else alias
            _route_ablate(payload, instance)
            if instance.get("runtime") == "maya-s":
                await _fit_maya_output(payload, port)
            elif instance.get("runtime") == "sly-radiance":
                await _fit_sly_output(payload, alias)
            elif instance.get("runtime") in PROCESS_RUNTIMES:
                from app.models_mgmt import local_llm

                server = local_llm.module_for(str(instance["runtime"]))
                try:
                    await asyncio.to_thread(server.prepare, payload, instance)
                except ValueError as exc:
                    raise HTTPException(status_code=400, detail=str(exc)) from exc
                _clamp_output(payload, await server.prompt_room(alias, payload.get("messages") or []))
            headers = await asyncio.to_thread(_runtime_headers, instance)
    except (Exception, asyncio.CancelledError):
        await release_all()
        raise
    target = f"http://127.0.0.1:{port}/v1/chat/completions"

    def note_stream_phase(chunk: bytes) -> None:
        """いま推論を書いているか、本文を書いているかを記録する。

        llama.cpp は推論の中身を reasoning_content として流す。slot の状態には
        出ないので、流れを見るしかない。判定は「その塊に reasoning_content が
        入っているか」だけで、中身は読まない。
        """
        if not chunk:
            return
        try:
            from app.models_mgmt.llama import set_stream_phase

            if b'"reasoning_content"' in chunk:
                set_stream_phase(port, "think")
            elif b'"content"' in chunk:
                set_stream_phase(port, "generate")
        except Exception:  # noqa: BLE001 - 表示のための記録が推論を止めない
            return

    def clear_stream_phase() -> None:
        try:
            from app.models_mgmt.llama import set_stream_phase

            set_stream_phase(port, None)
        except Exception:  # noqa: BLE001
            return

    def record_first_token(started_at: float) -> None:
        from app.resources.broker import broker as resource_broker

        try:
            resource_broker.telemetry.record_first_token(
                local_llm.residency_key_for_alias(alias),
                asyncio.get_running_loop().time() - started_at,
            )
        except Exception:  # noqa: BLE001 - telemetry must not affect inference
            return

    chain = llm_trace.current_chain()

    def chain_ms() -> float:
        return chain.elapsed_ms() if chain is not None else 0.0

    def note_first_token(started_at: float) -> None:
        """最初の応答までの時間（転送の開始から）を鎖へ足して、鎖の記録を確定する。"""
        if chain is not None:
            chain.add("first_token", (asyncio.get_running_loop().time() - started_at) * 1000)
            chain.finish()

    if payload.get("stream"):
        # 本文を流し始める前に転送先の応答行を見る。エラーをそのまま 200 の
        # 空ストリームとして返すと、OpenAI互換クライアントは「中身の無い応答」
        # として扱い、原因が見えないまま同じ要求を再送し続ける（実際に
        # llama.cpp の grammar エラーが無限リトライになった）。
        client = httpx.AsyncClient(verify=shared_ssl_context(), timeout=None)
        try:
            with llm_trace.stage("forward"):
                try:
                    upstream = await client.send(
                        client.build_request("POST", target, json=payload, headers=headers), stream=True,
                    )
                except httpx.ConnectError:
                    if not await _retry_after_connect_failure(alias):
                        raise
                    upstream = await client.send(
                        client.build_request("POST", target, json=payload, headers=headers), stream=True,
                    )
        except (Exception, asyncio.CancelledError) as exc:
            try:
                await client.aclose()
            finally:
                await release_all()
            if isinstance(exc, httpx.TransportError):
                raise _model_gone(alias, exc) from exc
            raise
        if upstream.status_code >= 400:
            body = await upstream.aread()
            await upstream.aclose()
            await client.aclose()
            try:
                _record_gateway_oom(alias, lease_id, upstream)
            finally:
                await release_all()
            return JSONResponse(
                status_code=upstream.status_code, content=_upstream_error(alias, body),
            )

        async def relay():
            # ストリームはクライアントへそのまま流す。ここで加工しない。
            #
            # 覗くのは「いま推論を書いているのか、本文を書いているのか」だけである。
            # slot の状態には現れず（/slots は is_processing と n_decoded しか
            # 返さない）、応答の流れにしか出ない。前処理・推論・本文で速さの意味が
            # 違うので、同じ「tok/s」として出すと読めない。
            started_at = asyncio.get_running_loop().time()
            first = True
            from app.models_mgmt import live_stats
            timing = live_stats.begin(port, caller=caller, kind="gateway", model=alias,
                                      wait_ms=chain_ms(), swapped=swapped)
            pending = bytearray()
            usage = None
            tail, ended = b"", False
            try:
                async for chunk in upstream.aiter_bytes():
                    ended = ended or bool(_STREAM_END.search(tail + chunk))
                    tail = chunk[-32:]
                    if first and chunk and (not chunk.startswith(b":") or b"\ndata:" in chunk):   # 注釈（読み込みの進み）は最初の答えではない
                        record_first_token(started_at)
                        first = False
                        note_first_token(started_at)
                    note_stream_phase(chunk)
                    try:
                        usage = live_stats.feed_sse(timing, chunk, pending) or usage
                    except Exception:  # noqa: BLE001 - display only
                        pass
                    yield chunk
                if not ended:
                    raise httpx.RemoteProtocolError("答えの終わりの印がありません")
            except httpx.TransportError as exc:
                # 頭（200）を返した後にモデルが止まった・落ちた。空の答えに見せると、相手は同じ要求を送り直し続ける。
                gone = _model_gone(alias, exc)
                yield _hold_error(gone.status_code, gone.detail)
            finally:
                live_stats.end(timing, usage, timing.timings)
                clear_stream_phase()
                await upstream.aclose()
                await client.aclose()
                await release_all()

        async def finish() -> None:
            # relay が一度も始まらない（クライアントが先に切れた等）と、relay の finally は走らない。
            # 応答の終わりで必ず走るこの後始末が、上流の接続・lease・調停役の枠を返す（どれも二重に呼んでよい）。
            try:
                await upstream.aclose()
            finally:
                try:
                    await client.aclose()
                finally:
                    await release_all()

        return StreamingResponse(relay(), media_type="text/event-stream", background=BackgroundTask(finish))

    try:
        started_at = asyncio.get_running_loop().time()
        from app.models_mgmt import live_stats
        timing = live_stats.begin(port, caller=caller, kind="gateway", model=alias,
                                  wait_ms=chain_ms(), swapped=swapped)
        content = None
        upstream = None      # 上の upstream（中継先の URL）と名前が重なるので、転送の応答が無いときは None にする
        try:
            with llm_trace.stage("forward"):
                async with httpx.AsyncClient(verify=shared_ssl_context(), timeout=None) as client:
                    try:
                        upstream = await client.post(target, json=payload, headers=headers)
                    except httpx.ConnectError:
                        if not await _retry_after_connect_failure(alias):
                            raise
                        upstream = await client.post(target, json=payload, headers=headers)
        except httpx.TransportError as exc:
            raise _model_gone(alias, exc) from exc
        finally:
            try:
                body = upstream.json() if upstream is not None and upstream.status_code < 400 else {}
            except ValueError:
                body = {}
            live_stats.end(timing, body.get("usage") if isinstance(body, dict) else None,
                           body.get("timings") if isinstance(body, dict) else None)
        _record_gateway_oom(alias, lease_id, upstream)
        record_first_token(started_at)
        if chain is not None:
            chain.finish()
        try:
            content = upstream.json()
        except ValueError:
            # 転送先がJSONを返さなかった。握り潰すとクライアントには
            # 「空の成功」に見えるため、エラーとして明示する。
            return JSONResponse(
                status_code=upstream.status_code if upstream.status_code >= 400 else 502,
                content=_upstream_error(alias, upstream.content),
            )
        return JSONResponse(status_code=upstream.status_code, content=content)
    finally:
        await release_all()
