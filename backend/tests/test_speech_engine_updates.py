"""目的: ASR・TTS の実行部品（sherpa-onnx・whisper.cpp・irodori-cpu・Irodori-MF のモデル）の更新が、現行と新しい版に同じ入力を通す評価に
合格したときだけ切り替え、落ちた版は入れず（理由を残し）、切り替え後に動かなければ元へ戻し、前の版へ巻き戻せること。
評価: 取得・ビルド・署名・音声合成・聞き取りは全て偽物（実際の取得・ビルド・本番のモデルは使わない）。評価の判定（CER の悪化・遅さ・無音・長さ）、
合格したときの印（pins）と固定値の切り替え、評価に落ちたとき置き場所が残らないこと、動作確認の失敗で元へ戻ること、巻き戻し、
壊れた印が使われないこと、自動の更新が評価に落ちた版を繰り返さないことを確かめる。
対象: file:backend/app/speech/engine_updates.py, file:backend/app/speech/evaluate.py, file:backend/app/speech/pins.py, file:backend/app/speech/irodori_native.py, file:backend/app/speech/irodori_files.py
根拠: 2026-12-19 利用者「TTS とエンジンの部品も、ボタンと自動更新で入れ替えられるように。手元で評価してから切り替える」。部品はビルド・署名・venv と対で、
差し替えるだけでは音が壊れても気づけないので、評価に合格しない版は入れないことを守る。
"""
import asyncio
import hashlib
from pathlib import Path

import pytest

from app.speech import evaluate


def _run(coro):
    return asyncio.run(coro)


def _s(text="あ", cer=0.0, seconds=1.0, audio=2.0, rms=0.1, heard="あ", voice=False):
    return evaluate.Sample("ja", text, heard=heard, cer=cer, seconds=seconds, audio_seconds=audio, rms=rms, voice=voice)


# ---- 判定（純粋な関数） ----

def test_judge_asr_passes_equal_and_rejects_regression_slow_and_empty():
    assert evaluate.judge_asr([_s(cer=0.05)], [_s(cer=0.06)]).ok
    worse = evaluate.judge_asr([_s(cer=0.05)], [_s(cer=0.20)])
    assert not worse.ok and "悪くなります" in worse.reasons[0]
    assert not evaluate.judge_asr([_s(cer=0.0)], [_s(cer=0.3)]).ok            # 上限
    slow = evaluate.judge_asr([_s(seconds=2.0)], [_s(seconds=9.0)])
    assert not slow.ok and "遅くなります" in slow.reasons[0]
    assert not evaluate.judge_asr([_s()], [_s(heard="")]).ok


def test_judge_tts_checks_silence_length_cer_speed_and_load():
    assert evaluate.judge_tts([_s()], [_s(audio=2.2)], base_load=10, cand_load=12).ok
    assert "無音" in evaluate.judge_tts([_s()], [_s(rms=0.0)]).reasons[0]
    assert "音の長さ" in evaluate.judge_tts([_s(audio=2.0)], [_s(audio=5.0)]).reasons[0]
    assert not evaluate.judge_tts([_s(cer=0.0)], [_s(cer=0.2)]).ok
    assert evaluate.judge_tts([_s(cer=0.0, voice=True)], [_s(cer=0.09, voice=True)]).ok     # 見本音声は差の許しが広い
    assert not evaluate.judge_tts([_s(seconds=1)], [_s(seconds=10)]).ok
    assert not evaluate.judge_tts([_s()], [_s()], base_load=10, cand_load=100).ok


def test_wav_stats_and_cer_use_existing_yardstick():
    import io
    import wave

    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(16000)
        out.writeframes((b"\x00\x40" * 16000))
    seconds, rms = evaluate.wav_stats(buffer.getvalue())
    assert seconds == 1.0 and 0.4 < rms < 0.6
    assert evaluate.cer("今日は晴れ", "今日は晴れ") == 0.0 and evaluate.cer("今日は晴れ", "") == 1.0


# ---- 部品ごとの更新（偽物の取得・ビルド・評価） ----

@pytest.fixture()
def env(monkeypatch, tmp_path):
    from app.speech import engine_updates, irodori, irodori_files, irodori_native, pins, settings, supertonic, updates
    from app.workflows import asr

    for module in (asr, settings, updates, pins, irodori, irodori_native, evaluate, engine_updates, supertonic):
        if hasattr(module, "data_dir"):
            monkeypatch.setattr(module, "data_dir", lambda: tmp_path)
    wav = tmp_path / "ref.wav"
    wav.write_bytes(b"x" * 100)

    async def audio():
        return {"ja": [("こんにちは", wav)], "en": [("hello", wav)]}

    monkeypatch.setattr(engine_updates, "_asr_audio", audio)
    yield tmp_path
    engine_updates.apply_all_pins()     # 印を消した（tmp の）状態へ。固定値を既定へ戻してから monkeypatch が戻る


def test_broken_pins_are_ignored(env):
    from app.speech import irodori_native, pins

    pins.save({"tts-irodori-cpu": {"version": "v9", "data": {"tool": "9.9", "artifacts": {"x": [1, "nothex"]}, "binary_size": 1, "binary_hash": "z"}},
               "asr-sherpa": {"version": "9", "data": {"venv": "../../etc", "packages": ["x==1"]}}})
    irodori_native.apply_pins()
    from app.workflows import asr

    asr.apply_pins()
    assert irodori_native.VERSION == irodori_native._DEFAULTS["VERSION"] and asr.HAAS_VENV == "venv"


def _sherpa_fakes(monkeypatch, root, *, cand_cer, smoke_ok=True):
    from app.speech import engine_updates, updates
    from app.workflows import asr

    monkeypatch.setattr(asr, "haas_root", lambda: root)
    (root / "venv/bin").mkdir(parents=True)
    (root / "venv/bin/python").write_text("")
    (root / "venv-ready").write_text(",".join(asr.HAAS_PACKAGES))
    monkeypatch.setattr(updates, "_pypi_version", lambda name: "9.0.0")
    monkeypatch.setattr(engine_updates, "_pypi_hashes", lambda name, version: ["a" * 64])
    monkeypatch.setattr(engine_updates, "_sherpa_engines", lambda: ["haas"])
    built = []

    async def build(job, venv, packages, hashes=None):
        (root / venv / "bin").mkdir(parents=True)
        (root / venv / "bin/python").write_text("")
        asr.sherpa_marker(venv).write_text(",".join(packages))
        built.append((venv, packages, hashes))

    async def listen(engine, wav, cwd, python=None):
        return "こんにちは" if python is None or python.parent.parent.name == "venv" else "ちがう"

    smoked = []

    async def smoke(engine, cwd):
        smoked.append(asr.HAAS_VENV)
        if not smoke_ok:
            raise RuntimeError("load failed")

    monkeypatch.setattr(asr, "build_sherpa_venv", build)
    monkeypatch.setattr(asr, "listen", listen)
    monkeypatch.setattr(asr, "smoke_sherpa", smoke)
    monkeypatch.setattr(engine_updates, "_u", lambda: updates)
    return built, smoked


def test_sherpa_update_accepts_good_candidate_and_rolls_back(env, monkeypatch):
    from app.speech import engine_updates, pins
    from app.workflows import asr

    root = env / "haas"
    built, smoked = _sherpa_fakes(monkeypatch, root, cand_cer=0.0)
    # 聞き取りの結果が同じになる版（python のパスで分けない）にして合格させる
    async def same(engine, wav, cwd, python=None):
        return "こんにちは"
    monkeypatch.setattr(asr, "listen", same)
    result = _run(engine_updates.apply_sherpa())
    assert result["status"] == "updated" and result["after"] == "9.0.0"
    assert built[0][0] == "venv-9.0.0" and "--" not in "".join(built[0][1]) and built[0][2]["sherpa-onnx"] == ["a" * 64]
    assert asr.HAAS_VENV == "venv-9.0.0" and "sherpa-onnx==9.0.0" in asr.HAAS_PACKAGES
    assert pins.load()["asr-sherpa"]["previous"]["data"]["venv"] == "venv"
    assert evaluate.last("asr-sherpa")["ok"] is True and smoked == ["venv-9.0.0"]
    assert (root / "venv").is_dir()                                   # 前の版は残る
    _run(engine_updates.rollback_sherpa())
    assert asr.HAAS_VENV == "venv" and "asr-sherpa" not in pins.load()


def test_sherpa_update_rejected_by_evaluation_leaves_nothing(env, monkeypatch):
    from app.speech import engine_updates, pins
    from app.workflows import asr

    root = env / "haas"
    _sherpa_fakes(monkeypatch, root, cand_cer=1.0)        # 新しい venv では別の文が聞こえる
    with pytest.raises(evaluate.Rejected, match="評価に落ちたので入れていません"):
        _run(engine_updates.apply_sherpa())
    assert asr.HAAS_VENV == "venv" and pins.load() == {}
    assert not (root / "venv-9.0.0").exists() and not asr.sherpa_marker("venv-9.0.0").exists()
    assert evaluate.rejected("asr-sherpa", "9.0.0")


def test_sherpa_update_reverts_when_smoke_after_switch_fails(env, monkeypatch):
    from app.speech import engine_updates, pins
    from app.workflows import asr

    root = env / "haas"
    _sherpa_fakes(monkeypatch, root, cand_cer=0.0, smoke_ok=False)

    async def same(engine, wav, cwd, python=None):
        return "こんにちは"
    monkeypatch.setattr(asr, "listen", same)
    with pytest.raises(RuntimeError, match="元の版へ戻しました"):
        _run(engine_updates.apply_sherpa())
    assert asr.HAAS_VENV == "venv" and pins.load() == {} and not (root / "venv-9.0.0").exists()


def _whisper_fakes(monkeypatch, tmp, *, good):
    from app.speech import engine_updates, updates
    from app.workflows import asr

    body = b"model-bytes"
    monkeypatch.setattr(asr, "MODEL_BYTES", len(body))
    monkeypatch.setattr(asr, "MODEL_SHA256", hashlib.sha256(body).hexdigest())
    monkeypatch.setitem(asr._RUNTIME_DEFAULTS, "model_bytes", len(body))
    monkeypatch.setitem(asr._RUNTIME_DEFAULTS, "model_sha256", hashlib.sha256(body).hexdigest())
    for version in ("v1.9.1",):
        binary = asr.binary_path(version)
        binary.parent.mkdir(parents=True, exist_ok=True)
        binary.write_text("")
        binary.chmod(0o755)
        (asr.runtime_root(version) / "install-revision").write_text(asr.INSTALL_REVISION + "\n")
        asr.model_path(version).parent.mkdir(parents=True, exist_ok=True)
        asr.model_path(version).write_bytes(body)
    monkeypatch.setattr(updates, "_github_tag", lambda repo: "v9.9.9")
    monkeypatch.setattr(engine_updates, "github_commit", lambda repo, tag: "c" * 40)
    seen = {}

    async def build(job, version, expect_commit=""):
        seen["commit"] = expect_commit
        binary = asr.binary_path(version)
        binary.parent.mkdir(parents=True, exist_ok=True)
        binary.write_text("")
        binary.chmod(0o755)
        (asr.runtime_root(version) / "install-revision").write_text(asr.INSTALL_REVISION + "\n")

    async def listen(binary, model, inputs, work):
        new = "9.9.9" in str(binary)
        return [evaluate.Sample(lang, text, heard=text if (good or not new) else "", cer=0.0 if (good or not new) else 1.0, seconds=1.0)
                for lang, text, _ in inputs]

    monkeypatch.setattr(asr, "build_whisper", build)
    monkeypatch.setattr(engine_updates, "_whisper_listen", listen)
    return seen


def test_whisper_update_builds_new_version_dir_and_switches_then_rolls_back(env, monkeypatch):
    from app.speech import engine_updates, pins
    from app.workflows import asr

    seen = _whisper_fakes(monkeypatch, env, good=True)
    result = _run(engine_updates.apply_whisper())
    assert result == {"status": "updated", "before": "v1.9.1", "after": "v9.9.9"}
    assert seen["commit"] == "c" * 40                                   # タグの指すコミットと照合させている
    assert asr.WHISPER_VERSION == "v9.9.9" and asr.whisper_ready()
    assert asr.model_path("v9.9.9").stat().st_ino == asr.model_path("v1.9.1").stat().st_ino or asr.model_path("v9.9.9").is_file()
    assert asr.runtime_root("v1.9.1").is_dir()                           # 前の版は残る
    _run(engine_updates.rollback_whisper())
    assert asr.WHISPER_VERSION == "v1.9.1" and "asr-whisper" not in pins.load()


def test_whisper_update_rejected_removes_new_version_dir(env, monkeypatch):
    from app.speech import engine_updates, pins
    from app.workflows import asr

    _whisper_fakes(monkeypatch, env, good=False)
    with pytest.raises(evaluate.Rejected):
        _run(engine_updates.apply_whisper())
    assert asr.WHISPER_VERSION == "v1.9.1" and pins.load() == {}
    assert not (env / "runtimes/whisper.cpp/v9.9.9").exists()


def _cpu_fakes(monkeypatch, tmp, *, good, speak_ok=True):
    from app.speech import engine_updates, irodori_native, supertonic

    r = irodori_native.root()
    r.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(irodori_native, "_compatible", lambda: True)
    monkeypatch.setattr(irodori_native, "BINARY_SIZE", 3)
    monkeypatch.setattr(irodori_native, "MODEL_SIZE", 4)
    monkeypatch.setitem(irodori_native._DEFAULTS, "BINARY_SIZE", 3)
    monkeypatch.setitem(irodori_native._DEFAULTS, "MODEL_SIZE", 4)
    (r / "irodori-cpu").write_bytes(b"old")
    (r / irodori_native.MODEL).write_bytes(b"mdl!")
    irodori_native._marker().touch()
    assert irodori_native.ready()
    package = irodori_native.package_name("9.0.0")
    tar = f"{package}.tar.gz"
    plan = {"tag": "v9.0.0", "version": "9.0.0", "package": package, "names": (tar, "SHA256SUMS", "SHA256SUMS.sig"),
            "assets": {tar: (10, "1" * 64), "SHA256SUMS": (5, "2" * 64), "SHA256SUMS.sig": (6, "3" * 64)},
            "newer": True, "model": {"changed": [], "missing": [], "bytes": 0, "latest": "d" * 40, "entries": {}},
            "model_changed": False, "bytes": 21}
    monkeypatch.setattr(engine_updates, "irodori_cpu_plan", lambda: plan)

    class Client:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

    monkeypatch.setattr(engine_updates.egress, "pinned_client", lambda *a, **k: Client())
    downloaded = []

    async def download(client, url, dest, size, digest, root, cb):
        downloaded.append(url)
        dest.write_bytes(b"x" * size)

    async def verify(stage, sums):
        return None

    def extract(archive, dest, package="", size=None, digest=None):
        dest.write_bytes(b"newbin")
        return "4" * 64

    (r / "x").write_text("")
    monkeypatch.setattr(supertonic, "_download", download)
    monkeypatch.setattr(irodori_native, "verify_signature", verify)
    monkeypatch.setattr(irodori_native, "signed_hashes", lambda sums: {tar: "1" * 64})
    monkeypatch.setattr(irodori_native, "_extract", extract)
    (r / "SHA256SUMS").write_text("")
    monkeypatch.setattr(Path, "read_bytes", Path.read_bytes)

    async def samples(exe, model, work, voice):
        new = "9.0.0" in exe.name
        return [_s(cer=1.0 if (new and not good) else 0.0, heard="" if (new and not good) else "あ")]

    async def speak(*a, **k):
        if not speak_ok:
            raise RuntimeError("worker died")
        return b""

    monkeypatch.setattr(engine_updates, "_irodori_cpu_samples", samples)
    monkeypatch.setattr(irodori_native, "_speak", speak)
    return downloaded


def test_irodori_cpu_update_verifies_signature_switches_and_rolls_back(env, monkeypatch):
    from app.speech import engine_updates, irodori_native, pins

    downloaded = _cpu_fakes(monkeypatch, env, good=True)
    result = _run(engine_updates.apply_irodori_cpu())
    assert result["status"] == "updated" and result["after"] == "v9.0.0"
    assert len(downloaded) == 3                                               # tar・SHA256SUMS・署名
    assert irodori_native.VERSION == "9.0.0" and irodori_native.binary().name == "irodori-cpu-9.0.0"
    assert irodori_native.BINARY_HASH == "4" * 64 and irodori_native.ready()
    assert (irodori_native.root() / "irodori-cpu").is_file()                   # 前の版は残る
    _run(engine_updates.rollback_irodori_cpu())
    assert irodori_native.VERSION == irodori_native._DEFAULTS["VERSION"] and irodori_native.binary().name == "irodori-cpu" and "tts-irodori-cpu" not in pins.load()


def test_irodori_cpu_update_rejected_or_failing_smoke_keeps_old(env, monkeypatch):
    from app.speech import engine_updates, irodori_native, pins

    _cpu_fakes(monkeypatch, env, good=False)
    with pytest.raises(evaluate.Rejected):
        _run(engine_updates.apply_irodori_cpu())
    assert irodori_native.VERSION == irodori_native._DEFAULTS["VERSION"] and pins.load() == {}
    assert not (irodori_native.root() / "irodori-cpu-9.0.0").exists()          # 評価に落ちた版のファイルは残さない
    _cpu_fakes(monkeypatch, env, good=True, speak_ok=False)
    with pytest.raises(RuntimeError, match="元の版へ戻しました"):
        _run(engine_updates.apply_irodori_cpu())
    assert irodori_native.VERSION == irodori_native._DEFAULTS["VERSION"] and pins.load() == {} and irodori_native.ready()


def test_irodori_cpu_voice_incompatibility_is_reported_as_reason(env, monkeypatch):
    from app.speech import engine_updates, irodori_native

    _cpu_fakes(monkeypatch, env, good=True)
    irodori_native.reference().write_bytes(b"GGUF")

    async def samples(exe, model, work, voice):
        if "9.0.0" in exe.name:
            raise RuntimeError("voice format")
        return [_s()]

    monkeypatch.setattr(engine_updates, "_irodori_cpu_samples", samples)
    with pytest.raises(evaluate.Rejected, match="見本音声"):
        _run(engine_updates.apply_irodori_cpu())


def _mf_fakes(monkeypatch, tmp, *, good):
    from app.speech import engine_updates, irodori, irodori_files, updates
    from app.workflows import asr

    r = irodori.root()
    old_files = {"model.safetensors": (3, hashlib.sha256(b"old").hexdigest())}
    monkeypatch.setattr(irodori_files, "FILES", {(irodori.MODEL, "a" * 40): old_files})
    monkeypatch.setattr(irodori_files, "_DEFAULT_FILES", {(irodori.MODEL, "a" * 40): dict(old_files)})
    monkeypatch.setattr(irodori_files, "REVISION", "a" * 40)
    monkeypatch.setattr(irodori_files, "_DEFAULT_REVISION", "a" * 40)
    monkeypatch.setattr(irodori, "FILES", irodori_files.FILES)
    (r / "model").mkdir(parents=True)
    (r / "model/model.safetensors").write_bytes(b"old")
    (r / "mf/irodori_tts").mkdir(parents=True)
    (r / "mf/irodori_tts/inference_runtime.py").write_text("")
    (r / "venv/bin").mkdir(parents=True)
    (r / "venv/bin/python").write_text("")
    (r / f"verified-{irodori.SOURCE}-{'a' * 40}").touch()
    assert irodori.ready()
    new = b"newer-weights"

    def diff(repo, revision, files):
        return {"repo": repo, "latest": "b" * 40, "changed": ["model.safetensors"], "missing": [], "bytes": len(new),
                "entries": {"model.safetensors": (len(new), hashlib.sha256(new).hexdigest(), True)}}

    async def download(url, target, size, sha, root, cb):
        target.write_bytes(new)
        cb(size)
        return hashlib.sha256(new).hexdigest()

    async def evaluate_synth(texts, *, cwd, hf, steps=4):
        is_new = cwd.name == ".update-next"
        return 5.0, [(b"w", 1.0) for _ in texts]

    async def measure(text, data, seconds, work, voice=False):
        return _s(text=text, cer=0.0)

    state = {"cands": 0}

    async def measure_cand(text, data, seconds, work, voice=False):
        return _s(text=text, cer=0.0 if good else 0.9, heard="あ" if good else "")

    # 新しいモデルの評価だけ悪くする: 呼び出しの 2 回目以降（候補）で measure_cand を使う
    calls = {"n": 0}

    async def meas(text, data, seconds, work, voice=False):
        calls["n"] += 1
        return await (measure(text, data, seconds, work) if calls["n"] <= len(evaluate.SENTENCES["ja"]) else measure_cand(text, data, seconds, work))

    async def generate(*a, **k):
        return b""

    async def stop():
        return None

    monkeypatch.setattr(updates, "hf_diff", diff)
    monkeypatch.setattr(engine_updates, "_u", lambda: updates)
    monkeypatch.setattr(asr, "_download", download)
    monkeypatch.setattr(irodori, "evaluate_synthesize", evaluate_synth)
    monkeypatch.setattr(engine_updates, "_measure_tts", meas)
    monkeypatch.setattr(irodori, "_generate", generate)
    monkeypatch.setattr(irodori, "_stop", stop)
    return r


def test_irodori_mf_update_swaps_model_dir_keeps_previous_and_rolls_back(env, monkeypatch):
    from app.speech import engine_updates, irodori, irodori_files, pins

    r = _mf_fakes(monkeypatch, env, good=True)
    result = _run(engine_updates.apply_irodori_mf())
    assert result["status"] == "updated" and result["after"] == "b" * 8
    assert (r / "model/model.safetensors").read_bytes() == b"newer-weights" and (r / "model-prev/model.safetensors").read_bytes() == b"old"
    assert irodori_files.REVISION == "b" * 40 and irodori.ready() and not (r / ".update-next").exists()
    _run(engine_updates.rollback_irodori_mf())
    assert (r / "model/model.safetensors").read_bytes() == b"old" and irodori_files.REVISION == "a" * 40
    assert "tts-irodori-mf" not in pins.load()


def test_irodori_mf_update_rejected_changes_nothing(env, monkeypatch):
    from app.speech import engine_updates, irodori_files, pins

    r = _mf_fakes(monkeypatch, env, good=False)
    with pytest.raises(evaluate.Rejected):
        _run(engine_updates.apply_irodori_mf())
    assert (r / "model/model.safetensors").read_bytes() == b"old" and irodori_files.REVISION == "a" * 40
    assert pins.load() == {} and not (r / ".update-next").exists() and not (r / "model-prev").exists()


def test_scheduled_run_skips_version_already_rejected_but_manual_retries(env, monkeypatch):
    from app.speech import updates

    evaluate.record("asr-sherpa", "9.0.0", evaluate.Verdict(False, ["悪化"]))
    row = {"available": True, "latest": "9.0.0", "bytes": 0, "current": "2.0.1", "note": "", "error": ""}
    monkeypatch.setattr(updates, "check_all", lambda: {"items": {"asr-sherpa": row}})
    called = []

    async def fake_apply(cid, job=None):
        called.append(cid)
        return {"status": "current", "before": "", "after": ""}

    async def no_report(*a, **k):
        return None

    monkeypatch.setattr(updates, "apply_component", fake_apply)
    monkeypatch.setattr(updates, "_report", no_report)
    _run(updates.run_all(trigger="schedule"))
    assert called == []
    _run(updates.run_all(trigger="manual"))
    assert called == ["asr-sherpa"]
