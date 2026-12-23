"""目的: ASR・TTS の更新（確認・更新・巻き戻し・自動更新）が、検証できたときだけ入れ替え、動かなければ元へ戻すこと。
評価: 上流（HF・GitHub・PyPI）は偽物の応答で置き換え、実際の取得・本番のモデルは使わない。新しい版の判定（LFS の oid・サイズ・タグ・PyPI の版）、
Supertonic 3（archived）は更新対象にしないこと、更新で新しい版が入り採用した版が保存されること、動作確認に失敗したら元のファイルと版へ戻ること、
巻き戻し、使われている間は自動更新を始めないことを確かめる。
対象: file:backend/app/speech/updates.py, file:backend/app/speech/pins.py, api:GET /api/v1/speech/updates, api:POST /api/v1/speech/updates/check, api:POST /api/v1/speech/updates/run-jobs
根拠: 2026-12-18 利用者「Models にある ASR と TTS の更新機能と自動更新機能を追加して」。自動で入れ替えるので、壊れた更新が音声入力を止めないことを守る。
"""
import asyncio
import hashlib
from datetime import datetime

import pytest

from tests.conftest import CSRF_HEADERS
from tests.machine import linux_only

OLD = "a" * 40
NEW = "b" * 40


@pytest.fixture()
def env(monkeypatch, tmp_path):
    from app.speech import settings, updates
    from app.workflows import asr

    for module in (asr, settings, updates, __import__("app.speech.pins", fromlist=["x"])):
        monkeypatch.setattr(module, "data_dir", lambda: tmp_path)
    root = tmp_path / "haas"
    (root / "model").mkdir(parents=True)
    monkeypatch.setattr(asr, "haas_root", lambda: root)
    body = {"encoder.quantized.onnx": b"old-encoder", "tokens.txt": b"old-tokens"}
    for name, data in body.items():
        (root / "model" / name).write_bytes(data)
    files = {name: (len(data), hashlib.sha256(data).hexdigest()) for name, data in body.items()}
    monkeypatch.setattr(asr, "HAAS_FILES", files)
    monkeypatch.setattr(asr, "HAAS_REPO", f"https://huggingface.co/o/haas/resolve/{OLD}")
    monkeypatch.setattr(asr, "_PIN_DEFAULTS", {**asr._PIN_DEFAULTS, "asr-haas": (dict(files), asr.HAAS_REPO)})
    monkeypatch.setattr(asr, "haas_ready", lambda: all(
        (root / "model" / n).is_file() and (root / "model" / n).stat().st_size == s for n, (s, _) in asr.HAAS_FILES.items()))
    monkeypatch.setattr(updates, "_HF_APPLY", {"asr-haas": updates._Hf(
        asr.haas_root, lambda: root / "model", lambda: asr.HAAS_FILES, lambda: asr.HAAS_REPO, asr.haas_ready, lambda: "haas")})
    new = b"new-encoder-bigger"
    new_sha = hashlib.sha256(new).hexdigest()

    def fake_json(url, hosts, limit=0):
        if url.endswith("/tree/" + NEW + "?recursive=true"):
            return [{"type": "file", "path": "encoder.quantized.onnx", "size": len(new), "lfs": {"oid": new_sha, "size": len(new)}},
                    {"type": "file", "path": "tokens.txt", "size": len(body["tokens.txt"])}]
        return {"sha": NEW}

    async def fake_download(url, target, size, sha, root_, on_chunk):
        data = new if target.name == "encoder.quantized.onnx" else body["tokens.txt"]
        target.write_bytes(data)
        on_chunk(len(data))
        return hashlib.sha256(data).hexdigest()

    monkeypatch.setattr(updates, "_get_json", fake_json)
    monkeypatch.setattr(asr, "_download", fake_download)
    return root, new


def _run(coro):
    return asyncio.run(coro)


def test_hf_diff_detects_only_changed_lfs_files(env):
    from app.speech import updates

    diff = updates.hf_diff("o/haas", OLD, updates.asr.HAAS_FILES)
    assert diff["latest"] == NEW and diff["changed"] == ["encoder.quantized.onnx"] and not diff["missing"]
    assert updates.hf_diff("o/haas", NEW, updates.asr.HAAS_FILES)["changed"] == []


def test_apply_installs_new_version_and_records_pin(env, monkeypatch):
    from app.speech import pins, updates
    from app.workflows import asr

    root, new = env

    async def ok(engine, cwd):
        return None

    monkeypatch.setattr(asr, "smoke_sherpa", ok)
    result = _run(updates.apply_component("asr-haas"))
    assert result["status"] == "updated"
    assert (root / "model" / "encoder.quantized.onnx").read_bytes() == new
    assert asr.HAAS_REPO.endswith(NEW) and pins.load()["asr-haas"]["revision"] == NEW
    assert (root / "model" / ".update-prev" / "encoder.quantized.onnx").read_bytes() == b"old-encoder"
    # 巻き戻し: 前のファイルと既定の版へ
    _run(updates.rollback_component("asr-haas"))
    assert (root / "model" / "encoder.quantized.onnx").read_bytes() == b"old-encoder"
    assert asr.HAAS_REPO.endswith(OLD) and "asr-haas" not in pins.load()


def test_apply_rolls_back_when_smoke_test_fails(env, monkeypatch):
    from app.speech import pins, updates
    from app.workflows import asr

    root, _ = env

    async def broken(engine, cwd):
        raise RuntimeError("model load failed")

    monkeypatch.setattr(asr, "smoke_sherpa", broken)
    with pytest.raises(RuntimeError, match="元の版へ戻しました"):
        _run(updates.apply_component("asr-haas"))
    assert (root / "model" / "encoder.quantized.onnx").read_bytes() == b"old-encoder"
    assert asr.HAAS_REPO.endswith(OLD) and pins.load() == {}
    assert not (root / "model" / ".update-stage").exists()


@linux_only("Mac では選べない音声のエンジン（Whisper・Supertonic・Irodori の GPU 版）を使う")
def test_supertonic_is_never_updated_and_check_only_components_have_no_apply(env):
    from app.speech import updates

    assert updates.BY_ID["tts-supertonic-3"].apply is False
    assert updates._check_supertonic()["available"] is False
    with pytest.raises(RuntimeError):
        _run(updates.apply_component("tts-supertonic-3"))
    assert {i for i, c in updates.BY_ID.items() if c.apply} == {i for i in updates.BY_ID if i != "tts-supertonic-3"}


def test_sherpa_and_github_checks_compare_versions(env, monkeypatch):
    from app.speech import updates

    monkeypatch.setattr(updates, "_pypi_version", lambda name: "2.1.0")
    monkeypatch.setattr(updates.engine_updates, "pypi_wheel_bytes", lambda package, version: 1000)
    assert updates._check_sherpa()["available"] is True
    monkeypatch.setattr(updates, "_pypi_version", lambda name: "2.0.1")
    assert updates._check_sherpa()["available"] is False
    monkeypatch.setattr(updates, "_github_tag", lambda repo: updates.asr.WHISPER_VERSION)
    monkeypatch.setattr(updates, "hf_diff", lambda *a, **k: {"changed": [], "bytes": 0})
    assert updates._check_whisper()["available"] is False
    monkeypatch.setattr(updates, "_github_tag", lambda repo: "v9.9.9")
    assert updates._check_whisper()["available"] is True


def test_check_failure_is_reported_not_raised(env, monkeypatch):
    from app.speech import updates

    def boom(*a, **k):
        raise RuntimeError("huggingface.co へ問い合わせできません")

    monkeypatch.setitem(updates._CHECKS, "asr-haas", boom)
    row = updates.check_one(updates.BY_ID["asr-haas"])
    assert row["available"] is False and "問い合わせできません" in row["error"]


def test_auto_update_waits_while_busy_and_starts_when_idle(env, monkeypatch):
    from app.maintenance import auto_update
    from app.speech import updates

    updates.save_settings({"enabled": True, "time": "00:00"})
    started = []
    monkeypatch.setattr(updates, "start_job", lambda *a, **k: started.append(k))
    monkeypatch.setattr(auto_update, "busy_reasons", lambda: ["LLM の推論中"])
    now = datetime(2026, 12, 19, 5, 0)
    assert _run(updates.tick(now)) is False and not started
    monkeypatch.setattr(auto_update, "busy_reasons", lambda: [])
    assert _run(updates.tick(now)) is True and started[0]["trigger"] == "schedule"
    assert _run(updates.tick(now)) is False     # 同じ日は 1 回だけ


def test_api_check_view_and_run(admin_client, env, monkeypatch):
    from app.speech import updates

    monkeypatch.setattr(updates.asr, "haas_ready", lambda: True)
    started = []
    monkeypatch.setattr(updates, "start_job", lambda *a, **k: type("J", (), {"id": "j1"})() if not started.append(1) else None)
    assert admin_client.post("/api/v1/speech/updates/run-jobs", json={"components": ["tts-supertonic-3"]},
                             headers=CSRF_HEADERS).status_code == 422
    assert admin_client.post("/api/v1/speech/updates/run-jobs", json={}, headers=CSRF_HEADERS).json() == {"job_id": "j1"}
    assert admin_client.get("/api/v1/speech/updates").status_code == 200
    assert "update" in admin_client.get("/api/v1/speech/engines").json()["engines"][0]


def test_mac_does_not_offer_updates_that_must_fail(monkeypatch):
    """目的: Mac で、評価に要るもの（ffmpeg・聞き比べの相手）や Mac 用の配布物が無い更新を「新しい版あり」にしないこと。
    根拠: 自動更新は「新しい版あり」を毎日試し、失敗のたびに通知する。
    対象: app/speech/updates.py の check_one
    評価: 足りないものを 1 つずつ満たすと理由が変わり、そろうと更新できる。Linux は足りなくても今までどおり。"""
    from app.platforms.linux import LinuxPlatform
    from app.platforms.macos import MacPlatform
    from app.speech import updates

    found = {"current": "2.0.0", "latest": "2.0.1", "available": True, "bytes": 0, "note": "元の文"}
    monkeypatch.setitem(updates._CHECKS, "asr-sherpa", lambda: dict(found))
    tools: set[str] = set()
    ready = {"haas": False, "irodori": False}
    monkeypatch.setattr(updates.shutil, "which", lambda name: name if name in tools else None)
    monkeypatch.setattr(updates.asr, "haas_ready", lambda: ready["haas"])
    monkeypatch.setattr(updates.irodori_native, "ready", lambda: ready["irodori"])
    component = updates.BY_ID["asr-sherpa"]

    monkeypatch.setattr(updates, "host", LinuxPlatform())
    assert updates.check_one(component) == {**found, "error": ""}

    monkeypatch.setattr(updates, "host", MacPlatform())
    def held() -> str:
        row = updates.check_one(component)
        assert row["error"] == ""
        return "" if row["available"] else row["note"]

    assert "Mac 用はまだありません" in held()
    found["bytes"] = 1000
    assert "brew install ffmpeg" in held()
    tools.add("ffmpeg")
    assert "Haas-ja" in held()
    ready["haas"] = True
    assert "irodori-cpu" in held()
    ready["irodori"] = True
    assert held() == ""


def test_wheel_size_is_for_this_host(monkeypatch):
    """目的: 更新の前に示す大きさと「Mac 用があるか」が、この OS の wheel で決まること。評価: Linux は x86-64、Mac は arm64 だけを見る。"""
    from app.platforms.linux import LinuxPlatform
    from app.platforms.macos import MacPlatform
    from app.speech import engine_updates, updates

    files = [{"filename": "p-1-cp312-cp312-manylinux2014_x86_64.whl", "size": 10}, {"filename": "p-1-cp312-cp312-win_amd64.whl", "size": 99},
             {"filename": "p-1-cp312-cp312-macosx_11_0_x86_64.whl", "size": 50}, {"filename": "p-1-cp312-cp312-macosx_11_0_arm64.whl", "size": 20}]
    monkeypatch.setattr(updates, "_get_json", lambda *_a: {"urls": files})
    monkeypatch.setattr(engine_updates, "host", LinuxPlatform())
    assert engine_updates.pypi_wheel_bytes("p", "1") == 10
    monkeypatch.setattr(engine_updates, "host", MacPlatform())
    assert engine_updates.pypi_wheel_bytes("p", "1") == 20
    files.pop()
    assert engine_updates.pypi_wheel_bytes("p", "1") == 0


def test_mac_does_not_swap_to_a_new_generation_it_cannot_compare(monkeypatch):
    """目的: Mac で聞き比べができない「新しい世代」（別のリポジトリ）を自動で入れず、印と理由だけを残すこと。
    根拠: 音を作れないと毎日モデルを取ってから失敗して通知する。英語は音が無いまま比べた件数 0 で合格し、入れ替わる。
    対象: app/speech/updates.py の check_one・run_all
    評価: Parakeet は道具がそろっても入れない。Haas-ja と言語判定は、足りない物がそろうと入れられる。Linux は今までどおり。"""
    from app.platforms.linux import LinuxPlatform
    from app.platforms.macos import MacPlatform
    from app.speech import updates

    row = {"repo": "o/next", "version": "v9", "owner": "o", "same_format": True, "reason": ""}
    found = {"current": "a", "latest": "a", "available": False, "bytes": 0, "note": "", "successor": {"newest": row, "auto": row, "others": []}}
    tools: set[str] = set()
    ready = {"haas": False, "irodori": False, "auto": False}
    monkeypatch.setattr(updates.shutil, "which", lambda name: name if name in tools else None)
    monkeypatch.setattr(updates.asr, "haas_ready", lambda: ready["haas"])
    monkeypatch.setattr(updates.asr, "auto_ready", lambda: ready["auto"])
    monkeypatch.setattr(updates.irodori_native, "ready", lambda: ready["irodori"])
    ids = ("asr-haas", "asr-parakeet", "asr-lid")
    for component_id in ids:
        monkeypatch.setitem(updates._CHECKS, component_id, lambda: dict(found))

    def held(component_id: str) -> str:
        result = updates.check_one(updates.BY_ID[component_id])["successor"]
        view = updates._successor_view(result)
        assert view["auto"] is bool(result["auto"]) and "v9" in view["text"] and "形式が違う" not in view["text"]
        return "" if view["auto"] else view["text"]

    monkeypatch.setattr(updates, "host", LinuxPlatform())
    for component_id in ids:
        assert updates.check_one(updates.BY_ID[component_id]) == {**found, "error": ""}

    monkeypatch.setattr(updates, "host", MacPlatform())
    assert "ffmpeg" in held("asr-haas") and "ffmpeg" in held("asr-lid") and "英語" in held("asr-parakeet")
    tools.add("ffmpeg")
    assert "Haas-ja" in held("asr-haas")
    ready["haas"] = True
    assert "irodori-cpu" in held("asr-haas")
    ready["irodori"] = True
    assert held("asr-haas") == "" and "Parakeet" in held("asr-lid")
    ready["auto"] = True
    assert held("asr-lid") == "" and "英語" in held("asr-parakeet")


def test_held_generation_is_not_downloaded_by_the_daily_run(env, monkeypatch):
    """目的: 理由で止めた新しい世代を、毎日の自動更新が取りに行かず、失敗の通知も出さないこと。評価: 入れ替えが呼ばれず、結果が空。"""
    from app.platforms.macos import MacPlatform
    from app.speech import updates

    row = {"repo": "o/next", "version": "v9", "owner": "o", "same_format": True, "reason": ""}
    monkeypatch.setattr(updates, "host", MacPlatform())
    monkeypatch.setattr(updates, "COMPONENTS", (updates.BY_ID["asr-haas"],))
    monkeypatch.setattr(updates.shutil, "which", lambda _name: None)
    monkeypatch.setitem(updates._CHECKS, "asr-haas", lambda: {
        "current": "a", "latest": "a", "available": False, "bytes": 0, "note": "", "successor": {"newest": row, "auto": row, "others": []}})

    async def forbidden(*_a, **_k):
        pytest.fail("止めた新しい世代を取りに行った")

    monkeypatch.setattr(updates, "apply_successor", forbidden)
    assert _run(updates.run_all(trigger="schedule"))["results"] == []
