"""Supertonic 3（TTS）の保管庫・導入・合成と、機能追加の「音声エンジン」の扱いを守る。

根拠: 2026-11-19 利用者「Supertonic 3 を TTS として使いたい。開発中止・サポート終了で更新も消去もありうるので、
リポジトリを丸ごとアーカイブとして ControlDeck に保存し、機能追加から導入できるように。導入時は音声モデルも」。
- 保管庫は一度取ったものを取り直さない（上流が消えた・書き換えられた後に失わない）
- アンインストールで消すのは実行環境だけで、保管庫は残す
- 機能追加では「更新」が無く、導入＝利用可能（有効化・再読み込みを求めない）
実際の取得・合成は外部と重い計算なのでここでは模擬し、実機の確認は PR に記録する。"""
import asyncio
import json

import pytest

from tests.conftest import CSRF_HEADERS
from tests.machine import linux_only


@pytest.fixture()
def speech_data(monkeypatch, tmp_path):
    from app.speech import irodori, settings, supertonic
    monkeypatch.setattr(irodori, "data_dir", lambda: tmp_path)

    monkeypatch.setattr(supertonic, "data_dir", lambda: tmp_path)
    monkeypatch.setattr(settings, "data_dir", lambda: tmp_path)
    supertonic.last_error = ""
    supertonic.last_archive_error = ""
    return tmp_path


class _Job:
    def __init__(self):
        self.logs = []

    def set_progress(self, *args, **kwargs):
        pass

    def log(self, line):
        self.logs.append(line)


def _fill_model(supertonic, names=None):
    model = supertonic.model_dir()
    for name in names or supertonic.HF_FILES:
        target = model / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"\0" * supertonic.HF_FILES[name][0])


def test_archive_keeps_what_it_has_and_fetches_only_missing(speech_data, monkeypatch):
    from app.speech import supertonic

    _fill_model(supertonic, [n for n in supertonic.HF_FILES if n != "onnx/tts.json"])
    fetched = []

    async def fake_download(client, url, target, size, sha256, root, on_chunk):
        fetched.append(url)
        assert root in target.parents
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"\0" * size)

    async def fake_run(job, *args, cwd, timeout):
        if args[1] == "clone":
            (supertonic.Path(args[-1]) / "HEAD").parent.mkdir(parents=True)
            (supertonic.Path(args[-1]) / "HEAD").write_text("ref: refs/heads/main\n")
        elif "download" in args:
            for spec in supertonic.RUNTIME_PACKAGES[1:]:
                (speech_data / "archives" / "supertonic-3" / "pypi" / f"{spec.replace('==', '-')}-py3-none-any.whl").write_bytes(b"w")

    monkeypatch.setattr(supertonic, "_download", fake_download)
    monkeypatch.setattr(supertonic, "_run", fake_run)
    monkeypatch.setattr(supertonic.shutil, "which", lambda name: "/usr/bin/git")
    status = asyncio.run(supertonic.ensure_archive(_Job()))

    hf = [url for url in fetched if "huggingface.co" in url]
    assert hf == [f"https://huggingface.co/{supertonic.HF_REPO}/resolve/{supertonic.HF_REVISION}/onnx/tts.json"]
    assert status["complete"] and all(status["git"].values())
    manifest = json.loads((speech_data / "archives" / "supertonic-3" / "MANIFEST.json").read_text())
    assert manifest["huggingface"]["revision"] == supertonic.HF_REVISION
    assert any(item["path"].endswith("onnx/vocoder.onnx") for item in manifest["files"])

    # 2 回目は何も取りに行かない（上流が消えても困らない）
    fetched.clear()
    clones = []

    async def no_network(job, *args, cwd, timeout):
        clones.append(args)

    monkeypatch.setattr(supertonic, "_run", no_network)
    assert asyncio.run(supertonic.ensure_archive(_Job()))["complete"]
    assert fetched == [] and clones == []


def test_uninstall_removes_runtime_but_keeps_archive(speech_data):
    from app.speech import supertonic

    _fill_model(supertonic)
    python = supertonic.python_path()
    python.parent.mkdir(parents=True)
    python.write_text("")
    (supertonic.runtime_root() / "venv-ready").write_text(",".join(supertonic.RUNTIME_PACKAGES))
    assert supertonic.ready()
    supertonic.uninstall()
    assert not supertonic.ready() and supertonic.model_ready()


def test_feature_is_a_speech_engine_without_update_or_reload(admin_client, speech_data, monkeypatch):
    from app.features import host_support, registry
    from app.platforms.linux import LinuxPlatform
    from app.speech import supertonic

    monkeypatch.setattr(host_support, "host", LinuxPlatform())      # Mac では使わない（test_feature_host_support）

    item = registry.status("supertonic-3")
    assert item["kind"] == "speech-engine" and item["category"] == "speech" and not item["installed"]
    with pytest.raises(registry.FeatureError):
        registry.install("supertonic-3")   # ネットワークを使うので非同期ジョブだけ

    monkeypatch.setattr(supertonic, "ready", lambda: True)
    assert registry.status("supertonic-3")["enabled"] is True
    # 1 回の合成の失敗は導入の壊れとして出さない（2026-11-19 本番: 「修復が必要」と出て再導入を促した）
    monkeypatch.setattr(supertonic, "last_error", "ValueError: Found 1 unsupported character(s)")
    item = registry.status("supertonic-3")
    assert item["health"] == "healthy" and item["error"] == ""
    with pytest.raises(registry.FeatureError, match="更新はありません"):
        registry.update("supertonic-3")
    response = admin_client.post("/api/v1/features/supertonic-3/disable", headers=CSRF_HEADERS)
    assert response.status_code == 200 and response.json()["requires_reload"] is False


@linux_only("Mac では選べない音声のエンジン（Whisper・Supertonic・Irodori の GPU 版）を使う")
def test_tts_returns_wav_and_validates_input(admin_client, speech_data, monkeypatch):
    from app.speech import supertonic

    calls = []

    async def fake_synthesize(text, *, voice, lang, speed, steps):
        calls.append((text, voice, lang, speed, steps))
        return b"RIFF....WAVE"

    assert admin_client.post("/api/v1/speech/tts", json={"text": "こんにちは"}, headers=CSRF_HEADERS).status_code == 409
    monkeypatch.setattr(supertonic, "ready", lambda: True)
    monkeypatch.setattr(supertonic, "synthesize", fake_synthesize)
    response = admin_client.post("/api/v1/speech/tts", json={"text": "こんにちは", "voice": "M2"}, headers=CSRF_HEADERS)
    assert response.status_code == 200 and response.headers["content-type"] == "audio/wav"
    assert response.content.startswith(b"RIFF") and calls == [("こんにちは", "M2", "ja", 1.05, 8)]
    # 声・速さを省くと、Models の TTS で選んだ既定を使う（AI アシスタントの読み上げ）
    saved = admin_client.put("/api/v1/speech/engines", json={"tts_voice": "M4", "tts_speed": 1.3}, headers=CSRF_HEADERS)
    assert saved.status_code == 200 and saved.json()["selected"]["tts_voice"] == "M4"
    admin_client.post("/api/v1/speech/tts", json={"text": "やあ"}, headers=CSRF_HEADERS)
    assert calls[-1] == ("やあ", "M4", "ja", 1.3, 8)
    assert admin_client.put("/api/v1/speech/engines", json={"tts_speed": 9}, headers=CSRF_HEADERS).status_code == 422
    bad = admin_client.post("/api/v1/speech/tts", json={"text": "x", "voice": "../etc"}, headers=CSRF_HEADERS)
    assert bad.status_code == 422


@linux_only("Mac では選べない音声のエンジン（Whisper・Supertonic・Irodori の GPU 版）を使う")
def test_engine_list_has_both_asr_and_tts(admin_client, speech_data):
    body = admin_client.get("/api/v1/speech/engines").json()
    assert {engine["id"]: engine["kind"] for engine in body["engines"]} == {
        "haas": "asr", "haas-v15": "asr", "parakeet-en": "asr", "auto-ja-en": "asr", "whisper": "asr", "supertonic-3": "tts", "irodori-mf": "tts", "irodori-cpu": "tts"}
    assert {k: body["selected"][k] for k in ("asr", "tts", "tts_voice", "tts_speed")} == {
        "asr": "haas", "tts": "supertonic-3", "tts_voice": "F1", "tts_speed": 1.05}
    assert body["selected"]["input_filter"]["preset"] == "recommended" and body["selected"]["input_filter"]["vad"] is True


def test_synthesis_rejects_out_of_range_before_starting_a_process(speech_data):
    from app.speech import supertonic

    with pytest.raises(ValueError):
        asyncio.run(supertonic.synthesize("x" * (supertonic.MAX_TEXT_CHARS + 1)))
    with pytest.raises(ValueError):
        asyncio.run(supertonic.synthesize("こんにちは", speed=5.0))


def test_input_filter_presets_and_custom_values(admin_client, speech_data):
    """入力フィルター: 初めは推奨。プリセットを選ぶとその値に揃い、細かい値を変えるとカスタムになる。範囲外は受け取らない。
    古い設定ファイル（フィルターの項目が無い・足りない）でも既定で補う（2026-11-19 利用者「有効無効と詳細を変えられ、
    初めはプリセットで推奨の設定に」）。"""
    from app.speech import settings

    put = lambda body: admin_client.put("/api/v1/speech/engines", json=body, headers=CSRF_HEADERS)
    noisy = put({"input_filter": {"preset": "noisy"}}).json()["selected"]["input_filter"]
    assert noisy["vad_threshold"] == 0.6 and noisy["highpass"] is True and noisy["preset"] == "noisy"
    custom = put({"input_filter": {"min_speech_ms": 600}}).json()["selected"]["input_filter"]
    assert custom["preset"] == "custom" and custom["min_speech_ms"] == 600 and custom["vad_threshold"] == 0.6
    back = put({"input_filter": {"preset": "recommended"}}).json()["selected"]["input_filter"]
    assert back == {"enabled": True, "preset": "recommended", **settings.FILTER_PRESETS["recommended"]}
    assert put({"input_filter": {"vad_threshold": 5}}).status_code == 422
    assert put({"input_filter": {"unknown": 1}}).status_code == 422
    assert put({"whisper_language": "en", "tts_steps": 12, "tts_language": "en"}).status_code == 200
    (speech_data / "speech-engines.json").write_text(json.dumps({"asr": "parakeet-en", "input_filter": {"enabled": False}}))
    loaded = settings.load()
    assert loaded["asr"] == "parakeet-en" and loaded["input_filter"]["enabled"] is False
    assert loaded["input_filter"]["vad_threshold"] == 0.5


def test_speech_engines_can_be_uninstalled(admin_client, monkeypatch, tmp_path):
    """TTS / ASR のアンインストール（2026-11-20 利用者の依頼）。ASR はそのエンジンのモデルだけを消し、sherpa-onnx の venv
    （Haas・Parakeet・言語判定・入力フィルターで共用）は残す。Supertonic 3 は実行環境だけを消し、保管庫は残す。"""
    from app.speech import supertonic
    from app.workflows import asr
    from tests.conftest import CSRF_HEADERS

    monkeypatch.setattr(asr, "data_dir", lambda: tmp_path)
    model = asr.haas_root() / "model"
    model.mkdir(parents=True)
    (model / "x.onnx").write_bytes(b"x")
    venv = asr.haas_root() / "venv"
    venv.mkdir()
    r = admin_client.post("/api/v1/speech/engines/haas/uninstall", headers=CSRF_HEADERS)
    assert r.status_code == 200 and not model.exists() and venv.exists()
    lid = asr.lid_root()
    (lid / "m.onnx").write_bytes(b"x")
    admin_client.post("/api/v1/speech/engines/auto-ja-en/uninstall", headers=CSRF_HEADERS)
    assert not (lid / "m.onnx").exists() and venv.exists()   # 状態を見るとフォルダ自体は作り直される
    called = []
    monkeypatch.setattr(supertonic, "uninstall", lambda: called.append(True) or {})
    assert admin_client.post("/api/v1/speech/engines/supertonic-3/uninstall", headers=CSRF_HEADERS).status_code == 200
    assert called == [True]
    assert admin_client.post("/api/v1/speech/engines/nope/uninstall", headers=CSRF_HEADERS).status_code == 404


@linux_only("Mac では選べない音声のエンジン（Whisper・Supertonic・Irodori の GPU 版）を使う")
def test_meanflow_is_local_and_independent(admin_client, speech_data, monkeypatch):
    """GPU 生成中の会話向け。Supertonic の声・速さ・品質・リモート経路を流用しない。"""
    from app.speech import irodori
    from app.workflows.voice_style import voice_gender

    base = "/api/v1/speech/"
    put = lambda **kw: admin_client.put(base + "engines", headers=CSRF_HEADERS, json=kw)
    speak = lambda **kw: admin_client.post(base + "tts", headers=CSRF_HEADERS, json=kw)
    assert put(tts="irodori-mf", irodori_speed=1.25, irodori_style="明るく").status_code == 200
    assert voice_gender() is None
    assert speak(text="やあ").status_code == 409
    for change in [{"irodori_steps": 17}, {"irodori_speed": 0}, {"irodori_style": "x" * 121}]:
        assert put(**change).status_code == 422
    monkeypatch.setattr(irodori, "ready", lambda: True)

    async def generate(*args):
        assert args == ("こんにちは", 1.25, 4, "明るく", True)
        return b"RIFF-wave"

    monkeypatch.setattr(irodori, "_generate", generate)
    result = speak(text="こんにちは")
    assert result.headers["x-speech-engine"] == "irodori-mf" and result.content == b"RIFF-wave"
    assert speak(text="a" * 301).status_code == 422
    assert speak(text="x", voice="F1").status_code == 422
    selected = put(tts="supertonic-3").json()["selected"]
    assert selected["tts_speed"] == 1.05 and selected["tts_steps"] == 8
    assert selected["irodori_speed"] == 1.25


def test_meanflow_copies_cast_sample(admin_client, speech_data, monkeypatch):
    """確認済みの採用音声を独立保存。元の差し替えや解除で相手のファイルを変更しない。"""
    import wave
    from app.project_lab import cast_store, cast_presets
    from app.speech import irodori

    project = speech_data / "project"
    sample = project / ".controldeck/cast/adopted/test/voice-sample.wav"
    sample.parent.mkdir(parents=True)
    with wave.open(str(sample), "wb") as dest:
        dest.setparams((1, 2, 16000, 0, "NONE", ""))
        dest.writeframes(bytes(32000))
    monkeypatch.setattr(cast_store, "project_dir", lambda _: project)
    preset = {"version": 1, "sample": str(sample.relative_to(project))}
    monkeypatch.setattr(cast_presets, "load_preset", lambda *_: preset)
    url = "/api/v1/speech/irodori/reference"
    change = lambda **kw: admin_client.put(url, headers=CSRF_HEADERS, json={"project": "demo", "person": "test", **kw})
    assert change(version=1).status_code == 422
    assert change(version=2, rights_confirmed=True).status_code == 422
    assert change(version=1, rights_confirmed=True).status_code == 200
    original = sample.read_bytes()
    sample.write_bytes(b"invalid")
    assert change(version=1, rights_confirmed=True).status_code == 422
    preset["sample"] = "../escape.wav"
    assert change(version=1, rights_confirmed=True).status_code == 422
    assert irodori.reference().read_bytes() == original
    assert admin_client.delete(url, headers=CSRF_HEADERS).status_code == 200
    assert not irodori.reference().exists() and sample.read_bytes() == b"invalid"
    upload = lambda data, ok: admin_client.post(
        url, headers=CSRF_HEADERS, files={"audio": ("test.wav", data, "audio/wav")}, data={"rights_confirmed": ok})
    assert upload(original, False).status_code == 422
    assert upload(b"bad", True).status_code == 422
    assert upload(original, True).status_code == 200
    assert irodori.reference().read_bytes() == original

def test_meanflow_reinstall_invalidates_readiness_after_preflight(speech_data, monkeypatch):
    """目的: 再導入が途中で失敗しても以前の検証を使い続けない。評価: 事前拒否だけは有効な導入を保つ。
    対象: file:backend/app/speech/irodori.py
    """
    from app.jobs.service import Job
    from app.speech import irodori, supertonic

    root = irodori.root()
    marker = root / f"verified-{irodori.SOURCE}-{irodori.irodori_files.REVISION}"
    for path in (root / "venv/bin/python", root / "mf/irodori_tts/inference_runtime.py", marker):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
    monkeypatch.setattr(irodori, "_targets", lambda: iter(()))
    job = Job("test-reinstall", "speech.install", "Irodori")
    assert irodori.ready()

    def deny(_label):
        raise PermissionError("offline policy")
    monkeypatch.setattr(irodori, "ensure_external_allowed", deny)
    with pytest.raises(PermissionError, match="offline policy"):
        asyncio.run(irodori._prepare(job))
    assert irodori.ready()

    async def fail_runtime(*_args, **_kwargs):
        assert not marker.exists()
        raise RuntimeError("runtime setup failed")
    monkeypatch.setattr(irodori, "ensure_external_allowed", lambda _label: None)
    monkeypatch.setattr(supertonic, "_run", fail_runtime)
    with pytest.raises(RuntimeError, match="runtime setup failed"):
        asyncio.run(irodori._prepare(job))
    assert not irodori.ready()
