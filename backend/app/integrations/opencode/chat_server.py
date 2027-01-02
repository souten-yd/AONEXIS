"""AI アシスタントから使う OpenCode v2 のサーバー（`opencode serve`）。

これまでチャットの OpenCode は発言ごとに `opencode run --auto --standalone` を起こし、本文の文字だけを
受け取っていた。ここでは OpenCode 2.0 の全クライアント（TUI・デスクトップ・Web）が使う API へ直接つなぎ、
本文・思考・道具の実行（入力・出力）・許可の問い合わせ・中断をそのままチャットへ流す。

- サーバーは **プロジェクト × 利用者ごとに 1 つ**。今の隔離（プロジェクトの箱では書けるのはその
  プロジェクトだけ）を保つため。systemd のユーザーユニットで起こし、Web プロセスの子にはしない。
  ControlDeck の再起動・更新の間も OpenCode の作業は続く。30 分使われなければ止める。
- パスワードは環境変数ファイル（0600）で渡し、argv に載せない。状態ファイル（0600）にも置くが、
  ログ・画面・API の応答には出さない。
- 権限は `plugins/controldeck-permission` が決める（モードは設定ディレクトリの JSON、画面から切替）。
  判断させる操作を ask にするのは provider._apply_chat_server。
- 実測: docs と memory の「opencode-v2-service-api-verified」（v2.3.0、ネットワークを切った箱で確認）。
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import threading
import logging
import os
import re
import secrets
import shutil
import socket
from urllib.parse import quote
import subprocess
import time
from collections import deque
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
from app.addons import desk_marks
from app.http_tls import shared_ssl_context
from app.integrations.opencode import child_steps
from app.models_mgmt import live_stats
from app.platforms import host

logger = logging.getLogger("control_deck.opencode.chat_server")

PORT_BASE = 18300
PORT_SPAN = 100
IDLE_SECONDS = 30 * 60
RECENT_USE_SECONDS = 120.0   # この間に使われたサーバーは、版の違いだけでは作り直さない
START_TIMEOUT = 60.0
TOOL_OUTPUT_LIMIT = 4000
_locks: dict[str, asyncio.Lock] = {}
# いま発言を処理中のサーバー（このプロセス内）。掃除の対象から外す。
_active: dict[str, int] = {}
TOUCH_SECONDS = 60
READING_SECONDS = 3.0      # モデルが長い入力を読む間、進み具合を見に行く間隔
# 何もイベントが来ないまま、この秒数たったら、serve の「動いているセッション」で実際の状態を確かめる。
# 終わりのイベントを取りこぼして接続は生きたまま、というとき、これが無いと Job が running のまま残り
# 本番の自動更新を止める（2026-12-18 の調査）。serve が動いていると答えるかぎり待ち続ける
SILENT_RECONCILE_SECONDS = 300.0
RECONCILE_RETRY_SECONDS = 30.0   # 確認が届かなかったとき、次に確かめるまで
UNREACHABLE_LIMIT = 3            # これだけ続けて届かなければ回を失敗で終える


class ChatServerError(RuntimeError):
    pass


def _require_nonconfidential() -> None:
    # None of the existing OpenCode transports attests local-only execution.
    # This is a second boundary, not an alternative to checking the conversation.
    from app.security.offline import OPENCODE_REFUSAL, in_confidential_scope

    if in_confidential_scope():
        raise ChatServerError(OPENCODE_REFUSAL)


@dataclass
class Server:
    key: str
    port: int
    password: str
    unit: str
    config: str
    project: str
    permission_file: str
    started_at: float
    last_used: float
    owner: int | None = None
    # 作業場（開発用の箱）の中で動くサーバーなら、その箱の名前。空は今までのプロジェクトの箱
    workspace: str = ""
    # 起こしたときの ControlDeck の版（コードのコミット）。本体が更新されたら、道具の一覧が古いので作り直す
    app_version: str = ""
    # 起こしたときに選べた手元のモデルと、別の機械で動く物の窓（provider.offered_models）。あとから足した物は、作り直すまで選べない
    models: list[str] | None = None

    @property
    def base(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def headers(self) -> dict[str, str]:
        token = base64.b64encode(f"opencode:{self.password}".encode()).decode()
        # HTTP のヘッダーは ASCII だけ。日本語のプロジェクト名（例: コンバータシム）でそのまま送ると、送る前に
        # UnicodeEncodeError で落ちる（2026-11-17）。OpenCode 自身も encodeURIComponent で送り、受け側で戻している
        return {"Authorization": f"Basic {token}",
                "x-opencode-directory": quote(self.project, safe="/-_.~")}


# ---- 状態 ----------------------------------------------------------------------------------

def _state_dir() -> Path:
    from app.integrations.opencode.provider import _integration_dir

    path = _integration_dir() / "chat-servers"
    path.mkdir(parents=True, exist_ok=True)
    os.chmod(path, 0o700)
    return path


def server_key(project: Path, owner_user_id: int | None, lent: list[str] | tuple[str, ...] = ()) -> str:
    """lent は、会話に触ったほかの機械。持ち主だけの会話とは、サーバーも道具の鍵も分ける（addons/desk_marks.py）。"""
    return hashlib.sha256(":".join([f"{owner_user_id}:{project.resolve()}", *sorted(lent)]).encode()).hexdigest()[:12]


def _state_path(key: str) -> Path:
    if not key.isalnum():
        raise ChatServerError("不正なサーバーキーです")
    return _state_dir() / f"{key}.json"


_APP_VERSION: str | None = None


def app_version() -> str:
    """いま動いている ControlDeck のコードの版（git のコミット）。読めなければ空（その場合は作り直しの判定をしない）。"""
    global _APP_VERSION
    if _APP_VERSION is None:
        try:
            out = subprocess.run(["git", "rev-parse", "HEAD"], cwd=str(Path(__file__).resolve().parent),
                                 capture_output=True, text=True, timeout=5)
            _APP_VERSION = out.stdout.strip() if out.returncode == 0 else ""
        except (OSError, subprocess.SubprocessError):
            _APP_VERSION = ""
    return _APP_VERSION


def _busy(key: str) -> bool:
    """このサーバーで生成中の会話の回があるか（作り直すと、その回が途中で切れる）。"""
    from app.database import SessionLocal
    from app.models import ChatMessage

    if _active.get(key, 0) > 0:
        return True    # この本体が今動かしている回がある（発言の meta に server_key が入る前でも、回の途中でも見える）
    try:
        with SessionLocal() as db:
            return db.query(ChatMessage.id).filter(
                ChatMessage.role == "assistant", ChatMessage.status == "generating",
                ChatMessage.meta_json.like(f'%"server_key": "{key}"%')).first() is not None
    except Exception:  # noqa: BLE001 - 分からなければ作り直さない（安全側）
        return True


def stale(server: Server) -> bool:
    """本体が更新された後の古いサーバーか（道具の一覧が古い）、起こした後に選べるモデルが増えたか。2026-11-29 の本番の評価: v0.208 で足した
    nexarch_team_control が、前から常駐していた会話の OpenCode に見えず、アシスタントがチームを止められなかった。"""
    from app.integrations.opencode import provider

    current = app_version()
    if current and server.app_version != current:
        return True
    if not server.workspace and server.key == server_key(Path(server.project), server.owner) and desk_marks.who(desk_marks.SERVER + server.key):
        return True                  # 持ち主のサーバーで動いている間に、ほかの機械が触った。次の会話は、印の無いサーバーで
    return server.models is not None and bool(set(provider.offered_models()) - set(server.models))


def load(key: str) -> Server | None:
    try:
        data = json.loads(_state_path(key).read_text(encoding="utf-8"))
        return Server(**data)
    except (OSError, ValueError, TypeError):
        return None


def _save(server: Server) -> None:
    path = _state_path(server.key)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp")
    tmp.write_text(json.dumps(server.__dict__), encoding="utf-8")
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def _all() -> list[Server]:
    servers = []
    for path in _state_dir().glob("*.json"):
        server = load(path.stem)
        if server is not None:
            servers.append(server)
    return servers


def _free_port() -> int:
    used = {s.port for s in _all()}
    for port in range(PORT_BASE, PORT_BASE + PORT_SPAN):
        if port in used:
            continue
        with socket.socket() as sock:
            if sock.connect_ex(("127.0.0.1", port)) != 0:
                return port
    raise ChatServerError("OpenCode のサーバーに使えるポートがありません")


# ---- 権限モード --------------------------------------------------------------------------------

def set_mode(server: Server, mode: str) -> None:
    from app.integrations.opencode.provider import CHAT_PERMISSION_MODES

    if mode not in CHAT_PERMISSION_MODES:
        raise ChatServerError("権限モードは auto / ask のどちらかです")
    _update_permission_file(server, lambda data: {**data, "mode": mode})


_permission_lock = threading.Lock()


def _scope_env(config_dir: Path) -> dict[str, str]:
    """掲示板の担当範囲の参照フォルダ（権限プラグインが編集の前に見る）。切・失敗のときは空（チャットを止めない）。"""
    try:
        from app.board import scope_guard

        return scope_guard.opencode_env(config_dir)
    except Exception:  # noqa: BLE001
        return {}
PLAN_SESSIONS_KEPT = 256
_session_agents: dict[tuple[str, str], str] = {}   # 直近に切り替えたエージェント（同じなら切り替えない）
# 会話の選択で切り替えたセッションのモデル。エージェントを切り替えても、セッションのモデルに従う役割はこれを保つ
_session_models: dict[tuple[str, str], str] = {}


def _update_permission_file(server: Server, change: Callable[[dict], dict]) -> None:
    """権限プラグインが読むファイル（{"mode", "plan_sessions"}）を書き換える。プラグインは呼ばれるたびに読む。"""
    path = Path(server.permission_file)
    with _permission_lock:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                data = {}
        except (OSError, ValueError):
            data = {}
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(change(data)), encoding="utf-8")
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)


def mark_plan_session(server: Server, session_id: str, plan: bool) -> None:
    """プランで動くセッションを権限プラグインへ知らせる。プラグインはエージェント名に加えてこれでも判断する
    （エージェント名は省略されうる。レビュー指摘 2026-11-18）。"""
    def change(data: dict) -> dict:
        sessions = [str(s) for s in data.get("plan_sessions") or [] if str(s) != session_id]
        if plan:
            sessions.append(session_id)
        return {**data, "plan_sessions": sessions[-PLAN_SESSIONS_KEPT:]}

    _update_permission_file(server, change)


def apply_mode_to_running(mode: str) -> int:
    """動いている全サーバーへ権限モードをすぐ効かせる（設定は全体で 1 つ。起こし直さない）。"""
    count = 0
    for server in _all():
        set_mode(server, mode)
        count += 1
    return count


def get_mode(server: Server) -> str:
    try:
        mode = json.loads(Path(server.permission_file).read_text(encoding="utf-8")).get("mode")
    except (OSError, ValueError):
        return "ask"
    return mode if mode in ("auto", "ask") else "ask"


# ---- 起動・停止 --------------------------------------------------------------------------------

async def _healthy(server: Server) -> bool:
    try:
        async with httpx.AsyncClient(verify=shared_ssl_context(), timeout=3, trust_env=False) as client:
            response = await client.get(f"{server.base}/api/info", headers=server.headers())
        return response.status_code == 200
    except httpx.HTTPError:
        return False


def _unit_active(unit: str) -> bool:
    systemctl = host.tool("systemctl")
    if systemctl is None:
        return False
    result = subprocess.run([systemctl, "--user", "is-active", f"{unit}.service"],
                            capture_output=True, text=True, timeout=10, check=False)
    return result.stdout.strip() in ("active", "activating")


def _stop_unit(unit: str) -> None:
    systemctl = host.tool("systemctl")
    if systemctl is not None:
        subprocess.run([systemctl, "--user", "stop", f"{unit}.service"],
                       capture_output=True, timeout=30, check=False)


def stop(key: str) -> None:
    server = load(key)
    if server is None:
        return
    _stop_unit(server.unit)
    from app.integrations.opencode import provider

    provider.release_box(Path(server.config))     # 箱の外の中継と pod（AI アシスタントの箱）
    _state_path(key).unlink(missing_ok=True)
    desk_marks.ended(desk_marks.SERVER + key)
    if server.workspace:
        # 設定は箱のホームの中（箱ごと残る）。消すのはパスワードの env-file と権限のファイルだけ
        _workspace_env_file(key).unlink(missing_ok=True)
        Path(server.permission_file).unlink(missing_ok=True)
        return
    shutil.rmtree(server.config, ignore_errors=True)


def reap_idle(now: float | None = None, *, keep: str = "") -> list[str]:
    """しばらく使われていないサーバーを止める（ensure のたびに呼ぶ）。"""
    now = now or time.time()
    stopped = []
    for server in _all():
        if server.key != keep and server.key not in _active and now - server.last_used > IDLE_SECONDS:
            stop(server.key)
            stopped.append(server.key)
    return stopped


REAP_INTERVAL_SECONDS = 5 * 60


async def idle_reap_loop() -> None:
    """使われていないサーバーを数分おきに止める。

    前は次の会話を始めたとき（ensure）にだけ reap_idle を呼んでいたので、最後に使ったサーバーは
    止まらずに残った（2026-11-21 実機: 17.5 時間使われていない箱が host network のまま 21 時間動いていた）。
    """
    while True:
        await asyncio.sleep(REAP_INTERVAL_SECONDS)
        try:
            stopped = await asyncio.to_thread(reap_idle)
            if stopped:
                logger.info("使われていない OpenCode の会話サーバーを止めました: %s", ", ".join(stopped))
        except Exception:  # noqa: BLE001 - 1 回の失敗で見張りを止めない
            logger.exception("OpenCode の会話サーバーの片付けに失敗しました")


def touch(server: Server) -> None:
    server.last_used = time.time()
    _save(server)


def _start(project: Path, owner_user_id: int | None, key: str, lent: list[str] | tuple[str, ...] = ()) -> Server:
    """設定を書き、systemd のユーザーユニットで `opencode serve` を起こす（同期。to_thread で呼ぶ）。"""
    from app.integrations.opencode import provider

    settings = provider.get_settings()
    runtime, binary = provider.active_binary()
    systemd_run = host.tool("systemd-run")
    if systemd_run is None:
        raise ChatServerError("systemd user manager を利用できません")
    endpoint = str(settings["base_url"]).rstrip("/")
    model = str(settings["model"]).strip()
    default_ref = str(settings.get("default_model") or "")
    if default_ref.startswith("controldeck/"):    # Models で選んだ OpenCode の既定（ローカル・外部のゲートウェイ経由）
        model = default_ref.split("/", 1)[1]
    config = provider._runtime_config(
        f"chat-{key}", endpoint, model, owner_user_id=owner_user_id,
        project_id=provider._managed_project_id(project), runtime=runtime, chat_server=True, lent=lent,
    )
    permission_file = config / "opencode" / "controldeck-permission.json"
    port = _free_port()
    password = secrets.token_urlsafe(24)
    env_file = config / "serve.env"
    env_file.write_text(f"OPENCODE_PASSWORD={password}\n", encoding="utf-8")
    os.chmod(env_file, 0o600)
    server = Server(key=key, port=port, password=password, unit=f"cd-opencode-chat-{key}",
                    config=str(config), project=str(project), permission_file=str(permission_file),
                    started_at=time.time(), last_used=time.time(), owner=owner_user_id, app_version=app_version(),
                    models=provider.offered_models())
    set_mode(server, str(settings.get("chat_permission_mode") or "auto"))
    command = [str(binary), "serve", "--hostname", "127.0.0.1", "--port", str(port)]
    try:
        command, launch_env = provider._launch(
            runtime, command, project, config, interactive=False,
            extra_env={"CONTROLDECK_PERMISSION_FILE": str(permission_file),
                       "CONTROLDECK_ISOLATION": provider.isolation_mode(), **_scope_env(config / "opencode")}, env_file=env_file,
        )
    except provider.CodeAgentError as exc:      # 理由をそのまま会話へ出す（以前は「CodeAgentError」とだけ出た）
        provider.release_box(config)
        shutil.rmtree(config, ignore_errors=True)
        raise ChatServerError(str(exc)) from exc
    _stop_unit(server.unit)  # 前回の残り（状態ファイルを失ったもの）
    argv = [systemd_run, "--user", "--quiet", "--collect", f"--unit={server.unit}",
            f"--working-directory={project}",
            *(["--property", f"EnvironmentFile={env_file}"] if launch_env else []),
            *(f"--setenv={k}={v}" for k, v in launch_env.items()), *command]
    result = subprocess.run(argv, capture_output=True, text=True, timeout=30, check=False)
    if result.returncode != 0:
        provider.release_box(config)
        shutil.rmtree(config, ignore_errors=True)
        raise ChatServerError(f"OpenCode のサーバーを起動できませんでした（{result.stderr.strip()[:200]}）")
    _save(server)
    return server


def _workspace_env_file(key: str) -> Path:
    return _state_dir() / f"{key}.env"


def workspace_box(project: Path, owner_user_id: int | None):
    """プロジェクトが作業場ならその箱（持ち主の会話だけ）。作業場でなければ None。

    持ち主（meta の owner）と会話の利用者が一致しなければ断る（他人の作業場へ入れない）。
    """
    from app.maintenance import sandbox, workspaces

    box = workspaces.box_for_project(project)
    if box is None:
        return None
    try:
        expected = sandbox._owner_user_id(box.owner) if box.owner else None
    except sandbox.SandboxError:
        expected = None
    if owner_user_id is None or expected is None or expected != owner_user_id:
        raise ChatServerError("この作業場は、作った人だけが使えます")
    return box


def _start_workspace(box, owner_user_id: int | None, key: str, *, network: str = "gateway") -> Server:
    """作業場（開発用の箱）の pod の中で `opencode serve` を起こす（同期。to_thread で呼ぶ）。

    設定は sandbox.opencode_config（中継を向く・鍵が無い・開発のスキル・レビュー役・モデルの順番の最初）に、
    会話サーバー用の部分（権限プラグイン・ask・question の deny・todo）を足して箱のホームへ書く。
    ControlDeck からは pod が公開する 127.0.0.1:<serve_port> で話す。パスワードは env-file（argv に出さない）。

    network: 今は "gateway"（中継だけに届く pod）のみ。秘密の会話用に "none"（network を持たない箱）を
    段 2 で足すための引数。未対応の値は断る。
    """
    from app.integrations.opencode import provider
    from app.maintenance import sandbox, workspaces

    if network != "gateway":
        raise ChatServerError(f"作業場の network は {network} にまだ対応していません")
    systemd_run = host.tool("systemd-run")
    if systemd_run is None:
        raise ChatServerError("systemd user manager を利用できません")
    _, binary = provider.active_binary()
    try:
        chain = sandbox.model_chain(box)
        if not chain:
            raise ChatServerError(sandbox.NO_MODEL_MESSAGE)
        chosen = chain[0]
        sandbox.opencode_config(box, model="auto" if "/" in chosen else chosen, work_model=chosen,
                                chat_server=True, default_model=chosen)
    except sandbox.SandboxError as exc:
        raise ChatServerError(str(exc)) from exc
    config_dir = box.home / ".config" / "opencode"
    permission_file = config_dir / "controldeck-permission.json"
    port = box.serve_port
    password = secrets.token_urlsafe(24)
    # パスワードと（使えるなら）Zen のキーを 1 つの env-file で渡す。箱のフォルダの外・0600・argv に出さない
    env_file = _workspace_env_file(key)
    lines = [f"OPENCODE_PASSWORD={password}"]
    zen_file = sandbox.zen_env_file(box)
    if zen_file is not None:
        try:
            lines.append(zen_file.read_text(encoding="utf-8").strip())
        finally:
            zen_file.unlink(missing_ok=True)
    fd = os.open(env_file, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write("\n".join(lines) + "\n")
    os.chmod(env_file, 0o600)
    server = Server(key=key, port=port, password=password, unit=f"cd-opencode-chat-{key}",
                    config=str(config_dir), project=str(box.repo), permission_file=str(permission_file),
                    started_at=time.time(), last_used=time.time(), owner=owner_user_id, app_version=app_version(), workspace=box.name,
                    models=provider.offered_models())
    set_mode(server, str(provider.get_settings().get("chat_permission_mode") or "auto"))
    command = [str(binary), "serve", "--hostname", "127.0.0.1", "--port", str(port)]
    try:
        argv_podman = sandbox.podman_argv(
            box, command, name=f"{sandbox.CONTAINER_PREFIX}{box.name}-chat", env_file=env_file,
            env={"CONTROLDECK_PERMISSION_FILE": str(permission_file), "CONTROLDECK_ISOLATION": "box",
                 "CONTROL_DECK_OPENCODE_BOX": "1", **_scope_env(config_dir)},
            need_serve_port=True)
    except sandbox.SandboxError as exc:
        env_file.unlink(missing_ok=True)
        raise ChatServerError(str(exc)) from exc
    # 前回の残り（コンテナ名が同じだと起動できない）を先に消す
    _stop_unit(server.unit)
    podman = host.tool("podman") or "podman"
    subprocess.run([podman, "rm", "-f", f"{sandbox.CONTAINER_PREFIX}{box.name}-chat"],
                   capture_output=True, timeout=60, check=False)
    argv = [systemd_run, "--user", "--quiet", "--collect", f"--unit={server.unit}",
            f"--working-directory={box.repo}", *argv_podman]
    result = subprocess.run(argv, capture_output=True, text=True, timeout=30, check=False)
    if result.returncode != 0:
        env_file.unlink(missing_ok=True)
        raise ChatServerError(f"OpenCode のサーバーを起動できませんでした（{result.stderr.strip()[:200]}）")
    _save(server)
    workspaces.touch(box)
    return server


async def ensure(project: Path, owner_user_id: int | None, *, conversation: str, network: str = "gateway") -> Server:
    """このプロジェクトのサーバーを返す。無ければ起こし、応答するまで待つ。conversation は、これを使う会話。

    プロジェクトが作業場（開発用の箱）なら、その箱の pod の中で起こす（持ち主だけ）。
    network は作業場の起動へ渡す（今は "gateway" だけ。秘密の会話用の "none" を段 2 で足す余地）。
    """
    _require_nonconfidential()
    # Reject unsupported modes before looking up an existing server or
    # resolving the project. The legacy launcher has no isolated mode either.
    if network != "gateway":
        raise ChatServerError(f"作業場の network は {network} にまだ対応していません")
    box = await asyncio.to_thread(workspace_box, project, owner_user_id)
    lent = [] if box else await asyncio.to_thread(desk_marks.who, desk_marks.TALK + conversation)
    key = server_key(project, owner_user_id, lent)
    lock = _locks.setdefault(key, asyncio.Lock())
    async with lock:
        await asyncio.to_thread(reap_idle, keep=key)
        server = await asyncio.to_thread(load, key)
        if (server is not None and await asyncio.to_thread(stale, server) and time.time() - server.last_used > RECENT_USE_SECONDS
                and not await asyncio.to_thread(_busy, key)):
            # 版の違いだけで作り直すのは、回が無く、しばらく使われていないときだけ。回の途中・始まる直前
            # （ensure から run_turn の間は _busy にも見えない）で止めると、その回が Job ごと消えて発言が残る
            logger.info("本体が更新されたので、会話の OpenCode のサーバー %s を作り直します", key)
            await asyncio.to_thread(stop, key)
            server = None
        if server is not None and not await _healthy(server) and (key in _active or await asyncio.to_thread(_busy, key)):
            # 回の途中の一時的な応答の遅れ（読み込みの重さなど）で作り直さない。数回確かめ直し、それでも応じなければ作り直す
            # （その回は run_turn が「イベントが途切れた」で終わり、発言は failed で締まる。回の途中で作り直すのは最後の手段）
            for _ in range(3):
                await asyncio.sleep(2)
                if await _healthy(server):
                    break
            else:
                logger.warning("回の途中の OpenCode のサーバー %s が応じないので作り直します", key)
        if server is not None and await _healthy(server):
            await asyncio.to_thread(touch, server)
            await asyncio.to_thread(desk_marks.started, key, conversation, server.workspace)
            if box is not None:
                from app.maintenance import workspaces

                await asyncio.to_thread(workspaces.touch, box)
            return server
        if server is not None:
            await asyncio.to_thread(stop, key)
        if box is not None:
            server = await asyncio.to_thread(_start_workspace, box, owner_user_id, key, network=network)
        else:
            server = await asyncio.to_thread(_start, project, owner_user_id, key, lent)
        await asyncio.to_thread(desk_marks.started, key, conversation, server.workspace)
        deadline = time.monotonic() + START_TIMEOUT
        while time.monotonic() < deadline:
            if await _healthy(server):
                return server
            if not await asyncio.to_thread(_unit_active, server.unit):
                break
            await asyncio.sleep(0.5)
        await asyncio.to_thread(stop, key)
        raise ChatServerError("OpenCode のサーバーが応答しませんでした")


async def resolve_project(project_name: str = "", project_path: str = "") -> Path:
    """チャットで指定されたプロジェクト（CodeDEV の名前・取り込むフォルダ・既定）を決める。"""
    from app.files import service as files
    from app.integrations.opencode import provider

    if project_name.strip():
        project = Path((await asyncio.to_thread(provider.ensure_project, project_name))["path"])
    elif project_path.strip():
        from app.maintenance import workspaces

        # 作業場（開発用の箱）の作業ツリーは取り込まずそのまま使う（持ち主の確認は ensure）
        direct = Path(project_path.strip()).expanduser()
        if await asyncio.to_thread(workspaces.box_for_project, direct) is not None:
            return await asyncio.to_thread(direct.resolve)
        imported = await asyncio.to_thread(provider.import_project, project_path)
        project = Path(imported["path"])
    else:
        raw = (await asyncio.to_thread(provider.get_settings)).get("project_path") or ""
        if not raw:
            raise ChatServerError("プロジェクトを指定してください")
        project = files.resolve(raw)
    if not await asyncio.to_thread(project.is_dir):
        raise ChatServerError("プロジェクトはディレクトリを指定してください")
    return await asyncio.to_thread(project.resolve)


# ---- API -----------------------------------------------------------------------------------

async def _call(server: Server, method: str, path: str, body: dict | None = None) -> Any:
    _require_nonconfidential()
    try:
        async with httpx.AsyncClient(verify=shared_ssl_context(), timeout=30, trust_env=False) as client:
            response = await client.request(method, f"{server.base}{path}", headers=server.headers(),
                                             json=body)
    except httpx.HTTPError as exc:
        raise ChatServerError(f"OpenCode のサーバーにつながりません（{type(exc).__name__}）") from exc
    if response.status_code == 404:
        return None
    if response.status_code >= 400:
        raise ChatServerError(f"OpenCode の API がエラーを返しました（HTTP {response.status_code}）")
    if not response.content:
        return {}
    payload = response.json()
    return payload.get("data", payload) if isinstance(payload, dict) else payload


async def session_exists(server: Server, session_id: str) -> bool:
    if not session_id.startswith("ses_"):
        return False
    return bool(await _call(server, "GET", f"/api/session/{session_id}"))


async def create_session(server: Server, title: str) -> str:
    data = await _call(server, "POST", "/api/session",
                       {"title": title[:80] or "AI アシスタント", "location": {"directory": server.project}})
    session_id = str((data or {}).get("id") or "")
    if not session_id:
        raise ChatServerError("OpenCode のセッションを作れませんでした")
    return session_id


async def interrupt(server: Server, session_id: str) -> None:
    await _call(server, "POST", f"/api/session/{session_id}/interrupt", {})


async def reply_permission(server: Server, session_id: str, request_id: str, decision: str) -> None:
    if decision not in ("once", "always", "reject"):
        raise ChatServerError("許可の返答は once / always / reject のいずれかです")
    await _call(server, "POST", f"/api/session/{session_id}/permission/{request_id}/reply",
                {"decision": decision})


async def events(server: Server) -> AsyncIterator[dict]:
    """/api/event（SSE）のイベントを 1 件ずつ返す。"""
    _require_nonconfidential()
    timeout = httpx.Timeout(connect=10, read=None, write=10, pool=10)
    async with httpx.AsyncClient(verify=shared_ssl_context(), timeout=timeout, trust_env=False) as client:
        async with client.stream("GET", f"{server.base}/api/event",
                                 headers={**server.headers(), "Accept": "text/event-stream"}) as response:
            if response.status_code != 200:
                raise ChatServerError(f"OpenCode のイベントを読めません（HTTP {response.status_code}）")
            async for line in response.aiter_lines():
                if line.startswith("data:"):
                    try:
                        yield json.loads(line[5:].strip())
                    except ValueError:
                        continue


def _tool_text(content: Any) -> str:
    parts = []
    for item in content or []:
        if isinstance(item, dict) and item.get("type") == "text":
            parts.append(str(item.get("text") or ""))
    text = "\n".join(parts)
    return text if len(text) <= TOOL_OUTPUT_LIMIT else text[:TOOL_OUTPUT_LIMIT] + "\n…（以下省略）"


Callback = Callable[[dict], Awaitable[None]]


async def _session_active(server: Server, session_id: str) -> bool:
    """このセッションがまだ処理中か（つなぎ直したあと、途中で終わっていないかを確かめる）。"""
    try:
        active = await _call(server, "GET", "/api/session/active")
    except ChatServerError:
        return True  # 分からなければ待ち続ける
    return session_id in json.dumps(active)


AGENTS = ("build", "plan")
FOLLOW_UP_SECONDS = 20.0   # 親のターンが終わってから、裏の子の結果で続きを始めるまで待つ長さ
BACKGROUND_CHECK_SECONDS = 15.0   # イベントを取りこぼしても止まらないよう、裏の子の状態を確かめる間隔
BACKGROUND_MAX_SECONDS = 60 * 60.0   # 裏の子を待つ上限（2026-12-20 に 4 時間から 60 分へ。固まった子が親を最大 4 時間止めた）
CHILD_TOUCH_SECONDS = 10.0   # 子のイベントを受けても、画面へ「最後に動いた時刻」を送る間隔の下限
_BACKGROUND_RE = re.compile(r"working in the background \(sessionID:\s*(ses_[A-Za-z0-9]+)\)")


def _background_child(tool: dict) -> str | None:
    if tool.get("name") not in ("subagent", "task"):
        return None
    found = _BACKGROUND_RE.search(str(tool.get("output") or ""))
    return found.group(1) if found else None


# 子が本当に動いていると分かるイベント（モデルが答え始めた後にしか来ない）
MOVING = ("session.text.", "session.reasoning.", "session.tool.")
WAITING_CHECK_SECONDS = 15.0     # 裏の子がモデルの順番待ちか確かめる間隔


def child_activity(tool: dict | None, now: float) -> bool:
    """子エージェントのイベントを受けたとき、道具の行に「最後に動いた時刻」を書く。書いたら True（画面へ送る）。

    イベントは文字ごとに届くので、送るのは CHILD_TOUCH_SECONDS ごとにする。止まって見える子を画面で見分けるため
    （2026-11-23 利用者の通し: ローカルの遅い子が 1 時間近く動き、動いているのか分からなかった）。"""
    if tool is None or tool.get("status") != "running":
        return False
    last = float(tool.get("last_active_at") or 0)
    if last and now - last < CHILD_TOUCH_SECONDS:
        return False
    tool["last_active_at"] = max(last, now)   # 戻さない（古い時刻で上書きしない）
    return True


def _child_agent_models(server: Server) -> tuple[str, dict[str, str]]:
    """（親のモデル名, {子エージェント名: モデル名}）。session の設定（opencode.json）から読む。"""
    base = Path(server.config)
    for path in (base / "opencode" / "opencode.json", base / "opencode.json"):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        parent = str(data.get("model") or "").removeprefix("controldeck/")
        agents = data.get("agents") or data.get("agent") or {}
        out = {name: str(spec.get("model") or "").removeprefix("controldeck/") or parent
               for name, spec in (agents.items() if isinstance(agents, dict) else ())
               if isinstance(spec, dict) and spec.get("mode") == "subagent"}
        return parent, out
    return "", {}


def child_card_info(server: Server, ref: dict, since: float | None = None) -> dict:
    """子のカードの機械名・外部の印・親へ戻した理由（child_models.card_info）。表示だけなので失敗しても空。"""
    from app.integrations.opencode import child_models

    try:
        parent = _child_agent_models(server)[0]
        model = f"{ref['providerID']}/{ref['id']}"
        value = ref["id"] if ref["providerID"] == "controldeck" else model     # Zen は provider 付きのまま
        return child_models.card_info(value, parent, since)
    except Exception:  # noqa: BLE001
        return {}


def publish_child_state(server: Server, running: dict[str, int] | None = None) -> None:
    """権限プラグインへ、子ごとのモデルと同時数の上限・今動いている子の数を知らせる（child_models）。
    同じモデルを取り合う子は、モデルのスロット数までしか起こさない（親が待つ前提で、同時 1 なら 1 本ずつ）。"""
    from app.integrations.opencode import child_models

    try:
        parent, agent_models = _child_agent_models(server)
        state = child_models.limits_for(agent_models, parent)
    except Exception:  # noqa: BLE001 - 上限が決められなくても会話は止めない（プラグインは上限なしで動く）
        logger.exception("子の同時数の上限を決められませんでした")
        return
    state["running"] = dict(running or {})
    state["updated_at"] = time.time()
    _update_permission_file(server, lambda data: {**data, "children": state})


def _agent_model_ref(server: Server, agent: str, follow: str = "") -> dict | None:
    """役割（エージェント）のモデル。設定の agents.<agent>.model、無ければ全体の model（`provider/モデル`）。

    OpenCode v2 は主のエージェントを切り替えても、セッションのモデルは変えない（2026-11-22 実測: プランに
    切り替えても既定のモデルのまま答えた）。役割ごとのモデル（計画＝別のモデルなど）を効かせるため、
    エージェントを切り替えるときにセッションのモデルも切り替える。子エージェントは設定のモデルが効く。"""
    base = Path(server.config)
    for path in (base / "opencode" / "opencode.json", base / "opencode.json"):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        agents = data.get("agents") or data.get("agent") or {}
        spec = agents.get(agent) if isinstance(agents, dict) else None
        value = str((spec.get("model") if isinstance(spec, dict) else "") or data.get("model") or "")
        if follow and value == str(data.get("model") or ""):
            value = follow      # 役割がセッションのモデルに従うなら、会話で選んだモデルのまま（別に指定した役割は変えない）
        provider_id, _, model_id = value.partition("/")
        return {"providerID": provider_id, "id": model_id} if provider_id and model_id else None
    return None


async def switch_model(server: Server, session_id: str, model: str) -> None:
    """このセッションのモデルを chain の次へ切り替える（使用量の上限で失敗したときに呼び出し元が使う）。

    モデルの参照は _agent_model_ref と同じ形（{"providerID", "id"}）。モデル名は `provider/モデル`。
    """
    provider_id, _, model_id = str(model).partition("/")
    if not provider_id or not model_id:
        raise ChatServerError(f"モデルの指定が正しくありません: {model}")
    if await _call(server, "POST", f"/api/session/{session_id}/model",
                   {"model": {"providerID": provider_id, "id": model_id}}) is None:
        raise ChatServerError("OpenCode のセッションが見つかりません")
    if len(_session_models) > 1024:
        _session_models.clear()
    _session_models[(server.key, session_id)] = str(model)


def context_max_of(server: Server, model: str) -> int | None:
    """`provider/モデル` の窓の大きさ（統計の 5K/20K の分母）。チェーンでモデルを切り替えた後に
    呼び出し元が run_turn へ渡すために使う。分からなければ None = 送らない。"""
    from app.integrations.opencode import provider

    pid, _, model_id = str(model).partition("/")
    if not model_id:
        return None
    if pid == "controldeck":
        return provider.model_context_window(model_id)
    from app.models_mgmt import model_limits

    return model_limits.local(pid, model_id)[0]


async def switch_agent(server: Server, session_id: str, agent: str) -> None:
    """このセッションのエージェントを切り替える（build＝作る・直す、plan＝計画だけで何も変えない）。"""
    if agent not in AGENTS:
        raise ChatServerError(f"未対応のエージェントです: {agent}")
    if _session_agents.get((server.key, session_id)) == agent:
        return
    # 先に権限プラグインへ知らせる（切り替えの途中でも、プランの間は止める側に倒す）
    await asyncio.to_thread(mark_plan_session, server, session_id, agent == "plan")
    if await _call(server, "POST", f"/api/session/{session_id}/agent", {"agent": agent}) is None:
        raise ChatServerError("OpenCode のセッションが見つかりません")
    # v2 は名前を確かめずに 204 を返す（実測）。読み直して本当に切り替わったかを確かめる
    session = await _call(server, "GET", f"/api/session/{session_id}")
    if isinstance(session, dict) and session.get("agent") not in (None, agent):
        raise ChatServerError(f"OpenCode のエージェントを {agent} に切り替えられませんでした")
    # 役割のモデルへ切り替える（無ければそのまま）。失敗しても会話は止めない（今のモデルで続く）
    ref = await asyncio.to_thread(_agent_model_ref, server, agent, _session_models.get((server.key, session_id), ""))
    if ref and await _call(server, "POST", f"/api/session/{session_id}/model", {"model": ref}) is None:
        logger.warning("OpenCode のセッションのモデルを %s へ切り替えられませんでした", f"{ref['providerID']}/{ref['id']}")
    if len(_session_agents) > 1024:
        _session_agents.clear()
    _session_agents[(server.key, session_id)] = agent


async def session_is_active(server: Server, session_id: str) -> bool:
    return session_id in json.dumps(await _call(server, "GET", "/api/session/active") or [])


async def _required(server: Server, method: str, path: str, body: dict | None = None) -> Any:
    """見つからない（404）を成功として扱わない。"""
    result = await _call(server, method, path, body)
    if result is None:
        raise ChatServerError("OpenCode のセッションが見つかりません")
    return result


def estimate_delta_tokens(text: str) -> int:
    """delta の文字列からトークン数を見積もる。ASCII は 4 文字で 1、それ以外（日本語など）は 1 文字で 1。

    根拠: 2026-11-27 利用者「7 秒・7.5 tok/s・599 tok と出る（599÷7≒85 のはず）」。届いた delta の
    「回数」をトークン数としていたが、1 回の delta に複数のトークンが入る。chat_compaction の見積もりは
    文書の予算用（意図的に高く・メッセージ dict 単位）で単位が違い、ここでは使えない。"""
    if not text:
        return 0
    ascii_chars = sum(1 for ch in text if ord(ch) < 128)
    return ascii_chars // 4 + (len(text) - ascii_chars)


def step_used_tokens(usage: dict | None) -> int | None:
    """step 完了イベントの使用量から、その step で生成した分（output + reasoning）を数える。

    OpenCode v2.4.2 の session.step.ended / session.step.failed は tokens {input, output, reasoning,
    cache…} を持つ（本体の schema で確認。reasoning は output とは別枠）。無い・読めなければ None。"""
    if not isinstance(usage, dict):
        return None
    try:
        values = [int(v) for v in (usage.get("output"), usage.get("reasoning")) if v is not None]
    except (TypeError, ValueError):
        return None
    return sum(values) if values else None


def step_prompt_tokens(usage: dict | None) -> int | None:
    """step 完了イベントの使用量から、その step の入力（プロンプト）の分を数える。

    input + cache の読み書き（OpenCode v2.4.2 の schema: tokens {input, …, cache: {read, write}}）。
    UI の「使っている量/全体」（2026-11-27 依頼）の分子。無い・読めなければ None。"""
    if not isinstance(usage, dict):
        return None
    cache = usage.get("cache") if isinstance(usage.get("cache"), dict) else {}
    try:
        values = [int(v) for v in (usage.get("input"), cache.get("read"), cache.get("write")) if v is not None]
    except (TypeError, ValueError):
        return None
    return sum(values) if values else None


# 途中で伝えた要望が、まだ届いていないかもしれないセッション
_steered: set[str] = set()


async def _steer_pending(server: Server, session_id: str) -> bool:
    """最後の段の途中で伝えると、回の終わりの後に次の実行が始まる。それを待つか。"""
    if session_id not in _steered:
        return False
    _steered.discard(session_id)
    try:
        return bool(await _call(server, "GET", f"/api/session/{session_id}/inbox"))
    except ChatServerError:
        return False


async def steer_turn(server: Server, session_id: str, text: str) -> None:
    """作業中のセッションへ伝える。今の道具が終わったところでモデルに届く（実測 2026-11-18）。"""
    await _required(server, "POST", f"/api/session/{session_id}/prompt", {"text": text, "delivery": "steer"})
    _steered.add(session_id)


async def turn_changes(server: Server, session_id: str, message_id: str) -> list[dict]:
    """その依頼の回で変わったファイル（from だけ渡すと、その回の分が返る。実測 2026-11-18）。"""
    data = await _call(server, "GET", f"/api/session/{session_id}/diff?from={quote(message_id, safe='')}")
    return [item for item in (data or []) if isinstance(item, dict) and item.get("file")]


async def revert_turn(server: Server, session_id: str, message_id: str) -> None:
    """その依頼の前へ戻す（ファイルとセッションの両方）。確定に失敗したら元へ戻す。"""
    await _required(server, "POST", f"/api/session/{session_id}/revert/stage", {"messageID": message_id, "files": True})
    try:
        await _required(server, "POST", f"/api/session/{session_id}/revert/commit")
    except ChatServerError:
        await _call(server, "DELETE", f"/api/session/{session_id}/revert")
        raise


def retry_reason(data: dict) -> str:
    """OpenCode がやり直す理由の 1 行（待ちの行に出す）。モデルを載せられない理由は、狭い画面でも読めるよう先頭に置く。"""
    error = data.get("error") if isinstance(data.get("error"), dict) else {}
    lines = str(error.get("message") or "").strip().splitlines()
    reason = lines[0].split("を載せられませんでした: ", 1)[-1].strip()[:160] if lines else ""
    return f"{reason}（再試行を待っています）" if reason else "再試行を待っています"


async def run_turn(server: Server, session_id: str, text: str, *,
                   on_text: Callable[[str], Awaitable[None]],
                   on_reasoning: Callable[[str], Awaitable[None]],
                   on_tool: Callback, on_permission: Callback, agent: str = "build",
                   on_status: Callback | None = None, files: list[dict] | None = None,
                   context_max: int | None = None,
                   before_prompt: Callable[[], Awaitable[None]] | None = None) -> dict:
    """1 回分の発言を送り、終わるまでイベントを呼び出し元へ渡す。中断されたら OpenCode も止める。

    子エージェント（このセッションから作られた別セッション）の許可の問い合わせも渡す
    （答えないと親の発言が止まり続けるため）。許可には sessionID を添える（返答先）。
    context_max は呼び出し元が分かっているときだけ渡す（チェーンでモデルを切り替えた後など。
    無ければセッションの設定のモデルから読む）。
    戻り値: {"status": "succeeded" | "failed" | "interrupted", "error": str}
    """
    _require_nonconfidential()
    queue: asyncio.Queue[dict | None] = asyncio.Queue()
    ready = asyncio.Event()

    async def reader() -> None:
        attempts = 0
        while attempts < 5:
            try:
                async for event in events(server):
                    if event.get("type") == "server.connected":
                        if attempts:
                            await queue.put({"type": "__reconnected"})
                        ready.set()
                        attempts = 0
                    await queue.put(event)
            except (httpx.HTTPError, ChatServerError) as exc:
                logger.warning("OpenCode のイベントが切れました（つなぎ直します）: %s", exc)
            attempts += 1
            ready.set()
            await asyncio.sleep(1)
        await queue.put(None)

    _active[server.key] = _active.get(server.key, 0) + 1
    task = asyncio.create_task(reader())
    tools: dict[str, dict] = {}
    family = {session_id}          # このセッションと、そこから作られた子
    last_touch = time.monotonic()
    last_event = time.monotonic()   # 最後に本物のイベントが届いた時刻（__tick は数えない）
    # 裏で動く子エージェント（レビューなど）。親のターンは依頼した時点で一度終わり、子が終わると親が続きを動かす。
    # 親の 1 回目の終わりで聞くのをやめると、続き（レビューの結果）が画面に届かなかった（2026-11-18 本番）
    background: dict[str, str] = {}     # 子のセッション ID → 道具の ID
    follow_up_until = 0.0               # 親のターンの後、結果を受けた続きが始まるのを待つ期限
    follow_up_due = False               # 親がまだ受け取っていない子の完了がある
    ended_children: set[str] = set()    # 道具の結果より先に終わった子
    background_since = 0.0
    last_check = 0.0
    last_wait_check = 0.0
    tracks: dict[str, child_steps.ChildTrack] = {}   # 子のセッション ID → 子の動き（親の Task の行の child）
    root_children: set[str] = set()                 # 親のセッションの直下の子（孫は子の道具の 1 行にする）
    parent_running = False
    unreachable = 0                     # 続けて OpenCode に届かなかった確認の回数
    resumed = False
    needs_break = False
    phase = ""
    phase_detail = ""
    deltas: deque[tuple[float, int]] = deque()   # (届いた時刻, 見積もりのトークン) — 直近 4 秒の tok/s 用
    last_status = 0.0
    actual_tokens = 0      # step 完了イベントの使用量の合計（正しい値が届いた分）
    step_output = 0       # 直近 step の出力だけ。前の step は次の入力に含まれる。
    pending_estimated = 0  # 最後の step 完了以降に delta から見積もった分
    prompt_tokens: int | None = None   # step 完了イベントから届いた入力の分（直近の値。届くまでは None）

    def count_delta(text: str) -> None:
        nonlocal pending_estimated
        estimated = estimate_delta_tokens(text)
        pending_estimated += estimated
        deltas.append((time.monotonic(), estimated))

    async def status(next_phase: str, detail: str = "", *, force: bool = False) -> None:
        nonlocal phase, phase_detail, last_status
        now = time.monotonic()
        while deltas and now - deltas[0][0] > 4.0:
            deltas.popleft()
        if on_status is None or (next_phase == phase and not force and now - last_status < 1.0):
            return
        phase, phase_detail, last_status = next_phase, detail, now
        await on_status({"phase": next_phase, "detail": detail,
                         "tok_per_sec": round(sum(tokens for _, tokens in deltas) / 4.0, 1),
                         "gen_tokens": actual_tokens + pending_estimated,
                         # コンテキストの使用量（使っている量/全体）。chat_persist（ふつうのチャット）と同じ形。
                         # used_tokens は分子: 直近 step の入出力＋その step の後に出た分。全 step の gen_tokens
                         # を足すと前の step の出力が直近 step の入力に既に入っていて二重になるため、別に送る
                         "prompt_tokens": prompt_tokens, "context_max": context_max,
                         "used_tokens": (prompt_tokens + step_output + pending_estimated) if prompt_tokens is not None else None})

    def finished_waiting() -> bool:
        return not background and not parent_running and time.monotonic() >= follow_up_until

    async def publish_children() -> None:
        running: dict[str, int] = {}
        for tool_id in background.values():
            spec = (tools.get(tool_id) or {}).get("input")
            name = str((spec or {}).get("agent") or (spec or {}).get("subagent_type") or "") if isinstance(spec, dict) else ""
            if name:
                running[name] = running.get(name, 0) + 1
        await asyncio.to_thread(publish_child_state, server, running)

    settle_at: dict[str, float] = {}          # 道具の ID → 次にカードの機械を見直す時刻

    async def settle(tool: dict) -> None:
        """子のカードの機械を、実際に送った所に合わせる（child_models.settle_card）。"""
        from app.integrations.opencode import child_models

        if await asyncio.to_thread(child_models.settle_card, tool):
            await on_tool(tool)

    async def refresh_waiting() -> None:
        """裏の子がモデルの順番待ちをしていれば、道具の行に印を付ける（「止まっているかも」と見分けるため）。"""
        from app.integrations.opencode import child_models

        parent_model = (await asyncio.to_thread(_child_agent_models, server))[0]
        for tool_id in set(background.values()):
            tool = tools.get(tool_id)
            if tool is None or tool.get("status") != "running":
                continue
            model = str(tool.get("model") or "").partition("/")[2] or parent_model
            await settle(tool)
            if not tool.get("machine") and tool.get("model"):          # 起こした時は、動く所が決まっていなかった
                provider_id, _, name = str(tool["model"]).partition("/")
                info = await asyncio.to_thread(child_card_info, server, {"providerID": provider_id, "id": name}, tool.get("started_at"))
                if info.get("machine"):
                    tool.update({"note": "", **{k: v for k, v in info.items() if v}})
                    await on_tool(tool)
            state = await asyncio.to_thread(child_models.waiting_state, model, tool.get("started_at"))
            if state != tool.get("waiting"):
                if state:
                    tool["waiting"] = state
                else:
                    tool.pop("waiting", None)
                await on_tool(tool)

    async def child_ended(child: str, kind: str) -> None:
        from app.integrations.opencode import child_models

        nonlocal follow_up_due, follow_up_until
        tool = tools.get(background.pop(child, ""), None)
        await publish_children()
        if tool is not None:
            ok = kind.endswith("succeeded")
            if child in tracks:
                tracks[child].finish(ok, time.time())
                tracks[child].export(time.time())
            await asyncio.to_thread(child_models.settle_card, tool, over=True)
            tool["status"] = "completed" if ok else "failed"
            tool["output"] = "裏のエージェントが終わりました" if ok else "裏のエージェントが途中で止まりました"
            tool["ended_at"] = time.time()
            await on_tool(tool)
        follow_up_due = True
        if not parent_running:
            follow_up_until = time.monotonic() + FOLLOW_UP_SECONDS
            if not background:
                await status("waiting", "裏のエージェントの結果を受け取っています", force=True)

    async def reconcile() -> None:
        """イベントを取りこぼしても、実際に動いているセッションから状態を合わせる。"""
        nonlocal parent_running, follow_up_until, last_check, unreachable
        last_check = time.monotonic()
        try:
            active = json.dumps(await _call(server, "GET", "/api/session/active"))
        except ChatServerError:
            # 届かないことを数える。黙って待ち続けると、サーバーが起こし直された後に回が永久に終わらない
            unreachable += 1
            last_check = time.monotonic() - SILENT_RECONCILE_SECONDS + RECONCILE_RETRY_SECONDS
            return
        unreachable = 0
        for child in list(background):
            if child not in active:
                await child_ended(child, "session.execution.succeeded")
        was_running, parent_running = parent_running, session_id in active
        if was_running and not parent_running and follow_up_due:
            follow_up_until = time.monotonic() + FOLLOW_UP_SECONDS

    def track_for(sid: str) -> child_steps.ChildTrack | None:
        """子のセッションの動きの入れ物。直下の子だけ。親の Task の道具のうち、まだ子が付いていない一番古い行へ結ぶ
        （裏で動く子は、道具の結果で正しい行へ結び直す）。"""
        if sid in tracks:
            return tracks[sid]
        # 裏で動く子は、道具の結果（"working in the background"）から分かった ID で、その行が持ち主と決まっている。
        # session.created を受けていない（family・root_children に無い）ことがあるので、ここで直に結ぶ
        # （2026-12-20 本番: レビュー係の last_active_at は動くのに、子の道具・文章が 1 件も出なかった）。
        if sid in background and background[sid] in tools:
            tracks[sid] = child_steps.ChildTrack(tools[background[sid]])
            return tracks[sid]
        if sid not in root_children:
            return None
        taken = {id(t.tool) for t in tracks.values()}
        free = [t for t in tools.values() if t.get("name") in child_steps.SUBAGENT_TOOLS
                and t.get("status") == "running" and id(t) not in taken]
        if not free:
            return None
        tracks[sid] = child_steps.ChildTrack(min(free, key=lambda t: t.get("started_at") or 0))
        return tracks[sid]

    async def flush_children(*, force: bool = False) -> None:
        now = time.time()
        for track in list(tracks.values()):
            if track.dirty and (force or track.due(now)):
                track.export(now)
                await on_tool(track.tool)

    def children_dirty() -> bool:
        return any(track.dirty for track in tracks.values())

    async def stop_children(reason: str) -> None:
        from app.integrations.opencode import child_models

        for child, tool_id in list(background.items()):
            try:
                await interrupt(server, child)
            except ChatServerError:
                logger.warning("裏のエージェントの中断を伝えられませんでした")
            tool = tools.get(tool_id)
            if tool is not None:
                if child in tracks:
                    tracks[child].finish(False, time.time())
                    tracks[child].export(time.time())
                await asyncio.to_thread(child_models.settle_card, tool, over=True)
                tool.update(status="failed", output=reason, ended_at=time.time())
                await on_tool(tool)
        background.clear()

    message_id = ""
    try:
        await asyncio.wait_for(ready.wait(), timeout=15)
        await publish_children()   # 子の同時数の上限をプラグインへ（今動いている子は background の分）
        # 毎回そろえる（前の発言がプランでも、今回がビルドならビルドで動く）
        await switch_agent(server, session_id, agent)
        # セッションのモデルの窓（コンテキストの上限。分からなければ None = 送らない）。1 回だけ読む。
        # チェーンでモデルを切り替えた後は呼び出し元が渡した値を使う
        if context_max is None:
            follow = _session_models.get((server.key, session_id), "")
            ref = await asyncio.to_thread(_agent_model_ref, server, agent, follow)
            if ref and ref.get("id"):
                context_max = await asyncio.to_thread(context_max_of, server, f"{ref['providerID']}/{ref['id']}")
        # 画像は data: の URI で発言に添付する（OpenCode が読み、画像を受け取れるモデルにそのまま渡す）
        if before_prompt is not None:
            await before_prompt()
        prompted = await _call(server, "POST", f"/api/session/{session_id}/prompt",
                               {"text": text, **({"files": files} if files else {})})
        message_id = str((prompted or {}).get("id") or "")   # この回の変更を調べる・取り消す目印
        if message_id and on_status:                         # 止めた回でも変更を確かめられるよう、先に知らせる
            await on_status({"phase": "waiting", "message_id": message_id})
        parent_running = True
        await status("waiting", "モデルの応答を待っています", force=True)
        while True:
            waiting_background = not parent_running and bool(background or follow_up_until)
            try:
                event = await asyncio.wait_for(queue.get(), timeout=(2.0 if waiting_background else READING_SECONDS if on_status and parent_running else TOUCH_SECONDS)
                                               if not children_dirty() else child_steps.FLUSH_SECONDS)
            except asyncio.TimeoutError:
                event = {"type": "__tick"}
            waiting_background = not parent_running and bool(background or follow_up_until)
            if waiting_background and event.get("type") != "__reconnected":
                if time.monotonic() - last_check >= BACKGROUND_CHECK_SECONDS:
                    await reconcile()
                if finished_waiting():
                    return {"status": "succeeded", "error": "", "message_id": message_id}
                if background and time.monotonic() - background_since > BACKGROUND_MAX_SECONDS:
                    await stop_children(f"裏の子が {int(BACKGROUND_MAX_SECONDS // 60)} 分たっても終わらないため、止めました。結果は届いていません（続けるなら、範囲を小さくして頼み直すか、自分でやってください）")
                    return {"status": "succeeded", "error": "", "message_id": message_id}
            if time.monotonic() - last_touch >= TOUCH_SECONDS:
                last_touch = time.monotonic()
                await asyncio.to_thread(touch, server)   # 長い作業や許可待ちの間に掃除されないように
            if event is None:
                return {"status": "failed", "error": "OpenCode のイベントが途切れました", "message_id": message_id}
            kind = str(event.get("type") or "")
            if tracks:
                await flush_children()      # 子の動きが止んでも、溜まった分は 1 秒以内に画面へ出す
            if kind == "__reconnected":
                was_running = parent_running
                await reconcile()
                if was_running and not parent_running:
                    resumed = True
                if finished_waiting():
                    return {"status": "succeeded", "error": "", "message_id": message_id}  # 切れている間に終わっていた
                continue
            if kind == "__tick":
                now = time.monotonic()
                if parent_running and phase in ("waiting", "prefill") and now - last_event >= READING_SECONDS:
                    model = (await asyncio.to_thread(_child_agent_models, server))[0]
                    if read := live_stats.reading(model):
                        await status("prefill", f"モデルが入力を読んでいます（{read[0]:,} / {read[1]:,} トークン）", force=True)
                if background and now - last_wait_check >= WAITING_CHECK_SECONDS:
                    last_wait_check = now
                    await refresh_waiting()
                if parent_running and now - last_event >= SILENT_RECONCILE_SECONDS and now - last_check >= SILENT_RECONCILE_SECONDS:
                    await reconcile()
                    if unreachable >= UNREACHABLE_LIMIT:
                        await stop_children("OpenCode に届かなくなったので止めました")
                        return {"status": "failed", "error": "OpenCode のサーバーに届かなくなりました（再起動された可能性があります）",
                                "message_id": message_id}
                    if finished_waiting():
                        logger.warning("OpenCode のセッション %s は、終わりの知らせが届かないまま終わっていました", session_id)
                        return {"status": "succeeded", "error": "", "message_id": message_id}
                continue
            last_event = time.monotonic()
            data = event.get("data") if isinstance(event.get("data"), dict) else {}
            sid = data.get("sessionID")
            if kind == "session.created" and data.get("parentID") in family and data.get("id"):
                family.add(str(data["id"]))
                if data.get("parentID") == session_id:
                    root_children.add(str(data["id"]))
                continue
            if sid != session_id and sid in family and kind in ("session.execution.succeeded", "session.execution.failed",
                                                                "session.execution.interrupted"):
                if sid in background:
                    await child_ended(str(sid), kind)
                else:
                    ended_children.add(str(sid))
                    if sid in tracks:      # 親を待たせる子: 親の道具の結果が届くまでに、動いた道具の行を閉じる
                        tracks[sid].finish(kind.endswith("succeeded"), time.time())
                        await flush_children(force=True)
                continue
            if sid != session_id and sid in background and child_activity(tools.get(background[sid]), time.time()):
                await on_tool(tools[background[sid]])
            if kind.startswith("permission."):
                if sid not in family:
                    continue
            elif sid not in (None, session_id):
                # 子エージェントの道具・文章・todo は、親の Task の行の child へまとめる（孫は子の道具の 1 行）
                track = track_for(str(sid)) if (sid in family or sid in background) else None
                moving = track.tool if track is not None and kind.startswith(MOVING) else None
                if moving is not None and moving.get("status") == "running" and time.monotonic() >= settle_at.get(moving["id"], 0.0):
                    settle_at[moving["id"]] = time.monotonic() + CHILD_TOUCH_SECONDS
                    await settle(moving)
                if track is not None:
                    track.on_event(kind, data, time.time())
                    await flush_children()
                continue
            if kind == "session.execution.started":
                parent_running, follow_up_until, follow_up_due = True, 0.0, False
                needs_break = resumed
                await status("waiting", "モデルの応答を待っています", force=True)
            elif kind == "session.step.started":
                await status("prefill", "読み込み中（プリフィル）", force=True)
            elif kind == "session.retry.scheduled":
                await status("retry", retry_reason(data), force=True)
            elif kind == "session.text.delta":
                if needs_break:
                    needs_break = False
                    await on_text("\n\n")
                count_delta(str(data.get("delta") or ""))
                await on_text(str(data.get("delta") or ""))
                await status("answer")
            elif kind == "session.reasoning.delta":
                count_delta(str(data.get("delta") or ""))
                await on_reasoning(str(data.get("delta") or ""))
                await status("thinking")
            elif kind in ("session.step.ended", "session.step.failed"):
                # step の完了に使用量があれば、それまでの見積もりを捨てて実測に置き換える（二重に数えない）。
                # 段階も説明も変えずに出し直す（GenStatsBadge は phase と detail が変わると秒数を戻すため）。
                # 入力（プロンプト）の分は直近の step の値をそのまま出す（コンテキストの使用量の分子）
                used = step_used_tokens(data.get("tokens"))
                prompt = step_prompt_tokens(data.get("tokens"))
                if prompt is not None:
                    prompt_tokens = prompt
                    step_output = used or 0
                if used is not None:
                    actual_tokens += used
                    pending_estimated = 0
                if used is not None or prompt is not None:
                    await status(phase, phase_detail, force=True)
            elif kind == "session.tool.input.started" and data.get("id"):
                tools[data["id"]] = {"id": data["id"], "name": data.get("name", ""), "status": "running",
                                     "input": {}, "output": "", "started_at": time.time()}
                await on_tool(tools[data["id"]])
                await status("tool", str(data.get("name") or ""), force=True)
            elif kind == "session.tool.called" and data.get("id") in tools:
                tools[data["id"]]["input"] = data.get("input") or {}
                spec = tools[data["id"]]["input"]
                role = str(spec.get("agent") or spec.get("subagent_type") or "") if isinstance(spec, dict) and tools[data["id"]]["name"] in ("subagent", "task") else ""
                ref = await asyncio.to_thread(_agent_model_ref, server, role) if role else None
                if ref:
                    tools[data["id"]]["model"] = f"{ref['providerID']}/{ref['id']}"
                    info = await asyncio.to_thread(child_card_info, server, ref)
                    tools[data["id"]].update({k: v for k, v in info.items() if v})
                await on_tool(tools[data["id"]])
            elif kind in ("session.tool.success", "session.tool.failed") and data.get("id") in tools:
                tool = tools[data["id"]]
                tool["status"] = "completed" if kind.endswith("success") else "failed"
                tool["output"] = _tool_text(data.get("content"))
                tool["ended_at"] = time.time()
                if kind.endswith("failed"):
                    tool["output"] = str((data.get("error") or {}).get("message") or "失敗しました")
                child = _background_child(tool) if kind.endswith("success") else None
                if child and child not in tracks and tool["name"] in child_steps.SUBAGENT_TOOLS:
                    owned = next((c for c, t in tracks.items() if t.tool is tool), None)
                    if owned:          # 結び付けが推測だった: 結果に書かれた子へ結び直す
                        tracks[child] = tracks.pop(owned)
                    elif child in root_children:
                        tracks[child] = child_steps.ChildTrack(tool)
                if not child:
                    for track in tracks.values():   # 親を待たせた子の Task が終わった
                        if track.tool is tool:
                            track.finish(tool["status"] == "completed", tool["ended_at"])
                            track.export(tool["ended_at"])
                if tool["name"] in child_steps.SUBAGENT_TOOLS and (not child or child in ended_children):          # もう終わった子
                    from app.integrations.opencode import child_models

                    await asyncio.to_thread(child_models.settle_card, tool, over=True)
                if child and child in ended_children:
                    follow_up_due = True                # 結果の知らせより先に終わっていた
                elif child:
                    family.add(child)
                    background[child] = tool["id"]
                    await publish_children()
                    background_since = background_since or time.monotonic()
                    tool["status"] = "running"          # 裏で動いている間は実行中のまま見せる
                    tool.pop("ended_at", None)
                    # 裏で動き出した今を「最後に動いた」の起点にする（無いと started_at から数え、最初の子のイベントまで
                    # 一瞬「止まっているかも」が出うる）
                    tool["last_active_at"] = max(float(tool.get("last_active_at") or 0), time.time())
                await on_tool(tool)
                await status("waiting", "モデルの応答を待っています", force=True)
            elif kind == "permission.asked" and data.get("id"):
                await on_permission({"id": data.get("id"), "sessionID": sid, "child": sid != session_id,
                                     "action": data.get("action"),
                                     "resources": list(data.get("resources") or []),
                                     "save": list(data.get("save") or []),
                                     "tool": (data.get("source") or {}).get("id"), "status": "pending"})
            elif kind == "permission.replied" and data.get("requestID"):
                await on_permission({"id": data.get("requestID"), "status": str(data.get("reply") or "")})
            elif kind == "session.execution.succeeded":
                parent_running = False
                if await _steer_pending(server, session_id):   # 伝えた要望の続きが始まるのを待つ
                    follow_up_due = True
                resumed = True
                if follow_up_due:                       # 結果を受けた続きは、親が終わってから始まる
                    follow_up_until = time.monotonic() + FOLLOW_UP_SECONDS
                if finished_waiting():
                    return {"status": "succeeded", "error": "", "message_id": message_id}
                await status("background", f"裏のエージェント {len(background)} 件の完了を待っています", force=True)
            elif kind == "session.execution.interrupted":
                await stop_children("親の作業を止めたので止めました")
                return {"status": "interrupted", "error": "", "message_id": message_id}
            elif kind == "session.execution.failed":
                error = data.get("error") if isinstance(data.get("error"), dict) else {}
                await stop_children("親の作業が失敗したので止めました")
                return {"status": "failed", "error": str(error.get("message") or "OpenCode の実行に失敗しました")[:300], "message_id": message_id}
    except asyncio.CancelledError:
        try:
            await asyncio.shield(interrupt(server, session_id))
        except ChatServerError:
            logger.warning("OpenCode の中断を伝えられませんでした")
        await asyncio.shield(stop_children("止めました"))
        raise
    except asyncio.TimeoutError as exc:
        raise ChatServerError("OpenCode のイベントにつながりませんでした") from exc
    finally:
        task.cancel()
        _active[server.key] = _active.get(server.key, 1) - 1
        if _active[server.key] <= 0:
            _active.pop(server.key, None)
        try:
            await asyncio.shield(asyncio.to_thread(touch, server))
        except Exception:  # noqa: BLE001 - 使った時刻の記録に失敗しても会話は終える
            logger.warning("OpenCode のサーバーの使用時刻を記録できませんでした")
