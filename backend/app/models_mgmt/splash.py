"""Splash: Apple シリコンの Mac で、GGUF と専用の先読みモデルを動かす推論サーバー。

本体は AONEXIS が取得しない。モデルの目録と取得は splash_catalog.py。ここは、導入先（config.install_root。無ければ data_dir）の決まった場所にある物を見つけて使う:
  runtimes/splash-<版>/   本体（release.json・install/・engine/・同梱の python）
  runtimes/splash-data/   Splash が書いた、取得済みのモデルの記録（models/.resolved/*/model.json）
  models/hf/              重み（Hugging Face のキャッシュの形）
  models/lora/<名前>/     LoRA（任意。adapter_config.json と adapter_model.safetensors）

登録 1 件が常駐 1 つ（applications/systemd の指示書。Mac では launchd で動く）。登録・載せ替え・待ち方は MLX と同じ
container_runtime を通る。127.0.0.1 だけで待ち、鍵を求める。要求も応答も別名のまま通る（--served-model-name）。
Hugging Face へは接続させない（--offline）。引数の出どころ: Splash 1.9.0 の server/serve_options.py（2027-01-01 に確認）。
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import threading
import time
from collections import Counter
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

import httpx

from app.applications import systemd as sd
from app.config import data_dir, install_root
from app.http_tls import shared_ssl_context
from app.models_mgmt import container_runtime as cr
from app.models_mgmt import media_parts, vram_gate
from app.platforms import host

logger = logging.getLogger("control_deck.splash")

RUNTIME = "splash"
LABEL = "Splash"
_ALIAS = re.compile(r"^[a-z][a-z0-9.-]{0,47}$")
_MIN_PORT, _MAX_PORT = 8081, 65535
MAX_SEQS = 8
LIFECYCLE_KEYS = ("on_demand_start", "idle_exclude", "auto_start")
STATUS_TTL_SECONDS = 2.0
# メモリーの上限の初めの値。変えるのはここだけ。32GB の Mac（常駐あり）の実測（2027-01-01、Qwen4-35B-A3B UD-Q4_K_XL、短い返事 / 14,000 トークンの要約）:
# 12G 36/32・16G 55/37・20G 64/44 tok/s、使える残りの最小 8.7・5.0・2.6 GiB。常駐を守るのを優先して 12G
DEFAULT_MAX_MEMORY = "12G"
MEMORY_SIZES = (8, 12, 16, 20, 24, 32, 48, 64)
_PARTS = ("release.json", "install/launcher.py", "engine/splash", "python/bin/python3")
_LORA_FILES = ("adapter_config.json", "adapter_model.safetensors")

# 引数の値の形（Splash が受ける形のうち、画面で選ばせる物）。保存の入口（router）と登録の両方がこの形で確かめる
SIZE = r"[1-9]\d{0,2}G"
MAX_MEMORY = rf"auto|{SIZE}"
IDLE_RELEASE = r"off|[1-9]\d{0,2}[mh]"
CACHE_DISK = rf"0|auto|{SIZE}"
CACHE_DISK_WRITES = rf"0|{SIZE}"
PLE_MEMORY = rf"auto|off|{SIZE}"

# いまの居かた（occupancy）。文は、載せ替えを断るときに利用者へそのまま見せる
IDLE = "idle"
ANSWERING = "Splash が答えている途中です。終わってからやり直してください"
PREPARING = "Splash のモデルを準備している途中です。終わってからやり直してください"
UNREADABLE = "Splash の状態を読めないため、止めませんでした。答えている途中でなければ、画面で止めてからやり直してください"

_context: dict[str, int] = {}            # 動いていたときに聞いた文脈の長さ（Splash がモデルとメモリーから決める）
_status: dict[str, tuple[float, dict]] = {}


class SplashError(RuntimeError):
    pass


# ---- 置き場 -------------------------------------------------------------------------------

def root() -> Path:
    return data_dir().resolve() / "runtimes" / "splash"


def _models_path() -> Path:
    return root() / "models.json"


def _log_path(alias: str) -> Path:
    return root() / "logs" / f"{alias}.log"


def _unit(alias: str) -> str:
    return f"{sd.UNIT_PREFIX}splash-{alias}.service"


def _key_path() -> Path:
    return root() / "server.key"


def server_key() -> str:
    return cr.server_key(_key_path())


def auth_headers() -> dict[str, str]:
    return {"Authorization": f"Bearer {server_key()}"}


# ---- 手元の部品（本体・モデル・LoRA）を見つける --------------------------------------------------

def _version(folder: Path) -> str:
    try:
        value = json.loads((folder / "release.json").read_text(encoding="utf-8")).get("version")
    except (OSError, ValueError, AttributeError):
        return ""
    return value if isinstance(value, str) and re.fullmatch(r"\d+(\.\d+){1,3}", value) else ""


def _release() -> tuple[Path, Path, str] | None:
    """（部品の親のフォルダ, 本体のフォルダ, 版）。いくつもあれば新しい版。部品が欠けたフォルダは数えない。"""
    if not host.apple_silicon:
        return None
    for base in (install_root(), data_dir()):
        if base is None:
            continue
        found = [(tuple(int(part) for part in version.split(".")), folder, version)
                 for folder in (base / "runtimes").glob("splash-*")
                 if all((folder / part).is_file() for part in _PARTS) and (version := _version(folder))]
        if found:
            _key, folder, version = max(found)
            return base.resolve(), folder.resolve(), version
    return None


def unavailable_reason() -> str:
    return "" if host.apple_silicon else "Apple シリコンの Mac 専用です"


def installed() -> bool:
    return _release() is not None


def runtime_status() -> dict:
    release = _release()
    return {"installed": release is not None, "available": release is not None, "version": release[2] if release else "",
            "binary": str(release[1] / "engine" / "splash") if release else "", "digest": "", "error": unavailable_reason(),
            "warning": "Apple シリコン用。本体は AONEXIS からは取得しません（手元にある物を見つけて使います）"}


def short_name(model: str) -> str:
    """配布元と -GGUF を除いた名前（「unsloth/X-GGUF:UD-Q4_K_XL」→「X」）。"""
    return model.split(":", 1)[0].rsplit("/", 1)[-1].removesuffix("-GGUF")


def quantization(model: str) -> str:
    return model.partition("@")[0].split(":", 1)[1] if ":" in model else ""


def describe(item: dict) -> tuple[str, str]:
    """一覧に出す（名前, 量子化）。"""
    return short_name(item["model"]), quantization(item["model"])


def loras() -> list[str]:
    """手元の LoRA の名前。"""
    release = _release()
    if release is None:
        return []
    return sorted(folder.name for folder in (release[0] / "models" / "lora").glob("[!.]*")
                  if all((folder / name).is_file() for name in _LORA_FILES))


def _record(path: Path) -> dict | None:
    """Splash が書いた、組み立て済みのモデル 1 つの記録から、要る分だけ。重みが手元に無ければ None。"""
    try:
        with path.open("rb") as handle:
            value = json.loads(handle.read(2_000_000))
        files = {str(name): Path(row["path"]) for name, row in value["files"].items()}
        model = value["model"]
        target = sorted(file for name, file in files.items() if name.startswith("target/"))
        if not isinstance(model, str) or not target or not all(file.is_absolute() and file.is_file() for file in files.values()):
            return None
        lora = next((file.parent.name for name, file in files.items() if name.startswith("lora/")), "")
        sources = value.get("sources") or {}
        target_revision, draft_revision = (str((sources.get(part) or {}).get("revision") or "") for part in ("target", "draft"))
        return {"model": model, "model_path": str(target[0]), "vision": value.get("vision_format", "none") != "none", "lora": lora,
                "revision": target_revision, "draft_revision": draft_revision, "folder": path.parent.resolve(),
                "files": [file for name, file in files.items() if not name.startswith("lora/")], "at": path.stat().st_mtime}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None


def _selected(models: Path, model: str, revision: str = "", draft_revision: str = "") -> Path:
    """Splash が、この指定（文章だけ）のときに使う組み立てのフォルダ。Splash の models.py の selection_link と同じ決まり。"""
    selection = [model, revision or None, True, None, *([draft_revision] if draft_revision else [])]
    return (models / ".selections" / hashlib.sha256(json.dumps(selection, separators=(",", ":")).encode()).hexdigest()).resolve()


def found_models() -> list[dict]:
    """Splash が使えるモデル（1 つのモデルの 1 つの版に 1 行）。同じ版の記録がいくつもあれば、最後に使った組み合わせを見せる。

    目録から入れた物は、版（commit）を指定して起動する。その名前は「配布元/名前:量子化@commit」。版を指定せずに入れた物は、これまでの名前のまま。"""
    from app.models_mgmt import model_names

    release = _release()
    if release is None:
        return []
    models = release[0] / "runtimes" / "splash-data" / "models"
    groups: dict[tuple[str, str, str], list[dict]] = {}
    for path in (models / ".resolved").glob("*/model.json"):
        if (record := _record(path)) is not None:
            groups.setdefault((record["model"], record["revision"], record["draft_revision"]), []).append(record)
    known, named = set(loras()), []
    for (model, revision, draft_revision), records in groups.items():
        folders = {record["folder"] for record in records}
        plain = _selected(models, model) in folders
        pinned = not plain and bool(revision and draft_revision) and _selected(models, model, revision, draft_revision) in folders
        last = max(records, key=lambda item: item["at"])
        named.append((plain, last["at"], f"{model}@{revision}" if pinned else model,
                      {**last, "vision": any(record["vision"] for record in records), "lora": last["lora"] if last["lora"] in known else "",
                       "pinned": pinned}))
    rows = {name: row for _plain, _at, name, row in sorted(named, key=lambda item: item[:3])}
    same = Counter(name.partition("@")[0] for name in rows)
    return [{**row, "model": name, "name": short_name(name), "size_bytes": model_names.file_size(row["model_path"]),
             "quantization": quantization(name) + (f"（版 {row['revision'][:7]}）" if row["pinned"] and same[name.partition('@')[0]] > 1 else "")}
            for name, row in sorted(rows.items())]


def suggested_alias(model: str) -> str:
    """空いている別名。この機械のほかのモデルか、別の機械（切の物も）が使っている名前なら、この機械の Splash と分かる名前にする。"""
    from app.models_mgmt import local_llm, nodes

    name = re.sub(r"[^a-z0-9.-]+", "-", short_name(model).lower()).strip("-.")[:48]
    mine = f"splash-{name.removeprefix('splash-')}"[:48].rstrip("-.")
    used = {str(item["alias"]) for item in local_llm.list_instances()} | {str(held) for node in nodes.list_nodes() for held in node.get("models") or []}
    return next(item for item in (name, mine, *(f"{mine[:44]}-{n}" for n in range(2, 1000))) if _ALIAS.fullmatch(item) and item not in used)


def _free_port(wanted: int = 0) -> int:
    from app.models_mgmt import local_llm

    used = local_llm.endpoint_ports()
    return next(port for port in (wanted, *range(8100, _MAX_PORT)) if _MIN_PORT <= port <= _MAX_PORT and port not in used)


def registrable() -> dict:
    """画面の「登録」が使う: 手元のモデル（空いている別名とポートを添える。押せばそのまま登録できる）と LoRA。"""
    from app.models_mgmt import splash_catalog

    models = found_models()
    if not models:
        return {"models": [], "loras": loras()}
    port, mine = _free_port(), {cfg.get("model"): alias for alias, cfg in _read().items()}
    return {"models": [{**{key: item[key] for key in ("model", "name", "quantization", "size_bytes", "vision", "lora")},
                        "registered": mine.get(item["model"], ""), "alias": suggested_alias(item["model"]), "port": port,
                        "max_memory": splash_catalog.suggested_memory(item["model"])} for item in models],
            "loras": loras()}


# ---- メモリーの見積り ------------------------------------------------------------------------

def _limit_bytes(cfg: dict) -> int:
    """モデルと会話の記憶の合計の上限（--max-memory）。自動なら、GPU が使える上限まで使うとみなす。"""
    value = str(cfg.get("max_memory") or "auto")
    return int(value[:-1]) * vram_gate.GIB if value.endswith("G") else host.gpu_memory_limit() or 0


def start_bytes(cfg: dict) -> int:
    """起動に要るメモリー。Splash は上限まで使うので、いつも上限で見る（重みを降ろしている間の少ない使用量や、重みの大きさでは見ない）。"""
    return _limit_bytes(cfg)


def most_bytes() -> int | None:
    """ほかを全部降ろしたときに、上限として選べる一番大きい量。GPU が使える量（受け入れの余白を除く）と、全メモリーから常駐の取り分を引いた量の
    小さい方。読めなければ None。"""
    from app.resources import pressure

    card, memory = vram_gate.room_bytes(), host.memory()
    return None if card is None or memory is None else min(card[1] - vram_gate.GIB // 2, memory.total - pressure.reserve())


def memory_choices() -> tuple[list[str], dict[str, str], str]:
    """画面で選べる上限と、その表示（要る空きを添える）と、選べない物の理由。"""
    from app.resources import pressure

    most = most_bytes() if installed() else None
    sizes = [size for size in MEMORY_SIZES if most is None or size * vram_gate.GIB <= most]
    keep = pressure.reserve() / vram_gate.GIB
    labels = {f"{size}G": f"{size} GB（空き {size + keep:.0f} GB が必要）" for size in sizes}
    upper = f"この Mac で選べるのは {max(most, 0) // vram_gate.GIB} GB まで。" if most is not None else ""
    return list(labels), labels, f"{upper}「自動」は、使う量が決まらず空きを確かめられないので選べません"


def memory_problem(cfg: dict) -> str:
    """この Mac では起動できない上限のときの理由。載るか、分からなければ空。"""
    if not str(cfg.get("max_memory") or "auto").endswith("G"):
        return "使うメモリーの上限は、大きさで選んでください。「自動」は、使う量が決まらず空きを確かめられません"
    most, need = most_bytes(), _limit_bytes(cfg)
    return "" if most is None or need <= most else (
        f"使うメモリーの上限（{need / vram_gate.GIB:.0f} GB）は、ほかを全部止めても、この Mac では載りません。{most / vram_gate.GIB:.1f} GB までにしてください")


# ---- 登録 ----------------------------------------------------------------------------------

_registry_lock = threading.RLock()
_preparing = False           # モデルを置く・準備する間は True（その間は起動しない）


@contextmanager
def preparing() -> Iterator[bool]:
    """Splash のモデルの置き場を書き替える間、起動を止める。Splash が動いているか、別の準備の途中なら False（書き替えてはいけない）。"""
    global _preparing
    with _registry_lock:
        mine = not _preparing and running() is None and not host.login_service("llm")["running"]      # 前の形の常駐も、同じ置き場を使う
        _preparing = _preparing or mine
    try:
        yield mine
    finally:
        if mine:
            _preparing = False


def _read() -> dict[str, dict]:
    return cr.read_registry(_models_path(), _ALIAS)


def _write(items: dict[str, dict]) -> None:
    cr.write_registry(_models_path(), items)


def _running(alias: str) -> bool:
    return cr.process_running(_unit(alias))


def _present(alias: str, cfg: dict) -> dict:
    loaded = _running(alias)
    return {"alias": alias, **{key: value for key, value in cfg.items() if key != "_local_scan"}, "runtime": RUNTIME, "role": "llm",
            "base_url": f"http://127.0.0.1:{cfg['port']}/v1", "loaded": loaded, "runtime_status": "RUNNING" if loaded else "STOPPED",
            "ctx_size": _context.get(alias, 0), "n_parallel": int(cfg.get("max_num_seqs") or 1), **vram_gate.status(alias)}


def list_instances() -> list[dict]:
    return [_present(alias, cfg) for alias, cfg in _read().items()]


def get_instance(alias: str) -> dict:
    cfg = _read().get(alias)
    if cfg is None:
        raise KeyError(f"Splash モデル {alias} は未登録です")
    return _present(alias, cfg)


def running() -> dict | None:
    """いま動いている登録（1 つずつしか載せない）。"""
    return next((item for item in list_instances() if item["loaded"]), None)


def save_instance(alias: str, *, model: str, port: int, lora: str = "", max_num_seqs: int = 2, max_memory: str = DEFAULT_MAX_MEMORY,
                  idle_release: str = "10m", max_cache_disk: str = "16G", max_cache_disk_writes: str = "50G", ple_memory: str = "auto",
                  language_only: bool = True, on_demand_start: bool = True, idle_exclude: bool = False, auto_start: bool = False,
                  replace: bool = False) -> dict:
    from app.models_mgmt import splash_catalog

    release = _release()
    if release is None:
        raise SplashError("Splash が見つかりません。本体を導入先の runtimes/splash-<版> に置いてください")
    if not _ALIAS.fullmatch(alias) or alias in {"auto", RUNTIME}:
        raise SplashError("別名は小文字英数字・ドット・ハイフン（先頭英字、最大48文字）にしてください")
    if not _MIN_PORT <= int(port) <= _MAX_PORT:
        raise SplashError("ポートがサポート範囲外です")
    if not 1 <= int(max_num_seqs) <= MAX_SEQS:
        raise SplashError(f"同時に答える数は 1〜{MAX_SEQS} にしてください")
    for value, form, label in ((max_memory, MAX_MEMORY, "メモリーの上限"), (idle_release, IDLE_RELEASE, "重みを降ろすまでの時間"),
                               (max_cache_disk, CACHE_DISK, "SSD に置く量"), (max_cache_disk_writes, CACHE_DISK_WRITES, "1 日に SSD へ書く量"),
                               (ple_memory, PLE_MEMORY, "表のメモリー")):
        if not re.fullmatch(form, str(value)):
            raise SplashError(f"{label}の値が使えない形です: {value}")
    found = next((item for item in found_models() if item["model"] == model), None)      # 見つけた物だけを起動の引数にする
    if found is None:
        raise SplashError("このモデルは手元にありません。目録から取得するか、取得済みのモデルから選んでください")
    if reason := splash_catalog.version_problem(model):
        raise SplashError(reason)
    if lora and lora not in loras():
        raise SplashError("この LoRA は手元にありません。導入先の models/lora/<名前> に置いてください")
    wanted = {"model": model, "model_path": found["model_path"], "lora": lora, "port": int(port), "max_num_seqs": int(max_num_seqs),
              "max_memory": max_memory, "idle_release": idle_release, "max_cache_disk": max_cache_disk,
              "max_cache_disk_writes": max_cache_disk_writes, "ple_memory": ple_memory,
              "language_only": bool(language_only) or not found["vision"], "vision": found["vision"] and not language_only,
              "on_demand_start": bool(on_demand_start), "idle_exclude": bool(idle_exclude), "auto_start": bool(auto_start)}
    if found["pinned"]:
        wanted["draft_revision"] = found["draft_revision"]
    if reason := memory_problem(wanted):
        raise SplashError(reason)
    files = [*found["files"], *((release[0] / "models" / "lora" / lora / name) for name in (_LORA_FILES if lora else ()))]
    # Hugging Face のキャッシュはリンクの集まりなので、検査には実体を渡す（実体の名前には拡張子が無いので、元の名前も添える）
    names = {file.resolve(): file.name for file in files}
    cr.register_scanned(RUNTIME, alias, wanted, replace=replace, lock=_registry_lock, folders=tuple(sorted(names)), names=names,
                        read=_read, write=_write, running=_running, error=SplashError, label=LABEL, lifecycle_keys=LIFECYCLE_KEYS)
    return get_instance(alias)


def delete_instance(alias: str) -> dict:
    with _registry_lock:
        result = cr.unregister(alias, read=_read, write=_write, running=_running, error=SplashError, label=LABEL)
        sd.remove_unit(_unit(alias))
        return result


# ---- 起動と停止 -----------------------------------------------------------------------------

def launch_args(alias: str, cfg: dict) -> list[str]:
    """常駐が実行する引数（試験が見る）。鍵は入れない。"""
    release = _release()
    if release is None:
        raise SplashError("Splash が見つかりません")
    base, home, _version_name = release
    model, _, revision = cfg["model"].partition("@")
    args = [str(home / "python" / "bin" / "python3"), "-I", "-B", str(Path(__file__).with_name("splash_serve.py")), str(_key_path()), str(home),
            "serve", "--offline", "--host", "127.0.0.1", "--port", str(int(cfg["port"])), "--model", model,
            "--served-model-name", alias, "--announce-served-name", "--max-concurrent-requests", str(int(cfg["max_num_seqs"])),
            "--max-memory", cfg["max_memory"], "--idle-release", cfg["idle_release"], "--ple-memory", cfg["ple_memory"],
            "--max-cache-disk", cfg["max_cache_disk"]]
    if cfg["max_cache_disk"] != "0":          # SSD を使わない指定と、書く量の上限は、同時には渡せない
        args += ["--max-cache-disk-writes", cfg["max_cache_disk_writes"]]
    if revision:
        args += ["--revision", revision, "--draft-revision", cfg["draft_revision"]]
    if cfg["language_only"]:
        args.append("--language-only")
    if cfg.get("lora"):
        args += ["--lora", str(base / "models" / "lora" / cfg["lora"])]
    return args


def _environment() -> dict[str, str]:
    release = _release()
    if release is None:
        raise SplashError("Splash が見つかりません")
    return {"HF_HOME": str(release[0] / "models" / "hf"), "SPLASH_DATA_DIR": str(release[0] / "runtimes" / "splash-data"),
            "TMPDIR": f"{root() / 'tmp'}/",          # SSD に置く会話の記憶もここ。Splash が終わると消える
            "HF_HUB_OFFLINE": "1", "HF_HUB_DISABLE_TELEMETRY": "1", "DO_NOT_TRACK": "1"}


def _start(alias: str) -> tuple[bool, str]:
    cfg = _read().get(alias)
    if not cfg:
        return False, "モデル設定が見つかりません"
    if _running(alias):
        return True, ""
    if reason := PREPARING if _preparing else memory_problem(cfg):
        return False, reason
    try:
        server_key()
        log = _log_path(alias)
        for folder in (log.parent, root() / "tmp"):
            folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        sd.write_unit(_unit(alias), sd.build_unit_content(
            name=f"Splash {alias}", exec_argv=launch_args(alias, cfg), working_directory=str(root()), environment=_environment(),
            restart_policy="no", stop_timeout_seconds=60, stdout_path=log, stderr_path=log))      # 答えの途中を待って終わる（最長 20 秒ほど）
    except (SplashError, OSError, ValueError, KeyError) as exc:
        return False, str(exc)
    sd.reset_failed(_unit(alias))
    ok, message = sd.start(_unit(alias))
    if not ok:
        return False, message or "Splash を起動できませんでした"
    from app.models_mgmt import large_model_lifecycle

    large_model_lifecycle.mark_used(RUNTIME, alias)      # 既定のランタイムの選択は変えない（選ぶのは利用者）
    return True, ""


def start_instance(alias: str) -> tuple[bool, str]:
    with _registry_lock:
        return _start(alias)


def stop_instance(alias: str) -> tuple[bool, str]:
    if alias not in _read():
        return False, "Splash モデルが見つかりません"
    ok, message = sd.stop(_unit(alias))
    _status.pop(alias, None)
    return (False, message or "停止を確認できません") if _running(alias) else (True, "")


async def health(alias: str) -> dict:
    status = await engine_status(alias, fresh=True)
    return {"ok": bool(status.get("ready")), "status_code": 200 if status else None}


async def wait_ready(alias: str, *, timeout_seconds: int = 900) -> bool:
    return await cr.wait_ready(alias, health, _running, timeout_seconds=timeout_seconds)


async def ensure_ready(alias: str, *, timeout_seconds: int = 900, start: bool | None = None) -> bool:
    cfg = _read().get(alias)
    if cfg and (reason := PREPARING if _preparing else await asyncio.to_thread(memory_problem, cfg)):
        vram_gate.record_problem(alias, reason)          # 起動できないモデルのために、ほかのモデルを降ろさない
        return False
    return await cr.ensure_ready(RUNTIME, alias, config=_read().get, health=health, running=_running, start=start_instance,
                                 timeout_seconds=timeout_seconds, start_allowed=start, log_path=_log_path, stop=stop_instance)


# ---- いまの状態（/status） --------------------------------------------------------------------

async def engine_status(alias: str, *, fresh: bool = False) -> dict:
    """Splash 自身の状態から、要る分だけ。止まっているか、読めなければ空。止まっている物へは問い合わせない。"""
    cfg = _read().get(alias)
    if not cfg or not await asyncio.to_thread(_running, alias):
        return {}
    seen = _status.get(alias)
    if not fresh and seen and time.monotonic() - seen[0] < STATUS_TTL_SECONDS:
        return seen[1]
    try:
        async with httpx.AsyncClient(verify=shared_ssl_context(), timeout=3, trust_env=False) as client:
            res = await client.get(f"http://127.0.0.1:{cfg['port']}/status", headers=auth_headers())
        result = parse_status(res.json()) if res.status_code == 200 else {}
    except (httpx.HTTPError, ValueError):
        result = {}
    if result.get("context"):
        _context[alias] = result["context"]
    _status[alias] = (time.monotonic(), result)
    return result


def parse_status(body: Any) -> dict:
    def pick(*path: str) -> Any:
        value = body
        for key in path:
            value = value.get(key) if isinstance(value, dict) else None
        return value if not isinstance(value, bool) or path[-1] in ("ready", "released") else None

    def number(*path: str) -> int:
        value = pick(*path)
        return int(value) if isinstance(value, (int, float)) else 0

    if not isinstance(body, dict):
        return {}
    # 並んでいる・読んでいる・答えている途中（AONEXIS を通らない要求も含む）
    active = sum(number("scheduler", key) for key in (
        "queued", "waiting_resources", "waiting_prefix", "waiting_mask", "prefilling", "decoding"))
    return {"ready": pick("ready") is True, "waiting": number("admission", "waiting"), "active": active, "context": number("maximum_context_tokens"),
            "released": pick("weights", "released") is True}


async def occupancy() -> str:
    """載せ替えのために止めてよいか: ""（動いていない）・IDLE（止めてよい）・ANSWERING・UNREADABLE。
    読めない状態を「空いている」とはみなさない。"""
    item = await asyncio.to_thread(running)
    if item is None:
        return ""
    from app.models_mgmt import live_stats

    if live_stats.snapshot(item["port"])["busy"]:
        return ANSWERING
    status = await engine_status(item["alias"], fresh=True)                    # 数秒前の値で決めない
    if status.get("waiting") or status.get("active"):
        return ANSWERING
    return IDLE if status else UNREADABLE


def idle_weights_bytes(alias: str) -> int:
    """アイドルで重みを降ろしている Splash が、次の要求で載せ直す量（上限まで）。載せたままなら 0（使用量に入っている）。"""
    return _limit_bytes(_read().get(alias, {})) if _status.get(alias, (0.0, {}))[1].get("released") else 0


# ---- 要求 ----------------------------------------------------------------------------------

async def prompt_room(alias: str, messages: list, *, expected_port: int | None = None) -> tuple[int, int] | None:
    """（プロンプトの多めの見積り, 文脈）。サーバーは文脈を超える要求を断る。文脈の長さは、動いている Splash から聞く。"""
    cfg = _read().get(alias)
    if not cfg or (expected_port is not None and cfg.get("port") != expected_port):
        return None
    context = _context.get(alias) or (await engine_status(alias)).get("context")
    return cr.estimate_room(messages, int(context)) if context else None


def registered(base_url: str) -> dict | None:
    """base_url がこの機械の登録済みの Splash のサーバーなら、その登録。"""
    return cr.registered_at(base_url, _read())


def prepare(payload: dict, cfg: dict) -> None:  # noqa: ARG001 - MLX と同じ形
    """会話の要求を、渡してよい形に直す（全部の出口が通る）。思考の入切と強さは、Splash が自分でモデルに合わせる。"""
    payload["messages"] = media_parts.only_text_and_own_images(payload.get("messages"))


def residency_key(instance: dict) -> str:
    return cr.residency_key(RUNTIME, instance)


def log_tail(alias: str, lines: int = 60) -> str:
    return cr.log_tail(_log_path(alias), lines)


# ---- 前の形からの移行 -------------------------------------------------------------------------

def adopt_node() -> str:
    """前の形（「手元のノード」としての登録）の Splash を、1 度だけこのランタイムの登録へ移す。移した別名を返す（無ければ空）。

    この機械の中で動く、手元のモデルと同じ名前を持つ登録だけを移す。本体やモデルが見つからない間と、前の形の常駐（com.controldeck.llm）が
    生きている間は、登録を消さずに残す（移すと、一覧に出ない 16 GB が残り、ポートもぶつかる）。
    鍵は引き継がず、新しく作る。同期の I/O を含むので to_thread から呼ぶ。"""
    from urllib.parse import urlsplit

    from app.models_mgmt import nodes, runtime_policy, usage_placement

    if not host.apple_silicon:
        return ""
    found = {item["model"]: item for item in found_models()}
    node, model = next(((node, name) for node in nodes.list_nodes() if node.get("kind") == "mac" and nodes.on_this_machine(node) and nodes.is_hand(node)
                        for name in node.get("models") or [] if name in found), (None, ""))
    if node is None:
        return ""
    old = host.login_service("llm")
    if state := next((text for key, text in (("running", "動いている"), ("unknown", "状態を読めない"), ("autostart", "自動起動が入の")) if old[key]), ""):
        logger.warning("前の形の Splash の登録を移しませんでした: %s常駐 com.controldeck.llm があります。止めて自動起動を切ってから、AONEXIS を起動し直してください", state)
        return ""
    alias = next((alias for alias, cfg in _read().items() if cfg.get("model") == model), "")
    if not alias:
        alias = suggested_alias(model)
        save_instance(alias, model=model, lora=found[model]["lora"], port=_free_port(urlsplit(str(node["base_url"])).port or 0),
                      max_num_seqs=min(MAX_SEQS, nodes.slots_total(node)), on_demand_start=bool(node.get("enabled", True)))
    policy = runtime_policy.get_policy()
    update: dict[str, Any] = {}
    if policy.preferred_models.get(RUNTIME, "") not in ("", alias):
        update["preferred_models"] = {**policy.preferred_models, RUNTIME: alias}
    if not runtime_policy.saved() and node.get("enabled", True):          # 前の形では、選んでいなければ Splash が既定だった
        update["selected_runtime"] = RUNTIME
    if update:
        runtime_policy.save_policy(policy.model_copy(update=update))
    if moved := usage_placement.move_here(node["id"]):
        logger.warning("前の形の Splash を指していた用途を「この機械」に直しました: %s。「自動」の依頼は、既定のモデルが答えます", "・".join(moved))
    nodes.delete(node["id"])
    return alias
