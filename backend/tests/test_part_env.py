"""部品の導入と実行へ、本体の環境変数を全部は渡さない（features/part_env.py）。

目的: npm の後処理・pip の組み立て・配布元のスクリプトが、本体の環境に入った鍵や設定を読めないようにする。導入に要る物（PATH・中継・取得元・GPU）は渡す。
評価: 本物の子のプロセスが受け取った環境変数。
対象: file:backend/app/features/part_env.py file:backend/app/features/registry.py file:backend/app/features/search_kinds.py file:backend/app/models_mgmt/strata.py
根拠: 2026-12-28 の設計。導入の処理だけが、本体の環境変数を丸ごと受け取っていた。
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

from app.features import registry, search_kinds
from app.features.part_env import part_env

APP = Path(__file__).resolve().parents[1] / "app"
SECRETS = {"ANTHROPIC_API_KEY": "s1", "CONTROL_DECK_DB_URL": "s2", "HF_TOKEN": "s3", "GH_TOKEN": "s4", "MAYA_API_KEY": "s5", "NOTIFY_SOCKET": "s6",
           "npm_config__authToken": "s7", "SSH_AUTH_SOCK": "s8", "LLAMA_ARG_API_KEY": "s9", "LLAMA_ARG_HF_TOKEN": "s10"}
NEEDED = {"HTTPS_PROXY": "http://192.168.1.9:3128", "PIP_INDEX_URL": "https://pypi.example.com/simple", "PIP_EXTRA_INDEX_URL": "https://more.example.com/simple", "PIP_TRUSTED_HOST": "pypi.example.com",
          "UV_INDEX_URL": "https://uv.example.com/simple", "UV_DEFAULT_INDEX": "https://uv2.example.com/simple", "LLAMA_ARG_N_GPU_LAYERS": "99", "PYTORCH_CUDA_ALLOC_CONF": "expandable_segments:True",
          "ROCM_PATH": "/opt/rocm", "STRATA_ENGINE_BACKEND": "hip"}


@pytest.fixture
def dump(monkeypatch, tmp_path):
    """npm・pip・導入スクリプトの身代わり。受け取った環境変数を書き出す。"""
    for name, value in {**SECRETS, **NEEDED}.items():
        monkeypatch.setenv(name, value)
    seen = tmp_path / "seen"
    tool = tmp_path / "bin" / "npm"
    tool.parent.mkdir()
    tool.write_text(f"#!/bin/sh\n/usr/bin/env > '{seen}'\n")
    tool.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tool.parent}:/usr/bin:/bin")
    return tool, lambda: dict(line.split("=", 1) for line in seen.read_text().splitlines() if "=" in line)


def test_installers_do_not_receive_the_secrets_of_the_service(dump, monkeypatch, tmp_path):
    """目的: npm・pip・導入スクリプトのどれにも、鍵が渡らず、要る物は渡ること。評価: 子が書き出した環境変数。
    対象: registry._npm_install・_npm_global・_pip_install、search_kinds.script_install。根拠: 1 つでも丸ごと渡す道が残れば、守りにならない。"""
    tool, seen = dump
    monkeypatch.setattr(registry, "_feature_root", lambda _id: tmp_path / "root")
    monkeypatch.setattr(registry.host_support, "stale_venv", lambda _venv: False)
    pip = tmp_path / "root" / "venv" / "bin" / "pip"
    pip.parent.mkdir(parents=True)
    pip.symlink_to(tool)
    monkeypatch.setattr(search_kinds, "REPO_ROOT", tmp_path)
    monkeypatch.setenv("SEARXNG_PORT", "18888")
    ways = {"npm": lambda: registry._npm_install("x", "p"), "npm -g": lambda: registry._npm_global(["install", "-g", "p"]),
            "pip": lambda: registry._pip_install("x", "p"), "script": lambda: search_kinds.script_install({"script": "bin/npm"}, latest=False)}
    for name, run in ways.items():
        assert run().returncode == 0, name
        got = seen()
        assert not set(SECRETS) & set(got) and not set(SECRETS.values()) & set(got.values()), name
        assert {key: got.get(key) for key in NEEDED} == NEEDED and got["HOME"], name
    assert got["SEARXNG_PORT"] == "18888"                     # 本体の導入スクリプトには、置き場と番号も渡す


def test_the_extra_values_win(monkeypatch):
    """目的: 部品ごとに足す値が、本体の環境の値より優先されること。評価: 返る値。対象: part_env。根拠: エンジンの置き場を取り違えない。"""
    monkeypatch.setenv("LD_LIBRARY_PATH", "/old")
    assert part_env(LD_LIBRARY_PATH="/new")["LD_LIBRARY_PATH"] == "/new"


def test_no_part_takes_the_whole_environment():
    """目的: 新しい部品を足すときに、丸ごと渡す書き方が戻らないこと。評価: 部品の導入・声・モデルのコードに、丸ごと写す書き方が無い。
    対象: features・speech・models_mgmt。例外は、AONEXIS が選んだ OS の道具を呼ぶ 2 つ（gh と tailscale）。根拠: 1 か所に集めた意味が無くなる。"""
    whole = re.compile(r"\*\*os\.environ|os\.environ\.copy\(|dict\(os\.environ")
    found = {path.relative_to(APP).as_posix() for part in ("features", "speech", "models_mgmt") for path in (APP / part).rglob("*.py")
             if whole.search(path.read_text(encoding="utf-8"))}
    assert found == {"features/private_catalog.py", "models_mgmt/node_pair.py"}
