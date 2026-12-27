"""MLX（mlx-vlm のサーバー）: Apple シリコンの Mac で MLX 形式のモデルを動かす。

本体は専用の venv（data/runtimes/mlx/venv/<版>）。版と SHA-256 を固定した wheel だけを入れる（speech/venv_locks の "mlx"）。
導入でモデルは取得しない。モデルは HF 形式のフォルダ（config.json と safetensors）を使う。

登録 1 件が常駐 1 つ（applications/systemd の指示書。Mac では launchd で動く）。127.0.0.1 だけで待ち、鍵を求める。
サーバーは「起動の引数と同じ名前」のモデルだけを載せたままにし、別の名前が来ると別のモデルを読もうとする。そこで
served/<別名> からモデルのフォルダへリンクを張り、そこを作業フォルダにして別名で起動する（要求も応答も別名のまま通る）。
Hugging Face へは接続させず（HF_HUB_OFFLINE）、モデルに同梱の Python も動かさない（mlx_serve.py）。
引数の出どころ: mlx-vlm v0.8.6 の server/cli.py（2026-12-23 に確認）。選んだ理由は docs/research-mac-llm-runtimes.md。
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import secrets
import shutil
import sys
import threading
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from app.applications import systemd as sd
from app.config import data_dir
from app.http_tls import shared_ssl_context
from app.models_mgmt import container_runtime as cr
from app.models_mgmt import gguf_tensors, media_parts, thinking, vram_gate
from app.platforms import host

RUNTIME = "mlx"
LABEL = "MLX"
VERSION = "0.8.6"                    # mlx-vlm の版。上げるときは venv_locks の "mlx" と一緒に直す
PACKAGES = (f"mlx-vlm=={VERSION}",)
_ALIAS = re.compile(r"^[a-z][a-z0-9.-]{0,47}$")
_MIN_PORT, _MAX_PORT = 8081, 65535
_CONTEXT_MIN, _CONTEXT_MAX = 4096, 262_144
MAX_SEQS = 8
LIFECYCLE_KEYS = ("on_demand_start", "idle_exclude", "auto_start")
_SERVER_ONLY = ("adapter_path", "distributed", "distributed_revision")      # サーバーの手元のファイルや、ほかの機械を使う指定。渡さない
_IMAGE_TOKENS = 1500                 # 画像 1 枚の見積り（出力の長さを縮めるためだけに使う）


class MlxError(RuntimeError):
    pass


# ---- 置き場 -------------------------------------------------------------------------------

def root() -> Path:
    return data_dir().resolve() / "runtimes" / "mlx"


def _venvs() -> Path:
    return root() / "venv"


def _models_path() -> Path:
    return root() / "models.json"


def _log_path(alias: str) -> Path:
    return root() / "logs" / f"{alias}.log"


def _served(alias: str) -> Path:
    return root() / "served" / alias


def _unit(alias: str) -> str:
    return f"{sd.UNIT_PREFIX}mlx-{alias}.service"


def _key_path() -> Path:
    return root() / "server.key"


def server_key() -> str:
    """サーバーと AONEXIS だけが知る鍵。最初に要るときに作る（本人だけが読める）。"""
    path = _key_path()
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        try:
            descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            pass
        else:
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                handle.write(secrets.token_urlsafe(32))
    return path.read_text(encoding="utf-8").strip()


def key_for(base_url: str) -> str:
    """base_url がこの機械の登録済みの MLX のサーバーなら、その鍵。違えば空。"""
    return server_key() if registered(base_url) else ""


def auth_headers() -> dict[str, str]:
    return {"Authorization": f"Bearer {server_key()}"}


# ---- 本体の導入 ----------------------------------------------------------------------------

def unavailable_reason() -> str:
    if not host.apple_silicon:
        return "Apple シリコンの Mac 専用です"
    if host.os_major() < 15:
        return "macOS 15 以降で使えます（mlx の配布が 15 以降向けだけのため）"
    if sys.version_info[:2] != (3, 12):
        return "AONEXIS の Python が 3.12 のときだけ導入できます"      # 固定した wheel が 3.12 用
    return ""


def available() -> bool:
    return not unavailable_reason()


def _version() -> str:
    """導入済みの版。更新の途中で 2 つあるときは、固定の版を優先する。"""
    ready = [path.name.removesuffix("-ready") for path in _venvs().glob("*-ready")
             if (_venvs() / path.name.removesuffix("-ready") / "bin" / "python").exists()]
    return VERSION if VERSION in ready else max(ready, default="")


def installed() -> bool:
    return bool(_version())


def entrypoint() -> Path:
    return _venvs() / (_version() or VERSION) / "bin" / "python"


def runtime_status() -> dict:
    version, reason = _version(), unavailable_reason()
    return {"installed": bool(version), "available": not reason or bool(version), "version": version,
            "binary": str(entrypoint()) if version else "", "digest": "", "error": reason,
            "warning": "Apple シリコン用。モデル（MLX 形式のフォルダ）は Models の目録から取得します"}


async def _build(job) -> None:
    """専用の venv を作る。前の版は、新しい版が揃うまで消さない。"""
    from app.workflows import asr

    _venvs().mkdir(parents=True, exist_ok=True, mode=0o700)
    await asr.build_sherpa_venv(job, VERSION, PACKAGES, base=_venvs(), lock=RUNTIME, label="MLX の実行環境を準備中",
                                pip_args=("--no-cache-dir",))
    for path in _venvs().iterdir():
        if path.name not in (VERSION, f"{VERSION}-ready"):
            await asyncio.to_thread(shutil.rmtree, path) if path.is_dir() else path.unlink()


async def install_stream(job=None) -> dict:
    if reason := unavailable_reason():
        raise MlxError(reason)
    if await asyncio.to_thread(installed):
        raise MlxError("MLX は導入済みです。更新操作を使ってください")
    return await _install(job)


async def update_stream(job=None) -> dict:
    if not await asyncio.to_thread(installed):
        raise MlxError("AONEXIS が導入した MLX がありません")
    if await asyncio.to_thread(_any_running):
        raise MlxError("MLX のモデルを停止してから更新してください")
    return await _install(job)


async def _install(job) -> dict:
    with cr.operation_lock(root(), MlxError, LABEL):
        try:
            await _build(job)
        except (OSError, RuntimeError) as exc:
            raise MlxError(f"MLX を導入できませんでした: {exc}") from exc
    return await asyncio.to_thread(runtime_status)


async def available_update() -> dict:
    """版は AONEXIS が固定する（lock と一緒に上げる）。外へは問い合わせない。"""
    current = await asyncio.to_thread(_version)
    return {"installed_tag": current, "latest_tag": VERSION, "update_available": bool(current) and current != VERSION,
            "published_at": "", "error": ""}


@cr.serialized(MlxError, LABEL, lambda: root())
def uninstall() -> dict:
    if not installed():
        raise MlxError("AONEXIS 管理の MLX がありません")
    if _any_running():
        raise MlxError("モデル稼働中は削除できません。停止してください")
    for alias in _read():
        sd.remove_unit(_unit(alias))
    shutil.rmtree(_venvs())            # 登録とモデルのフォルダは残す
    return runtime_status()


# ---- モデルのフォルダ ------------------------------------------------------------------------

def _resolve_folder(value: str) -> Path:
    from app.files import service as files

    try:
        path = files.resolve(value)
    except (OSError, ValueError) as exc:
        raise MlxError("モデルのフォルダを読み込めません。許可されたパスか確認してください") from exc
    if not path.is_dir() or not (path / "config.json").is_file() or not any(path.glob("*.safetensors")):
        raise MlxError("config.json と safetensors のある MLX 形式のフォルダを指定してください")
    return path


def _config(path: Path) -> dict:
    try:
        with (path / "config.json").open("rb") as handle:
            value = json.loads(handle.read(2_000_000))
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def quantization(model_path: str) -> str:
    """画面に出す量子化（config.json の bits）。書いていなければ空。"""
    bits = (_config(Path(model_path)).get("quantization") or {}).get("bits")
    return f"{bits}bit" if isinstance(bits, int) else ""


def kv_bytes(config: dict, context: int) -> int:
    """会話の記憶（KV。16bit）が文脈いっぱいで使う量の見積り。全体を見る層は文脈の長さ、窓の層は窓の長さだけ持つ。形が読めなければ 0。"""
    text = config.get("text_config") if isinstance(config.get("text_config"), dict) else config
    try:
        layers, heads = int(text["num_hidden_layers"]), int(text["num_attention_heads"])
        head = int(text.get("head_dim") or int(text["hidden_size"]) // heads)
        per_token = 2 * int(text.get("num_key_value_heads") or heads) * head * 2
        kinds = text.get("layer_types") or ["full_attention"] * layers
        window = min(context, int(text.get("sliding_window") or context))
        return per_token * sum({"full_attention": context, "sliding_attention": window}.get(str(kind), 0) for kind in kinds)
    except (KeyError, TypeError, ValueError, ZeroDivisionError):
        return 0


def need_bytes(weights: int, kv: int) -> int:
    """動かすのに要るメモリー: 重み＋（共通の余白か、KV＋計算用 1 GiB の大きい方）。"""
    from app.models_mgmt.runtime_policy import vram_margin_mib

    return weights + max(vram_margin_mib() * 1024 ** 2, kv + 1024 ** 3)


def start_bytes(cfg: dict) -> int:
    """起動した時に空いていてほしいメモリー: 重み＋計算用 1 GiB。KV は会話が伸びた分だけ後から確保される
    （2026-12-27 の実測: 重み 14.5 GiB・文脈 65,536 の登録が、起動後は 15 GB。文脈いっぱいの分まで求めると、
    空き 17 GiB でも断り、手放したモデルを読み直せなかった）。機械に載るかは、文脈いっぱいの required_bytes で別に見る。"""
    from app.models_mgmt import llm_adapters

    return llm_adapters.gpu_footprint({**cfg, "runtime": RUNTIME}) + 1024 ** 3


def required_bytes(cfg: dict) -> int:
    """登録 1 件が、文脈いっぱいまで使った時に要るメモリー。"""
    from app.models_mgmt import llm_adapters

    kv = kv_bytes(_config(Path(str(cfg.get("model_path") or ""))), int(cfg.get("context") or 0)) * int(cfg.get("max_num_seqs") or 1)
    return need_bytes(llm_adapters.gpu_footprint({**cfg, "runtime": RUNTIME}), kv)


# ---- 登録 ----------------------------------------------------------------------------------

_registry_lock = threading.RLock()


def _read() -> dict[str, dict]:
    try:
        raw = json.loads(_models_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {key: value for key, value in raw.items() if _ALIAS.fullmatch(key) and isinstance(value, dict)} if isinstance(raw, dict) else {}


def _write(items: dict[str, dict]) -> None:
    path = _models_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temp, path)


def _running(alias: str) -> bool:
    return sd.query_status(_unit(alias))["status"] in ("RUNNING", "STARTING")


def _any_running() -> bool:
    return any(_running(alias) for alias in _read())


def _present(alias: str, cfg: dict) -> dict:
    loaded = _running(alias)
    return {"alias": alias, **{key: value for key, value in cfg.items() if key != "_local_scan"}, "runtime": RUNTIME, "role": "llm",
            "base_url": f"http://127.0.0.1:{cfg['port']}/v1", "loaded": loaded, "runtime_status": "RUNNING" if loaded else "STOPPED",
            "ctx_size": int(cfg.get("context") or 0), "n_parallel": int(cfg.get("max_num_seqs") or 1), **vram_gate.status(alias)}


def list_instances() -> list[dict]:
    return [_present(alias, cfg) for alias, cfg in _read().items()]


def get_instance(alias: str) -> dict:
    cfg = _read().get(alias)
    if cfg is None:
        raise KeyError(f"MLX モデル {alias} は未登録です")
    return _present(alias, cfg)


def save_instance(alias: str, *, model_path: str, port: int, context: int = 32768, max_num_seqs: int = 1,
                  on_demand_start: bool = True, idle_exclude: bool = False, auto_start: bool = False,
                  replace: bool = False) -> dict:
    if not installed():
        raise MlxError("先に MLX を導入してください（設定 → オプション機能）")
    if not _ALIAS.fullmatch(alias) or alias in {"auto", RUNTIME}:
        raise MlxError("別名は小文字英数字・ドット・ハイフン（先頭英字、最大48文字）にしてください")
    if not _MIN_PORT <= int(port) <= _MAX_PORT or not _CONTEXT_MIN <= int(context) <= _CONTEXT_MAX:
        raise MlxError("ポートまたはコンテキストがサポート範囲外です")
    if not 1 <= int(max_num_seqs) <= MAX_SEQS:
        raise MlxError(f"同時に答える数は 1〜{MAX_SEQS} にしてください")
    folder = _resolve_folder(model_path)
    wanted = {"model_path": str(folder), "port": int(port), "context": int(context), "max_num_seqs": int(max_num_seqs),
              "vision": isinstance(_config(folder).get("vision_config"), dict), "on_demand_start": bool(on_demand_start),
              "idle_exclude": bool(idle_exclude), "auto_start": bool(auto_start)}
    if reason := memory_problem(wanted):
        raise MlxError(reason)
    cr.register_scanned(RUNTIME, alias, wanted, replace=replace, lock=_registry_lock, folders=(folder,), read=_read, write=_write,
                        running=_running, error=MlxError, label=LABEL, lifecycle_keys=LIFECYCLE_KEYS)
    return get_instance(alias)


def delete_instance(alias: str) -> dict:
    with _registry_lock:
        result = cr.unregister(alias, read=_read, write=_write, running=_running, error=MlxError, label=LABEL)
        sd.remove_unit(_unit(alias))
        _served(alias).unlink(missing_ok=True)
        return result


# 会話の続きで、前と同じ前置きを読み直さない（4,000 トークンの続きが 5.0 → 3.1 秒。2026-12-25 実測）。会話の中身をディスクへ書かないので、メモリーの中だけに
# 直近の 2 つを 2 GB まで持つ。メモリーの余裕が足りないときは、MLX の側が貯めるのをやめて普通に読む（3 万 5 千トークンでは貯めなかった）
PREFIX_CACHE = {"APC_ENABLED": "1", "APC_MEMORY_MAX_GB": "2", "APC_DISK_ENABLED": "0"}


# ---- 起動と停止 -----------------------------------------------------------------------------

def memory_problem(cfg: dict) -> str:
    """この Mac では、ほかを全部降ろしても載らないときの理由。載るか、分からなければ空。"""
    card = vram_gate.room_bytes()
    if card is None:
        return ""
    need = required_bytes(cfg)
    return "" if need <= card[1] else (f"この Mac のメモリーでは、このコンテキストの長さで動きません（必要 {need / vram_gate.GIB:.1f} GiB・"
                                       f"GPU が使える上限 {card[1] / vram_gate.GIB:.1f} GiB）")


def launch_args(alias: str, cfg: dict) -> list[str]:
    """常駐が実行する引数（試験が見る）。"""
    return [str(entrypoint()), "-I", str(Path(__file__).with_name("mlx_serve.py")), str(_key_path()),
            "--host", "127.0.0.1", "--port", str(int(cfg["port"])), "--model", alias,
            "--max-kv-size", str(int(cfg["context"])), "--max-num-seqs", str(int(cfg["max_num_seqs"])),
            # 長さを指定しない要求の上限。プロンプトと合わせて文脈を超えると断られるので、文脈の 1/4 にする
            "--max-tokens", str(int(cfg["context"]) // 4)]


def _start(alias: str) -> tuple[bool, str]:
    cfg = _read().get(alias)
    if not cfg:
        return False, "モデル設定が見つかりません"
    if not installed():
        return False, "MLX は未導入です"
    if _running(alias):
        return True, ""
    if reason := memory_problem(cfg):
        return False, reason
    try:
        folder = _resolve_folder(cfg["model_path"])
        server_key()
        link = _served(alias)
        link.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        link.unlink(missing_ok=True)
        link.symlink_to(folder, target_is_directory=True)
        log = _log_path(alias)
        log.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        sd.write_unit(_unit(alias), sd.build_unit_content(
            name=f"MLX {alias}", exec_argv=launch_args(alias, cfg), working_directory=str(link.parent),
            environment={"HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1", "HF_HUB_DISABLE_TELEMETRY": "1",
                         "HF_HOME": str(root() / "hf"), **PREFIX_CACHE},
            restart_policy="no", stop_timeout_seconds=30, stdout_path=log, stderr_path=log))
    except (MlxError, OSError, ValueError) as exc:
        return False, str(exc)
    sd.reset_failed(_unit(alias))
    ok, message = sd.start(_unit(alias))
    if not ok:
        return False, message or "MLX を起動できませんでした"
    from app.models_mgmt import large_model_lifecycle

    large_model_lifecycle.mark_used(RUNTIME, alias)      # 既定のランタイムの選択は変えない（選ぶのは利用者）
    return True, ""


def start_instance(alias: str) -> tuple[bool, str]:
    with _registry_lock:
        return _start(alias)


def stop_instance(alias: str) -> tuple[bool, str]:
    if alias not in _read():
        return False, "MLX モデルが見つかりません"
    ok, message = sd.stop(_unit(alias))
    return (False, message or "停止を確認できません") if _running(alias) else (True, "")


async def health(alias: str) -> dict:
    """準備ができたか。モデルの読み込みに失敗してもサーバーは残るので、そのときは failed を付ける。"""
    cfg = _read().get(alias)
    if not cfg or not await asyncio.to_thread(_running, alias):
        return {"ok": False, "status_code": None}
    try:
        async with httpx.AsyncClient(verify=shared_ssl_context(), timeout=3, trust_env=False) as client:
            res = await client.get(f"http://127.0.0.1:{cfg['port']}/health", headers=auth_headers())
        state = res.json() if res.status_code == 200 else {}
    except (httpx.HTTPError, ValueError):
        return {"ok": False, "status_code": None}
    state = state if isinstance(state, dict) else {}
    return {"ok": state.get("model_ready") is True and state.get("loaded_model") == alias, "status_code": res.status_code,
            "failed": bool(state.get("preload_failures"))}


async def wait_ready(alias: str, *, timeout_seconds: int = 900) -> bool:
    return await cr.wait_ready(alias, health, _running, timeout_seconds=timeout_seconds)


async def ensure_ready(alias: str, *, timeout_seconds: int = 900, start: bool | None = None) -> bool:
    cfg = _read().get(alias)
    if cfg and (reason := await asyncio.to_thread(memory_problem, cfg)):
        vram_gate.record_problem(alias, reason)          # 載らないモデルのために、ほかのモデルを降ろさない
        return False
    return await cr.ensure_ready(RUNTIME, alias, config=_read().get, health=health, running=_running, start=start_instance,
                                 timeout_seconds=timeout_seconds, start_allowed=start, log_path=_log_path, stop=stop_instance)


# ---- 要求 ----------------------------------------------------------------------------------

async def prompt_room(alias: str, messages: list, *, expected_port: int | None = None) -> tuple[int, int] | None:
    """（プロンプトの多めの見積り, 文脈）。サーバーは「プロンプト＋出力の上限」が文脈を超える要求を断るので、出力の上限を縮めるのに使う。
    数える口が無いので、文字の UTF-8 の 3 バイトを 1 トークンと数える（日本語 1 文字・英語 3 文字）。見積りが文脈を超えたら判断せず、
    サーバーの答えに任せる。"""
    cfg = _read().get(alias)
    if not cfg or (expected_port is not None and cfg.get("port") != expected_port):
        return None
    size, images = 0, 0
    for message in messages:
        content = message.get("content") if isinstance(message, dict) else None
        for part in content if isinstance(content, list) else [message]:
            if isinstance(part, dict) and "image" in str(part.get("type") or ""):
                images += 1
            else:
                size += len(json.dumps(part, ensure_ascii=False).encode("utf-8"))
    count = size // 3 + images * _IMAGE_TOKENS + 256
    return (count, int(cfg["context"])) if count < int(cfg["context"]) else None


def registered(base_url: str) -> dict | None:
    """base_url がこの機械の登録済みの MLX のサーバーなら、その登録。"""
    parsed = urlsplit(str(base_url or ""))
    try:
        port = parsed.port
    except ValueError:
        return None
    if parsed.hostname not in ("127.0.0.1", "localhost"):
        return None
    return next((cfg for cfg in _read().values() if port and cfg.get("port") == port), None)


def prepare(payload: dict, cfg: dict) -> None:
    """会話の要求を、MLX のサーバーへ渡してよい形に直す（全部の出口が通る）。渡せない物があれば、理由つきの ValueError。"""
    payload["messages"] = media_parts.only_text_and_own_images(payload.get("messages"))
    for name in _SERVER_ONLY:
        payload.pop(name, None)
    _fit_thinking(payload, gguf_tensors.thinking_controls(str(cfg.get("model_path") or "")))


def _fit_thinking(payload: dict, controls: gguf_tensors.ThinkingControls) -> None:
    """思考の入切と強さを、モデルの会話の型が受ける値に直す（受けない値だと、サーバーが要求を断る）。
    指定が無いときは型の既定を書く（書かないと、サーバーはどのモデルでも切にする）。"""
    options = payload.pop("chat_template_kwargs", None)
    options = options if isinstance(options, dict) else {}
    reasoning = payload.pop("reasoning", None)
    effort = payload.pop("reasoning_effort", None) or options.get("reasoning_effort") or (
        reasoning.get("effort") if isinstance(reasoning, dict) else reasoning if isinstance(reasoning, str) else None)
    effort = str(effort or "").strip().lower()
    on = next((value for value in (payload.pop("enable_thinking", None), options.get("enable_thinking"),
                                   reasoning if isinstance(reasoning, bool) else None) if isinstance(value, bool)), None)
    if on is None and effort:
        on = effort not in thinking.NO_THINKING
    if on is None:
        on = True if controls.efforts and not controls.switch else controls.default_on
    if on is not None:
        payload["enable_thinking"] = on
    if on is False:
        # 切る口を持たず強さだけを受けるモデル（Muse Glimmer・Inkling-2・gpt-oss）は、いちばん短い強さにする
        effort = controls.efforts[0] if controls.efforts and not controls.switch else ""
    else:
        effort = thinking.fit_effort(effort, controls.efforts)
    if effort:
        payload["reasoning_effort"] = effort


def residency_key(instance: dict) -> str:
    return cr.residency_key(RUNTIME, instance)


def log_tail(alias: str, lines: int = 60) -> str:
    return cr.log_tail(_log_path(alias), lines)
