"""目的: Strata の生成の証明（require_provenance）が、系列（Qwen4・Inkling・旧 Qwen など）に依らず、
Strata の起動の記録（launch/cd-<alias>.json）とエンジンの実行ファイルから、対象のファイルとプロセスを照合できること。
根拠: 2026-12-19 TaleForge が local_only＋provenance で既定の LLM（Qwen4・alias qwen4-strata-balanced）を呼ぶと、
configured が「family が qwen でない」と断って必ず 502 になり、モデルを起こす処理（ensure_ready）にも進めず
「LLM が応答しません」と見えた。系列ごとの決め打ちをやめ、起動の記録の経路を全部照合する形へ直した。
評価: Qwen4 の置き方で configured と capture が通る・ファイルが変わったら断る・エンジンの argv が違えば断る・
記録に無いファイルを開いていれば断る・旧 Qwen（単一 GGUF）が従来どおり通る・起動前の記録が無いときは待つ（診断は fail にしない）。
対象: feature:llm-gateway, feature:models, file:backend/app/models_mgmt/strata_provenance.py
"""
from __future__ import annotations

import json
import os
import time
from types import SimpleNamespace

import pytest

from app.models_mgmt import strata, strata_gateway, strata_provenance as sp
from app.models_mgmt.ai_gateway import AITarget, AITargetUnavailable

ALIAS = 'qwen4-strata-balanced'
PORT = 18151


@pytest.fixture
def world(monkeypatch, tmp_path):
    home = tmp_path / 'home'
    comp = home / '.local/share/strata/components'
    (comp / '.updates').mkdir(parents=True)
    (comp / '.updates/state.json').write_text(json.dumps({'engine': {'active': '0.1.2-x'}}))

    def engine(folder, ident, body):
        folder.mkdir(parents=True)
        (folder / 'engine-component.json').write_text(json.dumps({'id': ident, 'entrypoint': 'strata'}))
        (folder / 'strata').write_bytes(body)
        return (folder / 'strata').resolve()
    engine(comp / 'engine/0.1.2-x', 'strata-engine', b'shared')
    old = engine(comp / 'shapes/q4_lite/engine/0.1.1-x', 'strata-q4-lite', b'old')
    exe = engine(comp / 'shapes/q4_lite/engine/0.1.2-x', 'strata-q4-lite', b'new')
    model = tmp_path / 'models/qwen4/main/balanced'
    (model / 'pack/tokenizer').mkdir(parents=True)
    for name in ('dense.bin', 'index.txt'):
        (model / 'pack' / name).write_bytes(b'pack' + name.encode())
    (model / 'vision').mkdir()
    for path in (model / 'Balanced.gguf', model / 'vision/mmproj.gguf', model / 'profile.bin'):
        path.write_bytes(b'GGUF-synthetic')
    (model / 'mtp/rt').mkdir(parents=True)
    (model / 'mtp/rt/dense.bin').write_bytes(b'mtp')
    ple = tmp_path / 'models/qwen4/ple.gguf'
    ple.write_bytes(b'ple')
    (model / 'pack/tokenizer/tokenizer.json').write_text('{}')
    args = ['--pack', str(model / 'pack'), '--native', str(model / 'Balanced.gguf'),
            '--native-dense-gguf', str(model / 'Balanced.gguf'), '--ple-gguf', str(ple),
            '--expert-profile', str(model / 'profile.bin'), '--kv', 'int8', '--vision', '--max-context', '262144']
    record = {'exe': 'component:strata-q4-lite', 'port': PORT, 'args': args,
              'qwen4_mtp': str(model / 'mtp/rt'), 'tokenizer': str(model / 'pack/tokenizer'),
              'vision': {'mmproj': str(model / 'vision/mmproj.gguf'), 'model': str(model / 'Balanced.gguf')}}
    launch = home / '.local/state/strata/launch'
    launch.mkdir(parents=True)
    (launch / f'cd-{ALIAS}.json').write_text(json.dumps(record))
    item = {'alias': ALIAS, 'family': 'qwen4-35b-a3b', 'model': 'balanced', 'port': PORT, 'context': '256k',
            'ctx_size': 262144, 'kv': 'int8', 'vision': 'on', 'parallel': 4, 'drafting': 'auto',
            'model_path': '', 'activated': True}
    monkeypatch.setattr(strata, '_home', lambda: home)
    monkeypatch.setattr(strata_gateway, 'get_instance', lambda alias: item)
    monkeypatch.setattr(strata_gateway, '_read', lambda: {ALIAS: item})
    monkeypatch.setattr(sp, 'require_local_target', lambda target: None)
    started = time.time() + 5       # ファイルより後に起動したことにする
    engine_argv = [str(exe), '--serve', *[a for a in args if a != '--vision'], '--vision', '--batch', '4',
                   '--mtp', str(model / 'mtp/rt'), '--spec', '4']
    server_argv = ['python', '-m', 'serve.server', '--engine', 'strata', '--config', str(launch / f'cd-{ALIAS}.json'),
                   '--host', '127.0.0.1', '--port', str(PORT)]
    state = launch.parent / 'runtime'
    state.mkdir()
    (state / f'launch-cd-{ALIAS}.json').write_text(json.dumps({'host_pid': 1}))
    procs = {
        1: SimpleNamespace(pid=1, argv=['host'], exe=str(exe.parent.parent / 'host')),
        2: SimpleNamespace(pid=2, argv=server_argv, exe='/usr/bin/python'),
        3: SimpleNamespace(pid=3, argv=engine_argv, exe=str(exe)),
    }

    class Process:
        def __init__(self, pid):
            self.pid = pid
            self.p = procs[pid]
        def children(self, recursive=False): return [Process(2), Process(3)]
        def cmdline(self): return self.p.argv
        def exe(self): return self.p.exe
        def uids(self): return SimpleNamespace(real=os.getuid())
        def create_time(self): return started
        def net_connections(self, kind):
            return [SimpleNamespace(status=sp.psutil.CONN_LISTEN, laddr=SimpleNamespace(ip='127.0.0.1', port=PORT))]
    monkeypatch.setattr(sp, 'psutil', SimpleNamespace(**{**vars(sp.psutil), 'Process': Process}))      # 理由は test_unit_provenance
    monkeypatch.setattr(sp, 'host', SimpleNamespace(
        service_owns=lambda name, left, pid: (name, left) == (f'control-deck-strata-{ALIAS}', f'launch-cd-{ALIAS}')))
    # ファイルの時刻は起動より前
    return SimpleNamespace(target=AITarget(f'http://127.0.0.1:{PORT}/v1', ALIAS, True), model=model, procs=procs,
                           launch=launch, record=record, item=item, old=old, exe=exe, comp=comp)


def test_qwen4_layout_is_attested(world):
    identity = sp.configured(world.target)
    labels = {key for key, _ in identity.files}
    assert {'--executable', '--native', '--pack:dense.bin', '--ple-gguf', 'vision.mmproj', 'qwen4_mtp:dense.bin',
            'tokenizer:tokenizer.json'} <= labels
    assert dict(identity.files)['--executable'][0] == str(world.exe)      # 古い版ではなく新しい版の実行ファイル
    proof = sp.capture(world.target, identity)
    assert proof['execution_policy'] == 'local_only' and 'model_ref' in proof


def test_changed_model_file_is_refused(world):
    identity = sp.configured(world.target)
    (world.model / 'Balanced.gguf').write_bytes(b'GGUF-different-size')
    with pytest.raises(AITargetUnavailable):
        sp.capture(world.target, identity)


@pytest.mark.parametrize('flag,value', [('--native', '/elsewhere/Other.gguf'), ('--pack', '/elsewhere/pack'),
                                        ('--ple-gguf', '/elsewhere/ple.gguf')])
def test_engine_argv_with_other_path_is_refused(world, flag, value):
    argv = world.procs[3].argv
    argv[argv.index(flag) + 1] = value
    with pytest.raises(AITargetUnavailable):
        sp.capture(world.target, sp.configured(world.target))


def test_engine_opening_undeclared_file_is_refused(world):
    world.procs[3].argv += ['--lora', '/elsewhere/lora.bin']
    with pytest.raises(AITargetUnavailable):
        sp.capture(world.target, sp.configured(world.target))


def test_wrong_context_is_refused(world):
    argv = world.procs[3].argv
    argv[argv.index('--max-context') + 1] = '1024'
    with pytest.raises(AITargetUnavailable):
        sp.capture(world.target, sp.configured(world.target))


def test_missing_launch_record_is_pending_not_a_crash(world):
    (world.launch / f'cd-{ALIAS}.json').unlink()
    with pytest.raises(AITargetUnavailable):
        sp.configured(world.target)
    assert sp.diagnose() == [(ALIAS, 'pending', 'Strata launch record does not exist yet')]


def test_diagnose_flags_unresolvable_engine(world):
    world.record['exe'] = 'component:no-such-engine'
    (world.launch / f'cd-{ALIAS}.json').write_text(json.dumps(world.record))
    assert sp.diagnose()[0][:2] == (ALIAS, 'fail')


def test_old_qwen_single_gguf_still_passes(world, monkeypatch):
    """旧 qwen（pack なしの単一 GGUF・分割 GGUF）も、同じ規則で通る。"""
    shards = world.model / 'shards'
    shards.mkdir()
    for i in (1, 2):
        (shards / f'm-0000{i}-of-00002.gguf').write_bytes(b'GGUF')
    first = str(shards / 'm-00001-of-00002.gguf')
    world.record.update(exe='component:strata-engine', args=['--native', first, '--max-context', '262144'])
    for key in ('qwen4_mtp', 'tokenizer', 'vision'):
        world.record.pop(key)
    (world.launch / f'cd-{ALIAS}.json').write_text(json.dumps(world.record))
    shared = world.comp / 'engine/0.1.2-x/strata'
    world.procs[3].argv = [str(shared), '--serve', '--native', first, '--max-context', '262144']
    world.procs[3].exe = str(shared)
    world.item['model_path'] = first
    monkeypatch.setattr(strata_gateway, '_validate_model_path', lambda value: value)
    identity = sp.configured(world.target)
    assert '--native:shard-2' in {key for key, _ in identity.files}
    assert sp.capture(world.target, identity)['revision_kind'] == sp.REVISION_KIND
