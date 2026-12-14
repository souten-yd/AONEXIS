"""Proof for protecting Knowledge in normal Chat, not a generic loopback allowlist."""
from pathlib import Path
from urllib.parse import urlsplit


def _unit_for(base_url: str, model: str) -> str | None:
    from app.models_mgmt import gateway, llama, llm_adapters, local_llm, maya_s, radiance, sly_radiance, strata_gateway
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
        require_local_target(AITarget(base_url=base_url, model=alias, gateway_managed=True))
        units = {"llama.cpp": llama.unit_name, "maya-s": maya_s._unit, "radiance": radiance._unit,
                 "strata": strata_gateway._unit_name, "sly-radiance": sly_radiance._unit}
        if kind not in units or provider_for_base_url(base_url).kind != kind:
            return None
        unit = units[kind](alias)
        return unit if unit.endswith(".service") else unit + ".service"
    except (LookupError, OSError, RuntimeError, ValueError):
        return None


def registered(base_url: str, model: str) -> bool:
    return _unit_for(base_url, model) is not None


def serving(base_url: str, model: str) -> bool:
    """Every listener on the endpoint's numeric port must belong to the expected unit."""
    import psutil

    unit = _unit_for(base_url, model)
    if not unit:
        return False
    try:
        port = urlsplit(base_url).port
        listeners = [c for c in psutil.net_connections("tcp")
                     if c.status == psutil.CONN_LISTEN and c.laddr.port == port]
        return bool(listeners) and all(c.pid and any(
            unit in line.rsplit(":", 1)[-1].split("/")
            for line in Path(f"/proc/{c.pid}/cgroup").read_text().splitlines()) for c in listeners)
    except (OSError, psutil.Error, ValueError):
        return False


def target(base_url: str, model: str) -> tuple[str, str]:
    from app.models_mgmt import gateway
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
    raise LocalModelUnavailable(NO_LOCAL_MODEL)
