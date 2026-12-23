"""Haas-ja v1.5（公式の ONNX の道）の ASR エンジン（エンジン id `haas-v15`）。

2026-12-19 利用者「旧版も選べるようにして」。v1.5 は v1.0（sherpa-onnx の道）と形式が違う（`Haas-ja-v1.5-int8/` の
encoder.onnx・decoder.bin など）ので、同じ部品の入れ替えにはできず、別のエンジンとして足す。
- 実行は公式の Haas-ASR のコード（third-intelligence/Haas-ASR の ondevice/onnx。コミットを固定し、ファイルごとのサイズと
  SHA-256 を照合して置く）。専用の venv（onnxruntime・numpy）で、別プロセスのワーカー（haas15_worker.py）として動かす。
- モデルは HF の `Haas-ja-v1.5-int8/` のうち読むファイルだけ（約 0.68 GB。リビジョン固定・SHA-256 照合）。
  取得は画面の「導入」ボタンからだけ（自動では取らない）。
- 出力のモード verbatim（聞こえたまま・既定）/ intended（言いたかった形）は設定 `haas15_mode`。
- 実測（2026-12-19、手元のデータ）: v1.5 は v1.0 よりかな CER が悪かった（0.7%→1.2%・2.1%→4.2%）ので、既定にはしない。
  評価は画面の「v1.0 と比べて評価」（`evaluate_job`）で同じ入力に通して残す。"""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

from app.config import data_dir
from app.workflows import asr

ENGINE_ID = "haas-v15"
VERSION = "v1.5"
REPO = "third-intelligence/Haas-ja-v1.5-ONNX"
REVISION = "c456bae7792f550169e40c6141ce311f112795c7"
MODEL_DIR = "Haas-ja-v1.5-int8"
CODE_REPO = "third-intelligence/Haas-ASR"
CODE_COMMIT = "b4c7a4febb51c91ca8ec9d11e1851ae61022866c"
PACKAGES = ("onnxruntime==1.32.0", "numpy==2.5.5")
VENV = "venv"
THREADS = 4
EVAL_ID = "asr-haas15"       # 評価の記録（speech/evaluate.py）の部品 id
HAAS15_CODE = {
    "ondevice/common/__init__.py": (788, "8efedf7cca22143216192db5ce4d9a84c0929661b4320229e936efa9b7f058c0"),
    "ondevice/common/decoder.py": (15280, "d7c02677fbb5dc9e6a0d5b8c962b2556bfaf9545b874a10936fc8418da753826"),
    "ondevice/common/runtime.py": (11553, "3d34928b9ba0b6ae19716ef0d02dcaae875715b81e90c02f4bd0c5fd8da47922"),
    "ondevice/common/tokenizer.py": (2488, "e915bc0ea1ac1e2c01b76a11dd3facc5d4dce730d148581faaa6647bacbf4b4a"),
    "ondevice/onnx/__init__.py": (387, "df46d290b9a809759452e995f86bb0537172b5777817443fb47b30b543c29ade"),
    "ondevice/onnx/boosting.py": (27143, "009bb56df26418d48680cfd9657e4dcedf4fc9e7f10baa2c02389875813b121a"),
    "ondevice/onnx/decoder.py": (3916, "ed1e31134ce3836c4aa92a4486488d7ede44044093fac8f05fbaaa7750fea856"),
    "ondevice/onnx/run.py": (27932, "ba2ff7a155cf991d4a767c4d722df0d0ea2b3bde24cd91967ea0b5e781688b3b"),
}
HAAS15_FILES = {
    "config.json": (829, "e3ccbbed7eb0e69088bfe80bf33a5daa1784875af8fda99095614c22bcd5c7b9"),
    "decoder.bin": (25019004, "204b6001f3b2e7b7bd0e1092f74b2ce65eac72ba6fb7016ea93a9c59aa74a02a"),
    "encoder.onnx": (1046376, "b273cdd8d185dfcac1814fde5bf7065af3f0f98fd699ddc6eb796c31fbbd80a1"),
    "encoder_weights.bin": (655100928, "5bdc29727071800d5164282b04024703d8bda5e4eeae5b8d5db9a57f3fc9072d"),
    "mel_filterbank.f32": (131584, "eb5cf9eb93b8038062ebc849b14ec85098abe1c915bc22262be8ad336bcf563a"),
    "mel_window.f32": (1600, "6a66c2c694505b41b8987c4885a618e1a32612b43a4935a208a3c9c956b22d02"),
    "tokenizer.json": (405686, "84b89b105a1fad5df41331da14326f3edb80ecb9970a9bda5f1892b5c278a832"),
    "vocab.json": (23661, "156c91933e9297a962ace483cf6a82af744e973c68ed6087b9b283ea0ed5c0d0"),
}


def root() -> Path:
    path = (data_dir() / "runtimes" / "asr-haas15" / VERSION).resolve()
    path.mkdir(parents=True, exist_ok=True)
    return path


def model_dir() -> Path:
    return root() / "model"


def code_dir() -> Path:
    return root() / f"code-{CODE_COMMIT[:8]}"


def python() -> Path:
    return root() / VENV / "bin" / "python"


def model_bytes() -> int:
    return sum(size for size, _ in HAAS15_FILES.values()) + sum(size for size, _ in HAAS15_CODE.values())


def ready() -> bool:
    try:
        marker = (root() / f"{VENV}-ready").read_text().strip()
        return (python().is_file() and marker == ",".join(PACKAGES)
                and all((model_dir() / name).stat().st_size == size for name, (size, _) in HAAS15_FILES.items())
                and all((code_dir() / name).stat().st_size == size for name, (size, _) in HAAS15_CODE.items()))
    except OSError:
        return False


async def install(job) -> None:
    """専用の venv・公式のコード・モデルを取る（画面の「導入」ボタンのときだけ）。取得先は HF と GitHub の固定ホスト。"""
    base = root()
    # 依存も含む全部を版とハッシュで固定した lock（speech/venv_locks.py の haas15）で、--require-hashes・wheel だけ・依存の自動解決なし
    await asr.build_sherpa_venv(job, VENV, PACKAGES, None, base, only_binary=True, lock="haas15")
    code_base = f"https://raw.githubusercontent.com/{CODE_REPO}/{CODE_COMMIT}"
    await asr._fetch_files(job, "公式のコードを取得中", code_base, HAAS15_CODE, code_dir(), base)
    await asr._fetch_files(job, "Haas-ja v1.5 のモデルを取得中", f"https://huggingface.co/{REPO}/resolve/{REVISION}/{MODEL_DIR}",
                           HAAS15_FILES, model_dir(), base)


def request(wav: Path, mode: str) -> dict:
    return {"audio": str(wav), "model_dir": str(model_dir()), "code_dir": str(code_dir()), "mode": mode, "threads": THREADS}


async def _spawn(payload: dict, cwd: Path) -> dict:
    worker = Path(__file__).with_name("haas15_worker.py")
    process = await asyncio.create_subprocess_exec(
        str(python()), "-I", str(worker), cwd=str(cwd),
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    try:
        stdout, stderr = await asyncio.wait_for(process.communicate(json.dumps(payload).encode("utf-8")), timeout=120)
    except TimeoutError:
        raise RuntimeError("Haas-ja v1.5 が時間内に完了しませんでした")
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()
    if process.returncode != 0:
        raise RuntimeError(stderr.decode("utf-8", errors="replace")[-300:] or "Haas-ja v1.5 が失敗しました")
    return json.loads(stdout.decode("utf-8").strip().splitlines()[-1])


def mode() -> str:
    from app.speech import settings

    return settings.selected("haas15_mode")


async def transcribe(wav: Path, cwd: Path, *, mode_name: str | None = None) -> str:
    """1 つの WAV（16 kHz・16 bit・1 ch）を文字にする。1 回ずつ _haas_gate の中（ASR は同時に 1 つ）。"""
    async with asr._haas_gate:
        result = await _spawn(request(wav, mode_name or mode()), cwd)
    return str(result.get("text") or "").strip()


# ---- 評価（v1.0 と同じ入力で比べる。落ちた版は既定にしない） ----

async def evaluate_job(job=None) -> dict:
    from app.speech import engine_updates, evaluate

    if not ready() or not asr.haas_ready():
        raise RuntimeError("比べるには Haas-ja v1.0 と v1.5 の両方の導入が要ります")
    audio = await engine_updates._asr_audio()
    if job:
        job.set_progress("v1.0 と v1.5 で聞き取りを評価中", 0, 1)
    base = await engine_updates._listen_all(["haas"], audio, None)
    cand = await engine_updates._listen_all([ENGINE_ID], audio, None)
    verdict = evaluate.judge_asr(base, cand, strict=True)     # 現行（v1.0）より悪くならないこと
    evaluate.record(EVAL_ID, VERSION, verdict)
    return {"ok": verdict.ok, "reasons": verdict.reasons}
