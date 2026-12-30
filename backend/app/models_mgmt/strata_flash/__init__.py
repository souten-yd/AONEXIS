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
# 配布元は Mistral AI 本人だけ。取得対象を固定して、第三者の変換や任意の repo を混ぜない。
MODEL = "mxfp4"
REPO = "mistralai/NemoChonk-Flash-422B-A24B-Preview"
REVISION = "5941d164b2d55751022d52304750b9878eafac29"
SHARDS = tuple(f"consolidated-{i:05}-of-00013.safetensors" for i in range(1, 14))
FILES = ("params.json", "tekken.json", *SHARDS)
PATCH = Path(__file__).with_name("mmap.patch")


def binary() -> Path:
    version = SOURCE[:12] + "-" + hashlib.sha256(PATCH.read_bytes()).hexdigest()[:12]
    return strata._root() / "flash" / version / "strata-nemochonk"


def folder(model: str) -> Path:
    from app.models_mgmt import libraries

    if model != MODEL:
        raise ValueError("Flash は Mistral 公式版のみ取得できます")
    root = libraries.default_models_dir().resolve()
    path = root / REPO.replace("/", "--")
    if path.is_symlink() or path.resolve().parent != root:
        raise ValueError("Flash の保存先がモデルライブラリの外です")
    return path


def command(alias: str, cfg: dict) -> list[str]:
    return [str(binary()), "--model", str(folder(cfg["model"])), "--host", "127.0.0.1",
            "--port", str(cfg["port"]), "--served-model-name", alias, "--gpus", "1",
            "--ctx", str(int(cfg["context"][:-1]) * 1024),
            "--kv", {"int8": "q8_0", "q4_0": "q4_0"}[cfg["kv"]],
            "--promote", "0", "--expert-profile", "off", "--mtp", "0"]


def launch_record(alias: str) -> Path:
    return strata._root() / f"flash-{alias}.json"


def identity(alias: str, cfg: dict) -> tuple[list[str], tuple]:
    from app.models_mgmt.generation_provenance import _file

    argv = command(alias, cfg)
    directory = Path(argv[argv.index("--model") + 1])
    if {p.name for p in directory.glob("*.safetensors")} != set(SHARDS):
        raise ValueError("Flash の重みの構成が目録と違います")
    if any((directory / name).is_symlink() for name in FILES):
        raise ValueError("Flash のモデルにリンクは使えません")
    metadata = {"--executable": _file(argv[0]), **{name: _file(directory / name) for name in FILES}}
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
        if not binary().is_file() or not all((path / name).is_file() for name in FILES):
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
