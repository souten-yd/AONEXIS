from __future__ import annotations

import contextlib
import functools
import json
import logging
import os
import shutil
import subprocess
import time
from collections.abc import Callable
from pathlib import Path
from typing import Literal, TypeVar

from app import parts
from app.config import data_dir
from app.features import host_support, playwright_browsers, private_catalog
from app.features.part_env import part_env

logger = logging.getLogger("control_deck.features")

FeatureAction = Literal["install", "update", "enable", "disable", "uninstall"]

# アドオン定義。npmはユーザー空間のprefix、pipは専用venvへ導入する（どちらもsudo不要）。
FEATURES: dict[str, dict] = {
    # OpenCode は v2（@opencode/cli、bin は opencode2）だけを扱う。v1（opencode-ai）と
    # v1 専用だった OMo は撤去した。
    #
    # 実行ファイルに opencode2 を選ぶのは、PATH 上の外部 v1 を「外部導入の v2」と
    # 誤検出しないため。v1 の bin は opencode だけで、opencode2 を持つのは v2 だけ。
    # Nexarch で使う AI の CLI。利用者の npm のグローバル（~/.local/npm-global など。端末でも使う実体）へ
    # npm install -g / uninstall -g する（ControlDeck の管理領域に別の写しを作らない）。2026-11-27 利用者
    # 「各 CLI の導入と削除と更新ができるように」。
    "claude-code": {
        "name": "Claude Code",
        "kind": "npm-global",
        "package": "@anthropic-ai/claude-code",
        "executable": "claude",
        "category": "cli",
        "route_gated": False,
        "summary": "Anthropic のコーディング CLI。Nexarch のコンソールで使う（ログインは CLI の中で）",
    },
    "codex-cli": {
        "name": "Codex CLI",
        "kind": "npm-global",
        "package": "@openai/codex",
        "executable": "codex",
        "category": "cli",
        "route_gated": False,
        "summary": "OpenAI のコーディング CLI。Nexarch のコンソールで使う（ログインは CLI の中で）",
    },
    "gemini-cli": {
        "name": "Gemini CLI",
        "kind": "npm-global",
        "package": "@google/gemini-cli",
        "executable": "gemini",
        "category": "cli",
        "route_gated": False,
        "summary": "Google のコーディング CLI。Nexarch のコンソールで使う（ログインは CLI の中で）",
    },
    "opencode-v2": {
        "name": "OpenCode v2",
        "kind": "npm",
        "package": "@opencode/cli",
        "executable": "opencode2",
        "category": "opencode",
        "route_gated": True,
        "summary": "OpenCode画面とAIチャットのcodeモードで使うコーディングエージェント",
    },
    # OpenCode v2 のプラグイン。ControlDeck の管理領域へ npm で入れ、セッションの設定から
    # file:// で読ませる（OpenCode が実行時に取りに行かない）。使う/使わないと、
    # レビュー・相談に使うモデルは OpenCode 画面の設定で選ぶ。
    # 導入は検証済みの版に固定し、更新で最新版へ上げる。
    "opencode-superpowers": {
        "name": "Superpowers（OpenCode v2 プラグイン）",
        "kind": "opencode-plugin",
        "package": "superpowers@git+https://github.com/obra/superpowers.git#v7.0.2",
        "latest_package": "superpowers@git+https://github.com/obra/superpowers.git",
        "module": "superpowers",
        "route_gated": False,
        "summary": "計画→テスト駆動→実装→レビューの進め方をスキルとして使う。使うかどうかは OpenCode の設定で選ぶ",
        "requires": "opencode-v2",
    },
    # OpenCode v2 に足す MCP サーバー。プラグインと同じく管理領域へ npm で版固定して入れる。
    # 主の会話には載せない（道具の説明だけで数万トークンを使うため）。
    # 版に合った公式文書を引く（精密調査）。問い合わせは外部（context7.com）へ出るので、
    # 導入しても OpenCode の設定で明示的にオンにするまで session には載せない。
    "context7-mcp": {
        "name": "Context7 MCP（ライブラリ文書）",
        "kind": "opencode-mcp",
        "package": "@upstash/context7-mcp@4.4.4",
        "latest_package": "@upstash/context7-mcp@latest",
        "module": "@upstash/context7-mcp",
        "route_gated": False,
        "summary": "使っているライブラリの版に合った公式文書を AI が引けるようにする。問い合わせは外部（context7.com）へ送られる",
        "requires": "opencode-v2",
    },
    # 構文で探す検索（レビューの影響範囲の洗い出し）。OpenCode の session の PATH に足す。
    "ast-grep": {
        "name": "ast-grep（構文検索・レビュー）",
        "kind": "npm",
        "package": "@ast-grep/cli@0.51.0",
        "latest_package": "@ast-grep/cli@latest",
        "executable": "ast-grep",
        "category": "opencode",
        "route_gated": False,
        "summary": "関数の呼び出し元や同じ形のコードを構文で探す。OpenCode の「レビュー」で影響範囲を洗い出すのに使う",
        "requires": "opencode-v2",
    },
    # 検索と収集（docs/PLAN-web-collector.md）。本体の venv を汚さず、機能の専用 venv に版を固定して入れる。
    # ControlDeck は取得済みの HTML を子プロセス（app/web_collector/worker.py）に渡して本文を取り出す。
    "web-extract": {
        # resiliparse 2.1.0（Apache-2.0）。wheel の sha256（cp312。入れ直すときの照合用）:
        #  manylinux_2_28 x86_64 5d558b5c5323c51f93e737ff3ea6645cc1f36a27eb6ea25fbf342c2ea21bb4a1
        #  macosx arm64          b15288fb752b79fee84bbd2fcbe1288d0a58bbacd28a5dec504d4350ea5d4956
        # 本体の requirements.txt には入れない: 依存の fastwarc が brotli を連れてきて、httpx が黙って br の解凍を始めるため
        "name": "Web 本文抽出（resiliparse）",
        "kind": "python-lib",
        "packages": ["resiliparse==2.1.0"],
        "latest_packages": ["resiliparse"],
        "module": "resiliparse",
        "distribution": "resiliparse",
        "category": "search",
        "route_gated": False,
        "summary": "Web ページの本文から、メニューや広告などの余分な行を減らして読む。Deep Research・Workflow・特許の調査で使う。未導入でも読めるが、余分な行が多く残る",
    },
    # ニュースの画像生成（docs/implementation-status.md 2026-11-23）。専用 venv（OpenVINO の CPU 実行だけ。torch・CUDA・ROCm は入れない）と、
    # 精度の段ごとのモデル（小 SDXS 約 1.7GB・中 LCM-Dreamshaper 約 1.0GB・大 SDXL-Lightning 約 4.2GB。data/models/news-imagegen）。
    # 導入ボタンは小まで取得し、中・大は「詳細と操作」の段ごとのボタンで足す・消す。
    "news-imagegen": {
        "name": "ニュースの画像生成（CPU）",
        "kind": "python-lib",
        "packages": ["openvino==2026.4.1", "tokenizers==0.23.3", "numpy==2.5.5", "pillow==13.0.0", "huggingface_hub==2.4.0"],
        "latest_packages": ["openvino", "tokenizers", "numpy", "pillow", "huggingface_hub"],
        "module": "openvino",
        "distribution": "openvino",
        "models": "news-imagegen",
        "route_gated": False,
        "summary": "画像の無いニュース記事に、見出しからイメージ画像を作る。CPU と RAM だけで動き、作り終えたらすぐ解放する（GPU は使わない）。精度は小・中・大から選べる（設定 → ニュース）。導入で小のモデル約 1.7GB も取得し、中（約 1.0GB）・大（約 4.2GB）は詳細から足す",
    },
    # ニュースの下ごしらえ（日本語の概要・画像の描写・話題の語）を CPU と RAM だけで行う小さな LLM（Gemma 4 E2B の Q4_0。約 2.84GB）。
    # 実行は本番の llama.cpp（GPU を使わない起動）。モデルの取得・状態・削除だけをここで持つ（app/news/cpu_llm.py）。
    "news-cpu-llm": {
        "name": "ニュースの下ごしらえ（CPU の LLM）",
        "kind": "cpu-llm",
        "route_gated": False,
        "requires": "llama-cpp",
        "repo": "ggml-org/gemma-4-E2B-it-GGUF",
        "summary": "ニュース記事の日本語の概要・画像の描写・話題の語を、CPU と RAM だけで作る小さな LLM（Gemma 4 E2B）。GPU は使わず、下ごしらえの間だけ起動して終わったら止める（約 4GB の RAM・1 件約 7 秒）。導入でモデル約 2.84GB を取得する。実行には llama.cpp ランタイムが要る",
    },
    "web-browser": {
        "name": "Web 収集のブラウザ（この PC の Chrome）",
        "kind": "system-browser",
        "category": "search",
        "route_gated": False,
        "summary": "JavaScript が要るページを、この PC の Google Chrome で開く（別のブラウザは入れない）。毎回まっさらの一時プロファイルで、いつものログイン・Cookie は使わない",
    },
    "searxng": {
        "name": "SearXNG（Web 検索エンジン）",
        "kind": "managed-script",
        "script": "scripts/setup-searxng.sh",
        "install_dir": "~/.local/share/searxng",
        "marker": "run.sh",
        "category": "search",
        "route_gated": False,
        "summary": "このPCで動くメタ検索エンジン。Deep Research・Workflow の Web 検索が使い、検索の時だけ起動する。起動・停止は Apps",
    },
    # SearXNG と同じ形で答える検索エンジン（1 つの実行ファイル。AGPL-3.0 の別の常駐として動かす）。設定と、どちらを使うかは app/features/rustxng.py。
    # 版は scripts/setup-rustxng.sh の SHA-256 と対で固定し、自動更新では取りに行かない（評価は docs/research-rustxng.md）
    "rustxng": {
        "name": "RustXNG（Web 検索エンジン）",
        "kind": "managed-script",
        "script": "scripts/setup-rustxng.sh",
        "install_dir": "~/.local/share/rustxng",
        "marker": "run.sh",
        "needs": "curl",
        "pinned": "1.4.1",
        "category": "search",
        "route_gated": False,
        "summary": "SearXNG の代わりに選べる軽い検索エンジン。はじめは公開 API だけで探すので、日本語の一般の Web 検索はほとんど見つからない。導入しただけでは切り替わらない",
    },
    # Playwright のブラウザ。2 つの版（E2E・本体の Python）が別々の置き場を使う（app/features/playwright_browsers.py）。
    # 外部から取得するので、導入は利用者のボタン操作のときだけ（自動更新にも入れない）。
    "playwright-browsers": {
        "name": "Playwright のブラウザ（画面の試験・Workflow）",
        "kind": "playwright-browsers",
        "category": "search",
        "route_gated": False,
        "summary": "画面の試験（./deck.sh e2e）と Workflow のブラウザ操作で使うブラウザ。版ごとに別の置き場（data/cache/ms-playwright・"
                   "ms-playwright-py）へ入れ、互いを消さない。全部で約 1GB（chromium・webkit など）",
    },
    # 箱（OpenCode の作業場・箱の Claude・Codex）の Python から import playwright できるようにする（app/features/playwright_browsers.py の末尾）。
    # 外部（PyPI・Playwright の配布元）から版・sha256 固定で取得するので、導入・更新は利用者のボタン操作のときだけ（自動更新にも入れない）。
    "box-playwright": {
        "name": playwright_browsers.BOX_FEATURE_NAME,
        "kind": "box-playwright",
        "category": "cli",
        "route_gated": False,
        "summary": "箱の中の python3 で `from playwright.sync_api import sync_playwright` を使えるようにする（ローカルの HTML の撮影など）。"
                   "版・sha256 固定の wheel とヘッドレスのブラウザを data/tools/box-playwright へ入れ、箱へ読み取り専用で渡す（取得は約 170MB・展開後は約 400MB）。"
                   "画面の機械検査（control_deck.ui_check）とは別で、E2E のブラウザには触れない",
    },
    # Android SDK（コマンドライン）。OpenCode の箱で Android アプリのビルド・adb・fastboot を使うための管理領域の道具。
    # 外部（Google の公式）から取得するので、導入は利用者のボタン操作（ライセンスへの同意つき）のときだけ（自動更新にも入れない）。
    "android-sdk": {
        "name": "Android SDK（コマンドライン）",
        "kind": "android-sdk",
        "category": "cli",
        "route_gated": False,
        "summary": "Android の開発用（adb・fastboot・sdkmanager・build-tools）。data/tools/android-sdk へ入れ、OpenCode の箱へ読み取り専用で渡す。"
                   "Java（JDK 17 以上）が必要。取得は Google の公式（約 0.5GB）で、ライセンスへの同意が要る",
    },
    # Lean 4（形式検証）。Nexarch の検証の段（lean_check・prove の役割）が、合否を Lean の照合器に決めさせるための実行環境。
    # 外部（Lean 公式の GitHub Release）から取得するので、導入は利用者のボタン操作のときだけ（自動更新にも入れない）。
    "lean-toolchain": {
        "name": "Lean 4（形式検証）",
        "kind": "lean-toolchain",
        "category": "cli",
        "route_gated": False,
        "summary": "Nexarch の検証の段（lean_check・prove の役割）で、仕様の証明を Lean の照合器に確かめさせる。版・sha256 を固定した公式の toolchain を "
                   "data/tools/lean へ入れる（取得は約 0.6GB・展開後は約 3.2GB。Mathlib は入れない）。実行は箱（podman・ネットワークなし）の中",
    },
    "pyinstaller": {
        "name": "アプリビルド環境（単一バイナリ）",
        "kind": "pip",
        "package": "pyinstaller",
        "executable": "pyinstaller",
        # 使うのはApp Studioの書き出し時だけなので、導入すればそのまま使える。
        "route_gated": False,
        "summary": "App Studioで、配布先にPython不要の単一バイナリを作れるようにする",
    },
    # GPU推論ランタイム。実体の取得・展開は models_mgmt 側が持ち、ここからは
    # 初期セットアップ（導入）と最新リリースへの更新だけを扱う。
    "llama-cpp": {
        "name": "llama.cpp ランタイム（Vulkan / ROCm 10 / Metal）",
        "kind": "gpu-runtime",
        "executable": "llama-server",
        "route_gated": False,
        "repo": "souten-yd/llama-builder",
        "summary": "GGUFモデルを動かすローカルLLMランタイム。ROCmビルドはROCm 10系へ統一",
    },
    "maya-s": {
        "name": "Project Maya（R9700）",
        "kind": "gpu-runtime",
        "executable": "maya.sh",
        "route_gated": False,
        "repo": "mw00/project-maya",
        "summary": "Maya-S（約96.5GB）専用の独立推論エンジン。導入時はコードのみ。モデルは別途明示して取得",
    },
    "radiance": {
        "name": "Radiance（AMD GPU 推論サーバー / R9700）",
        "kind": "gpu-runtime",
        "executable": "radiance",
        "route_gated": False,
        "repo": "StillDeadcode/radiance",
        "summary": "Qwen3.8-27B などを .rad 形式で速く動かす推論サーバー。導入時に ROCm でビルド。モデルは別途用意",
    },
    "sly-radiance": {
        "name": "Sly-Radiance（vLLM 改造版 / R9700）",
        "kind": "gpu-runtime",
        "executable": "sly-radiance",
        "route_gated": False,
        "repo": "SlyBase/vllm-sly-radiance",
        # Radiance の派生。設定画面では独立したカードにせず、Radiance のカードの中の切り替えで出す（2026-11-27 利用者）。
        "parent": "radiance",
        "summary": "R9700 1 枚向けに速くした vLLM（Qwen3.8-27B MXFP4・先読み DFlash2・8 本同時）。公式イメージを podman で動かす。モデルは別途用意",
    },
    "mlx": {
        "name": "MLX（ローカルLLM / Apple シリコン）",
        "kind": "gpu-runtime",
        "executable": "mlx",
        "route_gated": False,
        "repo": "Neywa-Labs/mlx-vlm",
        "host": "macos",             # ほかの OS では一覧に出さず、使わせない（host_support.listed）
        "summary": "Apple シリコンの Mac で MLX 形式のモデルを動かす（mlx-vlm）。専用の環境に入れ、モデルは Models の目録から取得",
    },
    "strata": {
        "name": "Strata（ローカルLLM Terminal）",
        "kind": "gpu-runtime",
        "executable": "strata",
        "route_gated": False,
        "repo": "Niko1221/Strata",
        "summary": "公式Strata Terminalを管理領域へ導入。モデル取得・起動は任意操作、既存ランタイムは変更しません",
    },
    # 音声エンジン。実体・保管庫は app.speech が持つ。使うエンジンの選択は Models の「TTS / ASR」。
    # 上流（Supertone）は 2026 に開発・サポートを終えたので、導入時にソース・重み・wheel を
    # data/archives/supertonic-3 へ丸ごと保管し、そこから入れる（2026-11-19 利用者の依頼）。
    "supertonic-3": {
        "name": "Supertonic 3（TTS・音声合成）",
        "kind": "speech-engine",
        "executable": "python",
        "route_gated": False,
        "repo": "supertone-oss-archive/supertonic",
        "summary": "31 言語の音声合成（CPU）。導入時に音声モデルも入れ、ソース一式を保管庫へ保存する。使うかは Models の TTS / ASR で選ぶ",
    },
}


from app.features import system_packages as _system_packages  # noqa: E402

FEATURES.update(_system_packages.FEATURES)


# 画面での分け方。導入・更新の仕組み（kind）ではなく、利用者から見た用途で分ける。
CATEGORIES = {
    "opencode": "OpenCode（開発）",
    "cli": "AI の CLI（Nexarch）",
    "runtime": "LLM ランタイム（GPU）",
    "addon": "アプリ（Add-on）",
    "speech": "音声（TTS / ASR）",
    "search": "検索と収集",
    "tools": "その他の道具",
}


def category(feature_id: str) -> str:
    spec = FEATURES[feature_id]
    if spec.get("category") in CATEGORIES:
        return str(spec["category"])
    kind = spec.get("kind")
    if kind in ("opencode-plugin", "opencode-mcp"):
        return "opencode"
    if kind == "gpu-runtime":
        return "runtime"
    if kind == "release-bundle":
        return "addon"
    if kind == "speech-engine":
        return "speech"
    return "tools"


def _release_catalog() -> dict[str, dict]:
    path = Path(__file__).with_name("trusted-catalog.json")
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError("trusted feature catalog is invalid") from exc
    if not isinstance(value, dict):
        raise RuntimeError("trusted feature catalog root must be an object")
    return {key: item for key, item in value.items() if isinstance(key, str) and isinstance(item, dict)}


FEATURES.update(_release_catalog())
# package.json を導入の印にする npm の種類（実行ファイルを PATH に持たない）。
NPM_MODULE_KINDS = ("opencode-plugin", "opencode-mcp")
NPM_PACKAGES = {key: value["package"] for key, value in FEATURES.items()
                if value["kind"] in ("npm", "npm-global", *NPM_MODULE_KINDS)}


def _npm_global_bin() -> Path | None:
    """npm のグローバルの bin（`npm prefix -g` の bin）。npm が無ければ None。"""
    npm = shutil.which("npm")
    if npm is None:
        return None
    try:
        result = subprocess.run([npm, "prefix", "-g"], capture_output=True, text=True, timeout=20, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return None
    prefix = result.stdout.strip() if result.returncode == 0 else ""
    return Path(prefix) / "bin" if prefix else None


def _npm_global(args: list[str]) -> subprocess.CompletedProcess[str]:
    npm = shutil.which("npm")
    if npm is None:
        raise FeatureError("npmが必要です")
    return subprocess.run([npm, *args, "--no-fund", "--no-audit"], capture_output=True, text=True,
                          timeout=900, check=False, env=part_env())
KNOWN_FEATURES = set(FEATURES)
_PUBLIC_FEATURES = frozenset(FEATURES)
_private_features: set[str] = set()


def sync_private(*, look: bool = True) -> None:
    """非公開の Add-on を一覧へ足す・外す。look=False なら導入済みだけ（gh も通信も使わない）。"""
    global KNOWN_FEATURES, _private_features
    specs = {**private_catalog.installed(), **(private_catalog.visible() if look else {})}
    specs = {key: spec for key, spec in specs.items() if key not in _PUBLIC_FEATURES}
    FEATURES.update(specs)
    if set(specs) != _private_features:
        KNOWN_FEATURES = (KNOWN_FEATURES - _private_features) | set(specs)
        _private_features = set(specs)
        invalidate_feature_cache()


class FeatureError(RuntimeError):
    pass


def _features_root() -> Path:
    root = (data_dir() / "features").resolve()
    root.mkdir(parents=True, exist_ok=True)
    return root


def _state_path() -> Path:
    return _features_root() / "state.json"


def _read_state() -> dict:
    try:
        raw = json.loads(_state_path().read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else {}
    except (FileNotFoundError, OSError, json.JSONDecodeError):
        return {}


def _write_state(state: dict) -> None:
    path = _state_path()
    before = _read_state()
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temp, path)
    invalidate_feature_cache()   # 変えた直後に古い一覧を返さない
    _tell_switch(before, state)


def _known(feature_id: str) -> str:
    if feature_id not in KNOWN_FEATURES:
        raise FeatureError(f"未知のfeatureです: {feature_id}")
    return feature_id


def _feature_root(feature_id: str) -> Path:
    root = (_features_root() / _known(feature_id)).resolve()
    if not root.is_relative_to(_features_root()):
        raise FeatureError("feature pathがdata directory外です")
    return root


def _managed_executable(feature_id: str) -> Path:
    spec = FEATURES[_known(feature_id)]
    if spec["kind"] == "npm-global":
        # 利用者の npm のグローバルの bin（端末でも使う実体）
        bindir = _npm_global_bin()
        return (bindir / spec["executable"]) if bindir else Path("/nonexistent") / spec["executable"]
    root = _feature_root(feature_id)
    if spec["kind"] == "cpu-llm":
        from app.news import cpu_llm

        return cpu_llm.model_path()
    if spec["kind"] == "gpu-runtime":
        # 実体は data/runtimes/ 配下。features root は使わない。
        from app.models_mgmt import llama, strata, maya_s

        if feature_id == "llama-cpp":
            return llama.server_path()
        if feature_id == "radiance":
            from app.models_mgmt import radiance

            return radiance.entrypoint()
        if feature_id == "sly-radiance":
            from app.models_mgmt import sly_radiance

            return sly_radiance.entrypoint()
        if feature_id == "mlx":
            from app.models_mgmt import mlx

            return mlx.entrypoint()
        if feature_id == "maya-s":
            return maya_s.entrypoint()
        return strata.binary_path()
    if spec["kind"] == "release-bundle":
        from app.features import release_bundle

        selected = release_bundle.current(feature_id)
        return root / "current" / selected[0].entrypoint if selected else root / "current" / "missing"
    if spec["kind"] == "pip":
        return root / "venv" / "bin" / spec["executable"]
    if spec["kind"] == "python-lib":
        return root / "venv" / "bin" / "python"
    if spec["kind"] == "managed-script":
        from app.features import search_kinds

        return search_kinds.script_marker(spec)
    if spec["kind"] == "system-browser":
        from app.web_collector import browser

        return Path(browser.system_chrome() or "/nonexistent/google-chrome")
    if spec["kind"] in NPM_MODULE_KINDS:
        # プラグインと MCP サーバーは PATH 上の実行ファイルを持たない。導入済みの印は package.json。
        return root / "node_modules" / spec["module"] / "package.json"
    return root / "node_modules" / ".bin" / spec["executable"]


def plugin_path(feature_id: str) -> Path | None:
    """導入済み OpenCode プラグインのディレクトリ。未導入なら None。"""
    spec = FEATURES.get(feature_id)
    if not spec or spec["kind"] != "opencode-plugin":
        return None
    marker = _managed_executable(feature_id)
    return marker.parent if marker.is_file() else None


def mcp_entry(feature_id: str) -> Path | None:
    """導入済み MCP サーバーの起動スクリプト（package.json の bin）。未導入なら None。"""
    spec = FEATURES.get(feature_id)
    if not spec or spec["kind"] != "opencode-mcp":
        return None
    marker = _managed_executable(feature_id)
    try:
        meta = json.loads(marker.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    binary = meta.get("bin")
    if isinstance(binary, dict):
        binary = next(iter(binary.values()), None)
    if not isinstance(binary, str) or not binary:
        return None
    entry = (marker.parent / binary).resolve()
    # 管理領域の外を指す bin は使わない。
    if not entry.is_file() or not entry.is_relative_to(marker.parent.resolve()):
        return None
    return entry


_LIB_VERSION_TTL_S = 30.0
_lib_version_cache: dict[tuple[str, str, str], tuple[float, str]] = {}


def forget_lib_version_cache() -> None:
    """導入・更新・削除のあとに呼ぶ（覚え書きを捨てる）。"""
    _lib_version_cache.clear()


def _forgets_lib_versions(func):
    """導入・更新・削除の前後で、ライブラリの版の覚え書きを捨てる。"""
    import functools

    @functools.wraps(func)
    def wrapper(*args, **kwargs):
        forget_lib_version_cache()
        try:
            return func(*args, **kwargs)
        finally:
            forget_lib_version_cache()

    return wrapper


def _python_lib_version(spec: dict, python: Path) -> str:
    """専用 venv の中のライブラリの版（import できなければ空）。

    subprocess で import するので重い。頻繁には変わらないため短い時間だけ覚える。
    """
    key = (str(python), str(spec["module"]), str(spec["distribution"]))
    now = time.monotonic()
    hit = _lib_version_cache.get(key)
    if hit is not None and now - hit[0] < _LIB_VERSION_TTL_S:
        return hit[1]
    code = (f"import {spec['module']}, importlib.metadata as m; print(m.version({spec['distribution']!r}))")
    try:
        result = subprocess.run([str(python), "-I", "-c", code], capture_output=True, text=True, timeout=30, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    version = result.stdout.strip()[:80] if result.returncode == 0 else ""
    _lib_version_cache[key] = (time.monotonic(), version)
    return version


def executable(feature_id: str) -> Path | None:
    spec = FEATURES[_known(feature_id)]
    if spec["kind"] == "cpu-llm":
        from app.news import cpu_llm

        return cpu_llm.model_path() if cpu_llm.model_ready() else None   # モデルのファイル（置いてあれば導入済み）
    if spec["kind"] in ("playwright-browsers", "system-packages", "box-playwright"):
        return None   # 実行ファイルを持たない（置き場・OS のパッケージを状態で見る）
    if spec["kind"] == "android-sdk":
        from app.features import android_sdk

        return android_sdk.adb_path() if android_sdk.installed() else None
    if spec["kind"] == "lean-toolchain":
        from app.features import lean_toolchain

        return lean_toolchain.lean_path() if lean_toolchain.installed() else None
    if spec["kind"] == "speech-engine":
        from app.speech import supertonic

        return supertonic.python_path() if supertonic.ready() else None
    if spec["kind"] == "gpu-runtime":
        # PATH 上の同名バイナリを拾わない。ControlDeck が導入した実体だけを扱う。
        managed = _managed_executable(feature_id)
        return managed.resolve() if managed.is_file() and os.access(managed, os.X_OK) else None
    if spec["kind"] == "release-bundle":
        managed = _managed_executable(feature_id)
        return managed.resolve() if managed.is_file() and os.access(managed, os.X_OK) else None
    if spec["kind"] == "npm-global":
        managed = _managed_executable(feature_id)
        if managed.is_file() and os.access(managed, os.X_OK):
            return managed.resolve()
        external = shutil.which(spec["executable"])
        return Path(external).resolve() if external else None
    if spec["kind"] in NPM_MODULE_KINDS:
        # 管理領域に入れたものだけを扱う（外部の同名パッケージは拾わない）。
        managed = _managed_executable(feature_id)
        return managed.resolve() if managed.is_file() else None
    if spec["kind"] in ("managed-script", "system-browser"):
        managed = _managed_executable(feature_id)
        return managed if managed.is_file() else None
    if spec["kind"] == "python-lib":
        # venv の python は symlink。resolve すると venv の外の python を指すので解決しない。
        managed = _managed_executable(feature_id)
        return managed if managed.is_file() and _python_lib_version(spec, managed) else None
    binary_name = spec["executable"]
    managed = _managed_executable(feature_id)
    if managed.is_file() and os.access(managed, os.X_OK):
        return managed.resolve()
    saved = str(_read_state().get(feature_id, {}).get("external_executable") or "")
    if saved:
        candidate = Path(saved).expanduser().resolve()
        if candidate.name == binary_name and candidate.is_file() and os.access(candidate, os.X_OK):
            return candidate
    external = shutil.which(binary_name)
    return Path(external).resolve() if external else None


def _gpu_runtime_status(feature_id: str, spec: dict) -> dict:
    """GPUランタイムはバイナリの --version ではなく、ランタイム側の状態を正とする。"""
    from app.features import gpu_runtime

    detail = gpu_runtime.status(feature_id)
    binary = executable(feature_id)
    return {
        "id": feature_id,
        "name": spec["name"],
        "summary": spec["summary"],
        "kind": spec["kind"],
        "category": category(feature_id),
        "route_gated": spec["route_gated"],
        "parent": str(spec.get("parent", "")),
        "requires": spec.get("requires", ""),
        "preview": bool(spec.get("preview", False)),
        "requires_installed": True,
        "repo": str(spec.get("repo", "")),
        "available": bool(detail["available"]),
        "installed": bool(detail["installed"]),
        "managed": bool(detail["managed"]),
        # route_gated ではないので、導入＝利用可能。有効化の一手間を求めない。
        "enabled": bool(detail["installed"] and detail["healthy"]),
        "requested_enabled": True,
        "version": detail["version"],
        "health": "healthy" if detail["healthy"] else ("error" if detail["installed"] else "not-installed"),
        "error": detail["error"],
        "executable": str(binary) if binary else "",
        "runtime": detail["detail"],
    }


def _speech_engine_status(feature_id: str, spec: dict) -> dict:
    """音声エンジンは app.speech の状態を正とする（導入＝利用可能。有効化の一手間を求めない）。"""
    from app.speech import supertonic

    detail = supertonic.status()
    archive = detail["archive"]
    # 導入の健全性は「入っているか・保管庫が揃っているか」で見る。1 回の合成の失敗（読めない文字など）は導入の壊れではない
    # ので出さない（2026-11-19 本番: ☀️ の読み上げ失敗で「修復が必要」と出て再導入を促していた）。合成の失敗は自己診断に出す
    error = archive["error"] if detail["installed"] else ""
    return {
        "id": feature_id,
        "name": spec["name"],
        "summary": spec["summary"],
        "kind": spec["kind"],
        "category": category(feature_id),
        "route_gated": False,
        "requires": "",
        "preview": False,
        "requires_installed": True,
        "repo": str(spec.get("repo", "")),
        "available": True,
        "installed": bool(detail["installed"]),
        # 上流が終わっているので「更新」は無い。管理導入ではあるが更新ボタンは出さない（画面側で kind を見る）
        "managed": bool(detail["installed"]),
        "enabled": bool(detail["installed"]),
        "requested_enabled": True,
        "version": "1.3.1" if detail["installed"] else "",
        "health": "healthy" if detail["installed"] and not error else (
            "error" if detail["installed"] else "not-installed"),
        "error": error if detail["installed"] else "",
        "executable": str(supertonic.python_path()) if detail["installed"] else "",
        "archive": archive,
    }


def _plain_status(feature_id: str, spec: dict, **fields) -> dict:
    """バイナリを持たない種類（Playwright のブラウザ・OS のパッケージ）の状態の共通の形。"""
    installed = bool(fields.pop("installed"))
    error = str(fields.pop("error", ""))
    return {
        "id": feature_id, "name": spec["name"], "summary": spec["summary"], "kind": spec["kind"],
        "category": category(feature_id), "route_gated": False, "requires": "", "preview": False,
        "requires_installed": True, "available": bool(fields.pop("available", True)), "installed": installed,
        "managed": bool(fields.pop("managed", False)), "enabled": installed, "requested_enabled": True,
        "version": "", "health": "healthy" if installed else "not-installed", "error": error, "executable": "",
        **fields,
    }


def _playwright_browsers_status(feature_id: str, spec: dict) -> dict:
    from app.features import playwright_browsers

    detail = playwright_browsers.overview()
    return _plain_status(
        feature_id, spec, installed=detail["complete"], available=detail["available"],
        # 更新ボタンの入口。比べられる版が 1 つでもあれば、足りない分を入れ直せる
        managed=detail["available"], components=detail["components"],
        error=("足りない: " + " / ".join(detail["missing"])) if detail["missing"] else "",
    )


def _box_playwright_status(feature_id: str, spec: dict) -> dict:
    detail = playwright_browsers.box_status()
    note = "" if detail["python_ok"] else "箱の python3 が cp312 ではないため、目録の wheel を使えません"
    # managed は「更新の入口」（版の差分があるときだけ更新ボタンを出す）。無効化は enabled で表す
    return {**_plain_status(
        feature_id, spec, installed=detail["installed"], available=detail["python_ok"], managed=bool(detail["diff"]),
        version=detail["version"], error=note if not detail["installed"] else "", box_playwright=detail),
        "enabled": detail["enabled"], "health": "healthy" if detail["enabled"] else ("not-installed" if not detail["installed"] else "disabled")}


def _android_sdk_status(feature_id: str, spec: dict) -> dict:
    from app.features import android_sdk

    detail = android_sdk.status()
    note = "" if detail["java"] else "Java（JDK 17 以上）が見つかりません。sudo apt install openjdk-21-jdk-headless"
    return _plain_status(
        feature_id, spec, installed=detail["installed"], available=detail["java"], managed=detail["installed"],
        version=detail["cmdline_tools"] if detail["installed"] else "", error=note if not detail["installed"] else "",
        executable=str(android_sdk.adb_path()) if detail["installed"] else "", android_sdk=detail,
    )


def _lean_toolchain_status(feature_id: str, spec: dict) -> dict:
    from app.features import lean_toolchain

    detail = lean_toolchain.status()
    note = "" if detail["zstd"] else "zstd が見つかりません（sudo apt install zstd）。展開に使います"
    return _plain_status(
        feature_id, spec, installed=detail["installed"], available=detail["zstd"], managed=False,
        version=detail["version"], error=note if not detail["installed"] else "",
        executable=str(lean_toolchain.lean_path()) if detail["installed"] else "", lean_toolchain=detail,
    )


def _system_packages_status(feature_id: str, spec: dict) -> dict:
    from app.features import system_packages

    missing = system_packages.missing_packages(feature_id)
    if host_support.is_mac():
        spec = {**spec, "summary": spec["summary"].replace("OS のパッケージ（sudo が要る）なので", "Homebrew で入れる道具なので")}
    return _plain_status(
        feature_id, spec, installed=not missing, missing_packages=missing,
        # 画面はこれをコピーさせる。ボタンで sudo は実行しない
        install_command=system_packages.install_command(feature_id),
    )


def _cpu_llm_status(feature_id: str, spec: dict) -> dict:
    from app.news import cpu_llm

    installed = cpu_llm.model_ready()
    runtime = cpu_llm.runtime_ready()
    return _plain_status(
        feature_id, spec, installed=installed, available=True, managed=False, requires=spec.get("requires", ""),
        requires_installed=runtime, version=cpu_llm.FILENAME if installed else "",
        error="" if runtime or not installed else "llama.cpp ランタイムが未導入のため、下ごしらえに使えません",
        executable=str(cpu_llm.model_path()) if installed else "", cpu_llm=cpu_llm.info(),
    )


def status(feature_id: str) -> dict:
    """機能の状態。この OS で導入・更新できないものには理由（host_note）を付ける（Linux では付かない）。"""
    value = _status(feature_id)
    if "outside" in value:
        return value      # 自前の常駐は、配る物が無い OS でも動く。入・切は登録のまま見せる
    if note := host_support.reason(feature_id):
        value["host_note"] = note
        value["available"] = value["installed"]
    if host_support.unsupported(feature_id):
        # Linux から写したデータに残っていても、修復や復旧を促さない
        value.update(available=False, enabled=False, requested_enabled=False, health="unsupported", error="")
    return value


def _require_host(feature_id: str) -> None:
    """この OS で導入・更新できないものは、取得を始める前に断る。"""
    if note := host_support.reason(feature_id):
        raise FeatureError(f"{FEATURES[feature_id]['name']}: {note}")


def _outside_addon(feature_id: str) -> str:
    """この画面の外で動かし、登録だけしてある Add-on の id。無ければ空。

    自前の常駐を拡張機能として登録した Add-on は、ここの置き場（current）を持たない。未導入と数えると
    「導入」が出て、押せば別の版が同じ口へ重なって入る。current があれば（壊れていても）ここで導入した物なので、
    再導入で直せるように外とは数えない。"""
    from app.addons import registry as addon_registry

    spec = FEATURES[feature_id]
    if spec["kind"] != "release-bundle" or (_features_root() / feature_id / "current").is_symlink():
        return ""
    addon_id = str(spec["addon_id"])
    return addon_id if addon_id in addon_registry.installed_ids() else ""


def _refuse_outside(feature_id: str) -> None:
    """外で動かしている物は、ここから導入・切り替え・削除しない（登録の版や権限を黙って書き換えない）。"""
    if _outside_addon(feature_id):
        raise FeatureError(f"{FEATURES[feature_id]['name']}はこの画面の外で動かしています。"
                           "切り替えと登録の解除は「機能と拡張」の「拡張機能」から行ってください")


def _outside_status(addon_id: str) -> tuple[str, bool, str, bool]:
    """外で動かしている Add-on の（版・動いているか・理由・有効か）。登録の記録と直近の観測だけを読む。"""
    from app.addons import registry as addon_registry

    try:
        found = addon_registry.status(addon_id, local=True)
    except addon_registry.AddonRegistryError as exc:
        return "", False, str(exc), False
    health = found.get("health") or {}
    # 起動の直後はまだ観測が無い。壊れているとは言わない
    broken = health.get("status") == "unavailable"
    error = str(health.get("message") or "サービスに接続できません") if broken else ""
    return str(found.get("version", "")), not broken, error, bool(found["enabled"])


def _status(feature_id: str) -> dict:
    spec = FEATURES[_known(feature_id)]
    if spec["kind"] == "cpu-llm":
        return _cpu_llm_status(feature_id, spec)
    if spec["kind"] == "gpu-runtime":
        return _gpu_runtime_status(feature_id, spec)
    if spec["kind"] == "speech-engine":
        return _speech_engine_status(feature_id, spec)
    if spec["kind"] == "playwright-browsers":
        return _playwright_browsers_status(feature_id, spec)
    if spec["kind"] == "box-playwright":
        return _box_playwright_status(feature_id, spec)
    if spec["kind"] == "system-packages":
        return _system_packages_status(feature_id, spec)
    if spec["kind"] == "android-sdk":
        return _android_sdk_status(feature_id, spec)
    if spec["kind"] == "lean-toolchain":
        return _lean_toolchain_status(feature_id, spec)
    state = _read_state().get(feature_id, {})
    binary = executable(feature_id)
    # この PC の Chrome は ControlDeck の管理ではない（更新・削除のボタンを出さない）
    managed = _managed_executable(feature_id).is_file() and spec["kind"] != "system-browser"
    version = ""
    healthy = False
    error = ""
    release_enabled: bool | None = None
    outside = _outside_addon(feature_id)
    if spec["kind"] == "release-bundle":
        from app.features import release_bundle
        from app.addons import registry as addon_registry

        selected = release_bundle.current(feature_id)
        service = None
        managed = selected is not None
        binary = _managed_executable(feature_id) if selected else None
        installed = selected is not None
        version = selected[0].version if selected else ""
        healthy, error = release_bundle.health(feature_id, selected[0]) if selected else (False, "")
        if selected:
            known = release_bundle.wanted(feature_id, spec)       # None = 登録の状態を読めない（無効とは言わない）
            release_enabled = bool(known)
            service = _service_view(release_bundle.resident(feature_id, spec), known, healthy, selected[1].name)
            if service and known is False and not healthy and not service["running"] and not service["autostart"]:
                error = ""      # 止まっては困る常駐は、無効にすると止める。止まっていて登録も無いときだけ、壊れているとは言わない
        elif outside:
            installed = True
            version, healthy, error, release_enabled = _outside_status(outside)
    elif spec["kind"] in NPM_MODULE_KINDS and binary is not None:
        try:
            meta = json.loads(binary.read_text(encoding="utf-8"))
            version = str(meta.get("version") or "")[:80]
            healthy = True
        except (OSError, json.JSONDecodeError):
            error = "プラグインの package.json を読めません"
    elif binary is not None and spec["kind"] == "managed-script":
        from app.features import search_kinds

        version = search_kinds.script_version(spec)
        healthy = True
    elif binary is not None and spec["kind"] == "system-browser":
        from app.web_collector import browser

        version = browser.chrome_version()
        healthy = bool(version)
        if not healthy:
            error = "Chrome の版を確かめられません"
    elif binary is not None and spec["kind"] == "python-lib":
        version = _python_lib_version(spec, binary)
        healthy = bool(version)
        if not healthy:
            error = f"{spec['module']} を読み込めません。再導入してください"
        elif spec.get("models"):
            from app.news import imagegen

            if not imagegen.models_ready():
                healthy = False
                error = "モデルが揃っていません。「導入」を押すと取得し直します"
    elif binary is not None:
        try:
            result = subprocess.run(
                [str(binary), "--version"], capture_output=True, text=True, timeout=10, check=False,
            )
            healthy = result.returncode == 0
            lines = (result.stdout or result.stderr).strip().splitlines()
            version = lines[0][:80] if healthy and lines else ""
            if not healthy:
                error = "version確認に失敗しました"
        except (OSError, subprocess.TimeoutExpired):
            error = "実行ファイルを起動できません"
    installed = binary is not None if spec["kind"] != "release-bundle" else installed
    toolchain = (
        True if spec["kind"] == "release-bundle"
        else shutil.which("npm") if spec["kind"] in ("npm", "npm-global", *NPM_MODULE_KINDS)
        else shutil.which(spec.get("needs", "git")) if spec["kind"] == "managed-script" else host_support.python()
    )
    # route_gatedでないアドオンは、導入＝利用可能（有効化の一手間と再読み込みを求めない）。
    enabled = (
        release_enabled is True and installed and healthy
        if spec["kind"] == "release-bundle"
        else (installed and healthy) if not spec["route_gated"]
        else bool(state.get("enabled")) and installed and healthy
    )
    return {
        "id": feature_id,
        "name": spec["name"],
        "summary": spec["summary"],
        "kind": spec["kind"],
        "category": category(feature_id),
        "route_gated": spec["route_gated"],
        "parent": str(spec.get("parent", "")),
        # 依存アドオン。未導入なら UI で導入順を案内する。
        "requires": spec.get("requires", ""),
        "preview": bool(spec.get("preview", False)),
        "requires_installed": (
            True if not spec.get("requires")
            else executable(spec["requires"]) is not None
        ),
        "available": toolchain is not None or installed,
        "installed": installed,
        "managed": managed,
        "enabled": enabled,
        "requested_enabled": release_enabled if release_enabled is not None else (
            bool(state.get("enabled")) or not spec["route_gated"]
        ),
        "version": version,
        "health": "healthy" if healthy else ("error" if installed else "not-installed"),
        "error": error,
        "executable": str(binary) if binary else "",
        "pinned": str(spec.get("pinned", "")),       # 固定している版。空なら固定していない
        **({"keep_running": True} if spec.get("keep_running") is True else {}),      # 止まっては困る常駐（自動の更新から外す）
        **({"service": service} if spec["kind"] == "release-bundle" and service else {}),   # 常駐の様子（強く動かす物だけ）
        # 無効化で常駐も止まる物は、「拡張機能」の面と Add-on の画面でも確かめの窓を出す。どの Add-on かを伝える
        **({"addon_id": str(spec.get("addon_id", ""))} if spec["kind"] == "release-bundle" and (service or spec.get("keep_running") is True) else {}),
        **({"outside": outside} if outside else {}),  # この画面の外で動かしている Add-on の id
        **({"model_tiers": _imagegen_tiers()} if spec.get("models") else {}),
        **({"rustxng": _rustxng_settings()} if feature_id == "rustxng" else {}),
    }


def _service_view(resident: dict | None, wanted: bool | None, healthy: bool, selected_version: str) -> dict | None:
    """止まっては困る常駐の様子を、画面に出す形にする。alert は、人が見て動く必要がある食い違い（無ければ空）。

    画面は alert ごとに、案内の文と押せるボタンを決める（frontend/src/features/addons/resident.ts）。"""
    if resident is None:
        return None
    if wanted is None:
        alert = "state_unreadable"          # 有効か無効かを読めない。止めも起こしもしていない
    elif not wanted:
        alert = "running_while_disabled" if resident["running"] or resident["autostart"] else ""
    elif resident["stale_version"]:
        alert = "version_mismatch"          # 更新の途中で本体が落ちた等。勝手には入れ替えない
    elif not resident["running"]:
        alert = "stopped"                   # 有効なのに止まっている（起動の登録も無い）
    elif not healthy:
        alert = "restarting"                # 登録はあり、応答が無い。強い形は諦めずに起こし直しを繰り返している
    elif resident["strong"] and not resident["autostart"]:
        alert = "not_registered"            # ログインの後は起きない
    else:
        alert = ""
    return {"running": resident["running"], "autostart": resident["autostart"], "alert": alert,
            "running_version": resident["stale_version"], "selected_version": selected_version,
            # 無効のまま導入・更新した版は、まだ動かして確かめていない（有効にするときに確かめる）
            "unverified": wanted is False and not resident["running"] and resident["unverified"],
            # 印があるのに弱い形で動いている（要対応ではない。強い形は、次に有効にし直したときに効く）
            "pending_strong": wanted is True and resident["pending_strong"]}


def _rustxng_settings() -> dict:
    from app.features import rustxng

    return rustxng.settings()


def _imagegen_tiers() -> list[dict]:
    from app.news import imagegen

    return imagegen.tiers_info()


# 一覧の結果を少しだけ覚えておく。
#
# status() は feature ごとに systemctl を起動して健全性を確かめる。7 件で
# subprocess が 10 回、実測 430ms かかっていた。/api/v1/meta がこれを呼び、
# 画面は meta を待ってから描き始めるので、開くたびに 0.4 秒何も出ない時間が
# できていた。携帯では往復のぶん更に伸びる。
#
# 状態が変わるのは導入・有効化・無効化・更新のときだけで、そのときは
# _write_state から捨てる。取りこぼしても数秒で消えるので、古い値が居座らない。
_LIST_CACHE_TTL_SECONDS = 5.0
_list_cache: tuple[float, list[dict]] | None = None


def invalidate_feature_cache() -> None:
    global _list_cache
    _list_cache = None


def _refreshes_list(change):
    """終わったら一覧の控えを捨てる。導入の間に画面が一覧を読むと、終わった直後も数秒「未導入」と出ていた。"""
    @functools.wraps(change)
    def run(*args, **kwargs):
        try:
            return change(*args, **kwargs)
        finally:
            invalidate_feature_cache()
    return run


def list_features() -> list[dict]:
    global _list_cache
    now = time.monotonic()
    if _list_cache is not None and now - _list_cache[0] < _LIST_CACHE_TTL_SECONDS:
        return [dict(item) for item in _list_cache[1]]
    values = [status(feature_id) for feature_id in sorted(KNOWN_FEATURES) if host_support.listed(feature_id)]
    _list_cache = (now, [dict(item) for item in values])
    return values


def is_enabled(feature_id: str) -> bool:
    try:
        return bool(status(feature_id)["enabled"])
    except FeatureError:
        return False


# OpenCode は v2 だけ。ルート・ノード・カタログの登録はこれで判断する。
OPENCODE_FEATURES = ("opencode-v2",)


def opencode_enabled() -> bool:
    return any(is_enabled(feature_id) for feature_id in OPENCODE_FEATURES)


_switched: list[tuple[str, Callable[[bool], None]]] = []


def follow_switch(feature_id: str, apply: Callable[[bool], None]) -> None:
    """いまの入・切で apply を 1 回呼び、画面で入・切を変えたときにも呼ぶ（起動し直さずに付け外しするため）。"""
    _switched.append((feature_id, apply))
    apply(is_enabled(feature_id))


def _tell_switch(before: dict, after: dict) -> None:
    for feature_id, apply in _switched:
        was, now = (bool((state.get(feature_id) or {}).get("enabled")) for state in (before, after))
        if was != now:
            apply(now)


def _npm_install(feature_id: str, package: str) -> subprocess.CompletedProcess[str]:
    root = _feature_root(feature_id)
    npm = shutil.which("npm")
    if npm is None:
        raise FeatureError("npmが必要です")
    root.mkdir(parents=True, exist_ok=True)
    # Playwright 系はブラウザ本体を取りに行かない。このPCの Chrome を使う。
    env = part_env(PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD="1")
    return subprocess.run(
        [npm, "install", "--prefix", str(root), "--no-fund", "--no-audit", package],
        capture_output=True, text=True, timeout=600, check=False, env=env,
    )


def _pip_install(feature_id: str, package: str | list[str]) -> subprocess.CompletedProcess[str]:
    """アドオン専用venvへ導入する。Control Deck本体のvenvは汚さない。"""
    root = _feature_root(feature_id)
    python = host_support.python()
    if python is None:
        raise FeatureError("python3が必要です")
    venv = root / "venv"
    stale = host_support.stale_venv(venv)
    if stale or not (venv / "bin" / "pip").is_file():
        root.mkdir(parents=True, exist_ok=True)
        created = subprocess.run(
            [python, "-m", "venv", *(["--clear"] if stale else []), str(venv)], capture_output=True, text=True, timeout=300, check=False,
            env=part_env(),
        )
        if created.returncode != 0:
            return created
    return subprocess.run(
        [str(venv / "bin" / "pip"), "install", "--upgrade", "--disable-pip-version-check",
         *([package] if isinstance(package, str) else package)],
        capture_output=True, text=True, timeout=900, check=False, env=part_env(),
    )


def _install_package(feature_id: str, *, latest: bool) -> subprocess.CompletedProcess[str]:
    spec = FEATURES[_known(feature_id)]
    if spec["kind"] == "python-lib":
        return _pip_install(feature_id, spec["latest_packages"] if latest else spec["packages"])
    if spec["kind"] == "system-browser":
        raise FeatureError("この PC の Chrome を使います（AONEXIS からは入れません。OS のパッケージで導入・更新してください）")
    if spec["kind"] == "managed-script":
        from app.features import search_kinds

        try:
            return search_kinds.script_install(spec, latest=latest)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise FeatureError(f"{spec['name']}の導入に失敗しました: {exc}") from exc
    package = spec["package"]
    if spec["kind"] == "npm-global":
        return _npm_global(["install", "-g", f"{package}@latest" if latest else package])
    if spec["kind"] == "pip":
        return _pip_install(feature_id, package)
    if spec["kind"] in NPM_MODULE_KINDS:
        # 版を固定した指定に @latest は付けられない。更新用の指定を別に持つ。
        return _npm_install(feature_id, spec["latest_package"] if latest else package)
    if latest and spec.get("latest_package"):
        return _npm_install(feature_id, spec["latest_package"])
    return _npm_install(feature_id, f"{package}@latest" if latest else package)


def _tail(result: subprocess.CompletedProcess[str]) -> str:
    """失敗の理由（出力の最後の行）。利用者が直せるように短く添える。"""
    lines = [line for line in (result.stderr or result.stdout or "").strip().splitlines() if line.strip()]
    return f"（{lines[-1][-200:]}）" if lines else ""


@_forgets_lib_versions
@_refreshes_list
def install(feature_id: str, *, accept_licenses: bool = False, platform: str | None = None,
            build_tools: str | None = None) -> dict:
    name = FEATURES[_known(feature_id)]["name"]
    _require_host(feature_id)
    _refuse_outside(feature_id)
    if FEATURES[feature_id]["kind"] == "android-sdk":
        from app.features import android_sdk

        try:
            android_sdk.install(accept_licenses=accept_licenses, platform=platform, build_tools=build_tools)
        except android_sdk.AndroidSdkError as exc:
            invalidate_feature_cache()
            raise FeatureError(str(exc)) from exc
        invalidate_feature_cache()
        return status(feature_id)
    if FEATURES[feature_id]["kind"] == "lean-toolchain":
        from app.features import lean_toolchain

        try:
            lean_toolchain.install()
        except lean_toolchain.LeanToolchainError as exc:
            invalidate_feature_cache()
            raise FeatureError(str(exc)) from exc
        invalidate_feature_cache()
        return status(feature_id)
    if FEATURES[feature_id]["kind"] in ("gpu-runtime", "speech-engine"):
        # 取得がネットワークI/Oのため、routerがasyncのまま gpu_runtime / speech を直接呼ぶ。
        raise FeatureError(f"{name}の導入は非同期ジョブから実行してください")
    if FEATURES[feature_id]["kind"] == "system-packages":
        from app.features import system_packages

        why = "" if host_support.is_mac() else " sudo が要るので"
        raise FeatureError(f"{name}は{why}ボタンでは入れられません。ターミナルで {system_packages.guide(feature_id)}")
    if FEATURES[feature_id]["kind"] == "playwright-browsers":
        return _install_playwright_browsers()
    if FEATURES[feature_id]["kind"] == "box-playwright":
        return _install_box_playwright()
    if FEATURES[feature_id]["kind"] == "cpu-llm":
        from app.news import cpu_llm

        try:
            cpu_llm.download_model()
        except cpu_llm.CpuLlmUnavailable as exc:
            raise FeatureError(f"{name}の導入に失敗しました: {exc}") from exc
        invalidate_feature_cache()
        return status(feature_id)
    required = FEATURES[feature_id].get("requires")
    if required and not status(required)["installed"]:
        raise FeatureError(f"先に{FEATURES[required]['name']}を導入してください")
    if FEATURES[feature_id]["kind"] == "release-bundle":
        from app.features import release_bundle

        spec = FEATURES[feature_id]       # 初めに読んだ目録の中身。途中で読み直した古い写しは使わない
        try:
            with private_catalog.remembering(feature_id, spec) if spec.get("private_repo") else contextlib.nullcontext():
                release_bundle.install(feature_id, spec)
        except release_bundle.ReleaseBundleError as exc:
            raise FeatureError(str(exc)) from exc
        finally:
            invalidate_feature_cache()
        return status(feature_id)
    result = _install_package(feature_id, latest=False)
    if result.returncode != 0 or not _managed_executable(feature_id).is_file():
        raise FeatureError(f"{name}の管理導入に失敗しました{_tail(result)}")
    if FEATURES[feature_id].get("models"):
        _download_models(feature_id)
    _autoconfigure(feature_id)
    return status(feature_id)


def _download_models(feature_id: str, tier: str = "small") -> None:
    """機能に付くモデル（精度の段ごと）を、専用 venv の python（台本の download）で取得する（Hugging Face の公式だけ。取得済みは飛ばす）。"""
    from app.news import imagegen, imagegen_worker

    name = FEATURES[feature_id]["name"]
    python = _managed_executable(feature_id)
    models = imagegen.models_dir()
    try:
        result = subprocess.run(
            [str(python), "-I", str(Path(imagegen_worker.__file__).resolve()), "download", str(models), tier],
            capture_output=True, text=True, timeout=3600, check=False,
            env={"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(data_dir()), "HF_HUB_DISABLE_TELEMETRY": "1"},
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise FeatureError(f"{name}のモデルを取得できませんでした: {exc}") from exc
    if result.returncode != 0 or not imagegen.models_ready(models, tier):
        raise FeatureError(f"{name}のモデルの取得に失敗しました{_tail(result)}")


@_forgets_lib_versions
def install_model_tier(feature_id: str, tier: str) -> dict:
    """精度の段（小・中・大）のモデルを足す。機能（専用 venv）が先に要る。"""
    from app.news import imagegen

    if not FEATURES.get(feature_id, {}).get("models"):
        raise FeatureError("この機能には段ごとのモデルがありません")
    if tier not in imagegen.TIERS:
        raise FeatureError(f"知らない段です: {tier}")
    if not _managed_executable(feature_id).is_file():
        raise FeatureError("先に機能「ニュースの画像生成（CPU）」を導入してください")
    _download_models(feature_id, tier)
    invalidate_feature_cache()
    return status(feature_id)


def remove_model_tier(feature_id: str, tier: str) -> dict:
    """精度の段のモデルを消す。小は機能の最低限なので、アンインストールでだけ消える。"""
    from app.news import imagegen

    if not FEATURES.get(feature_id, {}).get("models"):
        raise FeatureError("この機能には段ごとのモデルがありません")
    if tier not in imagegen.TIERS or tier == imagegen.TIER_DEFAULT:
        raise FeatureError("小のモデルは、機能のアンインストールでだけ消えます")
    imagegen.remove_models(tier)
    invalidate_feature_cache()
    return status(feature_id)


def _forget_capture_support() -> None:
    from app.skills import capture_support

    capture_support.forget()


def _install_box_playwright() -> dict:
    """箱の Python の Playwright を目録の版へそろえる（導入と更新で同じ）。外部（PyPI・Playwright の配布元）から取得する。"""
    try:
        playwright_browsers.box_install()
    except playwright_browsers.PlaywrightBrowsersError as exc:
        invalidate_feature_cache()
        raise FeatureError(str(exc)) from exc
    except OSError as exc:
        invalidate_feature_cache()
        raise FeatureError(f"箱の Python の Playwright の導入に失敗しました（{exc}）") from exc
    invalidate_feature_cache()
    _forget_capture_support()
    return status("box-playwright")


def _install_playwright_browsers() -> dict:
    """足りない分を、それぞれの版・それぞれの置き場へ入れる（導入と更新で同じ）。外部から取得する。"""
    from app.features import playwright_browsers

    if not playwright_browsers.overview()["available"]:
        raise FeatureError("入れる先の Playwright が見つかりません（画面の依存・本体の playwright のどちらも未導入）")
    try:
        playwright_browsers.install_missing()
    except playwright_browsers.PlaywrightBrowsersError as exc:
        invalidate_feature_cache()
        raise FeatureError(str(exc)) from exc
    invalidate_feature_cache()
    result = status("playwright-browsers")
    if not result["installed"]:
        raise FeatureError(f"導入しましたが、まだ足りないものがあります（{result['error']}）")
    return result


def _autoconfigure(feature_id: str) -> None:
    """導入直後に通信できる状態へ整える。

    接続先やAPIキーを手で入れさせない。失敗しても導入自体は成功扱いにする
    （後から設定画面で直せるため、ここで導入を巻き戻す方が不便）。
    """
    try:
        if feature_id == "opencode-v2":
            from app.integrations.opencode.provider import autoconfigure

            autoconfigure()
    except Exception:  # noqa: BLE001 - 自動設定の失敗で導入を失敗にしない
        logger.exception("%sの自動設定に失敗しました", feature_id)


@_forgets_lib_versions
@_refreshes_list
def update(feature_id: str) -> dict:
    """管理導入のランタイムを最新版へ更新する。外部PATH上の実体には触れない。"""
    name = FEATURES[_known(feature_id)]["name"]
    _require_host(feature_id)
    if FEATURES[feature_id]["kind"] == "gpu-runtime":
        raise FeatureError(f"{name}の更新は非同期ジョブから実行してください")
    if FEATURES[feature_id]["kind"] == "speech-engine":
        raise FeatureError(f"{name}は開発が終了しているため更新はありません（保管庫の版を使います）")
    if FEATURES[feature_id]["kind"] in ("cpu-llm", "lean-toolchain"):
        raise FeatureError(f"{name}は版を固定しています（更新はありません）")
    if FEATURES[feature_id]["kind"] == "android-sdk":
        from app.features import android_sdk

        previous = status(feature_id)["version"]
        try:
            android_sdk.update()
        except android_sdk.AndroidSdkError as exc:
            raise FeatureError(str(exc)) from exc
        invalidate_feature_cache()
        return {**status(feature_id), "previous_version": previous}
    if FEATURES[feature_id]["kind"] == "playwright-browsers":
        previous = status(feature_id)["version"]
        return {**_install_playwright_browsers(), "previous_version": previous}
    if FEATURES[feature_id]["kind"] == "box-playwright":
        previous = status(feature_id)["version"]
        return {**_install_box_playwright(), "previous_version": previous}
    if FEATURES[feature_id]["kind"] == "system-packages":
        command = "brew upgrade" if host_support.is_mac() else "sudo apt update && sudo apt upgrade"
        raise FeatureError(f"{name}は OS のパッケージです。ターミナルで {command} してください")
    if not _managed_executable(feature_id).is_file():
        raise FeatureError(f"AONEXISが導入した{name}のみ更新できます")
    previous = status(feature_id)["version"]
    if FEATURES[feature_id]["kind"] == "release-bundle":
        from app.features import release_bundle

        spec = FEATURES[feature_id]       # 初めに読んだ目録の中身。途中で読み直した古い写しは使わない
        try:
            with private_catalog.remembering(feature_id, spec) if spec.get("private_repo") else contextlib.nullcontext():
                result = release_bundle.install(feature_id, spec)
        except release_bundle.ReleaseBundleError as exc:
            raise FeatureError(str(exc)) from exc
        finally:
            invalidate_feature_cache()
        return {**status(feature_id), "previous_version": result["previous_version"] or previous}
    result = _install_package(feature_id, latest=True)
    if result.returncode != 0 or not _managed_executable(feature_id).is_file():
        raise FeatureError(f"{name}の更新に失敗しました{_tail(result)}")
    return {**status(feature_id), "previous_version": previous}


def _set_box_playwright(enabled: bool) -> dict:
    try:
        playwright_browsers.box_set_enabled(enabled)
    except playwright_browsers.PlaywrightBrowsersError as exc:
        raise FeatureError(str(exc)) from exc
    invalidate_feature_cache()
    _forget_capture_support()
    return status("box-playwright")


def enable(feature_id: str) -> dict:
    current = status(feature_id)
    if note := host_support.unsupported(feature_id):
        raise FeatureError(f"{FEATURES[feature_id]['name']}: {note}")
    _refuse_outside(feature_id)
    if FEATURES[feature_id]["kind"] == "box-playwright":
        return _set_box_playwright(True)
    if FEATURES[feature_id]["kind"] in ("gpu-runtime", "speech-engine", "cpu-llm", "android-sdk", "lean-toolchain"):
        # route_gated ではないので導入＝有効。切り替えるべき状態を持たない。
        return current
    if FEATURES[feature_id]["kind"] == "release-bundle" and current["installed"]:
        return _enable_bundle(feature_id)
    if not current["installed"] or current["health"] != "healthy":
        raise FeatureError(f"正常な{FEATURES[feature_id]['name']}を先に導入してください")
    state = _read_state()
    remembered = "" if current["managed"] else current["executable"]
    state[feature_id] = {
        **state.get(feature_id, {}), "enabled": True,
        "external_executable": remembered,
    }
    _write_state(state)
    # 外部PATHの実体を有効化した場合は install を通らないので、ここでも整える。
    _autoconfigure(feature_id)
    return status(feature_id)


def _enable_bundle(feature_id: str) -> dict:
    """導入済みの束を有効にする（修復も同じ道）。失敗したら、元が無効なら止めて、ログイン時の起動からも外す。"""
    from app.addons import registry as addon_registry
    from app.features import release_bundle

    spec = FEATURES[feature_id]
    with release_bundle.feature_lock(feature_id):
        before = release_bundle.wanted(feature_id, spec)
        if before is None:
            raise FeatureError("拡張機能の登録の状態を読めないため、有効にできません（登録の状態を直してからやり直してください）")
        try:
            release_bundle.ensure_running(feature_id, spec)
            invalidate_feature_cache()
            current = status(feature_id)
            if current["health"] != "healthy":
                raise FeatureError(f"正常な{spec['name']}を先に導入してください")
            state = _read_state()
            state[feature_id] = {**state.get(feature_id, {}), "enabled": True, "external_executable": ""}
            _write_state(state)
            # Repairing an already enabled service must preserve its capability grants.
            if not before:
                addon_registry.set_enabled(str(spec["addon_id"]), True, local=True)
            release_bundle.settle(feature_id, spec, must=True)      # 有効かを読めなくなっていたら、成功と返さない
        except (release_bundle.ReleaseBundleError, addon_registry.AddonRegistryError, FeatureError) as exc:
            if not before:      # 有効にできなかった物を、動いたまま・登録したままにしない
                try:
                    addon_registry.set_enabled(str(spec["addon_id"]), False, local=True)
                except addon_registry.AddonRegistryError:
                    pass
                left = release_bundle.settle_quietly(feature_id, spec, want=False)
                if left:
                    raise FeatureError(f"{exc}（止めることもできませんでした: {left}）") from exc
                # まだ確かめていない版が動かなかった: 確かめ済みの版が残っていれば、そこへ戻す（無効のまま。起動はしない）
                if back := release_bundle.fall_back(feature_id, spec):
                    raise FeatureError(f"新しい版 {back[0]} は動かなかったので、確かめ済みの版 {back[1]} に戻しました（無効のまま）。"
                                       f"もう一度有効にすると {back[1]} が動きます。（{exc}）") from exc
            raise exc if isinstance(exc, FeatureError) else FeatureError(str(exc)) from exc
        finally:
            invalidate_feature_cache()
    _autoconfigure(feature_id)
    return status(feature_id)


# 本体へ統合して不要になった機能。導入済みなら起動時に片付ける（サービス・Add-on の登録・実行ファイル）。
# 利用者のデータ（data_dir/feature-data/<id>）は消さない。2026-11-21 利用者「PatentBuddy のアドオンは不要。
# アドオンと機能追加画面の導入項目を一式削除し、Patent 機能を付ける」。
RETIRED_FEATURES: dict[str, dict] = {
    "patent-buddy": {"addon_id": "patent-buddy", "kind": "release-bundle", "replaced_by": "Patent 画面（/patents）"},
}
RETIRED_MARK = ".retired"


def retire_removed_features() -> list[str]:
    """RETIRED_FEATURES のうち導入の跡が残っているものを外す。済んだら印を置き、次からは何もしない。"""
    from app.features import release_bundle

    done: list[str] = []
    for feature_id, spec in RETIRED_FEATURES.items():
        root = _features_root() / feature_id
        if not root.exists() or (root / RETIRED_MARK).exists():
            continue
        try:
            release_bundle.uninstall(feature_id, spec)
            state = _read_state()
            if state.pop(feature_id, None) is not None:
                _write_state(state)
            (root / RETIRED_MARK).write_text(json.dumps({"retired_at": time.time(),
                                                         "replaced_by": spec["replaced_by"]}, ensure_ascii=False))
            logger.info("統合済みの機能を片付けました: %s（%s へ）", feature_id, spec["replaced_by"])
            done.append(feature_id)
        except Exception:
            # 片付けに失敗しても Host の起動は止めない。次回の起動でやり直す
            logger.exception("統合済みの機能の片付けに失敗しました: %s", feature_id)
    return done


def restore_enabled_services() -> None:
    """One startup pass over installed, opted-in services; run in a worker thread.

    The Host owns boot restoration so the data mount and registry are available
    before services start. Add-on enabled state is authoritative; never enable an
    opted-out Add-on or re-grant permissions here.
    """
    sync_private(look=False)
    retire_removed_features()
    if not parts.lends():             # 知識と特許は、貸す専用の形には無い
        try:
            from app.patents import store as patent_store

            patent_store.interrupt_unfinished()
            from app.patents import judge as patent_judge

            patent_judge.interrupt_unfinished()
            from app.patents import survey as patent_survey

            patent_survey.interrupt_unfinished()
        except Exception:
            logger.exception("特許の AI 支援の中断の記録に失敗しました")

        try:
            from app.knowledge import essence as knowledge_essence

            knowledge_essence.interrupt_unfinished()
        except Exception:
            logger.exception("知識エッセンスの中断の記録に失敗しました")

    # 作業場の立て直しは箱（podman）を起こすので遅い。サービスの起動復旧を待たせないよう別のスレッドで
    import threading

    def restore_workspaces() -> None:
        try:
            from app.maintenance import workspaces

            workspaces.restore_interrupted()
        except Exception:
            logger.exception("開発の作業場の起動時の立て直し（index.lock・中断の記録・未保存の保存）に失敗しました")

    threading.Thread(target=restore_workspaces, name="workspace-restore", daemon=True).start()
    restore_feature_services()


T = TypeVar("T")


def _bundle_of(addon_id: str) -> str:
    """この Add-on を入れている束の機能の id（無ければ空）。"""
    sync_private(look=False)
    return next((feature_id for feature_id, spec in FEATURES.items()
                 if spec["kind"] == "release-bundle" and spec.get("addon_id") == addon_id), "")


def withdraw_addon(addon_id: str, change: Callable[[], T]) -> T:
    """「拡張機能」の面・Add-on 自身の画面からの無効化と削除（change）。この面から入れた束の常駐も、同じ鍵の中で合わせる。

    ほかの機械から借りている間の操作は、借りている方に効く。この機械の常駐は変えない。"""
    from app.addons import registry as addon_registry
    from app.features import release_bundle

    feature_id = _bundle_of(addon_id)
    if not feature_id:
        return change()
    try:
        return release_bundle.withdraw(feature_id, FEATURES[feature_id], change, force=not addon_registry.machine_of(addon_id))
    finally:
        invalidate_feature_cache()


def remove_addon(addon_id: str) -> dict:
    """「拡張機能」の面からの削除。止まっては困る常駐を持つ物を借りている間は、借りるのをやめるだけ（この機械の物は元の設定へ戻る）。"""
    from app.addons import registry as addon_registry
    from app.features import release_bundle

    feature_id = _bundle_of(addon_id)

    def change() -> dict:
        if (feature_id and addon_registry.machine_of(addon_id) and release_bundle.current(feature_id) is not None
                and release_bundle.resident(feature_id, FEATURES[feature_id]) is not None):
            addon_registry.return_home(addon_id)
            return {**addon_registry.status(addon_id), "returned_home": True}
        return addon_registry.uninstall(addon_id)

    return withdraw_addon(addon_id, change)


def addon_enabled(addon_id: str, before: bool) -> None:
    """「拡張機能」の面から有効にした後。止まっては困る常駐は、ここで起こして登録する（止まったまま有効にしない）。

    起こせなければ、元が無効なら無効へ戻して止め、失敗として伝える。印の無い物・借りている物は今のまま。"""
    from app.addons import registry as addon_registry
    from app.features import release_bundle

    feature_id = _bundle_of(addon_id)
    if not feature_id or addon_registry.machine_of(addon_id):
        return
    spec = FEATURES[feature_id]
    if not release_bundle.kept(spec) or release_bundle.current(feature_id) is None or host_support.unsupported(feature_id):
        return
    try:
        with release_bundle.feature_lock(feature_id):
            known = release_bundle.wanted(feature_id, spec)
            if known is None:       # 有効にしたはずなのに読めない。起こしていないのに、成功と返さない
                raise FeatureError("拡張機能の登録の状態を読めないため、常駐を起動していません（登録の状態を直してからやり直してください）")
            if not known:
                return
            try:
                release_bundle.ensure_running(feature_id, spec)
                release_bundle.settle(feature_id, spec, must=True)
            except release_bundle.ReleaseBundleError as exc:
                if not before:
                    try:
                        addon_registry.set_enabled(addon_id, False, local=True)
                    except addon_registry.AddonRegistryError:
                        pass
                    if not release_bundle.settle_quietly(feature_id, spec, want=False) and (back := release_bundle.fall_back(feature_id, spec)):
                        raise FeatureError(f"新しい版 {back[0]} は動かなかったので、確かめ済みの版 {back[1]} に戻しました（無効のまま）。"
                                           f"もう一度有効にすると {back[1]} が動きます。（{exc}）") from exc
                raise FeatureError(f"常駐を起動できませんでした: {exc}") from exc
    finally:
        invalidate_feature_cache()


def restore_feature_services() -> None:
    """導入済みで有効な機能のサービスだけを起こす（取得・再導入・許可の付け直しはしない）。"""
    from app.features import release_bundle

    sync_private(look=False)
    for feature_id, spec in list(FEATURES.items()):
        if spec["kind"] != "release-bundle" or host_support.unsupported(feature_id):
            continue
        try:
            if release_bundle.current(feature_id) is None:
                continue
            with release_bundle.feature_lock(feature_id):
                if release_bundle.wanted(feature_id, spec) is True:
                    release_bundle.ensure_running(feature_id, spec)      # 動いている物は起こし直さない
                    logger.info("有効なfeatureのサービスを起動確認しました: %s", feature_id)
                # 止まっては困る常駐の食い違いを直す: 無効なのに動いている・登録がある → 止めて外す。
                # 有効なのに登録が無い → 入れ直す。印の無い物には触れない。
                release_bundle.settle(feature_id, spec)
                seen = release_bundle.resident(feature_id, spec)
                if seen and seen["stale_version"]:
                    logger.error("featureの常駐が、選ばれている版と違う版で動いています（入れ替えません）: %s（動いている版 %s）",
                                 feature_id, seen["stale_version"])
        except Exception:
            # One broken package must not prevent the Host or other Add-ons from starting.
            logger.exception("featureサービスの起動復旧に失敗しました: %s", feature_id)
        finally:
            invalidate_feature_cache()


def disable(feature_id: str) -> dict:
    _refuse_outside(_known(feature_id))
    if FEATURES[feature_id]["kind"] == "box-playwright":
        return _set_box_playwright(False)
    if FEATURES[feature_id]["kind"] in ("gpu-runtime", "speech-engine", "cpu-llm", "android-sdk", "lean-toolchain"):
        return status(feature_id)
    state = _read_state()
    state[feature_id] = {**state.get(feature_id, {}), "enabled": False}
    _write_state(state)
    if FEATURES[feature_id]["kind"] == "release-bundle":
        from app.addons import registry as addon_registry

        from app.features import release_bundle

        spec = FEATURES[feature_id]

        def change() -> None:
            try:
                addon_registry.set_enabled(str(spec["addon_id"]), False, local=True)
            except addon_registry.AddonRegistryError:
                # 無効と書けなかった。登録の状態に「有効」と残っていない（項目が無い・もう無効）と読めたときだけ、済んだことにする
                if addon_registry.local_enabled(str(spec["addon_id"]))[0] is not False:
                    raise

        try:
            release_bundle.withdraw(feature_id, spec, change)
        except addon_registry.AddonRegistryError as exc:
            # withdraw は、登録の側が失敗しても常駐を止めてから伝える（止められなければ ReleaseBundleError で来る）
            told = ("常駐は止めましたが、拡張機能の登録は有効のままです。登録を直した後の復旧で、また起きます"
                    if release_bundle.resident(feature_id, spec) is not None else "拡張機能の登録を無効にできませんでした")
            raise FeatureError(f"{told}（{exc}）") from exc
        except release_bundle.ReleaseBundleError as exc:
            raise FeatureError(str(exc)) from exc
        finally:
            invalidate_feature_cache()
    return status(feature_id)


@_forgets_lib_versions
@_refreshes_list
def uninstall(feature_id: str) -> dict:
    if FEATURES[_known(feature_id)]["kind"] in ("playwright-browsers", "system-packages"):
        # ブラウザの置き場は E2E・箱・Workflow が共有で使う。OS のパッケージは ControlDeck の管理ではない
        raise FeatureError(f"{FEATURES[feature_id]['name']}は機能と拡張からはアンインストールできません")
    if FEATURES[feature_id]["kind"] == "box-playwright":
        try:
            playwright_browsers.box_uninstall()    # data/tools/box-playwright だけ（E2E・Workflow・MCP のブラウザは消さない）
        except playwright_browsers.PlaywrightBrowsersError as exc:
            raise FeatureError(str(exc)) from exc
        invalidate_feature_cache()
        _forget_capture_support()
        return status(feature_id)
    disable(feature_id)
    if FEATURES[_known(feature_id)]["kind"] == "lean-toolchain":
        from app.features import lean_toolchain

        try:
            lean_toolchain.uninstall()    # data/tools/lean だけ
        except lean_toolchain.LeanToolchainError as exc:
            raise FeatureError(str(exc)) from exc
        invalidate_feature_cache()
        return status(feature_id)
    if FEATURES[_known(feature_id)]["kind"] == "android-sdk":
        from app.features import android_sdk

        try:
            android_sdk.uninstall()    # data/tools/android-sdk だけ（ホストの adb・箱の ~/.gradle は消さない）
        except android_sdk.AndroidSdkError as exc:
            raise FeatureError(str(exc)) from exc
        invalidate_feature_cache()
        return status(feature_id)
    if FEATURES[_known(feature_id)]["kind"] == "cpu-llm":
        from app.news import cpu_llm

        cpu_llm.remove_model()     # モデルのファイルだけ（llama.cpp は消さない）
        invalidate_feature_cache()
        return status(feature_id)
    if FEATURES[_known(feature_id)]["kind"] == "speech-engine":
        from app.speech import supertonic

        supertonic.uninstall()   # 実行環境だけ。保管庫は残す
        return status(feature_id)
    if FEATURES[_known(feature_id)]["kind"] == "gpu-runtime":
        from app.features import gpu_runtime

        try:
            gpu_runtime.uninstall(feature_id)
        except gpu_runtime.GpuRuntimeError as exc:
            raise FeatureError(str(exc)) from exc
        return status(feature_id)
    if FEATURES[_known(feature_id)]["kind"] == "release-bundle":
        from app.features import release_bundle

        try:
            release_bundle.uninstall(feature_id, FEATURES[feature_id])
        except release_bundle.ReleaseBundleError as exc:
            raise FeatureError(str(exc)) from exc
        return status(feature_id)
    if FEATURES[feature_id]["kind"] == "system-browser":
        raise FeatureError("この PC の Chrome は AONEXIS からは消しません")
    if FEATURES[feature_id]["kind"] == "managed-script":
        # 導入先（例 ~/.local/share/searxng）と Apps の登録を巻き込むので、ここからは消さない
        raise FeatureError(f"{FEATURES[feature_id]['name']}は機能と拡張からはアンインストールできません（Apps から管理）")
    if FEATURES[feature_id]["kind"] == "npm-global":
        _require_host(feature_id)
        result = _npm_global(["uninstall", "-g", FEATURES[feature_id]["package"]])
        if result.returncode != 0:
            raise FeatureError(f"{FEATURES[feature_id]['name']}の削除に失敗しました{_tail(result)}")
        invalidate_feature_cache()
        return status(feature_id)
    if FEATURES[feature_id].get("models"):
        from app.news import imagegen

        imagegen.remove_models()
    root = _feature_root(feature_id)
    if root.exists():
        # 管理prefixだけを削除。PATH上の外部OpenCodeと~/.config/~/.local/shareには触れない。
        if not root.is_relative_to(_features_root()):
            raise FeatureError("削除対象がfeature directory外です")
        shutil.rmtree(root)
    return status(feature_id)


def apply(action: FeatureAction, feature_id: str) -> dict:
    operations = {"install": install, "update": update, "enable": enable,
                  "disable": disable, "uninstall": uninstall}
    return operations[action](feature_id)
