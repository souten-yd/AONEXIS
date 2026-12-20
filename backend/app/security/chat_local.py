"""Proof for protecting Knowledge in normal Chat, not a generic loopback allowlist."""
import re
import subprocess
from pathlib import Path
from typing import NamedTuple
from urllib.parse import urlsplit


class _Binding(NamedTuple):
    unit: str
    container: str | None


def _binding_for(base_url: str, model: str) -> _Binding | None:
    from app.models_mgmt import gateway, llama, llm_adapters, local_llm, maya_s, radiance, strata_gateway
    from app.models_mgmt.ai_gateway import AITarget, require_local_target
    from app.models_mgmt.runtime_provider import provider_for_base_url

    try:
        if gateway.is_gateway_url(base_url) or gateway.upstream_base() == base_url:
            return None
        matches = []
        for row in local_llm.list_instances(role="llm"):
            if row.get("base_url") != base_url:
                continue
            adapter = llm_adapters.get(str(row.get("runtime")))
            if adapter is not None and adapter.chat_endpoint(row) == (base_url, model):
                matches.append(row)
        if len(matches) != 1:
            return None
        instance = matches[0]
        alias = str(instance["alias"])
        kind = instance.get("runtime")
        if kind == "sly-radiance":
            # These engines need separate review (e.g. doc VLM may load model-provided code).
            return None
        require_local_target(AITarget(base_url=base_url, model=alias, gateway_managed=True))
        units = {"llama.cpp": llama.unit_name, "maya-s": maya_s._unit, "radiance": radiance._unit,
                 "strata": strata_gateway._unit_name}
        if kind not in units or provider_for_base_url(base_url).kind != kind:
            return None
        unit = units[kind](alias)
        if not unit.endswith(".service"):
            unit += ".service"
        # Do not automatically give the same trust to other container images.
        container = radiance._container(alias) if kind == "radiance" else None
        return _Binding(unit, container)
    except (LookupError, OSError, RuntimeError, ValueError):
        return None


def _unit_for(base_url: str, model: str) -> str | None:
    binding = _binding_for(base_url, model)
    return binding.unit if binding else None


def _hand_remote(base_url: str, model: str) -> bool:
    """この PC の外にある、手元と確認できた機械（home_lan のノード）の宛先か。ループバックは含めない（それは登録の確認が要る）。
    ノードの本人確認は models_mgmt/nodes.effective_trust（鍵・暗号化・利用者の明示）が 1 か所で決める。"""
    from fastapi import HTTPException

    from app.models_mgmt import gateway, nodes
    from app.models_mgmt.runtime_provider import resolve_target
    from app.security import caller_tier

    try:
        url, name = resolve_target(base_url, model)
    except HTTPException:
        return False
    host = (urlsplit(url).hostname or "").lower()
    if host in ("127.0.0.1", "localhost", "::1") and not nodes.is_hand_url(url) and not gateway.is_gateway_url(url):
        return False
    return caller_tier.tier_of_target(base_url, model) == caller_tier.LOCAL and (
        nodes.is_hand_url(url) or (gateway.is_gateway_url(url) and nodes.hand_serves(str(name))))


def registered(base_url: str, model: str) -> bool:
    """確認済みのローカルか（この PC の登録済みのユニット、または手元と確認できた home_lan のノード）。"""
    return _binding_for(base_url, model) is not None or _hand_remote(base_url, model)


def _cgroup(pid: int) -> str:
    for line in Path(f"/proc/{pid}/cgroup").read_text().splitlines():
        if line.startswith("0::"):
            return line[3:]
    return ""


def _container_cgroup(binding: _Binding) -> str | None:
    """Prove the registered service owns conmon, and conmon's container owns the listener."""
    from app.models_mgmt import container_runtime

    binary = container_runtime.podman()
    if not binary or not binding.container:
        return None
    info = subprocess.run(
        [binary, "--remote=false", "inspect", "--type", "container", "--format",
         "{{.ID}} {{.State.Pid}} {{.State.ConmonPid}} {{.State.Running}}", binding.container],
        capture_output=True, text=True, timeout=3, check=True,
    )
    cid, init, conmon, running = info.stdout.strip().split()
    if running != "true" or not re.fullmatch(r"[0-9a-f]{64}", cid):
        return None
    if int(init) <= 1 or int(conmon) <= 1 or binding.unit not in _cgroup(int(conmon)).split("/"):
        return None
    group = _cgroup(int(init))
    if f"libpod-{cid}.scope" not in group.split("/"):
        return None
    return group


def serving(base_url: str, model: str) -> bool:
    """Every listener on the endpoint's numeric port must belong to the expected service."""
    import psutil

    binding = _binding_for(base_url, model)
    if not binding:
        return _hand_remote(base_url, model)      # home_lan のノードは、ノードの本人確認（鍵・暗号化・利用者の明示）が実行元の確認
    try:
        port = urlsplit(base_url).port
        listeners = [c for c in psutil.net_connections("tcp")
                     if c.status == psutil.CONN_LISTEN and c.laddr.port == port]
        if not listeners or any(not c.pid for c in listeners):
            return False
        if binding.container:
            group = _container_cgroup(binding)
            return bool(group) and all(
                (path := _cgroup(c.pid)) == group or path.startswith(group + "/") for c in listeners)
        return all(binding.unit in _cgroup(c.pid).split("/") for c in listeners)
    except (OSError, psutil.Error, ValueError, subprocess.SubprocessError):
        return False


def require_local_choice(base_url: str, model: str) -> tuple[str, str]:
    """鍵の会話の送り先。外部のモデル（cloud:・外部の URL・手元と確認できない機械）を選んでいたら、置き換えずに断る（R3）。
    選べない物（名前が解決できない）と auto は、ローカルの中だけで選ぶ（target）。"""
    from fastapi import HTTPException

    from app.models_mgmt.runtime_provider import resolve_target
    from app.security import caller_tier
    from app.security.offline import EXTERNAL_MODEL_REFUSAL, ExternalModelRefused

    if str(model or "").startswith("cloud:"):
        raise ExternalModelRefused(EXTERNAL_MODEL_REFUSAL)
    try:
        resolve_target(base_url, model)
    except HTTPException:
        return target(base_url, model)      # 解決できない名前は外部へ出ない。ローカルの auto へ
    if caller_tier.tier_of_target(base_url, model) == caller_tier.EXTERNAL:
        from app.models_mgmt import gateway

        # 自分のゲートウェイの auto は、ローカルの中で選ぶ。ゲートウェイでない外部の宛先・手元でない機械は断る
        resolved = resolve_target(base_url, model)
        if not gateway.is_gateway_url(resolved[0]) or model not in ("", gateway.AUTO_MODEL):
            raise ExternalModelRefused(EXTERNAL_MODEL_REFUSAL)
    return target(base_url, model)


def target(base_url: str, model: str) -> tuple[str, str]:
    from app.models_mgmt import gateway, llm_adapters
    from app.models_mgmt.runtime_provider import resolve_target
    from app.security.offline import LocalModelUnavailable, NO_LOCAL_MODEL
    from fastapi import HTTPException

    for base, name in ((base_url, model), (gateway.base_url(), gateway.AUTO_MODEL)):
        try:
            resolved = resolve_target(base, name)
        except HTTPException:
            continue
        if registered(*resolved):
            return resolved
    if not gateway.upstream_base():
        def endpoint(instance: dict) -> tuple[str, str] | None:
            adapter = llm_adapters.get(str(instance.get("runtime")))
            return adapter.chat_endpoint(instance) if adapter else None

        try:
            choice = gateway.resolve_instance(
                gateway.AUTO_MODEL, eligible=lambda row: bool((ep := endpoint(row)) and registered(*ep)))
            selected = endpoint(choice)
            if selected and registered(*selected):
                return selected
        except (HTTPException, LookupError, RuntimeError, ValueError, OSError):
            pass
    raise LocalModelUnavailable(NO_LOCAL_MODEL)
