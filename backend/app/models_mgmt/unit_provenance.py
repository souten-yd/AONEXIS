"""Provenance for Host-managed local runtimes that run as one systemd user unit per model.

Maya-S, Radiance and Sly-Radiance start their engine in a systemd user unit (a process, or a podman
container) bound to 127.0.0.1. Unlike llama.cpp and Strata they do not expose a parsable argv of one
engine process we can compare path-for-path, so the proof is weaker than the Strata/llama one and
says so through its own revision_kind (UNIT_REVISION_KIND):

- configured: the registration (an allow-list of its settings) and the metadata of the model files
  (the registered file, or the files directly inside the registered folder; the drafter) as digest.
- capture: the unit is active; every process in its cgroup belongs to us; one of them owns the
  loopback LISTEN socket on the registered port; no model file changed after the unit's oldest
  process started; the registration and the process set are unchanged across the inspection.

Read-only; never starts or stops anything. No path, PID or alias is returned to a caller.
"""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

import psutil

from app.models_mgmt import local_llm
from app.models_mgmt.ai_gateway import AITarget, AITargetUnavailable, require_local_target
from app.models_mgmt.generation_provenance import ConfiguredIdentity, _digest, _file

UNIT_REVISION_KIND = 'host_unit_file_metadata_v1'
UNIT_RUNTIMES = (local_llm.MAYA_S, local_llm.RADIANCE, local_llm.SLY_RADIANCE)
_SETTINGS = ('alias', 'runtime', 'port', 'base_url', 'model_path', 'drafter_path', 'context', 'ctx_size', 'n_parallel',
             'max_num_seqs', 'kv_cache', 'quantization', 'speculative_tokens', 'prefix_cache', 'gpu_memory_utilization',
             'engine_settings', 'vision', 'family', 'model', 'folder', 'setup_id', 'reasoning_effort')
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


def _unit_state(unit: str) -> tuple[str, str]:
    result = subprocess.run(['systemctl', '--user', 'show', unit, '-p', 'ActiveState', '-p', 'ControlGroup'],
                            capture_output=True, text=True, timeout=15, check=False)
    values = dict(line.split('=', 1) for line in result.stdout.splitlines() if '=' in line)
    return values.get('ActiveState', ''), values.get('ControlGroup', '')


def _unit_pids(unit: str) -> list[int]:
    state, group = _unit_state(unit)
    if state != 'active' or not group.startswith('/'):
        raise AITargetUnavailable('local generation unit is not running')
    root = (Path('/sys/fs/cgroup') / group.lstrip('/')).resolve()
    if not root.is_relative_to(Path('/sys/fs/cgroup').resolve()):
        raise AITargetUnavailable('local generation unit group is invalid')
    pids: set[int] = set()
    for procs in [root / 'cgroup.procs', *root.rglob('cgroup.procs')]:
        pids.update(int(line) for line in procs.read_text().split())
    return sorted(pids)


def _owns_endpoint(pids: set[int], port: int) -> bool:
    """The loopback LISTEN socket on `port` belongs to a process of the unit, or to a descendant of one
    (a rootless podman container's engine is a child of the unit's conmon, in its own cgroup scope)."""
    for conn in psutil.net_connections(kind='tcp'):
        if conn.status != psutil.CONN_LISTEN or conn.laddr.ip != '127.0.0.1' or conn.laddr.port != port or not conn.pid:
            continue
        process = psutil.Process(conn.pid)
        if process.uids().real != os.getuid():
            continue
        if conn.pid in pids or any(parent.pid in pids for parent in process.parents()):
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


# --- Ollama: a daemon the user runs; ControlDeck does not manage its unit ---------------------------------
OLLAMA_REVISION_KIND = 'host_loopback_listener_digest_v1'


def ollama_identity(base_url: str, model: str, digest: str) -> ConfiguredIdentity:
    """Ollama names each model by a content digest (`/api/tags`). Attest: loopback URL + that digest."""
    from urllib.parse import urlsplit
    import ipaddress

    url = urlsplit(base_url)
    if url.scheme != 'http' or not ipaddress.ip_address(url.hostname or '').is_loopback or not url.port or not digest:
        raise AITargetUnavailable('local generation endpoint is invalid')
    return ConfiguredIdentity(_digest([OLLAMA_REVISION_KIND, model, digest]), (), model, url.port)


def ollama_capture(identity: ConfiguredIdentity, current_digest: str) -> dict[str, str]:
    """The model's digest must still equal the selected one, and one process must own the loopback port."""
    if identity.model_ref != _digest([OLLAMA_REVISION_KIND, identity.alias, current_digest]):
        raise AITargetUnavailable('local generation configuration changed')
    owners = {c.pid for c in psutil.net_connections(kind='tcp')
              if c.status == psutil.CONN_LISTEN and c.laddr.ip == '127.0.0.1' and c.laddr.port == identity.port and c.pid}
    if len(owners) != 1:
        raise AITargetUnavailable('local generation unit does not own the endpoint')
    process = psutil.Process(owners.pop())
    ref = _digest([process.pid, process.create_time(), str(Path(process.exe()).resolve()), identity.model_ref])
    return {'execution_policy': 'local_only', 'revision_kind': OLLAMA_REVISION_KIND,
            'model_ref': identity.model_ref, 'runtime_ref': ref}
