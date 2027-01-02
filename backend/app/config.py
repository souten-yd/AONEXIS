"""アプリ設定。config/config.yaml（または CONTROL_DECK_CONFIG）を読み込む。"""
from __future__ import annotations

import contextlib
import os
import pwd
import re
import sys
from functools import lru_cache
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

import yaml
from pydantic import BaseModel, Field, field_validator

from app.platforms import host

REPO_ROOT = Path(__file__).resolve().parents[2]


class ServerConfig(BaseModel):
    host: str = "127.0.0.1"
    port: int = 8765
    # 利用者が外から開く URL（例: Tailscale の https://<名前>.ts.net）。通知に開くための
    # リンクを付けるのに使う。空ならリンクを付けない。
    public_url: str = ""
    # full = 画面もふくめて全部。lend = 貸す専用（画面を持たず、ほかの機械へ貸す物だけを動かす。app/parts.py）
    form: Literal["full", "lend"] = "full"


class GuardConfig(BaseModel):
    """番人（guard/・docs/design-one-code.md）。ゲームをする PC で、ゲーム中は AONEXIS とモデルを落とし、終わったら戻す。Linux だけ。変えたら ./deck.sh start で入れ直す。"""

    enabled: bool = False
    resume_delay_seconds: int = Field(default=120, ge=0, le=3600)            # ゲームが見えなくなってから戻すまで
    ignore_app_ids: list[str] = []                                           # ゲームと数えない Steam の AppId（Proton などの道具は、書かなくても数えない）
    extra_game_patterns: list[str] = []                                      # Steam を通さないゲームの、コマンドの行の正規表現
    steamshine: bool = True                                                  # SteamShine の配信中も明け渡す（SteamShine が動いているときだけ見る）

    @field_validator("extra_game_patterns")
    @classmethod
    def _patterns(cls, value: list[str]) -> list[str]:
        for pattern in value:
            re.compile(pattern)
        return value


class SecurityConfig(BaseModel):
    # 0 は期限なし。正の値なら未使用時間で失効する（使っていれば延びる）。既定は 30 日（利用者の決定・2026-11-29）。
    # 期限なしだった既存のセッションは、最後に使った時刻から数える（security/sessions.py）。
    session_timeout_minutes: int = Field(default=30 * 24 * 60, ge=0)
    allow_arbitrary_commands: bool = False
    # HTTPS リバースプロキシ配下で true にする（Cookie に Secure を付与）
    secure_cookies: bool = False
    # 旧設定。trueなら管理者へ二要素認証を必須化する。
    require_totp_for_admin: bool = False
    # optional / administrators / all。legacy require_totp_for_admin=trueも管理者必須として扱う。
    totp_requirement: Literal["optional", "administrators", "all"] = "optional"
    # 電源の即時操作・予約時に、ログイン済みsessionとは別にTOTP再認証を要求する。
    require_totp_for_power: bool = False
    # 直接接続元IPごとの共通保護。login等は別のより厳しい制限も併用する。
    api_rate_limit_per_minute: int = Field(default=5000, ge=60, le=100_000)
    download_rate_limit_per_minute: int = Field(default=300, ge=10, le=10_000)
    websocket_rate_limit_per_minute: int = Field(default=300, ge=10, le=10_000)
    # 送られて来る本文の、ふつうの口の上限（MB）。大きい物を受ける口は security/body_limit.py の表。0 は上限なし（表も効かない）
    max_body_mb: int = Field(default=2, ge=0, le=4096)
    # 開発する箱（OpenCode・Nexarch の担い手・作業場）1 つのメモリの上限（GB）。0 は自動（この機械の 1/3。8 GB より小さくしない）
    box_memory_gb: float = Field(default=0, ge=0, le=1024)


class FilesConfig(BaseModel):
    allowed_roots: list[str] = []
    # データディスクの根。あれば Files のルートに選べる（無ければ出さない）。2026-11-30 利用者
    # 「Files にて /data1tb、/data2tb をルートとして選択できるように」。ControlDeck の data（DB・鍵・守る資料）は
    # このルートの中でも読み書きとも拒否し、本番の checkout は書き込みだけ拒否する（app/files/service.py）。
    mount_roots: list[str] = ["/data1tb", "/data2tb"]
    max_upload_size_gb: int = 100
    trash_enabled: bool = True
    trash_retention_days: int = 30
    trash_max_size_gb: int = 10


class CommanderConfig(BaseModel):
    # Nexarch のコンソールの作業フォルダに選べるルート（files.allowed_roots とは別）
    workdir_roots: list[str] = ["/data1tb", "/data2tb"]


class TerminalConfig(BaseModel):
    enabled: bool = True
    shell: str = Field(default_factory=lambda: host.default_shell)      # Linux は bash、macOS は zsh
    max_sessions: int = 10


class ElectricityConfig(BaseModel):
    enabled: bool = True
    price_per_kwh_yen: float = 35.69
    psu_efficiency: float = 0.85
    persistence_interval_seconds: int = 600

    @field_validator("price_per_kwh_yen")
    @classmethod
    def _price_nonneg(cls, v: float) -> float:
        if v < 0:
            raise ValueError("price_per_kwh_yen は 0 以上である必要があります")
        return v

    @field_validator("psu_efficiency")
    @classmethod
    def _eff_range(cls, v: float) -> float:
        if not (0.50 <= v <= 1.00):
            raise ValueError("psu_efficiency は 0.50〜1.00 の範囲である必要があります")
        return v

    @field_validator("persistence_interval_seconds")
    @classmethod
    def _interval_range(cls, v: int) -> int:
        if not (60 <= v <= 3600):
            raise ValueError("persistence_interval_seconds は 60〜3600 の範囲である必要があります")
        return v


class MonitoringConfig(BaseModel):
    interval_seconds: float = 2.0
    raw_retention_hours: int = 24
    minute_retention_days: int = 30
    hour_retention_days: int = 365
    electricity: ElectricityConfig = ElectricityConfig()
    # 負荷の記録（diagnostics/load.py）: 1 分ごとの集計を SQLite へ長く残す。最適化の材料にする
    load_history: bool = True
    load_minute_retention_days: int = 14
    load_hour_retention_days: int = 180
    load_max_mb: int = 200

    @field_validator("load_minute_retention_days")
    @classmethod
    def _load_minute_days(cls, v: int) -> int:
        if not (1 <= v <= 60):
            raise ValueError("load_minute_retention_days は 1〜60 の範囲である必要があります")
        return v

    @field_validator("load_hour_retention_days")
    @classmethod
    def _load_hour_days(cls, v: int) -> int:
        if not (7 <= v <= 730):
            raise ValueError("load_hour_retention_days は 7〜730 の範囲である必要があります")
        return v

    @field_validator("load_max_mb")
    @classmethod
    def _load_max_mb(cls, v: int) -> int:
        if not (20 <= v <= 5000):
            raise ValueError("load_max_mb は 20〜5000 の範囲である必要があります")
        return v


class LogsConfig(BaseModel):
    retention_days: int = 30
    rotate_size_mb: int = 100
    rotate_generations: int = 10
    audit_retention_days: int = 180


class JobsConfig(BaseModel):
    # 再起動で中断された取得などの Job を、起動後に裏で続きから作り直す。
    # 回数の上限（3 回）と期限（7 日）は jobs/service.py が持つ。
    auto_resume: bool = True


class KnowledgeConfig(BaseModel):
    # 端末から送る資料（本・PDF など）1 件の上限（MiB）。本を想定して大きめ。前段のプロキシを置くときは、これ以上を通す。
    max_upload_mb: int = 1024


# 2026-12-21 利用者の指示で製品名を AONEXIS へ変えた。旧名は、既存の config.yaml に見本から写されたまま残っている。
RETIRED_APP_NAMES = frozenset({"Ubuntu Control Deck", "Control Deck", "ControlDeck"})


class UIConfig(BaseModel):
    app_name: str = "AONEXIS"
    accent_color: str = "#3b82f6"
    default_theme: str = "system"
    metric_refresh_seconds: int = 2

    @field_validator("app_name")
    @classmethod
    def _renamed(cls, value: str) -> str:
        """改名前の既定値（設定の見本と Mac の導入が書いた物）は新しい名前として読む。利用者が選んだ名前はそのまま。"""
        return "AONEXIS" if value.strip() in RETIRED_APP_NAMES else value


class HealthCommandDefinition(BaseModel):
    """ローカル管理者が明示的に許可した固定ヘルスチェックargv。"""

    label: str = Field(min_length=1, max_length=80)
    argv: list[str] = Field(min_length=1, max_length=32)

    @field_validator("argv")
    @classmethod
    def _fixed_argv(cls, value: list[str]) -> list[str]:
        if any(not item or "\x00" in item or len(item) > 4096 for item in value):
            raise ValueError("health command argvは空文字・NULを含まず各4096文字以下にしてください")
        if not Path(value[0]).is_absolute():
            raise ValueError("health commandの実行ファイルは絶対パスで指定してください")
        sensitive = ("password", "passwd", "secret", "token", "api_key", "authorization", "cookie", "bearer")
        if any(any(marker in item.casefold() for marker in sensitive) for item in value):
            raise ValueError("health command argvへ秘密値や認証情報を含めないでください")
        return value


class SystemServiceDefinition(BaseModel):
    """root所有catalogへ明示導入するsystem service操作定義。"""

    label: str = Field(min_length=1, max_length=80)
    unit: str = Field(pattern=r"^[A-Za-z0-9@_.-]+\.service$", max_length=128)
    actions: list[str] = Field(default_factory=lambda: ["start", "stop", "restart"], min_length=1, max_length=5)

    @field_validator("actions")
    @classmethod
    def _safe_actions(cls, value: list[str]) -> list[str]:
        allowed = {"start", "stop", "restart", "enable", "disable"}
        if len(set(value)) != len(value) or any(action not in allowed for action in value):
            raise ValueError("system service actionsは重複なしのstart/stop/restart/enable/disableだけです")
        return value


class ApplicationsConfig(BaseModel):
    health_commands: dict[str, HealthCommandDefinition] = Field(default_factory=dict)
    system_services: dict[str, SystemServiceDefinition] = Field(default_factory=dict)

    @field_validator("health_commands")
    @classmethod
    def _command_ids(cls, value: dict[str, HealthCommandDefinition]) -> dict[str, HealthCommandDefinition]:
        import re

        if len(value) > 64:
            raise ValueError("health commandは最大64件です")
        if any(re.fullmatch(r"[a-z][a-z0-9_-]{0,63}", key) is None for key in value):
            raise ValueError("health command IDは英小文字で始まる英数字・_-、最大64文字です")
        return value

    @field_validator("system_services")
    @classmethod
    def _system_service_ids(cls, value: dict[str, SystemServiceDefinition]) -> dict[str, SystemServiceDefinition]:
        import re

        if len(value) > 64:
            raise ValueError("system serviceは最大64件です")
        if any(re.fullmatch(r"[a-z][a-z0-9_-]{0,63}", key) is None for key in value):
            raise ValueError("system service IDは英小文字で始まる英数字・_-、最大64文字です")
        return value


class AddonsConfig(BaseModel):
    """Explicit non-loopback origins that Add-on v2 may contact."""

    allowed_origins: list[str] = Field(default_factory=list, max_length=32)
    # 大きい契約を道具一覧から外し、control_deck.tool_contract で取りに来させる
    # 境目（文字数）。0 なら従来どおり全部載せる。
    #
    # 実測: 道具 22 個の定義で 24,999 トークン。うち 94% は説明ではなく schema で、
    # 3D の scene.create と scene.edit の二つだけで schema 全体の 54% を占める。
    # 3D を触らない会話でも毎ターン払っていた。
    #
    # 到達可能性は frontier と Haiku の両方で確かめた（全部載せを対照に置き、
    # 同じ二題を解かせた）。一覧の一行だけで正しい道具を選び、契約を読んでから
    # 正しい引数を組めた。外した側で選び損ねた例は無い。
    agent_tool_contract_threshold: int = Field(default=0, ge=0, le=1_000_000)

    @field_validator("allowed_origins")
    @classmethod
    def _safe_origins(cls, value: list[str]) -> list[str]:
        normalized: list[str] = []
        for origin in value:
            parsed = urlsplit(origin)
            if (parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password
                    or parsed.path not in {"", "/"} or parsed.query or parsed.fragment):
                raise ValueError("addons.allowed_originsはpathなしのHTTPS originにしてください")
            normalized.append(f"https://{parsed.netloc}")
        if len(normalized) != len(set(normalized)):
            raise ValueError("addons.allowed_originsを重複させることはできません")
        return normalized

class EgressConfig(BaseModel):
    """外部への HTTP の出口（web_collector/egress）の、管理者が許す LAN の宛先。既定は空＝LAN・ループバック・メタデータへは出ない。

    Workflow の http.request・ダウンロード・webhook ノードと通知の Webhook が、LAN の機器（NAS・Home Assistant・Gotify など）を
    呼ぶ正当な使い方のための明示の許可。ワークフローの定義（利用者・LLM が書ける）では広げられず、この設定ファイルだけが決める。
    書けるのは IP（192.168.1.10）・CIDR（192.168.1.0/24）・名前（nas.local。解決先が LAN のときだけ通す）。
    ループバック・リンクローカル（169.254.169.254 のメタデータ）・公開の範囲は書いても通らない。"""

    lan_allowed_hosts: list[str] = Field(default_factory=list, max_length=32)

    @field_validator("lan_allowed_hosts")
    @classmethod
    def _lan_hosts(cls, value: list[str]) -> list[str]:
        import re

        out: list[str] = []
        for entry in value:
            text = str(entry).strip().lower()
            if not re.fullmatch(r"[a-z0-9._:/\-]{1,253}", text):
                raise ValueError("egress.lan_allowed_hostsは IP・CIDR・ホスト名で書いてください")
            out.append(text)
        return list(dict.fromkeys(out))


class ModelShareConfig(BaseModel):
    """モデルのフォルダの読み取り専用の共有（app/model_share。既定は止めておく別プロセス）。

    ここは config.yaml の既定。画面（設定 › AI › モデルの共有）で変えた値は data/model-share/settings.json に残り、そちらが上書きする。
    roots・exclude・hidden・allowed_peers は要求のたびに読み直す（再起動なしで効く）。host・port は起動時だけ。"""

    enabled: bool = False
    host: str = "0.0.0.0"
    port: int = Field(default=8789, ge=1024, le=65535)
    roots: list[str] = Field(default_factory=lambda: ["/data2tb/LLM", "/data1tb/LLM", "@strata"], max_length=16)
    exclude: list[str] = Field(default_factory=list, max_length=64)
    # 公開しないモデルのフォルダ。"<根の名前>/<フォルダ名>"（glob 可）。refusal-directions は利用者の判断が要るので既定で非公開
    hidden: list[str] = Field(default_factory=lambda: ["*/refusal-directions"], max_length=512)
    # 認証が無いので、既定は手元と tailnet だけ。家の LAN は環境で違うため、使う人が画面で足す
    allowed_peers: list[str] = Field(
        default_factory=lambda: ["127.0.0.0/8", "100.64.0.0/10", "fd7a:115c:a1e0::/48"], max_length=32)

    @field_validator("allowed_peers")
    @classmethod
    def _peers(cls, value: list[str]) -> list[str]:
        import ipaddress

        out: list[str] = []
        for entry in value:
            try:
                out.append(str(ipaddress.ip_network(str(entry).strip(), strict=False)))
            except ValueError as exc:
                raise ValueError(f"model_share.allowed_peersに不正な値があります: {str(entry)[:60]}") from exc
        return list(dict.fromkeys(out))

    @field_validator("exclude", "hidden")
    @classmethod
    def _globs(cls, value: list[str]) -> list[str]:
        out = [str(v).strip() for v in value if str(v).strip()]
        if any(len(v) > 200 or "\x00" in v for v in out):
            raise ValueError("glob が長すぎるか不正です")
        return list(dict.fromkeys(out))

    @field_validator("roots")
    @classmethod
    def _roots(cls, value: list[str]) -> list[str]:
        out = [str(v).strip() for v in value if str(v).strip()]
        if any(not (v.startswith("/") or v == "@strata") or "\x00" in v or len(v) > 500 for v in out):
            raise ValueError("model_share.roots は絶対パスで書いてください")
        return list(dict.fromkeys(out))


class Config(BaseModel):
    server: ServerConfig = ServerConfig()
    guard: GuardConfig = GuardConfig()
    security: SecurityConfig = SecurityConfig()
    files: FilesConfig = FilesConfig()
    terminal: TerminalConfig = TerminalConfig()
    commander: CommanderConfig = CommanderConfig()
    monitoring: MonitoringConfig = MonitoringConfig()
    logs: LogsConfig = LogsConfig()
    jobs: JobsConfig = JobsConfig()
    knowledge: KnowledgeConfig = KnowledgeConfig()
    ui: UIConfig = UIConfig()
    applications: ApplicationsConfig = ApplicationsConfig()
    addons: AddonsConfig = AddonsConfig()
    egress: EgressConfig = EgressConfig()
    model_share: ModelShareConfig = ModelShareConfig()
    data_dir: str = "~/.local/share/control-deck"
    # GitHub 管理でクローンするリポジトリの格納先
    git_apps_dir: str = "~/ControlDeckApps"
    # OpenCode / Project Lab が扱うプロジェクトの置き場。空ならプロジェクトルート
    # （data_dir の親）配下の CodeDEV を使う。
    codedev_dir: str = ""
    # テスト管理ハーネス（tools/testharness）の台帳の置き場。診断の「試験」欄とホームの知らせが読む（読むだけ）。
    # 空なら ~/.local/share/testharness/ControlDeck/（testharness.toml の [harness] store の既定と同じ）。
    testharness_store: str = ""
    # 検証用のミラー（CONTROL_DECK_ISOLATED=1）だけが読む。ローカルのモデルの代わりに LLM を送る
    # 上流のゲートウェイ（箱の中の中継 http://127.0.0.1:<port>/api/v1/llm/v1）。本番では無視する。
    llm_upstream: str = ""


def install_root() -> Path | None:
    """プログラムをソースの外に置く入れ方（deploy/macos）の導入先。渡されていなければ、使っている仮想環境の隣に env.sh がある所。無ければ None。"""
    told = os.environ.get("CONTROL_DECK_ROOT")
    root = Path(told) if told else Path(sys.prefix).parent
    if not told and not (root / "env.sh").is_file():
        return None
    place = root.resolve()
    if any(home.is_relative_to(place) and not home.is_relative_to(place / "run") for home in _homes()):       # ホームとその親は、利用者の場所
        return None
    return root


def _homes() -> list[Path]:
    """いまのホームと、アカウントの本当のホーム。Mac の本番は HOME を導入先の run/home に置き、利用者のホームを汚さない。"""
    homes = [Path.home()]
    with contextlib.suppress(KeyError):
        homes.append(Path(pwd.getpwuid(os.getuid()).pw_dir))
    return [home.resolve() for home in homes]


def config_path() -> Path | None:
    env = os.environ.get("CONTROL_DECK_CONFIG")
    if env:
        return Path(env)
    candidate = REPO_ROOT / "config" / "config.yaml"
    if candidate.exists():
        return candidate
    user_conf = Path.home() / ".config" / "control-deck" / "config.yaml"
    if user_conf.exists():
        return user_conf
    return None


def isolated() -> bool:
    """E2E などで本番と並べて起こした検証用のインスタンスか（`./deck.sh e2e`）。

    検証用のインスタンスは自分の data_dir しか持たないが、ファンや外部プロセス
    （SearXNG のコンテナ・LLM の自動起動）は本番と同じ機械のものを触る。
    そうした「機械全体に効く」処理は、このとき起動しない。
    """
    return os.environ.get("CONTROL_DECK_ISOLATED") == "1"


def updates_itself() -> bool:
    """本体の更新（画面からと自動の両方）を使う起動か。検証用のインスタンスは使わない。

    隔離したまま使い続ける起動は、CONTROL_DECK_ISOLATED_UPDATE=1 で更新だけを使える（要る通信は隔離の側で通しておく）。
    """
    return not isolated() or os.environ.get("CONTROL_DECK_ISOLATED_UPDATE") == "1"


@lru_cache
def get_config() -> Config:
    path = config_path()
    if path and path.exists():
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        return Config.model_validate(raw)
    return Config()


def data_dir() -> Path:
    d = Path(get_config().data_dir).expanduser()
    d.mkdir(parents=True, exist_ok=True)
    return d


def codedev_dir() -> Path:
    """OpenCode / Project Lab のプロジェクトルート。

    未設定ならプロジェクトルート（data_dir の親）配下へ置く。data_dir 自体の中には
    入れない。バックアップや設定JSONと混ざらず、ファイルマネージャ・ターミナル・Git
    から普通のプロジェクトとして扱えるようにするため。
    """
    configured = str(get_config().codedev_dir or "").strip()
    d = Path(configured).expanduser() if configured else data_dir().parent / "CodeDEV"
    d.mkdir(parents=True, exist_ok=True)
    return d


def app_logs_dir(app_id: int) -> Path:
    d = data_dir() / "logs" / str(app_id)
    d.mkdir(parents=True, exist_ok=True)
    return d


def icons_dir() -> Path:
    d = data_dir() / "icons"
    d.mkdir(parents=True, exist_ok=True)
    return d


def app_scripts_dir() -> Path:
    """インラインコードで登録したアプリのスクリプト保存先。"""
    d = data_dir() / "scripts"
    d.mkdir(parents=True, exist_ok=True)
    return d


def workflow_artifacts_dir() -> Path:
    """Workflow engineだけが所有するoffload済み成果物root。"""
    d = data_dir() / "workflow-artifacts"
    d.mkdir(parents=True, exist_ok=True)
    return d


def db_url() -> str:
    from app.database.runtime import normalized_database_url

    override = os.environ.get("CONTROL_DECK_DB_URL")
    if override:
        return normalized_database_url(override)
    return f"sqlite:///{data_dir() / 'control-deck.db'}"
