"""ASR・TTS の実行部品（エンジン）の更新: sherpa-onnx・whisper.cpp・irodori-cpu・Irodori-MF のモデル群。

2026-12-19 利用者「TTS とエンジンの部品も、ボタンと自動更新で入れ替えられるように。手元で評価してから切り替える」。
`speech/updates.py`（確認・一覧・自動の判断・Hugging Face の ASR モデル）に続く、実行部品の入れ替え。流れは共通:

  新しい版を確かめる → 別の場所へ取得（またはビルド）→ 検証（SHA-256・署名・コミット）→ **現行と新しい版に同じ入力を通して評価**
  （`speech/evaluate.py`。落ちたら入れず、理由を画面に出す）→ 合格したときだけ切り替え → 切り替え後の動作確認 → だめなら自動で元へ戻す。

どの部品も、新しい版を「別の名前の場所」へ並べて置き（venv-<版>・v<版>/・irodori-cpu-<版>・model-prev …）、採用した版の印
（`speech/pins.py`）を向け替えて切り替える。前の版のファイルは残るので、戻すのは印を前の版へ向けるだけ。動いている推論は止めず
（門が空くのを待って切り替える）、取得が済んでから切り替える。

部品ごとの入れ替えの手順の表は `docs/speech-engine-updates.md`。"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import re
import shutil
import tempfile
import time
import uuid
from pathlib import Path

from app.config import data_dir
from app.platforms import host
from app.speech import evaluate, irodori, irodori_files, irodori_native, pins, supertonic
from app.web_collector import egress
from app.workflows import asr

logger = logging.getLogger("control_deck.speech.engine_updates")

FREE_MARGIN_BYTES = 1024 ** 3


def _u():
    from app.speech import updates     # updates が本モジュールを読むので、循環を避けて使うときに読む

    return updates


def apply_all_pins() -> None:
    """採用した版の印を、全部品の固定値へ反映する（読み込み時と、更新・巻き戻しの直後）。"""
    asr.apply_pins()
    irodori_native.apply_pins()
    irodori_files.apply_pins()


def _need_free(path: Path, need: int) -> None:
    path.mkdir(parents=True, exist_ok=True)
    if shutil.disk_usage(path).free < need + FREE_MARGIN_BYTES:
        raise RuntimeError(f"空き容量が足りません（{need // 1024 ** 2} MB が要ります）")


def _commit_pin(cid: str, version: str, data: dict, previous: dict) -> dict | None:
    """採用した版を保存する。前の版（既定か、前に採用した版）を previous に残す。返す: 直前の保存内容（失敗時の復元用）。"""
    pinned = pins.load()
    old = pinned.get(cid)
    pinned[cid] = {"version": version, "data": data, "previous": previous}
    pins.save(pinned)
    return old


def _restore_pin(cid: str, old: dict | None) -> None:
    pinned = pins.load()
    if old:
        pinned[cid] = old
    else:
        pinned.pop(cid, None)
    pins.save(pinned)
    apply_all_pins()


def _reject(cid: str, version: str, verdict: evaluate.Verdict) -> None:
    row = evaluate.record(cid, version, verdict)
    if not verdict.ok:
        raise evaluate.Rejected("評価に落ちたので入れていません: " + "、".join(row["reasons"])[:400])


# ---- 評価の入力と聞き手 ----

async def _asr_audio() -> dict[str, list[tuple[str, Path]]]:
    out = {}
    for lang in ("ja", "en"):
        try:
            out[lang] = await evaluate.reference_audio(lang)
        except evaluate.EvalUnavailable:
            if lang == "ja":
                raise
    return out


async def _listen_ja(wav: bytes, work: Path) -> str:
    if not asr.haas_ready():
        raise evaluate.EvalUnavailable("聞き直す ASR（Haas-ja）が導入されていないため、読み上げを評価できません")
    raw, small = work / f"{uuid.uuid4().hex}.wav", work / f"{uuid.uuid4().hex}-16k.wav"
    raw.write_bytes(wav)
    await evaluate.to_16k(raw, small)
    return await asr.listen("haas", small, work)


async def _measure_tts(text: str, data: bytes, seconds: float, work: Path, *, voice: bool = False) -> evaluate.Sample:
    length, rms = evaluate.wav_stats(data)
    heard = await _listen_ja(data, work) if rms >= evaluate.MIN_RMS else ""
    return evaluate.Sample("ja", text, heard=heard, cer=evaluate.cer(text, heard), seconds=seconds, audio_seconds=length,
                           rms=rms, voice=voice, label=("見本音声つき・" if voice else "") + text[:10])


def _work() -> Path:
    path = data_dir() / "updates" / "speech-eval" / f"work-{uuid.uuid4().hex[:8]}"
    path.mkdir(parents=True, exist_ok=True)
    return path


# ============================================================
# asr-sherpa: sherpa-onnx の venv（PyPI。版ごとの別の venv へ作り、--require-hashes で入れる）
# ============================================================

def _pypi_hashes(package: str, version: str) -> list[str]:
    meta = _u()._get_json(f"https://pypi.org/pypi/{package}/{version}/json", egress.PYPI_HOSTS, 4_000_000)
    found = [str(item["digests"]["sha256"]) for item in meta.get("urls", [])
             if item.get("packagetype") == "bdist_wheel" and re.fullmatch(r"[0-9a-f]{64}", str((item.get("digests") or {}).get("sha256")))]
    if not found:
        raise RuntimeError(f"{package} {version} の配布物の SHA-256 を読み取れません")
    return found


def pypi_wheel_bytes(package: str, version: str) -> int:
    """この OS 用の wheel の大きさ（更新の前に示す取得量）。Linux は x86-64、Mac は Apple シリコン。無ければ 0。"""
    system, machines = ("macosx", ("arm64", "universal2")) if host.name == "macos" else ("manylinux", ("x86_64",))
    meta = _u()._get_json(f"https://pypi.org/pypi/{package}/{version}/json", egress.PYPI_HOSTS, 4_000_000)
    names = [(str(item.get("filename")), int(item.get("size") or 0)) for item in meta.get("urls", [])]
    sizes = [size for name, size in names if system in name and any(machine in name for machine in machines)]
    return max(sizes, default=0)


def _sherpa_engines() -> list[str]:
    return [engine for engine, ready in (("haas", asr.haas_ready), ("parakeet-en", asr.parakeet_ready), ("auto-ja-en", asr.auto_ready)) if ready()]


_ENGINE_LANG = {"haas-v15": "ja", "haas": "ja", "parakeet-en": "en", "auto-ja-en": "ja"}


async def _listen_all(engines: list[str], audio: dict, python: Path | None, overrides: dict[str, Path] | None = None) -> list[evaluate.Sample]:
    samples = []
    for engine in engines:
        lang = _ENGINE_LANG[engine]
        for text, wav in audio.get(lang, []):
            started = time.monotonic()
            heard = await (asr.listen(engine, wav, asr.haas_root(), python, overrides) if overrides
                           else asr.listen(engine, wav, asr.haas_root(), python))
            seconds = time.monotonic() - started
            samples.append(evaluate.Sample(lang, text, heard=heard, cer=evaluate.cer(text, heard), seconds=seconds,
                                           label=f"{engine}・{text[:10]}"))
    return samples


def _sherpa_data(venv: str, packages: tuple[str, ...]) -> dict:
    return {"venv": venv, "packages": list(packages)}


async def apply_sherpa(job=None) -> dict:
    u = _u()
    current = next(item.split("==", 1)[1] for item in asr.HAAS_PACKAGES if item.startswith("sherpa-onnx=="))
    latest = await asyncio.to_thread(u._pypi_version, "sherpa-onnx")
    if u._vkey(latest) <= u._vkey(current):
        return {"status": "current", "before": current, "after": current}
    engines = _sherpa_engines()
    if not engines:
        raise RuntimeError("評価に使える ASR エンジンがありません")
    try:
        audio = await _asr_audio()
    except evaluate.EvalUnavailable as exc:
        raise RuntimeError(str(exc)) from exc
    old_packages, old_venv = asr.HAAS_PACKAGES, asr.HAAS_VENV
    packages = tuple(f"{item.split('==', 1)[0]}=={latest}" if item.startswith("sherpa-onnx") else item for item in old_packages)
    hashes = {item.split("==", 1)[0]: await asyncio.to_thread(_pypi_hashes, *item.split("==", 1)) for item in packages}
    root = asr.haas_root()
    _need_free(root, 600 * 1024 ** 2)
    venv = f"venv-{latest}"
    switched = False
    try:
        if job:
            job.set_progress("sherpa-onnx の新しい版を取得中", 0, 3)
        await asr.build_sherpa_venv(job, venv, packages, hashes)
        if job:
            job.set_progress("現行と新しい版で聞き取りを評価中", 1, 3)
        base = await _listen_all(engines, audio, asr.haas_python())
        try:
            cand = await _listen_all(engines, audio, root / venv / "bin" / "python")
            verdict = evaluate.judge_asr(base, cand)
        except RuntimeError as exc:
            verdict = evaluate.Verdict(False, [f"新しい版が動きません: {str(exc)[:200]}"])
        _reject("asr-sherpa", latest, verdict)
        if job:
            job.set_progress("入れ替えと動作確認", 2, 3)
        async with asr._haas_gate:
            old = _commit_pin("asr-sherpa", latest, _sherpa_data(venv, packages),
                              {"version": current, "data": _sherpa_data(old_venv, old_packages)})
            apply_all_pins()
            switched = True
            try:
                for engine in engines:
                    await asr.smoke_sherpa(engine, root)
            except Exception as exc:  # noqa: BLE001 - どの失敗も元へ戻す
                _restore_pin("asr-sherpa", old)
                switched = False
                raise RuntimeError(f"更新後の動作確認に失敗したので元の版へ戻しました（{str(exc)[:200]}）") from exc
        _prune_sherpa(root)
        return {"status": "updated", "before": current, "after": latest}
    finally:
        if not switched:
            shutil.rmtree(root / venv, ignore_errors=True)
            asr.sherpa_marker(venv).unlink(missing_ok=True)


def _prune_sherpa(root: Path) -> None:
    keep = {asr._RUNTIME_DEFAULTS["venv"], asr.HAAS_VENV}
    previous = (pins.load().get("asr-sherpa") or {}).get("previous")
    if previous:
        keep.add(str(previous["data"].get("venv")))
    for path in root.glob("venv-*"):
        if path.is_dir() and path.name not in keep:
            shutil.rmtree(path, ignore_errors=True)
            asr.sherpa_marker(path.name).unlink(missing_ok=True)


async def rollback_sherpa() -> dict:
    return await _rollback_release("asr-sherpa", _sherpa_ok, _sherpa_smoke, asr._haas_gate)


def _sherpa_ok(previous: dict) -> bool:
    venv = str(previous["data"].get("venv"))
    packages = ",".join(previous["data"].get("packages") or [])
    marker = asr.sherpa_marker(venv)
    return (asr.haas_root() / venv / "bin" / "python").is_file() and marker.is_file() and marker.read_text().strip() == packages


async def _sherpa_smoke() -> None:
    for engine in _sherpa_engines():
        await asr.smoke_sherpa(engine, asr.haas_root())


# ============================================================
# asr-whisper: whisper.cpp（GitHub のタグ。ソースをビルドし、版ごとの置き場所 v<版>/ へ置く）
# ============================================================

def github_commit(repo: str, tag: str) -> str:
    """タグの指すコミット（注釈つきタグは 1 段たどる）。ビルドで取得したものとの照合に使う。"""
    u = _u()
    ref = u._get_json(f"https://api.github.com/repos/{repo}/git/ref/tags/{tag}", egress.GITHUB_API, 1_000_000)
    obj = ref.get("object") or {}
    if obj.get("type") == "tag":
        obj = (u._get_json(f"https://api.github.com/repos/{repo}/git/tags/{obj.get('sha')}", egress.GITHUB_API, 1_000_000)).get("object") or {}
    sha = str(obj.get("sha") or "")
    if not re.fullmatch(r"[0-9a-f]{40}", sha):
        raise RuntimeError(f"{repo} のタグ {tag} の指すコミットを読み取れません")
    return sha


async def _whisper_listen(binary: Path, model: Path, samples_in: list[tuple[str, str, Path]], work: Path) -> list[evaluate.Sample]:
    out = []
    for lang, text, wav in samples_in:
        base = work / uuid.uuid4().hex
        started = time.monotonic()
        code, diagnostics = await asr._exec_capture(str(binary), "-m", str(model), "-f", str(wav), "-l", lang, "-nt", "-np", "-otxt",
                                                    "-of", str(base), *asr.speed_args(wav.stat().st_size), cwd=work, timeout=300)
        seconds = time.monotonic() - started
        txt = base.with_suffix(".txt")
        if code != 0 or not txt.is_file():
            raise RuntimeError(f"whisper が終了コード {code} で失敗しました")
        heard = asr.clean_transcript(txt.read_text(encoding="utf-8", errors="replace"))
        out.append(evaluate.Sample(lang, text, heard=heard, cer=evaluate.cer(text, heard), seconds=seconds, label=f"{lang}・{text[:10]}"))
    return out


def _link_or_copy(source: Path, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    target.unlink(missing_ok=True)
    try:
        os.link(source, target)      # 同じディスクなら増えない（1.6 GB のモデルを二重に持たない）
    except OSError:
        shutil.copy2(source, target)


async def apply_whisper(job=None) -> dict:
    u = _u()
    current = asr.WHISPER_VERSION
    tag = await asyncio.to_thread(u._github_tag, "ggml-org/whisper.cpp")
    if u._vkey(tag) <= u._vkey(current):
        return {"status": "current", "before": current, "after": current}
    if not re.fullmatch(r"v[0-9]+(\.[0-9]+){1,3}", tag):
        raise RuntimeError("最新のタグの形が想定と違います")
    try:
        audio = await _asr_audio()
    except evaluate.EvalUnavailable as exc:
        raise RuntimeError(str(exc)) from exc
    commit = await asyncio.to_thread(github_commit, "ggml-org/whisper.cpp", tag)
    old_root = asr.runtime_root()
    if not asr.whisper_ready():
        raise RuntimeError("現行の whisper.cpp が使える状態ではありません")
    _need_free(old_root, 1536 * 1024 ** 2)
    old_binary, old_model, old_bytes = asr.binary_path(), asr.model_path(), asr.MODEL_BYTES
    new_root = asr.runtime_root(tag)
    switched = False
    work = _work()
    try:
        await asr.build_whisper(job, tag, commit)
        if job:
            job.set_progress("モデルを引き継ぎ・検証中", 2, 4)
        new_model = asr.model_path(tag)
        await asyncio.to_thread(_link_or_copy, old_model, new_model)
        digest = await asyncio.to_thread(supertonic._sha256, new_model)
        if new_model.stat().st_size != old_bytes or digest != asr.MODEL_SHA256:
            raise RuntimeError("引き継いだモデルの SHA-256 が一致しません")
        if not asr._binary_ready(tag):
            raise RuntimeError("ビルドした whisper-cli を確認できません")
        if job:
            job.set_progress("現行と新しい版で聞き取りを評価中", 3, 4)
        inputs = [(lang, text, wav) for lang, rows in audio.items() for text, wav in rows]
        base = await _whisper_listen(old_binary, old_model, inputs, work)
        try:
            cand = await _whisper_listen(asr.binary_path(tag), new_model, inputs, work)
            verdict = evaluate.judge_asr(base, cand)
        except RuntimeError as exc:
            verdict = evaluate.Verdict(False, [f"新しい版が動きません: {str(exc)[:200]}"])
        _reject("asr-whisper", tag, verdict)
        old = _commit_pin("asr-whisper", tag, {"commit": commit}, {"version": current, "data": {"default": current == asr._RUNTIME_DEFAULTS["whisper"]}})
        apply_all_pins()
        switched = True
        if not asr.whisper_ready():
            _restore_pin("asr-whisper", old)
            switched = False
            raise RuntimeError("更新後の確認に失敗したので元の版へ戻しました（whisper.cpp を使える状態ではありません）")
        _prune_whisper()
        return {"status": "updated", "before": current, "after": tag}
    finally:
        shutil.rmtree(work, ignore_errors=True)
        if not switched:
            shutil.rmtree(new_root, ignore_errors=True)


def _prune_whisper() -> None:
    keep = {asr._RUNTIME_DEFAULTS["whisper"], asr.WHISPER_VERSION}
    previous = (pins.load().get("asr-whisper") or {}).get("previous")
    if previous:
        keep.add(str(previous["version"]))
    base = data_dir() / "runtimes" / "whisper.cpp"
    for path in base.glob("v*"):
        if path.is_dir() and path.name not in keep:
            shutil.rmtree(path, ignore_errors=True)


async def rollback_whisper() -> dict:
    return await _rollback_release("asr-whisper", _whisper_ok, None, None)


def _whisper_ok(previous: dict) -> bool:
    version = str(previous["version"])
    return asr._binary_ready(version) and asr.model_path(version).is_file()


# ============================================================
# tts-irodori-cpu: 署名つきの実行ファイル（GitHub Release）と GGUF モデル（Hugging Face）
# ============================================================

def _release(repo: str) -> dict:
    meta = _u()._get_json(f"https://api.github.com/repos/{repo}/releases/latest", egress.GITHUB_API, 2_000_000)
    assets = {}
    for item in meta.get("assets", []):
        digest = str(item.get("digest") or "").removeprefix("sha256:")
        if re.fullmatch(r"[0-9a-f]{64}", digest) and isinstance(item.get("size"), int):
            assets[str(item["name"])] = (int(item["size"]), digest)
    return {"tag": str(meta.get("tag_name") or ""), "assets": assets}


def irodori_cpu_plan() -> dict:
    """更新の計画（読むだけ）: 新しい版のタグ・配布物の大きさ・モデルの更新の有無。確認と更新の両方が使う。"""
    u = _u()
    release = _release("nyosegawa/irodori-cpu")
    tag = release["tag"]
    if not u._vkey(tag):
        raise RuntimeError("irodori-cpu の最新の Release タグを読み取れません")
    version = tag.lstrip("v")
    package = irodori_native.package_name(version)
    model = u.hf_diff(irodori_native.MODEL_REPO, irodori_native.REVISION,
                      {irodori_native.MODEL: (irodori_native.MODEL_SIZE, irodori_native.MODEL_HASH)})
    names = (f"{package}.tar.gz", "SHA256SUMS", "SHA256SUMS.sig")
    newer = u._vkey(tag) > u._vkey(irodori_native.VERSION)
    if newer and not all(name in release["assets"] for name in names):
        raise RuntimeError("Release に想定の配布物（この機種用の tar・SHA256SUMS・署名）がありません")
    model_changed = bool(model["changed"]) and not model["missing"]
    return {"tag": tag, "version": version, "package": package, "names": names, "assets": release["assets"], "newer": newer,
            "model": model, "model_changed": model_changed,
            "bytes": (sum(release["assets"][n][0] for n in names) if newer else 0) + (model["bytes"] if model_changed else 0)}


async def _irodori_cpu_samples(exe: Path, model: Path, work: Path, with_voice: bool) -> list[evaluate.Sample]:
    samples = []
    jobs_ = [(text, False) for text in evaluate.SENTENCES["ja"]] + ([(evaluate.SENTENCES["ja"][0], True)] if with_voice else [])
    for text, voice in jobs_:
        async with irodori_native._gate:
            started = time.monotonic()
            data = await irodori_native._speak(text, 1.0, 4, "", voice, exe=exe, model=model)
            seconds = time.monotonic() - started
        samples.append(await _measure_tts(text, data, seconds, work, voice=voice))
    return samples


async def apply_irodori_cpu(job=None) -> dict:
    u = _u()
    plan = await asyncio.to_thread(irodori_cpu_plan)
    if not plan["newer"] and not plan["model_changed"]:
        return {"status": "current", "before": f"v{irodori_native.VERSION}", "after": f"v{irodori_native.VERSION}"}
    if not irodori_native.ready():
        raise RuntimeError("irodori-cpu が使える状態ではありません")
    r = irodori_native.root()
    _need_free(r, plan["bytes"] + 64 * 1024 ** 2)
    old = {"version": irodori_native.VERSION, "binary": irodori_native.binary(), "model": irodori_native.model_file()}
    new_version = plan["version"] if plan["newer"] else irodori_native.VERSION
    new_binary = r / f"{irodori_native.ENGINE_ID}-{new_version}" if plan["newer"] else irodori_native.binary()
    model_info = plan["model"]
    new_revision = model_info["latest"] if plan["model_changed"] else irodori_native.REVISION
    new_model = (r / f"{new_revision[:8]}-{irodori_native.MODEL}") if plan["model_changed"] else irodori_native.model_file()
    created: list[Path] = []
    switched = False
    work = _work()
    try:
        artifacts = dict(irodori_native.ARTIFACTS)
        binary_size, binary_hash = irodori_native.BINARY_SIZE, irodori_native.BINARY_HASH
        if plan["newer"]:
            if job:
                job.set_progress("署名つきの新しい実行ファイルを取得・検証中", 0, 4)
            with tempfile.TemporaryDirectory(dir=r) as tmp:
                stage = Path(tmp)
                base = f"https://github.com/nyosegawa/irodori-cpu/releases/download/{plan['tag']}"
                async with egress.pinned_client(egress.GITHUB_DOWNLOAD, timeout=60) as client:
                    for name in plan["names"]:
                        size, digest = plan["assets"][name]
                        await supertonic._download(client, f"{base}/{name}", stage / name, size, digest, r, lambda _: None)
                sums = (stage / "SHA256SUMS").read_bytes()
                await irodori_native.verify_signature(stage, sums)       # 鍵はコードに固定したもの。更新でも変えない
                archive = plan["names"][0]
                if irodori_native.signed_hashes(sums).get(archive) != plan["assets"][archive][1]:
                    raise RuntimeError("リリースの公開ハッシュと署名内容が一致しません")
                staged = stage / irodori_native.ENGINE_ID
                binary_hash = await asyncio.to_thread(irodori_native._extract, stage / archive, staged, plan["package"], None, None)
                binary_size = staged.stat().st_size
                staged.replace(new_binary)
                created.append(new_binary)
                artifacts = {name: [plan["assets"][name][0], plan["assets"][name][1]] for name in plan["names"]}
        if plan["model_changed"]:
            if job:
                job.set_progress("GGUF モデルを取得・検証中", 1, 4)
            size, digest, _lfs = model_info["entries"][irodori_native.MODEL]
            async with egress.pinned_client(egress.HF_HOSTS, timeout=120) as client:
                url = f"https://huggingface.co/{irodori_native.MODEL_REPO}/resolve/{new_revision}/{irodori_native.MODEL}"
                await supertonic._download(client, url, new_model, size, digest, r, lambda _: None)
            created.append(new_model)
            model_size, model_hash = size, digest
        else:
            model_size, model_hash = irodori_native.MODEL_SIZE, irodori_native.MODEL_HASH
        if job:
            job.set_progress("現行と新しい版で読み上げを評価中", 2, 4)
        voice = irodori_native.reference().is_file()
        try:
            base_samples = await _irodori_cpu_samples(old["binary"], old["model"], work, voice)
        except evaluate.EvalUnavailable as exc:
            raise RuntimeError(str(exc)) from exc
        try:
            cand_samples = await _irodori_cpu_samples(new_binary, new_model, work, voice)
            verdict = evaluate.judge_tts(base_samples, cand_samples)
        except RuntimeError as exc:
            note = "（登録した見本音声が新しい版で使えない可能性があります。見本音声を作り直すと使えることがあります）" if voice else ""
            verdict = evaluate.Verdict(False, [f"新しい版が動きません: {str(exc)[:200]}{note}"])
        _reject("tts-irodori-cpu", plan["tag"] if plan["newer"] else new_revision[:8], verdict)
        if job:
            job.set_progress("入れ替えと動作確認", 3, 4)
        data = {"tool": new_version, "artifacts": artifacts, "binary_size": binary_size, "binary_hash": binary_hash,
                "model": {"revision": new_revision, "size": model_size, "sha256": model_hash}}
        previous = {"version": f"v{old['version']}", "data": _irodori_cpu_current_data()}
        async with irodori_native._gate:
            old_pin = _commit_pin("tts-irodori-cpu", f"v{new_version}" + ("" if not plan["model_changed"] else f"+{new_revision[:8]}"), data, previous)
            apply_all_pins()
            switched = True
            try:
                irodori_native._marker().touch()
                if not irodori_native.ready():
                    raise RuntimeError("ファイルの大きさが想定と違います")
                await irodori_native._speak("こんにちは。", 1, 4, "", False)
            except Exception as exc:  # noqa: BLE001 - どの失敗も元へ戻す
                irodori_native._marker().unlink(missing_ok=True)
                _restore_pin("tts-irodori-cpu", old_pin)
                switched = False
                raise RuntimeError(f"更新後の動作確認に失敗したので元の版へ戻しました（{str(exc)[:200]}）") from exc
        _prune_irodori_cpu(r)
        return {"status": "updated", "before": f"v{old['version']}", "after": f"v{new_version}" + (f"（モデル {new_revision[:8]}）" if plan["model_changed"] else "")}
    finally:
        shutil.rmtree(work, ignore_errors=True)
        if not switched:
            for path in created:
                path.unlink(missing_ok=True)


def _irodori_cpu_current_data() -> dict:
    """いまの固定値（既定または採用済み）を、前の版として残す形にする。"""
    return {"tool": irodori_native.VERSION, "artifacts": {k: list(v) for k, v in irodori_native.ARTIFACTS.items()},
            "binary_size": irodori_native.BINARY_SIZE, "binary_hash": irodori_native.BINARY_HASH,
            "model": {"revision": irodori_native.REVISION, "size": irodori_native.MODEL_SIZE, "sha256": irodori_native.MODEL_HASH}}


def _prune_irodori_cpu(r: Path) -> None:
    keep = {irodori_native.BINARY_NAME, irodori_native.MODEL_FILE, irodori_native._DEFAULTS["BINARY_NAME"], irodori_native._DEFAULTS["MODEL_FILE"]}
    previous = (pins.load().get("tts-irodori-cpu") or {}).get("previous")
    if previous:
        data = previous["data"]
        keep.add(f"{irodori_native.ENGINE_ID}-{data.get('tool')}")
        if isinstance(data.get("model"), dict):
            keep.add(f"{str(data['model'].get('revision'))[:8]}-{irodori_native.MODEL}")
    for path in list(r.glob(f"{irodori_native.ENGINE_ID}-*")) + list(r.glob(f"*-{irodori_native.MODEL}")):
        if path.is_file() and path.name not in keep:
            path.unlink(missing_ok=True)


async def rollback_irodori_cpu() -> dict:
    return await _rollback_release("tts-irodori-cpu", _irodori_cpu_ok, _irodori_cpu_smoke, irodori_native._gate)


def _irodori_cpu_ok(previous: dict) -> bool:
    data = previous["data"]
    r = irodori_native.root()
    model = data.get("model") or {}
    binary = r / (irodori_native._DEFAULTS["BINARY_NAME"] if data.get("tool") == irodori_native._DEFAULTS["VERSION"] else f"{irodori_native.ENGINE_ID}-{data.get('tool')}")
    file = irodori_native._DEFAULTS["MODEL_FILE"] if model.get("revision") == irodori_native._DEFAULTS["REVISION"] else f"{str(model.get('revision'))[:8]}-{irodori_native.MODEL}"
    return binary.is_file() and (r / file).is_file()


async def _irodori_cpu_smoke() -> None:
    irodori_native._marker().touch()
    if not irodori_native.ready():
        raise RuntimeError("ファイルの大きさが想定と違います")
    await irodori_native._speak("こんにちは。", 1, 4, "", False)


# ============================================================
# tts-irodori-mf: Hugging Face のモデル群（3 リポジトリ）。コード（git の SOURCE）と venv は固定のまま
# ============================================================

def _mf_folder(repo: str, revision: str) -> Path:
    r = irodori.root()
    return r / "model" if repo == irodori.MODEL else r / "hf/hub" / ("models--" + repo.replace("/", "--")) / "snapshots" / revision


def _mf_ref(repo: str) -> Path:
    return irodori.root() / "hf/hub" / ("models--" + repo.replace("/", "--")) / "refs/main"


def _mf_repos_data(table: dict) -> list[dict]:
    return [{"repo": repo, "revision": revision, "files": {name: list(item) for name, item in files.items()}}
            for (repo, revision), files in table.items()]


async def apply_irodori_mf(job=None) -> dict:
    u = _u()
    r = irodori.root()
    if not irodori.ready():
        raise RuntimeError("Irodori-MF が使える状態ではありません")
    old_table = {key: dict(files) for key, files in irodori_files.FILES.items()}
    plan = []
    for (repo, revision), files in old_table.items():
        diff = await asyncio.to_thread(u.hf_diff, repo, revision, files)
        if diff["missing"]:
            raise RuntimeError(f"最新の版に無いファイルがあるため更新しません: {repo} {', '.join(diff['missing'])}")
        plan.append((repo, revision, files, diff))
    changed = [item for item in plan if item[3]["changed"]]
    if not changed:
        return {"status": "current", "before": irodori_files.REVISION[:8], "after": irodori_files.REVISION[:8]}
    label = plan[0][3]["latest"][:8]
    wanted = {repo: [name for name, (size, _s, lfs) in diff["entries"].items() if name in diff["changed"] or (not lfs and size <= u.SMALL_FILE_BYTES)]
              for repo, _rev, _f, diff in changed}
    need = sum(diff["entries"][name][0] for repo, _rev, _f, diff in changed for name in wanted[repo])
    _need_free(r, need * 2)
    view = r / ".update-next"
    shutil.rmtree(view, ignore_errors=True)
    (view / "hf/hub").mkdir(parents=True)
    (view / "mf").symlink_to(r / "mf")
    model_changed = any(repo == irodori.MODEL for repo, *_ in changed)
    new_table: dict[tuple[str, str], dict] = {}
    done = 0

    def advance(count: int) -> None:
        nonlocal done
        done += count
        if job:
            job.set_progress("Irodori-MF の新しいモデルを取得中", done, need)

    try:
        if not model_changed:
            (view / "model").symlink_to(r / "model")
        for repo, revision, files, diff in plan:
            cache = view / "hf/hub" / ("models--" + repo.replace("/", "--"))
            if not diff["changed"]:
                new_table[(repo, revision)] = files
                if repo != irodori.MODEL:
                    cache.symlink_to(r / "hf/hub" / ("models--" + repo.replace("/", "--")))
                continue
            latest = diff["latest"]
            folder = view / "model" if repo == irodori.MODEL else cache / "snapshots" / latest
            table = {}
            for name, (size, sha) in files.items():
                target = folder / name
                target.parent.mkdir(parents=True, exist_ok=True)
                if name in wanted[repo]:
                    new_size, new_sha, _lfs = diff["entries"][name]
                    table[name] = [new_size, await asr._download(f"https://huggingface.co/{repo}/resolve/{latest}/{name}",
                                                                   target, new_size, new_sha, r, advance)]
                else:
                    await asyncio.to_thread(_link_or_copy, _mf_folder(repo, revision) / name, target)
                    table[name] = [size, sha]
            new_table[(repo, latest)] = {name: tuple(item) for name, item in table.items()}
            if repo != irodori.MODEL:
                (cache / "refs").mkdir(parents=True, exist_ok=True)
                (cache / "refs/main").write_text(latest)
        if job:
            job.set_progress("現行と新しいモデルで読み上げを評価中", 0, 1)
        verdict = await _eval_mf(view)
        _reject("tts-irodori-mf", label, verdict)
        if job:
            job.set_progress("入れ替えと動作確認", 0, 1)
        new_revision = next(key[1] for key in new_table if key[0] == irodori.MODEL)
        async with irodori._gate:
            await irodori._stop()
            undo = _mf_place(r, view, changed, model_changed, new_table)
            old_pin = _commit_pin("tts-irodori-mf", new_revision[:8], {"repos": _mf_repos_data(new_table)},
                                  {"version": irodori_files.REVISION[:8], "data": {"repos": _mf_repos_data(old_table)}})
            apply_all_pins()
            try:
                (r / f"verified-{irodori.SOURCE}-{irodori_files.REVISION}").touch()
                if not irodori.ready():
                    raise RuntimeError("ファイルの大きさが想定と違います")
                await irodori._generate("こんにちは。", 1, 4, "", False)
                await irodori._stop()
            except Exception as exc:  # noqa: BLE001 - どの失敗も元へ戻す
                await irodori._stop()
                (r / f"verified-{irodori.SOURCE}-{irodori_files.REVISION}").unlink(missing_ok=True)
                undo()
                _restore_pin("tts-irodori-mf", old_pin)
                raise RuntimeError(f"更新後の動作確認に失敗したので元の版へ戻しました（{str(exc)[:200]}）") from exc
        return {"status": "updated", "before": next(k[1] for k in old_table if k[0] == irodori.MODEL)[:8], "after": new_revision[:8]}
    finally:
        shutil.rmtree(view, ignore_errors=True)


def _mf_place(r: Path, view: Path, changed: list, model_changed: bool, new_table: dict):
    """新しいモデルを本番の置き場所へ入れる（門の中で）。前のモデル本体は model-prev へ、前のスナップショットはそのまま残す。
    返す: 元へ戻す関数。"""
    undo_steps: list = []
    prev = r / "model-prev"
    if model_changed:
        shutil.rmtree(prev, ignore_errors=True)
        (r / "model").replace(prev)
        (view / "model").replace(r / "model")
        undo_steps.append(lambda: ((r / "model").replace(view / "model"), prev.replace(r / "model")))
    for repo, _rev, _files, diff in changed:
        if repo == irodori.MODEL:
            continue
        latest = diff["latest"]
        dest = r / "hf/hub" / ("models--" + repo.replace("/", "--")) / "snapshots" / latest
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.rmtree(dest, ignore_errors=True)
        (view / "hf/hub" / ("models--" + repo.replace("/", "--")) / "snapshots" / latest).replace(dest)
        ref = _mf_ref(repo)
        old_ref = ref.read_text() if ref.is_file() else None
        ref.parent.mkdir(parents=True, exist_ok=True)
        ref.write_text(latest)
        undo_steps.append(lambda ref=ref, old_ref=old_ref: ref.write_text(old_ref) if old_ref is not None else ref.unlink(missing_ok=True))

    def undo() -> None:
        for step in reversed(undo_steps):
            try:
                step()
            except OSError:
                logger.exception("Irodori-MF の入れ替えを戻せませんでした")

    return undo


async def _eval_mf(view: Path) -> evaluate.Verdict:
    r = irodori.root()
    texts = list(evaluate.SENTENCES["ja"])
    work = _work()
    try:
        async with irodori._gate:
            await irodori._stop()      # 待機中の worker のモデルを手放す（評価で 2 つ読み込むので、メモリを倍にしない）
            base_load, base_out = await irodori.evaluate_synthesize(texts, cwd=r, hf=r / "hf")
        try:
            async with irodori._gate:
                cand_load, cand_out = await irodori.evaluate_synthesize(texts, cwd=view, hf=view / "hf")
        except Exception as exc:  # noqa: BLE001 - 新しいモデルが動かないのも「落ちた」評価
            return evaluate.Verdict(False, [f"新しいモデルが動きません: {str(exc)[:200]}"])
        base = [await _measure_tts(t, data, sec, work) for t, (data, sec) in zip(texts, base_out, strict=True)]
        cand = [await _measure_tts(t, data, sec, work) for t, (data, sec) in zip(texts, cand_out, strict=True)]
        return evaluate.judge_tts(base, cand, base_load=base_load, cand_load=cand_load)
    except evaluate.EvalUnavailable as exc:
        raise RuntimeError(str(exc)) from exc
    finally:
        shutil.rmtree(work, ignore_errors=True)


async def rollback_irodori_mf() -> dict:
    r = irodori.root()
    entry = pins.load().get("tts-irodori-mf")
    previous = entry.get("previous") if entry else None
    if not previous:
        raise RuntimeError("戻せる前の版がありません")
    old_table = {(row["repo"], row["revision"]): {n: tuple(i) for n, i in row["files"].items()} for row in previous["data"]["repos"]}
    now_table = {key: dict(files) for key, files in irodori_files.FILES.items()}
    flips = [(repo, rev) for (repo, rev) in old_table if (repo, rev) not in now_table]
    for repo, rev in flips:
        if not _mf_folder(repo, rev).is_dir() and not (repo == irodori.MODEL and (r / "model-prev").is_dir()):
            raise RuntimeError("前の版のファイルが残っていません")
    async with irodori._gate:
        await irodori._stop()
        steps: list = []
        try:
            for repo, rev in flips:
                if repo == irodori.MODEL:
                    keep = r / "model-undo"
                    shutil.rmtree(keep, ignore_errors=True)
                    (r / "model").replace(keep)
                    (r / "model-prev").replace(r / "model")
                    steps.append(lambda keep=keep: ((r / "model").replace(r / "model-prev"), keep.replace(r / "model")))
                else:
                    ref = _mf_ref(repo)
                    old_ref = ref.read_text() if ref.is_file() else None
                    ref.write_text(rev)
                    steps.append(lambda ref=ref, old_ref=old_ref: ref.write_text(old_ref or ""))
            pinned = pins.load()
            current_pin = pinned[ "tts-irodori-mf"]
            if all(key in irodori_files._DEFAULT_FILES for key in old_table):
                pinned.pop("tts-irodori-mf")
            else:
                pinned["tts-irodori-mf"] = {"version": previous["version"], "data": previous["data"]}
            pins.save(pinned)
            apply_all_pins()
            try:
                (r / f"verified-{irodori.SOURCE}-{irodori_files.REVISION}").touch()
                if not irodori.ready():
                    raise RuntimeError("ファイルの大きさが想定と違います")
                await irodori._generate("こんにちは。", 1, 4, "", False)
                await irodori._stop()
            except Exception as exc:  # noqa: BLE001
                await irodori._stop()
                for step in reversed(steps):
                    step()
                restored = pins.load()
                restored["tts-irodori-mf"] = current_pin
                pins.save(restored)
                apply_all_pins()
                raise RuntimeError(f"前の版の動作確認に失敗したので取り消しました（{str(exc)[:200]}）") from exc
        finally:
            shutil.rmtree(r / "model-undo", ignore_errors=True)
    return {"status": "rolled_back"}


# ============================================================
# 共通の巻き戻し（実行部品。印を前の版へ向けるだけ）
# ============================================================

async def _rollback_release(cid: str, files_ok, smoke, gate) -> dict:
    entry = pins.load().get(cid)
    previous = entry.get("previous") if entry else None
    if not previous or "version" not in previous:
        raise RuntimeError("戻せる前の版がありません")
    if not files_ok(previous):
        raise RuntimeError("前の版のファイルが残っていません")

    async def switch() -> None:
        pinned = pins.load()
        current_pin = pinned[cid]
        if _is_default_data(cid, previous):
            pinned.pop(cid)
        else:
            pinned[cid] = {"version": previous["version"], "data": previous["data"]}
        pins.save(pinned)
        apply_all_pins()
        try:
            if smoke:
                await smoke()
            elif cid == "asr-whisper" and not asr.whisper_ready():
                raise RuntimeError("whisper.cpp を使える状態ではありません")
        except Exception as exc:  # noqa: BLE001
            restored = pins.load()
            restored[cid] = current_pin
            pins.save(restored)
            apply_all_pins()
            raise RuntimeError(f"前の版の動作確認に失敗したので取り消しました（{str(exc)[:200]}）") from exc

    if gate is not None:
        async with gate:
            await switch()
    else:
        await switch()
    return {"status": "rolled_back"}


def _is_default_data(cid: str, previous: dict) -> bool:
    data = previous["data"]
    if cid == "asr-sherpa":
        return data.get("venv") == asr._RUNTIME_DEFAULTS["venv"]
    if cid == "asr-whisper":
        return previous["version"] == asr._RUNTIME_DEFAULTS["whisper"]
    if cid == "tts-irodori-cpu":
        return data.get("tool") == irodori_native._DEFAULTS["VERSION"] and (data.get("model") or {}).get("revision") == irodori_native._DEFAULTS["REVISION"]
    return False


APPLY = {"asr-sherpa": apply_sherpa, "asr-whisper": apply_whisper, "tts-irodori-cpu": apply_irodori_cpu, "tts-irodori-mf": apply_irodori_mf}
ROLLBACK = {"asr-sherpa": rollback_sherpa, "asr-whisper": rollback_whisper, "tts-irodori-cpu": rollback_irodori_cpu,
            "tts-irodori-mf": rollback_irodori_mf}
