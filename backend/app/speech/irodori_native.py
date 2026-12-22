"""Pinned offline irodori-cpu v5 Small-MF. No dependency on the Forge add-ons."""
from __future__ import annotations

import asyncio
import base64
import io
import json
import os
import re
import shutil
import tarfile
import tempfile
import wave
from pathlib import Path
from typing import BinaryIO

from app.config import data_dir
from app.jobs import service as jobs
from app.platforms import host
from app.security.offline import ensure_external_allowed
from app.speech import irodori, supertonic
from app.web_collector import egress

ENGINE_ID = "irodori-cpu"


def package_name(version: str) -> str:
    return f"irodori-cpu-{version}-{host.irodori_target}"


VERSION = "0.2.1" if host.apple_silicon else "0.1.5"
PACKAGE = package_name(VERSION)
MODEL = "Irodori-TTS-1.3B-MF-v5-Q8_0.gguf"
REVISION = "6b7f6db8ff613a2c176af66abca74abef3164246"
MODEL_SIZE = 1647491296
MODEL_HASH = "4f490910588f6ca63165a397c822f7435d438830bbcbb68b36682c96b163d507"
MODEL_REPO = "sakasegawa/Irodori-TTS-v5-Small-MF-GGUF"
MODEL_URL = f"https://huggingface.co/{MODEL_REPO}/resolve/{REVISION}/{MODEL}"
RELEASE = f"https://github.com/nyosegawa/irodori-cpu/releases/download/v{VERSION}"
BINARY_NAME = ENGINE_ID      # 実行ファイルの置き場所の名前。更新で版ごとの名前（irodori-cpu-<版>）へ向ける
MODEL_FILE = MODEL           # モデルの置き場所の名前。モデルが変わる更新では版ごとの名前（<コミット8桁>-<名前>）へ向ける
ARTIFACTS = {
    f"{PACKAGE}.tar.gz": (958063, "1fd4b117b2c5c277c0718bf95c0a5dcb26f217a52681f4abe41afa9c761bcad9"),
    "SHA256SUMS": (101, "5fc4dc83eb2d65a91ef8294a00fc7a7271623847944d4162cd1d3920551e81e0"),
    "SHA256SUMS.sig": (411, "e0c5650e3ff62a3a6f093b151337448daf2ccf0dcb5e08c20d33909205a60df7"),
}
KEYS = (
    "AAAAE2VjZHNhLXNoYTItbmlzdHAyNTYAAAAIbmlzdHAyNTYAAABBBJshUQ+UoI/tJT8wYznnPOiujowTSa3/4a1W+jafzChcA1i/Ajzd9nhfwwkBbKU9uhumeG63irNZv8Ppn4XJJYs=",
    "AAAAE2VjZHNhLXNoYTItbmlzdHAyNTYAAAAIbmlzdHAyNTYAAABBBIOLA8dMs9833N9xwf5FEcizq3B5qDabim/hhlKAB1dvHxDZ64bJC9obnuBhwz5/wpelsYshUu6BessLEl4E2LY=",
)
BINARY_SIZE = 2679168
BINARY_HASH = "b323043f18ea3c92fe0ae5b43bca2103e38d91a3ef897c14a61db785fb4f8ead"
if host.apple_silicon:
    ARTIFACTS = {
        f"{PACKAGE}.tar.gz": (732995, "acaa17ff7b387038c2a046bb5697cfb0b44c6e1517c6bfec42cbae7fd174b33d"),
        "SHA256SUMS": (307, "5852616025dc2e4657ea5afe00d8f94e63000e783e364b43234b72d540a22a4a"),
        "SHA256SUMS.sig": (411, "e8251798582e42244347687c8ac5bd259f706150d666c155f6b3c837c4d4fc8f"),
    }
    BINARY_SIZE = 1613768
    BINARY_HASH = "83128ed06f08d4dae441ec6318b8c4a5450dc527d06a035c8402ef9e35c03ed9"
VOICE_STAGE = ".voice-stage-"
MAX_VOICE = 32 * 1024 * 1024
MAX_PCM = 60 * 48000 * 2
_gate = asyncio.Lock()
_job_id: str | None = None
_error = ""
_reference_request = 0


class ReferenceSuperseded(RuntimeError):
    pass


def root() -> Path:
    path = data_dir().resolve() / "runtimes" / ENGINE_ID
    if path.resolve() != path:
        raise ValueError("irodori-cpu の保存先が不正です")
    return path


def binary() -> Path:
    return _path(BINARY_NAME)


def model_file() -> Path:
    return _path(MODEL_FILE)


def _path(name: str) -> Path:
    p = root() / name
    if p.is_symlink():
        raise ValueError("irodori-cpu の保存先が不正です")
    return p


def _marker() -> Path:
    return _path(f"verified-{VERSION}-{REVISION}")


def reference() -> Path:
    return _path("active.voice.gguf")


def _clean_voice_stages() -> None:
    """Called under _gate; remove only this runtime's interrupted voice conversions."""
    for stage in root().glob(f"{VOICE_STAGE}*"):
        if stage.is_symlink() or not stage.is_dir():
            stage.unlink(missing_ok=True)
        else:
            shutil.rmtree(stage)


def _compatible() -> bool:
    return host.supports_irodori()


def ready() -> bool:
    return (_compatible() and _marker().is_file() and supertonic._size_ok(binary(), BINARY_SIZE)
            and supertonic._size_ok(model_file(), MODEL_SIZE))


def installing() -> bool:
    job = jobs.get(_job_id) if _job_id else None
    return bool(job and job.status in ("queued", "running"))


def status() -> dict:
    ok, busy = ready(), installing()
    return {"id": ENGINE_ID, "name": "irodori-cpu · Irodori-TTS v5 Small-MF", "kind": "tts",
            "ready": ok, "installed": ok, "installing": busy, "job_id": _job_id if busy else None,
            "runtime": f"irodori-cpu {VERSION} · CPU", "model": MODEL, "language": "ja",
            "model_bytes": MODEL_SIZE, "storage": str(root()), "reference": reference().is_file(),
            "summary": "CPU だけで動く日本語 TTS。キャスト・WAV・マイク録音を使えます。",
            "error": _error or ("" if _compatible() else "Apple silicon の Mac または Linux x86-64（glibc 2.34 以降）が必要です")}


def _env() -> dict:
    return {"PATH": os.defpath, "HOME": str(root()), "SPEECH_MODEL_DIR": str(root())}


async def _run(*args: str, payload: bytes | None = None, timeout: float = 90) -> None:
    child = await asyncio.create_subprocess_exec(
        *args, cwd=root(), env=_env(), stdin=asyncio.subprocess.PIPE if payload is not None else asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
    try:
        await asyncio.wait_for(child.communicate(payload), timeout)
        if child.returncode:
            raise RuntimeError("irodori-cpu の処理に失敗しました")
    finally:
        if child.returncode is None:
            try:
                child.kill()
            except ProcessLookupError:
                pass
            await child.wait()


MAX_BINARY = 64 * 1024 * 1024


def _extract(archive: Path, dest: Path, package: str = "", size: int | None = BINARY_SIZE, digest: str | None = BINARY_HASH) -> str:
    """配布の tar から実行ファイル 1 つだけを取り出す。size・digest が None のとき（更新。tar は署名つきの表で照合済み）は、
    大きさの上限だけ見て、取り出したものの SHA-256 を返す（呼び出し側が採用した版として記録する）。"""
    package = package or PACKAGE
    with tarfile.open(archive, "r:gz") as tar:
        choices = [m for m in tar if m.name == f"{package}/{ENGINE_ID}"]
        if len(choices) != 1 or not choices[0].isfile() or choices[0].size != (size if size is not None else choices[0].size) \
                or not 0 < choices[0].size <= MAX_BINARY:
            raise RuntimeError("実行ファイルの形式が不正です")
        stream = tar.extractfile(choices[0])
        if stream is None:
            raise RuntimeError("実行ファイルを取得できません")
        with stream, dest.open("xb") as output:
            shutil.copyfileobj(stream, output)
    actual = supertonic._sha256(dest)
    if digest is not None and actual != digest:
        raise RuntimeError("実行ファイルの署名内容と一致しません")
    dest.chmod(0o700)
    return actual


def signed_hashes(sums: bytes) -> dict[str, str]:
    """署名で確かめた SHA256SUMS を「ファイル名 → SHA-256」にする（複数の機種の行があってよい）。"""
    table: dict[str, str] = {}
    for line in sums.decode("utf-8", errors="replace").splitlines():
        parts = line.split()
        if len(parts) == 2 and re.fullmatch(r"[0-9a-f]{64}", parts[0]):
            table[parts[1].lstrip("*")] = parts[0]
    return table


async def verify_signature(stage: Path, sums: bytes) -> None:
    """SHA256SUMS を、コードに固定した公開鍵（KEYS）で検証する。鍵はこのファイルにだけあり、更新でも変えない。"""
    ssh_keygen = shutil.which("ssh-keygen")
    if not ssh_keygen:
        raise RuntimeError("署名の確認に ssh-keygen が必要です")
    signers = stage / "allowed_signers"
    signers.write_text("".join(f'irodori-cpu namespaces="irodori-cpu-release" ecdsa-sha2-nistp256 {k}\n' for k in KEYS))
    await _run(ssh_keygen, "-Y", "verify", "-f", str(signers), "-I", ENGINE_ID, "-n", "irodori-cpu-release",
               "-s", str(stage / "SHA256SUMS.sig"), payload=sums)


async def _prepare(job: jobs.Job) -> None:
    ensure_external_allowed("irodori-cpu")
    if not _compatible() or not shutil.which("ssh-keygen"):
        raise RuntimeError("Apple silicon の Mac または Linux x86-64（glibc 2.34 以降）と ssh-keygen が必要です")
    r = root()
    r.mkdir(parents=True, exist_ok=True, mode=0o700)
    _clean_voice_stages()
    marker = _marker()
    marker.unlink(missing_ok=True)
    job.set_progress("署名付き CPU 実行ファイルを確認中", 0, 3)
    with tempfile.TemporaryDirectory(dir=r) as tmp:
        stage = Path(tmp)
        async with egress.pinned_client(egress.GITHUB_DOWNLOAD, timeout=60) as client:
            for name, (size, digest) in ARTIFACTS.items():
                await supertonic._download(client, f"{RELEASE}/{name}", stage / name, size, digest, r, lambda _: None)
        sums = (stage / "SHA256SUMS").read_bytes()
        await verify_signature(stage, sums)
        archive = f"{PACKAGE}.tar.gz"
        if signed_hashes(sums).get(archive) != ARTIFACTS[archive][1]:
            raise RuntimeError("リリースの公開ハッシュと署名内容が一致しません")
        staged = stage / ENGINE_ID
        await asyncio.to_thread(_extract, stage / archive, staged)
        staged.replace(binary())
    job.set_progress("GGUF モデルを取得・検証中", 1, 3)
    model = model_file()
    if not supertonic._size_ok(model, MODEL_SIZE) or await asyncio.to_thread(supertonic._sha256, model) != MODEL_HASH:
        async with egress.pinned_client(egress.HF_HOSTS, timeout=120) as client:
            await supertonic._download(client, MODEL_URL, model, MODEL_SIZE, MODEL_HASH, r, lambda _: None)
    job.set_progress("CPU で試し読み中", 2, 3)
    await _speak("こんにちは。", 1, 4, "", False)
    marker.touch()
    job.set_progress("irodori-cpu を利用できます", 3, 3)


async def install(job: jobs.Job) -> dict:
    global _error
    async with _gate:
        _error = ""
        try:
            await _prepare(job)
        except Exception as exc:
            _error = "irodori-cpu の導入に失敗しました。通信・ディスク容量・署名の確認環境を確認してください"
            raise RuntimeError(_error) from exc
    return status()


def start_install_job(owner: int) -> jobs.Job:
    global _job_id
    if installing():
        return jobs.get(_job_id)
    job = jobs.create("speech.install", "irodori-cpu を導入", install, owner_user_id=owner, priority=-5)
    _job_id = job.id
    return job


async def uninstall() -> None:
    async with _gate:
        _clean_voice_stages()
        _marker().unlink(missing_ok=True)
        binary().unlink(missing_ok=True)


def _new_request() -> int:
    global _reference_request
    _reference_request += 1
    return _reference_request


async def save_reference(source: Path | BinaryIO) -> None:
    request = _new_request()
    async with _gate:
        if request != _reference_request:
            raise ReferenceSuperseded("新しい見本音声の操作を優先しました")
        if not ready():
            raise RuntimeError("先に Models の TTS / ASR から irodori-cpu を導入してください")
        _clean_voice_stages()
        with tempfile.TemporaryDirectory(dir=root(), prefix=VOICE_STAGE) as temp:
            sample, voice = Path(temp) / "reference.wav", Path(temp) / "next.voice.gguf"
            irodori.copy_reference(source, sample)
            await _run(str(binary()), "voice", str(sample), str(voice), "--model", str(model_file()))
            if voice.is_symlink() or not voice.is_file() or not 4 < voice.stat().st_size <= MAX_VOICE:
                raise RuntimeError("見本音声を変換できませんでした")
            with voice.open("rb") as stream:
                if stream.read(4) != b"GGUF":
                    raise RuntimeError("見本音声を変換できませんでした")
            if request != _reference_request:
                raise ReferenceSuperseded("新しい見本音声の操作を優先しました")
            # Exercise the staged voice in the actual worker before replacing the last valid one.
            await _speak("こんにちは。", 1, 4, "", False, staged_voice=voice)
            if request != _reference_request:
                raise ReferenceSuperseded("新しい見本音声の操作を優先しました")
            voice.chmod(0o600)
            voice.replace(reference())  # A single complete conversion; old output is removed atomically.


async def clear_reference() -> None:
    request = _new_request()
    async with _gate:
        if request != _reference_request:
            raise ReferenceSuperseded("新しい見本音声の操作を優先しました")
        _clean_voice_stages()
        reference().unlink(missing_ok=True)


def _precision() -> str:
    try:
        flags = next(line.split(":", 1)[1].split() for line in Path("/proc/cpuinfo").read_text().splitlines()
                     if line.startswith("flags"))
    except (OSError, IndexError, StopIteration):
        return "f32"
    return "int8" if "avx512_vnni" in flags else "f32"


async def _speak(text: str, speed: float, steps: int, style: str, use_reference: bool,
                 *, staged_voice: Path | None = None, exe: Path | None = None, model: Path | None = None) -> bytes:
    """exe・model を渡すと、そのファイルで合成する（更新の評価が、入れ替える前の版を試すのに使う）。"""
    args = [str(exe or binary()), "worker", str(model or model_file()), "--threads", "4", "--precision", _precision()]
    voice = "none"
    voice_file = staged_voice or (reference() if use_reference and reference().is_file() else None)
    if voice_file is not None:
        voice = "saved"
        args.extend(("--add-voice", f"saved={voice_file}"))
    child = await asyncio.create_subprocess_exec(*args, cwd=root(), env=_env(), limit=192 * 1024,
                                                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                                                stderr=asyncio.subprocess.DEVNULL)
    pcm = bytearray()
    seq = 0
    assert child.stdin and child.stdout
    try:
        async with asyncio.timeout(120):
            hello = json.loads(await child.stdout.readline())
            if hello.get("type") != "ready" or hello.get("protocol") != 4 or hello["model"]["sample_rate"] != 48000:
                raise ValueError("wrong worker")
            message = {"type": "synthesize", "id": "1", "text": text, "voice": voice, "steps": steps, "speed": speed}
            if style:
                message["instructions"] = style
            child.stdin.write(json.dumps(message, ensure_ascii=False).encode() + b"\n")
            await child.stdin.drain()
            child.stdin.close()
            while True:
                value = json.loads(await child.stdout.readline())
                if value.get("id") != "1":
                    raise ValueError("wrong response id")
                kind = value.get("type")
                if kind == "end" and value.get("stop") == "complete" and value.get("samples") == len(pcm) // 2 and pcm:
                    break
                if kind != "chunk" or value.get("seq") != seq:
                    raise ValueError("wrong worker response")
                chunk = base64.b64decode(value["pcm"], validate=True)
                if not chunk or len(chunk) % 2 or len(pcm) + len(chunk) > MAX_PCM:
                    raise ValueError("invalid PCM")
                pcm.extend(chunk)
                seq += 1
    except (ValueError, KeyError, OSError, TimeoutError) as exc:
        raise RuntimeError("irodori-cpu の CPU 合成に失敗しました") from exc
    finally:
        if child.returncode is None:
            try:
                child.kill()
            except ProcessLookupError:
                pass
            await child.wait()
    output = io.BytesIO()
    with wave.open(output, "wb") as wav:
        wav.setparams((1, 2, 48000, 0, "NONE", "not compressed"))
        wav.writeframes(pcm)
    return output.getvalue()


async def synthesize(text: str, *, speed: float, steps: int, style: str) -> bytes:
    if not text.strip() or len(text) > 300:
        raise ValueError("irodori-cpu は 1〜300 文字で指定してください")
    async with _gate:
        if not ready():
            raise RuntimeError("irodori-cpu の導入が必要です")
        return await _speak(text.strip(), speed, steps, style, True)


# ---- 更新（speech/updates.py）で採用した版の上書き ----
# 部品 tts-irodori-cpu の採用した版は data/updates/speech-pins.json の {"version", "data"}。実行ファイルとモデルは版ごとの
# 別の名前で置くので、前の版のファイルはそのまま残り、上書きを消せば（または前の版へ向ければ）戻る。
_DEFAULTS = {name: globals()[name] for name in (
    "VERSION", "PACKAGE", "RELEASE", "ARTIFACTS", "BINARY_SIZE", "BINARY_HASH", "REVISION", "MODEL_SIZE", "MODEL_HASH",
    "MODEL_URL", "BINARY_NAME", "MODEL_FILE")}


def apply_pins() -> None:
    from app.speech import pins

    global VERSION, PACKAGE, RELEASE, ARTIFACTS, BINARY_SIZE, BINARY_HASH, REVISION, MODEL_SIZE, MODEL_HASH, MODEL_URL
    global BINARY_NAME, MODEL_FILE
    for name, value in _DEFAULTS.items():
        globals()[name] = value
    entry = pins.load().get("tts-irodori-cpu")
    if not entry or "version" not in entry:
        return
    data = entry["data"]
    try:
        version = str(data["tool"])
        if not re.fullmatch(r"[0-9]+(\.[0-9]+){1,3}", version):
            return
        artifacts = {str(name): (int(item[0]), str(item[1])) for name, item in data["artifacts"].items()}
        binary_size, binary_hash = int(data["binary_size"]), str(data["binary_hash"])
        if not (re.fullmatch(r"[0-9a-f]{64}", binary_hash) and artifacts and all(re.fullmatch(r"[0-9a-f]{64}", h) for _, h in artifacts.values())):
            return
        if f"{package_name(version)}.tar.gz" not in artifacts:
            return
        VERSION, PACKAGE = version, package_name(version)
        RELEASE = f"https://github.com/nyosegawa/irodori-cpu/releases/download/v{version}"
        ARTIFACTS, BINARY_SIZE, BINARY_HASH, BINARY_NAME = artifacts, binary_size, binary_hash, f"{ENGINE_ID}-{version}"
        model = data.get("model")
        if isinstance(model, dict) and re.fullmatch(r"[0-9a-f]{40}", str(model.get("revision"))) \
                and re.fullmatch(r"[0-9a-f]{64}", str(model.get("sha256"))) and type(model.get("size")) is int:
            REVISION, MODEL_SIZE, MODEL_HASH = model["revision"], model["size"], model["sha256"]
            MODEL_URL = f"https://huggingface.co/{MODEL_REPO}/resolve/{REVISION}/{MODEL}"
            if REVISION != _DEFAULTS["REVISION"]:
                MODEL_FILE = f"{REVISION[:8]}-{MODEL}"
    except (KeyError, TypeError, ValueError, AttributeError):
        for name, value in _DEFAULTS.items():     # 壊れた上書きは使わず既定へ
            globals()[name] = value


apply_pins()
