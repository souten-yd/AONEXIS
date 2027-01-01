"""Provenance for Host-managed local runtimes that run as one unit of the OS service manager per model.

Maya-S, Radiance and Sly-Radiance start their engine in a systemd user unit (a process, or a podman
container), and MLX in a launchd job on macOS, bound to 127.0.0.1. Unlike llama.cpp and Strata they do not expose a parsable argv of one
engine process we can compare path-for-path, so the proof is weaker than the Strata/llama one and
says so through its own revision_kind (UNIT_REVISION_KIND):

- configured: the registration (an allow-list of its settings) and the metadata of the model files
  (the registered file, or the files directly inside the registered folder; the drafter) as digest.
- capture: the unit is active; every process in it (cgroup, or launchd job and descendants) belongs to us; one of them owns the
  loopback LISTEN socket on the registered port; no model file changed after the unit's oldest
  process started; the registration and the process set are unchanged across the inspection.

Read-only; never starts or stops anything. No path, PID or alias is returned to a caller.
"""
from __future__ import annotations

import os
from pathlib import Path

import psutil

from app.models_mgmt import local_llm
from app.models_mgmt.ai_gateway import AITarget, AITargetUnavailable, require_local_target
from app.models_mgmt.generation_provenance import ConfiguredIdentity, _digest, _file
from app.platforms import host

UNIT_REVISION_KIND = 'host_unit_file_metadata_v1'
UNIT_RUNTIMES = (local_llm.MAYA_S, local_llm.RADIANCE, local_llm.SLY_RADIANCE, local_llm.MLX, local_llm.SPLASH)
_SETTINGS = ('alias', 'runtime', 'port', 'base_url', 'model_path', 'drafter_path', 'context', 'ctx_size', 'n_parallel',
             'max_num_seqs', 'kv_cache', 'quantization', 'speculative_tokens', 'prefix_cache', 'gpu_memory_utilization',
             'engine_settings', 'vision', 'family', 'model', 'folder', 'setup_id', 'reasoning_effort', 'lora', 'max_memory', 'ple_memory')
_MAX_FILES = 256


def handles(alias: str) -> bool:
    item = local_llm.find(alias)
    return bool(item) and str(item.get('runtime')) in UNIT_RUNTIMES


def _attest(files: dict, label: str, value: str) -> None:
    path = Path(value).resolve(strict=True)
    if path.is_dir():
        entries = sorted(entry for entry in path.iterdir() if entry.is_file())
        if not entries or len(entries) > _MAX_FILES:
            raise AITargetUnavailable('local model directory cannot be verified')
        for entry in entries:
            files[f'{label}:{entry.name}'] = _file(entry)
    else:
        files[label] = _file(path)


def _unit(runtime: str, alias: str) -> str:
    module = local_llm.module_for(runtime)
    return str(module._unit(alias))


def configured(target: AITarget) -> ConfiguredIdentity:
    require_local_target(target)
    item = local_llm.find(target.model)
    if not item or str(item.get('runtime')) not in UNIT_RUNTIMES or item.get('role', 'llm') != 'llm':
        raise AITargetUnavailable('local model is not a Host managed unit runtime')
    if item.get('base_url') != target.base_url or type(item.get('port')) is not int:
        raise AITargetUnavailable('local generation endpoint changed')
    files: dict = {}
    for key in ('model_path', 'drafter_path'):
        if item.get(key):
            _attest(files, key, str(item[key]))
    if not files:
        raise AITargetUnavailable('local model files cannot be verified')
    ordered = tuple(sorted(files.items()))
    settings = {key: item.get(key) for key in _SETTINGS if key in item}
    return ConfiguredIdentity(_digest([UNIT_REVISION_KIND, ordered, settings]), ordered, target.model, item['port'])


def _unit_pids(unit: str) -> list[int]:
    pids = host.unit_pids(unit)
    if not pids:
        raise AITargetUnavailable('local generation unit is not running')
    return pids


def _owns_endpoint(pids: set[int], port: int) -> bool:
    """The loopback LISTEN socket on `port` belongs to a process of the unit, or to a descendant of one
    (a rootless podman container's engine is a child of the unit's conmon, in its own cgroup scope)."""
    for address, pid in host.listeners(port):
        if address != '127.0.0.1' or not pid:
            continue
        process = psutil.Process(pid)
        if process.uids().real != os.getuid():
            continue
        if pid in pids or any(parent.pid in pids for parent in process.parents()):
            return True
    return False


def capture(target: AITarget, expected: ConfiguredIdentity | None) -> dict[str, str]:
    current = configured(target)
    if expected is not None and current != expected:
        raise AITargetUnavailable('local generation configuration changed')
    runtime = str(local_llm.find(target.model)['runtime'])
    unit = _unit(runtime, target.model)
    pids = _unit_pids(unit)
    processes = [psutil.Process(pid) for pid in pids]
    if not processes or any(p.uids().real != os.getuid() for p in processes):
        raise AITargetUnavailable('local generation process identity mismatch')
    if not _owns_endpoint(set(pids), current.port):
        raise AITargetUnavailable('local generation unit does not own the endpoint')
    started = min(p.create_time() for p in processes)
    if any(max(metadata[-2:]) > int(started * 1_000_000_000) for _, metadata in current.files):
        raise AITargetUnavailable('local generation files changed after process startup')
    identities = sorted((p.pid, p.create_time(), p.cmdline()) for p in processes)
    if configured(target) != current or _unit_pids(unit) != pids:
        raise AITargetUnavailable('local generation identity changed during inspection')
    return {'execution_policy': 'local_only', 'revision_kind': UNIT_REVISION_KIND,
            'model_ref': current.model_ref, 'runtime_ref': _digest([identities, current.model_ref])}
