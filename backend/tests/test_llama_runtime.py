"""目的: llama.cpp ランタイム管理（設定・インスタンス・起動引数・同一ポート・自動起動）の論理が、利用者の設定を正しく反映すること（DL・GPU 不要の部分）。
評価: 設定の保存と往復、不正な引数・値の拒否、draft・cache 型・視覚の最小トークンなどの引数が必要なときだけ渡る、同一ポートの共有で代表が 1 件に決まる、自動起動は最優先の 1 件だけ、削除は共有ファイルを守る、保存が稼働中のユニットへ反映される。
対象: feature:models, file:backend/app/models_mgmt
"""
import itertools
"""llama.cpp ランタイム管理のテスト（DL/GPU 不要のロジック部分）。"""
from types import SimpleNamespace

import pytest
import shlex
from tests.conftest import only_in


def test_backend_asset_matching():
    from app.models_mgmt import llama

    assets = [
        {"name": "llama-linux-amd-vulkan-b10001.tar.gz", "size": 1, "browser_download_url": "u"},
        {"name": "llama-linux-cuda-b10001.tar.gz", "size": 1, "browser_download_url": "u"},
        {"name": "llama-linux-rocm-r9700-b10001.tar.gz", "size": 1, "browser_download_url": "u"},
        {"name": "llama-windows-vulkan-x64.zip", "size": 1, "browser_download_url": "u"},
    ]
    # パターンで backend 判別
    matched = {}
    for a in assets:
        for b, pat in llama.BACKEND_PATTERNS.items():
            if pat.search(a["name"]):
                matched[b] = a["name"]
    assert matched["vulkan"].endswith("vulkan-b10001.tar.gz")
    assert matched["rocm"].endswith("rocm-r9700-b10001.tar.gz")
    assert matched["cuda"].endswith("cuda-b10001.tar.gz")
    assert "windows" not in str(matched)  # Windows zip は対象外


def test_prompt_cache_size_is_passed_when_set(monkeypatch, tmp_path):
    """一度やった prefill を捨てずに済ませる量を渡せるようにする。

    llama.cpp の既定は 8192 MiB。実測で Qwen3.8-27B（ctx 262144）の会話 1 本の
    状態は 6〜13 GiB あり、その枠に収まらない。ログには 2 種類の負けが出ていた
    ——大きすぎて「入れてもらえず skip」が 12 回（中央 10,644 MiB）、収まっても
    次が来て「追い出し」が 28 回（中央 4,767 MiB）。結果、次のターンは prompt を
    丸ごと詰め直す（実測 n_prompt_tokens 191,244 に対し cache 0）。

    前方一致が崩れているのではない。llama.cpp が「頭が変わったので全部読み直す」
    ときは forcing full prompt re-processing を出すが、ログには 1 件も無い。

    0 のときは渡さない。llama.cpp の既定に任せる方が、こちらが数字を持つより
    正しい——上流が既定を変えたときに黙って古い値で固定してしまわない。
    """
    from app.models_mgmt import llama

    monkeypatch.setattr(llama, "_config_path", lambda: tmp_path / "llama-runtime.json")
    llama.save_instance("big", {"alias": "big", "model_path": "/models/big.gguf",
                                "cache_ram_mib": 12288})
    llama.save_instance("small", {"alias": "small", "model_path": "/models/small.gguf",
                                  "port": 9002})
    # unit の ExecStart は引数を 1 つずつ引用符で囲む。
    assert '"--cache-ram" "12288"' in llama._unit_content("big")
    assert "--cache-ram" not in llama._unit_content("small")


def test_config_roundtrip(client, monkeypatch, tmp_path):
    from app.models_mgmt import llama

    monkeypatch.setattr(llama, "_config_path", lambda: tmp_path / "llama-runtime.json")
    cfg = llama.save_config({"tag": "t1", "backend": "rocm",
                             "instance": {"port": 9001, "n_gpu_layers": 32,
                                          "cache_type_k": "q8_0", "spec_type": "draft-mtp",
                                          "extra_args": "--unsafe", "bogus": 1}})
    assert cfg["tag"] == "t1" and cfg["backend"] == "rocm"
    assert cfg["instance"]["port"] == 9001 and cfg["instance"]["n_gpu_layers"] == 32
    assert "bogus" not in cfg["instance"]  # 未知キーは無視
    assert "extra_args" not in cfg["instance"]
    assert cfg["instance"]["cache_type_k"] == "q8_0"
    # 再読込
    assert llama.get_config()["instance"]["port"] == 9001


def test_old_config_is_migrated_with_new_typed_defaults(monkeypatch, tmp_path):
    import json
    from app.models_mgmt import llama

    path = tmp_path / "llama-runtime.json"
    path.write_text(json.dumps({"backend": "vulkan", "instance": {
        "model_path": "/models/old.gguf", "ctx_size": 2048, "extra_args": "--unsafe",
    }}))
    monkeypatch.setattr(llama, "_config_path", lambda: path)
    instance = llama.get_config()["instance"]
    assert instance["model_path"] == "/models/old.gguf" and instance["ctx_size"] == 2048
    assert instance["n_predict"] == 2048 and instance["cache_type_k"] == "f16"
    assert "extra_args" not in instance
    cfg = llama.get_config()
    assert cfg["selected_alias"] == "llama" and cfg["instances"]["llama"]["model_path"] == "/models/old.gguf"


def test_multi_instance_catalog_uniqueness_and_unit_names(monkeypatch, tmp_path):
    import pytest
    from app.models_mgmt import llama

    monkeypatch.setattr(llama, "_config_path", lambda: tmp_path / "multi.json")
    first = llama.save_instance("model-a", {"alias": "model-a", "model_path": "/models/a.gguf", "port": 8080})
    second = llama.save_instance("model-b", {"alias": "model-b", "model_path": "/models/b.gguf", "port": 8081})
    assert set(second["instances"]) == {"model-a", "model-b"}
    assert second["selected_alias"] == "model-b"
    assert first["instances"]["model-a"]["auto_start"] is False
    assert llama.unit_name("model-a") != llama.unit_name("model-b")
    assert llama.unit_name("model-a").startswith("cdapp-llama-model-a-")
    # ポートは共有できる（同一エンドポイントに束ね、起動時に排他制御する）。
    shared = llama.save_instance(
        "model-c", {"alias": "model-c", "model_path": "/models/c.gguf", "port": 8080},
    )
    assert shared["instances"]["model-c"]["endpoint_id"] == shared["instances"]["model-a"]["endpoint_id"]
    assert {i["alias"] for i in llama.instances_on_endpoint(
        shared["instances"]["model-a"]["endpoint_id"])} == {"model-a", "model-c"}
    # 新規登録は既定チャット先を引き継ぐ（従来どおり）
    assert shared["selected_alias"] == "model-c"
    # 既存モデルの保存では既定チャット先を奪わない（利用中のモデルが黙って変わらない）
    resaved = llama.save_instance("model-a", {"ctx_size": 16384})
    assert resaved["selected_alias"] == "model-c"
    assert resaved["instances"]["model-a"]["ctx_size"] == 16384
    # 同じGGUFを別設定で持てる（別CTXで切り替える複製の用途）
    same_file = llama.save_instance(
        "model-d", {"alias": "model-d", "model_path": "/models/a.gguf", "port": 8080},
    )
    assert same_file["instances"]["model-d"]["model_path"] == "/models/a.gguf"


def test_resolve_instance_by_port_prefers_running_then_active_then_priority(monkeypatch, tmp_path):
    """同一ポートを共有したとき、どのモデルがそのポートを代表するかを1件に決める。"""
    from app.models_mgmt import llama

    monkeypatch.setattr(llama, "_config_path", lambda: tmp_path / "resolve.json")
    monkeypatch.setattr(llama, "is_installed", lambda: False)
    llama.save_instance("first", {"alias": "first", "model_path": "/models/a.gguf", "port": 9100})
    llama.save_instance("second", {"alias": "second", "model_path": "/models/b.gguf", "port": 9100})
    llama.reorder_instances(["second", "first"])

    # 稼働中が無ければ最優先（=並びの先頭）
    assert llama.resolve_instance_by_port(9100) == "second"

    # 最後に起動したものが記録されていればそれを優先
    llama._set_active_alias(llama.get_config()["instances"]["first"]["endpoint_id"], "first")
    assert llama.resolve_instance_by_port(9100) == "first"

    # 稼働中があれば最優先
    from app.applications import systemd as sd

    monkeypatch.setattr(sd, "query_status", lambda name: (
        {"status": "RUNNING"} if name == llama.unit_name("second") else {"status": "STOPPED"}
    ))
    assert llama.resolve_instance_by_port(9100) == "second"
    assert 9100 in llama.endpoint_ports()
    assert llama.resolve_instance_by_port(9999) is None


def test_reorder_sets_priority_and_autostart_picks_top_of_endpoint(monkeypatch, tmp_path):
    """同一エンドポイントで auto_start が複数あっても、enable するのは最優先の1件だけ。"""
    from app.applications import systemd as sd
    from app.models_mgmt import llama

    monkeypatch.setattr(llama, "_config_path", lambda: tmp_path / "order.json")
    monkeypatch.setattr(llama, "is_installed", lambda: True)
    monkeypatch.setattr(llama, "_unit_content", lambda alias=None: "unit")
    monkeypatch.setattr(sd, "query_status", lambda name: {"status": "STOPPED"})
    monkeypatch.setattr(sd, "write_unit", lambda name, content: None)
    enabled: dict[str, bool] = {}
    monkeypatch.setattr(sd, "set_enabled", lambda name, value: enabled.__setitem__(name, value))
    for alias in ("a", "b"):
        path = tmp_path / f"{alias}.gguf"
        path.write_bytes(b"GGUF")
        llama.save_instance(alias, {"alias": alias, "model_path": str(path),
                                    "port": 9200, "auto_start": True})
    assert enabled[llama.unit_name("a")] is True
    assert enabled[llama.unit_name("b")] is False

    llama.reorder_instances(["b", "a"])
    assert [i["alias"] for i in llama.list_instances()] == ["b", "a"]
    assert enabled[llama.unit_name("b")] is True
    assert enabled[llama.unit_name("a")] is False


def test_duplicate_instance_shares_endpoint_without_stealing_autostart(monkeypatch, tmp_path):
    from app.models_mgmt import llama

    monkeypatch.setattr(llama, "_config_path", lambda: tmp_path / "dup.json")
    monkeypatch.setattr(llama, "is_installed", lambda: False)
    llama.save_instance("base", {"alias": "base", "model_path": "/models/a.gguf",
                                 "port": 9300, "auto_start": True, "ctx_size": 8192})
    cfg = llama.duplicate_instance("base", "base-long-ctx")
    copy = cfg["instances"]["base-long-ctx"]
    assert copy["endpoint_id"] == cfg["instances"]["base"]["endpoint_id"]
    assert copy["ctx_size"] == 8192
    assert copy["auto_start"] is False


def test_mark_used_matches_local_instance_port(monkeypatch, tmp_path):
    from app.models_mgmt import llama

    monkeypatch.setattr(llama, "_config_path", lambda: tmp_path / "usage.json")
    llama.save_instance("used", {"alias": "used", "model_path": "/models/u.gguf", "port": 8123})
    assert llama.mark_used_by_base_url("http://127.0.0.1:8123/v1") == "used"
    assert llama.get_instance("used")["last_used_at"]
    assert llama.mark_used_by_base_url("https://remote.example/v1") is None


def test_status_shape():
    from app.models_mgmt import llama

    st = llama.runtime_status()
    assert set(st) >= {"installed", "backend", "base_url", "experimental"}
    assert st["experimental"] is True


def test_unit_content_requires_model(monkeypatch, tmp_path):
    from app.models_mgmt import llama

    monkeypatch.setattr(llama, "_config_path", lambda: tmp_path / "c.json")
    llama.save_config({"instance": {"model_path": ""}})
    import pytest

    with pytest.raises(RuntimeError):
        llama._unit_content()


def test_unit_content_generation(monkeypatch, tmp_path):
    from app.models_mgmt import llama

    monkeypatch.setattr(llama, "_config_path", lambda: tmp_path / "c.json")
    monkeypatch.setattr(llama, "current_link", lambda: tmp_path / "current")
    (tmp_path / "current").mkdir()
    llama.save_config({"instance": {"model_path": "/models/m.gguf", "port": 8080,
                                    "n_gpu_layers": 999, "flash_attn": True}})
    content = llama._unit_content()
    assert "--model" in content and "/models/m.gguf" in content
    assert "--port" in content and "8080" in content
    assert "--flash-attn" in content
    assert "--n-predict" in content and "2048" in content
    assert "--cache-type-k" in content and "f16" in content
    assert "--batch-size" in content and "--ubatch-size" in content
    assert "LD_LIBRARY_PATH=" in content  # 共有ライブラリパス


def test_unit_content_typed_mtp_moe_and_cache(monkeypatch, tmp_path):
    from app.models_mgmt import llama

    monkeypatch.setattr(llama, "_config_path", lambda: tmp_path / "c.json")
    monkeypatch.setattr(llama, "current_link", lambda: tmp_path / "current")
    (tmp_path / "current").mkdir()
    llama.save_config({"backend": "rocm", "instance": {
        "model_path": "/models/mtp.gguf", "cache_type_k": "q8_0", "cache_type_v": "q4_0",
        "spec_type": "draft-mtp", "draft_max": 8, "cpu_moe": True,
        "mmap": False, "mlock": True,
    }})
    content = llama._unit_content()
    assert "--cache-type-k" in content and "q8_0" in content
    assert "--cache-type-v" in content and "q4_0" in content
    assert "--spec-type" in content and "draft-mtp" in content and "--spec-draft-n-max" in content
    assert "--draft-max" not in content  # b10001で削除された旧引数を出さない
    assert '"--flash-attn" "off"' in content  # 値必須形式（裸フラグは起動エラーになる）
    assert "--cpu-moe" in content and "--no-mmap" in content and "--mlock" in content
    # ROCmはHIPストリーム複数時のアイドル100%バグ回避（ROCm/ROCm#2625）
    assert 'Environment="GPU_MAX_HW_QUEUES=1"' in content


def test_llama_api_status(admin_client):
    r = admin_client.get("/api/v1/models/llama/status")
    assert r.status_code == 200
    assert "installed" in r.json() and r.json()["experimental"] is True


def test_llama_config_api_rejects_untyped_args_and_bad_values(admin_client):
    headers = {"X-Requested-With": "ControlDeck"}
    for bad in ({"extra_args": "--host 0.0.0.0"}, {"cache_type_k": "q2_unsafe"}, {"model_path": "../../etc/passwd"}):
        body = {"alias": "bad-values", "model_path": "/nonexistent.gguf", **bad}
        assert admin_client.post("/api/v1/models/llama/instances", json=body, headers=headers).status_code == 422, bad


def test_llama_multi_instance_api(admin_client, monkeypatch):
    from app.applications import systemd as sd
    from app.models_mgmt import llama, model_paths
    from tests.conftest import CSRF_HEADERS, _sandbox

    # 新規登録の 2 ルート制限は API でも効く（review #18）。試験用の sandbox を選べるRootにする。
    monkeypatch.setattr(model_paths, "SELECTION_ROOTS", (str(_sandbox),))
    config_path = _sandbox / "llama-multi-test.json"
    gguf_a = _sandbox / "catalog-a.gguf"
    gguf_b = _sandbox / "catalog-b.gguf"
    gguf_a.write_bytes(b"GGUF-a")
    gguf_b.write_bytes(b"GGUF-b")
    monkeypatch.setattr(llama, "_config_path", lambda: config_path)
    monkeypatch.setattr(llama, "is_installed", lambda: False)
    monkeypatch.setattr(llama, "stop_instance", lambda alias=None: (True, ""))
    monkeypatch.setattr(sd, "remove_unit", lambda name: None)
    monkeypatch.setattr(sd, "query_status", lambda name: {"status": "STOPPED"})

    first = admin_client.post("/api/v1/models/llama/instances", json={
        "alias": "catalog-a", "model_path": str(gguf_a), "port": 8201,
    }, headers=CSRF_HEADERS)
    assert first.status_code == 201, first.text
    second = admin_client.post("/api/v1/models/llama/instances", json={
        "alias": "catalog-b", "model_path": str(gguf_b), "port": 8202,
        "cache_type_k": "q8_0", "idle_exclude": True,
    }, headers=CSRF_HEADERS)
    assert second.status_code == 201, second.text
    listed = admin_client.get("/api/v1/models/llama/instances")
    assert listed.status_code == 200
    assert {item["alias"] for item in listed.json()} == {"catalog-a", "catalog-b"}
    gguf_c = _sandbox / "catalog-c.gguf"
    gguf_c.write_bytes(b"GGUF-c")
    # 同じポートの共有は許可される（エンドポイントを共有し、起動時に排他制御する）
    shared = admin_client.post("/api/v1/models/llama/instances", json={
        "alias": "catalog-c", "model_path": str(gguf_c), "port": 8202,
    }, headers=CSRF_HEADERS)
    assert shared.status_code == 201, shared.text
    endpoints = admin_client.get("/api/v1/models/llama/endpoints")
    assert endpoints.status_code == 200
    shared_endpoint = next(e for e in endpoints.json() if e["port"] == 8202)
    assert set(shared_endpoint["aliases"]) == {"catalog-b", "catalog-c"}
    # 優先度の並べ替え
    reordered = admin_client.post("/api/v1/models/llama/instances/reorder", json={
        "order": ["catalog-c", "catalog-a", "catalog-b"],
    }, headers=CSRF_HEADERS)
    assert reordered.status_code == 200
    assert [i["alias"] for i in reordered.json()] == ["catalog-c", "catalog-a", "catalog-b"]
    # 所属モデルがあるエンドポイントは削除できない
    busy = admin_client.post(
        f"/api/v1/models/llama/endpoints/{shared_endpoint['id']}/delete", headers=CSRF_HEADERS,
    )
    assert busy.status_code == 409
    deleted = admin_client.post("/api/v1/models/llama/instances/catalog-b/delete", headers=CSRF_HEADERS)
    assert deleted.status_code == 200 and deleted.json()["gguf_deleted"] is False
    assert gguf_b.exists()


def test_llama_vision_detection_is_same_folder_and_disabled_by_default(admin_client, monkeypatch):
    from app.models_mgmt import llama, model_paths
    from tests.conftest import CSRF_HEADERS, _sandbox

    monkeypatch.setattr(model_paths, "SELECTION_ROOTS", (str(_sandbox),))
    model_dir = _sandbox / "vision-detection"
    model_dir.mkdir()
    monkeypatch.setattr(llama, "_config_path", lambda: model_dir / "llama-runtime.json")
    model = model_dir / "Qwen3.8-27B-Q4_K_M.gguf"
    model.write_bytes(b"GGUF-model")
    projector_b = model_dir / "mmproj-F16.gguf"
    projector_a = model_dir / "MMProj-BF16.GGUF"
    projector_b.write_bytes(b"GGUF-projector-b")
    projector_a.write_bytes(b"GGUF-projector-a")
    (model_dir / "not-a-projector.gguf").write_bytes(b"GGUF-other")
    outside = _sandbox / "mmproj-outside.gguf"
    outside.write_bytes(b"GGUF-outside")
    (model_dir / "mmproj-link.gguf").symlink_to(outside)

    response = admin_client.get(
        "/api/v1/models/llama/vision-detection",
        params={"model_path": str(model)},
        headers=CSRF_HEADERS,
    )
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload == {
        "available": True,
        "candidates": [str(projector_a.resolve()), str(projector_b.resolve())],
        "suggested_path": str(projector_a.resolve()),
        "enabled_by_default": False,
    }

    created = admin_client.post(
        "/api/v1/models/llama/instances",
        json={"alias": "vision-default-off", "model_path": str(model), "port": 8203},
        headers=CSRF_HEADERS,
    )
    assert created.status_code == 201, created.text
    instance = next(item for item in created.json()["instances"].values()
                    if item["alias"] == "vision-default-off")
    assert instance["mmproj_path"] == ""


def test_unit_content_role_embedding_and_reranker(monkeypatch, tmp_path):
    from app.models_mgmt import llama

    monkeypatch.setattr(llama, "_config_path", lambda: tmp_path / "c.json")
    monkeypatch.setattr(llama, "current_link", lambda: tmp_path / "current")
    monkeypatch.setattr(llama, "sync_instance_unit", lambda alias: None)
    (tmp_path / "current").mkdir()
    llama.save_instance("embed", {"alias": "embed", "model_path": "/models/bge-m3.gguf",
                                  "role": "embedding", "port": 8091, "spec_type": "draft-mtp"})
    llama.save_instance("rerank", {"alias": "rerank", "model_path": "/models/qwen3-reranker.gguf",
                                   "role": "reranker", "port": 8092})
    embed_unit = llama._unit_content("embed")
    assert "--embedding" in embed_unit and "--pooling" in embed_unit
    # embedding/reranker では投機的デコーディングを付けない
    assert "--spec-type" not in embed_unit
    rerank_unit = llama._unit_content("rerank", margin_mib=0)
    assert "--rerank" in rerank_unit and "--embedding" not in rerank_unit
    # 補助は共通の VRAM マージンが 0 でも、空いている分だけ GPU に載せる
    assert '"--n-gpu-layers" "auto"' in rerank_unit and '"--fit" "on"' in rerank_unit
    # 起動の失敗が続いたら諦める（2026-11-16〜17: VRAM の取り合いで 2 日に 51 回起動し直した）
    assert "StartLimitBurst=5" in rerank_unit
    # reranker は flash-attn を入れる（切ると R9700 で 15 文書の並べ替えが 18.5 秒、入れると 1.2 秒。2026-11-20 実測）
    # 埋め込みも入れる（bge-m3 の資料 64 件の保存 3.80 → 1.34 秒、ベクトルはコサイン 0.99999 以上で同じ。2026-11-20 実測）
    assert '"--flash-attn" "on"' in rerank_unit and '"--flash-attn" "on"' in embed_unit


def test_find_role_instance(monkeypatch, tmp_path):
    from app.models_mgmt import llama

    monkeypatch.setattr(llama, "_config_path", lambda: tmp_path / "c.json")
    monkeypatch.setattr(llama, "sync_instance_unit", lambda alias: None)
    llama.save_instance("chatm", {"alias": "chatm", "model_path": "/models/chat.gguf", "port": 8090})
    llama.save_instance("embed", {"alias": "embed", "model_path": "/models/bge.gguf",
                                  "role": "embedding", "port": 8091})
    found = llama.find_role_instance("embedding")
    assert found is not None and found["alias"] == "embed"
    assert llama.find_role_instance("reranker") is None
    assert llama.find_role_instance("llm")["alias"] == "chatm"


def test_start_instance_restarts_running_unit_to_apply_saved_settings(monkeypatch, tmp_path):
    """保存済み設定が確実に反映されること。

    save_instance が先に unit を書き出すため、start_instance 側で unit ファイルとの
    差分を見ても常に「変更なし」になり、稼働中は start（no-op）に落ちて設定が
    反映されないバグがあった。稼働中は必ず restart する。
    """
    from app.applications import systemd as sd
    from app.models_mgmt import llama

    monkeypatch.setattr(llama, "_config_path", lambda: tmp_path / "restart.json")
    monkeypatch.setattr(llama, "is_installed", lambda: True)
    monkeypatch.setattr(llama, "server_path", lambda: tmp_path / "llama-server")
    monkeypatch.setattr(llama, "_unit_content", lambda alias=None: "unit")
    monkeypatch.setattr(llama, "mark_used_by_base_url", lambda url: None)
    monkeypatch.setattr("app.models_mgmt.runtime_policy.ensure_gpu_profile",
                        lambda **kwargs: {})
    monkeypatch.setattr(llama, "time", SimpleNamespace(**{**vars(llama.time), "sleep": lambda seconds: None}))
    gguf = tmp_path / "m.gguf"
    gguf.write_bytes(b"GGUF")

    calls: list[str] = []
    monkeypatch.setattr(sd, "write_unit", lambda name, content: None)
    monkeypatch.setattr(sd, "reset_failed", lambda name: None)
    monkeypatch.setattr(sd, "set_enabled", lambda name, value: None)
    monkeypatch.setattr(sd, "stop", lambda name: (True, ""))
    monkeypatch.setattr(sd, "query_status", lambda name: {"status": "RUNNING"})
    monkeypatch.setattr(sd, "restart", lambda name: (calls.append("restart"), (True, ""))[1])
    monkeypatch.setattr(sd, "start", lambda name: (calls.append("start"), (True, ""))[1])

    llama.save_instance("m", {"alias": "m", "model_path": str(gguf), "port": 9600})
    ok, _ = llama.start_instance("m")
    assert ok is True
    assert calls == ["restart"], "稼働中は restart で設定を作り直す"

    calls.clear()
    monkeypatch.setattr(sd, "query_status", lambda name: {"status": "STOPPED"})
    llama.start_instance("m")
    assert calls == ["start"], "停止中は start"


def test_delete_instance_can_remove_gguf_but_protects_shared_files(monkeypatch, tmp_path):
    """GGUF本体の削除は取り消せないので、他が参照中なら消さない。"""
    from app.applications import systemd as sd
    from app.models_mgmt import llama
    from tests.conftest import _sandbox

    monkeypatch.setattr(llama, "_config_path", lambda: tmp_path / "del.json")
    monkeypatch.setattr(llama, "is_installed", lambda: False)
    monkeypatch.setattr(llama, "stop_instance", lambda alias=None: (True, ""))
    monkeypatch.setattr(sd, "remove_unit", lambda name: None)
    shared = _sandbox / "shared.gguf"
    shared.write_bytes(b"GGUF")
    lone = _sandbox / "lone.gguf"
    lone.write_bytes(b"GGUF")

    llama.save_instance("a", {"alias": "a", "model_path": str(shared), "port": 9700})
    llama.save_instance("b", {"alias": "b", "model_path": str(shared), "port": 9701})
    llama.save_instance("c", {"alias": "c", "model_path": str(lone), "port": 9702})

    # 他が参照中（b）なら本体は消さない
    result = llama.delete_instance("a", delete_file=True)
    assert result["gguf_deleted"] is False
    assert "b" in result["reason"]
    assert shared.exists()

    # 既定（delete_file なし）は設定だけ消す
    result = llama.delete_instance("b")
    assert result["gguf_deleted"] is False
    assert shared.exists()

    # 参照が無ければ消す
    result = llama.delete_instance("c", delete_file=True)
    assert result["gguf_deleted"] is True
    assert not lone.exists()


def test_delete_instance_keeps_selection_when_other_model_removed(monkeypatch, tmp_path):
    """使っていないモデルを消しただけで既定チャット先が変わらない。"""
    from app.applications import systemd as sd
    from app.models_mgmt import llama

    monkeypatch.setattr(llama, "_config_path", lambda: tmp_path / "sel.json")
    monkeypatch.setattr(llama, "is_installed", lambda: False)
    monkeypatch.setattr(llama, "stop_instance", lambda alias=None: (True, ""))
    monkeypatch.setattr(sd, "remove_unit", lambda name: None)
    llama.save_instance("keep", {"alias": "keep", "model_path": "/m/k.gguf", "port": 9710})
    llama.save_instance("drop", {"alias": "drop", "model_path": "/m/d.gguf", "port": 9711})
    llama.select_instance("keep")
    llama.delete_instance("drop")
    assert llama.get_config()["selected_alias"] == "keep"


_SPEC_INSTANCE_SEQ = itertools.count()


def _spec_instance(tmp_path, monkeypatch, patch):
    """unit引数の確認用に、最小のinstanceを組んで ExecStart を返す。

    呼ぶたびに別aliasを使う。同じaliasだと save_instance がマージするので、
    直前の呼び出しで指定した値が次の確認へ漏れる。
    """
    from app.models_mgmt import llama

    monkeypatch.setattr(llama, "_config_path", lambda: tmp_path / "llama-runtime.json")
    monkeypatch.setattr(llama, "server_path", lambda: tmp_path / "llama-server")
    alias = f"m{next(_SPEC_INSTANCE_SEQ)}"
    llama.save_instance(alias, {"model_path": "/m/target.gguf", "alias": alias, **patch})
    return next(line for line in llama._unit_content(alias).splitlines()
                if line.startswith("ExecStart="))


def test_new_spec_types_are_accepted(tmp_path, monkeypatch):
    """b10793 で dflash / dspark / eagle3 と ngram 各方式が増えた。"""
    from app.models_mgmt import llama

    for value in ("draft-dflash", "draft-dflash2", "draft-dspark", "draft-eagle3",
                  "ngram-mod", "ngram-map-k", "ngram-map-k4v", "ngram-cache"):
        assert value in llama.SPEC_TYPES


def test_draft_model_is_passed_for_types_that_need_one(tmp_path, monkeypatch):
    exec_start = _spec_instance(tmp_path, monkeypatch, {
        "spec_type": "draft-dflash", "spec_draft_model_path": "/m/draft.gguf",
        "draft_max": 8, "spec_draft_ngl": 99,
    })
    assert '"--spec-type" "draft-dflash"' in exec_start
    assert '"--spec-draft-n-max" "8"' in exec_start
    assert '"--spec-draft-model" "/m/draft.gguf"' in exec_start
    assert '"--spec-draft-ngl" "99"' in exec_start


def test_dflash2_needs_its_draft_model(tmp_path, monkeypatch):
    """Muse Glimmer 1.5 の先読み（b13489 以降）。ドラフトGGUFを渡し、無ければ起動の前に断る。"""
    exec_start = _spec_instance(tmp_path, monkeypatch, {
        "spec_type": "draft-dflash2", "spec_draft_model_path": "/m/draft.gguf"})
    assert '"--spec-type" "draft-dflash2"' in exec_start and '"--spec-draft-model" "/m/draft.gguf"' in exec_start
    with pytest.raises(RuntimeError, match="ドラフトGGUF"):
        _spec_instance(tmp_path, monkeypatch, {"spec_type": "draft-dflash2", "spec_draft_model_path": ""})


def test_thinking_strength_reaches_models_that_cannot_turn_it_off(tmp_path, monkeypatch):
    """目的: 思考を切れないモデル（Muse Glimmer 1.5）でも、画面の思考の設定が効くこと。
    根拠: 会話の型が強さ（reasoning_effort）しか見ず、既定は最も長い。--reasoning off だけでは長く考え続ける。
    対象: file:backend/app/models_mgmt/llama.py
    評価: 切は low、強さはそのまま渡す。自動とほかのモデルの引数は変えない。"""
    from app.models_mgmt import gguf_tensors

    monkeypatch.setattr(gguf_tensors, "effort_only_template", lambda _path: True)
    for think, level in (("off", "low"), ("medium", "medium"), ("xhigh", "xhigh")):
        assert f'"--chat-template-kwargs" "{{\\"reasoning_effort\\": \\"{level}\\"}}"' in _spec_instance(tmp_path, monkeypatch, {"think": think})
    assert "--chat-template-kwargs" not in _spec_instance(tmp_path, monkeypatch, {"think": "auto"})
    monkeypatch.setattr(gguf_tensors, "effort_only_template", lambda _path: False)
    assert "--chat-template-kwargs" not in _spec_instance(tmp_path, monkeypatch, {"think": "off"})


def test_the_draft_max_you_set_is_the_one_that_runs(tmp_path, monkeypatch):
    """画面で変えた先読み上限が、そのまま起動引数になる。

    draft_max_by_backend が入っていると draft_max は使われない。読み書きを
    その欄へ向けていないと、値を変えても効かない項目を見せることになる
    ——実機でそうなった（画面は 4、走っていたのは rocm の 2）。

    backend ごとに適正が違うのが、そもそもこの欄がある理由である（ROCm は
    伸ばすほど落ちる）。片方を変えて、もう片方を巻き込まないことも縛る。
    """
    from app.models_mgmt import llama

    monkeypatch.setattr(llama, "_config_path", lambda: tmp_path / "llama-runtime.json")
    monkeypatch.setattr(llama, "server_path", lambda: tmp_path / "llama-server")
    llama.save_config({"backend": "rocm"})
    llama.save_instance("m", {
        "model_path": "/m/target.gguf", "alias": "m",
        "spec_type": "draft-mtp",
        "draft_max_by_backend": {"vulkan": 6, "rocm": 2},
        "draft_max": 5,
    })

    exec_start = next(line for line in llama._unit_content("m").splitlines()
                      if line.startswith("ExecStart="))
    assert '"--spec-draft-n-max" "5"' in exec_start, "設定した値が起動引数に出ていない"
    # 読み直したときも、走っている値が見えること。
    assert llama.get_instance("m")["draft_max"] == 5
    assert [item for item in llama.list_instances()
            if item["alias"] == "m"][0]["draft_max"] == 5
    # もう片方の backend は触らない。
    stored = llama.get_config()["instances"]["m"]["draft_max_by_backend"]
    assert stored == {"vulkan": 6, "rocm": 5}


def test_the_other_backend_keeps_its_own_draft_max(tmp_path, monkeypatch):
    """backend を切り替えると、その backend の値が見える。

    同じ値で両方を回すと、どちらかが 2 割損をする。見えている数字が backend に
    追随しなければ、その損に気づけない。
    """
    from app.models_mgmt import llama

    monkeypatch.setattr(llama, "_config_path", lambda: tmp_path / "llama-runtime.json")
    monkeypatch.setattr(llama, "server_path", lambda: tmp_path / "llama-server")
    llama.save_config({"backend": "rocm"})
    llama.save_instance("m", {
        "model_path": "/m/target.gguf", "alias": "m",
        "draft_max_by_backend": {"vulkan": 6, "rocm": 2},
    })

    assert llama.get_instance("m")["draft_max"] == 2
    llama.save_config({"backend": "vulkan"})
    assert llama.get_instance("m")["draft_max"] == 6


def test_draft_ngl_auto_is_left_to_the_binary(tmp_path, monkeypatch):
    exec_start = _spec_instance(tmp_path, monkeypatch, {
        "spec_type": "draft-dflash", "spec_draft_model_path": "/m/draft.gguf",
    })
    # -1 は auto。バイナリ既定に任せるので引数を渡さない。
    assert '"--spec-draft-ngl"' not in exec_start


def test_missing_draft_model_fails_with_a_clear_message(tmp_path, monkeypatch):
    import pytest

    with pytest.raises(RuntimeError) as excinfo:
        _spec_instance(tmp_path, monkeypatch, {"spec_type": "draft-eagle3"})
    assert "ドラフトGGUF" in str(excinfo.value)


def test_ngram_and_mtp_need_no_draft_model(tmp_path, monkeypatch):
    for value in ("ngram-mod", "draft-mtp"):
        exec_start = _spec_instance(tmp_path, monkeypatch, {"spec_type": value})
        assert f'"--spec-type" "{value}"' in exec_start
        assert '"--spec-draft-model"' not in exec_start


def test_mtp_from_a_separate_gguf_is_passed_as_draft_model(tmp_path, monkeypatch):
    """目的: MTP 層を別の GGUF で配るモデル（Qwen4 の mtp-*.gguf）で、指定した GGUF を --spec-draft-model に渡す。
    根拠: 2026-12-04 Qwen4-35B-A3B の実測で別ファイルの MTP が +40〜50%。指定が無い MTP は従来どおり渡さない（上の試験）。"""
    exec_start = _spec_instance(tmp_path, monkeypatch, {"spec_type": "draft-mtp", "spec_draft_model_path": "/models/mtp-q4.gguf"})
    assert '"--spec-type" "draft-mtp"' in exec_start
    assert '"--spec-draft-model" "/models/mtp-q4.gguf"' in exec_start


def test_acceptance_thresholds_are_only_passed_when_set(tmp_path, monkeypatch):
    exec_start = _spec_instance(tmp_path, monkeypatch, {"spec_type": "ngram-mod"})
    assert '"--spec-draft-n-min"' not in exec_start and '"--spec-draft-p-min"' not in exec_start
    exec_start = _spec_instance(tmp_path, monkeypatch, {
        "spec_type": "ngram-mod", "draft_min": 2, "draft_p_min": 0.4,
    })
    assert '"--spec-draft-n-min" "2"' in exec_start
    assert '"--spec-draft-p-min" "0.4"' in exec_start


def test_unknown_spec_type_never_reaches_the_unit(tmp_path, monkeypatch):
    import pytest

    with pytest.raises(RuntimeError) as excinfo:
        _spec_instance(tmp_path, monkeypatch, {"spec_type": "draft-bogus"})
    assert "投機デコード種別" in str(excinfo.value)


def test_draft_cache_types_follow_the_target_when_empty(tmp_path, monkeypatch):
    exec_start = _spec_instance(tmp_path, monkeypatch, {
        "spec_type": "draft-dflash", "spec_draft_model_path": "/m/draft.gguf",
    })
    assert '"--spec-draft-type-k"' not in exec_start
    exec_start = _spec_instance(tmp_path, monkeypatch, {
        "spec_type": "draft-dflash", "spec_draft_model_path": "/m/draft.gguf",
        "spec_draft_cache_type_k": "q8_0", "spec_draft_cache_type_v": "q8_0",
    })
    assert '"--spec-draft-type-k" "q8_0"' in exec_start
    assert '"--spec-draft-type-v" "q8_0"' in exec_start


def test_spec_types_are_read_from_the_installed_binary(monkeypatch):
    """種別はバイナリ側で増える。ハードコードで古くならないようにする。"""
    import asyncio

    from app.models_mgmt import llama

    async def _help():
        return ("--spec-type none,draft-simple,draft-dflash,ngram-mod\n"
                "  comma-separated list of types of speculative decoding to use\n")

    monkeypatch.setattr(llama, "_help_text", _help)
    assert asyncio.run(llama.detect_spec_types()) == [
        "none", "draft-simple", "draft-dflash", "ngram-mod",
    ]

    async def _empty():
        return ""

    # 読めないときは既知の上位集合へ落とす（選択肢が消えて設定できなくならないように）。
    monkeypatch.setattr(llama, "_help_text", _empty)
    assert asyncio.run(llama.detect_spec_types()) == list(llama.SPEC_TYPES)


def test_spec_type_accepts_a_comma_separated_list():
    """--spec-type はカンマ区切りで複数取れる（draft系 + draftless系の併用）。"""
    import pytest

    from app.models_mgmt import llama

    assert llama.parse_spec_types("draft-mtp,ngram-mod") == ["draft-mtp", "ngram-mod"]
    assert llama.parse_spec_types(" draft-mtp , ngram-mod ") == ["draft-mtp", "ngram-mod"]
    assert llama.parse_spec_types("") == ["none"]
    with pytest.raises(ValueError):
        llama.parse_spec_types("none,ngram-mod")
    with pytest.raises(ValueError):
        llama.parse_spec_types("draft-mtp,bogus")


def test_combined_spec_types_reach_the_unit(tmp_path, monkeypatch):
    exec_start = _spec_instance(tmp_path, monkeypatch, {"spec_type": "draft-mtp,ngram-mod"})
    assert '"--spec-type" "draft-mtp,ngram-mod"' in exec_start


def test_load_mode_replaces_the_deprecated_mmap_flags(tmp_path, monkeypatch):
    """b10793 で --mmap / --no-mmap / --mlock は deprecated。--load-mode へ寄せる。"""
    from app.models_mgmt import llama

    monkeypatch.setattr(llama, "supports_load_mode", lambda: True)
    exec_start = _spec_instance(tmp_path, monkeypatch, {"load_mode": "dio"})
    assert '"--load-mode" "dio"' in exec_start
    assert '"--no-mmap"' not in exec_start and '"--mlock"' not in exec_start


def test_legacy_mmap_settings_map_onto_load_mode(tmp_path, monkeypatch):
    """既存instanceの mmap/mlock を、等価な load-mode へ写して deprecated を避ける。"""
    from app.models_mgmt import llama

    monkeypatch.setattr(llama, "supports_load_mode", lambda: True)
    assert '"--load-mode" "none"' in _spec_instance(tmp_path, monkeypatch, {"mmap": False})
    assert '"--load-mode" "mlock"' in _spec_instance(
        tmp_path, monkeypatch, {"mmap": False, "mlock": True})
    assert '"--load-mode" "mmap+mlock"' in _spec_instance(
        tmp_path, monkeypatch, {"mmap": True, "mlock": True})
    # 既定（mmap のみ）は auto と同じなので何も渡さない。
    assert '"--load-mode"' not in _spec_instance(tmp_path, monkeypatch, {"mmap": True})


def test_old_binaries_keep_using_the_legacy_flags(tmp_path, monkeypatch):
    from app.models_mgmt import llama

    monkeypatch.setattr(llama, "supports_load_mode", lambda: False)
    exec_start = _spec_instance(tmp_path, monkeypatch, {"mmap": False, "mlock": True})
    assert '"--no-mmap"' in exec_start and '"--mlock"' in exec_start
    assert '"--load-mode"' not in exec_start


def test_unknown_load_mode_is_rejected(tmp_path, monkeypatch):
    import pytest

    from app.models_mgmt import llama

    monkeypatch.setattr(llama, "supports_load_mode", lambda: True)
    with pytest.raises(RuntimeError):
        _spec_instance(tmp_path, monkeypatch, {"load_mode": "bogus"})


def test_image_min_tokens_is_passed_only_for_vision_instances(monkeypatch, tmp_path):
    """画像1枚に割く下限は、mmproj を持つ instance にだけ渡す。

    モデル既定のままだと横長の絵は割り当てが薄い（実測: 960x540 の画面の写しで
    約480トークン）。Qwen3-VL は起動時に「grounding tasks には最低1024必要」と
    警告するので、既定をその下限に合わせる。文字だけの instance には画像が
    来ないので、値が残っていても渡さない。
    """
    from app.models_mgmt import llama

    monkeypatch.setattr(llama, "_config_path", lambda: tmp_path / "llama-runtime.json")
    llama.save_instance("vision", {"alias": "vision", "model_path": "/models/v.gguf",
                                   "mmproj_path": "/models/mmproj.gguf"})
    llama.save_instance("vision-opt-out", {"alias": "vision-opt-out", "model_path": "/models/v.gguf",
                                           "mmproj_path": "/models/mmproj.gguf",
                                           "port": 9003, "image_min_tokens": 0})
    llama.save_instance("text-only", {"alias": "text-only", "model_path": "/models/t.gguf",
                                      "mmproj_path": "", "port": 9004,
                                      "image_min_tokens": 1024})

    assert llama.DEFAULT_INSTANCE["image_min_tokens"] == 1024
    assert '"--image-min-tokens" "1024"' in llama._unit_content("vision")
    # 明示的に 0 を入れた instance は外す。モデル既定のままにする。
    assert "--image-min-tokens" not in llama._unit_content("vision-opt-out")
    assert "--image-min-tokens" not in llama._unit_content("text-only")


def test_existing_vision_instances_inherit_the_image_token_floor(monkeypatch, tmp_path):
    """この鍵を持たない既存の instance も、読み込みのときに既定を拾う。

    save_instance が既定を混ぜるのは新規のときだけなので、以前から在る instance
    の設定ファイルには鍵そのものが無い。設定の読み込みが DEFAULT_INSTANCE を
    土台にしているおかげで、そこが埋まる——埋まらなければ既定を変えても
    起動中のモデルには一生効かない。
    """
    import json

    from app.models_mgmt import llama

    monkeypatch.setattr(llama, "_config_path", lambda: tmp_path / "llama-runtime.json")
    llama.save_instance("old", {"alias": "old", "model_path": "/models/v.gguf",
                                "mmproj_path": "/models/mmproj.gguf"})
    # 以前の版が書いた設定ファイルを再現する。鍵そのものが無い状態にする。
    path = tmp_path / "llama-runtime.json"
    stored = json.loads(path.read_text(encoding="utf-8"))
    del stored["instances"]["old"]["image_min_tokens"]
    path.write_text(json.dumps(stored), encoding="utf-8")
    assert "image_min_tokens" not in stored["instances"]["old"]

    assert llama.get_config()["instances"]["old"]["image_min_tokens"] == 1024
    assert '"--image-min-tokens" "1024"' in llama._unit_content("old")


def test_boot_enablement_uses_preferred_model_on_shared_endpoint(monkeypatch, tmp_path):
    from app.models_mgmt import runtime_policy as rp
    from app.models_mgmt import llama
    from app.applications import systemd as sd
    model = tmp_path / 'model.gguf'
    model.write_bytes(b'gguf')
    members = [{'alias': a, 'model_path': str(model), 'auto_start': True} for a in ('first', 'second')]
    monkeypatch.setattr(llama, 'is_installed', lambda: True)
    monkeypatch.setattr(llama, 'instances_on_endpoint', lambda _: members)
    monkeypatch.setattr(llama, '_unit_content', lambda alias: 'unit '+alias)
    monkeypatch.setattr(rp, 'get_policy', lambda: rp.RuntimePolicy(preferred_models={'llama.cpp': 'second'}))
    monkeypatch.setattr(sd, 'write_unit', lambda *a: None)
    enabled = {}
    monkeypatch.setattr(sd, 'set_enabled', lambda name, value: enabled.update({name: value}))
    llama._sync_endpoint_units('shared')
    assert enabled == {llama.unit_name('first'): False, llama.unit_name('second'): True}
    members[1]['auto_start'] = False
    llama._sync_endpoint_units('shared')
    assert enabled == {llama.unit_name('first'): True, llama.unit_name('second'): False}


def test_exclusive_preferred_boot_model_wins_across_endpoints_but_keeps_helpers(monkeypatch, tmp_path):
    from app.models_mgmt import llama, runtime_policy as rp
    from app.applications import systemd as sd
    model = tmp_path / 'model.gguf'
    model.write_bytes(b'gguf')
    rows = [{'alias': a, 'endpoint_id': a, 'role': role, 'model_path': str(model), 'auto_start': True}
            for a, role in [('first', 'llm'), ('second', 'llm'), ('embed', 'embedding')]]
    monkeypatch.setattr(llama, 'is_installed', lambda: True)
    monkeypatch.setattr(llama, 'list_instances', lambda: rows)
    monkeypatch.setattr(llama, 'instances_on_endpoint', lambda endpoint: [i for i in rows if i['endpoint_id'] == endpoint])
    monkeypatch.setattr(llama, '_unit_content', lambda alias: 'unit '+alias)
    policy = rp.RuntimePolicy(preferred_models={'llama.cpp': 'second'})
    monkeypatch.setattr(rp, 'get_policy', lambda: policy)
    monkeypatch.setattr(sd, 'write_unit', lambda *a: None)
    enabled = {}
    monkeypatch.setattr(sd, 'set_enabled', lambda name, value: enabled.update({name: value}))
    for row in rows:
        llama._sync_endpoint_units(row['endpoint_id'])
    assert enabled == {llama.unit_name('first'): False, llama.unit_name('second'): True, llama.unit_name('embed'): True}
    policy.coexistence = 'coexist'
    llama._sync_endpoint_units('first')
    assert enabled[llama.unit_name('first')] is True


def test_live_kv_placement_switches_only_kv(tmp_path, monkeypatch):
    auto = _spec_instance(tmp_path, monkeypatch, {})
    ram = _spec_instance(tmp_path, monkeypatch, {"kv_placement": "ram"})
    vram = _spec_instance(tmp_path, monkeypatch, {"kv_placement": "vram"})
    assert "--kv-offload" not in auto and "--no-kv-offload" not in auto
    assert "--no-kv-offload" in ram and "--kv-offload" in vram
    def gpu_layers(unit):
        args = shlex.split(unit.removeprefix("ExecStart="))
        return args[args.index("--n-gpu-layers") + 1]

    assert gpu_layers(auto) == gpu_layers(ram) == gpu_layers(vram)


def test_live_kv_placement_rejects_cpu_only_vram(tmp_path, monkeypatch):
    with pytest.raises(ValueError, match="CPU 専用"):
        _spec_instance(tmp_path, monkeypatch, {"kv_placement": "vram", "n_gpu_layers": 0})


def test_live_kv_placement_checks_exact_installed_flag(monkeypatch):
    from app.models_mgmt import llama

    monkeypatch.setattr(llama, "is_installed", lambda: True)
    monkeypatch.setattr(llama, "_help_text_sync", lambda: "--no-kv-offload")
    assert llama._kv_placement_flag({"kv_placement": "ram"}) == "--no-kv-offload"
    with pytest.raises(ValueError, match="対応していません"):
        llama._kv_placement_flag({"kv_placement": "vram"})
    assert llama._kv_placement_flag({}) == ""
    assert llama._kv_fingerprint({}) == llama._kv_fingerprint({"kv_placement": "auto"})
    assert llama._kv_fingerprint({}) != llama._kv_fingerprint({"kv_placement": "ram"})


def test_live_kv_setting_contract():
    from app.models_mgmt import runtime_settings
    from app.models_mgmt.router import LlamaInstanceBody

    candidates = runtime_settings.api_payload()["runtimes"]
    for name, runtime in candidates.items():
        fields = {f["id"]: f for section in runtime["sections"] for f in section["fields"]}
        if name != "llama":
            assert "kv_placement" not in fields
        else:
            assert fields["kv_placement"]["default"] == "auto"
            assert fields["kv_placement"]["choices"] == ["auto", "vram", "ram"]
            assert "kv_placement" in runtime["save_keys"]
    assert LlamaInstanceBody(kv_placement="ram").model_dump()["kv_placement"] == "ram"
    with pytest.raises(ValueError):
        LlamaInstanceBody(kv_placement="ssd")


def test_a_runtime_that_cannot_run_the_settings_says_why(client, admin_client, monkeypatch, tmp_path):
    """目的: 入っている llama.cpp が古くて設定を使えないとき、モデルの登録・保存の画面に理由が出る。
    評価: 登録も保存も 409 で、理由の文がそのまま返る（以前は中身の無い 500 で、直し方が分からなかった）。
    対象: POST・PUT /models/llama/instances の RuntimeError。
    根拠: 2026-12-28 に、2 台の実機の試しで見つけた。"""
    from app.models_mgmt import llama

    def refuse(alias, patch):
        raise RuntimeError("ランタイムを更新してください")

    monkeypatch.setattr(llama, "save_instance", refuse)
    monkeypatch.setattr(llama, "get_instance", lambda alias: {"alias": alias, "model_path": str(tmp_path / "m.gguf"), "port": 18080})
    monkeypatch.setattr("app.models_mgmt.router._llama_instance_patch", lambda body, existing=None: {"alias": "m", "model_path": str(tmp_path / "m.gguf")})
    headers = {"X-Requested-With": "ControlDeck"}
    body = {"alias": "m", "model_path": str(tmp_path / "m.gguf")}
    for answer in (admin_client.post("/api/v1/models/llama/instances", json=body, headers=headers),
                   admin_client.put("/api/v1/models/llama/instances/m", json=body, headers=headers)):
        assert (answer.status_code, answer.json()["detail"]) == (409, "ランタイムを更新してください")


def test_a_started_model_is_used_as_soon_as_it_answers(monkeypatch, tmp_path):
    """目的: 起こしたモデルが答え始めたら、見張りの残りを待たずに使う。ただし、別のプログラムの答えを取り違えない。
    評価: すぐ答えるモデルは 1 秒もかからず「起動できた」になる。起こす前から同じ口で別のプログラムが答えているときは、答えを当てにせず、起動の失敗を返す。
    対象: llama.start_instance の起動直後の見張り。
    根拠: 2026-12-28 の実機の試し。1 秒で使えるモデルでも、いつも 3 秒待っていた。"""
    from app.applications import systemd as sd
    from app.models_mgmt import llama, runtime_policy

    model = tmp_path / "m.gguf"
    model.write_bytes(b"GGUF")
    monkeypatch.setattr(llama, "is_installed", lambda: True)
    monkeypatch.setattr(llama, "get_instance", lambda alias=None: {"alias": "m", "model_path": str(model), "port": 18081})
    monkeypatch.setattr(llama, "mark_used_by_base_url", lambda url: None)
    monkeypatch.setattr(llama, "_unit_content", lambda alias: "")
    monkeypatch.setattr(llama, "_log_tail", lambda alias: "bind: address already in use")
    monkeypatch.setattr(runtime_policy, "ensure_gpu_profile", lambda force=False: None)
    for name in ("write_unit", "reset_failed", "set_enabled", "stop"):
        monkeypatch.setattr(sd, name, lambda *args, **kwargs: (True, ""))
    slept: list[float] = []
    only_in(monkeypatch, llama, "time", sleep=slept.append)
    unit = {"status": "STOPPED"}
    monkeypatch.setattr(sd, "query_status", lambda name: dict(unit))

    def start(name):
        unit["status"] = "RUNNING"
        return True, ""

    monkeypatch.setattr(sd, "start", start)
    monkeypatch.setattr(llama, "_answers", lambda port: unit["status"] == "RUNNING")
    assert llama.start_instance("m") == (True, "")
    assert sum(slept) < 1

    unit["status"] = "STOPPED"
    monkeypatch.setattr(sd, "start", lambda name: (True, ""))          # 口が取れず、すぐ終わる
    monkeypatch.setattr(llama, "_answers", lambda port: True)
    ok, why = llama.start_instance("m")
    assert not ok and "address already in use" in why
