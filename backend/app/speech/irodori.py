"""ControlDeck's CPU-only MeanFlow runtime, independent of Forge jobs and settings."""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import sys
import tempfile
import time
from collections.abc import Iterator
from pathlib import Path
from typing import BinaryIO

from app.config import data_dir
from app.jobs import service as jobs
from app.security.offline import ensure_external_allowed
from app.speech import supertonic
from app.speech import irodori_files
from app.speech.irodori_files import FILES, MODEL
from app.web_collector import egress

ENGINE_ID = "irodori-mf"
SOURCE = "671c62b078acc6477662488d12da8e5814029e45"
_gate = asyncio.Lock()
_job_id: str | None = None
_error = ""


def root() -> Path:
    base = data_dir().resolve()
    path = base / "runtimes" / "tts-irodori"
    if path.resolve() != path:
        raise ValueError("Irodori の保存先が不正です")
    return path


def _targets() -> Iterator[tuple[Path, int, str, str]]:
    r = root()
    for (repo, revision), files in FILES.items():
        cache = r / "hf/hub" / ("models--" + repo.replace("/", "--"))
        folder = r / "model" if repo == MODEL else cache / "snapshots" / revision
        for name, (size, digest) in files.items():
            yield folder / name, size, digest, f"https://huggingface.co/{repo}/resolve/{revision}/{name}"


def ready() -> bool:
    r = root()
    return ((r / "venv/bin/python").is_file() and (r / "mf/irodori_tts/inference_runtime.py").is_file()
            and (r / f"verified-{SOURCE}-{irodori_files.REVISION}").is_file()
            and all(supertonic._size_ok(path, size) for path, size, _, _ in _targets()))


def installing() -> bool:
    job = jobs.get(_job_id) if _job_id else None
    return bool(job and job.status in ("queued", "running"))


def status() -> dict:
    active = installing()
    ok = ready()
    return {
        "id": ENGINE_ID, "name": "Irodori-TTS v5 Small-MF", "kind": "tts",
        "ready": ok, "installed": ok, "installing": active, "job_id": _job_id if active else None,
        "runtime": "PyTorch CPU · MeanFlow", "language": "ja", "model": MODEL,
        "model_bytes": sum(size for _, size, _, _ in _targets()), "storage": str(root()),
        "summary": "日本語。GPU を使わず、採用したキャストの声で読み上げられます。",
        "reference": reference().is_file(), "error": _error,
    }


def reference() -> Path:
    return data_dir().resolve() / "irodori-reference.wav"


# Only one request at a time under _gate. The worker also exits on EOF or
# 90 s idle. Retire it slightly earlier here to avoid racing its idle timeout.
_worker: asyncio.subprocess.Process | None = None
_last_used = 0.0


async def _stop() -> None:
    global _worker
    process, _worker = _worker, None
    if process and process.returncode is None:
        try:
            process.kill()
        except ProcessLookupError:
            pass
        await process.wait()


async def _start(r: Path, *, cwd: Path | None = None, hf: Path | None = None) -> asyncio.subprocess.Process:
    """worker を起こす。cwd・hf は更新の評価のとき（入れ替える前の新しいモデルを、並べて置いた場所から試す）だけ渡す。"""
    env = {"PATH": os.defpath, "HOME": str(r), "HF_HOME": str(hf or r / "hf"), "HF_HUB_OFFLINE": "1",
           "CUDA_VISIBLE_DEVICES": "", "HIP_VISIBLE_DEVICES": "", "ROCR_VISIBLE_DEVICES": "",
           "OMP_NUM_THREADS": "6", "TOKENIZERS_PARALLELISM": "false"}
    return await asyncio.create_subprocess_exec(
        str(r / "venv/bin/python"), "-I", str(Path(__file__).with_name("irodori_worker.py").resolve()),
        cwd=cwd or r, env=env, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL)


async def evaluate_synthesize(texts: list[str], *, cwd: Path, hf: Path, steps: int = 4) -> tuple[float, list[tuple[bytes, float]]]:
    """更新の評価: 新しく起こした worker（cwd・hf の指す場所のモデル）で、文を順に合成する。実際の読み上げの worker
    （_worker）とは別のプロセスで、終わったら止める。返す: (読み込み＋最初の 1 文の秒, [(WAV, 合成にかかった秒), ...])。
    最初の文は読み込みを含むので別に数える（速さの比べには 2 文目以降を使う）。"""
    r = root()
    process = await _start(r, cwd=cwd, hf=hf)
    out: list[tuple[bytes, float]] = []
    try:
        assert process.stdin and process.stdout
        with tempfile.TemporaryDirectory(dir=r) as tmp:
            for index, text in enumerate(["こんにちは。", *texts]):
                output = Path(tmp) / f"{index}.wav"
                request = {"text": text, "speed": 1.0, "steps": steps, "style": "", "output": str(output)}
                started = time.monotonic()
                async with asyncio.timeout(600):
                    process.stdin.write(json.dumps(request).encode() + b"\n")
                    await process.stdin.drain()
                    if await process.stdout.readline() != b"ok\n" or not output.is_file():
                        raise RuntimeError("Irodori の合成に失敗しました")
                took = time.monotonic() - started
                if index == 0:
                    load = took
                else:
                    out.append((await asyncio.to_thread(output.read_bytes), took))
    finally:
        if process.returncode is None:
            try:
                process.kill()
            except ProcessLookupError:
                pass
        await process.wait()
    return load, out


async def _generate(text: str, speed: float, steps: int, style: str, use_reference: bool) -> bytes:
    global _worker, _last_used
    r = root()
    with tempfile.TemporaryDirectory(dir=r) as tmp:
        output = Path(tmp) / "speech.wav"
        request = {"text": text, "speed": speed, "steps": steps, "style": style, "output": str(output)}
        if use_reference and reference().is_file():
            request["reference"] = str(reference())
        if _worker is None or _worker.returncode is not None or time.monotonic() - _last_used > 75:
            await _stop()
            _worker = await _start(r)
        process = _worker
        assert process.stdin and process.stdout
        try:
            async with asyncio.timeout(300):
                process.stdin.write(json.dumps(request).encode() + b"\n")
                await process.stdin.drain()
                if await process.stdout.readline() != b"ok\n" or not output.is_file():
                    raise RuntimeError("Irodori の合成に失敗しました。見本音声と導入状態を確認してください")
                _last_used = time.monotonic()
        except TimeoutError as exc:
            await _stop()
            raise RuntimeError("Irodori の読み上げが時間内に終わりませんでした") from exc
        except BaseException:
            await _stop()
            raise
        return await asyncio.to_thread(output.read_bytes)


async def synthesize(text: str, *, speed: float, steps: int, style: str) -> bytes:
    global _error
    if not text.strip() or len(text) > 300:
        raise ValueError("Irodori は 1〜300 文字で指定してください")
    async with _gate:
        try:
            audio = await _generate(text.strip(), speed, steps, style, True)
        except RuntimeError as exc:
            _error = str(exc)
            raise
        _error = ""
        return audio


async def _prepare(job: jobs.Job) -> None:
    ensure_external_allowed("Irodori-TTS")
    await _stop()
    r = root()
    r.mkdir(parents=True, exist_ok=True)
    job.set_progress("CPU 版の実行環境を準備中", 0, 3)
    run = supertonic._run
    for name in ("mf", "tools", "venv", "hf", "model"):
        if (r / name).is_symlink():
            raise ValueError("Irodori の保存先が不正です")
    # A previous verification no longer covers this runtime once setup starts
    # changing it. Keep the marker for preflight failures only.
    marker = r / f"verified-{SOURCE}-{irodori_files.REVISION}"
    marker.unlink(missing_ok=True)
    if not (r / "mf/.git").exists():
        await run(None, "git", "init", "mf", cwd=r, timeout=30)
    if not (r / "mf/uv.lock").is_file() or (r / "mf/.git/HEAD").read_text().strip() != SOURCE:
        await run(None, "git", "fetch", "--depth=1", "https://github.com/Aratako/Irodori-TTS.git",
                  SOURCE, cwd=r / "mf", timeout=300)
    await run(None, "git", "checkout", "--detach", SOURCE, cwd=r / "mf", timeout=60)
    uv = shutil.which("uv")
    if not uv:
        await run(None, sys.executable, "-m", "venv", "tools", cwd=r, timeout=120)
        await run(None, str(r / "tools/bin/python"), "-m", "pip", "install", "--only-binary=:all:",
                  "uv==0.13.13", cwd=r, timeout=300)
        uv = str(r / "tools/bin/uv")
    await run(None, "env", f"UV_PROJECT_ENVIRONMENT={r / 'venv'}", uv, "sync", "--project", "mf",
              "--python", "3.12", "--frozen", "--extra", "cpu", "--no-dev", cwd=r, timeout=1800)
    job.set_progress("モデルと音声コーデックを検証中", 1, 3)
    async with egress.pinned_client(egress.HF_HOSTS, timeout=120) as client:
        for path, size, digest, url in _targets():
            supertonic._inside(path, r)
            if supertonic._size_ok(path, size) and await asyncio.to_thread(supertonic._sha256, path) == digest:
                continue
            await supertonic._download(client, url, path, size, digest, r, lambda _: None)
    for repo, revision in FILES:
        if repo != MODEL:
            ref = r / "hf/hub" / ("models--" + repo.replace("/", "--")) / "refs/main"
            supertonic._inside(ref, r)
            ref.parent.mkdir(parents=True, exist_ok=True)
            ref.write_text(revision)
    job.set_progress("CPU で試し読み中", 2, 3)
    await _generate("こんにちは。", 1, 4, "", False)
    await _stop()
    marker.touch()
    job.set_progress("Irodori を利用できます", 3, 3)


async def install(job: jobs.Job) -> dict:
    global _error
    async with _gate:
        _error = ""
        try:
            await _prepare(job)
        except Exception as exc:
            _error = "Irodori の導入に失敗しました。git・Python 3.12・空き容量・通信を確認してください"
            raise RuntimeError(_error) from exc
    return status()


def start_install_job(owner: int) -> jobs.Job:
    global _job_id
    if installing():
        return jobs.get(_job_id)
    job = jobs.create("speech.install", "Irodori MeanFlow（CPU）を導入", install, owner_user_id=owner, priority=-5)
    _job_id = job.id
    return job


async def uninstall() -> None:
    async with _gate:
        await _stop()
        (root() / f"verified-{SOURCE}-{irodori_files.REVISION}").unlink(missing_ok=True)
        runtime = root() / "venv"
        if runtime.exists():
            await asyncio.to_thread(shutil.rmtree, runtime)


def save_reference(path: Path | BinaryIO) -> None:
    """Snapshot the selected PCM audio without carrying metadata or links to Forge."""
    copy_reference(path, reference())


def copy_reference(path: Path | BinaryIO, target: Path) -> None:
    """Validate PCM and copy only WAV audio into a private staging location."""
    import wave

    with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
        copy = Path(tmp) / "voice.wav"
        try:
            with wave.open(str(path) if isinstance(path, Path) else path, "rb") as source:
                rate, count = source.getframerate(), source.getnframes()
                if (not 8000 <= rate <= 96000 or not rate <= count <= 30 * rate
                        or source.getnchannels() not in (1, 2) or source.getsampwidth() not in (2, 3, 4)):
                    raise ValueError("invalid reference")
                frames = source.readframes(count)
                if len(frames) != count * source.getnchannels() * source.getsampwidth():
                    raise ValueError("incomplete reference")
                with wave.open(str(copy), "wb") as dest:
                    dest.setparams(source.getparams())
                    dest.writeframes(frames)
        except (wave.Error, EOFError) as exc:
            raise ValueError("invalid WAV") from exc
        copy.chmod(0o600)
        copy.replace(target)
