"""目的: HF のモデルの「新しい世代」（別のリポジトリとして出る後継）を、探してよい作り手の中からだけ見つけ、
形式が同じものだけを評価に合格したときに音声へ自動で入れ、LLM は印だけ出し、旧版は消さないこと。
評価: HF の API は偽物（successors._fetch）で置き換え、本物の通信・モデルの取得・本番の操作はしない（conftest が本物への通信を止める）。
名前の版の取り出し（大きさ・量子化は版ではない）、作り手の完全一致（似た名前の別人・白名単の外の無検閲版を通さない）、
1 日 1 回の覚え、形式の判定（ファイル名の組）、Haas-ja v1.5 のように形式が違う世代は自動で入れないこと、
形式が同じ世代は評価に落ちたら入れず・合格したら入れてリポジトリをピンに記録し旧版を残すこと、旧版へ切り替え・消去ができること、
LLM のランタイムが読めない形式を「使えない」と示すことを確かめる。
対象: file:backend/app/models_mgmt/successors.py, file:backend/app/models_mgmt/successor_scan.py, file:backend/app/speech/model_versions.py, file:backend/app/speech/updates.py, file:backend/app/speech/pins.py
根拠: 2026-12-19 利用者「Haas-ja などの HuggingFace のモデルも新しいのがあるので更新してほしいし、自動更新できないか？」。
同日の実測で Haas-ja v1.5 は手元のデータで v1.0 より悪かった（かな CER 0.7%→1.2%）ので、版の数字が大きいだけでは入れない。
"""
import asyncio
import hashlib

import pytest

OLD = "a" * 40
NEW = "c" * 40


@pytest.fixture()
def hf(monkeypatch, tmp_path):
    """successors の HF の口を偽物にする。repos: {作り手: [(id, lastModified)]}・trees: {repo: [ファイル名]}。"""
    from app.models_mgmt import successors

    monkeypatch.setattr(successors, "data_dir", lambda: tmp_path)
    state = {"search": {}, "trees": {}, "calls": []}

    def fake(url, limit=0):
        state["calls"].append(url)
        if "/tree/main" in url:
            repo = url.split("/api/models/")[1].split("/tree/")[0]
            return [{"type": "file", "path": n} for n in state["trees"].get(repo, [])]
        author = url.split("author=")[1].split("&")[0]
        return [{"id": rid, "lastModified": "2026-12-18T00:00:00.000Z"} for rid in state["search"].get(author, [])]

    monkeypatch.setattr(successors, "_fetch", fake)
    return state


@pytest.mark.parametrize("name,prefix,version,sizes", [
    ("oboroge0/Haas-ja-v1.0-onnx-quantized", "haas-ja", (1, 0), ()),
    ("csukuangfj/sherpa-onnx-nemo-parakeet-tdt-0.6b-v2-int8", "sherpa-onnx-nemo-parakeet-tdt-0.6b", (2,), ("0.6b",)),
    ("unsloth/Qwen3.6-35B-A3B-GGUF", "qwen", (3, 6), ("35b",)),
    ("x/DeepSeek-V4.1-Flash", "deepseek", (4, 1), ()),
])
def test_parse_name_extracts_version_but_not_sizes_or_quants(name, prefix, version, sizes):
    from app.models_mgmt import successors

    parsed = successors.parse_name(name)
    assert (parsed.prefix, parsed.version, parsed.sizes) == (prefix, version, sizes)


def test_parse_name_ignores_quant_and_build_numbers():
    from app.models_mgmt import successors

    assert successors.parse_name("a/whisper-tiny-int8") is None
    assert successors.parse_name("a/Model-Q4_K_M-2507") is None


def test_find_returns_only_allowed_exact_owners_and_newer_versions(hf):
    from app.models_mgmt import successors

    hf["search"] = {
        "third-intelligence": ["third-intelligence/Haas-ja-v1.5-ONNX", "third-intelligence/Haas-ja-v1.0"],
        "oboroge0": ["oboroge0/Haas-ja-v1.0-onnx-quantized", "oboroge0/Haas-ja-v1.2-onnx"],
        # 検索結果に混ざった別人（名前が似ているだけ）は通さない
        "other": ["third-intelligence-fake/Haas-ja-v9.0", "other/Haas-ja-v9.0"],
    }
    found = successors.find("oboroge0/Haas-ja-v1.0-onnx-quantized", ["oboroge0", "third-intelligence"])
    assert [c.repo for c in found] == ["third-intelligence/Haas-ja-v1.5-ONNX", "oboroge0/Haas-ja-v1.2-onnx"]
    assert found[0].newest and not found[1].newest
    assert not any("other" in c.repo or "fake" in c.repo for c in found)
    # 探してよい作り手の外は、そもそも問い合わせない
    assert not any("author=other" in url for url in hf["calls"])


def test_find_rejects_uncensored_from_non_whitelisted_owner_but_allows_whitelisted(hf):
    from app.models_mgmt import successors

    hf["search"] = {"nobody": ["nobody/Qwen4-35B-Uncensored-GGUF"], "huihui-ai": ["huihui-ai/Qwen4-35B-abliterated"],
                    "unsloth": ["unsloth/Qwen4-35B-GGUF", "unsloth/Qwen4-72B-GGUF"]}
    found = successors.find("unsloth/Qwen3.6-35B-A3B-GGUF", ["unsloth", "nobody", "huihui-ai"])
    assert sorted(c.repo for c in found) == ["huihui-ai/Qwen4-35B-abliterated", "unsloth/Qwen4-35B-GGUF"]   # 大きさが違う 72B は別の系列
    assert next(c for c in found if c.owner == "huihui-ai").uncensored


def test_results_are_remembered_for_a_day(hf):
    from app.models_mgmt import successors

    hf["search"] = {"o": ["o/Foo-v2"]}
    successors.find("o/Foo-v1", ["o"])
    count = len(hf["calls"])
    successors.find("o/Foo-v1", ["o"])
    assert len(hf["calls"]) == count
    successors.find("o/Foo-v1", ["o"], force=True)
    assert len(hf["calls"]) == count + 1


def test_scan_marks_same_format_by_file_names(hf):
    from app.models_mgmt import successors

    hf["search"] = {"o": ["o/Foo-v2-int8", "o/Foo-v3-onnx"]}
    hf["trees"] = {"o/Foo-v2-int8": ["a.onnx", "tokens.txt"], "o/Foo-v3-onnx": ["Foo/model.onnx"]}
    found = {c.repo: c for c in successors.scan("o/Foo-v1", ["o"], ["a.onnx", "tokens.txt"])}
    assert found["o/Foo-v2-int8"].same_format is True
    assert found["o/Foo-v3-onnx"].same_format is False and "a.onnx" in found["o/Foo-v3-onnx"].reason


# ---- 音声への適用 ----

@pytest.fixture()
def speech(hf, monkeypatch, tmp_path):
    from app.speech import evaluate, pins, updates
    from app.workflows import asr

    for module in (asr, updates, pins, evaluate, __import__("app.speech.engine_updates", fromlist=["x"])):
        if hasattr(module, "data_dir"):
            monkeypatch.setattr(module, "data_dir", lambda: tmp_path)
    root = tmp_path / "haas"
    (root / "model").mkdir(parents=True)
    body = {"encoder.quantized.onnx": b"old-encoder", "tokens.txt": b"old-tokens"}
    for name, data in body.items():
        (root / "model" / name).write_bytes(data)
    files = {n: (len(d), hashlib.sha256(d).hexdigest()) for n, d in body.items()}
    monkeypatch.setattr(asr, "haas_root", lambda: root)
    monkeypatch.setattr(asr, "HAAS_FILES", files)
    monkeypatch.setattr(asr, "HAAS_REPO", f"https://huggingface.co/oboroge0/Haas-ja-v1.0-onnx-quantized/resolve/{OLD}")
    monkeypatch.setattr(asr, "_PIN_DEFAULTS", {**asr._PIN_DEFAULTS, "asr-haas": (dict(files), asr.HAAS_REPO)})
    monkeypatch.setattr(asr, "haas_ready", lambda: all(
        (root / "model" / n).is_file() and (root / "model" / n).stat().st_size == s for n, (s, _) in asr.HAAS_FILES.items()))
    monkeypatch.setattr(updates, "_HF_APPLY", {"asr-haas": updates._Hf(
        asr.haas_root, lambda: root / "model", lambda: asr.HAAS_FILES, lambda: asr.HAAS_REPO, asr.haas_ready, lambda: "haas")})
    new = {"encoder.quantized.onnx": b"new-encoder-x", "tokens.txt": b"new-tokens"}

    def fake_json(url, hosts, limit=0):
        if "/tree/" in url:
            return [{"type": "file", "path": n, "size": len(d), "lfs": {"oid": hashlib.sha256(d).hexdigest(), "size": len(d)}}
                    for n, d in new.items()]
        return {"sha": NEW}

    async def fake_download(url, target, size, sha, root_, on_chunk):
        target.write_bytes(new[target.name])
        on_chunk(size)
        return hashlib.sha256(new[target.name]).hexdigest()

    async def ok(engine, cwd):
        return None

    monkeypatch.setattr(updates, "_get_json", fake_json)
    monkeypatch.setattr(asr, "_download", fake_download)
    monkeypatch.setattr(asr, "smoke_sherpa", ok)
    return root, new


def _fake_listen(monkeypatch, good: bool):
    from app.speech import engine_updates, evaluate

    async def audio():
        return {"ja": [("こんにちは", None)]}

    async def listen(engines, aud, python, overrides=None):
        heard = "こんにちは" if (good or not overrides) else "さようなら"
        return [evaluate.Sample("ja", "こんにちは", heard=heard, cer=evaluate.cer("こんにちは", heard), seconds=1.0, label="x")]

    monkeypatch.setattr(engine_updates, "_asr_audio", audio)
    monkeypatch.setattr(engine_updates, "_listen_all", listen)


def test_haas_v15_with_different_format_is_shown_but_never_auto_applied(speech, hf):
    from app.speech import updates

    hf["search"] = {"third-intelligence": ["third-intelligence/Haas-ja-v1.5-ONNX"]}
    hf["trees"] = {"third-intelligence/Haas-ja-v1.5-ONNX": ["Haas-ja-v1.5-int8/encoder.onnx", "README.md"]}
    result = updates._successor("asr-haas", "oboroge0/Haas-ja-v1.0-onnx-quantized", ["encoder.quantized.onnx", "tokens.txt"])
    assert result["auto"] is None and result["newest"]["same_format"] is False
    text = updates._successor_view(result)["text"]
    assert "v1.5" in text and "third-intelligence" in text and "形式が違うので自動では入れません" in text


def test_same_format_successor_applies_after_passing_evaluation_and_keeps_old_version(speech, hf, monkeypatch):
    from app.speech import pins, updates
    from app.workflows import asr

    root, new = speech
    _fake_listen(monkeypatch, good=True)
    result = asyncio.run(updates.apply_successor("asr-haas", "third-intelligence/Haas-ja-v1.5-same"))
    assert result["status"] == "updated"
    assert (root / "model" / "tokens.txt").read_bytes() == b"new-tokens"
    entry = pins.load()["asr-haas"]
    assert entry["repo"] == "third-intelligence/Haas-ja-v1.5-same" and entry["revision"] == NEW
    assert asr.HAAS_REPO == f"https://huggingface.co/third-intelligence/Haas-ja-v1.5-same/resolve/{NEW}"
    # 旧版は残る（消えない）。画面の一覧に出て、選び直せる
    rows = updates.kept_versions("asr-haas")
    old = next(r for r in rows if not r["active"])
    assert old["repo"] == "oboroge0/Haas-ja-v1.0-onnx-quantized" and old["default"] is True
    asyncio.run(updates.activate_version("asr-haas", old["key"]))
    assert (root / "model" / "tokens.txt").read_bytes() == b"old-tokens" and "asr-haas" not in pins.load()
    # 使っている版は消せない・使っていない版は消せる
    current = next(r for r in updates.kept_versions("asr-haas") if r["repo"].startswith("third-intelligence"))
    updates.delete_version("asr-haas", current["key"])
    assert not any(r["repo"].startswith("third-intelligence") for r in updates.kept_versions("asr-haas"))
    with pytest.raises(RuntimeError, match="使っている版"):
        updates.delete_version("asr-haas", next(r["key"] for r in updates.kept_versions("asr-haas") if r["key"]))


def test_same_format_successor_that_fails_evaluation_is_not_installed(speech, hf, monkeypatch):
    from app.speech import evaluate, pins, updates

    root, _ = speech
    _fake_listen(monkeypatch, good=False)
    with pytest.raises(evaluate.Rejected):
        asyncio.run(updates.apply_successor("asr-haas", "third-intelligence/Haas-ja-v1.5-same"))
    assert (root / "model" / "tokens.txt").read_bytes() == b"old-tokens" and pins.load() == {}
    assert evaluate.rejected("asr-haas", "third-intelligence/Haas-ja-v1.5-same")   # 自動は毎日やり直さない


def test_pin_with_repo_is_validated():
    from app.speech import pins

    files = {"a": [1, "0" * 64]}
    assert pins.valid_entry({"revision": "a" * 40, "files": files, "repo": "o/n"})
    assert not pins.valid_entry({"revision": "a" * 40, "files": files, "repo": "../x"})


# ---- LLM への適用（印だけ） ----

def test_llm_runtime_that_cannot_read_the_format_says_so():
    from app.models_mgmt import successor_scan

    assert successor_scan.usable_in("strata", "unsloth/Qwen4-35B-GGUF")[0] is True
    ok, reason = successor_scan.usable_in("strata", "mradermacher/Qwen4-35B-i1-GGUF")
    assert ok is False and "GSQ-RCO" in reason
    assert successor_scan.usable_in("llama", "x/Qwen4-GGUF")[0] is True
    assert successor_scan.usable_in("radiance", "unsloth/Qwen4-GGUF")[0] is False


def test_llm_scan_stores_marks_without_fetching_models(hf, monkeypatch, tmp_path):
    from app.models_mgmt import runtime_catalog, successor_scan

    monkeypatch.setattr(successor_scan, "data_dir", lambda: tmp_path)
    entry = runtime_catalog.Entry("llama", "x", "X", repo="unsloth/Qwen3.6-35B-A3B-GGUF")
    monkeypatch.setattr(runtime_catalog, "RUNTIMES", ({"id": "llama"},))
    monkeypatch.setattr(runtime_catalog, "entries_for", lambda rt: [entry])
    hf["search"] = {"unsloth": ["unsloth/Qwen4-35B-GGUF"]}
    saved = successor_scan.scan_all()
    row = saved["items"]["llama|unsloth/Qwen3.6-35B-A3B-GGUF"]["candidates"][0]
    assert row["repo"] == "unsloth/Qwen4-35B-GGUF" and row["same_format"] is True
    assert "llama|unsloth/Qwen3.6-35B-A3B-GGUF" in successor_scan.view()["items"]
