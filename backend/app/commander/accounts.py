"""AI Commander の CLI アカウント（設定ディレクトリ）の管理。

アカウント = `data_dir()/ai-commander/accounts/<cli>/<名前>/` のフォルダ。
開くときに CLI ごとの環境変数（CLAUDE_CONFIG_DIR など）をこのフォルダへ向ける。
ログインは利用者がそのアカウントのコンソールの中で行う。ControlDeck は
フォルダの中身（auth.json・.credentials.json など）を読まない・返さない。
「ログイン済みか」はファイルの有無だけで判定する（公式の保存場所だけ）。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
from dataclasses import dataclass
from pathlib import Path

from app.config import data_dir
from app.platforms import host

# アカウント名。CLI 側の設定フォルダの名前にもなるので、素朴で安全な形だけ。
ACCOUNT_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
DEFAULT_ACCOUNT = "default"
# 画面に出す名前（既定のアカウントにも付けられる）。フォルダの名前とは別。
LABEL_MAX = 32
# メールアドレスらしい文字列（名前・ログに残さないための判定）
EMAIL_RE = re.compile(r"[^\s@]+@[^\s@]+\.[^\s@]+")
# ControlDeck の OpenCode 画面と同じ形で開く（OpenCode の設定の API: ゲートウェイ・OpenRouter・Zen）
CONNECTOR_CONTROLDECK_OPENCODE = "controldeck-opencode"


@dataclass(frozen=True)
class CliDef:
    """1 つの AI の CLI の定義。

    env_targets: アカウントを分ける環境変数と、アカウントフォルダのどこへ向けるか。
      "dir" = フォルダ自身、ほかの値 = フォルダ直下のその名前のサブフォルダ。
    login_files: 「ログイン済み」判定に見るファイル（アカウントフォルダからの相対パス。
      1 つでもあれば「あり」。公式の保存場所が不確かな CLI では空 = 判定しない）。
    default_home_dir: 既定のアカウント（環境変数を付けない）の設定フォルダの HOME からの相対。
      ログイン済みの判定だけに使う（空なら判定しない）。
    connector: 空なら executable をそのまま開く。CONNECTOR_CONTROLDECK_OPENCODE なら
      ControlDeck の OpenCode（v2）を OpenCode 画面の API 設定で開く（provider.tui_command）。
    """

    id: str
    name: str
    executable: str
    env_targets: tuple[tuple[str, str], ...] = ()
    login_files: tuple[str, ...] = ()
    default_home_dir: str = ""
    connector: str = ""


# CLI の表。実行ファイル名はここにあるものだけを使う（利用者の入力を混ぜない）。
CLIS: dict[str, CliDef] = {
    "claude": CliDef(
        id="claude", name="Claude Code", executable="claude",
        env_targets=(("CLAUDE_CONFIG_DIR", "dir"),),
        login_files=(".credentials.json", ".claude.json"),
        default_home_dir=".claude",
    ),
    "codex": CliDef(
        id="codex", name="Codex CLI", executable="codex",
        env_targets=(("CODEX_HOME", "dir"),),
        login_files=("auth.json",),
        default_home_dir=".codex",
    ),
    # OpenCode は ControlDeck の OpenCode（v2）を、OpenCode 画面に登録した API（ゲートウェイ・
    # OpenRouter・Zen）で開く。接続先は OpenCode の設定が決めるので、アカウントは既定の 1 つだけ。
    "opencode": CliDef(
        id="opencode", name="OpenCode", executable="opencode2",
        connector=CONNECTOR_CONTROLDECK_OPENCODE,
    ),
    # Gemini CLI はアカウントを分ける確かな方法が無い（HOME を変えると他の道具も変わる）。
    # C1 では既定のアカウントだけ。アカウントの作成・選択は断る。
    "gemini": CliDef(
        id="gemini", name="Gemini CLI", executable="gemini",
    ),
}


def accounts_root() -> Path:
    return data_dir() / "ai-commander" / "accounts"


def cli_ids() -> list[str]:
    return list(CLIS)


# ControlDeck の service の PATH には、利用者が npm・bun などで入れた CLI の場所が入っていない
# （2026-11-27 実機: claude・codex は ~/.local/npm-global/bin にあるのに「未導入」と出た）。
# PATH の次にこれらの場所を探す。実行ファイル名は CLIS の表のものだけ。
USER_BIN_DIRS = (".local/npm-global/bin", ".npm-global/bin", ".local/bin", ".bun/bin",
                 ".volta/bin", ".cargo/bin", "bin")


def executable_path(cli: CliDef) -> str | None:
    """CLI の実行ファイルの絶対パス。PATH → 利用者の bin の順に探す。無ければ None。"""
    found = shutil.which(cli.executable)
    if found:
        return found
    home = Path.home()
    for rel in USER_BIN_DIRS:
        candidate = home / rel / cli.executable
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    return None


def cli_info(cli: CliDef) -> dict:
    """一覧用の CLI の情報（アカウントの有無は含めない。別途 list_accounts）。"""
    return {
        "id": cli.id,
        "name": cli.name,
        "executable": cli.executable,
        "installed": is_installed(cli),
        "multi_account": bool(cli.env_targets),
        "connector": cli.connector,
    }


def is_installed(cli: CliDef) -> bool:
    """開けるか。無いものは開けない（画面でも選べない）。

    ControlDeck の OpenCode は、オプション機能が有効で実行ファイルがあるとき（OpenCode 画面と同じ判定）。
    """
    if cli.connector == CONNECTOR_CONTROLDECK_OPENCODE:
        from app.integrations.opencode import provider
        try:
            provider.active_binary()
        except provider.CodeAgentError:
            return False
        return True
    return executable_path(cli) is not None


# ---- OpenCode の接続（OpenCode 画面に登録した API） --------------------------------------

def opencode_connections() -> list[dict]:
    """OpenCode のアカウント = OpenCode 画面に登録した接続（ゲートウェイの設定のモデルと、送信を許した外部モデル）。

    name は印・環境に使うので ACCOUNT_NAME_RE の形（既定は "default"、外部は "api-" + 識別子の hash）。
    model は tui_command へ渡すモデル（ゲートウェイ経由）。title は画面の既定の見せ方。
    """
    from app.integrations.opencode import provider

    settings = provider.get_settings()
    model = str(settings.get("model") or "auto")
    rows = [{"name": DEFAULT_ACCOUNT, "model": model,
             "title": f"OpenCode の設定のモデル（{model}・ゲートウェイ）"}]
    try:
        cloud = provider._cloud_models_for_opencode()
    except Exception:  # noqa: BLE001 - 外部モデルの都合で一覧を止めない
        cloud = []
    for item in cloud:
        model_id = str(item.get("id") or "")
        if not model_id:
            continue
        digest = hashlib.sha1(model_id.encode("utf-8")).hexdigest()[:10]
        provider_name = str(item.get("provider") or "")
        name = str(item.get("name") or model_id)
        rows.append({"name": f"api-{digest}", "model": model_id,
                     "title": f"{name}（{provider_name}）" if provider_name else name})
    return rows


def opencode_connection(account: str) -> dict:
    for row in opencode_connections():
        if row["name"] == account:
            return row
    raise FileNotFoundError("OpenCode の接続が見つかりません（OpenCode 画面の設定を確かめてください）")


def account_exists(cli: CliDef, account: str) -> bool:
    if account == DEFAULT_ACCOUNT:
        return True
    if not ACCOUNT_NAME_RE.fullmatch(account):
        return False
    if cli.connector == CONNECTOR_CONTROLDECK_OPENCODE:
        return any(row["name"] == account for row in opencode_connections())
    return account_dir(cli, account).is_dir()


# ---- 画面に出す名前 ----------------------------------------------------------------------

def _labels_path() -> Path:
    return accounts_root().parent / "labels.json"


def _read_labels() -> dict[str, dict[str, str]]:
    try:
        raw = json.loads(_labels_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(raw, dict):
        return {}
    return {cli: {k: v for k, v in names.items() if isinstance(k, str) and isinstance(v, str)}
            for cli, names in raw.items() if cli in CLIS and isinstance(names, dict)}


def _write_labels(labels: dict[str, dict[str, str]]) -> None:
    path = _labels_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(labels, ensure_ascii=False, indent=2), encoding="utf-8")
    os.chmod(temp, 0o600)
    os.replace(temp, path)


def account_label(cli_id: str, account: str) -> str:
    return _read_labels().get(cli_id, {}).get(account, "")


def labels_for(cli_id: str) -> dict[str, str]:
    return dict(_read_labels().get(cli_id, {}))


def clean_label(value: str) -> str:
    label = value.strip()
    if len(label) > LABEL_MAX or any(ord(c) < 0x20 or ord(c) == 0x7f for c in label):
        raise ValueError(f"名前は {LABEL_MAX} 文字以内で、制御文字（tab・改行など）は使えません")
    if EMAIL_RE.search(label):
        raise ValueError("メールアドレスは名前に使えません（記録しない決まりです。「仕事用」などにしてください）")
    return label


def set_account_label(cli: CliDef, account: str, label: str) -> str:
    """アカウントに画面の名前を付ける（空なら外す）。既定のアカウントにも付けられる。"""
    if account != DEFAULT_ACCOUNT:
        validate_name(account)
        if not account_exists(cli, account):
            raise FileNotFoundError("アカウントが見つかりません")
    label = clean_label(label)
    labels = _read_labels()
    names = labels.setdefault(cli.id, {})
    if label:
        names[account] = label
    else:
        names.pop(account, None)
    _write_labels(labels)
    return label


def account_dir(cli: CliDef, name: str) -> Path:
    return accounts_root() / cli.id / name


def validate_name(name: str) -> str:
    if not ACCOUNT_NAME_RE.fullmatch(name):
        raise ValueError(
            "アカウント名は英小数字・_・- で 32 文字以内（先頭は英小数字）にしてください"
        )
    return name


def _prepare_dir(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    path.chmod(0o700)
    return path


CODEX_STORE_LINE = 'cli_auth_credentials_store = "file"'


def ensure_codex_file_store(directory: Path) -> None:
    """Codex のアカウントのフォルダの config.toml に、ログインの保存先を file（そのフォルダの auth.json）と書く。

    根拠: 公式の認証の文書は cli_auth_credentials_store を file・keyring・auto・ephemeral とし、
    file は CODEX_HOME の auth.json、keyring・auto は OS の鍵束。保存先をアカウントのフォルダに固定して、
    OS の鍵束・他の設定に左右されないようにする（鍵束の項目は CODEX_HOME のパスのハッシュごとだが、
    アカウントのフォルダの外へ資格情報が出ないことを保証しておく）。auth.json には触れない。
    既に利用者が書いた値があれば尊重する。
    """
    config = directory / "config.toml"
    try:
        text = config.read_text(encoding="utf-8") if config.exists() else ""
    except OSError:
        return
    if re.search(r"^\s*cli_auth_credentials_store\s*=", text, re.M):
        return
    try:
        config.write_text(CODEX_STORE_LINE + "\n" + text, encoding="utf-8")
        os.chmod(config, 0o600)
    except OSError:
        pass


def create_account(cli: CliDef, name: str) -> Path:
    """アカウントのフォルダを作る。中身は空（ログインは利用者が CLI の中で行う）。"""
    if name == DEFAULT_ACCOUNT:
        raise ValueError("「default」は既定のアカウントを表す名前なので使えません")
    validate_name(name)
    if not cli.env_targets:
        raise ValueError(f"{cli.name} は既定のアカウントだけ使えます")
    directory = account_dir(cli, name)
    if directory.exists():
        raise FileExistsError(f"アカウント「{name}」は既にあります")
    _prepare_dir(directory)
    # 環境変数が指す先（opencode の config・data など）も作っておく。
    for _var, target in cli.env_targets:
        if target != "dir":
            _prepare_dir(directory / target)
    if cli.id == "codex":
        ensure_codex_file_store(directory)
    return directory


def delete_account(cli: CliDef, name: str) -> None:
    """アカウントをフォルダごと削除する（ログインの情報も消える。監査は router 側）。"""
    directory = account_dir(cli, validate_name(name))
    # リンクを辿って accounts の外を消さない（rmtree は中のリンクは辿らないが、入口は確かめる）。
    if directory.is_symlink():
        raise ValueError("アカウントのフォルダがリンクになっているため削除しません")
    if not directory.is_dir():
        raise FileNotFoundError("アカウントが見つかりません")
    shutil.rmtree(directory)
    labels = _read_labels()
    if labels.get(cli.id, {}).pop(name, None) is not None:
        _write_labels(labels)


# ---- 定額のログインだけで使う（API キーは使わない。利用者 2026-11-28「基本的にはもう定額でしか使えません」） ----
#
# Claude・Codex は API キー（従量課金）で動かさない。次の 3 つで止める（2026-11-28 実機で確かめた）。
# - API キーの環境変数を CLI へ渡さない。Claude は forceLoginMethod を付けても ANTHROPIC_API_KEY を
#   使ってしまう（"Invalid API key · Fix external API key"）ので、渡さないことが要。
# - Claude: --settings で apiKeyHelper を空にし、forceLoginMethod を claudeai にする
#   （設定ファイルの apiKeyHelper があっても鍵を使わず "Not logged in" になる）。
# - Codex: -c forced_login_method="chatgpt"（API キーのログイン・環境変数の鍵では
#   "ChatGPT login is required, but an API key is currently being used. Logging out." で止まり、鍵のログインを消す）。
API_KEY_ENV = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN",
               "OPENAI_API_KEY", "CODEX_API_KEY", "AZURE_OPENAI_API_KEY")
CLAUDE_SUBSCRIPTION_SETTINGS = {"apiKeyHelper": "", "forceLoginMethod": "claudeai"}
CODEX_SUBSCRIPTION_ARGS = ("-c", 'forced_login_method="chatgpt"')


UNSET_API_KEYS = "env " + " ".join(f"-u {name}" for name in API_KEY_ENV)  # コンソールのコマンドの頭に付ける


def without_api_keys(env: dict[str, str]) -> dict[str, str]:
    """API キーの環境変数を除いた写し。"""
    return {k: v for k, v in env.items() if k not in API_KEY_ENV}


def logged_in(cli: CliDef, directory: Path) -> bool | None:
    """「ログイン済み」をファイルの有無だけで判定する。判定できない CLI は None。

    ファイルの中身（鍵・トークン）は読まない・返さない。
    """
    if not cli.login_files:
        return None
    return any((directory / name).exists() for name in cli.login_files)


def _default_logged_in(cli: CliDef) -> bool | None:
    """既定のアカウント（環境変数を付けない＝利用者の普段のフォルダ）のログイン済み。"""
    if not cli.default_home_dir or not cli.login_files:
        return None
    return logged_in(cli, Path.home() / cli.default_home_dir)


def can_open(cli_id: str, account: str) -> bool:
    """この CLI が入っていて、ログインしていないと確かに分かるのではないか（判定できないときは開けるとみなす）。"""
    cli = CLIS.get(cli_id)
    if cli is None or not is_installed(cli):
        return False
    if account == DEFAULT_ACCOUNT:
        return _default_logged_in(cli) is not False or (cli.id == "claude" and host.keychain_logins)
    return account_exists(cli, account) and (cli.id == "opencode" or logged_in(cli, account_dir(cli, account)) is not False)


# ---- ログインしているアカウント（鍵は読まない・メールは記録しない） ------------------------------------
#
# メールアドレスの生の値は、保存も返却もしない。ここでは (1) 表示用の「伏せた文字列」と
# (2) 同じアカウントかを比べる「ハッシュ」だけを作る。2026-12-03 利用者「メアドは記録せず伏せてね」。

_LOGIN_CACHE_S = 300
_login_cache: dict[tuple[str, str], tuple[float, str, str]] = {}   # (取得の時刻, 伏せた表示, 識別のハッシュ)
_IDENTITY_SALT = "controldeck-account-identity-v1"


def mask_email(email: str) -> str:
    """メールを伏せる: 先頭 1 文字と最上位の区切り（.com など）だけ残す。k•••@g•••.com"""
    value = (email or "").strip()
    if "@" not in value:
        return ""
    local, _, domain = value.rpartition("@")
    if not local or not domain:
        return ""
    head, dot, tld = domain.rpartition(".")
    if not dot or not head:
        return f"{local[0]}•••@{domain[0]}•••"
    return f"{local[0]}•••@{head[0]}•••.{tld}"


def _identity_hash(kind: str, raw: str) -> str:
    return hashlib.sha256(f"{_IDENTITY_SALT}:{kind}:{raw}".encode("utf-8")).hexdigest()[:16] if raw else ""


def _claude_config_file(account: str) -> Path:
    if account == DEFAULT_ACCOUNT:
        base = os.environ.get("CLAUDE_CONFIG_DIR")
        return Path(base) / ".claude.json" if base else Path.home() / ".claude.json"
    return account_dir(CLIS["claude"], validate_name(account)) / ".claude.json"


def _claude_login(account: str) -> tuple[str, str]:
    """Claude Code の .claude.json の oauthAccount から (伏せたメール, accountUuid のハッシュ)。生の値は返さない。"""
    try:
        raw = json.loads(_claude_config_file(account).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return "", ""
    oauth = raw.get("oauthAccount") if isinstance(raw, dict) else None
    if not isinstance(oauth, dict):
        return "", ""
    email = oauth.get("emailAddress")
    uuid = oauth.get("accountUuid")
    masked = mask_email(email) if isinstance(email, str) else ""
    ident = _identity_hash("claude", uuid if isinstance(uuid, str) else (email.lower() if isinstance(email, str) else ""))
    return masked, ident


def _codex_login(account: str) -> str:
    """`codex login status` の 1 行目を短く（メールは出さない）。"""
    import subprocess

    exe = executable_path(CLIS["codex"])
    if not exe:
        return ""
    env = without_api_keys(dict(os.environ))   # 環境変数の鍵を「ログイン」と取り違えない
    if account != DEFAULT_ACCOUNT:
        env["CODEX_HOME"] = str(account_dir(CLIS["codex"], validate_name(account)))
    try:
        done = subprocess.run([exe, "login", "status"], capture_output=True, text=True, timeout=15,
                              env=env, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    line = ((done.stdout or done.stderr).strip().splitlines() or [""])[0]
    if "ChatGPT" in line:
        return "ChatGPT でログイン"
    if "API key" in line or "API Key" in line:
        return "API キーでログイン（使えません。ChatGPT でログインし直してください）"
    return ""


def _login_pair(cli_id: str, account: str) -> tuple[str, str]:
    if cli_id not in ("claude", "codex"):
        return "", ""
    import time

    key = (cli_id, account)
    cached = _login_cache.get(key)
    if cached and time.monotonic() - cached[0] < _LOGIN_CACHE_S:
        return cached[1], cached[2]
    try:
        if cli_id == "claude":
            shown, ident = _claude_login(account)
        else:
            # Codex は鍵の入った auth.json を開かない。同じアカウントかは使用率の窓の「戻る時刻」の一致で疑う
            # （同じアカウントなら 5 時間・週の窓の終わりが秒まで同じ。usage.codex_window_fingerprint）。
            from app.commander import usage

            shown = _codex_login(account)
            ident = _identity_hash("codex-window", usage.codex_window_fingerprint(account))
    except (ValueError, KeyError):
        shown, ident = "", ""
    _login_cache[key] = (time.monotonic(), shown, ident)
    return shown, ident


def login_name(cli_id: str, account: str) -> str:
    """そのアカウントでログインしている名前の表示用（Claude は伏せたメール、Codex はログインの方法）。分からなければ空。"""
    return _login_pair(cli_id, account)[0]


def login_identity(cli_id: str, account: str) -> str:
    """同じアカウントかを比べるためのハッシュ（生の識別子は持たない）。分からなければ空。"""
    return _login_pair(cli_id, account)[1]


# ---- 一覧から外す既定のアカウント・使っている先・記録済みのメールの掃除 ------------------------------

def _hidden_path() -> Path:
    return accounts_root().parent / "hidden-defaults.json"


def hidden_defaults() -> set[str]:
    try:
        raw = json.loads(_hidden_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return set()
    return {c for c in raw if isinstance(c, str) and c in CLIS} if isinstance(raw, list) else set()


def _write_hidden(items: set[str]) -> None:
    path = _hidden_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(sorted(items)), encoding="utf-8")
    os.chmod(temp, 0o600)
    os.replace(temp, path)


def hide_default(cli: CliDef) -> None:
    """既定のアカウントを Nexarch の一覧から外す。CLI 自身の設定・資格情報には触らない。"""
    _write_hidden(hidden_defaults() | {cli.id})
    labels = _read_labels()
    if labels.get(cli.id, {}).pop(DEFAULT_ACCOUNT, None) is not None:
        _write_labels(labels)


def restore_default(cli: CliDef) -> None:
    _write_hidden(hidden_defaults() - {cli.id})


def in_use_counts(cli_id: str) -> dict[str, dict[str, int]]:
    """アカウントごとに、使っているコンソールの数とチームの担い手（メンバー・役割）の数。名前と件数だけ。"""
    counts: dict[str, dict[str, int]] = {}

    def bump(account: str, key: str) -> None:
        counts.setdefault(account or DEFAULT_ACCOUNT, {"consoles": 0, "team_slots": 0})[key] += 1

    try:
        from app.terminals.manager import manager

        for row in manager.list_sessions():
            if row.get("commander_cli") == cli_id:
                bump(str(row.get("commander_account") or ""), "consoles")
    except Exception:  # noqa: BLE001 - 数えられなくても一覧は止めない
        pass
    try:
        from app.commander import teams

        for team in teams.here(teams._load()):
            for member in team.get("members", []):
                if member.get("cli") == cli_id:
                    bump(str(member.get("account") or ""), "team_slots")
            for role in team.get("roles", []):
                for ep in [role.get("primary"), *(role.get("secondary") or [])]:
                    if isinstance(ep, dict) and ep.get("cli") == cli_id:
                        bump(str(ep.get("account") or ""), "team_slots")
    except Exception:  # noqa: BLE001
        pass
    return counts


def scrub_recorded_emails() -> int:
    """既に記録されたメールの生の値を消す（起動のとき）。画面の名前（labels.json）にメールが入っていれば外す。

    戻り値は外した件数。メールは返さない・ログにも出さない。
    """
    labels = _read_labels()
    removed = 0
    for names in labels.values():
        for key in [k for k, v in names.items() if EMAIL_RE.search(v)]:
            del names[key]
            removed += 1
    if removed:
        _write_labels(labels)
    return removed


def list_accounts(cli: CliDef) -> list[dict]:
    """アカウントの一覧。既定のアカウントは常に先頭（作る・消すはできない）。"""
    labels = labels_for(cli.id)
    if cli.connector == CONNECTOR_CONTROLDECK_OPENCODE:
        return [{"name": row["name"], "default": row["name"] == DEFAULT_ACCOUNT, "logged_in": None,
                 "label": labels.get(row["name"], ""), "title": row["title"]}
                for row in opencode_connections()]
    rows = [] if cli.id in hidden_defaults() else [
        {"name": DEFAULT_ACCOUNT, "default": True, "logged_in": _default_logged_in(cli),
         "label": labels.get(DEFAULT_ACCOUNT, "")}]
    root = accounts_root() / cli.id
    if root.is_dir():
        for directory in sorted(root.iterdir()):
            if directory.is_dir() and ACCOUNT_NAME_RE.fullmatch(directory.name):
                rows.append({
                    "name": directory.name,
                    "default": False,
                    "logged_in": logged_in(cli, directory),
                    "label": labels.get(directory.name, ""),
                })
    # 5 時間・週の使用率（取れる CLI だけ。commander/usage.py）
    from app.commander import usage

    in_use = in_use_counts(cli.id)
    first_by_identity: dict[str, str] = {}
    for row in rows:
        row["usage"] = usage.usage_for(cli.id, row["name"])
        row["login_name"] = login_name(cli.id, row["name"])
        row["in_use"] = in_use.get(row["name"], {"consoles": 0, "team_slots": 0})
        if cli.id == "claude":
            row["usage_statusline"] = usage.statusline_state(row["name"])
        # 同じ CLI の中で同じアカウントにログインしていないか（ハッシュで比べる。生の識別子は返さない）
        ident = login_identity(cli.id, row["name"])
        row["same_login_as"] = ""
        if ident:
            first = first_by_identity.setdefault(ident, row["name"])
            row["same_login_as"] = first if first != row["name"] else ""
    duplicated = {r["same_login_as"] for r in rows if r["same_login_as"]}
    for row in rows:
        row["duplicate_login"] = bool(row["same_login_as"]) or row["name"] in duplicated
        if row["same_login_as"]:
            row["usage"] = None          # 同じアカウントの使用率は、最初の 1 つだけに見せる（画面で「同じ」と示す）
    return rows


def env_for(cli: CliDef, account: str) -> dict[str, str] | None:
    """コンソールを開くときの環境変数。既定のアカウントなら None（付けない）。

    値は accounts_root 配下のパスだけ。検証済みのパス以外は create_session に渡さない。
    """
    if account == DEFAULT_ACCOUNT:
        return None
    if cli.connector == CONNECTOR_CONTROLDECK_OPENCODE:
        opencode_connection(validate_name(account))   # 接続はモデルで分ける（環境変数は付けない）
        return None
    if not cli.env_targets:
        raise ValueError(f"{cli.name} は既定のアカウントだけ使えます")
    directory = account_dir(cli, validate_name(account))
    if not directory.is_dir():
        raise FileNotFoundError("アカウントが見つかりません")
    if cli.id == "codex":
        ensure_codex_file_store(directory)   # 既存のアカウントのフォルダにも（開くたびに確かめる）
    env: dict[str, str] = {}
    for var, target in cli.env_targets:
        target_dir = directory if target == "dir" else _prepare_dir(directory / target)
        env[var] = str(target_dir)
    return env
