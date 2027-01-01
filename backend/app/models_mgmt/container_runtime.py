"""GPU runtimes that run as one podman container per model in a systemd user unit.

Radiance and Sly-Radiance share everything that does not depend on the engine: where podman is,
whether an image exists, pulling it, the podman arguments that hand the GPU to a container, the
unit that supervises it, the log, the lock that serialises install/update/uninstall, and the
health / readiness checks. Each runtime module keeps what is its own (registrations, launch
arguments, release source) and passes its error class and label so messages stay specific.
Nothing goes through a shell: every command is an argument list.
"""
from __future__ import annotations

import asyncio
import fcntl
import hashlib
import json
import os
import platform
import re
import secrets
import shutil
import subprocess
import sys
import time
from contextlib import contextmanager
from functools import wraps
from pathlib import Path
from urllib.parse import urlsplit

# ポートの衝突を呼び出し側が文言の部分一致ではなく厳密に判定できるように、文言を定数にする
# （run4 のレビュー: 再試行の判定が "ポート" の部分一致で、文言の変更に弱かった）。
PORT_DUPLICATE_MESSAGE = "{label}内でポートが重複しています"
PORT_TAKEN_BY_OTHER_RUNTIME_MESSAGE = "別のローカルランタイムがポートを使用しています"


def _port_conflict(error: type[RuntimeError], message: str) -> RuntimeError:
    """ポート衝突の例外に印を付ける（呼び出し側が文言ではなく印で再試行を決められる）。"""
    exc = error(message)
    exc.port_conflict = True  # type: ignore[attr-defined]
    return exc
from typing import Any, Callable

import httpx
from app.http_tls import shared_ssl_context
from app.platforms import host

# Runtimes whose models are containers holding the whole card (one at a time, like Strata / Maya).
CONTAINER_RUNTIMES = ("radiance", "sly-radiance")
# Runtimes of the Mac: a process of its own per model (platforms' units) that asks for a key.
PROCESS_RUNTIMES = ("mlx", "splash")
# Runtimes driven through the same module interface (registrations, start/stop, ensure_ready). MLX and Splash
# run a process instead of a container, but they too hold most of the memory and are kept one at a time.
MODULE_RUNTIMES = (*CONTAINER_RUNTIMES, *PROCESS_RUNTIMES)
LABELS = {"radiance": "Radiance", "sly-radiance": "Sly-Radiance", "mlx": "MLX", "splash": "Splash"}


def podman() -> str | None:
    return shutil.which("podman")


def gpu_available() -> bool:
    return (sys.platform == "linux" and platform.machine().lower() in ("x86_64", "amd64")
            and podman() is not None and Path("/dev/kfd").exists())


_IMAGE_TTL_S = 15.0
_image_cache: dict[str, tuple[float, bool]] = {}


def forget_image_cache() -> None:
    """pull / rmi など image を変える操作のあとに呼ぶ（覚え書きを捨てる）。"""
    _image_cache.clear()


def image_exists(ref: str) -> bool:
    """podman に image があるか。subprocess なので、短い時間だけ覚える（頻繁には変わらない）。"""
    now = time.monotonic()
    hit = _image_cache.get(ref)
    if hit is not None and now - hit[0] < _IMAGE_TTL_S:
        return hit[1]
    binary = podman()
    if binary is None:
        return False
    try:
        exists = subprocess.run([binary, "image", "exists", ref], capture_output=True,
                                timeout=30, check=False).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False
    _image_cache[ref] = (time.monotonic(), exists)
    return exists


def run_checked(argv: list[str], error: type[RuntimeError], label: str, *, timeout: int = 120):
    try:
        result = subprocess.run(argv, capture_output=True, text=True, stdin=subprocess.DEVNULL,
                                timeout=timeout, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise error(f"{label}操作を実行できないか、タイムアウトしました") from exc
    if result.returncode:
        detail = (result.stderr or result.stdout).strip().splitlines()[-1:] or [""]
        raise error(f"{label}操作が失敗しました（exit {result.returncode}）: {detail[0][:200]}")
    return result


def pull(ref: str, error: type[RuntimeError], label: str) -> str:
    """Pull an image and return its digest."""
    binary = podman()
    if binary is None:
        raise error("podman が必要です")
    # No --quiet: podman 4.9 panics with it when the image is already present.
    forget_image_cache()
    run_checked([binary, "pull", ref], error, label, timeout=3600)
    forget_image_cache()
    return run_checked([binary, "image", "inspect", ref, "--format", "{{.Digest}}"],
                       error, label).stdout.strip()


def remove_image(ref: str) -> None:
    subprocess.run([podman() or "podman", "rmi", ref], capture_output=True, timeout=120, check=False)
    forget_image_cache()


def read_marker(path: Path) -> dict:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def write_marker(path: Path, image: str, tag: str, digest: str) -> None:
    path.write_text(json.dumps({"image": image, "tag": tag, "digest": digest}), encoding="utf-8")


def version_key(pattern: re.Pattern[str], tag: str) -> tuple[int, int, int]:
    match = pattern.fullmatch(tag)
    return (int(match[1]), int(match[2]), int(match[3])) if match else (-1, -1, -1)


@contextmanager
def operation_lock(directory: Path, error: type[RuntimeError], label: str):
    if directory.is_symlink():
        raise error("管理ディレクトリがシンボリックリンクです")
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0)
    try:
        descriptor = os.open(directory / "operation.lock", flags, 0o600)
    except OSError as exc:
        raise error(f"{label}操作のロックを作成できません") from exc
    try:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise error(f"{label}の別の操作が実行中です") from exc
        yield
    finally:
        os.close(descriptor)


def serialized(error: type[RuntimeError], label: str, directory: Callable[[], Path]):
    """Decorator: one install/update/uninstall at a time, never as root. `directory` is looked up per call."""
    def decorate(fn):
        @wraps(fn)
        def call(*args, **kwargs):
            if os.geteuid() == 0:
                raise error(f"{label}の管理操作はrootで実行できません")
            with operation_lock(directory(), error, label):
                return fn(*args, **kwargs)
        return call
    return decorate


def unit_name(prefix: str, alias: str) -> str:
    return f"control-deck-{prefix}-" + re.sub(r"[^a-z0-9-]", "-", alias)


def container_name(prefix: str, alias: str) -> str:
    return f"cd-{prefix}-" + re.sub(r"[^a-z0-9-]", "-", alias)


def process_running(unit: str) -> bool:
    """常駐のランタイム（MLX・Splash）が動いているか。状態を読めないときは、動いているとみなす（止まったと決めると、もう 1 つ載せてしまう）。"""
    from app.applications import systemd as sd

    state = sd.query_status(unit)
    return state["status"] in ("RUNNING", "STARTING") or not state["readable"]


def unit_running(unit: str) -> bool:
    try:
        result = subprocess.run(["systemctl", "--user", "is-active", unit],
                                capture_output=True, text=True, timeout=15, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.stdout.strip() in ("active", "activating")


def gpu_run_args(binary: str, name: str, mounts: list[str], image: str, tail: list[str], *,
                 env: dict[str, str] | None = None, ipc_host: bool = False, image_entrypoint: str = "") -> list[str]:
    """`podman run` with the GPU handed over, on the host network (the caller binds 127.0.0.1).

    ipc_host: vLLM's workers share memory through /dev/shm, which its README asks to be the host's.
    """
    argv = [binary, "run", "--rm", "--replace", "--name", name, "--network", "host", "--init",
            "--ulimit", "host", "--device", "/dev/kfd", "--device", "/dev/dri",
            "--group-add", "keep-groups", "--security-opt", "seccomp=unconfined",
            "--stop-timeout", "30"]
    if ipc_host:
        argv.append("--ipc=host")
    for source in mounts:
        argv += ["-v", source]
    for key, value in (env or {}).items():
        argv += ["-e", f"{key}={value}"]
    if image_entrypoint:
        argv += ["--entrypoint", image_entrypoint]      # 像の既定の入口ではなく vllm 本体を直に動かす（文書専用 VLM）
    return [*argv, image, *tail]


def start_unit(unit: str, log: Path, argv: list[str], label: str) -> tuple[bool, str]:
    log.parent.mkdir(parents=True, exist_ok=True)
    runner = ["systemd-run", "--user", "--quiet", "--collect", "--unit=" + unit,
              "--property=UMask=0077", "--property=TimeoutStopSec=60",
              # SIGTERM で止めたときの `podman run` の終了値（143）は正常。journal の上でも failed と数えない。
              "--property=SuccessExitStatus=143",
              "--property=StandardOutput=append:" + str(log),
              "--property=StandardError=append:" + str(log)]
    try:
        result = subprocess.run([*runner, *argv], capture_output=True, text=True,
                                stdin=subprocess.DEVNULL, timeout=40, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return False, f"{label}を起動できませんでした"
    if result.returncode:
        return False, (result.stderr or result.stdout)[-400:].strip() or f"{label}を起動できませんでした"
    return True, ""


def stop_unit(unit: str, container: str, label: str) -> tuple[bool, str]:
    try:
        if podman():
            subprocess.run([podman(), "stop", "--ignore", "-t", "30", container],
                           capture_output=True, timeout=60, check=False)
        subprocess.run(["systemctl", "--user", "stop", unit], capture_output=True,
                       timeout=90, check=False)
        # unit が止まっても、`run --rm` の後片付けが他の podman 操作（別のランタイムの起動など）と
        # 重なると container が「Removing」のまま残り、次の起動（--replace）が待たされる
        # （2026-11-27 実機: Sly-Radiance の停止が 416 秒）。残っていれば強制で外す。
        if podman() and subprocess.run([podman(), "container", "exists", container],
                                       capture_output=True, timeout=30, check=False).returncode == 0:
            subprocess.run([podman(), "rm", "-f", "--ignore", "-t", "0", container],
                           capture_output=True, timeout=60, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return False, f"{label}モデルを停止できませんでした"
    return (False, "停止を確認できません") if unit_running(unit) else (True, "")


async def http_health(port: int) -> dict:
    try:
        async with httpx.AsyncClient(verify=shared_ssl_context(), timeout=3, trust_env=False) as client:
            res = await client.get(f"http://127.0.0.1:{port}/v1/models")
            if res.status_code != 200:
                return {"ok": False, "status_code": res.status_code}
            data = res.json().get("data")
            return {"ok": isinstance(data, list) and bool(data), "status_code": 200}
    except (httpx.HTTPError, ValueError, TypeError, AttributeError):
        return {"ok": False, "status_code": None}


async def wait_ready(alias: str, health: Callable, running: Callable[[str], bool], *,
                     timeout_seconds: int = 900) -> bool:
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        state = await health(alias)
        if state["ok"]:
            return True
        if state.get("failed"):
            return False  # the server is up but could not load its model (MLX)
        if not await asyncio.to_thread(running, alias):
            return False  # the unit exited: a startup error, the log says why
        await asyncio.sleep(0.5)          # この機械の中への軽い確かめ。長く空けると、読み終えた後の待ちになる
    return False


START_LIMIT_SECONDS = 900        # 同じメモリを分け合う機械で、載ったとも失敗とも言わない起動を諦めるまで


async def ensure_ready(runtime: str, alias: str, *, config: Callable[[str], dict | None],
                       health: Callable, running: Callable[[str], bool], start: Callable,
                       timeout_seconds: int = 900, start_allowed: bool | None = None,
                       log_path: Callable[[str], Path] | None = None,
                       stop: Callable[[str], tuple[bool, str]] | None = None) -> bool:
    """Ready for a request; starts a registered model when "要求時に自動起動" is on.

    起動の前に空き VRAM を見る（足りなければ空ける・待つ。足りないまま起動しない）。起動したのに VRAM 不足
    （OOM）で落ちたら、1 回だけ空けてやり直し、だめなら理由を残す（vram_gate）。
    """
    from app.models_mgmt import large_model_lifecycle, model_turn, vram_gate

    if (await health(alias))["ok"]:
        large_model_lifecycle.mark_used(runtime, alias)
        return True
    cfg = config(alias)
    if not cfg:
        return False
    allowed = cfg.get("on_demand_start", True) if start_allowed is None else start_allowed
    if not allowed:
        return False
    if host.unified_memory:
        # 時間切れでサーバーを止めるので、上限は要求によらず同じにする（Add-on の 180 秒などで、読み込みの途中のモデルを止めない）
        timeout_seconds = START_LIMIT_SECONDS
    try:
        async with model_turn.starting(runtime, keep=alias) as turn:
            try:
                turn.ready = await _bring_up(runtime, alias, cfg, health, running, start, timeout_seconds, log_path, stop,
                                             on_demand=start_allowed is None)
            except asyncio.CancelledError:
                # 要求が去っても、起こしたサーバーは読み込みを続ける。同じメモリを分け合う機械では、決まるまで順番を渡さない
                if host.unified_memory and await asyncio.to_thread(running, alias):
                    turn.ready = await wait_ready(alias, health, running, timeout_seconds=timeout_seconds)
                    if turn.ready:
                        large_model_lifecycle.mark_used(runtime, alias)
                raise
            finally:
                # 読み込みに失敗しても、時間切れでも、サーバーは残る（MLX）。順番の中で止め、Splash が戻れるようにする
                if host.unified_memory and not turn.ready and stop is not None and await asyncio.to_thread(running, alias):
                    await asyncio.to_thread(stop, alias)
    except model_turn.TurnRefused as exc:
        vram_gate.record_problem(alias, str(exc))
        return False
    return turn.ready


async def _bring_up(runtime, alias, cfg, health, running, start, timeout_seconds, log_path, stop, *, on_demand) -> bool:
    from app.models_mgmt import large_model_lifecycle, model_turn, vram_gate

    if not await asyncio.to_thread(running, alias):
        if on_demand:
            await model_turn.refuse_after_failure(alias)
        try:
            await large_model_lifecycle.release_for(runtime)
        except model_turn.TurnRefused:
            raise                       # 理由は ensure_ready が残す
        except RuntimeError:
            vram_gate.clear_problem(alias)
            return False
        room = await vram_gate.wait_for_room(runtime, alias, cfg)
        if not room.ok:
            vram_gate.record_problem(alias, room.detail)
            model_turn.note_failure(alias, room.detail)
            return False
        vram_gate.clear_problem(alias)      # ここから先の失敗を、前の回のメモリー不足のせいにしない
        offset = await asyncio.to_thread(vram_gate.log_size, log_path(alias)) if log_path else 0
        starting = asyncio.create_task(asyncio.to_thread(start, alias))
        try:
            ok, reason = await asyncio.shield(starting)
        except asyncio.CancelledError:
            await asyncio.wait({starting})          # 別のスレッドの起動は止まらない。終わるまで順番を渡さない
            raise
        if not ok:
            model_turn.note_failure(alias, reason)
            return False
        if not await wait_ready(alias, health, running, timeout_seconds=timeout_seconds):
            if not await _retry_after_oom(runtime, alias, cfg, offset, health, running, start,
                                          timeout_seconds, log_path, stop):
                model_turn.note_failure(alias, vram_gate.why(alias, "") or await asyncio.to_thread(_last_words, runtime, alias, log_path, offset))
                return False
    elif not await wait_ready(alias, health, running, timeout_seconds=timeout_seconds):
        return False
    vram_gate.clear_problem(alias)
    model_turn.forget_failure(alias)
    large_model_lifecycle.mark_used(runtime, alias)
    return True


def _last_words(runtime: str, alias: str, log_path, offset: int) -> str:
    """起動に失敗した理由として見せる、今回の起動のログの最後の行（鍵は伏せる）。"""
    from app.logs.service import redact_text
    from app.models_mgmt import local_llm
    from app.resources import pressure

    if pressure.was_cut(alias):
        return "この機械のメモリが足りなくなったので、モデルの読み込みを途中で止めました。使っていないアプリを閉じてから、もう一度試してください"
    module = local_llm.module_for(runtime)
    line = ""
    if log_path is not None:
        try:
            with log_path(alias).open("rb") as handle:
                size = handle.seek(0, os.SEEK_END)
                handle.seek(max(offset, size - 32768))
                line = next((text.strip() for text in reversed(handle.read().decode("utf-8", errors="replace").splitlines()) if text.strip()), "")
        except OSError:
            pass
    keys = {module.server_key()} if hasattr(module, "server_key") else set()
    return f"起動に失敗しました（{redact_text(line, keys)[:300]}）" if line else ""


async def _retry_after_oom(runtime, alias, cfg, offset, health, running, start, timeout_seconds,
                           log_path, stop) -> bool:
    """起動が VRAM 不足で落ちたときだけ、1 回空けてやり直す。それ以外の失敗は触らない。"""
    from app.models_mgmt import vram_gate

    if log_path is None or stop is None or not await asyncio.to_thread(vram_gate.failed_with_oom, log_path(alias), offset):
        return False
    await asyncio.to_thread(stop, alias)
    room = await vram_gate.wait_for_room(runtime, alias, cfg)
    if not room.ok:
        vram_gate.record_problem(alias, f"起動が VRAM 不足で落ちました。{room.detail}")
        return False
    offset = await asyncio.to_thread(vram_gate.log_size, log_path(alias))
    ok, _reason = await asyncio.to_thread(start, alias)
    if ok and await wait_ready(alias, health, running, timeout_seconds=timeout_seconds):
        return True
    names = await asyncio.to_thread(vram_gate.holders)
    vram_gate.record_problem(alias, "やり直しても VRAM 不足で起動できませんでした。GPU を持っているもの: "
                                    + ("・".join(names) or "管理外のプロセス（Add-on など）"))
    return False


def residency_key(runtime: str, instance: dict) -> str:
    return runtime + ":" + hashlib.sha256(
        (str(instance.get("alias", "")) + ":" + str(instance.get("model_path", ""))).encode("utf-8")
    ).hexdigest()[:24]


def log_tail(path: Path, lines: int = 60) -> str:
    try:
        with path.open("rb") as handle:
            handle.seek(max(0, path.stat().st_size - 32768))
            return "\n".join(handle.read().decode("utf-8", errors="replace").splitlines()[-lines:])
    except OSError:
        return ""


def server_key(path: Path) -> str:
    """サーバーと AONEXIS だけが知る鍵。最初に要るときに作る（本人だけが読める）。"""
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


def read_registry(path: Path, alias: re.Pattern[str]) -> dict[str, dict]:
    """登録の一覧（models.json）。壊れた物・形の違う行は無い物として読む。"""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {key: value for key, value in raw.items() if alias.fullmatch(key) and isinstance(value, dict)} if isinstance(raw, dict) else {}


def write_registry(path: Path, items: dict[str, dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temp, path)


def registered_at(base_url: str, items: dict[str, dict]) -> dict | None:
    """base_url がこの機械の登録済みのサーバーなら、その登録。"""
    parsed = urlsplit(str(base_url or ""))
    try:
        port = parsed.port
    except ValueError:
        return None
    if parsed.hostname not in ("127.0.0.1", "localhost"):
        return None
    return next((cfg for cfg in items.values() if port and cfg.get("port") == port), None)


def process_module_at(base_url: str) -> tuple[Any, dict] | None:
    """base_url が鍵つきの常駐（MLX・Splash）の登録なら、（ランタイムのモジュール, 登録）。"""
    from app.models_mgmt import local_llm

    for runtime in PROCESS_RUNTIMES:
        module = local_llm.module_for(runtime)
        if (cfg := module.registered(base_url)) is not None:
            return module, cfg
    return None


_IMAGE_TOKENS = 1500                 # 画像 1 枚の見積り（出力の長さを縮めるためだけに使う）


def estimate_room(messages: list, context: int) -> tuple[int, int] | None:
    """（プロンプトの多めの見積り, 文脈）。「プロンプト＋出力の上限」が文脈を超える要求を断るサーバーで、出力の上限を縮めるのに使う。
    数える口が無いので、文字の UTF-8 の 3 バイトを 1 トークンと数える（日本語 1 文字・英語 3 文字）。見積りが文脈を超えたら判断せず、
    サーバーの答えに任せる。"""
    size, images = 0, 0
    for message in messages:
        content = message.get("content") if isinstance(message, dict) else None
        for part in content if isinstance(content, list) else [message]:
            if isinstance(part, dict) and "image" in str(part.get("type") or ""):
                images += 1
            else:
                size += len(json.dumps(part, ensure_ascii=False).encode("utf-8"))
    count = size // 3 + images * _IMAGE_TOKENS + 256
    return (count, context) if count < context else None


def register(runtime: str, alias: str, wanted: dict, *, replace: bool, read: Callable[[], dict],
             write: Callable[[dict], None], running: Callable[[str], bool],
             error: type[RuntimeError], label: str, lifecycle_keys: tuple[str, ...]) -> None:
    """Add or replace one registration (the caller holds its registry lock).

    A replace that changes only the lifecycle flags is allowed while the model runs; any other
    change needs it stopped. Aliases and ports stay unique across every local runtime.
    """
    from app.models_mgmt import local_llm, model_turn

    port = int(wanted["port"])
    items = read()
    if replace and alias in items:
        changed = {key for key, value in wanted.items() if items[alias].get(key) != value}
        if changed <= set(lifecycle_keys):
            items[alias] = {**items[alias], **{key: wanted[key] for key in lifecycle_keys}}
            write(items)
            return
        if running(alias):
            raise error(f"設定を変更する前に{label}モデルを停止してください")
    elif replace:
        raise KeyError(alias)
    elif alias in items:
        raise error("同じ別名は既に登録されています")
    if any(item.get("port") == port for key, item in items.items() if key != alias):
        raise _port_conflict(error, PORT_DUPLICATE_MESSAGE.format(label=label))
    if not replace and local_llm.find(alias) is not None:
        raise error("同じ別名を使用する別のLLMがあります")
    if not replace and runtime in PROCESS_RUNTIMES and (taken := local_llm.taken_elsewhere(alias)):
        raise error(taken)
    if local_llm.port_taken_by_other_runtime(port, runtime):
        raise _port_conflict(error, PORT_TAKEN_BY_OTHER_RUNTIME_MESSAGE)
    items[alias] = wanted
    write(items)
    model_turn.forget_failure(alias)      # 設定を直したので、前の失敗では断らない


def register_scanned(runtime: str, alias: str, wanted: dict, *, replace: bool, lock, folders: tuple[Path, ...],
                     read: Callable[[], dict], running: Callable[[str], bool], error: type[RuntimeError], label: str,
                     names: dict[Path, str] | None = None, **rest) -> None:
    """register() after the model folders passed the local scan (security/model_intake). The scan runs outside the lock."""
    from app.security import model_intake

    def commit() -> None:
        register(runtime, alias, wanted, replace=replace, read=read, running=running, error=error, label=label, **rest)

    with lock:
        current = read().get(alias)
        if replace != (current is not None):
            # Preserve the normal registration error without inspecting another tree.
            commit()
            return
        if current and running(alias):
            # Lifecycle toggles must not re-scan a live model. Register rejects other edits.
            if "_local_scan" in current:
                wanted["_local_scan"] = current["_local_scan"]
            commit()
            return
    try:
        wanted["_local_scan"] = model_intake.check_registration(
            folders, source=f"{runtime}:{alias}", previous=(current or {}).get("_local_scan"), names=names)
    except model_intake.RegistrationScanError as exc:
        raise error(str(exc)) from exc
    with lock:
        if read().get(alias) != current:
            raise error("検査中にモデル設定が変わりました。最新の設定を開き直してください")
        commit()


def unregister(alias: str, *, read: Callable[[], dict], write: Callable[[dict], None],
               running: Callable[[str], bool], error: type[RuntimeError], label: str) -> dict:
    items = read()
    if alias not in items:
        raise KeyError(alias)
    if running(alias):
        raise error(f"稼働中の{label}モデルを先に停止してください")
    items.pop(alias)
    write(items)
    return {"alias": alias, "config_deleted": True, "model_files_deleted": False}
