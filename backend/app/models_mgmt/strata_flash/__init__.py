"""Mistral 5 Flash 用の Strata ネイティブサーバー。標準 CLI の nemochonk は Nano 専用。"""
from __future__ import annotations

import hashlib
import sys
import time
from pathlib import Path

from app.config import config_path
from app.models_mgmt import strata
from app.platforms import host

FAMILY = "nemochonk-flash"
SOURCE = "60ae5d102c20aa51bde0eeb77ab4cb21d935973b"
# 公式と通常版の量子化のみ。配布元・リビジョン・分割数は目録側で固定する。
MODEL = "mxfp4"
REPO = "mistralai/NemoChonk-Flash-422B-A24B-Preview"
REVISION = "5941d164b2d55751022d52304750b9878eafac29"
SHARDS = tuple(f"consolidated-{i:05}-of-00013.safetensors" for i in range(1, 14))
FILES = ("params.json", "tekken.json", *SHARDS)
GGUF_REPO = "Xylolabs/NemoChonk-Flash-422B-A24B-Preview-GGUF"
GGUF_REVISION = "4ff9d767b31499606968755da8fda4571abcfe86"
PACKS = {
    q.lower(): (GGUF_REPO, GGUF_REVISION, tuple(
        f"{q}/NemoChonk-Flash-422B-A24B-Preview-{q}-{i:05}-of-{count:05}.gguf" for i in range(1, count + 1)))
    for q, count in (("IQ2_XXS", 3), ("IQ2_XS", 4))
}
PACKS[MODEL] = (REPO, REVISION, FILES)
VISION_REPO = "ggml-org/NemoChonk-Flash-422B-A24B-Preview-GGUF"
VISION_REVISION = "0ae3ff0111b4c61970dbc979d863cb626a465179"
VISION_FILE = "mmproj-NemoChonk-Flash-422B-A24B-Preview-Q8_0.gguf"
VISION_SHA256 = "69a40f5f796cc887cc50f19219398a8c3da85df95c0ba2a4fa501af3512e3b4b"
# 作り直すときは、新しく足したファイルも入れる（`git add -N <ファイル>` の後で `git diff HEAD`）。素の `git diff` は黙って落とす。
PATCH = Path(__file__).with_name("mmap.patch")
# パッチが参照する物のうち、SOURCE の版の上流に元からあるファイル（engine/src/nemochonk から見た道）。
UPSTREAM_FILES = frozenset({"ncx/ncx_cpu_expert_impl.hpp", "ncx/ncx_iq_codec.cuh", "ncx/ncx_cpu_expert_iq_avx2.cpp"})


def binary() -> Path:
    version = SOURCE[:12] + "-" + hashlib.sha256(PATCH.read_bytes()).hexdigest()[:12]
    return strata._root() / "flash" / version / "strata-nemochonk"


def folder(model: str) -> Path:
    if model not in PACKS:
        raise ValueError("Flash は確認済みの配布元のみ取得できます")
    return _directory(PACKS[model][0])


def _directory(repo: str) -> Path:
    from app.models_mgmt import libraries

    root = libraries.default_models_dir().resolve()
    path = root / repo.replace("/", "--")
    if path.is_symlink() or path.resolve().parent != root:
        raise ValueError("Flash の保存先がモデルライブラリの外です")
    return path


def projector() -> Path:
    path = _directory(VISION_REPO) / VISION_FILE
    if path.is_symlink():
        raise ValueError("Flash の画像用ファイルにリンクは使えません")
    return path


def command(alias: str, cfg: dict) -> list[str]:
    model = cfg["model"]
    source = folder(model)
    if model != MODEL:
        source /= Path(PACKS[model][2][0]).name  # 先頭ファイルで同じフォルダの別量子化と区別する
    # IQ2_XXS では繰り返し使う専門家を GPU に入れ替える。他の版は固定配置を維持。
    promote = "3" if model == "iq2_xxs" else "0"
    lookup = ["--lookup", "3"] if model == "iq2_xxs" and cfg.get("drafting") == "auto" else []
    # 最大1540角の画像で注意行列・重み・中間値に最大約1.62 GiBを使う。
    vision = ["--mmproj", str(projector()), "--vram-reserve-gb", "2"] if cfg.get("vision") == "gpu" else []
    return [str(binary()), "--model", str(source), "--host", "127.0.0.1",
            "--port", str(cfg["port"]), "--served-model-name", alias, "--gpus", "1",
            "--ctx", str(int(cfg["context"][:-1]) * 1024),
            "--kv", {"int8": "q8_0", "q4_0": "q4_0"}[cfg["kv"]],
            # 長い入力は専門家の重みをまとめて送るほど速い。小さく刻むと同じ重みを何度も送り直す。
            *(["--chunk", "4096"] if model != MODEL else []),
            "--promote", promote, "--expert-profile", "off", "--mtp", "0", *lookup, *vision]


def launch_record(alias: str) -> Path:
    return strata._root() / f"flash-{alias}.json"


def identity(alias: str, cfg: dict) -> tuple[list[str], tuple]:
    from app.models_mgmt.generation_provenance import _file

    argv = command(alias, cfg)
    model = cfg["model"]
    directory = folder(model)
    files = [Path(name).name for name in PACKS[model][2]]
    if model == MODEL and {p.name for p in directory.glob("*.safetensors")} != set(SHARDS):
        raise ValueError("Flash の重みの構成が目録と違います")
    if any((directory / name).is_symlink() for name in files):
        raise ValueError("Flash のモデルにリンクは使えません")
    metadata = {"--executable": _file(argv[0]), **{name: _file(directory / name) for name in files}}
    if cfg.get("vision") == "gpu":
        metadata["--mmproj"] = _file(projector())
    return argv, tuple(sorted(metadata.items()))


def healthy(status: dict, alias: str) -> bool:
    return status.get("status") == "ok" and status.get("arch") == "nemochonk" and status.get("model") == alias


def start(alias: str, cfg: dict, explicit: bool) -> tuple[bool, str]:
    from app.models_mgmt import strata_gateway as gateway

    unit = gateway._unit_name(alias)
    log = strata._root() / f"flash-{alias}.log"
    env = {"PYTHONPATH": str(Path(__file__).resolve().parents[3]), "PYTHONUNBUFFERED": "1"}
    if path := config_path():
        env["CONTROL_DECK_CONFIG"] = str(path.resolve())
    mode = "fetch" if explicit and not cfg.get("activated") else "local"
    if explicit and mode == "local":
        path = folder(cfg["model"])
        missing_image = cfg.get("vision") == "gpu" and not projector().is_file()
        if missing_image or not binary().is_file() or not all((path / Path(name).name).is_file() for name in PACKS[cfg["model"]][2]):
            mode = "fetch"
    if mode == "fetch":
        from app.security.offline import ensure_external_allowed
        ensure_external_allowed("Mistral 5 Flash の初回取得")
    # Web の再起動をまたいで取得が続いているときは、同じ仕事を待つ。
    if not gateway._unit_active(alias):
        argv = [sys.executable, "-m", __name__, alias, mode]
        code, reason = host.launch_foreground_service(unit, argv, env=env, log=log)
        if code:
            return False, reason[-400:] or "Flash の起動に失敗しました"
    deadline = time.monotonic() + (24 * 3600 if explicit else 420)
    while time.monotonic() < deadline:
        if not gateway._unit_active(alias):
            with log.open("rb") as stream:
                stream.seek(max(0, log.stat().st_size - 700))
                lines = stream.read().decode(errors="replace").splitlines()
                detail = lines[-1] if lines and "://" not in lines[-1] else ""
                return False, detail or "Flash の起動が中断されました。起動ログを確認してください"
        if gateway._api_ready(cfg["port"], alias):
            return True, ""
        time.sleep(2)
    host.end_service(unit, gateway._host_name(alias))
    return False, "Flash の起動が時間切れになりました"
