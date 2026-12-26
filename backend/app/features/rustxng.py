"""RustXNG の設定（検索の窓口に使うか・検索サイトの結果の画面も読むか）と、RustXNG へ渡す TOML。

- 保存先は、ほかの機能の入切と同じ data/features/state.json の "rustxng"。読めない・形が違うときは、どちらも既定（SearXNG・読まない）。
- 「画面を読む」は、検索サイトの結果の HTML を読んで結果を得ること。RustXNG の既定では無効で、公開 API の検索元だけを使う。
  結果の画面の自動取得を規約で禁じている、または許可の要るサイトが含まれるので、既定は切にし、管理者が規約を確かめて入にする
  （利用者 2026-12-25「画面を読む機能を設定できるようにし、規定 OFF」。根拠は docs/research-rustxng.md）。
- TOML は上書きだけを書く（既定の設定は実行ファイルに入っている）。設定を変えたときと、起動の直前に書き直す（手で直しても戻る）。
"""
from __future__ import annotations

import asyncio
import os
from pathlib import Path

from app.features import registry, search_kinds

FEATURE = "rustxng"
PORT = 29483
_apply_lock = asyncio.Lock()
_uncertain_pending = False  # in-process fail-closed if marker storage cannot be confirmed
# 入にしたときだけ使う検索元（RustXNG の設定の名前）。DuckDuckGo・Brave・Yandex・Qwant は、サイトの側が自動の問い合わせを断っているので入れない
PAGE_ENGINES = ("yahoo japan", "bing", "mojeek")


def _home() -> Path:
    return search_kinds.script_marker(registry.FEATURES[FEATURE]).parent


def settings() -> dict:
    try:
        raw = registry._read_state().get(FEATURE)       # noqa: SLF001
    except (OSError, ValueError):
        raw = None
    raw = raw if isinstance(raw, dict) else {}
    return {"window": FEATURE if raw.get("window") == FEATURE else "searxng", "read_pages": raw.get("read_pages") is True}


def save(patch: dict) -> dict:
    state = registry._read_state()                      # noqa: SLF001
    state[FEATURE] = {**state.get(FEATURE, {}), **patch}
    registry._write_state(state)                        # noqa: SLF001
    return settings()


def config_text() -> str:
    lines = ["# AONEXIS が書く設定。起動のたびに書き直す（変えるのは 設定 → 機能と拡張 → 検索 → RustXNG）",
             "use_default_settings = true", "", "[server]", 'bind_address = "127.0.0.1"', f"port = {PORT}"]
    if settings()["read_pages"]:
        for name in PAGE_ENGINES:
            lines += ["", "[[engines]]", f'name = "{name}"', "disabled = false"]
    return "\n".join(lines) + "\n"


def write_config() -> None:
    path = _home() / "rustxng.toml"
    temp = path.with_suffix(".tmp")
    temp.write_text(config_text(), encoding="utf-8")
    os.replace(temp, path)


def _pending_path() -> Path:
    return registry._state_path().with_name("rustxng-apply.pending")


def pending() -> bool:
    # A failed or interrupted settings change cannot authorize a previously
    # running process. Unknown marker state is treated as blocked.
    if _uncertain_pending:
        return True
    try:
        _pending_path().stat()
        return True
    except FileNotFoundError:
        return False
    except OSError:
        return True


def _sync_pending_directory(path: Path) -> None:
    # If the platform/filesystem cannot persist the marker, fail closed.
    fd = os.open(path.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


async def admit_dispatch() -> bool:
    """Linearize future RustXNG search admission against the settings change.
    An already admitted request may finish; this does not cancel it.
    """
    async with _apply_lock:
        return not await asyncio.to_thread(pending)


def _mark_pending() -> None:
    global _uncertain_pending
    _uncertain_pending = True
    path = _pending_path()
    with path.open("w", encoding="utf-8") as stream:
        stream.write("RustXNG configuration not yet applied\n")
        stream.flush()
        os.fsync(stream.fileno())
    _sync_pending_directory(path)
    _uncertain_pending = False  # durable marker itself now blocks admission


def _clear_pending() -> None:
    global _uncertain_pending
    _uncertain_pending = True
    path = _pending_path()
    path.unlink(missing_ok=True)
    try:
        _sync_pending_directory(path)
    except OSError:
        # Do not claim successful application if the remove cannot be
        # persisted. Recreate the fail-closed marker if possible.
        _mark_pending()
        raise
    _uncertain_pending = False


async def _settled(operation):
    """Never release the settings lock while an authorized mutation is still running.

    asyncio.to_thread cannot cancel the worker. Reap it (and consume its
    exception) before reporting cancellation; a concurrent reapply must not
    race the previous marker/config/process operation.
    """
    task = asyncio.ensure_future(operation)
    cancelled = None
    while not task.done():
        try:
            await asyncio.wait([task])
        except asyncio.CancelledError as exc:
            cancelled = exc
    if cancelled is not None:
        if not task.cancelled():
            task.exception()
        raise cancelled
    return task.result()


async def apply(patch: dict) -> dict:
    """Persist a gate before changing an installed provider's configuration."""
    from app.workflows import searxng

    async with _apply_lock:
        installed = await asyncio.to_thread(registry.executable, FEATURE) is not None
        if patch.get("window") == FEATURE and not installed:
            raise registry.FeatureError("先に RustXNG を導入してください")
        change = "read_pages" in patch and installed
        if change:
            try:
                await _settled(asyncio.to_thread(_mark_pending))
            except OSError as exc:
                raise registry.FeatureError("RustXNG の設定更新を開始できません") from exc
        saved = await _settled(asyncio.to_thread(save, patch))
        if change:
            failed = None
            try:
                await _settled(asyncio.to_thread(write_config))
            except OSError as exc:
                failed = f"RustXNG の設定を書けません: {exc}"
            failed = await _settled(searxng.restart(searxng.RUSTXNG)) or failed
            if failed:
                raise registry.FeatureError(f"設定は保存しましたが、RustXNG に反映できませんでした（{failed}）")
            try:
                await _settled(asyncio.to_thread(_clear_pending))
            except OSError as exc:
                raise registry.FeatureError("RustXNG の設定確認に失敗しました") from exc
        return saved


def register() -> None:
    """管理アプリとして登録する（scripts/setup-rustxng.sh から呼ぶ。何度呼んでもよい）。"""
    from app.applications import systemd as sd
    from app.bootstrap import init_db
    from app.database import SessionLocal
    from app.models import ManagedApplication

    init_db()
    with SessionLocal() as db:
        app = next((a for a in db.query(ManagedApplication).all() if a.name.strip().lower() == FEATURE), None)
        if app is None:
            app = ManagedApplication(name="RustXNG", application_type="shell_script")
            db.add(app)
        app.description = "検索エンジン（直接導入）。検索の窓口に選ぶと、web.search / チャット検索 / Deep Research が利用"
        app.application_type = "shell_script"
        app.script_path = str(_home() / "run.sh")
        app.working_directory = str(_home())
        app.web_port = PORT
        app.restart_policy = "on-failure"
        app.auto_start = False                          # 検索のときに起動し、使わなければ止める（workflows/searxng.py）
        db.flush()
        app.systemd_unit_name = sd.unit_name_for(app.id)
        db.commit()
