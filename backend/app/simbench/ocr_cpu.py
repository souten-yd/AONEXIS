"""講座の取り込み（--ocr）の「CPU だけで読む」道（--ocr-device cpu・2026-12-14）。GPU は一切使わない。

根拠: 2026-12-14 利用者「ローカル PC の GPU は別の評価で利用する。CPU だったら使って良い」。
方式（2026-12-14 に 30 ページで測って選んだ。値は docs/PLAN-sim-knowledge.md「講座の取り込み」と ~/ControlDeck-評価/2026-12-14-講座のCPU読み取り.md）:
  PaddleOCR-VL 1.8（公式 GGUF・0.9B・Q8 相当）を本番の llama-server で CPU だけ動かし、プロンプト "OCR:" で 1 ページずつ書き起こす。
  tesseract は速いが一致が低く（手書き・数式で崩れる）、Gemma 4 E2B は遅い／読めない、との比較の結果。
GPU を使わない作り（news/cpu_llm.py の流儀）: 環境変数で GPU を隠す・--device none と -ngl 0・--no-mmproj-offload・nice 10・起動のログに GPU の印が出たら失敗にして止める。
回の初めに起動し、終わりに（例外・中断でも）必ず止める（session）。画像は 127.0.0.1 の子プロセスにだけ渡る（外へは出ない）。
"""
from __future__ import annotations

import base64
import contextlib
import logging
import os
import subprocess
import time
from collections.abc import Iterator
from pathlib import Path

from app.config import data_dir
from app.news import cpu_llm

logger = logging.getLogger("control_deck.simbench.ocr_cpu")

MODEL_NAME = "cpu:paddleocr-vl-1.8"            # ページの結果（p<N>.json）の model。GPU の VLM の結果と区別できる
REPO = "PaddlePaddle/PaddleOCR-VL-1.8-GGUF"
REVISION = "160d75aebaf1c56c6bd3b8b195e14d2a2b9b52a2"   # 版固定
MODEL_FILE = "PaddleOCR-VL-1.8-GGUF.gguf"
MMPROJ_FILE = "PaddleOCR-VL-1.8-GGUF-mmproj.gguf"
PROMPT = "OCR:"                                # PaddleOCR-VL の文字起こしの指示（長い指示は効かない）
THREADS = 12
CONTEXT = 8192
START_TIMEOUT = 300.0
CALL_TIMEOUT = 600.0


class OcrCpuUnavailable(RuntimeError):
    """CPU の読み取りが使えない（モデル未取得・起動できない・GPU を使った印がある）。"""


def models_dir() -> Path:
    return data_dir() / "models" / "ocr-cpu" / "paddle18"


def model_files() -> tuple[Path, Path]:
    return models_dir() / MODEL_FILE, models_dir() / MMPROJ_FILE


def build_command(binary: Path, model: Path, mmproj: Path, port: int, threads: int = THREADS) -> list[str]:
    """GPU を使わない起動の引数（--device none・-ngl 0・画像の部品も CPU）。"""
    return ["nice", "-n", cpu_llm.NICE, str(binary), "-m", str(model), "--mmproj", str(mmproj), "--device", "none", "-ngl", "0", "--no-mmproj-offload",
            "-t", str(threads), "-c", str(CONTEXT), "--temp", "0", "--host", "127.0.0.1", "--port", str(port), "--no-webui"]


class CpuVlmServer:
    """llama-server の 1 回分の子プロセス。start → ask（何回でも）→ stop（何度呼んでもよい）。"""

    def __init__(self) -> None:
        self.proc: subprocess.Popen | None = None
        self.port = 0
        self._log = None

    def _log_path(self) -> Path:
        return data_dir() / "news" / "ocr-cpu.log"

    def _read_log(self) -> str:
        try:
            return self._log_path().read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""

    def start(self) -> None:
        model, mmproj = model_files()
        if not (model.is_file() and mmproj.is_file()):
            raise OcrCpuUnavailable(f"CPU 読み取りのモデルが未取得です（{models_dir()} に {MODEL_FILE} と {MMPROJ_FILE} が要ります）")
        if not cpu_llm.runtime_ready():
            raise OcrCpuUnavailable("llama.cpp のランタイムが未導入です")
        binary = cpu_llm.server_binary()
        self.port = cpu_llm._free_port()
        log = self._log_path()
        log.parent.mkdir(parents=True, exist_ok=True)
        self._log = os.fdopen(os.open(log, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "wb")
        try:
            self.proc = subprocess.Popen(build_command(binary, model, mmproj, self.port), stdin=subprocess.DEVNULL, stdout=self._log, stderr=subprocess.STDOUT,
                                         env=cpu_llm.build_env(binary), start_new_session=True)
        except OSError as exc:
            self.stop()
            raise OcrCpuUnavailable(f"llama-server を起動できませんでした: {exc}") from exc
        try:
            self._wait_ready()
            if cpu_llm.gpu_used(self._read_log()):
                raise OcrCpuUnavailable("起動のログに GPU を使った印がありました。GPU は使わない決まりなので止めました")
        except BaseException:
            self.stop()
            raise

    def _wait_ready(self) -> None:
        import httpx

        deadline = time.monotonic() + START_TIMEOUT
        url = f"http://127.0.0.1:{self.port}/health"
        while time.monotonic() < deadline:
            if self.proc is None or self.proc.poll() is not None:
                tail = self._read_log().strip().splitlines()[-1:] or [""]
                raise OcrCpuUnavailable(f"llama-server が起動の途中で終わりました（{tail[0][-200:]}）")
            try:
                if httpx.get(url, timeout=2.0, trust_env=False).status_code == 200:
                    return
            except httpx.HTTPError:
                pass
            time.sleep(0.5)
        raise OcrCpuUnavailable(f"llama-server が {int(START_TIMEOUT)} 秒たっても使えるようになりませんでした")

    def stop(self) -> None:
        """プロセスグループごと止める（まず SIGTERM、残れば SIGKILL）。何度呼んでもよい。"""
        import signal

        proc, self.proc = self.proc, None
        if proc is not None and proc.poll() is None:
            for sig in (signal.SIGTERM, signal.SIGKILL):
                try:
                    os.killpg(proc.pid, sig)
                except (ProcessLookupError, PermissionError):
                    break
                try:
                    proc.wait(timeout=cpu_llm.STOP_GRACE)
                    break
                except subprocess.TimeoutExpired:
                    continue
        if proc is not None:
            with contextlib.suppress(Exception):
                proc.wait(timeout=1)
        if self._log is not None:
            with contextlib.suppress(OSError):
                self._log.close()
            self._log = None

    async def ask(self, prompt: str, png: bytes, job=None, *, max_tokens: int = 2048, **_kw) -> tuple[str | None, str]:
        """pdf_ingest.vlm_ask と同じ形（(答え, モデル名)・使えなければ (None, "")）。prompt は使わず PROMPT（"OCR:"）で読む。"""
        import httpx
        from app.http_tls import shared_ssl_context

        if self.proc is None or self.proc.poll() is not None:
            return None, ""
        url = "data:image/png;base64," + base64.b64encode(png).decode("ascii")
        body = {"model": "ocr-cpu", "max_tokens": max_tokens, "temperature": 0, "stream": False,
                "messages": [{"role": "user", "content": [{"type": "image_url", "image_url": {"url": url}}, {"type": "text", "text": PROMPT}]}]}
        try:
            async with httpx.AsyncClient(verify=shared_ssl_context(), timeout=CALL_TIMEOUT, trust_env=False) as client:
                r = await client.post(f"http://127.0.0.1:{self.port}/v1/chat/completions", json=body)
            if r.status_code != 200:
                return None, ""
            return str(r.json()["choices"][0]["message"].get("content") or ""), MODEL_NAME
        except (httpx.HTTPError, KeyError, IndexError, ValueError, TypeError):
            return None, ""


@contextlib.contextmanager
def session() -> Iterator[CpuVlmServer]:
    """回の間だけ起動する。抜けるときは（例外・中断でも）必ず止める。"""
    server = CpuVlmServer()
    try:
        server.start()
        yield server
    finally:
        server.stop()
