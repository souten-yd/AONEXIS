"""本文抽出の窓口。HTML と Web 調査の PDF を、別プロセスの worker.py で読む（信頼できない中身の解析で、画面側を止めない）。

- HTML: 機能「Web 本文抽出」が導入済みなら専用 venv の Python（resiliparse）、無ければ ControlDeck の Python（BeautifulSoup）。
- PDF: ControlDeck の Python（pypdfium2。PDFium は thread に対応しないので、プロセスを分ける）。

worker は使い回し、1 件ごとに時間とメモリの上限を付ける。超えたり壊れたり、呼び出し側が締め切りで取り消したりしたら、
worker を殺して次の要求で起こし直す。
"""
from __future__ import annotations

import asyncio
import itertools
import json
import logging
import os
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from app.platforms import host

logger = logging.getLogger("control_deck.web_collector.extract")

FEATURE_ID = "web-extract"
MODES = ("article", "documentation", "full_text")
TIMEOUT_S = 30
PDF_BUDGET_S = 8          # PDF はここまでに読めたページを返す（1 ページで固まったときは、その 2 倍で止める）
MEMORY_BYTES = 1536 * 1024 * 1024
MAX_HTML_CHARS = 8_000_000
WORKER = Path(__file__).with_name("worker.py")


def worker_python() -> Path | None:
    """導入済みなら専用 venv の Python。以前の版（Trafilatura）の venv が残っていても、resiliparse が無ければ使わない。"""
    from app.features import registry

    venv = registry._feature_root(FEATURE_ID) / "venv"  # noqa: SLF001
    python = venv / "bin" / "python"
    return python if python.is_file() and any(venv.glob("lib/python*/site-packages/resiliparse")) else None


def _limits() -> None:  # 子プロセスの中で動く
    host.limit_memory(MEMORY_BYTES)
    os.setsid()


async def watch_memory(proc: asyncio.subprocess.Process, size: int) -> None:
    """上限を OS に任せられないとき（host.memory_needs_watch）、使いすぎた子を止める。"""
    while host.memory_needs_watch and proc.returncode is None:
        if host.rss(proc.pid) > size:
            proc.kill()
            return
        await asyncio.sleep(0.2)


class _Worker:
    """子プロセス 1 つと、その順番待ち。やり取りは専用の thread で行う（取り込みは別の thread の別の event loop から呼ぶので、
    asyncio の Lock や pipe では共有できない）。"""

    def __init__(self) -> None:
        self.proc: subprocess.Popen | None = None
        self.python: Path | None = None
        self.ids = itertools.count(1)
        self.pool = ThreadPoolExecutor(1, thread_name_prefix="web-extract")

    def _stop(self) -> None:
        proc, self.proc = self.proc, None
        if proc is not None:
            proc.kill()
            proc.wait()
            for pipe in (proc.stdin, proc.stdout):
                try:
                    pipe.close()
                except OSError:                 # 書きかけの中身が残っている
                    pass

    @staticmethod
    def _guard(proc: subprocess.Popen, done: threading.Event, cancelled: threading.Event, timeout: float) -> None:
        until = time.monotonic() + timeout
        while not done.wait(0.2):
            if cancelled.is_set() or time.monotonic() > until or (
                    host.memory_needs_watch and host.rss(proc.pid) > MEMORY_BYTES):
                proc.kill()
                return

    def _ask(self, python: Path, payload: dict, data: bytes, timeout: float, cancelled: threading.Event) -> dict:
        if self.proc is None or self.proc.poll() is not None or self.python != python:
            self._stop()
            self.proc = subprocess.Popen(
                [str(python), "-I", str(WORKER)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                preexec_fn=_limits, env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "PYTHONIOENCODING": "utf-8"})
            self.python = python
        proc, number, done = self.proc, next(self.ids), threading.Event()
        guard = threading.Thread(target=self._guard, args=(proc, done, cancelled, timeout), daemon=True)
        guard.start()
        try:
            proc.stdin.write(json.dumps({**payload, "id": number}).encode() + b"\n" + data)
            proc.stdin.flush()
            out = json.loads(proc.stdout.readline() or b"{}")
        except (OSError, ValueError):
            out = {}
        finally:
            done.set()
            guard.join()
        if out.pop("id", None) != number:
            self._stop()
            raise RuntimeError("抽出の worker が終了しました（時間かメモリの上限・取り消し・異常な終了）")
        return {"id": number, **out}

    async def run(self, python: Path, payload: dict, data: bytes = b"", timeout: float = TIMEOUT_S) -> dict:
        cancelled = threading.Event()
        try:
            return await asyncio.get_running_loop().run_in_executor(self.pool, self._ask, python, payload, data, timeout, cancelled)
        except asyncio.CancelledError:
            cancelled.set()
            raise

    async def stop(self) -> None:
        if self.proc is not None:
            self.proc.kill()                    # 動いている 1 件も終わらせてから片付ける
        await asyncio.get_running_loop().run_in_executor(self.pool, self._stop)


_worker = _Worker()        # HTML
_pdf_worker = _Worker()    # PDF（重い PDF の間も HTML を待たせない）


async def extract(html: str, url: str = "", mode: str = "article") -> dict:
    """HTML から本文（Markdown）・題名・メタデータ・リンクを取り出す。"""
    payload = {"kind": "html", "html": html[:MAX_HTML_CHARS], "url": url, "mode": mode if mode in MODES else "article"}
    failed = False
    for python in filter(None, (worker_python(), Path(sys.executable))):
        try:
            out = await _worker.run(python, payload)
        except (RuntimeError, OSError) as exc:
            out = {"error": exc}
        if out.pop("ok", False):
            del out["id"]
            if failed:
                out["warnings"] = ["web_extract_failed_fallback"]
            return out
        failed = True
        logger.warning("本文の抽出に失敗しました（%s）: %s", python, out.get("error"))
    return {"markdown": "", "title": "", "metadata": {}, "links": [], "warnings": ["web_extract_failed"], "extractor": ""}


async def pdf_text(content: bytes, *, max_pages: int, limit_chars: int) -> str:
    """PDF の文字（表の桁はそろえない。Web 調査用）。読めない PDF・暗号化・文字の無い PDF は空か RuntimeError。"""
    out = await _pdf_worker.run(Path(sys.executable), {"kind": "pdf", "size": len(content), "max_pages": max_pages,
                                                       "limit_chars": limit_chars, "budget_s": PDF_BUDGET_S}, content, PDF_BUDGET_S * 2)
    if not out["ok"]:
        raise RuntimeError(out["error"])
    return out["text"]


async def shutdown() -> None:
    await _worker.stop()
    await _pdf_worker.stop()


__all__ = ["extract", "pdf_text", "worker_python", "shutdown", "MODES"]
