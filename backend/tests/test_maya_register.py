"""More Maya models beside the first: own alias, port, unit and config; registered from files on disk only.

No engine, GPU, systemd or network: the setup and systemctl are replaced.

目的: Maya の「拒否の除去（ablate）」を ControlDeck から使えること。モデルの既定の入／切が config の ablate.default へ
書かれ、要求の ablate が Maya にだけ通り、対応しないモデルではスイッチが出ず入にもできず、設定の変更が監査に残る。
2026-12-21: 未取得の方向ファイルは明示的な ON のときだけ取得・検証し、失敗時は設定を変えない。稼働中の初回取得で自動停止しない。
根拠: 2026-12-19 の依頼「Maya の拒否の削除を入れて、ON/OFF を切り替えられるように」。エンジン（Maya 1.2.x の
docs/SETTINGS.md「Refusal ablation per request」）は、方向のファイルが無いモデルでの ablate=true を 400 で断る。
評価: 偽の config とファイルだけ（エンジン・GPU 無し）。
対象: file:backend/app/models_mgmt/maya_s.py, file:backend/app/models_mgmt/gateway.py, api:PUT /api/v1/features/maya-s/models/{alias}/ablate
"""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
from types import SimpleNamespace

import pytest

from app.models_mgmt import maya_s


class _ThreadScopedSubprocess:
    """maya_s.subprocess の身代わり。`monkeypatch.setattr(maya_s.subprocess, "run", ...)` が標準の subprocess モジュールそのものを
    差し替えると、試験の間は裏のスレッド（nvidia-smi・systemctl などを呼ぶ常駐の係）の subprocess.run まで偽物になり、全体実行の負荷の中で
    refresh の結果が別の値になって揺れた（台帳 #45）。差し替えは試験を動かしているスレッドだけに効かせ、ほかのスレッドは本物を使う。"""

    def __init__(self):
        object.__setattr__(self, "_owner", __import__("threading").get_ident())
        object.__setattr__(self, "_override", None)
        # pytest 9.2 はインスタンスにない動的属性を後片付けで delattr する。
        # 初期値を持たせ、差し替え前の dispatch に戻せるようにする。
        object.__setattr__(self, "run", self._dispatch)

    def _dispatch(self, *args, **kwargs):
        override = object.__getattribute__(self, "_override")
        if override is not None and __import__("threading").get_ident() == object.__getattribute__(self, "_owner"):
            return override(*args, **kwargs)
        return subprocess.run(*args, **kwargs)

    def __getattr__(self, name):
        return getattr(subprocess, name)

    def __setattr__(self, name, value):
        if name == "run":
            object.__setattr__(self, "_override", None if value == self._dispatch else value)
        else:
            object.__setattr__(self, name, value)


@pytest.fixture(autouse=True)
def _thread_scoped_subprocess(monkeypatch):
    monkeypatch.setattr(maya_s, "subprocess", _ThreadScopedSubprocess())
    # 空き容量の差し替えを標準ライブラリ全体に漏らさない。
    monkeypatch.setattr(maya_s, "shutil", SimpleNamespace(**vars(maya_s.shutil)))


@pytest.fixture
def engine(tmp_path, monkeypatch):
    monkeypatch.setattr(maya_s, "data_dir", lambda: tmp_path)
    monkeypatch.setattr(maya_s.os, "geteuid", lambda: 1000)
    monkeypatch.setattr(maya_s, "_ensure_alias_port_available", lambda: None)
    monkeypatch.setattr(maya_s, "_port_busy", lambda *_a: False)
    from app.models_mgmt import large_model_lifecycle, local_llm, runtime_policy
    monkeypatch.setattr(runtime_policy, "_path", lambda: tmp_path / "policy.json")
    monkeypatch.setattr(large_model_lifecycle, "_usage_path", lambda: tmp_path / "usage.json")
    monkeypatch.setattr(local_llm, "port_taken_by_other_runtime", lambda *_a: "")
    monkeypatch.setattr(local_llm, "alias_taken_by_other_runtime", lambda *_a: "")
    source = tmp_path / "runtimes" / "maya-s" / "engine"
    source.mkdir(parents=True)
    (source / "maya.sh").write_text("#!/bin/bash\n", encoding="utf-8")
    (source.parent / "managed.json").write_text(json.dumps({"tag": "v1.1.64"}), encoding="utf-8")
    # The first model, prepared as before.
    first = source / "maya-maya-s-v2-iq2_xxs-hip.json"
    first.write_text(json.dumps({"args": ["--max-context", "1048576"], "env": {"MAYA_GLM_PCIE_SHARE": "0.3"}}))
    (source.parent / "model-prepared.json").write_text(json.dumps({"model": "glm-maya-s"}))
    running: set[str] = set()
    calls: list[list[str]] = []

    def fake_exec(argv, **_kw):
        calls.append(list(argv))
        if argv[:3] == ["systemctl", "--user", "is-active"]:
            return SimpleNamespace(stdout="active\n" if argv[3] in running else "inactive\n", returncode=0)
        if argv[:3] == ["systemctl", "--user", "stop"]:
            running.discard(argv[3])
        if argv[:2] == ["systemd-run", "--user"]:
            running.add(argv[argv.index("--unit") + 1] + ".service")
        return SimpleNamespace(stdout="", returncode=0)

    monkeypatch.setattr(maya_s, "_exec", fake_exec)
    return SimpleNamespace(root=tmp_path, source=source, first=first, running=running, calls=calls)


def _register_row(engine, alias="maya-deepseek-xs", config="maya-ds4-hip.json", port=8100):
    (engine.source / config).write_text(json.dumps({"args": ["--max-context", "65536"]}))
    rows = maya_s._registry() + [{"alias": alias, "setup_id": "deepseek-maya-xs", "family": "deepseek",
                                  "tier": "Maya-XS", "config": config, "port": port, "size_gb": 282.4}]
    maya_s._save_registry(rows)


def test_first_model_keeps_its_identity_beside_registered_ones(engine):
    # MiniMax's Maya-S writes maya-maya-s-hip.json: it must not make the first model's config ambiguous.
    _register_row(engine, "maya-minimax-s", "maya-maya-s-hip.json", 8101)
    _register_row(engine)
    assert maya_s._find_config() == engine.first
    rows = {row["alias"]: row for row in maya_s.list_instances()}
    assert set(rows) == {"maya-s", "maya-minimax-s", "maya-deepseek-xs"}
    assert rows["maya-s"]["port"] == 8099 and rows["maya-s"]["display_name"] == "GLM-5.3-Flash · Maya-S"
    assert rows["maya-deepseek-xs"]["port"] == 8100
    assert rows["maya-deepseek-xs"]["display_name"] == "DeepSeek-V4.1-Flash-1017 · Maya-XS"
    assert rows["maya-deepseek-xs"]["ctx_size"] == 65536
    assert maya_s.residency_key(rows["maya-s"]) == "maya-s:glm-5.3-flash"
    assert maya_s.residency_key(rows["maya-deepseek-xs"]) == "maya-s:deepseek:maya-xs"
    assert maya_s._unit("maya-s") == "control-deck-maya-s.service"
    assert maya_s._unit("maya-deepseek-xs") == "control-deck-maya-deepseek-xs.service"


def test_starting_one_model_stops_the_other_first(engine):
    _register_row(engine)
    engine.running.add("control-deck-maya-s.service")
    assert maya_s.start_instance("maya-deepseek-xs") == (True, "")
    assert engine.running == {"control-deck-maya-deepseek-xs.service"}
    run = next(c for c in engine.calls if c[:2] == ["systemd-run", "--user"])
    launch_config = engine.source / "maya-ds4-hip.json"
    assert str(launch_config) in run and "8100" in run
    assert "--reserve-mib" in json.loads(launch_config.read_text())["args"]
    assert json.loads(launch_config.read_text())["control_deck_vram_margin"]["original"] is None
    assert maya_s.running_alias() == "maya-deepseek-xs"


def test_stop_without_alias_stops_whichever_runs(engine):
    _register_row(engine)
    engine.running.add("control-deck-maya-deepseek-xs.service")
    assert maya_s.is_running()
    assert maya_s.stop_instance() == (True, "")
    assert engine.running == set() and not maya_s.is_running()
    assert maya_s.stop_instance("maya-unknown") == (False, "Mayaのモデル名が不正です")


def _catalog(engine, monkeypatch, **item):
    row = {"family": "glm", "setup_id": "glm-maya-s24", "tier": "Maya-S24", "model": "GLM-5.3-Flash",
           "size_gb": 94.7, "memory_gb": 95, "published": True, "blockers": [],
           "model_dir": str(engine.root / "LLM" / "Maya-S24"), "hf": "hf download x",
           "files": [{"name": "a.gguf", "size": 1, "present": True, "required": True, "what": "model"},
                     {"name": "mmproj.gguf", "size": None, "present": False, "required": False, "what": "vision"}]}
    row.update(item)
    monkeypatch.setattr(maya_s, "_probe", lambda _folder: {"quants": [row], "build": {}, "version": "1.1.64"})
    monkeypatch.setattr(maya_s, "_folder", lambda folder: engine.root / "LLM")
    return row


def test_catalog_is_ready_only_with_every_required_file(engine, monkeypatch):
    _catalog(engine, monkeypatch)
    item = maya_s.catalog("/LLM")["quants"][0]
    assert item["ready"] and item["alias"] == "maya-glm-s24" and item["registered"] == ""
    _catalog(engine, monkeypatch, files=[{"name": "a.gguf", "size": 2_000_000_000, "present": False,
                                          "required": True}])
    item = maya_s.catalog("/LLM")["quants"][0]
    assert not item["ready"] and item["missing_gb"] == 2.0
    _catalog(engine, monkeypatch, blockers=["tokenizers がありません"])
    assert not maya_s.catalog("/LLM")["quants"][0]["ready"]
    # The first model is shown as registered under its own alias.
    _catalog(engine, monkeypatch, setup_id="glm-maya-s", tier="Maya-S")
    assert maya_s.catalog("/LLM")["quants"][0]["registered"] == "maya-s"


def test_register_refuses_missing_files_without_running_the_setup(engine, monkeypatch):
    _catalog(engine, monkeypatch, files=[{"name": "a.gguf", "size": 5, "present": False, "required": True}])
    ran = []
    monkeypatch.setattr(maya_s.subprocess, "run", lambda *a, **k: ran.append(a))
    with pytest.raises(maya_s.MayaError, match="先に取得してください: hf download x"):
        maya_s.register("glm-maya-s24", "/LLM")
    assert ran == []


def test_register_refuses_while_a_maya_model_runs(engine, monkeypatch):
    _catalog(engine, monkeypatch)
    engine.running.add("control-deck-maya-s.service")
    with pytest.raises(maya_s.MayaError, match="停止してから"):
        maya_s.register("glm-maya-s24", "/LLM")


def test_register_runs_the_setup_offline_and_keeps_other_configs(engine, monkeypatch):
    _catalog(engine, monkeypatch)
    _register_row(engine)
    before_first = engine.first.read_bytes()
    seen = {}

    def setup(argv, **kwargs):
        seen["argv"], seen["env"] = argv, kwargs["env"]
        # The setup writes its own config and (wrongly) touches the first model's.
        (engine.source / "maya-maya-s24-hip.json").write_text(json.dumps({"args": [], "port": 8080}))
        engine.first.write_text("{}")
        return subprocess.CompletedProcess(argv, 0)

    monkeypatch.setattr(maya_s.subprocess, "run", setup)
    with pytest.raises(maya_s.MayaError, match="同じ設定ファイル"):
        maya_s.register("glm-maya-s24", "/LLM")
    assert engine.first.read_bytes() == before_first
    assert not (engine.source / "maya-maya-s24-hip.json").exists()

    def clean_setup(argv, **kwargs):
        seen["argv"], seen["env"] = argv, kwargs["env"]
        (engine.source / "maya-maya-s24-hip.json").write_text(json.dumps({"args": [], "port": 8080}))
        return subprocess.CompletedProcess(argv, 0)

    monkeypatch.setattr(maya_s.subprocess, "run", clean_setup)
    row = maya_s.register("glm-maya-s24", "/LLM", context=131072)
    assert row["alias"] == "maya-glm-s24" and row["port"] == 8101  # 8100 is the DeepSeek one
    argv = seen["argv"]
    assert "--download-model" not in argv and "--no-vision" in argv  # vision files are not there
    assert argv[argv.index("--gguf-dir") + 1].endswith("Maya-S24") and argv[argv.index("--context") + 1] == "131072"
    assert seen["env"]["HTTPS_PROXY"] == "http://127.0.0.1:9" and seen["env"]["HF_HUB_OFFLINE"] == "1"
    cfg = json.loads((engine.source / "maya-maya-s24-hip.json").read_text())
    assert cfg["port"] == 8101 and cfg["fit_max_tokens"] is True
    assert engine.first.read_bytes() == before_first
    assert maya_s._find_config() == engine.first
    with pytest.raises(maya_s.MayaError, match="登録済み"):
        maya_s.register("glm-maya-s24", "/LLM")


def test_unregister_removes_only_the_config(engine, tmp_path):
    model = tmp_path / "LLM" / "x.gguf"
    model.parent.mkdir()
    model.write_text("weights")
    _register_row(engine)
    engine.running.add("control-deck-maya-deepseek-xs.service")
    with pytest.raises(maya_s.MayaError, match="停止してから"):
        maya_s.unregister("maya-deepseek-xs")
    engine.running.clear()
    assert maya_s.unregister("maya-deepseek-xs")["removed"]
    assert not (engine.source / "maya-ds4-hip.json").exists() and model.exists()
    assert [row["alias"] for row in maya_s.list_instances()] == ["maya-s"]


def test_the_first_model_can_be_removed_but_keeps_its_engine_config(engine):
    engine.running.add("control-deck-maya-s.service")
    with pytest.raises(maya_s.MayaError, match="停止してから"):
        maya_s.unregister("maya-s")
    engine.running.clear()
    assert maya_s.unregister("maya-s")["removed"]
    assert maya_s.list_instances() == []
    # The tuned engine config (env such as MAYA_GLM_PCIE_SHARE) stays for a later re-prepare.
    assert (engine.source / "maya-maya-s-v2-iq2_xxs-hip.json").exists()


def test_registry_ignores_rows_that_could_escape_the_engine_folder(engine):
    maya_s._save_registry([{"alias": "maya-glm-x", "config": "../../etc/passwd", "port": 8100},
                           {"alias": "rm -rf", "config": "maya-x.json", "port": 8100}])
    assert maya_s._registry() == []


# ---- ダウンロードして登録・ファイルの削除・更新後の準備し直し ----


def _ds_catalog(engine, monkeypatch, root, *, present=False):
    files = []
    for name, what, required in (("Maya-XS/m-1.gguf", "model", True), ("Maya-XS/t-4.gguf", "tables", True),
                                 ("dspark/d.bin", "drafter", False)):
        path = root / name
        files.append({"name": Path(name).name, "path": str(path), "size": 10, "required": required, "what": what,
                      "present": present or path.is_file(), "sha256": ""})
    row = {"family": "deepseek", "setup_id": "deepseek-maya-xs", "tier": "Maya-XS", "model": "DeepSeek-V4.1-Flash",
           "size_gb": 0.1, "memory_gb": 1, "published": True, "blockers": [], "repo": "peasantsmith/ds",
           "revision": "c33d87b", "folder_name": "DeepSeek-V4.1-Flash-1017-Maya-GGUF",
           "repo_root": str(root), "model_dir": str(root / "Maya-XS"), "models_dir": str(root.parent), "files": files}
    if root.name != row["folder_name"]:
        row["folder_error"] = "名前が違います"
    return row


def test_download_plan_uses_the_repo_named_folder_and_checks_space(engine, monkeypatch):
    base = engine.root / "LLM"
    base.mkdir(exist_ok=True)
    item = _ds_catalog(engine, monkeypatch, base)
    plan = maya_s._download_plan(item, base)
    assert plan["download_root"] == str(base / "DeepSeek-V4.1-Flash-1017-Maya-GGUF")
    assert plan["download_files"] == ["m-1.gguf", "t-4.gguf", "d.bin"] and plan["can_download"]
    monkeypatch.setattr(maya_s.shutil, "disk_usage", lambda _p: SimpleNamespace(free=1))
    assert not maya_s._download_plan(item, base)["can_download"]


def test_download_fetches_only_the_manifest_files_at_the_pinned_revision(engine, monkeypatch):
    """目的: マニフェストのファイルだけを、固定の revision から、自前の取得（Range で続きから）で取る。
    根拠: 2026-11-29、hf の CLI（2.4）は続きから取らず、本体の更新のたびに 0 から取り直していた（81GB の断片）。
    hf の CLI が残した続きから取れない断片は片付ける。2 回目は何も取らない。"""
    import asyncio

    from app.models_mgmt import hf

    base = engine.root / "LLM"
    root = base / "DeepSeek-V4.1-Flash-1017-Maya-GGUF"
    base.mkdir(exist_ok=True)
    monkeypatch.setattr(maya_s, "_folder", lambda folder: Path(folder))
    monkeypatch.setattr(maya_s, "_probe", lambda folder: {"quants": [_ds_catalog(engine, monkeypatch, Path(folder))],
                                                         "build": {}, "version": "x"})
    monkeypatch.setattr(hf, "ensure_external_allowed", lambda *_a: None)
    seen = []

    async def fake_file(job, client, url, destination, **kwargs):
        seen.append(url)
        destination.write_bytes(b"x" * 10)
        return 10

    monkeypatch.setattr(hf, "_download_file", fake_file)
    item, got, plan = maya_s._prepare_download("deepseek-maya-xs", str(base))
    stale = got / ".cache" / "huggingface" / "download" / "Maya-XS" / "abc.1234abcd.incomplete"
    stale.parent.mkdir(parents=True)
    stale.write_bytes(b"x")
    asyncio.run(maya_s._fetch_files(None, item, got, plan))
    assert got == root
    assert seen == [f"https://huggingface.co/peasantsmith/ds/resolve/c33d87b/{p}"
                    for p in ("Maya-XS/m-1.gguf", "Maya-XS/t-4.gguf", "dspark/d.bin")]
    assert not stale.exists()
    # Everything there now: a second run downloads nothing.
    seen.clear()
    item, got, plan = maya_s._prepare_download("deepseek-maya-xs", str(base))
    asyncio.run(maya_s._fetch_files(None, item, got, plan))
    assert seen == []


def test_download_refuses_without_space(engine, monkeypatch):
    base = engine.root / "LLM"
    base.mkdir(exist_ok=True)
    monkeypatch.setattr(maya_s, "_folder", lambda folder: Path(folder))
    monkeypatch.setattr(maya_s, "_probe", lambda folder: {"quants": [_ds_catalog(engine, monkeypatch, Path(folder))],
                                                         "build": {}, "version": "x"})
    monkeypatch.setattr(maya_s.shutil, "disk_usage", lambda _p: SimpleNamespace(free=1))
    ran = []
    monkeypatch.setattr(maya_s.subprocess, "run", lambda *a, **k: ran.append(a))
    with pytest.raises(maya_s.MayaError, match="空き容量"):
        maya_s._prepare_download("deepseek-maya-xs", str(base))
    assert ran == []


def test_deleting_files_keeps_shared_tables_and_anything_outside(engine, monkeypatch):
    root = engine.root / "LLM" / "DeepSeek-V4.1-Flash-1017-Maya-GGUF"
    for name in ("Maya-XS/m-1.gguf", "Maya-XS/t-4.gguf", "dspark/d.bin", "keep.txt"):
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_bytes(b"x" * 10)
    _register_row(engine)
    _register_row(engine, "maya-deepseek-s", "maya-ds4s-hip.json", 8101)
    rows = maya_s._registry()
    for row in rows:
        row["folder"] = str(root)
    rows[1]["setup_id"] = "deepseek-maya-s"
    maya_s._save_registry(rows)
    other = {"setup_id": "deepseek-maya-s", "files": [{"path": str(root / "Maya-XS/t-4.gguf")}]}

    def probe(folder):
        return {"quants": [_ds_catalog(engine, monkeypatch, Path(folder)), other], "build": {}, "version": "x"}

    monkeypatch.setattr(maya_s, "_probe", probe)
    result = maya_s.unregister("maya-deepseek-xs", delete_files=True)
    assert result["deleted_files"] == 2
    assert not (root / "Maya-XS/m-1.gguf").exists() and not (root / "dspark").exists()
    assert (root / "Maya-XS/t-4.gguf").exists(), "共有の n-gram 表はほかのモデルが使う"
    assert (root / "keep.txt").exists()
    assert [r["alias"] for r in maya_s._registry()] == ["maya-deepseek-s"]


def test_refresh_after_an_engine_update_keeps_port_and_tuning(engine, monkeypatch):
    root = engine.root / "LLM" / "DeepSeek-V4.1-Flash-1017-Maya-GGUF"
    root.mkdir(parents=True)
    _register_row(engine)
    rows = maya_s._registry()
    rows[0]["folder"] = str(root)
    maya_s._save_registry(rows)
    config = engine.source / "maya-ds4-hip.json"
    config.write_text(json.dumps({"args": ["--max-context", "131072"], "env": {"MAYA_DS4_TUNE": "1"},
                                  "reasoning_effort": "max"}))
    monkeypatch.setattr(maya_s, "_folder", lambda folder: Path(folder))
    monkeypatch.setattr(maya_s, "_probe", lambda folder: {"quants": [_ds_catalog(engine, monkeypatch, Path(folder),
                                                                                  present=True)],
                                                         "build": {}, "version": "x"})

    def setup(argv, **kwargs):
        config.write_text(json.dumps({"args": ["--max-context", "131072"], "env": {"NEW": "1"}}))
        return subprocess.CompletedProcess(argv, 0)

    monkeypatch.setattr(maya_s.subprocess, "run", setup)
    assert maya_s.refresh_registered() == [{"alias": "maya-deepseek-xs", "status": "refreshed"}]
    cfg = json.loads(config.read_text())
    assert cfg["env"] == {"NEW": "1", "MAYA_DS4_TUNE": "1"} and cfg["reasoning_effort"] == "max"
    row = maya_s._registry()[0]
    assert row["port"] == 8100 and row["update_available"] is False

    # A new version lists files that are not there: the old registration stays and is flagged.
    monkeypatch.setattr(maya_s, "_probe", lambda folder: {"quants": [_ds_catalog(engine, monkeypatch, Path(folder))],
                                                         "build": {}, "version": "y"})
    assert maya_s.refresh_registered()[0]["status"] == "new_version"
    assert maya_s.get_instance("maya-deepseek-xs")["update_available"] is True


def test_glm_maya_s_from_the_sheet_comes_back_as_the_first_model(engine, monkeypatch):
    maya_s.unregister("maya-s")  # files were removed; the first model is gone from the list
    assert maya_s.list_instances() == []
    _catalog(engine, monkeypatch, setup_id="glm-maya-s", tier="Maya-S")

    def setup(argv, **kwargs):
        assert argv[argv.index("--port") + 1] == "8099"
        return subprocess.CompletedProcess(argv, 0)

    monkeypatch.setattr(maya_s.subprocess, "run", setup)
    row = maya_s.register("glm-maya-s", "/LLM")
    assert row["alias"] == "maya-s" and row["port"] == 8099
    assert json.loads(engine.first.read_text())["env"]["MAYA_GLM_PCIE_SHARE"] == "0.3"
    assert maya_s._registry() == []


def test_registered_model_settings_write_the_engine_config(engine, admin_client=None):
    """登録したモデル（DS-XS）の個別設定（2026-11-17 の依頼: 設定が一切無い）。エンジンの args・config へ書き、
    既定（auto）に戻した項目はオプションごと外す。起動中は起動と停止の設定だけ変えられる。"""
    _register_row(engine)
    current = maya_s.instance_settings("maya-deepseek-xs")
    assert current["context"] == 65536 and current["dspark"] == "on" and current["mmap_experts"] == "auto"
    maya_s.save_instance_settings("maya-deepseek-xs", {
        "context": 131072, "dspark": "off", "cpu_threads": 12, "vram_experts": 0.5, "ssd_cache": "auto",
        "reasoning_effort": "medium", "thinking_budget": 8192, "temperature": 0.6, "top_p": 0.95})
    cfg = json.loads((engine.source / "maya-ds4-hip.json").read_text())
    args = cfg["args"]
    assert args[args.index("--max-context") + 1] == "131072"
    assert args[args.index("--dspark") + 1] == "off"
    assert args[args.index("--cpu-threads") + 1] == "12"
    assert args[args.index("--vram-experts") + 1] == "0.5"
    assert args[args.index("--ssd-cache") + 1] == "auto"
    assert "--mmap-experts" not in args
    assert cfg["reasoning_effort"] == "medium" and cfg["thinking_budget"] == 8192
    assert cfg["sampling"] == {"temperature": 0.6, "top_p": 0.95}
    # 既定へ戻すとオプションごと外す
    maya_s.save_instance_settings("maya-deepseek-xs", {"cpu_threads": 0, "vram_experts": 0, "ssd_cache": "off"})
    args = json.loads((engine.source / "maya-ds4-hip.json").read_text())["args"]
    assert "--cpu-threads" not in args and "--vram-experts" not in args and "--ssd-cache" not in args
    # 起動中: 起動と停止の設定は変えられ、エンジンの設定は断る
    engine.running.add(maya_s._unit("maya-deepseek-xs"))
    assert maya_s.save_instance_settings("maya-deepseek-xs", {"idle_exclude": True})["idle_exclude"] is True
    with pytest.raises(maya_s.MayaError):
        maya_s.save_instance_settings("maya-deepseek-xs", {"context": 65536})
    with pytest.raises(maya_s.MayaError):
        maya_s.instance_settings("maya-s")                      # 最初のモデルは従来の設定画面


def test_deepseek_vision_is_detected_from_the_pack_and_can_be_switched(engine, tmp_path):
    """DeepSeek（maya-ds4）は pack に vision tower が入っていて --vision off でなければ画像を読む（Maya #416）。
    以前は GLM の見方（config の "vision"）だけで、画像を読めても「読めない」扱いだった（2026-11-18、
    ゲートウェイの画像の解析が断り、モデル画面に印が出なかった）。個別設定で入／切できる。tower が無ければ入にできない。"""
    pack = tmp_path / "maya-ds4"
    pack.mkdir()
    (pack / "ds4.txt").write_text("vision.num_hidden_layers 32\n")
    (engine.source / "maya-ds4-hip.json").write_text(json.dumps({
        "exe": "/x/build-hip/maya-ds4", "args": ["--pack", str(pack), "--vision", "off", "--max-context", "65536"]}))
    rows = maya_s._registry() + [{"alias": "maya-deepseek-xs", "setup_id": "deepseek-maya-xs", "family": "deepseek",
                                  "tier": "Maya-XS", "config": "maya-ds4-hip.json", "port": 8100, "size_gb": 282.4}]
    maya_s._save_registry(rows)
    config = engine.source / "maya-ds4-hip.json"
    assert maya_s.get_instance("maya-deepseek-xs")["vision"] is False          # --vision off
    s = maya_s.instance_settings("maya-deepseek-xs")
    assert s["vision"] == "off" and s["vision_available"] is True
    maya_s.save_instance_settings("maya-deepseek-xs", {"vision": "on"})
    assert "--vision" not in json.loads(config.read_text())["args"]           # 既定（読む）に戻す
    assert maya_s.get_instance("maya-deepseek-xs")["vision"] is True
    maya_s.save_instance_settings("maya-deepseek-xs", {"vision": "off"})
    args = json.loads(config.read_text())["args"]
    assert args[args.index("--vision") + 1] == "off"
    # tower が入っていない pack では入にできない
    (pack / "ds4.txt").write_text("layers 61\n")
    assert maya_s.instance_settings("maya-deepseek-xs")["vision_available"] is False
    with pytest.raises(maya_s.MayaError, match="vision tower"):
        maya_s.save_instance_settings("maya-deepseek-xs", {"vision": "on"})
    assert maya_s.get_instance("maya-deepseek-xs")["vision"] is False


def test_vision_flag_is_written_only_when_chosen_and_a_refusal_saves_nothing(engine, tmp_path):
    """レビュー指摘（2026-11-18）: tower の無いモデルでほかの項目を保存すると --vision off まで書いていた
    （あとで tower を入れても切のまま残る）。断るときは起動の設定も保存しない。相対の --pack はエンジンの作業フォルダから。"""
    work = tmp_path / "engine-cwd"
    (work / "packs" / "ds4").mkdir(parents=True)
    (work / "packs" / "ds4" / "ds4.txt").write_text("layers 61\n")          # tower 無し
    config = engine.source / "maya-ds4-hip.json"
    config.write_text(json.dumps({"exe": "/x/maya-ds4", "cwd": str(work),
                                  "args": ["--pack", "packs/ds4", "--max-context", "65536"]}))
    rows = maya_s._registry() + [{"alias": "maya-deepseek-xs", "setup_id": "deepseek-maya-xs", "family": "deepseek",
                                  "tier": "Maya-XS", "config": "maya-ds4-hip.json", "port": 8100, "size_gb": 282.4}]
    maya_s._save_registry(rows)
    maya_s.save_instance_settings("maya-deepseek-xs", {"cpu_threads": 8})
    assert "--vision" not in json.loads(config.read_text())["args"]
    before = (engine.root / "runtimes" / "maya-s" / "settings.json")
    saved_before = before.read_text() if before.exists() else ""
    with pytest.raises(maya_s.MayaError):
        maya_s.save_instance_settings("maya-deepseek-xs", {"auto_start": True, "vision": "on"})
    assert (before.read_text() if before.exists() else "") == saved_before   # 起動の設定も書いていない
    # tower を入れた（設定し直し）→ 相対の pack でも読めると分かり、切のまま残っていない
    (work / "packs" / "ds4" / "ds4.txt").write_text("vision.num_hidden_layers 32\n")
    assert maya_s.get_instance("maya-deepseek-xs")["vision"] is True
    assert maya_s.instance_settings("maya-deepseek-xs")["vision"] == "on"


# ---- Hy4-Flash（Tencent、エンジン maya-hy4）: 別名・表示名・登録の引数・画像の判定 ----


def _hy4_row(root: Path, *, vision_present: bool, tier: str = "Maya-XS",
             setup_id: str = "hy4-flash-maya-xs", sub: str = "Maya-XS") -> dict:
    """catalog の Hy4 の行（Maya 本体の hy4_entry が返す形: trunk・共通の n-gram 表・mmproj）。
    trunk は <root>/<sub>/、n-gram 表と mmproj は全サイズ共通で <root>/Maya-XS/ に在る。"""
    def f(name: str, size: int, what: str, required: bool, present: bool) -> dict:
        folder = sub if what == "model" else "Maya-XS"
        return {"name": name, "path": str(root / folder / name), "size": size, "present": present,
                "required": required, "what": what, "sha256": ""}
    return {"family": "hy4", "setup_id": setup_id, "tier": tier, "model": "Hy4-Flash",
            "size_gb": 108.1, "memory_gb": 52, "published": True, "blockers": [],
            "repo": "peasantsmith/Hy4-Flash-Maya-GGUF", "revision": "9d73294d", "folder_name": "",
            "subfolder": sub, "repo_root": str(root), "model_dir": str(root / sub),
            "models_dir": str(root), "files": [
                f("Hy4-Flash-Maya-XS-IQ2_XXS-00001-of-00002.gguf", 44_786_173_984, "model", True, True),
                f("Hy4-Flash-Maya-XS-IQ2_XXS-00002-of-00002.gguf", 63_360_616_160, "tables", True, True),
                f("mmproj-Hy4-Flash-Maya-XS.gguf", 784_524_096, "vision", False, vision_present)]}


def test_hy4_registers_its_alias_and_engine_arguments(engine, monkeypatch):
    """Hy4-Flash の登録: 別名 maya-hy4-xs、表示名「Hy4-Flash · Maya-XS」、setup への引数
    （--model hy4-flash-maya-xs・--model-dir・--models-dir）。画像の部品（mmproj）が在れば
    --no-vision を付けず、無ければ付ける（文字だけの登録）。
    根拠: 2026-11-22 の依頼「Maya の設定に hy4 の対応を追加して」。Maya 本体（v1.1.73）の
    write_config_hy4 は mmproj を pack に入れたときだけ画像を読むので、登録時に付いているかで
    決まる。ダウンロードはしない（--download-model を付けない、既存の流れと同じ）。"""
    root = engine.root / "LLM"
    root.mkdir()
    row = _hy4_row(root, vision_present=False)
    monkeypatch.setattr(maya_s, "_probe", lambda _f: {"quants": [row], "build": {}, "version": "1.1.73"})
    monkeypatch.setattr(maya_s, "_folder", lambda folder: root)
    seen = {}

    def setup(argv, **kwargs):
        seen["argv"], seen["env"] = argv, kwargs["env"]
        (engine.source / "maya-hy4-flash-maya-xs.json").write_text(json.dumps({"args": [], "port": 8080}))
        return subprocess.CompletedProcess(argv, 0)

    monkeypatch.setattr(maya_s.subprocess, "run", setup)
    instance = maya_s.register("hy4-flash-maya-xs", str(root))
    assert instance["alias"] == "maya-hy4-xs" and instance["family"] == "hy4"
    assert instance["display_name"] == "Hy4-Flash · Maya-XS" and instance["size_gb"] == 108.1
    assert maya_s.residency_key(instance) == "maya-s:hy4:maya-xs"
    argv = seen["argv"]
    assert argv[argv.index("--model") + 1] == "hy4-flash-maya-xs"
    assert argv[argv.index("--model-dir") + 1] == str(root / "Maya-XS")
    assert argv[argv.index("--models-dir") + 1] == str(root)
    assert "--gguf-dir" not in argv and "--download-model" not in argv
    assert "--parallel" not in argv                   # hy4 は 1 度に 1 要求: --parallel を渡すと本体の setup が fail
    assert seen["env"]["HF_HUB_OFFLINE"] == "1"
    assert "--no-vision" in argv                       # mmproj が無い: 文字だけの登録

    # mmproj を置いて登録し直すと、画像を読む登録になる
    maya_s.unregister("maya-hy4-xs")
    row["files"][-1]["present"] = True
    instance = maya_s.register("hy4-flash-maya-xs", str(root))
    assert "--no-vision" not in seen["argv"]
    cfg = json.loads((engine.source / "maya-hy4-flash-maya-xs.json").read_text())
    assert cfg["port"] == instance["port"] and cfg["fit_max_tokens"] is True


def test_hy4_l_hard_links_the_shared_table_from_the_xs_folder(engine, monkeypatch):
    """目的: L だけを取ったとき（表は XS のフォルダに在る・Hy4 は未登録）、表を L のフォルダへ hard-link して登録する。
    在る名前は上書きしない。取得先の外を指す表は置かない。
    根拠: 2026-11-29 利用者「Hy4 が登録されたと出るが一覧に出ない」。L の取得は済んだのに、ここで
    「先に Maya-XS を登録するか…」と断って失敗し、画面にも失敗が出なかった。"""
    root = engine.root / "LLM"
    (root / "Maya-L").mkdir(parents=True)
    (root / "Maya-XS").mkdir()
    table = root / "Maya-XS" / "Hy4-Flash-Maya-XS-IQ2_XXS-00002-of-00002.gguf"
    table.write_bytes(b"t" * 16)
    row = _hy4_row(root, vision_present=False, tier="Maya-L", setup_id="hy4-flash-maya-l", sub="Maya-L")
    monkeypatch.setattr(maya_s, "_probe", lambda _f: {"quants": [row], "build": {}, "version": "1.1.84"})
    monkeypatch.setattr(maya_s, "_folder", lambda folder: root)

    def setup(argv, **kwargs):
        (engine.source / "maya-hy4-flash-maya-l.json").write_text(json.dumps({"args": [], "port": 8080}))
        return subprocess.CompletedProcess(argv, 0)

    monkeypatch.setattr(maya_s.subprocess, "run", setup)
    instance = maya_s.register("hy4-flash-maya-l", str(root))
    linked = root / "Maya-L" / table.name
    assert instance["alias"] == "maya-hy4-l"
    assert linked.is_file() and not linked.is_symlink() and linked.stat().st_ino == table.stat().st_ino

    # 取得先の外の表は置かない（断る）
    outside = engine.root / "elsewhere" / table.name
    outside.parent.mkdir()
    outside.write_bytes(b"x")
    maya_s.unregister("maya-hy4-l")
    linked.unlink()
    monkeypatch.setattr(maya_s, "_registry", lambda: [])
    row["files"][1]["path"] = str(outside)
    with pytest.raises(maya_s.MayaError, match="XS のフォルダ"):
        maya_s.register("hy4-flash-maya-l", str(root))
    assert not linked.exists()


def test_hy4_vision_comes_from_the_pack_and_deepseek_settings_stay_away(engine, tmp_path):
    """Hy4-Flash の画像の判定: pack（hy4.txt の vision.dim）に入っていて --vision off でないとき。
    個別設定に DeepSeek 専用の鍵（dspark・vision の入/切）が出ない。
    根拠: 2026-11-22 の hy4 対応。判定は Maya 本体（v1.1.73）の hy4_pack_has_vision・write_config_hy4
    （--vision off だけが切）と同じ見方。DeepSeek 専用の分岐（instance_settings・get_instance の
    vision_switched_off）に Hy4 が入ると、無い鍵を設定画面が出し、保存が壊れる。"""
    pack = tmp_path / "maya-hy4"
    pack.mkdir()
    (pack / "hy4.txt").write_text("vision.dim 4096\n")
    config = engine.source / "maya-hy4-flash-maya-xs.json"
    config.write_text(json.dumps({"exe": "/x/build-hip/maya-hy4", "args": ["--pack", str(pack),
                                                                          "--max-context", "65536"]}))
    maya_s._save_registry(maya_s._registry() + [
        {"alias": "maya-hy4-xs", "setup_id": "hy4-flash-maya-xs", "family": "hy4", "tier": "Maya-XS",
         "config": "maya-hy4-flash-maya-xs.json", "port": 8100, "size_gb": 108.1}])
    assert maya_s.get_instance("maya-hy4-xs")["vision"] is True
    instance = maya_s.get_instance("maya-hy4-xs")
    assert instance["vision_switched_off"] is False            # DeepSeek 専用の鍵は出ない
    settings = maya_s.instance_settings("maya-hy4-xs")
    assert "dspark" not in settings and "vision" not in settings and "vision_available" not in settings
    # --vision off で切になる
    args = json.loads(config.read_text())["args"] + ["--vision", "off"]
    config.write_text(json.dumps({"exe": "/x/build-hip/maya-hy4", "args": args}))
    assert maya_s.get_instance("maya-hy4-xs")["vision"] is False
    # pack に vision が入っていなければ読めない（--vision off を外しても）
    (pack / "hy4.txt").write_text("layers 42\n")
    config.write_text(json.dumps({"exe": "/x/build-hip/maya-hy4", "args": ["--pack", str(pack),
                                                                          "--max-context", "65536"]}))
    assert maya_s.get_instance("maya-hy4-xs")["vision"] is False


def test_hy4_download_plan_counts_the_shared_ngram_table(engine, monkeypatch):
    """Hy4-Flash の「ダウンロードして登録」の見積もり: trunk と共通の n-gram 表（S・M・L も
    XS のフォルダから取る）の合計 ≈ 110 GB。指示書の「約 110 GB 要る」の確認。"""
    root = engine.root / "LLM"
    root.mkdir()
    row = _hy4_row(root, vision_present=False)
    for f in row["files"]:
        f["present"] = False
    monkeypatch.setattr(maya_s, "_probe", lambda _f: {"quants": [row], "build": {}, "version": "1.1.73"})
    monkeypatch.setattr(maya_s, "_folder", lambda folder: root)
    plan = maya_s._download_plan(row, root)
    assert plan["download_gb"] == 108.1
    assert plan["download_files"] == ["Hy4-Flash-Maya-XS-IQ2_XXS-00001-of-00002.gguf",
                                      "Hy4-Flash-Maya-XS-IQ2_XXS-00002-of-00002.gguf"]
    assert plan["download_root"] == str(root)
    monkeypatch.setattr(maya_s.shutil, "disk_usage", lambda _p: SimpleNamespace(free=1))
    assert not maya_s._download_plan(row, root)["can_download"]   # 空きが足りなければ始められない


def test_hy4_bigger_sizes_need_the_shared_ngram_placed_or_linked(engine, monkeypatch):
    """S・M・L の n-gram 表（全サイズ共通、XS のフォルダに在り）: このサイズのフォルダにも在るか、
    登録済みの Hy4（config の model_dir から本体の setup が hard-link する）が在るときだけ登録できる。
    どちらでも無ければ、エンジンのビルド（10-30 分）の後で失敗するのではなく先に断る。
    根拠: レビュー指摘（2026-11-22）。本体 v1.1.73 の hy4_places は登録済み Hy4 の config の model_dir か
    --models-dir 直下の正式名フォルダ（Hy4-Flash-Maya-*）しか探さず、ダウンロードの <folder>/Maya-XS は
    対象外 — XS を先に登録しておくのが最短。"""
    root = engine.root / "LLM"
    root.mkdir()
    row = _hy4_row(root, vision_present=False, tier="Maya-S", setup_id="hy4-flash-maya-s", sub="Maya-S")
    monkeypatch.setattr(maya_s, "_probe", lambda _f: {"quants": [row], "build": {}, "version": "1.1.73"})
    monkeypatch.setattr(maya_s, "_folder", lambda folder: root)
    ran = []
    monkeypatch.setattr(maya_s.subprocess, "run", lambda *a, **k: ran.append(a))

    def setup(argv, **kwargs):
        (engine.source / "maya-hy4-flash-maya-s.json").write_text(json.dumps({"args": [], "port": 8080}))
        return subprocess.CompletedProcess(argv, 0)

    # XS が未登録で S のフォルダにも n-gram 表が無い: setup を走らせず先に断る
    with pytest.raises(maya_s.MayaError, match="先に Maya-XS を登録するか"):
        maya_s.register("hy4-flash-maya-s", str(root))
    assert ran == []
    # XS を登録すれば（config の model_dir が残る）、S はそこから hard-link されるので通る
    maya_s._save_registry(maya_s._registry() + [
        {"alias": "maya-hy4-xs", "setup_id": "hy4-flash-maya-xs", "family": "hy4", "tier": "Maya-XS",
         "config": "maya-hy4-flash-maya-xs.json", "port": 8100, "size_gb": 108.1}])
    (engine.source / "maya-hy4-flash-maya-xs.json").write_text(json.dumps({"args": []}))
    monkeypatch.setattr(maya_s.subprocess, "run", setup)
    assert maya_s.register("hy4-flash-maya-s", str(root))["alias"] == "maya-hy4-s"
    # XS を消しても、n-gram 表を S のフォルダへ手で置けば通る
    maya_s.unregister("maya-hy4-s")
    maya_s.unregister("maya-hy4-xs")
    seen = []

    def setup2(argv, **kwargs):
        seen.append(argv)
        (engine.source / "maya-hy4-flash-maya-s.json").write_text(json.dumps({"args": [], "port": 8080}))
        return subprocess.CompletedProcess(argv, 0)

    monkeypatch.setattr(maya_s.subprocess, "run", setup2)
    (root / "Maya-S").mkdir(exist_ok=True)
    (root / "Maya-S" / "Hy4-Flash-Maya-XS-IQ2_XXS-00002-of-00002.gguf").write_bytes(b"x")
    assert maya_s.register("hy4-flash-maya-s", str(root))["alias"] == "maya-hy4-s"
    assert "--no-vision" in seen[0] and "--parallel" not in seen[0]


def test_selftest_warns_when_the_running_engine_and_the_vision_judgement_disagree(monkeypatch):
    """同じ食い違い（エンジンは読めるのに判定は読めない）が起きたら、自己診断で気付けるように。"""
    import httpx

    from app.diagnostics import selftest

    monkeypatch.setattr(maya_s, "list_instances", lambda: [{"alias": "maya-deepseek-xs", "port": 8101,
                                                            "loaded": True, "vision": False}])
    monkeypatch.setattr(httpx, "get", lambda *a, **k: SimpleNamespace(json=lambda: {"images": True}))
    status, text = selftest._maya_vision()
    assert status == "warn" and "maya-deepseek-xs" in text
    monkeypatch.setattr(maya_s, "list_instances", lambda: [{"alias": "maya-deepseek-xs", "port": 8101,
                                                            "loaded": True, "vision": True}])
    assert selftest._maya_vision()[0] is True


# ---- 新しい系列（qwen・ik2・ling。2026-12-05、#966 の続き）の取得・登録の取り回し

def test_flat_families_download_by_their_repo_path_and_multi_repo_is_refused(engine, tmp_path):
    """qwen・ik2・ling は手元ではファイル名だけで並ぶが、repo の中の道は違う（Mini は Maya-L/ の下）。取得は
    "remote" の道で行う。複数の repo にまたがる物（unsloth の UD）は 1 repo・1 revision の取得では取れないので断る。"""
    root = tmp_path / "Inkling-2-Mini"
    row = {"repo": "r/x", "published": True, "size_gb": 1.0, "repo_root": str(root), "files": [
        {"name": "m.gguf", "path": str(root / "m.gguf"), "size": 1000, "present": False, "required": True,
         "what": "model", "remote": "Maya-L/m.gguf"}]}
    root.mkdir()
    assert maya_s._pending_files(row, root) == [("Maya-L/m.gguf", root / "m.gguf", 1000)]
    assert maya_s._download_plan(row, root)["can_download"]
    row["multi_repo"] = ["a/b", "c/d"]
    plan = maya_s._download_plan(row, root)
    assert not plan["can_download"] and "複数の repo" in plan["download_note"]


def test_new_family_aliases_are_accepted_and_labelled():
    for family in ("qwen", "ik2", "ling"):
        assert maya_s._NEW_ALIAS.fullmatch(maya_s._alias_for(family, "Small · IQ2_XXS-mix"))
        assert family in maya_s.FAMILY_LABEL


def test_deepseek_1214_pinned_download(engine, monkeypatch):
    """1214 は 1017 と別の登録名で、本体と補助ファイルを各配布元の固定版から取る。"""
    import asyncio
    from app.features.router import MayaDownloadBody, MayaRegisterBody
    from app.models_mgmt import hf, maya_probe

    key, setup = "1214-gguf-iq1_s", "deepseek-1214-ud-iq1_s"
    folder = engine.root / "DeepSeek-V4.1-Flash-1214-GGUF"
    folder.mkdir()
    for body in (MayaDownloadBody, MayaRegisterBody):
        assert body(setup_id=setup, folder=str(folder)).setup_id == setup
    manifest = engine.root / "download_1214.json"
    pin = [10, "a" * 64]
    manifest.write_text(json.dumps({"unsloth": {
        "repo": "unsloth/DeepSeek-V4.1-Flash-1214-GGUF", "revision": "1" * 40,
        "quants": {"UD-IQ1_S": {"memory_gb": 123, "table": "UD-IQ1_S/skip.gguf",
                                "files": {"UD-IQ1_S/model.gguf": pin, "UD-IQ1_S/skip.gguf": pin}}},
        "side": {"repo": "peasantsmith/side", "revision": "2" * 40,
                 "tables": {"files": {"Maya-XS/t.gguf": pin}}, "drafter": {"files": {"dspark/d.bin": pin}},
                 "vision": {"files": {"vision/v.bin": pin}}}}}))
    maya = SimpleNamespace(DS4_1214_MANIFEST=manifest, DS4_QUANTS={key: "UD-IQ1_S"})
    row = maya_probe.ds4_entry(maya, key, "UD-IQ1_S", setup, folder)
    monkeypatch.setattr(maya_s, "_probe", lambda path: {"quants": [row]})
    monkeypatch.setattr(maya_s, "_folder", Path)
    item = maya_s.catalog(str(folder))["quants"][0]
    assert item["alias"] == "maya-deepseek-1214-ud-iq1-s"
    assert "1214" in maya_s.display_name(item)
    seen = []

    async def fake_file(job, client, url, destination, **kwargs):
        seen.append((url.split("/resolve/")[1], destination.relative_to(folder).as_posix()))
        destination.write_bytes(b"x" * 10)
        return 10

    monkeypatch.setattr(hf, "_download_file", fake_file)
    monkeypatch.setattr(hf, "ensure_external_allowed", lambda *_a: None)
    asyncio.run(maya_s._fetch_files(None, item, folder, {}))
    assert seen == [("1" * 40 + "/UD-IQ1_S/model.gguf", "UD-IQ1_S/model.gguf"),
                    ("2" * 40 + "/Maya-XS/t.gguf", "Engram-Q6_K/t.gguf"),
                    ("2" * 40 + "/dspark/d.bin", "dspark/d.bin"),
                    ("2" * 40 + "/vision/v.bin", "vision/v.bin")]


def test_only_1214_in_deepseek_addition_catalog(monkeypatch):
    rows = [{"family": "deepseek", "setup_id": "deepseek-maya-xs"},
            {"family": "deepseek", "setup_id": "deepseek-1214-ud-iq1_s"},
            {"family": "glm", "setup_id": "glm-maya-s"}]
    monkeypatch.setattr(maya_s, "catalog", lambda folder="": {"quants": rows})
    assert maya_s.addition_catalog()["quants"] == rows[1:]
    assert maya_s.addition_catalog("/models")["quants"] == rows[1:]
    assert maya_s.catalog()["quants"][0]["setup_id"] == "deepseek-maya-xs"


def test_maya_never_opens_a_desktop_browser(engine):
    """ControlDeck が裏で起動する Maya は、デスクトップでブラウザのページを開かない。

    根拠: 2026-12-19 利用者「Maya を起動するとデスクトップの方でブラウザが開かれるのを止めてほしい」。
    Maya の maya.py は DISPLAY があると --open を付け、準備ができたらブラウザを開く。systemd の利用者のサービスは
    デスクトップの環境（DISPLAY）を引き継ぐので開いていた。Maya 自身の止め方 MAYA_NO_OPEN=1 を起動の環境に渡す。
    """
    _register_row(engine)
    assert maya_s.start_instance("maya-deepseek-xs") == (True, "")
    run = next(c for c in engine.calls if c[:2] == ["systemd-run", "--user"])
    assert "--setenv=MAYA_NO_OPEN=1" in run
    assert run.index("--setenv=MAYA_NO_OPEN=1") < run.index("bash")   # systemd-run の引数（命令の前）


def test_unregister_with_file_deletion_works_when_the_files_are_already_gone(engine, tmp_path):
    """元のファイルを先に消したモデルでも、「ファイルも削除する」つきで登録を消せる。

    根拠: 2026-12-19 利用者「LLM の元ファイルを消したら Models の登録を消せなくなった。ファイルがなくても消せるようにして」。
    フォルダが無いと「モデルのフォルダが見つからないため、ファイルは消せません」で登録の削除ごと断っていた。
    """
    _register_row(engine)
    rows = maya_s._registry()
    rows[-1]["folder"] = str(tmp_path / "消したフォルダ")      # もう無い
    maya_s._save_registry(rows)
    result = maya_s.unregister("maya-deepseek-xs", delete_files=True)
    assert result["removed"] and result["deleted_files"] == 0
    assert [row["alias"] for row in maya_s.list_instances()] == ["maya-s"]


def test_unregister_with_file_deletion_still_refuses_a_symlinked_folder(engine, tmp_path):
    """消す物が無いときは通すが、symlink の先（フォルダの外）は従来どおり消さない。"""
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    link.symlink_to(real, target_is_directory=True)
    _register_row(engine)
    rows = maya_s._registry()
    rows[-1]["folder"] = str(link)
    maya_s._save_registry(rows)
    with pytest.raises(maya_s.MayaError, match="通常のフォルダでない"):
        maya_s.unregister("maya-deepseek-xs", delete_files=True)


def test_delete_route_reaches_the_maya_handler_not_the_tier_route(admin_client, monkeypatch):
    """DELETE /features/maya-s/models/{alias} は Maya の登録の削除に届く。

    根拠: 汎用の段のモデルの口 /{feature_id}/models/{tier}（2026-11-24）が先に登録されていて、Maya の削除が
    「この機能には段ごとのモデルがありません」で必ず断られていた（2026-12-19 利用者の報告）。
    """
    seen = {}

    def fake_unregister(alias, *, delete_files=False):
        seen.update(alias=alias, delete_files=delete_files)
        return {"alias": alias, "removed": True, "deleted_files": 0}

    monkeypatch.setattr(maya_s, "unregister", fake_unregister)
    response = admin_client.delete("/api/v1/features/maya-s/models/maya-hy4-l?delete_files=true",
                                    headers={"X-Requested-With": "ControlDeck"})
    assert response.status_code == 200, response.text
    assert seen == {"alias": "maya-hy4-l", "delete_files": True}


# ---- 拒否の除去（ablate） ----

def _direction(engine) -> Path:
    path = engine.root / "direction.gguf"
    path.write_bytes(b"GGUF")
    return path


def _glm_with_direction(engine, alias="maya-glm-m"):
    config = "maya-glm-m-hip.json"
    (engine.source / config).write_text(json.dumps({
        "args": ["--max-context", "65536", "--ablate", str(_direction(engine)), "--ablate-default", "off"],
        "ablate": {"file": str(engine.root / "direction.gguf"), "model": "GLM-5.3-Flash"}}))
    maya_s._save_registry(maya_s._registry() + [{"alias": alias, "setup_id": "glm-maya-m", "family": "glm",
                                                 "tier": "Maya-M", "config": config, "port": 8104, "size_gb": 116.0}])
    return engine.source / config


def test_ablate_default_is_written_to_the_config_and_only_where_a_direction_exists(engine, monkeypatch):
    config = _glm_with_direction(engine)
    _register_row(engine)                       # DeepSeek: 方向のファイル無し
    assert maya_s.get_instance("maya-glm-m")["ablate"] == {"available": True, "supported": True, "default": False, "why": ""}
    blocked = maya_s.get_instance("maya-deepseek-xs")["ablate"]
    assert blocked["available"] is False and "方向のファイル" in blocked["why"]
    state = maya_s.set_ablate_default("maya-glm-m", True)
    assert state["default"] is True
    assert json.loads(config.read_text())["ablate"]["default"] is True
    assert maya_s.get_instance("maya-glm-m")["ablate"]["default"] is True
    maya_s.set_ablate_default("maya-glm-m", False)
    assert "default" not in json.loads(config.read_text())["ablate"]
    def unavailable(_record):
        raise maya_s.MayaError("方向ファイルが公式リポジトリにまだありません")
    monkeypatch.setattr(maya_s, "_fetch_ablate_direction", unavailable)
    with pytest.raises(maya_s.MayaError, match="まだありません"):
        maya_s.set_ablate_default("maya-deepseek-xs", True)
    maya_s.set_ablate_default("maya-deepseek-xs", False)     # 切にするのはいつでもできる


def test_ablate_missing_direction_uses_explicit_toggle_and_correct_checkpoint(engine, monkeypatch):
    _register_row(engine)
    row = maya_s._registry()[0]
    row["setup_id"] = "deepseek-1214-ud-iq1_s"
    maya_s._save_registry([row])
    config = engine.source / row["config"]
    prior = json.loads(config.read_text())
    config.write_text(json.dumps({**prior, "ablate": {"scale": 0.0, "file": "missing.gguf"},
                                  "args": prior["args"] + ["--ablate-scale", "0.0"]}))
    calls = []
    direction = _direction(engine)

    def fetch(record):
        calls.append(maya_s._ablate_key(record["family"], record["setup_id"]))
        return {"file": str(direction), "model": "DeepSeek-V4.1-Flash-1214"}

    monkeypatch.setattr(maya_s, "_fetch_ablate_direction", fetch)
    assert maya_s.get_instance(row["alias"])["ablate"]["can_fetch"]
    assert not calls
    maya_s.set_ablate_default(row["alias"], False)
    assert not calls
    engine.running.add(maya_s._unit(row["alias"]))
    with pytest.raises(maya_s.MayaError, match="停止中"):
        maya_s.set_ablate_default(row["alias"], True)
    assert not calls
    engine.running.clear()
    state = maya_s.set_ablate_default(row["alias"], True)
    assert state["available"] and state["default"]
    assert calls == ["deepseek-1214"]
    cfg = json.loads(config.read_text())
    assert cfg["args"] == prior["args"] + ["--ablate", str(direction), "--ablate-default", "off", "--ablate-scale", "0.0"]
    assert cfg["ablate"]["scale"] == 0.0
    assert cfg["ablate"]["model"] == "DeepSeek-V4.1-Flash-1214"
    maya_s.set_ablate_default(row["alias"], False)
    maya_s.set_ablate_default(row["alias"], True)
    assert calls == ["deepseek-1214"]


def test_ablate_download_failure_preserves_config(engine, monkeypatch):
    _register_row(engine)
    config = engine.source / "maya-ds4-hip.json"
    original = config.read_bytes()

    def fail(_record):
        raise maya_s.MayaError("ハッシュが一致しません")

    monkeypatch.setattr(maya_s, "_fetch_ablate_direction", fail)
    with pytest.raises(maya_s.MayaError, match="ハッシュ"):
        maya_s.set_ablate_default("maya-deepseek-xs", True)
    assert config.read_bytes() == original
    assert not maya_s.get_instance("maya-deepseek-xs")["ablate"]["default"]


def test_ablate_auxiliary_download_is_bounded_and_revision_pinned(engine, monkeypatch):
    import hashlib
    from app.security import malware_scan

    data = b"GGUF-test"
    repo = "peasantsmith/DeepSeek-V4.1-Flash-1214-Maya-GGUF"
    name = "DeepSeek-V4.1-Flash-1214-refusal-direction"
    rev = "a" * 40
    digest = hashlib.sha256(data).hexdigest()
    remote = f"refusal-directions/{name}.bin"
    urls = []

    def probe(key, candidate=None):
        assert key == "deepseek-1214"
        if candidate is not None:
            assert candidate.read_bytes() == data
            return {"model": "DeepSeek-V4.1-Flash-1214"}
        return {"repo": repo, "name": name + ".gguf", "hub_name": name + ".bin", "pin": None}

    def get(url, **kw):
        urls.append((url, kw["limit"]))
        if "/api/models/" in url:
            return json.dumps({"sha": rev, "siblings": [{"rfilename": remote, "size": len(data),
                                                 "lfs": {"sha256": digest}}]}).encode()
        return data

    monkeypatch.setattr(maya_s, "_ablate_probe", probe)
    monkeypatch.setattr(maya_s.egress, "pinned_get_sync", get)
    monkeypatch.setattr(malware_scan, "hf_security_problems", lambda *_a: ([], []))
    monkeypatch.setattr(malware_scan, "gate", lambda *_a, **_kw: None)
    result = maya_s._fetch_ablate_direction({"family": "deepseek", "setup_id": "deepseek-1214-ud-iq1_s"})
    assert Path(result["file"]).read_bytes() == data
    assert urls[1] == (f"https://huggingface.co/{repo}/resolve/{rev}/{remote}", len(data))
    assert len(urls) == 2
    # Reuse the verified copy instead of downloading again.
    assert maya_s._fetch_ablate_direction({"family": "deepseek", "setup_id": "deepseek-1214-ud-iq1_s"}) == result
    assert len(urls) == 2
    Path(result["file"]).unlink()
    digest = "b" * 64
    with pytest.raises(maya_s.MayaError, match="ハッシュ"):
        maya_s._fetch_ablate_direction({"family": "deepseek", "setup_id": "deepseek-1214-ud-iq1_s"})
    assert not Path(result["file"]).exists()


def test_ablate_request_value_follows_request_then_model_default(engine):
    _glm_with_direction(engine)
    _register_row(engine)
    glm, ds = maya_s.get_instance("maya-glm-m"), maya_s.get_instance("maya-deepseek-xs")
    assert maya_s.ablate_for_request(glm, None) is False        # 既定は切（明示して送る）
    assert maya_s.ablate_for_request(glm, True) is True
    maya_s.set_ablate_default("maya-glm-m", True)
    glm = maya_s.get_instance("maya-glm-m")
    assert maya_s.ablate_for_request(glm, None) is True
    assert maya_s.ablate_for_request(glm, False) is False       # 要求の切が既定に勝つ
    assert maya_s.ablate_for_request(ds, None) is None and maya_s.ablate_for_request(ds, False) is None
    with pytest.raises(maya_s.MayaError):
        maya_s.ablate_for_request(ds, True)                     # 対応しないモデルで入を求めたら断る


def test_gateway_passes_ablate_to_maya_only(engine):
    from fastapi import HTTPException
    from app.models_mgmt import gateway

    _glm_with_direction(engine)
    _register_row(engine)
    glm, ds = maya_s.get_instance("maya-glm-m"), maya_s.get_instance("maya-deepseek-xs")
    payload = {"ablate": True}
    gateway._route_ablate(payload, glm)
    assert payload["ablate"] is True
    payload = {}
    gateway._route_ablate(payload, glm)
    assert payload["ablate"] is False                           # 省略はモデルの既定を明示
    payload = {"ablate": True}
    gateway._route_ablate(payload, {"runtime": "llama.cpp", "alias": "x"})
    assert "ablate" not in payload                               # ほかのランタイムへは送らない
    payload = {"ablate": True}
    with pytest.raises(HTTPException) as err:
        gateway._route_ablate(payload, ds)
    assert err.value.status_code == 400
    payload = {"ablate": False}
    gateway._route_ablate(payload, ds)
    assert "ablate" not in payload


def test_ablate_endpoint_toggles_default_and_leaves_an_audit(engine, admin_client, monkeypatch):
    from app.database import SessionLocal
    from app.models import AuditLog

    config = _glm_with_direction(engine)
    _register_row(engine)
    url = "/api/v1/features/maya-s/models/{}/ablate"
    got = admin_client.get(url.format("maya-glm-m")).json()
    assert got["available"] is True and got["default"] is False
    from tests.conftest import CSRF_HEADERS as csrf
    ok = admin_client.put(url.format("maya-glm-m"), json={"on": True}, headers=csrf)
    assert ok.status_code == 200 and ok.json()["default"] is True
    assert json.loads(config.read_text())["ablate"]["default"] is True
    def unavailable(_record):
        raise maya_s.MayaError("方向ファイルがありません")
    monkeypatch.setattr(maya_s, "_fetch_ablate_direction", unavailable)
    refused = admin_client.put(url.format("maya-deepseek-xs"), json={"on": True}, headers=csrf)
    assert refused.status_code == 422
    with SessionLocal() as db:
        rows = db.query(AuditLog).filter(AuditLog.action == "maya-s.ablate_default", AuditLog.resource_id == "maya-glm-m").all()
    assert rows and "true" in str(rows[-1].metadata_json).lower()


def test_maya_provider_sends_ablate_in_the_payload_only_for_models_that_support_it(engine, monkeypatch):
    import asyncio
    from app.models_mgmt import runtime_provider as rp

    _glm_with_direction(engine)
    _register_row(engine)

    async def ready(_alias, **_kw):
        return True

    async def room(*_a, **_kw):
        return None

    async def listener(*_a, **_kw):
        return None

    async def noop(self, request):
        return None

    monkeypatch.setattr(maya_s, "ensure_ready", ready)
    monkeypatch.setattr(maya_s, "prompt_room", room)
    monkeypatch.setattr(rp, "_verify_managed_listener", listener)
    monkeypatch.setattr(rp.OpenAICompatibleRuntimeProvider, "_prepare", noop)
    provider = rp.MayaRuntimeProvider()

    def payload(model, ablate):
        request = rp.RuntimeChatRequest(base_url="http://127.0.0.1:8104/v1", model=model, messages=[], ablate=ablate)
        asyncio.run(provider._prepare(request))
        return provider._payload(request, stream=False)

    assert payload("maya-glm-m", True)["ablate"] is True
    assert payload("maya-glm-m", None)["ablate"] is False
    assert "ablate" not in payload("maya-deepseek-xs", None)
    with pytest.raises(rp.RuntimeProviderError):
        payload("maya-deepseek-xs", True)
