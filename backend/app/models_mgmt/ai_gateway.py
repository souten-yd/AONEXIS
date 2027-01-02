"""Capability-based AI target resolution for generic host consumers.

This module is deliberately inside ControlDeck. Callers such as add-ons ask for a
text or vision capability and never select llama.cpp, a port, or a model.
ControlDeck owns that policy and may change provider implementations without
changing the add-on contract.
"""
from __future__ import annotations

import asyncio
import ipaddress
from pathlib import Path
from urllib.parse import urlsplit

from dataclasses import dataclass, replace
from typing import Literal

from app.models_mgmt.container_runtime import LABELS, PROCESS_RUNTIMES


# vision.table（2026-12-04）: 表の読み取り専用の VLM（Sly-Radiance に登録した文書専用モデル。MinerU2.5 など）。ホストの内側（knowledge の
# pdf_ingest.vlm_ask の role="table"）だけが使う。Add-on の要求の型には出さない。登録が無ければ AITargetUnavailable（呼ぶ側が vision.analyze へ戻る）
AICapability = Literal["text.generate", "vision.analyze", "vision.table"]


class AITargetUnavailable(RuntimeError):
    """No configured model can satisfy the requested AI capability."""


@dataclass(frozen=True, slots=True)
class AITarget:
    base_url: str
    model: str
    # Internal ControlDeck detail. When true, execution must use the same Broker
    # lease/admission path as the public /llm gateway before calling the provider.
    gateway_managed: bool = False
    # 読み込みの途中（wait=False で聞いたときだけ付く）。頼めば、載るのを待って答える
    loading: bool = False


def _order(value: object) -> int:
    try:
        number = int(value or 0)
    except (TypeError, ValueError):
        return 1_000_000
    return number if number > 0 else 1_000_000


def _llama_target(capability: AICapability) -> AITarget:
    from app.models_mgmt import llama

    candidates = [
        item for item in llama.list_instances()
        if str(item.get("role", "llm")) == "llm"
    ]
    if capability == "vision.analyze":
        candidates = [item for item in candidates if str(item.get("mmproj_path") or "").strip()]
    if not candidates:
        raise AITargetUnavailable(f"{capability} に対応する llama.cpp モデルがありません")
    from app.models_mgmt.runtime_policy import get_policy
    preferred = get_policy().preferred_models.get("llama.cpp", "")
    candidates.sort(key=lambda item: (
        not bool(item.get("loaded")),
        str(item.get("alias")) != preferred,
        _order(item.get("order")),
        str(item.get("alias") or ""),
    ))
    selected = candidates[0]
    base_url = str(selected.get("base_url") or "").strip()
    model = str(selected.get("alias") or "").strip()
    if not base_url or not model:
        raise AITargetUnavailable("llama.cpp AI target の設定が不完全です")
    return AITarget(base_url=base_url, model=model, gateway_managed=True)


def _strata_target(capability: AICapability) -> AITarget:
    from app.models_mgmt import strata, strata_gateway
    if not strata.installed():
        raise AITargetUnavailable("Strataは未導入です")
    candidates = [item for item in strata_gateway.list_instances() if item.get("activated")]
    if capability == "vision.analyze":
        candidates = [item for item in candidates if item.get("vision", "on") != "off"]
    if not candidates:
        raise AITargetUnavailable(f"{capability} に対応する起動確認済みStrataモデルがありません")
    from app.models_mgmt.runtime_policy import get_policy
    preferred = get_policy().preferred_models.get("strata", "")
    selected = min(candidates, key=lambda item: (not item["loaded"], item["alias"] != preferred, item["alias"]))
    return AITarget(base_url=selected["base_url"], model=selected["alias"], gateway_managed=True)


def _radiance_target(capability: AICapability) -> AITarget:
    from app.models_mgmt import radiance
    if not radiance.installed():
        raise AITargetUnavailable("Radianceは未導入です")
    candidates = radiance.list_instances()
    if not candidates:
        raise AITargetUnavailable(f"{capability} に使えるRadianceモデルが登録されていません")
    # The containers carry their vision tower, so text and vision share one model.
    from app.models_mgmt.runtime_policy import get_policy
    preferred = get_policy().preferred_models.get("radiance", "")
    selected = min(candidates, key=lambda item: (not item["loaded"], item["alias"] != preferred, item["alias"]))
    return AITarget(base_url=selected["base_url"], model=selected["alias"], gateway_managed=True)


def _sly_radiance_target(capability: AICapability) -> AITarget:
    from app.models_mgmt import sly_radiance
    if not sly_radiance.installed():
        raise AITargetUnavailable("Sly-Radianceは未導入です")
    if capability == "vision.analyze":
        # The container runs with --limit-mm-per-prompt.image 0: text only.
        raise AITargetUnavailable("Sly-Radianceは画像を読めません（テキスト専用）")
    candidates = [item for item in sly_radiance.list_instances() if not item.get("doc_vlm")]      # 文書専用 VLM は一般の文章生成の宛先にしない
    if not candidates:
        raise AITargetUnavailable(f"{capability} に使えるSly-Radianceモデルが登録されていません")
    from app.models_mgmt.runtime_policy import get_policy
    preferred = get_policy().preferred_models.get("sly-radiance", "")
    selected = min(candidates, key=lambda item: (not item["loaded"], item["alias"] != preferred, item["alias"]))
    return AITarget(base_url=selected["base_url"], model=selected["alias"], gateway_managed=True)


def _process_target(runtime: str, capability: AICapability) -> AITarget:
    """Mac の常駐のランタイム（MLX・Splash）。"""
    from app.models_mgmt import local_llm
    from app.models_mgmt.runtime_policy import get_policy

    module, label = local_llm.module_for(runtime), LABELS[runtime]
    if not module.installed():
        raise AITargetUnavailable(f"{label} は未導入です")
    candidates = [item for item in module.list_instances() if capability != "vision.analyze" or item.get("vision")]
    if not candidates:
        raise AITargetUnavailable(f"{capability} に使える {label} モデルが登録されていません")
    preferred = get_policy().preferred_models.get(runtime, "")
    selected = min(candidates, key=lambda item: (not item["loaded"], item["alias"] != preferred, item["alias"]))
    return AITarget(base_url=selected["base_url"], model=selected["alias"], gateway_managed=True)


def _mlx_serving(capability: AICapability) -> str:
    """Splash が止まっている間に載っている、この仕事のできる MLX のモデル（無ければ空）。"""
    from app.models_mgmt import mlx, splash

    if not mlx.installed() or splash.running() is not None:
        return ""
    return next((item["alias"] for item in mlx.list_instances()
                 if item["loaded"] and (capability != "vision.analyze" or item.get("vision"))), "")


async def _mlx_instead_of_splash(capability: AICapability, wait: bool) -> Literal["", "loading", "ready"]:
    """Splash が止まっていて、この仕事のできる MLX のモデルが載っているか。読み込みの途中なら、決まるまで待つ:
    失敗して Splash が戻るときに、載らなかった MLX をもう一度起こして Splash をまた止めない。
    wait=False（状態を見せるだけの窓口）では待たず、途中なら loading と答える。"""
    from app.models_mgmt import mlx, model_turn

    alias = await asyncio.to_thread(_mlx_serving, capability)
    if not alias:
        return ""
    if wait:
        return "ready" if await mlx.wait_ready(alias, timeout_seconds=int(model_turn.START_WAIT_SECONDS)) else ""
    state = await mlx.health(alias)
    return "ready" if state["ok"] else "" if state.get("failed") else "loading"


def _table_target() -> AITarget:
    """表の読み取り専用の VLM（Sly-Radiance の doc_vlm=table の登録）。起動中を優先し、無ければ別名の順。
    ミラー（上流の中継）・Sly-Radiance 未導入・登録なしは「使えない」（呼ぶ側が今の vision.analyze へ戻る）。"""
    from app.models_mgmt import local_llm, sly_radiance

    if _upstream():
        raise AITargetUnavailable("上流の中継には表専用の VLM がありません")
    if not sly_radiance.installed():
        raise AITargetUnavailable("Sly-Radianceは未導入です")
    candidates = [item for item in local_llm.list_instances(runtime="sly-radiance", role="llm") if item.get("doc_vlm") == "table"]
    if not candidates:
        raise AITargetUnavailable("表の読み取り専用の VLM が登録されていません")
    selected = min(candidates, key=lambda item: (not item["loaded"], str(item["alias"])))
    return AITarget(base_url=selected["base_url"], model=selected["alias"], gateway_managed=True)


def _upstream() -> str:
    from app.models_mgmt import gateway

    return gateway.upstream_base()


async def _upstream_target(upstream: str) -> AITarget:
    """ミラー: 上流の LLM（箱の中の中継 → 本番のゲートウェイ）を「ローカルの対象」にする。

    モデル名は auto（本番の Models で選んだものへ流れる）。中継が生きていてモデルが 1 つ以上
    あるときだけ使えるとする。中継は外部のモデル（cloud:）を断り、機密の印も本番へ渡る。"""
    import httpx
    from app.http_tls import shared_ssl_context

    try:
        async with httpx.AsyncClient(verify=shared_ssl_context(), timeout=5) as client:
            response = await client.get(f"{upstream}/models")
        models = response.json().get("data") if response.status_code == 200 else None
    except (httpx.HTTPError, ValueError, AttributeError) as exc:
        raise AITargetUnavailable("上流の LLM（中継）へ接続できません") from exc
    if not models:
        raise AITargetUnavailable("上流の LLM にモデルがありません")
    from app.models_mgmt.gateway import AUTO_MODEL

    return AITarget(base_url=upstream, model=AUTO_MODEL, gateway_managed=True)


async def resolve_ai_target(capability: AICapability, *, wait: bool = True) -> AITarget:
    """Resolve a text/vision request according to ControlDeck runtime policy.

    wait=False は、生成しない窓口（使えるかの表示・解放の申し出）用。モデルの読み込みを待たず、途中なら loading を付けて返す。"""
    from app.models_mgmt.runtime_policy import get_policy

    if capability == "vision.table":
        return await asyncio.to_thread(_table_target)
    upstream = _upstream()
    if upstream:
        return await _upstream_target(upstream)
    runtime = str(get_policy().selected_runtime)
    if runtime == "splash":
        # MLX のモデルを使っている間は Splash を止めてある。内部の仕事（会話の題など）で載せ替えず、載っている方が答える
        state = await _mlx_instead_of_splash(capability, wait)
        target = await asyncio.to_thread(_process_target, "mlx" if state else runtime, capability)
        return replace(target, loading=state == "loading")
    if runtime == "maya-s":
        from app.models_mgmt import maya_s
        alias = await asyncio.to_thread(maya_s.running_alias)
        state = await maya_s.health(alias)
        if not state["ok"]:
            raise AITargetUnavailable("Mayaのテキストモデルを明示的に起動してください")
        instance = await asyncio.to_thread(maya_s.get_instance, alias)
        # 動いているエンジンが答えた images を正とする（設定ファイルを変えても、起動し直すまで変わらない）
        reads_images = state.get("images") if isinstance(state.get("images"), bool) else instance.get("vision")
        if capability == "vision.analyze" and not reads_images:
            if instance.get("vision_switched_off"):
                raise AITargetUnavailable("このモデルは画像の読み取りを切にしています（モデルの個別設定で入にして起動し直してください）")
            if instance.get("vision"):
                raise AITargetUnavailable("設定で画像の読み取りを入にしたあと、まだ起動し直していません（停止して起動してください）")
            raise AITargetUnavailable("Mayaの画像入力が設定されていません（再セットアップで有効になります）")
        return AITarget(base_url=instance["base_url"], model=instance["alias"], gateway_managed=True)
    return await asyncio.to_thread(_runtime_target, runtime, capability)


def _runtime_target(runtime: str, capability: AICapability) -> AITarget:
    """選んだランタイムの登録から、答えるモデルを決める（動いているエンジンへ聞かずに決まる物）。"""
    if runtime == "llama.cpp":
        return _llama_target(capability)
    if runtime == "strata":
        return _strata_target(capability)
    if runtime in ("mlx", "splash"):
        return _process_target(runtime, capability)
    if runtime == "radiance":
        return _radiance_target(capability)
    if runtime == "sly-radiance":
        return _sly_radiance_target(capability)
    raise AITargetUnavailable(f"選択中 runtime {runtime!r} は AI gateway に未対応です")


def glance(capability: AICapability) -> AITarget:
    """resolve_ai_target の、登録だけを見て答える形（AI の早見表用）。起動を待たない・エンジンや上流へ聞かない。Maya だけは、動いているエンジンが
    画像を読めるかを登録の設定で答える。"""
    from app.models_mgmt.runtime_policy import get_policy

    if capability == "vision.table":
        return _table_target()
    if _upstream():
        raise AITargetUnavailable("上流の機械が選びます")
    runtime = str(get_policy().selected_runtime)
    if runtime == "maya-s":
        from app.models_mgmt import maya_s

        instance = maya_s.get_instance(maya_s.running_alias())
        if capability == "vision.analyze" and not instance.get("vision"):
            raise AITargetUnavailable("Mayaの画像入力が設定されていません（再セットアップで有効になります）")
        return AITarget(base_url=instance["base_url"], model=instance["alias"], gateway_managed=True)
    return _runtime_target("mlx" if runtime == "splash" and _mlx_serving(capability) else runtime, capability)


async def capability_available(capability: AICapability) -> bool:
    """頼めば答えられるか（まだ載っていないモデルも、載せて答えるので「使える」。読み込みの途中も同じ）。"""
    try:
        await resolve_ai_target(capability, wait=False)
    except AITargetUnavailable:
        return False
    return True


class AIModelRejected(AITargetUnavailable):
    """An Add-on named a model it may not use. `status` is the HTTP status; `reason` is safe to show (alias only)."""

    def __init__(self, status: int, reason: str):
        super().__init__(reason)
        self.status, self.reason = status, reason


def _vision_capable(item: dict) -> bool:
    return bool(item.get("mmproj_path")) or (item.get("vision") not in (None, False, "", "off"))


def _thinking_capable(item: dict) -> bool:
    if item.get("runtime") == "strata":
        from app.models_mgmt import strata_gateway
        return item.get("family") not in strata_gateway.NO_THINKING_FAMILIES
    if item.get("runtime") == "splash":
        return True          # 思考の入切と強さは、Splash がモデルの会話の型に合わせる
    return any(item.get(key) not in (None, "") for key in ("think", "reasoning_effort", "thinking_budget"))


def addon_selectable_models() -> list[dict]:
    """Add-on が `model` で選べる手元のモデル（登録済み・Host 管理・LLM）。パス・PID・ポートは含めない。"""
    from app.models_mgmt import local_llm

    rows = []
    from app.models_mgmt import node_only, nodes

    for item in local_llm.list_instances(role="llm"):
        if item.get("doc_vlm") or not item.get("alias"):
            continue
        only_nodes = node_only.is_on(str(item["alias"]))      # この PC では動かさない: 載っているかはノード側で見る
        rows.append({
            "alias": str(item["alias"]),
            "display_name": str(item.get("display_name") or item["alias"]),
            "runtime": str(item.get("runtime") or ""),
            "loaded": any(nodes.has_loaded(n, str(item["alias"])) for n in nodes.nodes_serving(str(item["alias"]))) if only_nodes
            else bool(item.get("loaded")),
            "thinking": _thinking_capable(item),
            "vision": _vision_capable(item),
            "context_tokens": int(item["ctx_size"]) or None if isinstance(item.get("ctx_size"), (int, float)) else None,
        })
    # 手元のノードだけが持つモデル（この PC に登録が無い）も選べる。守る資料は手元のノードだけへ回る（ゲートウェイの機密の印）。
    seen = {row["alias"] for row in rows}
    for node in nodes.list_nodes():
        if not node.get("enabled", True):
            continue
        for alias in node.get("models") or []:
            alias = str(alias)
            if alias in seen or not node_only.via_nodes(alias):
                continue
            seen.add(alias)
            rows.append({"alias": alias, "display_name": alias, "runtime": "node", "loaded": nodes.has_loaded(node, alias),
                         "thinking": True, "vision": False, "context_tokens": _node_context(node, alias)})
    return sorted(rows, key=lambda row: row["alias"])


def _node_context(node: dict, alias: str) -> int | None:
    from app.models_mgmt import nodes

    for info in nodes.state(node["id"]).model_info or []:
        if isinstance(info, dict) and info.get("id") == alias and isinstance(info.get("context_length"), (int, float)):
            return int(info["context_length"])
    return None


def resolve_addon_model(alias: str, capability: AICapability) -> AITarget:
    """Add-on が名指しした alias を、登録済み・手元・Host 管理のものだけ通す（クラウドや未登録は断る）。"""
    from app.models_mgmt import local_llm

    item = local_llm.find(alias)
    if item is None:
        from app.models_mgmt import gateway, nodes

        if nodes.hand_serves(alias) and capability != "vision.analyze":
            # 手元のノードだけが持つモデル: 実インスタンスは無いので、ゲートウェイ（振り分け）宛てにする。require_local_target が手元のノードかを確かめる
            target = AITarget(base_url=gateway.base_url(), model=alias, gateway_managed=True)
            try:
                require_local_target(target)
            except AITargetUnavailable as exc:
                raise AIModelRejected(403, f"モデル {alias} は手元の Host 管理として確認できません") from exc
            return target
    if not item or item.get("role", "llm") != "llm" or item.get("doc_vlm"):
        raise AIModelRejected(400, f"モデル {alias} は AONEXIS に登録された手元の LLM ではありません")
    if capability == "vision.analyze" and not _vision_capable(item):
        raise AIModelRejected(400, f"モデル {alias} は画像入力に対応していません")
    target = AITarget(base_url=str(item["base_url"]), model=alias, gateway_managed=True)
    try:
        require_local_target(target)
    except AITargetUnavailable as exc:
        raise AIModelRejected(403, f"モデル {alias} は手元の Host 管理として確認できません") from exc
    return target


_OWN_ENGINE_RUNTIMES = frozenset({"radiance", "sly-radiance", "strata", "maya-s", *PROCESS_RUNTIMES})


def require_local_target(target: AITarget) -> None:
    """Verify Host-managed local inference, not merely a localhost HTTP URL."""
    from app.models_mgmt import llama

    from app.models_mgmt import gateway, local_llm, nodes
    # gateway_managed でなくても、宛先が自分のゲートウェイで、手元のノードのモデルなら、下の手元のノードの確認へ進む
    own_gateway = target.base_url.rstrip("/") == gateway.base_url().rstrip("/")
    if not target.gateway_managed and not (own_gateway and nodes.hand_serves(target.model)):
        raise AITargetUnavailable("local-only execution is not verified for this runtime")
    if _upstream() and target.base_url == _upstream():
        # ミラーの上流は箱の中の loopback の中継で、先は本番のローカルのモデル（中継が外部を断る）
        return
    instances = local_llm.list_instances()

    if (own_gateway and not any(i.get("alias") == target.model for i in instances)
            and nodes.hand_serves(target.model)):
        # 手元のノード（鍵あり・暗号化した通信・利用者が手元と明示した自分の機械）だけが持つモデル。宛先は、このサーバー自身のゲートウェイ
        # （URL が完全に一致するときだけ）。同じ名前が手元でないノードにもあれば通さない。実際の送り先は、ゲートウェイが機密の印で手元のノードだけに絞る
        return
    try:
        url = urlsplit(target.base_url)
        if (url.scheme != "http" or not ipaddress.ip_address(url.hostname or "").is_loopback
                or not url.port or url.username or url.password or url.query or url.fragment
                or url.path not in ("", "/v1")):
            raise ValueError()
    except ValueError as exc:
        raise AITargetUnavailable("local-only endpoint is invalid") from exc
    instance = next((item for item in instances if item.get("alias") == target.model
                     and item.get("base_url") == target.base_url), None)
    if not instance or instance.get("role", "llm") != "llm":
        raise AITargetUnavailable("local-only model is not Host managed")
    model = Path(str(instance.get("model_path") or "")).resolve()
    if str(instance.get("runtime") or "") in _OWN_ENGINE_RUNTIMES or instance.get("doc_vlm"):
        # Host が自分で起動する推論エンジン（Radiance の .rad・Strata/Maya のフォルダ）。.gguf ではないが、ここまでの確認
        # （ゲートウェイ管理・loopback・Host の登録）に加え、手元にモデルが実在することを見る（2026-12-02。
        # これが無く、Radiance の実行中は図表・表の VLM がずっと使えなかった）。
        if not model.exists():
            raise AITargetUnavailable("local-only model file is unavailable")
        return
    if model.suffix.lower() != ".gguf" or not model.is_file():
        raise AITargetUnavailable("local-only model file is unavailable")


async def local_capability_available(capability: AICapability) -> bool:
    try:
        target = await resolve_ai_target(capability, wait=False)
        await asyncio.to_thread(require_local_target, target)
    except (AITargetUnavailable, OSError):
        return False
    return True
