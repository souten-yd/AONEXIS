"""GPU runtime add-on adapter. Strata remains strictly opt-in."""
from __future__ import annotations

from typing import Any

from app.models_mgmt.container_runtime import MODULE_RUNTIMES

LLAMA_FEATURE = "llama-cpp"
STRATA_FEATURE = "strata"
MAYA_FEATURE = "maya-s"
RADIANCE_FEATURE = "radiance"
SLY_RADIANCE_FEATURE = "sly-radiance"
MLX_FEATURE = "mlx"
FEATURE_IDS = (LLAMA_FEATURE, STRATA_FEATURE, MAYA_FEATURE, RADIANCE_FEATURE, SLY_RADIANCE_FEATURE, MLX_FEATURE)


class GpuRuntimeError(RuntimeError):
    """Friendly error for GPU runtime operations."""


def _llama():
    from app.models_mgmt import llama
    return llama


def _strata():
    from app.models_mgmt import strata
    return strata


def _maya():
    from app.models_mgmt import maya_s
    return maya_s


def _module(feature_id: str):
    """The module of a runtime with the common interface (Radiance, Sly-Radiance, MLX)."""
    from app.models_mgmt import local_llm
    return local_llm.module_for(feature_id)


def _module_error(feature_id: str) -> type[RuntimeError]:
    module = _module(feature_id)
    return getattr(module, {RADIANCE_FEATURE: "RadianceError", SLY_RADIANCE_FEATURE: "SlyRadianceError", MLX_FEATURE: "MlxError"}[feature_id])


def is_gpu_runtime(feature_id: str) -> bool:
    return feature_id in FEATURE_IDS


def _llama_status() -> dict:
    llama = _llama()
    state = llama.runtime_status()
    installed = bool(state["installed"])
    detected = state["detected_backends"]
    backends = [b for b in state["installed_backends"] if b in llama.SELECTABLE_BACKENDS]
    selectable = [b for b in llama.SELECTABLE_BACKENDS if detected.get(b)]
    return {
        "installed": installed, "managed": installed, "version": str(state.get("tag") or ""),
        "healthy": installed, "error": "" if installed or selectable else "利用できるGPUバックエンドがありません",
        "available": bool(selectable or backends),
        "detail": {
            "runtime": "llama.cpp", "active_backend": str(state.get("backend") or ""),
            "installed_backends": backends, "selectable_backends": selectable,
            "backend_labels": state["backend_labels"],
            "rocm_series_major": state["rocm_series_major"],
            "host_rocm_version": state["host_rocm_version"],
            "warning": str(state.get("warning") or ""),
        },
    }


def _strata_status() -> dict:
    state = _strata().runtime_status()
    return {
        "installed": state["installed"], "managed": state["installed"],
        "version": state["version"], "healthy": state["installed"],
        "error": state["reason"], "available": state["available"],
        "detail": {
            "runtime": "strata", "cli_path": state["cli_path"],
            "models_dir": state["models_dir"], "warning": state["warning"],
        },
    }


def status(feature_id: str) -> dict:
    if feature_id == LLAMA_FEATURE:
        return _llama_status()
    if feature_id == STRATA_FEATURE:
        return _strata_status()
    if feature_id == MAYA_FEATURE:
        state = _maya().runtime_status()
        return {
            "installed": state["installed"], "managed": state["installed"],
            "version": state["version"], "healthy": state["installed"],
            "error": state["error"], "available": state["available"],
            "detail": {"runtime": "maya-s", "cli_path": state["entrypoint"],
                       "models_dir": state["models_dir"], "configured": state["configured"],
                       "running": state["running"], "built": state.get("built", False),
                       "settings": state.get("settings", {}), "warning": state["warning"]},
        }
    if feature_id in MODULE_RUNTIMES:
        state = _module(feature_id).runtime_status()
        return {
            "installed": state["installed"], "managed": state["installed"],
            "version": state["version"], "healthy": state["installed"],
            "error": state["error"], "available": state["available"],
            "detail": {"runtime": feature_id, "cli_path": state["binary"], "warning": state["warning"]},
        }
    raise GpuRuntimeError(f"未知のGPUランタイムです: {feature_id}")


async def release_status(feature_id: str) -> dict:
    if feature_id == LLAMA_FEATURE:
        return {"feature_id": feature_id, **await _llama().available_update()}
    if feature_id == STRATA_FEATURE:
        return {"feature_id": feature_id, **await _strata().available_update()}
    if feature_id == MAYA_FEATURE:
        return {"feature_id": feature_id, **await _maya().available_update()}
    if feature_id in MODULE_RUNTIMES:
        return {"feature_id": feature_id, **await _module(feature_id).available_update()}
    raise GpuRuntimeError(f"未知のGPUランタイムです: {feature_id}")


async def install(feature_id: str, job: Any = None, *, options: dict | None = None) -> dict:
    options = options or {}
    if feature_id == LLAMA_FEATURE:
        return await _install_llama(job, options)
    if feature_id == STRATA_FEATURE:
        try:
            return {"runtime": "strata", **await _strata().install_stream(job)}
        except _strata().StrataError as exc:
            raise GpuRuntimeError(str(exc)) from exc
    if feature_id == MAYA_FEATURE:
        try:
            return {"runtime": "maya-s", **await _maya().install_stream(job)}
        except _maya().MayaError as exc:
            raise GpuRuntimeError(str(exc)) from exc
    if feature_id in MODULE_RUNTIMES:
        try:
            return {"runtime": feature_id, **await _module(feature_id).install_stream(job)}
        except _module_error(feature_id) as exc:
            raise GpuRuntimeError(str(exc)) from exc
    raise GpuRuntimeError(f"未知のGPUランタイムです: {feature_id}")


async def _install_llama(job: Any, options: dict) -> dict:
    llama = _llama()
    detected = llama.detect_backends()
    requested = [b for b in options.get("backends", []) if b in llama.SELECTABLE_BACKENDS]
    targets = requested or [b for b in llama.SELECTABLE_BACKENDS if detected.get(b)]
    if not targets:
        raise GpuRuntimeError("この機械で使える GPU（ROCm / Vulkan / Metal）を検出できませんでした")
    tag = await llama.latest_tag()
    results = []
    for backend in targets:
        results.append(await llama.install_stream(job, backend, tag))
    preferred = "rocm" if "rocm" in targets else targets[0]
    llama.switch_backend(preferred, tag)
    return {
        "runtime": "llama.cpp", "version": tag, "backends": targets,
        "active_backend": preferred, "warning": llama.backend_warning(preferred),
        "sha256": next((r["sha256"] for r in results if r["backend"] == preferred), ""),
    }


async def update(feature_id: str, job: Any = None) -> dict:
    if feature_id == LLAMA_FEATURE:
        llama = _llama()
        if not llama.is_installed():
            raise GpuRuntimeError("AONEXISが導入したllama.cppがありません")
        try:
            return {"runtime": "llama.cpp", **await llama.update_stream(job)}
        except RuntimeError as exc:
            raise GpuRuntimeError(str(exc)) from exc
    if feature_id == STRATA_FEATURE:
        try:
            return {"runtime": "strata", **await _strata().update_stream(job)}
        except _strata().StrataError as exc:
            raise GpuRuntimeError(str(exc)) from exc
    if feature_id == MAYA_FEATURE:
        try:
            return {"runtime": "maya-s", **await _maya().update_stream(job)}
        except _maya().MayaError as exc:
            raise GpuRuntimeError(str(exc)) from exc
    if feature_id in MODULE_RUNTIMES:
        try:
            return {"runtime": feature_id, **await _module(feature_id).update_stream(job)}
        except _module_error(feature_id) as exc:
            raise GpuRuntimeError(str(exc)) from exc
    raise GpuRuntimeError(f"未知のGPUランタイムです: {feature_id}")


def uninstall(feature_id: str) -> dict:
    if feature_id in MODULE_RUNTIMES:
        try:
            return _module(feature_id).uninstall()
        except _module_error(feature_id) as exc:
            raise GpuRuntimeError(str(exc)) from exc
    if feature_id == MAYA_FEATURE:
        try:
            return _maya().uninstall()
        except _maya().MayaError as exc:
            raise GpuRuntimeError(str(exc)) from exc
    if feature_id == STRATA_FEATURE:
        try:
            return _strata().uninstall()
        except _strata().StrataError as exc:
            raise GpuRuntimeError(str(exc)) from exc
    if feature_id == LLAMA_FEATURE:
        raise GpuRuntimeError("llama.cppはモデル管理画面から扱います。アドオン削除には対応しません")
    raise GpuRuntimeError(f"未知のGPUランタイムです: {feature_id}")
