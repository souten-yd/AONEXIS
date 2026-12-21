"""音声と検索モデルの機種別の導入。
目的: Mac と Linux で実行ファイル、wheel、モデル候補を正しく選ぶ。
根拠: 2026-12-21 Mac でも Linux 専用の部品を取得しようとし、導入できなかった。
評価: 実行ファイル名、配布物のハッシュ、機種別の候補、既存ファイルからの登録を照合する。
対象: file:backend/app/speech/irodori_native.py, file:backend/app/speech/venv_locks.py, file:backend/app/models_mgmt/role_presets.py
"""
import asyncio

from app.models_mgmt import llama, role_presets, router
from app.platforms import host
from app.speech import irodori_native, settings, updates, venv_locks
from app.speech.router import engines
from app.workflows import cpu_reranker


def test_native_package_and_locked_wheels():
    name = irodori_native.package_name(irodori_native.VERSION)
    assert name == irodori_native.PACKAGE and name + ".tar.gz" in irodori_native.ARTIFACTS
    assert name.endswith("macos-arm64" if host.apple_silicon else "linux-x64")
    assert irodori_native._DEFAULTS["VERSION"] == ("0.2.1" if host.apple_silicon else "0.1.5")
    for lock in ("sherpa", "haas15"):
        text = venv_locks.lock_text(lock)
        assert ("a3856a97e48ed837" if host.apple_silicon else "704d819265e5d106") in text
        assert ("704d819265e5d106" if host.apple_silicon else "a3856a97e48ed837") not in text


def test_host_catalog_keeps_japanese_english_and_auto():
    view = engines()
    ids = {e["id"] for e in view["engines"]}
    assert {"haas", "haas-v15", "parakeet-en", "auto-ja-en", "irodori-cpu"} <= ids
    assert view["selected"]["tts"] in ids
    assert all(ids.intersection(c.engines) for c in updates.COMPONENTS)
    assert settings.DEFAULTS["tts"] == ("irodori-cpu" if host.apple_silicon else "supertonic-3")
    if host.apple_silicon:
        assert ids.isdisjoint({"whisper", "supertonic-3", "irodori-mf"})
    else:
        assert {"whisper", "supertonic-3", "irodori-mf"} <= ids


def test_retrieval_only_offers_supported_models(monkeypatch):
    monkeypatch.setattr(llama, "find_role_instance", lambda *_: None)
    monkeypatch.setattr(llama, "list_instances", lambda: [])
    monkeypatch.setattr(role_presets, "_existing_file", lambda _: None)
    state = router.retrieval_models()
    ids = {m["id"] for m in state["cpu_rerankers"]}
    presets = {m["id"] for m in role_presets.preset_status()}
    assert cpu_reranker.MODELS["ruri-reranker"]["build"] == ("convert-fp32" if host.apple_silicon else "convert-int8")
    assert "bge-m3" in presets and "ruri-reranker" in ids
    if host.apple_silicon:
        assert ids == {"ruri-reranker"} and presets == {"bge-m3"}
        assert state["choices"] == ["auto", "ruri", "none"]
    else:
        assert ids == set(cpu_reranker.MODELS) and "ruri-reranker-gpu" in ids
        assert "qwen3-reranker-4b" in presets


def test_bge_reuses_llama_and_local_gguf(monkeypatch, tmp_path):
    from unittest.mock import Mock

    model = tmp_path / "bge-m3-FP16.gguf"
    model.touch()
    monkeypatch.setattr(llama, "is_installed", lambda: True)
    monkeypatch.setattr(role_presets, "_existing_file", lambda _: model)
    saved = Mock()
    monkeypatch.setattr(llama, "save_instance", saved)
    asyncio.run(role_presets.install(Mock(), "bge-m3"))
    alias, config = saved.call_args.args
    assert alias == "embed-bge-m3"
    assert config["role"] == "embedding" and config["model_path"] == str(model)
