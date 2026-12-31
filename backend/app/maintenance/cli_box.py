"""CLI の箱: Nexarch・AI アシスタントから開く Claude・Codex・OpenCode を、ネットワークの無い箱（podman）で動かす（第 3 段）。

利用者の決定（2026-11-29）: ①外への通信は許可した宛先だけ ②守る資料（knowledge の patents・standards、Noesis の金庫、
data 全体）はクラウドの CLI の箱に見せない ③秘密（ゲートウェイの鍵・鍵の保存庫・Cookie・gh の token・~/.ssh）は置かない
④本番の操作は ControlDeck の道具（ops）で渡す。ターミナル（tmux）は制限しない（箱の外のまま）。

方式（根拠は docs/HANDOFF-opencode-dev-environment.md「CLI の箱」）:
- 箱は `--network none`。外へ出る道は箱へつないだ Unix ソケットだけ。箱の中の box_forward が 127.0.0.1 のポートを
  ソケットへ橋渡しする。pasta は外向きを塞げなかった（実測）ので「ネットワークを渡さない」を選んだ。
- 外向き: 許可リスト式の forward proxy（egress_proxy。CLI の種類ごと。箱の外で動く共有の 1 本）。CONNECT の宛先ホストで判定。
- ControlDeck の口: 実行ごとの中継（sandbox_gateway --uds）。MCP のトークンは箱の外の中継だけが持ち、箱へは渡さない。
- 見えるもの: 作業場（worktree の写し。読み取りの担い手は読み取り専用）・git の worktree 用の場所・CLI 自身・依存（元の venv・
  node_modules は読み取り専用）・この実行の HOME（ログインの写しだけ）。見えないもの: data 全体・~/.ssh・~/.config/gh・他の作業場・
  ControlDeck の鍵。マウントは guard() が検査し、守る場所を含む・守る場所の中なら起動しない。
- ログイン: 定額のログインのファイル（Claude: .credentials.json と最小の .claude.json、Codex: auth.json）だけを実行ごとの HOME へ写す。
  API キーの環境変数は箱へ渡さない。トークンの更新が写しに起きたら、終わりに元へ書き戻す（更新で元が古くなって
  ログインが切れるのを防ぐ）。
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import secrets
import shutil
import socket
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from app.commander import accounts
from app.config import data_dir
from app.maintenance import egress_proxy, sandbox
from app.platforms import host

log = logging.getLogger(__name__)

# クラウドの CLI の箱へ本番の道具を渡すときの既定は「読むだけ」（2026-11-30。操作は利用者が作業場の画面で ops を付けたときだけ）。
# start_relay の既定は "" （渡さない）。渡す呼び出しは、この定数を使う
OPS_DEFAULT = "read"
EGRESS_PORT = 3128            # 箱の中で待つ外向きの proxy のポート（127.0.0.1）
RELAY_PORT = 18900            # 箱の中で待つ ControlDeck の中継のポート
# 落ちた実行の残りを片付けてよくなるまでの時間。箱（コンテナ）が生きている間は時間によらず触らない（sweep_stale が
# podman で確かめる）ので、箱を起こす前の準備（スキルの配置など）を待つ程度でよい。以前は 6 時間で、しかも次の実行を
# 作るときにしか見なかったため、サーバー再起動で落ちた実行の中継（sandbox_gateway）が数時間残った（2026-12-05 に実測）。
STALE_SECONDS = 30 * 60
# 箱の HOME のうち、成果物が置かれ得る場所（箱を消す前に保管へ写す）。Codex の画像生成は ~/.codex/generated_images へ書く
OUTPUT_DIRS = (".codex/generated_images",)
OUTPUT_KEEP_BYTES = 512 * 1024 * 1024
OUTPUT_KEEP_FILES = 500
TEAM_OUTPUTS_BOX = "/team-outputs"
TEAM_INPUTS_BOX = "/team-inputs"     # 依頼に添えた資料（読むだけ・Git の外）
# 明示した出力のフォルダに選べない最初の名前（ログイン・設定・鍵の置き場）
OUTPUT_DENY_FIRST = {".claude", ".codex", ".ssh", ".config", ".gnupg", ".local", ".aws", "tmp"}


def safe_output_dirs(values) -> list[str]:
    """担い手が明示した出力のフォルダ（HOME からの相対）の検査。絶対パス・.. ・ログインや鍵の置き場は捨てる。
    .codex/generated_images（OUTPUT_DIRS）だけは .codex の下でも許す。"""
    out: list[str] = []
    for raw in values or ():
        rel = str(raw or "").strip().strip("/")
        parts = rel.split("/") if rel else []
        if not parts or len(rel) > 200 or any(p in ("", ".", "..") for p in parts) or "\\" in rel or str(raw).startswith("/"):
            continue
        if parts[0] in OUTPUT_DENY_FIRST and rel not in OUTPUT_DIRS:
            continue
        if rel not in out:
            out.append(rel)
    return out[:8]


BRIDGE_DIR = Path(__file__).resolve().parents[1] / "integrations" / "opencode"
PROFILE_OF = {"claude": "claude", "codex": "codex", "opencode": "opencode"}
# 箱へ写すログインのファイル（アカウントの設定フォルダからの相対）
LOGIN_FILES = {"claude": (".credentials.json",), "codex": ("auth.json",)}
CLAUDE_STATE_KEYS = ("oauthAccount", "userID", "hasCompletedOnboarding", "firstStartTime", "lastOnboardingVersion",
                     "installMethod")


class BoxError(RuntimeError):
    """箱を作れない（再挑戦しても直らない。team_runner は LaunchError にする）。"""


def root() -> Path:
    path = sandbox.root() / ".cli"
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    return path


def egress_dir() -> Path:
    path = sandbox.root() / ".egress"
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    return path


def denied_log() -> Path:
    return egress_dir() / "denied.jsonl"


def egress_version(profile: str) -> str:
    return hashlib.sha256(json.dumps(sorted(egress_proxy.PROFILES[profile])).encode()).hexdigest()[:8]


def _place() -> str:
    """置き場（data の場所）の印。別の data（検証用・試験）の proxy と unit の名前がぶつからないように。"""
    return hashlib.sha256(str(egress_dir()).encode()).hexdigest()[:6]


def egress_unit(profile: str) -> str:
    return f"cd-cli-egress-{profile}-{_place()}-{egress_version(profile)}"


def egress_socket(profile: str) -> Path:
    return egress_dir() / profile / f"{egress_version(profile)}.sock"


def run_egress_unit(run_id: str) -> str:
    """スキルごとの許可があった実行だけに起こす専用の proxy の unit 名。"""
    return f"cd-cli-egress-run-{_place()}-{run_id}"


def ensure_run_egress(profile: str, run_id: str, extra: list[str]) -> Path:
    """この実行専用の許可リスト proxy（CLI の種類ごとの許可 + この実行に渡したスキルが許可された宛先 extra）。
    全体の PROFILES へは足さない。実行が終わったら cleanup が止める。断った記録には run が付く（スキルへ正確に結ぶため）。"""
    unit = run_egress_unit(run_id)
    folder = egress_dir() / f"run-{run_id}"
    sock = folder / "proxy.sock"
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    _systemd_run(unit, [sys.executable, "-m", "app.maintenance.egress_proxy", "--profile", profile, "--uds", str(sock),
                        "--log", str(denied_log()), "--extra", ",".join(extra), "--run", run_id], rw=egress_dir())
    for _ in range(40):
        if _connectable(sock):
            return sock
        time.sleep(0.25)
    raise BoxError(f"外向きの proxy が起動しませんでした（journalctl --user -u {unit}）: {_unit_tail(unit)}")


def _connectable(path: Path) -> bool:
    probe = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    probe.settimeout(2)
    try:
        probe.connect(str(path))
        return True
    except OSError:
        return False
    finally:
        probe.close()


def _systemd_run(unit: str, command: list[str], *, rw: Path, env_file: Path | None = None, port: int = 0) -> None:
    systemd_run = host.tool("systemd-run")
    if not systemd_run:
        raise BoxError("systemd-run が必要です（箱の外の中継を起こせません）")
    backend = Path(__file__).resolve().parents[2]
    argv = [systemd_run, "--user", "--quiet", f"--unit={unit}", "--property=Type=exec",
            f"--property=WorkingDirectory={backend}", "--property=NoNewPrivileges=yes",
            # /tmp の下の置き場（試験）は PrivateTmp で見えなくなるので、その場合だけ付けない
            f"--property=PrivateTmp={'no' if str(rw).startswith('/tmp/') else 'yes'}",
            "--property=ProtectSystem=strict", "--property=ProtectHome=read-only", f"--property=ReadWritePaths={rw}",
            "--property=MemoryMax=512M", "--property=TasksMax=128", "--property=UMask=0077",
            *( [f"--property=EnvironmentFile={env_file}"] if env_file else []),
            *(host.unit_binds(port) if port else []), "--setenv=PYTHONDONTWRITEBYTECODE=1", *command]
    done = subprocess.run(argv, capture_output=True, text=True, timeout=20, check=False)
    if done.returncode != 0:
        raise BoxError(f"箱の外の中継を起こせませんでした: {(done.stderr or done.stdout).strip()[:300]}")


def _stop_unit(unit: str) -> None:
    systemctl = host.tool("systemctl") or "systemctl"
    subprocess.run([systemctl, "--user", "stop", f"{unit}.service"], capture_output=True, timeout=30, check=False)
    subprocess.run([systemctl, "--user", "reset-failed", f"{unit}.service"], capture_output=True, timeout=30, check=False)


def _unit_tail(unit: str) -> str:
    """起動しなかった unit の最後のログ（原因を error に載せる）。"""
    done = subprocess.run([host.tool("journalctl") or "journalctl", "--user", "-u", unit, "-n", "5", "--no-pager", "-o", "cat"],
                          capture_output=True, text=True, timeout=10, check=False)
    return " / ".join(done.stdout.strip().splitlines()[-3:])[-400:]


def ensure_egress(profile: str) -> Path:
    """外向きの許可リストの proxy（CLI の種類ごとに共有の 1 本）。動いていれば使い回す。許可リストが変わった版は入れ替える。"""
    sock = egress_socket(profile)
    if _connectable(sock):
        return sock
    systemctl = host.tool("systemctl") or "systemctl"
    subprocess.run([systemctl, "--user", "stop", f"cd-cli-egress-{profile}-{_place()}-*.service"],
                   capture_output=True, timeout=30, check=False)         # 古い版（許可リストが違う）
    _stop_unit(egress_unit(profile))
    sock.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    _systemd_run(egress_unit(profile), [sys.executable, "-m", "app.maintenance.egress_proxy", "--profile", profile,
                                        "--uds", str(sock), "--log", str(denied_log())], rw=egress_dir())
    for _ in range(40):
        if _connectable(sock):
            return sock
        time.sleep(0.25)
    raise BoxError(f"外向きの proxy が起動しませんでした（journalctl --user -u {egress_unit(profile)}）: {_unit_tail(egress_unit(profile))}")


def sweep_stale() -> int:
    """落ちた実行の残り（HOME・ソケット・中継）を片付ける。動いている箱のものは触らない。片付けた数を返す。"""
    now = time.time()
    swept = 0
    try:
        runs = list(root().iterdir())
    except OSError:
        return 0
    for run in runs:
        try:
            if not run.is_dir() or now - run.stat().st_mtime < STALE_SECONDS:
                continue
            alive = subprocess.run([host.tool("podman") or "podman", "ps", "-q", "--filter", f"name=cd-cli-{run.name}"],
                                   capture_output=True, text=True, timeout=30, check=False)
            if alive.returncode != 0 or alive.stdout.strip():
                continue
            _stop_unit(f"cd-cli-relay-{run.name}")
            if (run / "sock/github").is_dir():
                _stop_unit(f"cd-asst-github-cli-{run.name}")
            _stop_unit(run_egress_unit(run.name))
            shutil.rmtree(egress_dir() / f"run-{run.name}", ignore_errors=True)
            shutil.rmtree(run, ignore_errors=True)
            swept += 1
        except OSError:
            continue
    return swept


# ---------------------------------------------------------------- 守る場所の検査

def protected_paths() -> list[Path]:
    """クラウドの CLI の箱に見せない場所: ControlDeck の data 全体と、files が拒否する場所（~/.ssh・gh・鍵など）。"""
    from app.files import service as files
    from app.security.paths import normalize

    out = {normalize(str(data_dir())), normalize(str(Path.home() / ".ssh")), normalize(str(Path.home() / ".config" / "gh")),
           normalize(str(Path.home() / ".keys")), normalize(str(Path.home() / ".gnupg")),
           normalize(str(Path.home() / ".claude")), normalize(str(Path.home() / ".codex"))}
    out.update(files._deny_roots())  # noqa: SLF001 - 拒否の場所は files と同じ表を使う（二重に持たない）
    return sorted(out, key=str)


def guard(mounts: list[Path], allowed: list[Path]) -> None:
    """マウントが守る場所を含む・守る場所の中なら BoxError。allowed は例外（この実行のフォルダ・外向きのソケットの置き場）。"""
    from app.files import service as files
    from app.security.paths import is_within, normalize

    allow = [normalize(str(p)) for p in allowed]
    for mount in mounts:
        path = normalize(str(mount))
        if any(path == a or is_within(path, a) for a in allow):
            continue
        for deny in protected_paths():
            if files._same_or_within(path, deny) or files._same_or_within(deny, path):  # noqa: SLF001 - ~/.SSH のような別の書き方も同じ場所とみなす
                raise BoxError(f"{path} は守る資料・秘密を含む場所なので、箱へは見せられません")


# ---------------------------------------------------------------- ログインの写し

def _atomic_copy(source: Path, target: Path, mode: int = 0o600) -> None:
    tmp = target.with_name(target.name + f".tmp-{secrets.token_hex(3)}")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    with os.fdopen(fd, "wb") as handle:
        handle.write(source.read_bytes())
    os.replace(tmp, target)


def login_source(cli_id: str, account_env: dict[str, str] | None) -> Path:
    """ログインのファイルがあるフォルダ（アカウントの設定フォルダ。既定は ~/.claude・~/.codex）。"""
    var = "CLAUDE_CONFIG_DIR" if cli_id == "claude" else "CODEX_HOME"
    if account_env and account_env.get(var):
        return Path(account_env[var])
    return Path.home() / (".claude" if cli_id == "claude" else ".codex")


def _claude_state_source(source: Path, account_env: dict[str, str] | None) -> Path:
    return source / ".claude.json" if account_env else Path.home() / ".claude.json"


def stage_login(cli_id: str, source: Path, config_dir: Path, account_env: dict[str, str] | None) -> None:
    """定額のログインのファイルだけを、この実行の設定フォルダへ写す（API キーの類は写さない）。"""
    config_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    for name in LOGIN_FILES[cli_id]:
        if (source / name).is_file():
            _atomic_copy(source / name, config_dir / name)
    if cli_id == "claude":
        state: dict = {}
        try:
            raw = json.loads(_claude_state_source(source, account_env).read_text(encoding="utf-8"))
            state = {k: raw[k] for k in CLAUDE_STATE_KEYS if isinstance(raw, dict) and k in raw}
        except (OSError, ValueError):
            pass
        state.setdefault("hasCompletedOnboarding", True)
        fd = os.open(config_dir / ".claude.json", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(state, handle)


def write_back_login(cli_id: str, source: Path, config_dir: Path) -> bool:
    """箱の中でトークンが更新されていたら（写しが元と違い、JSON として読める）、元へ書き戻す。"""
    for name in LOGIN_FILES[cli_id]:
        copy, original = config_dir / name, source / name
        try:
            if not copy.is_file() or (original.is_file() and copy.read_bytes() == original.read_bytes()):
                continue
            json.loads(copy.read_text(encoding="utf-8"))         # 壊れた写しで元を潰さない
            _atomic_copy(copy, original)
            return True
        except (OSError, ValueError):
            log.warning("箱の中で更新されたログインを元へ戻せませんでした")
    return False


# ---------------------------------------------------------------- 実行

def _cli_mounts(exe: str) -> list[Path]:
    """CLI 自身と、その依存（node の入れた場所）を読み取りで見せる。"""
    path = Path(exe)
    out = {path.parent}
    try:
        real = path.resolve()
    except OSError:
        real = path
    out.add(real.parent)
    parts = real.parts
    for i, part in enumerate(parts):
        if part == "node_modules" and i >= 2 and parts[i - 1] == "lib":
            out.add(Path(*parts[: i - 1]))           # npm の prefix（~/.local/npm-global）
            break
    return sorted(out, key=str)


@dataclass
class Run:
    """1 回の実行の箱。作る → 組み立て（finish）→ 起動 → cleanup。"""

    cli_id: str
    cwd: Path
    readonly: bool = False
    account_env: dict[str, str] | None = None
    id: str = field(default_factory=lambda: secrets.token_hex(5))
    profile: str = ""
    # 許可したスキルを渡すか（段 4）。False（既定）= 渡さない・None = 範囲に cli_box がある全部・集合 = その id だけ（Nexarch の役割ごと）
    skills: bool | set[str] | None = False
    skill_context: dict | None = None
    skill_ids: list[str] = field(default_factory=list)       # この実行に実際に渡したスキル（段 7: 断った宛先・関所の断りを結ぶ）
    extra_hosts: list[str] = field(default_factory=list)     # そのスキルが許可された外への宛先（この実行の proxy にだけ足す）
    team_outputs: Path | None = None   # チームの保管。箱の /team-outputs へ「読むだけ」で見せる（書ける担い手でも書けない）
    team_inputs: Path | None = None    # 依頼に添えた参考の資料の保管。箱の /team-inputs へ「読むだけ」で見せる（2026-12-05）
    extra_outputs: tuple[str, ...] = ()   # 担い手が明示した出力のフォルダ（HOME からの相対）。OUTPUT_DIRS と同じく保管へ写す
    keep_to: Path | None = None   # 箱の HOME に作られた成果物（OUTPUT_DIRS）を、箱を消す前に写す先（チームごとの保管）
    github: bool = False
    egress_port: int = EGRESS_PORT
    relay_port: int = RELAY_PORT
    _finished: bool = False

    def __post_init__(self) -> None:
        if self.cli_id not in PROFILE_OF:
            raise BoxError("この CLI は箱では動かせません")
        self.profile = PROFILE_OF[self.cli_id]
        sweep_stale()
        self.dir = root() / self.id
        self.dir.mkdir(mode=0o700)
        self.sock_dir = self.dir / "sock"          # 箱へ読み取りで見せる（中継のソケット・橋渡し・設定）
        self.home = self.dir / "home"              # 箱の HOME（書ける。ログインの写しが入る）
        for folder in (self.sock_dir, self.home):
            folder.mkdir(mode=0o700)
        self.tmp = self.dir / "tmp"
        self.tmp.mkdir(mode=0o700)
        self.name = f"cd-cli-{self.id}"
        self.relay_unit = f"cd-cli-relay-{self.id}"
        self.config_dir = self.home / (".claude" if self.cli_id == "claude" else ".codex")
        self.source = login_source(self.cli_id, self.account_env) if self.cli_id in LOGIN_FILES else None
        self._relay = False
        # 箱の 127.0.0.1 がこの機械と同じ OS では、同時に動く箱どうしでぶつからないよう、実行ごとに空いたポートを使う
        if host.shared_loopback:
            self.egress_port, self.relay_port = _free_port(), _free_port()
        self.started = time.time()

    def relay_url(self, api: str) -> str:
        """箱の中の CLI が呼ぶ ControlDeck の口（中継。本物のトークンは箱の外の中継が付ける）。"""
        return f"http://127.0.0.1:{self.relay_port}{api}"

    def start_relay(self, *, token: str, api: str, any_tool: bool = False, ops: str = "", team_worker: bool = False) -> None:
        """ops は本番の道具の段階: ""（渡さない。この引数の既定）・"read"（読むだけ。OPS_DEFAULT）・"write"（読む + 操作）。"""
        if ops not in ("", "read", "write"):
            raise BoxError("ops は '' / 'read' / 'write' のどれかです")
        env_file = self.dir / "relay.env"
        fd = os.open(env_file, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(f"CONTROL_DECK_SANDBOX_MCP_TOKEN={token}\n")
        from app.maintenance.sandbox import _upstream_url

        sock = self.sock_dir / "relay.sock"
        command = [sys.executable, "-m", "app.maintenance.sandbox_gateway", "--name", self.name, "--upstream",
                   _upstream_url(), "--allow-tools", "--uds", str(sock), "--mcp-api", api]
        if any_tool:
            command.append("--any-tool")
        if team_worker:      # Nexarch の担い手: 掲示板と swarm の道具も通す（sandbox_gateway.TEAM_WORKER_TOOLS）
            command.append("--team-worker")
        if ops:
            command.append("--allow-ops")
            if ops == "read":
                command.append("--ops-read-only")
        _systemd_run(self.relay_unit, command, rw=self.sock_dir, env_file=env_file)
        self._relay = True
        for _ in range(40):
            if _connectable(sock):
                return
            time.sleep(0.25)
        raise BoxError(f"AONEXIS の中継が起動しませんでした（journalctl --user -u {self.relay_unit}）")

    def skills_dir(self) -> Path:
        """この CLI がスキルを読む実行ごとの置き場。Claude は設定フォルダの skills、Codex は HOME の .agents/skills（公式の文書）。"""
        return self.config_dir / "skills" if self.cli_id == "claude" else self.home / ".agents" / "skills"

    def stage_skills(self) -> list[Path]:
        """許可の範囲に cli_box があるスキルを、実行ごとの HOME へ写す（台本を渡さない許可は台本を除く・ハッシュを照らす）。
        置いたフォルダを返す。呼び出し側がそれぞれ読み取り専用でつなぐ。使った記録は監査 `skill.use`。"""
        if self.skills is False or self.cli_id not in ("claude", "codex"):
            return []
        from app.skills import delivery

        try:
            given = delivery.resolve("cli_box", None if self.skills in (None, True) else set(self.skills))
            placed = delivery.stage(given, self.skills_dir())
        except Exception:  # noqa: BLE001 - スキルの都合で実行を止めない
            log.exception("スキルを箱へ置けませんでした")
            return []
        if placed and self.cli_id == "claude":     # スキルの本文の !`コマンド` を走らせない（設計書 6.3）
            settings = self.config_dir / "settings.json"
            settings.write_text(json.dumps({"disableSkillShellExecution": True}), encoding="utf-8")
        names = {path.name for path in placed}
        used = [item for item in given if any(n in names for n, _f in delivery.skill_folders(item.path, item.skill_id))]
        self.skill_ids = [item.skill_id for item in used]
        self.extra_hosts = sorted({host for item in used for host in item.egress})
        delivery.record_use(self.cli_id, self.id, used, context=self.skill_context)
        return placed

    def finish(self, command: list[str], *, exe: str, env: dict[str, str] | None = None,
               writable_files: list[Path] = (), readonly_extra: list[Path] = (),
               ) -> tuple[list[str], dict[str, str], Callable[[], None]]:
        """podman の argv・ホスト側の環境・後片付け。command は箱の中で動かす本来のコマンド（実行ファイルの絶対パス）。"""
        try:
            return self._finish(command, exe=exe, env=env or {}, writable_files=list(writable_files),
                                readonly_extra=list(readonly_extra))
        except BaseException:
            self.cleanup()
            raise

    def _finish(self, command, *, exe, env, writable_files, readonly_extra):
        from app.integrations.opencode import provider

        skill_dirs = self.stage_skills()               # 先に渡すスキルを決める（許可された宛先で、この実行の proxy が変わる）
        egress = ensure_run_egress(self.profile, self.id, self.extra_hosts) if self.extra_hosts else ensure_egress(self.profile)
        if self.source is not None:
            stage_login(self.cli_id, self.source, self.config_dir, self.account_env)
        forwarder = self.sock_dir / "box_forward.py"
        shutil.copyfile(Path(__file__).with_name("box_forward.py"), forwarder)
        mappings = ["--map", f"{self.egress_port}={egress}"]
        if self._relay:
            mappings += ["--map", f"{self.relay_port}={self.sock_dir / 'relay.sock'}"]
        proxy = f"http://127.0.0.1:{self.egress_port}"
        box_env = {
            "PATH": ":".join([str(Path(exe).parent), sandbox.tool_path()]), "HOME": str(self.home),
            "LANG": os.environ.get("LANG", "C.UTF-8"), "NO_COLOR": "1",
            "HTTPS_PROXY": proxy, "HTTP_PROXY": proxy, "https_proxy": proxy, "http_proxy": proxy,
            "NO_PROXY": "127.0.0.1,localhost", "no_proxy": "127.0.0.1,localhost",
            "CONTROL_DECK_CLI_BOX": "1",
            # 計測・自動更新・エラー送信を出させない（許可リストにも入れていない）
            "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1", "DISABLE_AUTOUPDATER": "1", "DISABLE_TELEMETRY": "1",
            "OPENCODE_DISABLE_MODELS_FETCH": "1", "OPENCODE_DISABLE_AUTOUPDATE": "1",
            "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_TERMINAL_PROMPT": "0",
            "npm_config_offline": "true", "PIP_NO_INDEX": "1",
            **sandbox._playwright_env(),  # noqa: SLF001 - 箱の Python の Playwright（入っていて有効なときだけ）
            **env,
        }
        if self.cli_id == "claude":
            box_env["CLAUDE_CONFIG_DIR"] = str(self.config_dir)
            (self.home / "tmp").mkdir(mode=0o700, exist_ok=True)
            box_env["CLAUDE_CODE_TMPDIR"] = str(self.home / "tmp")
        elif self.cli_id == "codex":
            box_env["CODEX_HOME"] = str(self.config_dir)
        for key in sorted(set(box_env) & set(accounts.API_KEY_ENV)):
            del box_env[key]                       # API キーは定額のログインだけにするため、箱へ渡さない
        git_writable, git_readonly = provider._git_worktree_mounts(self.cwd)  # noqa: SLF001
        overlays = provider._worktree_dependency_overlays(self.cwd)  # noqa: SLF001
        readonly = [self.sock_dir, egress.parent, *_cli_mounts(exe), *git_readonly, *readonly_extra, *skill_dirs]
        if self.github and not self.readonly:
            directory = start_github(f"cli-{self.id}", provider._settings_path(), self.sock_dir / "github")
            box_env.update(provider.github_box_env(directory, box_env["PATH"]))
            for role in ("AUTHOR", "COMMITTER"):
                box_env[f"GIT_{role}_NAME"] = "Nexarch"
                box_env[f"GIT_{role}_EMAIL"] = "nexarch@localhost"
            tools = Path(box_env["GIT_EXEC_PATH"])
            readonly.append(tools)
            skill = self.skills_dir() / "aonexis-github"
            skill.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(tools / "SKILL.md", skill / "SKILL.md")
            readonly.append(skill)
        if self._relay:
            readonly += [Path(sys.prefix), BRIDGE_DIR]           # ControlDeck の MCP の橋渡し（python）
        writable = [self.home, *git_writable, *writable_files]
        if self.readonly:
            readonly.append(self.cwd)
        else:
            writable.append(self.cwd)
        guard([*readonly, *writable, *(t for _s, t in overlays)],
              allowed=[self.dir, egress_dir(), *writable_files])
        if self.team_outputs is not None and self.team_outputs.is_symlink():
            raise BoxError("チームの保管がリンクなので箱へは見せられません")
        if self.team_inputs is not None and self.team_inputs.is_symlink():
            raise BoxError("チームの資料の保管がリンクなので箱へは見せられません")
        ro_binds = []
        if self.team_outputs is not None and self.team_outputs.is_dir():
            ro_binds.append((self.team_outputs, Path(TEAM_OUTPUTS_BOX)))
        if self.team_inputs is not None and self.team_inputs.is_dir():
            ro_binds.append((self.team_inputs, Path(TEAM_INPUTS_BOX)))
        argv = sandbox.container_argv(
            [host.box_python, str(forwarder), *mappings, "--", *command],
            workdir=self.cwd, writable=writable, readonly=readonly, overlays=overlays, env=box_env,
            name=self.name, network="none", binds=[(self.tmp, Path("/tmp"))],            # /tmp は実行ごと（他の作業場の下書きを見せない）
            ro_binds=ro_binds, ports=[self.egress_port, self.relay_port] if host.shared_loopback else (),
            hide=provider._sibling_projects(self.cwd), memory_gb=sandbox.work_gb())  # noqa: SLF001
        return argv, sandbox.host_env(), self.cleanup

    def rescue_outputs(self) -> int:
        """箱の HOME の成果物（Codex の generated_images など）を keep_to へ写す（箱ごと消えるので、消す前に）。写した数を返す。

        2026-12-05: Codex が作った画像と ZIP が箱の home にだけあり、箱の片付けで全部消えた。シンボリックリンクは写さず、
        上限（1 実行 {OUTPUT_KEEP_BYTES} バイト・{OUTPUT_KEEP_FILES} 件）を超えた分は写さない。失敗しても片付けは止めない。"""
        if self.keep_to is None:
            return 0
        copied = total = 0
        for rel in (*OUTPUT_DIRS, *safe_output_dirs(getattr(self, "extra_outputs", ()))):
            src = self.home / rel
            if not src.is_dir() or src.is_symlink():
                continue
            for item in sorted(src.rglob("*")):
                try:
                    if item.is_symlink() or not item.is_file():
                        continue
                    size = item.stat().st_size
                    if copied >= OUTPUT_KEEP_FILES or total + size > OUTPUT_KEEP_BYTES:
                        log.warning("箱の成果物が上限を超えたので残りは写しません")
                        return copied
                    target = self.keep_to / rel / item.relative_to(src)
                    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                    shutil.copy2(item, target)
                    copied += 1
                    total += size
                except OSError:
                    continue
        return copied

    def cleanup(self) -> None:
        podman = host.tool("podman") or "podman"
        subprocess.run([podman, "rm", "-f", "-t", "2", self.name], capture_output=True, timeout=60, env=sandbox.host_env(), check=False)
        if self.source is not None:
            write_back_login(self.cli_id, self.source, self.config_dir)
        if self.github:
            _stop_unit(f"cd-asst-github-cli-{self.id}")
        if self._relay:
            _stop_unit(self.relay_unit)
        if self.extra_hosts:
            _stop_unit(run_egress_unit(self.id))
            shutil.rmtree(egress_dir() / f"run-{self.id}", ignore_errors=True)
        if self.skill_ids and not self._finished:
            from app.skills import watch

            blocked = watch.collect_egress(self.skill_ids, run=self.id, profile=self.profile, started=self.started, agent=self.cli_id,
                                           dedicated=bool(self.extra_hosts))
            watch.end_run(self.cli_id, self.id)
            from app.skills import ledger

            ledger.record_result(self.cli_id, self.id, self.skill_ids, "blocked" if blocked else "ended")      # 客観の結果: 外への通信を断られたか（成否は仕事の状態・関門から Noesis が読む）
        self._finished = True
        _reserved_ports.difference_update((self.egress_port, self.relay_port))
        self.rescue_outputs()
        shutil.rmtree(self.dir, ignore_errors=True)
        if self.dir.exists():     # 箱が作ったマウントの足場（subuid の持ち主）は、箱の uid の名前空間で消す
            subprocess.run([podman, "unshare", "rm", "-rf", str(self.dir)], capture_output=True, timeout=60, check=False)


def mount_summary(argv: list[str]) -> list[str]:
    """podman の argv のマウント元の一覧（試験・画面の「見えるもの」）。"""
    return [argv[i + 1].split(":")[0] for i, a in enumerate(argv[:-1]) if a == "-v"]


def denied_recent(limit: int = 50) -> list[dict]:
    """断った宛先の最近の記録（診断・画面用）。"""
    try:
        lines = denied_log().read_text(encoding="utf-8", errors="replace").splitlines()[-limit:]
    except OSError:
        return []
    rows = []
    for line in lines:
        try:
            rows.append(json.loads(line))
        except ValueError:
            continue
    return rows


# ---------------------------------------------------------------- AI アシスタントの OpenCode の箱（pod と中継）

ASSISTANT_PORT_BASE = 19100
ASSISTANT_PORT_SPAN = 800
_reserved_ports: set[int] = set()


def assistant_name(config: Path) -> str:
    """設定フォルダ（job・会話サーバーごとに別）から決まる名前。止めるときも同じ名前で引ける。"""
    return hashlib.sha256(str(config).encode()).hexdigest()[:10]


def assistant_pod(name: str) -> str:
    return f"cd-asst-{name}"


def assistant_unit(name: str) -> str:
    return f"cd-asst-relay-{name}"


def _free_port() -> int:
    for port in range(ASSISTANT_PORT_BASE, ASSISTANT_PORT_BASE + ASSISTANT_PORT_SPAN):
        if port in _reserved_ports:
            continue
        probe = socket.socket()
        try:
            probe.bind(("127.0.0.1", port))
        except OSError:
            continue
        finally:
            probe.close()
        _reserved_ports.add(port)
        return port
    raise BoxError("中継のポートが空いていません")


@dataclass
class AssistantLink:
    """AI アシスタントの OpenCode の箱と ControlDeck をつなぐ中継（ホスト側）。

    箱は pod（pasta）。ホストの 127.0.0.1 へは `-T` で許した中継のポート 1 つだけ届き、本番のゲートウェイ・MCP へは
    直に届かない（以前の `--network host` は箱から本番のゲートウェイ・他のローカルの口へ鍵なしで届いた。2026-11-29 監査 2）。
    箱は外へ出られる（Zen・Go の API のため）が、守る資料・秘密は元々見えない（provider._launch のマウント）。
    ホストへの口の許可・拒否は中継が決める（LLM は models・chat だけ。道具は token の持ち主の権限）。"""

    name: str
    relay_port: int
    mcp_token: str = ""
    github: bool = False
    gate: bool | None = None      # この実行だけの関所の入切（None = 設定 pod_egress_gate に従う。チームごとの試験用）
    egress_port: int = 0          # pod を関所（許可リスト proxy）に通す設定のときだけ。pod の中の HTTPS_PROXY の先（-T で届く）

    def box_base(self, path: str) -> str:
        return f"http://127.0.0.1:{self.relay_port}{path}"


def new_assistant_link(config: Path) -> AssistantLink:
    return AssistantLink(name=assistant_name(config), relay_port=_free_port())


def assistant_egress_unit(name: str) -> str:
    return f"cd-asst-egress-{name}"


def assistant_network(relay_port: int, egress_port: int = 0) -> str:
    """pod の network の指定。egress_port があれば、外向きを関所の 1 ポートだけに絞る（pasta の `-o 127.0.0.1` で
    外向きの送り元を loopback に縛ると、1.1.1.1・LAN・UDP の DNS へ届かなくなる。-T と -p は残る。2026-12-02 実機 podman 4.9.3）。"""
    if not egress_port:
        return f"pasta:-T,{relay_port}"
    return f"pasta:-T,{relay_port},-T,{egress_port},-o,127.0.0.1"


def start_assistant(link: AssistantLink, *, serve_port: int | None = None, allow_cloud: bool = True,
                    gate: bool = False) -> str:
    """中継（systemd の unit）と pod を起こして pod の名前を返す。同じ名前が残っていれば作り直す。

    gate なら、pod の外向きを関所（egress_proxy の opencode の許可リスト）だけに絞る（設定 `pod_egress_gate`・既定は切）。
    link.egress_port へ関所のポートを入れる（呼び出し側が pod の中の HTTPS_PROXY に使う）。"""
    podman = host.tool("podman") or "podman"
    sweep_assistants()
    stop_assistant(link.name)
    env_file = root() / f".relay-{link.name}.env"
    fd = os.open(env_file, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(f"CONTROL_DECK_SANDBOX_MCP_TOKEN={link.mcp_token}\n")
    from app.maintenance.sandbox import _upstream_url

    command = [sys.executable, "-m", "app.maintenance.sandbox_gateway", "--name", f"asst-{link.name}", "--port",
               str(link.relay_port), "--upstream", _upstream_url(), "--allow-llm", "--allow-tools", "--any-tool"]
    if allow_cloud:
        command.append("--allow-cloud")      # 外部のモデルを許すかはゲートウェイが利用者の設定で決める（以前と同じ）
    try:
        _systemd_run(assistant_unit(link.name), command, rw=root(), env_file=env_file, port=link.relay_port)
        for _ in range(40):
            try:
                socket.create_connection(("127.0.0.1", link.relay_port), 0.5).close()
                break
            except OSError:
                time.sleep(0.25)
        else:
            raise BoxError(f"AONEXIS の中継が起動しませんでした: {_unit_tail(assistant_unit(link.name))}")
        if gate:
            link.egress_port = _free_port()
            _systemd_run(assistant_egress_unit(link.name),
                         [sys.executable, "-m", "app.maintenance.egress_proxy", "--profile", "opencode",
                          "--uds", str(egress_dir() / f"asst-{link.name}.sock"), "--tcp-port", str(link.egress_port),
                          "--log", str(denied_log())], rw=egress_dir(), port=link.egress_port)
            for _ in range(40):
                try:
                    socket.create_connection(("127.0.0.1", link.egress_port), 0.5).close()
                    break
                except OSError:
                    time.sleep(0.25)
            else:
                raise BoxError(f"外向きの関所が起動しませんでした: {_unit_tail(assistant_egress_unit(link.name))}")
        publish = ["-p", f"127.0.0.1:{serve_port}:{serve_port}"] if serve_port else []
        made = subprocess.run([podman, "pod", "create", "--name", assistant_pod(link.name), "--userns=keep-id",
                               "--network", assistant_network(link.relay_port, link.egress_port), *publish],
                              capture_output=True, text=True, timeout=60, check=False)
        if made.returncode != 0:
            raise BoxError(f"pod を作れませんでした: {made.stderr.strip()[:300]}")
    except BaseException:
        stop_assistant(link.name)
        raise
    return assistant_pod(link.name)


def sweep_assistants() -> None:
    """落ちた実行・止まった会話の残り（全部のコンテナが終わった pod と、その中継）を片付ける。"""
    podman = host.tool("podman") or "podman"
    done = subprocess.run([podman, "pod", "ps", "--filter", "name=cd-asst-", "--filter", "status=exited", "--format", "{{.Name}}"],
                          capture_output=True, text=True, timeout=30, check=False)
    for pod in done.stdout.split():
        if pod.startswith("cd-asst-"):
            stop_assistant(pod[len("cd-asst-"):])


def stop_assistant(name: str) -> None:
    if podman := host.tool("podman"):
        subprocess.run([podman, "pod", "rm", "-f", "-t", "2", assistant_pod(name)], capture_output=True, timeout=60, check=False)
    _stop_unit(assistant_unit(name))
    _stop_unit(assistant_egress_unit(name))
    directory = sandbox.root() / f".github-{name}"
    if directory.is_dir():
        _stop_unit(f"cd-asst-github-{name}")
        shutil.rmtree(directory, ignore_errors=True)
    (egress_dir() / f"asst-{name}.sock").unlink(missing_ok=True)
    (root() / f".relay-{name}.env").unlink(missing_ok=True)


def start_github(name: str, settings: Path, directory: Path | None = None) -> Path:
    """箱ごとに専用の中継。ホストの gh 設定はマウントしない。"""
    directory = directory or sandbox.root() / f".github-{name}"
    directory.mkdir(mode=0o700, exist_ok=True)
    sock = directory / "bridge.sock"
    unit = f"cd-asst-github-{name}"
    # gh はログイン情報が無いと通信前に停止する。これは箱内だけの無効な値。
    (directory / "hosts.yml").write_text("github.com:\n    oauth_token: box\n    git_protocol: https\n")
    (directory / "config.yml").write_text(f"http_unix_socket: {sock}\nprompt: disabled\n")
    command = [sys.executable, "-m", "app.maintenance.github_bridge", str(sock), str(settings)]
    _systemd_run(unit, command, rw=directory)
    for _ in range(40):
        if _connectable(sock):
            return directory
        time.sleep(0.2)
    _stop_unit(unit)
    raise BoxError("GitHub の中継が起動しませんでした")
