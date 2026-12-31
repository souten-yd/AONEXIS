"""Metadata continuity for a managed Strata engine and its loopback API process.

The attested file set is not hard-coded per model family. Strata itself records what an alias runs
with in `launch/cd-<alias>.json` (written by `strata launch --save-preset`): every path the engine is
given (model, pack, PLE, profile, MTP, vision projector, tokenizer). Those paths plus the engine
executable of the shape that the preset names (`component:<id>`) are the identity, so Qwen4, Inkling,
Ling, HY4 and the older Qwen/Unsloth layouts are all covered by one rule. Fail closed: a path in the
running engine's argv that the preset does not declare is refused.
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

import psutil

from app.models_mgmt import strata, strata_flash, strata_gateway
from app.models_mgmt.ai_gateway import AITarget, AITargetUnavailable, require_local_target
from app.models_mgmt.generation_provenance import ConfiguredIdentity, REVISION_KIND, _argument, _digest, _file
from app.platforms import host


_MAX_DIR_FILES = 256
_SHARD = re.compile(r'(.+)-00001-of-([0-9]{5})(\.gguf)')


def _version_key(name: str) -> tuple[int, ...]:
    match = re.match(r'[0-9]+(?:\.[0-9]+)*', name)
    return tuple(int(part) for part in match[0].split('.')) if match else ()


def _components() -> Path:
    return strata._home() / '.local/share/strata/components'


def _engine_executable(exe: str) -> Path:
    """Resolve `component:<id>[/...]` to the entrypoint of the newest installed engine with that id.

    Engines live in components/engine/<ver> (shared) and components/shapes/<shape>/engine/<ver>
    (per model shape). The active shared engine wins for the shared engine; otherwise the highest version."""
    if not exe.startswith('component:'):
        raise AITargetUnavailable('Strata engine component cannot be resolved')
    component = exe[len('component:'):].split('/', 1)[0]
    root = _components()
    state = json.loads((root / '.updates/state.json').read_text())
    active = state['engine']['active']
    found: list[tuple[tuple[int, ...], Path]] = []
    for folder in [*(root / 'engine').iterdir(), *(root / 'shapes').glob('*/engine/*')]:
        manifest = folder / 'engine-component.json'
        if not folder.is_dir() or not manifest.is_file():
            continue
        info = json.loads(manifest.read_text())
        if info.get('id') != component:
            continue
        entry = (folder / str(info.get('entrypoint') or 'strata')).resolve(strict=True)
        rank = (1 if folder.name == active and folder.parent.name == 'engine' and folder.parent.parent == root else 0,
                *_version_key(folder.name))
        found.append((rank, entry))
    if not found:
        raise AITargetUnavailable('Strata engine component is not installed')
    engine = max(found, key=lambda item: item[0])[1]
    if not engine.is_relative_to(root.resolve()):
        raise AITargetUnavailable('Strata engine path is invalid')
    return engine


def _launch_config(alias: str) -> dict:
    path = strata._home() / '.local/state/strata/launch' / f'cd-{alias}.json'
    if not path.is_file():
        raise AITargetUnavailable('Strata launch record does not exist yet')
    return json.loads(path.read_text())


def _declared_paths(config: dict) -> dict[str, str]:
    """Every absolute path the preset hands to the engine, keyed by the flag (or field) that carries it."""
    declared: dict[str, str] = {}
    args = [str(a) for a in config.get('args', [])]
    for index, value in enumerate(args):
        if value.startswith('/') and index and args[index - 1].startswith('--'):
            declared[args[index - 1]] = value
    for key in ('qwen4_mtp', 'tokenizer'):
        if isinstance(config.get(key), str) and config[key].startswith('/'):
            declared[key] = config[key]
    vision = config.get('vision')
    if isinstance(vision, dict):
        for key in ('mmproj', 'model'):
            if isinstance(vision.get(key), str):
                declared['vision.' + key] = vision[key]
    return declared


def _attest(files: dict, label: str, value: str) -> None:
    path = Path(value).resolve(strict=True)
    if path.is_dir():
        entries = sorted(entry for entry in path.iterdir() if entry.is_file())
        if len(entries) > _MAX_DIR_FILES:
            raise AITargetUnavailable('Strata model directory is too large to verify')
        for entry in entries:
            files[f'{label}:{entry.name}'] = _file(entry)
        return
    files[label] = _file(path)
    shard = _SHARD.fullmatch(path.name)
    if shard:
        for index in range(2, int(shard[2]) + 1):
            files[f'{label}:shard-{index}'] = _file(path.with_name(f'{shard[1]}-{index:05d}-of-{shard[2]}{shard[3]}'))


def configured(target: AITarget) -> ConfiguredIdentity:
    require_local_target(target)
    return _identity(target.model)


def diagnose() -> list[tuple[str, str, str]]:
    """登録済みの有効な Strata モデルごとに、生成の証明（provenance）を取れる構成かを読むだけで確かめる。
    (alias, 状態, 理由)。状態は ok / pending（まだ一度も起動していない）/ fail。"""
    rows = []
    for alias, cfg in sorted(strata_gateway._read().items()):
        if not cfg.get('activated'):
            continue
        try:
            _identity(alias)
            rows.append((alias, 'ok', ''))
        except AITargetUnavailable as exc:
            rows.append((alias, 'pending' if 'does not exist yet' in str(exc) else 'fail', str(exc)))
        except Exception as exc:  # noqa: BLE001 - 診断は理由を返して続ける
            rows.append((alias, 'fail', f'{type(exc).__name__}: {exc}'[:200]))
    return rows


def _identity(alias: str) -> ConfiguredIdentity:
    item = strata_gateway.get_instance(alias)
    if not item.get('activated'):
        raise AITargetUnavailable('Strata provenance requires an activated local model')
    if item.get("family") == strata_flash.FAMILY:
        try:
            argv, ordered = strata_flash.identity(alias, item)
        except (OSError, ValueError) as exc:
            raise AITargetUnavailable("Flash files cannot be verified") from exc
        return ConfiguredIdentity(_digest([REVISION_KIND, ordered, argv]), ordered, alias, item["port"])
    config = _launch_config(alias)
    context = _argument([str(a) for a in config.get('args', [])], '--max-context')
    if config.get('port') != item['port'] or context not in (None, str(item['ctx_size'])):
        raise AITargetUnavailable('Strata launch record does not match the registration')
    declared = _declared_paths(config)
    if item.get('model_path'):
        wanted = Path(strata_gateway._validate_model_path(item['model_path'])).resolve(strict=True)
        if declared.get('--native') is None or Path(declared['--native']).resolve(strict=True) != wanted:
            raise AITargetUnavailable('Strata launch record does not run the registered model file')
    files: dict = {'--executable': _file(_engine_executable(str(config.get('exe', ''))))}
    for label, value in sorted(declared.items()):
        _attest(files, label, value)
    ordered = tuple(sorted(files.items()))
    settings = {key: item.get(key) for key in ('model', 'context', 'kv', 'vision', 'parallel', 'drafting')}
    return ConfiguredIdentity(_digest([REVISION_KIND, ordered, settings]), ordered, alias, item['port'])


def capture(target: AITarget, expected: ConfiguredIdentity | None) -> dict[str, str]:
    current = configured(target)
    if expected is not None and current != expected:
        raise AITargetUnavailable('Strata configuration changed')
    item = strata_gateway.get_instance(target.model)
    if item.get("family") == strata_flash.FAMILY:
        unit = strata_gateway._unit_name(target.model)
        pid = int(host.unit_state(unit).get("MainPID") or 0)
        if pid <= 0 or not host.service_owns(unit, "", pid):
            raise AITargetUnavailable("Flash service is not running")
        process = psutil.Process(pid)
        started = process.create_time()
        argv = strata_flash.command(target.model, item)
        record = json.loads(strata_flash.launch_record(target.model).read_text())
        if (process.uids().real != os.getuid() or process.exe() != argv[0] or process.cmdline() != argv
                or not any(c.status == psutil.CONN_LISTEN and c.laddr.ip == "127.0.0.1" and c.laddr.port == current.port
                           for c in process.net_connections(kind="tcp"))
                or record != {"pid": pid, "digest": _digest([argv, current.files])}
                or configured(target) != current or not process.is_running()):
            raise AITargetUnavailable("Flash engine, files or endpoint changed")
        return {"execution_policy": "local_only", "revision_kind": REVISION_KIND, "model_ref": current.model_ref,
                "runtime_ref": _digest([pid, started, argv, current.model_ref])}
    state_root = strata._home() / '.local/state/strata'
    state = json.loads((state_root / 'runtime' / f'launch-cd-{target.model}.json').read_text())
    owner = psutil.Process(int(state['host_pid']))
    processes = [owner, *owner.children(recursive=True)]
    unit, left = strata_gateway._unit_name(target.model), strata_gateway._host_name(target.model)
    for process in processes:
        if process.uids().real != os.getuid() or not host.service_owns(unit, left, process.pid):
            raise AITargetUnavailable('Strata process is outside its managed unit')
    servers = [p for p in processes if '-m' in p.cmdline() and _argument(p.cmdline(), '-m') == 'serve.server']
    files = dict(current.files)
    engines = [p for p in processes if str(Path(p.exe()).resolve()) == files['--executable'][0]]
    if len(servers) != 1 or len(engines) != 1:
        raise AITargetUnavailable('Strata process identity cannot be verified')
    server, engine = servers[0], engines[0]
    argv = server.cmdline()
    config = state_root / 'launch' / f'cd-{target.model}.json'
    if (_argument(argv, '--host') != '127.0.0.1' or _argument(argv, '--port') != str(current.port)
            or _argument(argv, '--config') != str(config)):
        raise AITargetUnavailable('Strata API endpoint changed')
    if not any(c.status == psutil.CONN_LISTEN and c.laddr.ip == '127.0.0.1' and c.laddr.port == current.port
               for c in server.net_connections(kind='tcp')):
        raise AITargetUnavailable('Strata API process does not own the loopback endpoint')
    record = json.loads(config.read_text())
    declared = _declared_paths(record)
    allowed = set(declared.values())
    engine_args = engine.cmdline()
    for flag, value in declared.items():
        if flag.startswith('--') and _argument(engine_args, flag) != value:
            raise AITargetUnavailable('Strata engine model or settings changed')
    # Every path the running engine (and the vision helper) opens must be one the preset declared.
    helpers = [engine, *[p for p in processes if p is not engine and Path(p.exe()).name.startswith('strata-vision')]]
    for helper in helpers:
        if any(a.startswith('/') and a not in allowed for a in helper.cmdline()[1:]):
            raise AITargetUnavailable('Strata engine opens a file outside the verified set')
    item = strata_gateway.get_instance(target.model)
    declared_args = [str(a) for a in record.get('args', [])]
    for flag, wanted in (('--max-context', str(item['ctx_size'])), ('--kv', item.get('kv', 'int8'))):
        if _argument(declared_args, flag) is not None and _argument(engine_args, flag) != wanted:
            raise AITargetUnavailable('Strata engine model or settings changed')
    if any(max(metadata[-2:]) > int(engine.create_time() * 1_000_000_000) for metadata in files.values()):
        raise AITargetUnavailable('Strata model files changed after engine startup')
    identities = [(p.pid, p.create_time(), p.cmdline()) for p in (owner, server, engine)]
    if configured(target) != current or any(psutil.Process(pid).create_time() != started for pid, started, _ in identities):
        raise AITargetUnavailable('Strata identity changed during inspection')
    return {'execution_policy': 'local_only', 'revision_kind': REVISION_KIND,
            'model_ref': current.model_ref, 'runtime_ref': _digest([identities, current.model_ref])}
