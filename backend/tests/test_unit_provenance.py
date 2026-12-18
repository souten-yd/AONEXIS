"""目的: Maya-S・Radiance・Sly-Radiance（systemd の user unit で動く手元の LLM）と Ollama でも、local_only の生成の証明が
取れ、しかもずれたら断ること。証明の強さは llama.cpp/Strata と違う（argv の照合ではなく、登録の設定とモデルのファイルの
ダイジェスト・unit の cgroup の中のプロセス・ループバックの LISTEN）ので、revision_kind で区別する。
根拠: 2026-12-19 利用者「ControlDeck で使える LLM だとなんでも使えるように」。Strata 以外は証明の道が無く、local_only の要求が
すべて断られていた。実行中の本番はこの時点で Strata だけなので、他のランタイムは偽の unit・プロセスで確かめる。
評価: 各ランタイムで通る・モデルのファイルが変われば断る・設定が変われば断る・unit が止まっていれば断る・
LISTEN が unit の外なら断る・起動後にファイルが変わっていれば断る・Ollama はダイジェストが変われば断る。
対象: feature:llm-gateway, feature:models, file:backend/app/models_mgmt/unit_provenance.py
"""
from __future__ import annotations

import os
import time
from types import SimpleNamespace

import pytest

from app.models_mgmt import generation_provenance as gp, local_llm, unit_provenance as up
from app.models_mgmt.ai_gateway import AITarget, AITargetUnavailable

PORT = 18110


@pytest.fixture(params=['maya-s', 'radiance', 'sly-radiance'])
def world(request, monkeypatch, tmp_path):
    runtime = request.param
    # Radiance は単一ファイル、他は重みのフォルダ
    if runtime == 'radiance':
        model = tmp_path / 'm.rad'
        model.write_bytes(b'weights')
    else:
        model = tmp_path / 'model'
        model.mkdir()
        (model / 'a.safetensors').write_bytes(b'a')
        (model / 'b.safetensors').write_bytes(b'b')
    item = {'alias': 'pick', 'runtime': runtime, 'role': 'llm', 'base_url': f'http://127.0.0.1:{PORT}/v1',
            'port': PORT, 'model_path': str(model), 'ctx_size': 4096, 'loaded': True}
    monkeypatch.setattr(local_llm, 'find', lambda alias: dict(item) if alias == 'pick' else None)
    monkeypatch.setattr(up, 'require_local_target', lambda target: None)
    monkeypatch.setattr(up, '_unit', lambda rt, alias: 'control-deck-fake.service')
    started = time.time() + 5
    state = {'pids': [10], 'listen_pid': 11, 'active': True}
    procs = {10: SimpleNamespace(parent=None), 11: SimpleNamespace(parent=10)}

    class Process:
        def __init__(self, pid):
            self.pid = pid
        def uids(self): return SimpleNamespace(real=os.getuid())
        def create_time(self): return started
        def cmdline(self): return ['engine', str(self.pid)]
        def parents(self):
            parent = procs[self.pid].parent
            return [Process(parent)] if parent else []
    def unit_pids(unit):
        if not state['active']:
            raise AITargetUnavailable('local generation unit is not running')
        return list(state['pids'])
    monkeypatch.setattr(up, '_unit_pids', unit_pids)
    monkeypatch.setattr(up.psutil, 'Process', Process)
    monkeypatch.setattr(up.psutil, 'net_connections', lambda kind: [SimpleNamespace(
        status=up.psutil.CONN_LISTEN, laddr=SimpleNamespace(ip='127.0.0.1', port=PORT), pid=state['listen_pid'])])
    return SimpleNamespace(target=AITarget(item['base_url'], 'pick', True), item=item, model=model, state=state, procs=procs)


def test_dispatch_and_proof_pass(world):
    assert gp.configured(world.target).alias == 'pick'
    proof = gp.capture(world.target, gp.configured(world.target))
    assert proof['revision_kind'] == up.UNIT_REVISION_KIND != gp.REVISION_KIND     # 照合の強さが分かる
    assert proof['execution_policy'] == 'local_only'
    assert 'pick' not in str(proof) and str(PORT) not in str(proof)


def test_model_file_change_is_refused(world):
    identity = gp.configured(world.target)
    path = world.model if world.model.is_file() else world.model / 'a.safetensors'
    path.write_bytes(b'tampered-longer')
    with pytest.raises(AITargetUnavailable):
        gp.capture(world.target, identity)


def test_setting_change_is_refused(world):
    identity = gp.configured(world.target)
    world.item['ctx_size'] = 8192
    with pytest.raises(AITargetUnavailable):
        gp.capture(world.target, identity)


def test_stopped_unit_is_refused(world):
    world.state['active'] = False
    with pytest.raises(AITargetUnavailable):
        gp.capture(world.target, None)


def test_listener_outside_the_unit_is_refused(world):
    world.state['listen_pid'] = 99
    world.procs[99] = SimpleNamespace(parent=None)        # unit の子孫ではない別のプロセスが口を持つ
    with pytest.raises(AITargetUnavailable):
        gp.capture(world.target, None)


def test_file_newer_than_the_unit_is_refused(world):
    future = time.time() + 100
    path = world.model if world.model.is_file() else world.model / 'a.safetensors'
    os.utime(path, (future, future))
    with pytest.raises(AITargetUnavailable):
        gp.capture(world.target, None)


def test_missing_model_files_cannot_be_attested(world):
    world.item['model_path'] = '/nonexistent/model'
    with pytest.raises((AITargetUnavailable, OSError)):
        up.configured(world.target)


def test_ollama_digest_and_listener(monkeypatch):
    monkeypatch.setattr(up.psutil, 'net_connections', lambda kind: [SimpleNamespace(
        status=up.psutil.CONN_LISTEN, laddr=SimpleNamespace(ip='127.0.0.1', port=11434), pid=7)])
    monkeypatch.setattr(up.psutil, 'Process', lambda pid: SimpleNamespace(
        pid=pid, create_time=lambda: 1.0, exe=lambda: '/usr/local/bin/ollama'))
    identity = up.ollama_identity('http://127.0.0.1:11434/v1', 'llama3:8b', 'sha256:abc')
    proof = up.ollama_capture(identity, 'sha256:abc')
    assert proof['revision_kind'] == up.OLLAMA_REVISION_KIND
    with pytest.raises(AITargetUnavailable):
        up.ollama_capture(identity, 'sha256:changed')
    with pytest.raises(AITargetUnavailable):
        up.ollama_identity('http://203.0.113.5:11434/v1', 'llama3:8b', 'sha256:abc')
