"""ASR・TTS の「更新の確認」「更新」「自動更新」（Models の TTS / ASR タブ）。

2026-12-18 利用者「Models にある ASR と TTS の更新機能と自動更新機能を追加して」。

音声のモデルは、コードに書いた版（Hugging Face のコミット・GitHub のタグ・PyPI の版）とサイズ・SHA-256 で固定している。
そのため「更新」は、上流に新しい版があるかを確かめ（読むだけの問い合わせ）、取り込めるものは **別の場所へ取って検証し、
動かして確かめてから入れ替え、動かなければ自動で元に戻す**。入れ替えるのは版の表（`speech/pins.py` の上書き）と
ファイルだけで、動いている推論は止めず、取得が済んでから切り替える。

部品（Component）ごとの更新の元と、更新の扱い（2026-12-18 実物で確かめた）:
  asr-haas / asr-parakeet / asr-lid   Hugging Face のリポジトリ（コミットとファイルの LFS oid）  確認も更新もできる
  asr-sherpa                          PyPI の sherpa-onnx（版ごとの別の venv へ --require-hashes で入れる）  確認も更新もできる（評価つき）
  asr-whisper                         GitHub の whisper.cpp のタグ（ソースをビルド。タグの指すコミットと照合） 確認も更新もできる（評価つき）
  tts-irodori-mf                      HF のモデル群（コードと venv は固定のまま）                          確認も更新もできる（評価つき）
  tts-irodori-cpu                     GitHub Release（署名つき）+ HF の GGUF                               確認も更新もできる（評価つき）
  tts-supertonic-3                    上流は archived。保管庫が唯一の入手元                        確認も更新もしない（保管庫を消さない・上書きしない）
実行部品（上の 4 つ。`speech/engine_updates.py`）は、現行と新しい版に同じ入力を通す評価（`speech/evaluate.py`）に合格したときだけ切り替える。
Supertonic 3 は「確認のみ」で、更新の印も出さない。

自動更新は本体の自動更新・オプション機能の自動更新と同じ判断（`maintenance.auto_update.busy_reasons`）: 使われていない間
（推論・Job・OpenCode・Add-on の GPU）だけ始め、使われていれば待つ。1 日 1 回、決めた時刻を過ぎたら。"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import shutil
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from app.config import data_dir
from app.features.auto_update import _read, _write, due, valid_time
from app.models_mgmt import successors
from app.platforms import host
from app.speech import engine_updates, evaluate, irodori, irodori_files, irodori_native, pins, settings, supertonic
from app.web_collector import egress, github_api
from app.workflows import asr

logger = logging.getLogger("control_deck.speech.updates")

JOB_KIND = "speech.update"
DEFAULTS = {"enabled": False, "time": "04:30"}
CHECK_MAX_AGE = 24 * 3600.0          # 画面の印のための確認は 1 日に 1 回（自動更新が切でも）
SMALL_FILE_BYTES = 5 * 1024 * 1024   # LFS でない小さなファイルは、同じサイズでも中身が変わりうるので更新のとき取り直して照合する
FREE_MARGIN_BYTES = 1024 ** 3
_HF_API = "https://huggingface.co/api/models/"
_HEADERS = {"User-Agent": "ControlDeck-SpeechUpdate", "Accept": "application/json"}
_apply_lock = asyncio.Lock()


@dataclass(frozen=True)
class Component:
    id: str
    label: str
    kind: str                  # "asr" | "tts"
    engines: tuple[str, ...]   # この部品を使うエンジン（画面の行に印を付ける）
    source: str                # 表示用: 更新の元
    apply: bool                # ボタンで更新できるか（False は確認だけ）
    installed: Callable[[], bool]


COMPONENTS: tuple[Component, ...] = (
    Component("asr-haas", "Haas-ja のモデル", "asr", ("haas", "auto-ja-en"), "Hugging Face", True, lambda: asr.haas_ready()),
    Component("asr-parakeet", "Parakeet のモデル", "asr", ("parakeet-en", "auto-ja-en"), "Hugging Face", True, lambda: asr.parakeet_ready()),
    Component("asr-lid", "言語判定モデル（Whisper tiny）", "asr", ("auto-ja-en",), "Hugging Face", True, lambda: asr.lid_ready()),
    Component("asr-sherpa", "sherpa-onnx（ASR の実行環境）", "asr", ("haas", "parakeet-en", "auto-ja-en"), "PyPI", True, lambda: asr.sherpa_ready()),
    Component("asr-whisper", "whisper.cpp とモデル", "asr", ("whisper",), "GitHub・Hugging Face", True, lambda: asr.whisper_ready()),
    Component("tts-irodori-mf", "Irodori-TTS（MF）のモデル群", "tts", ("irodori-mf",), "Hugging Face", True, lambda: irodori.ready()),
    Component("tts-irodori-cpu", "irodori-cpu とモデル", "tts", ("irodori-cpu",), "GitHub・Hugging Face", True, lambda: irodori_native.ready()),
    Component("tts-supertonic-3", "Supertonic 3", "tts", ("supertonic-3",), "上流は開発終了（保管庫のみ）", False, lambda: supertonic.ready()),
)
COMPONENTS = tuple(c for c in COMPONENTS if any(e in settings.ASR_ENGINES + settings.TTS_ENGINES for e in c.engines))
BY_ID = {item.id: item for item in COMPONENTS}


# ---- 上流の問い合わせ（読むだけ。出口は egress.pinned_get_sync の固定ホスト） ----

def _get_json(url: str, hosts: tuple[str, ...], limit: int = 4_000_000):
    try:
        return json.loads(github_api.get_sync(url, hosts=hosts, limit=limit, headers=_HEADERS))   # api.github.com 以外は pinned_get_sync と同じ
    except (OSError, ValueError, egress.EgressRejected) as exc:
        raise RuntimeError(github_api.note(exc) or f"{url.split('/')[2]} へ問い合わせできません（{type(exc).__name__}）") from exc


def _vkey(tag: str) -> tuple[int, ...]:
    return tuple(int(part) for part in re.findall(r"\d+", tag))


def hf_diff(repo: str, pinned_revision: str | None, files: dict[str, tuple]) -> dict:
    """固定のファイル表と、リポジトリの最新を比べる。LFS のファイルは oid（= SHA-256）とサイズで、そうでないものはサイズで比べる。
    返す: latest（最新のコミット）・changed（変わった名前）・missing（最新に無い名前）・bytes（変わった分の大きさ）・
    entries（最新の名前 → (サイズ, sha256 または空, LFS か)）。"""
    info = _get_json(f"{_HF_API}{repo}", egress.HF_HOSTS)
    latest = str(info.get("sha") or "")
    if not re.fullmatch(r"[0-9a-f]{40}", latest):
        raise RuntimeError(f"{repo} の最新のコミットを読み取れません")
    result = {"repo": repo, "latest": latest, "changed": [], "missing": [], "bytes": 0, "entries": {}}
    if pinned_revision == latest:
        return result
    tree = _get_json(f"{_HF_API}{repo}/tree/{latest}?recursive=true", egress.HF_HOSTS)
    index = {row["path"]: row for row in tree if isinstance(row, dict) and row.get("type") == "file"}
    for name, (size, sha) in files.items():
        row = index.get(name)
        if row is None:
            result["missing"].append(name)
            continue
        lfs = row.get("lfs") if isinstance(row.get("lfs"), dict) else None
        new_size = int((lfs or row).get("size") or 0)
        new_sha = str(lfs.get("oid") or "") if lfs else ""
        result["entries"][name] = (new_size, new_sha, bool(lfs))
        if new_size != size or (new_sha and new_sha != sha):
            result["changed"].append(name)
            result["bytes"] += new_size
    return result


def _github_tag(repo: str) -> str:
    meta = _get_json(f"https://api.github.com/repos/{repo}/releases/latest", egress.GITHUB_API, 2_000_000)
    tag = meta.get("tag_name")
    if not isinstance(tag, str) or not _vkey(tag):
        raise RuntimeError(f"{repo} の最新の Release タグを読み取れません")
    return tag


def _pypi_version(package: str) -> str:
    meta = _get_json(f"https://pypi.org/pypi/{package}/json", egress.PYPI_HOSTS, 12_000_000)
    version = (meta.get("info") or {}).get("version")
    if not isinstance(version, str) or not _vkey(version):
        raise RuntimeError(f"{package} の最新の版を読み取れません")
    return version


def _split_repo(url: str) -> tuple[str, str]:
    """https://huggingface.co/<owner>/<name>/resolve/<rev> → ("<owner>/<name>", "<rev>")"""
    match = re.fullmatch(r"https://huggingface\.co/([^/]+/[^/]+)/resolve/([0-9a-f]{40})", url)
    if not match:
        raise RuntimeError("モデルの取得先の形が想定と違います")
    return match.group(1), match.group(2)


# 新しい世代（別のリポジトリ）を探してよい作り手（元の作者・既知の変換者）。表の外の作り手は返さない（models_mgmt/successors）。
# 形式が同じか（= 必要なファイル名がそろうか）は、部品のファイル表の名前で調べる。同じなら評価に合格したときだけ自動で入れ替える。
SUCCESSOR_OWNERS: dict[str, tuple[str, ...]] = {
    "asr-haas": ("oboroge0", "third-intelligence"),
    "asr-parakeet": ("csukuangfj", "nvidia"),
    "asr-lid": ("csukuangfj",),
    "tts-irodori-mf": ("Aratako",),
}
_AUTO_SUCCESSOR = {"asr-haas", "asr-parakeet", "asr-lid"}      # 形式が同じとき評価つきで自動に入れ替えられる部品（TTS は確認と印だけ）


def _successor(component_id: str, repo: str, required: list[str] | None) -> dict | None:
    """新しい世代の確認（読むだけ）。失敗しても同じリポジトリの確認は止めない（None）。"""
    try:
        found = successors.scan(repo, SUCCESSOR_OWNERS[component_id], required)
    except Exception as exc:  # noqa: BLE001
        logger.info("新しい世代の確認に失敗しました %s: %s", component_id, exc)
        return None
    if not found:
        return None
    auto = next((c for c in found if c.same_format), None) if component_id in _AUTO_SUCCESSOR else None
    return {"newest": found[0].row(), "auto": auto.row() if auto else None, "others": [c.row() for c in found[1:3]]}


def _hf_component(repo_url: str, files: dict, component_id: str = "") -> dict:
    repo, revision = _split_repo(repo_url)
    diff = hf_diff(repo, revision, files)
    out = _hf_summary(diff, revision)
    if component_id:
        out["successor"] = _successor(component_id, repo, list(files))
    return out


def _hf_summary(diff: dict, current: str) -> dict:
    changed = bool(diff["changed"])
    note = ""
    if diff["missing"]:
        note = f"最新の版に無いファイルがあるため取り込みません: {', '.join(diff['missing'])}"
    return {"current": current[:8], "latest": diff["latest"][:8], "available": changed and not diff["missing"],
            "bytes": diff["bytes"], "note": note}


def _check_haas() -> dict:
    return _hf_component(asr.HAAS_REPO, asr.HAAS_FILES, "asr-haas")


def _check_parakeet() -> dict:
    return _hf_component(asr.PARAKEET_REPO, asr.PARAKEET_FILES, "asr-parakeet")


def _check_lid() -> dict:
    return _hf_component(asr.LID_REPO, asr.LID_FILES, "asr-lid")


def _check_sherpa() -> dict:
    current = next(item.split("==", 1)[1] for item in asr.HAAS_PACKAGES if item.startswith("sherpa-onnx=="))
    latest = _pypi_version("sherpa-onnx")
    newer = _vkey(latest) > _vkey(current)
    size = engine_updates.pypi_wheel_bytes("sherpa-onnx-core", latest) + engine_updates.pypi_wheel_bytes("sherpa-onnx", latest) if newer else 0
    return {"current": current, "latest": latest, "available": newer, "bytes": size,
            "note": "新しい版を別の venv へ入れ、現行と聞き取りを比べて合格したら切り替えます" if newer else ""}


def _check_whisper() -> dict:
    tag = _github_tag("ggml-org/whisper.cpp")
    model = hf_diff("ggerganov/whisper.cpp", None, {f"ggml-{asr.MODEL_NAME}.bin": (asr.MODEL_BYTES, asr.MODEL_SHA256)})
    newer = _vkey(tag) > _vkey(asr.WHISPER_VERSION)
    note = "ソースを取ってビルドし（数分）、現行と聞き取りを比べて合格したら切り替えます。モデルは引き継ぎます" if newer else ""
    if model["changed"]:
        note += "（上流のモデルの置き場も変わっていますが、固定のハッシュのまま使い、取り替えません）"
    return {"current": asr.WHISPER_VERSION, "latest": tag, "available": newer, "bytes": 0, "note": note}


def _check_irodori_mf() -> dict:
    changed, total, latest = [], 0, ""
    for (repo, revision), files in irodori_files.FILES.items():
        diff = hf_diff(repo, revision, files)
        if diff["changed"] and not diff["missing"]:
            changed.append(repo.split("/")[-1])
            total += diff["bytes"]
        latest = latest or diff["latest"][:8]
    return {"current": irodori_files.REVISION[:8], "latest": latest, "available": bool(changed), "bytes": total,
            "note": f"新しい版: {'・'.join(changed)}" if changed else "",
            "successor": _successor("tts-irodori-mf", irodori_files.MODEL, None)}


def _check_irodori_cpu() -> dict:
    plan = engine_updates.irodori_cpu_plan()
    parts = (["irodori-cpu"] if plan["newer"] else []) + (["モデル"] if plan["model_changed"] else [])
    return {"current": f"v{irodori_native.VERSION}", "latest": plan["tag"], "available": bool(parts), "bytes": plan["bytes"],
            "note": f"新しい版: {'・'.join(parts)}。署名を確かめ、現行と読み上げを比べて合格したら切り替えます" if parts else ""}


def _check_supertonic() -> dict:
    return {"current": supertonic.HF_REVISION[:8], "latest": "", "available": False, "bytes": 0,
            "note": "上流は開発終了（archived）のため更新しません。保管庫（data/archives/supertonic-3）が唯一の入手元です"}


_CHECKS: dict[str, Callable[[], dict]] = {
    "asr-haas": _check_haas, "asr-parakeet": _check_parakeet, "asr-lid": _check_lid, "asr-sherpa": _check_sherpa,
    "asr-whisper": _check_whisper, "tts-irodori-mf": _check_irodori_mf, "tts-irodori-cpu": _check_irodori_cpu,
    "tts-supertonic-3": _check_supertonic,
}


# ---- 確認の結果の保存と一覧 ----

def _checks_path() -> Path:
    return data_dir() / "updates" / "speech-check.json"


def _state_path() -> Path:
    return data_dir() / "updates" / "speech-auto-state.json"


def _settings_path() -> Path:
    return data_dir() / "updates" / "speech-auto.json"


def _no_comparison(component_id: str) -> str:
    """Mac で、入れ替えの前の聞き比べができない理由（できれば空。Linux は常に空）。"""
    if host.name != "macos":
        return ""
    if component_id == "asr-parakeet":
        return "英語の聞き比べは、まだ Mac に対応していません"      # 英語の評価の音を作る TTS（Supertonic 3）が無い
    if shutil.which("ffmpeg") is None:
        return f"更新の前の聞き比べに ffmpeg が必要です（{host.install_command('ffmpeg')}）"
    if not asr.haas_ready():
        return "更新の前の聞き比べに Haas-ja が必要です"
    if component_id != "tts-irodori-cpu" and not irodori_native.ready():
        return "更新の前の聞き比べに irodori-cpu が必要です"
    if component_id == "asr-lid" and not asr.auto_ready():
        return "更新の前の聞き比べに Parakeet が必要です"
    return ""


def _hold(component_id: str, found: dict) -> dict:
    """Mac で、聞き比べができない（か、Mac 用が無い）更新を止め、理由だけを残す。
    止めないと、自動更新が毎日モデルを取ってから失敗して通知するか、比べた件数が 0 のまま入れ替わる。"""
    if found["available"] and component_id in ("asr-sherpa", "tts-irodori-cpu"):
        if component_id == "asr-sherpa" and host.name == "macos" and not found["bytes"]:
            found = {**found, "available": False, "note": f"{found['latest']} に Mac 用はまだありません"}
        elif reason := _no_comparison(component_id):
            found = {**found, "available": False, "note": f"{found['latest']} があります。{reason}"}
    successor = found.get("successor")
    if successor and successor.get("auto") and (reason := _no_comparison(component_id)):
        found = {**found, "successor": {**successor, "auto": None, "held": {"candidate": successor["auto"], "reason": reason}}}
    return found


def check_one(component: Component) -> dict:
    """1 部品の確認（読むだけ）。失敗は例外にせず error に入れる（1 つの失敗で他の確認を止めない）。"""
    try:
        return {**_hold(component.id, _CHECKS[component.id]()), "error": ""}
    except Exception as exc:  # noqa: BLE001 - どの失敗も画面に出す
        logger.warning("音声の更新の確認に失敗しました %s: %s", component.id, exc)
        return {"current": "", "latest": "", "available": False, "bytes": 0, "note": "", "error": str(exc)[:300]}


def check_all() -> dict:
    """導入済みの部品を確認して保存する（ネットワークで待つので to_thread で呼ぶ）。"""
    items = {item.id: {**check_one(item), "checked_at": time.time()} for item in COMPONENTS if _safe(item.installed)}
    saved = {"checked_at": time.time(), "items": items}
    _write(_checks_path(), saved)
    return saved


def _safe(fn: Callable[[], bool]) -> bool:
    try:
        return bool(fn())
    except OSError:
        return False


def last_checks() -> dict:
    saved = _read(_checks_path())
    return {"checked_at": float(saved.get("checked_at") or 0), "items": saved.get("items") if isinstance(saved.get("items"), dict) else {}}


def component_view(item: Component, checks: dict) -> dict:
    installed = _safe(item.installed)
    row = checks["items"].get(item.id) if installed else None
    pinned = pins.load().get(item.id)
    return {
        "id": item.id, "label": item.label, "kind": item.kind, "engines": list(item.engines), "source": item.source,
        "installed": installed, "apply_supported": item.apply, "checked": row is not None,
        "available": bool(row and row.get("available")), "current": (row or {}).get("current", ""),
        "latest": (row or {}).get("latest", ""), "bytes": int((row or {}).get("bytes") or 0),
        "note": (row or {}).get("note", ""), "error": (row or {}).get("error", ""),
        "can_rollback": bool(pinned and pinned.get("previous")),
        "evaluation": _evaluation_view(item.id),
        "successor": _successor_view((row or {}).get("successor")),
        "versions": kept_versions(item.id) if installed and item.id in _HF_APPLY else [],
    }


_ENGINE_FOR_REPO = {"third-intelligence/haas-ja-v1.5-onnx": "haas-v15"}      # 専用のエンジンがある世代（speech/haas15.py）


def _successor_view(raw: dict | None) -> dict | None:
    """画面へ出す「新しい世代があります」。形式が違う・確かめられないものは自動では入れない（説明に理由を書く）。"""
    if not raw or not raw.get("newest"):
        return None
    top = raw["newest"]
    auto = raw.get("auto")
    if held := raw.get("held"):       # Mac: 形式は同じだが、聞き比べができないので入れ替えない
        c = held["candidate"]
        return {"text": f"新しい世代 {c['version']}（{c['owner']}）があります。{held['reason']}。自動では入れません",
                "auto": False, "newest": top, "others": raw.get("others") or []}
    # 形式が違っても、専用のエンジンとして入れられる世代（Haas-ja v1.5 の公式 ONNX）は、そのエンジンのカードへ案内する
    engine = next((_ENGINE_FOR_REPO[c["repo"].casefold()] for c in [top, *(raw.get("others") or [])] if c["repo"].casefold() in _ENGINE_FOR_REPO), "")
    if engine and not auto:
        c = next(c for c in [top, *(raw.get("others") or [])] if c["repo"].casefold() in _ENGINE_FOR_REPO)
        return {"text": f"新しい世代 {c['version']}（{c['owner']}）は形式が違うので入れ替えではなく、別のエンジン「Haas-ja {c['version']}」として入れられます。"
                        "自動では入れません", "auto": False, "newest": c, "others": [], "engine": engine}
    if auto:
        text = f"新しい世代 {auto['version']}（{auto['owner']}）があります。形式が同じなので、評価に合格したときだけ自動で入れます"
    elif top.get("same_format") is None:
        text = f"新しい世代 {top['version']}（{top['owner']}）があります。形式を確かめていないので自動では入れません"
    else:
        text = f"新しい世代があります（{top['version']}・{top['owner']}・形式が違うので自動では入れません）"
    return {"text": text, "auto": bool(auto), "newest": top, "others": raw.get("others") or []}


def _evaluation_view(component_id: str) -> dict | None:
    """直近の評価（画面の「評価」。落ちた版は理由を出す）。測った値の全文は出さず、合否と理由だけ。"""
    row = evaluate.last(component_id)
    if not row:
        return None
    return {"version": row.get("version", ""), "ok": bool(row.get("ok")), "reasons": list(row.get("reasons") or []), "at": row.get("at", 0)}


def engine_badges() -> dict[str, dict]:
    """エンジンごとの「新しい版がある」印（保存した確認の結果から。画面の一覧に載せる）。"""
    checks = last_checks()
    badges: dict[str, dict] = {}
    for item in COMPONENTS:
        view = component_view(item, checks)
        if view["successor"]:       # 新しい世代（別のリポジトリ）。同じリポジトリの更新とは別の印
            for engine in item.engines:
                badges.setdefault(engine, {"available": False, "bytes": 0, "components": []}).setdefault("successors", []).append(
                    {"id": item.id, "label": item.label, "text": view["successor"]["text"], "auto": view["successor"]["auto"]})
        if not view["available"]:
            continue
        for engine in item.engines:
            badge = badges.setdefault(engine, {"available": True, "bytes": 0, "components": []})
            badge["available"] = True
            badge["components"].append({"id": item.id, "label": item.label, "apply_supported": item.apply, "bytes": view["bytes"]})
            badge["bytes"] += view["bytes"]
    return badges


def get_settings() -> dict:
    raw = _read(_settings_path())
    return {"enabled": bool(raw.get("enabled", DEFAULTS["enabled"])),
            "time": raw["time"] if valid_time(raw.get("time")) else DEFAULTS["time"]}


def save_settings(patch: dict) -> dict:
    values = get_settings()
    if "enabled" in patch:
        values["enabled"] = bool(patch["enabled"])
    if "time" in patch:
        if not valid_time(patch["time"]):
            raise ValueError("時刻は HH:MM（00:00〜23:59）で指定してください")
        values["time"] = patch["time"]
    _write(_settings_path(), values)
    return get_settings()


def running() -> bool:
    from app.jobs import service as jobs

    return any(job.kind == JOB_KIND and job.status in ("queued", "running") for job in list(jobs._jobs.values()))


def view() -> dict:
    checks = last_checks()
    return {"checked_at": checks["checked_at"], "components": [component_view(item, checks) for item in COMPONENTS],
            "auto": {**get_settings(), "last": _read(_state_path()), "running": running()}}


# ---- 更新（Hugging Face のモデル。取る → 検証 → 動かして確かめる → 入れ替え → だめなら戻す） ----

@dataclass(frozen=True)
class _Hf:
    root: Callable[[], Path]
    directory: Callable[[], Path]
    table: Callable[[], dict]
    repo: Callable[[], str]
    ready: Callable[[], bool]
    smoke: Callable[[], str | None]


_HF_APPLY: dict[str, _Hf] = {
    "asr-haas": _Hf(asr.haas_root, lambda: asr.haas_root() / "model", lambda: asr.HAAS_FILES, lambda: asr.HAAS_REPO,
                    asr.haas_ready, lambda: "haas"),
    "asr-parakeet": _Hf(asr.parakeet_root, lambda: asr.parakeet_root() / "model", lambda: asr.PARAKEET_FILES,
                        lambda: asr.PARAKEET_REPO, asr.parakeet_ready, lambda: "parakeet-en"),
    "asr-lid": _Hf(asr.lid_root, asr.lid_root, lambda: asr.LID_FILES, lambda: asr.LID_REPO, asr.lid_ready,
                   lambda: "auto-ja-en" if asr.auto_ready() else None),
}


def _blocked() -> str:
    from app.jobs import service as jobs

    if any(job.kind == "speech.install" and job.status in ("queued", "running") for job in list(jobs._jobs.values())):
        return "音声エンジンの導入中です"
    return ""


def _swap_in(directory: Path, stage: Path, prev: Path, names: list[str]) -> None:
    prev.mkdir(parents=True, exist_ok=True)
    for name in names:
        if (directory / name).exists():
            (directory / name).replace(prev / name)
        (stage / name).replace(directory / name)


def _swap_back(directory: Path, prev: Path, names: list[str]) -> None:
    for name in names:
        if (prev / name).exists():
            (prev / name).replace(directory / name)


async def _verify(spec: _Hf) -> None:
    """入れ替えた後の確認。ファイルがそろっていること、本物のモデルを読み込んで無音を認識できること。"""
    if not spec.ready():
        raise RuntimeError("入れ替えの後、モデルの大きさが想定と違います")
    engine = spec.smoke()
    if engine:
        await asr.smoke_sherpa(engine, spec.root())


async def apply_component(component_id: str, job=None) -> dict:
    """1 部品を最新へ更新する。変わっていなければ何もしない。失敗は元に戻して例外にする（呼び出し側が結果へ入れる）。"""
    if component_id in engine_updates.APPLY and BY_ID[component_id].installed():
        async with _apply_lock:     # 実行部品（取得・ビルド・評価・切り替え。評価に落ちたら evaluate.Rejected）
            return await engine_updates.APPLY[component_id](job)
    spec = _HF_APPLY.get(component_id)
    if spec is None:
        raise RuntimeError("この部品はボタンでは更新できません（確認だけです）")
    if not BY_ID[component_id].installed():
        raise RuntimeError("導入されていません")
    async with _apply_lock:
        repo, revision = _split_repo(spec.repo())
        files = dict(spec.table())
        diff = await asyncio.to_thread(hf_diff, repo, revision, files)
        if diff["missing"]:
            raise RuntimeError(f"最新の版に無いファイルがあるため更新しません: {', '.join(diff['missing'])}")
        if not diff["changed"]:
            return {"status": "current", "before": revision[:8], "after": revision[:8]}
        wanted = [name for name, (size, _sha, lfs) in diff["entries"].items()
                  if name in diff["changed"] or (not lfs and size <= SMALL_FILE_BYTES)]
        directory, root = spec.directory(), spec.root()
        need = sum(diff["entries"][name][0] for name in wanted)
        if shutil.disk_usage(directory).free < need + FREE_MARGIN_BYTES:
            raise RuntimeError(f"空き容量が足りません（{need // 1024 ** 2} MB の取得が要ります）")
        stage, prev = directory / ".update-stage", directory / ".update-prev"
        shutil.rmtree(stage, ignore_errors=True)
        shutil.rmtree(prev, ignore_errors=True)
        stage.mkdir(parents=True)
        try:
            done = 0

            def advance(count: int) -> None:
                nonlocal done
                done += count
                if job:
                    job.set_progress(f"{BY_ID[component_id].label} の新しい版を取得中", done, need)

            digests: dict[str, str] = {}
            for name in wanted:
                size, sha, _lfs = diff["entries"][name]
                digests[name] = await asr._download(f"https://huggingface.co/{repo}/resolve/{diff['latest']}/{name}",
                                                    stage / name, size, sha, root, advance)
            # 中身が同じだったもの（小さなファイルの取り直し）は入れ替えない
            names = [name for name in wanted if (diff["entries"][name][0], digests[name]) != tuple(files[name])]
            if not names:
                return {"status": "current", "before": revision[:8], "after": revision[:8]}
            new_files = {name: [files[name][0], files[name][1]] for name in files}
            for name in names:
                new_files[name] = [diff["entries"][name][0], digests[name]]
            result = await _swap_and_verify(component_id, spec, stage, prev, names, revision, files, diff["latest"], new_files, job)
            _keep_old(directory, prev, names, repo, revision, files)      # 旧版は消さずに残す（画面で選べる）
            return result
        finally:
            shutil.rmtree(stage, ignore_errors=True)


async def _swap_and_verify(component_id: str, spec: _Hf, stage: Path, prev: Path, names: list[str], old_revision: str,
                           old_files: dict, new_revision: str, new_files: dict, job, *, new_repo: str | None = None) -> dict:
    directory = spec.directory()
    pinned = pins.load()
    old_entry = pinned.get(component_id)
    if job:
        job.set_progress("入れ替えと動作確認", 0, 1)
    async with asr._haas_gate:      # 推論の合間に入れ替える（読んでいる途中のファイルを差し替えない）
        _swap_in(directory, stage, prev, names)
        old_repo = _split_repo(spec.repo())[0]
        pinned[component_id] = {"revision": new_revision, "files": new_files,
                                "previous": {"revision": old_revision, "files": {k: list(v) for k, v in old_files.items()}, "names": names,
                                             "repo": old_repo}}
        if new_repo:
            pinned[component_id]["repo"] = new_repo
        pins.save(pinned)
        engine_updates.apply_all_pins()
        try:
            await _verify(spec)
        except Exception as exc:  # noqa: BLE001 - どの失敗も元へ戻す
            _swap_back(directory, prev, names)
            restored = pins.load()
            if old_entry:
                restored[component_id] = old_entry
            else:
                restored.pop(component_id, None)
            pins.save(restored)
            engine_updates.apply_all_pins()
            logger.warning("音声モデル %s の更新後の確認に失敗したので元へ戻しました: %s", component_id, exc)
            raise RuntimeError(f"更新後の動作確認に失敗したので元の版へ戻しました（{str(exc)[:200]}）") from exc
    return {"status": "updated", "before": old_revision[:8], "after": new_revision[:8]}


async def activate_version(component_id: str, key: str) -> dict:
    """残してある旧版（versions/）を使う版にする。いまの版も残す。動かなければ元へ戻す。"""
    from app.speech import model_versions

    spec = _HF_APPLY.get(component_id)
    if spec is None:
        raise RuntimeError("この部品は版を選べません")
    async with _apply_lock:
        directory = spec.directory()
        meta = model_versions.get(directory, key)
        names = list(meta["files"])
        cur_repo, cur_rev = _split_repo(spec.repo())
        cur_files = dict(spec.table())
        if (meta["repo"], meta["revision"]) == (cur_repo, cur_rev):
            return {"status": "current"}
        pinned = pins.load()
        old_entry = pinned.get(component_id)
        tmp = directory / ".update-undo"
        shutil.rmtree(tmp, ignore_errors=True)
        async with asr._haas_gate:
            model_versions.swap_in(directory, key, names, tmp)
            default_repo, default_rev = _split_repo(asr._PIN_DEFAULTS[component_id][1])
            if (meta["repo"], meta["revision"]) == (default_repo, default_rev):
                pinned.pop(component_id, None)
            else:
                pinned[component_id] = {"revision": meta["revision"], "repo": meta["repo"], "files": meta["files"]}
            pins.save(pinned)
            engine_updates.apply_all_pins()
            try:
                await _verify(spec)
            except Exception as exc:  # noqa: BLE001
                _swap_back(directory, tmp, names)
                restored = pins.load()
                if old_entry:
                    restored[component_id] = old_entry
                else:
                    restored.pop(component_id, None)
                pins.save(restored)
                engine_updates.apply_all_pins()
                raise RuntimeError(f"選んだ版の動作確認に失敗したので元へ戻しました（{str(exc)[:200]}）") from exc
        model_versions.keep(directory, tmp, names, cur_repo, cur_rev, cur_files)
        shutil.rmtree(tmp, ignore_errors=True)
    return {"status": "activated", "after": f"{meta['repo']}@{meta['revision'][:8]}"}


def kept_versions(component_id: str) -> list[dict]:
    """残してある旧版と、いま使っている版（画面の「版」の欄）。"""
    from app.speech import model_versions

    spec = _HF_APPLY.get(component_id)
    if spec is None:
        return []
    try:
        repo, revision = _split_repo(spec.repo())
        directory = spec.directory()
    except RuntimeError:
        return []
    rows = model_versions.listing(directory, (repo, revision))
    if not any(r["active"] for r in rows):
        rows.insert(0, {"key": "", "repo": repo, "revision": revision[:8], "active": True, "bytes": 0, "kept_at": 0})
    default_repo, default_rev = _split_repo(asr._PIN_DEFAULTS[component_id][1])
    for row in rows:
        row["default"] = row["repo"] == default_repo and row["revision"] == default_rev[:8]
        row["evaluation"] = _evaluation_view(component_id) if row["active"] else None
    return rows


def delete_version(component_id: str, key: str) -> None:
    from app.speech import model_versions

    spec = _HF_APPLY.get(component_id)
    if spec is None:
        raise RuntimeError("この部品は版を選べません")
    repo, revision = _split_repo(spec.repo())
    model_versions.delete(spec.directory(), key, (repo, revision))


async def rollback_component(component_id: str) -> dict:
    """直前の更新を取り消して、前の版へ戻す（前の版のファイルは更新のとき残してある）。"""
    if component_id in engine_updates.ROLLBACK:
        async with _apply_lock:
            return await engine_updates.ROLLBACK[component_id]()
    spec = _HF_APPLY.get(component_id)
    entry = pins.load().get(component_id)
    previous = entry.get("previous") if entry else None
    if spec is None or not previous:
        raise RuntimeError("戻せる前の版がありません")
    async with _apply_lock:
        directory = spec.directory()
        prev = directory / ".update-prev"
        names = [name for name in previous.get("names", []) if isinstance(name, str)]
        if not names or not all((prev / name).is_file() for name in names):
            raise RuntimeError("前の版のファイルが残っていません")
        pinned = pins.load()
        current_pin = pinned[component_id]
        async with asr._haas_gate:
            keep = directory / ".update-undo"
            shutil.rmtree(keep, ignore_errors=True)
            _swap_in(directory, prev, keep, names)      # 前の版を戻し、いまの版は一時の置き場へ（失敗したら戻せるように）
            if _is_default(component_id, previous):
                pinned.pop(component_id, None)
            else:
                pinned[component_id] = {"revision": previous["revision"], "files": previous["files"],
                                        **({"repo": previous["repo"]} if previous.get("repo") else {})}
            pins.save(pinned)
            engine_updates.apply_all_pins()
            try:
                await _verify(spec)
            except Exception as exc:  # noqa: BLE001
                _swap_back(directory, keep, names)
                pinned[component_id] = current_pin
                pins.save(pinned)
                engine_updates.apply_all_pins()
                raise RuntimeError(f"前の版の動作確認に失敗したので取り消しました（{str(exc)[:200]}）") from exc
            shutil.rmtree(keep, ignore_errors=True)
    return {"status": "rolled_back"}


def _is_default(component_id: str, entry: dict) -> bool:
    files, repo = asr._PIN_DEFAULTS[component_id]
    return (repo.rsplit("/", 1)[-1] == entry["revision"] and (entry.get("repo") or _split_repo(repo)[0]) == _split_repo(repo)[0]
            and {k: tuple(v) for k, v in entry["files"].items()} == {k: tuple(v) for k, v in files.items()})


# ---- 新しい世代（別のリポジトリ。形式が同じときだけ・評価に合格したときだけ入れる。旧版は消さない） ----

_SUCCESSOR_ENGINES = {"asr-haas": ["haas"], "asr-parakeet": ["parakeet-en"], "asr-lid": ["auto-ja-en"]}
_SUCCESSOR_KEY = {"asr-haas": "haas", "asr-parakeet": "parakeet-en", "asr-lid": "lid"}


def successor_version(candidate: dict) -> str:
    """評価の記録・自動の見送りの判断に使う版の名前（リポジトリ）。落ちた世代を自動では毎日やり直さない（手動は再評価できる）。"""
    return str(candidate["repo"])


def _kept_name(repo: str, revision: str) -> str:
    return f"{repo.replace('/', '__')}@{revision[:8]}"


async def apply_successor(component_id: str, candidate_repo: str, job=None) -> dict:
    """別のリポジトリの新しい世代へ。取得 → 同じ入力で現行と比べる評価（judge_asr）→ 合格したら入れ替え、動かなければ戻す。
    評価に落ちたら入れない（evaluate.Rejected）。入れ替えた旧版は消さず versions/ に残す（ディスクを使わないハードリンク）。"""
    spec = _HF_APPLY.get(component_id)
    if spec is None or component_id not in _AUTO_SUCCESSOR:
        raise RuntimeError("この部品は新しい世代へ自動では更新できません")
    if not BY_ID[component_id].installed():
        raise RuntimeError("導入されていません")
    async with _apply_lock:
        old_repo, old_revision = _split_repo(spec.repo())
        files = dict(spec.table())
        diff = await asyncio.to_thread(hf_diff, candidate_repo, None, files)
        if diff["missing"]:
            raise RuntimeError(f"新しい世代に無いファイルがあるため入れません: {', '.join(diff['missing'])}")
        wanted = list(files)
        need = sum(diff["entries"][name][0] for name in wanted)
        directory, root = spec.directory(), spec.root()
        if shutil.disk_usage(directory).free < need + FREE_MARGIN_BYTES:
            raise RuntimeError(f"空き容量が足りません（{need // 1024 ** 2} MB の取得が要ります。旧版は消しません）")
        stage, prev = directory / ".update-stage", directory / ".update-prev"
        shutil.rmtree(stage, ignore_errors=True)
        shutil.rmtree(prev, ignore_errors=True)
        stage.mkdir(parents=True)
        try:
            done = 0

            def advance(count: int) -> None:
                nonlocal done
                done += count
                if job:
                    job.set_progress(f"{BY_ID[component_id].label} の新しい世代を取得中", done, need)

            new_files: dict[str, list] = {}
            for name in wanted:
                size, sha, _lfs = diff["entries"][name]
                digest = await asr._download(f"https://huggingface.co/{candidate_repo}/resolve/{diff['latest']}/{name}",
                                             stage / name, size, sha, root, advance)
                new_files[name] = [size, digest]
            engines = [e for e in _SUCCESSOR_ENGINES[component_id] if e != "auto-ja-en" or asr.auto_ready()]
            if job:
                job.set_progress("現行と新しい世代で聞き取りを評価中", 0, 1)
            try:
                audio = await engine_updates._asr_audio()
            except evaluate.EvalUnavailable as exc:
                raise RuntimeError(str(exc)) from exc
            base = await engine_updates._listen_all(engines, audio, None)
            try:
                cand = await engine_updates._listen_all(engines, audio, None, {_SUCCESSOR_KEY[component_id]: stage})
                verdict = evaluate.judge_asr(base, cand, strict=True)     # 世代をまたぐ入れ替えは「現行より悪くならない」が条件
            except RuntimeError as exc:
                verdict = evaluate.Verdict(False, [f"新しい世代が動きません: {str(exc)[:200]}"])
            engine_updates._reject(component_id, successor_version({"repo": candidate_repo}), verdict)
            result = await _swap_and_verify(component_id, spec, stage, prev, wanted, old_revision, files, diff["latest"], new_files,
                                            job, new_repo=candidate_repo)
            _keep_old(directory, prev, wanted, old_repo, old_revision, files)
            return {**result, "before": f"{old_repo}@{old_revision[:8]}", "after": f"{candidate_repo}@{diff['latest'][:8]}"}
        finally:
            shutil.rmtree(stage, ignore_errors=True)


def _keep_old(directory: Path, prev: Path, names: list[str], repo: str, revision: str, files: dict) -> None:
    """入れ替えた旧版を versions/ へ残す（利用者が画面から消すまで）。ハードリンクなので追加のディスクは要らない。"""
    from app.speech import model_versions

    model_versions.keep(directory, prev, names, repo, revision, files)


# ---- まとめて更新（ボタン・自動） ----

async def run_all(job=None, *, trigger: str = "manual", only: list[str] | None = None) -> dict:
    """確認して、更新できるものを 1 つずつ更新する。1 つの失敗で残りを止めない。結果を保存して通知する。"""
    state = _read(_state_path())
    state.update({"started_at": time.time(), "trigger": trigger, "finished_at": None, "results": []})
    _write(_state_path(), state)
    if job:
        job.set_progress("新しい版を確認中", 0, 1)
    checks = await asyncio.to_thread(check_all)
    results: list[dict] = []
    targets = [item for item in COMPONENTS if checks["items"].get(item.id, {}).get("available")
               and item.apply and (only is None or item.id in only)
               # 自動のときは、前に評価で落とした版を毎日やり直さない（手動の更新は再評価できる）
               and not (trigger == "schedule" and evaluate.rejected(item.id, str(checks["items"][item.id].get("latest") or "")))]
    for index, item in enumerate(targets):
        if job:
            job.set_progress(f"{item.label} を更新中", index, len(targets))
        entry = {"id": item.id, "name": item.label, "before": "", "after": "", "status": "failed", "message": ""}
        try:
            entry.update(await apply_component(item.id, job))
        except evaluate.Rejected as exc:      # 評価に落ちた（元の版のまま。理由は評価の記録にも残る）
            logger.info("音声部品 %s の新しい版は評価に落ちました: %s", item.id, exc)
            entry.update(status="rejected", message=str(exc)[:300])
        except Exception as exc:  # noqa: BLE001 - 1 つの失敗で残りを止めない
            logger.warning("音声モデル %s の更新に失敗しました: %s", item.id, exc)
            entry["message"] = str(exc)[:300]
        results.append(entry)
        state["results"] = results
        _write(_state_path(), state)
    # 新しい世代（形式が同じで、前に評価で落としていないものだけ。落ちた版は自動では毎日やり直さない）
    succ_targets = []
    for item in COMPONENTS:
        auto = ((checks["items"].get(item.id) or {}).get("successor") or {}).get("auto")
        if (auto and item.id in _AUTO_SUCCESSOR and (only is None or item.id in only) and item.id not in {t.id for t in targets}
                and not (trigger == "schedule" and evaluate.rejected(item.id, successor_version(auto)))):
            succ_targets.append((item, auto))
    for item, auto in succ_targets:
        if job:
            job.set_progress(f"{item.label} の新しい世代を確認中", 0, 1)
        entry = {"id": item.id, "name": item.label, "before": "", "after": "", "status": "failed", "message": ""}
        try:
            entry.update(await apply_successor(item.id, auto["repo"], job))
        except evaluate.Rejected as exc:
            entry.update(status="rejected", message=str(exc)[:300])
        except Exception as exc:  # noqa: BLE001
            logger.warning("音声モデル %s の新しい世代への更新に失敗しました: %s", item.id, exc)
            entry["message"] = str(exc)[:300]
        results.append(entry)
        state["results"] = results
        _write(_state_path(), state)
    if targets or succ_targets:
        await asyncio.to_thread(check_all)      # 更新した部品の印を消す
    state["finished_at"] = time.time()
    state["results"] = results
    _write(_state_path(), state)
    await _report(results, trigger)
    return {"results": results, "available": [i for i, row in checks["items"].items() if row.get("available") and not BY_ID[i].apply]}


async def _report(results: list[dict], trigger: str) -> None:
    updated = [r for r in results if r["status"] == "updated"]
    failed = [r for r in results if r["status"] in ("failed", "rejected")]
    if not updated and not failed:
        return
    from app.maintenance.auto_update import notify

    lines = [f"{r['name']}: {r['before']} → {r['after']}" for r in updated] + [f"{r['name']}: " + ("評価に落ちたので入れませんでした" if r["status"] == "rejected" else "失敗") + f"（{r['message']}）" for r in failed]
    title = "音声モデルを更新しました" if not failed else "音声モデルの更新で失敗がありました（元の版で動いています）"
    await notify(("（自動）" if trigger == "schedule" else "") + title, "\n".join(lines))


def start_job(owner_user_id: int | None = None, *, trigger: str = "manual", only: list[str] | None = None):
    from app.jobs import service as jobs

    async def run(job: jobs.Job) -> dict:
        return await run_all(job, trigger=trigger, only=only)

    return jobs.create(JOB_KIND, "ASR・TTS の更新", run, owner_user_id=owner_user_id, priority=-5)


async def tick(now: datetime) -> bool:
    """1 回分の判断。自動の更新を始めたら True。使われている間・導入中・本体の更新の前後は待つ。"""
    settings, state = get_settings(), _read(_state_path())
    if not due(settings, state, now) or running() or _blocked():
        return False
    from app.maintenance import self_update
    from app.maintenance.auto_update import busy_reasons

    reasons = await asyncio.to_thread(busy_reasons)
    if reasons:
        logger.info("ASR・TTS の自動更新を待っています: %s", "、".join(reasons))
        return False
    try:
        phase = str(((await asyncio.to_thread(self_update._saved_state)) or {}).get("phase") or "")
    except Exception:  # noqa: BLE001
        phase = ""
    if phase in ("scheduled", "running"):
        return False
    state["scheduled_date"] = now.strftime("%Y-%m-%d")
    _write(_state_path(), state)
    start_job(trigger="schedule")
    return True


async def refresh_if_stale() -> bool:
    """画面の「新しい版」の印のために、確認を 1 日に 1 回だけ行う（自動更新が切でも。読むだけ・小さな問い合わせ）。"""
    if time.time() - last_checks()["checked_at"] < CHECK_MAX_AGE:
        return False
    await asyncio.to_thread(check_all)
    return True


async def speech_auto_update_loop() -> None:
    from app.config import isolated

    if isolated():
        return
    while True:
        await asyncio.sleep(60)
        try:
            await refresh_if_stale()
            from app.models_mgmt import successor_scan

            await successor_scan.refresh_if_stale()      # LLM の新しい世代の印（1 日 1 回・読むだけ。取得はしない）
            await tick(datetime.now())
        except Exception:  # noqa: BLE001 - 判断の失敗で service を止めない
            logger.exception("ASR・TTS の自動更新の判断に失敗しました")
