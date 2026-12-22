"""Mac の AI Assistant・ナレッジ・音声・スキルが、Linux の道具が無くても動くこと（Linux の動きは変えないこと）。

目的:
(1) SearXNG を入れていない機械で、Web の検索が 0 件にならないこと。入れてある機械では今までどおり失敗を出すこと
(2) この Mac の Splash だけがあるとき、外へ出さない決まりの処理（特許・ナレッジ・スキルの検査）が使えること
(3) ナレッジの保存先の守り（通信先のディスクに DB を置かない・動いている間に DB を移さない）が Mac でも効くこと
(4) ffmpeg が無くても、音声を認識の形へ変えられること
(5) 機械の種類・モデルが載るかの判断が Mac の作りに合うこと
根拠: 2026-12-23 の Mac の機能検証（利用者「結構な機能が動かない」）。どれも画面では使えるように見えて、失敗か空の結果になっていた。
対象: feature:chat, feature:knowledge, feature:models, file:backend/app/workflows/research_tools.py, file:backend/app/models_mgmt/ai_gateway.py,
  file:backend/app/addon_runtime/ai.py, file:backend/app/knowledge/storage.py, file:backend/app/knowledge/storage_cli.py,
  file:backend/app/companion/talk.py, file:backend/app/workflows/asr.py, file:backend/app/models_mgmt/model_fit.py, file:backend/app/skills/scan/llm.py
評価: OS の口（platforms）と通信を差し替えて、Mac の道と Linux の道の両方を見る。音の変換だけは Mac で本物を動かす。
"""
from __future__ import annotations

import asyncio
import io
import sys
import wave
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from app.platforms.base import HostPlatform, Memory
from app.platforms.linux import LinuxPlatform
from app.platforms.macos import MacPlatform

DUCK = '<div class="result"><a class="result__a" href="https://example.com/a">題</a><a class="result__snippet">要約</a></div>'


@pytest.fixture()
def web(monkeypatch):
    """SearXNG へはつながらず、DuckDuckGo は 1 件返す通信。registered で導入の有無を切り替える。"""
    from app.workflows import research_tools, searxng

    state = SimpleNamespace(registered=False, asked=[])

    async def get(url, *, params=None, accept="", headers=None):
        state.asked.append((url, dict(params or {})))
        if "duckduckgo" not in url:
            raise httpx.ConnectError("refused")
        return httpx.Response(200, text=DUCK, request=httpx.Request("GET", url))

    async def registered():
        return state.registered

    async def ensure_running(base):
        return None

    monkeypatch.setattr(research_tools, "_get", get)
    monkeypatch.setattr(searxng, "registered", registered)
    monkeypatch.setattr(searxng, "ensure_running", ensure_running)
    return state


def test_web_search_works_without_searxng(web):
    """目的: 既定の検索（SearXNG）のままでも結果が出ること。根拠: Mac では 0 件のまま回答していた。対象: engine_search。評価: 1 件返り、2 ページ目は同じ結果を繰り返さない。"""
    from app.workflows import research_tools

    assert [r["url"] for r in asyncio.run(research_tools.engine_search("searxng", "q", 5))] == ["https://example.com/a"]
    assert asyncio.run(research_tools.engine_search("searxng", "q", 5, pageno=2)) == []


@pytest.mark.parametrize("case", ["registered", "own-url", "images"])
def test_a_real_searxng_failure_is_still_reported(web, case):
    """目的: 入れてある SearXNG の故障・指定した接続先・画像の検索を、黙って別のエンジンに替えないこと。根拠: 本番の Linux は SearXNG を使い、故障は診断に出す。
    対象: engine_search。評価: どれも今までと同じ失敗になり、DuckDuckGo へ聞かない。"""
    from app.workflows import research_tools

    web.registered = case == "registered"
    kwargs = {"own-url": {"searxng_url": "http://127.0.0.1:9"}, "images": {"categories": "images"}}.get(case, {})
    with pytest.raises(research_tools.SearchEngineError):
        asyncio.run(research_tools.engine_search("searxng", "q", 5, **kwargs))
    assert not any("duckduckgo" in url for url, _ in web.asked)


def test_local_only_work_can_use_the_splash_of_this_mac(monkeypatch):
    """目的: 外へ出さない処理が Splash で動き、他の宛先・外のノードは断ること。根拠: 特許の AI・ナレッジの要約が Mac で全部 503 だった。
    対象: require_local_target。評価: 自分のゲートウェイ＋手元のノードのモデルだけ通る。"""
    from app.models_mgmt import ai_gateway, gateway, local_llm, nodes

    monkeypatch.setattr(ai_gateway, "_upstream", lambda: "")
    monkeypatch.setattr(local_llm, "list_instances", lambda *a, **k: [])
    monkeypatch.setattr(nodes, "hand_serves", lambda model: model == "mine")
    own = gateway.base_url()
    ai_gateway.require_local_target(ai_gateway.AITarget(base_url=own, model="mine", gateway_managed=False))
    for base, model in ((own, "outside"), ("http://127.0.0.1:1/v1", "mine"), ("https://example.com/v1", "mine")):
        with pytest.raises(ai_gateway.AITargetUnavailable):
            ai_gateway.require_local_target(ai_gateway.AITarget(base_url=base, model=model, gateway_managed=False))


def test_skill_reader_uses_a_loaded_splash(monkeypatch):
    """目的: スキルの検査（LLM の読み取り）が、載っている Splash を使うこと。根拠: Mac では「載るのを待っています」のまま終わらなかった。
    対象: pick_loaded_model。評価: 載っていれば名前、止まっていれば NoModelLoaded。"""
    from app.models_mgmt import local_llm, splash
    from app.skills.scan import llm

    monkeypatch.setattr(local_llm, "llm_instances", lambda *a, **k: [])
    monkeypatch.setattr(splash, "model", lambda: {"alias": "mine", "loaded": True})
    assert llm.pick_loaded_model() == "mine"
    for item in ({"alias": "mine", "loaded": False}, None):
        monkeypatch.setattr(splash, "model", lambda item=item: item)
        with pytest.raises(llm.NoModelLoaded):
            llm.pick_loaded_model()


def test_network_disks_are_recognised_on_a_mac(monkeypatch, tmp_path):
    """目的: SQLite を通信先のディスク（SMB など）に置かせない守りが Mac でも効くこと。根拠: /proc が無く、種別がいつも空だった。
    対象: storage.filesystem。評価: 一番深いマウントの種別を返し、名前の前が同じだけの別の場所と取り違えない。"""
    from app.knowledge import storage

    root = str(tmp_path.resolve())
    (tmp_path / "nas" / "deck").mkdir(parents=True)
    (tmp_path / "nas2").mkdir()
    mounts = [("/", "apfs", "/dev/disk3"), (f"{root}/nas", "smbfs", "//nas/share")]
    monkeypatch.setattr(storage, "host", SimpleNamespace(mounts=lambda: mounts))
    assert storage.filesystem(tmp_path / "nas" / "deck" / "new") == {"mount": f"{root}/nas", "fstype": "smbfs", "network": True, "source": "//nas/share"}
    assert storage.filesystem(tmp_path / "nas2")["network"] is False
    assert LinuxPlatform().mounts() is None and HostPlatform().mounts() is None       # Linux は今までどおり mountinfo を読む


def test_moving_the_database_is_refused_while_the_app_runs(monkeypatch):
    """目的: 動いている間に DB を移さない守りが Mac でも効くこと。根拠: systemctl が無く、いつも「止まっている」と見ていた。
    対象: storage_cli._service_active。評価: Mac は常駐の状態、常駐の口が無い OS は systemctl の答え。"""
    from app.knowledge import storage_cli

    for running in (True, False):
        monkeypatch.setattr(storage_cli, "host", SimpleNamespace(has_login_services=True, login_service=lambda name, r=running: {"running": r and name == "web"}))
        assert storage_cli._service_active() is running            # noqa: SLF001
    monkeypatch.setattr(storage_cli, "host", SimpleNamespace(has_login_services=False))
    asked = []
    monkeypatch.setattr(storage_cli.subprocess, "run", lambda argv, **k: asked.append(argv) or SimpleNamespace(stdout="active\n"))
    assert storage_cli._service_active() is True                   # noqa: SLF001
    assert asked == [["systemctl", "--user", "is-active", "control-deck-web.service"]]


def test_model_fit_counts_shared_memory_once(monkeypatch):
    """目的: GPU と RAM が同じメモリの Mac で、同じ量を 2 回数えて「載る」と言わないこと。根拠: Mac の目録は全部「不明」だった。
    対象: judge_by_size・gpu_memory_limit。評価: 32GB の Mac で 17GB は載る・40GB は載らない。Linux の判断は変わらない。"""
    from app.models_mgmt import model_fit

    gib = 1024 ** 3
    mac = MacPlatform()
    monkeypatch.setattr(MacPlatform, "memory", lambda self: Memory(32 * gib, 16 * gib))
    monkeypatch.setattr(MacPlatform, "apple_silicon", True)
    limit = mac.gpu_memory_limit() / gib
    assert 21 < limit < 22 and LinuxPlatform().gpu_memory_limit() is None
    monkeypatch.setattr(model_fit, "host", mac)
    assert model_fit.judge_by_size(17, 32, limit)["fit"] == "fits" and model_fit.judge_by_size(35, 32, limit)["fit"] == "no"
    monkeypatch.setattr(model_fit, "host", LinuxPlatform())
    assert model_fit.judge_by_size(35, 32, limit)["fit"] == "slow"          # GPU と RAM が別の機械


def test_this_machine_is_listed_with_its_own_kind():
    """目的: 機械の一覧で、この Mac が Linux と出ないこと。根拠: 種類が固定の文字だった。対象: node_kind。評価: Mac は mac、Linux は linux。"""
    from app.models_mgmt import nodes

    assert MacPlatform.node_kind == "mac" and LinuxPlatform.node_kind == "linux"
    assert {MacPlatform.node_kind, LinuxPlatform.node_kind} <= set(nodes.KINDS)


def test_linux_has_no_substitute_for_ffmpeg(monkeypatch):
    """目的: Linux では ffmpeg だけを使い、画面にも WAV で送らせないこと。根拠: 本番の命令は変えない。対象: wav_argv・asr.status。評価: Linux は None と False。"""
    from app.workflows import asr

    assert LinuxPlatform().wav_argv(Path("a"), Path("b"), 16000) is None
    monkeypatch.setattr(asr, "host", LinuxPlatform())
    monkeypatch.setattr(asr.shutil, "which", lambda name: None)
    assert asr.status()["wav_only"] is False
    monkeypatch.setattr(asr, "host", MacPlatform())
    assert asr.status()["wav_only"] is True


@pytest.mark.skipif(sys.platform != "darwin", reason="afconvert は Mac にしか無い")
def test_sound_is_converted_without_ffmpeg(monkeypatch):
    """目的: 読み上げの音を、時計が鳴らせる形へ変えられること。根拠: Mac では「ffmpeg がありません」で止まっていた。対象: talk._pcm_without_ffmpeg。
    評価: 1 秒の 48 kHz が、1 秒ぶんの 16 bit・1 ch になる。壊れた音は 502。"""
    from fastapi import HTTPException

    from app.companion import talk

    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as sound:
        sound.setnchannels(2)
        sound.setsampwidth(2)
        sound.setframerate(48000)
        sound.writeframes(b"\x00\x10" * 2 * 48000)
    assert abs(len(talk._pcm_without_ffmpeg(buffer.getvalue())) - talk.SPEECH_RATE * 2) < 200       # noqa: SLF001
    with pytest.raises(HTTPException):
        talk._pcm_without_ffmpeg(b"broken")                                                         # noqa: SLF001
