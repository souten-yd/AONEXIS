"""専用のユーザーサービス内で準備し、そのまま同じ PID でサーバーを実行する。"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

from app.features.part_env import part_env
from app.models_mgmt import hf, strata_flash as flash, strata_gateway
from app.platforms import host
from app.security.offline import ensure_external_allowed


def build() -> None:
    target = flash.binary()
    ensure_external_allowed("Strata Flash エンジンの取得")
    rocm = Path("/opt/rocm")
    if not (rocm / "bin/rocm_agent_enumerator").is_file():
        raise RuntimeError("Mistral 5 Flash は Linux の ROCm 開発環境が必要です")
    archs = subprocess.check_output([str(rocm / "bin/rocm_agent_enumerator")], text=True, timeout=30)
    arch = sorted({a for a in archs.split() if re.fullmatch("gfx[0-9a-f]+", a)})
    if not arch:
        raise RuntimeError("AMD GPU が見つかりません")
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
        def run(*args: str) -> None:
            subprocess.run(args, cwd=tmp, check=True, timeout=1800,
                           env=part_env(CPATH=str(rocm / "include"), GIT_TERMINAL_PROMPT="0"))

        run("git", "init", "-q")
        run("git", "fetch", "--depth=1", "https://github.com/Niko1221/Strata.git", flash.SOURCE)
        run("git", "checkout", "--detach", flash.SOURCE)
        run("git", "apply", str(flash.PATCH))
        run("cmake", "-G", "Ninja", "-S", "engine/src/nemochonk/hip", "-B", "build",
            "-DNC_HIP_ARCH=" + ";".join(arch), f"-DCMAKE_CXX_COMPILER={rocm}/llvm/bin/clang++",
            f"-DCMAKE_HIP_COMPILER_ROCM_ROOT={rocm}", f"-DCMAKE_PREFIX_PATH={rocm}", "-DCMAKE_BUILD_TYPE=Release")
        run("cmake", "--build", "build", "--target", "strata-nemochonk-pr", "-j2")
        (Path(tmp) / "build/strata-nemochonk-pr").replace(target)


class Progress:
    def log(self, text: str) -> None:
        print(text)

    def set_progress(self, text: str, done: int, total: int | None) -> None:
        if text != getattr(self, "last", ""):
            self.last = text
            print(text)


def prepare(model: str, fetch: bool) -> None:
    flash.folder(model)  # 取得の前にも保存先を検査する
    if model != flash.MODEL:
        flags = host.cpu_flags()
        if not {"avx2", "f16c", "fma"} <= flags:
            raise RuntimeError("Flash の GGUF には AVX2・F16C・FMA が必要です")
    if not flash.binary().is_file():
        # 本体の更新でエンジンの版が変わると、前に準備した人でも「画面から起動して」と断られ、会話から使えなくなった。
        # 前の版があれば利用者は準備を済ませているので、同じ配布元から作り直す（重みは取り直さない）。
        if not fetch and not any(flash.binary().parent.parent.glob("*/" + flash.binary().name)):
            raise RuntimeError("モデル画面から Flash を起動してエンジンを準備してください")
        build()
    if fetch:
        repo, revision, files = flash.PACKS[model]
        asyncio.run(hf.download(Progress(), repo, list(files), revision=revision, fetch_sizes=True))


def prepare_vision(fetch: bool) -> None:
    path = flash.projector()
    if not path.is_file() and fetch:
        asyncio.run(hf.download(Progress(), flash.VISION_REPO, [flash.VISION_FILE],
                                revision=flash.VISION_REVISION, fetch_sizes=True))
    path = flash.projector()
    if not path.is_file():
        raise RuntimeError("モデル画面から Flash を起動して画像用ファイルを取得してください")
    with path.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != flash.VISION_SHA256:
            raise RuntimeError("Flash の画像用ファイルの SHA-256 が配布元と一致しません")


if __name__ == "__main__":
    alias, mode = sys.argv[1:]
    cfg = strata_gateway._read()[alias]
    if cfg["family"] != flash.FAMILY:
        raise ValueError("Flash の登録が変更されました")
    prepare(cfg["model"], mode == "fetch")
    if cfg.get("vision") == "gpu":
        prepare_vision(mode == "fetch")
    from app.models_mgmt.generation_provenance import _digest

    # execv では PID の開始日時は取得より前。実行ファイルと全分割の状態を起動直前に記録する。
    argv, metadata = flash.identity(alias, cfg)
    flash.launch_record(alias).write_text(json.dumps({"pid": os.getpid(), "digest": _digest([argv, metadata])}))
    os.execv(argv[0], argv)
