"""非公開の Add-on の目録。所有者の GitHub アカウントがこの PC の gh にいるときだけ見える。

2026-12-23 利用者「プライベートなので、所有権を持つアカウントが gh に登録されていなければ、導入ボタンさえ出ないように」。
- このリポジトリは公開なので、非公開の Add-on の名前も URL もここに書かない。所有者（OWNER）の非公開リポジトリのうち、
  トピック TOPIC を付けたものから、既定のブランチの FILE を読む。所有者のログインが無ければ何も見つからず、導入の口も 404 になる。
- 目録の中身は公開の trusted-catalog.json と同じ形へ直す。署名の検証・降格の拒否・展開の検査は release_bundle のまま。
- 通信は gh に任せる（非公開の Release は認証が要る）。トークンは子プロセスの環境だけを通り、記録・返事に出さない。
- 導入済みの Add-on は、後でログインが無くなっても一覧に残す（無効化と削除ができるように）。更新はログインが要る。
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import os
import subprocess
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import IO, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.addons.schema import HostCapability
from app.config import data_dir
from app.security.offline import ensure_external_allowed

OWNER = "souten-yd"
TOPIC = "aonexis-addon"
FILE = "aonexis-catalog.json"
SAVED = "private-catalog.json"   # 導入したときの目録の写し（data/features/<id>/）
TTL = 600.0
RAW = "application/vnd.github.raw+json"
BINARY = "application/octet-stream"
logger = logging.getLogger("control_deck.features")
# 鍵束（GNOME Keyring など）がロックされていると、gh は解錠を待って返らない。画面が待つのは短くし、gh は止めずに裏で待たせる:
# gh は期限の近いトークンを入れ替えてから返すことがあり、途中で止めるとログインを失う（`gh auth token --help`、2.108）
KEYRING_WAIT = 2.0      # 返るときは 0.1 秒ほど。画面の最初の表示がこの分だけ遅れるので長くしない
LATE_TTL = 600.0        # 遅れて届いたトークンを使い回す長さ（ロックされた鍵束では、尋ね直すたびに 60 秒ほどかかる）
_asking: dict[tuple[str, ...], _Ask] = {}      # 尋ね方ごとに、同時に 1 つだけ
_asking_lock = threading.Lock()
_found: tuple[float, str, dict[str, dict]] | None = None      # (確かめた時刻, 使ったトークンの指紋, 目録)


class PrivateCatalogError(RuntimeError):
    pass


class Entry(BaseModel):
    """非公開リポジトリ側に置く目録。大きさと時間の上限は Host が決める。"""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{0,63}$")
    name: str = Field(min_length=1, max_length=60)
    summary: str = Field(min_length=1, max_length=200)
    artifact_name: str = Field(pattern=r"^[A-Za-z0-9._{}-]{1,120}\.tar\.gz$")
    allowed_host_capabilities: list[HostCapability] = Field(max_length=32)
    publisher_keys: list[str] = Field(min_length=1, max_length=4)
    # 配布物のある構成。無い目録は今までどおり Linux 用だけとみなす
    platforms: list[Literal["linux-x86_64", "macos-arm64"]] = Field(default=["linux-x86_64"], min_length=1, max_length=2)
    # 止まっては困る常駐。どの終わり方でも起こし直し、ログインのときに OS が直接起こし、毎日の自動更新から外す
    keep_running: bool = False

    def spec(self, repo: str) -> dict[str, Any]:
        return {
            "name": self.name, "kind": "release-bundle", "route_gated": True, "summary": self.summary,
            "private_repo": repo, "artifact_name": self.artifact_name, "addon_id": self.id,
            "allowed_host_capabilities": list(self.allowed_host_capabilities), "publisher_keys": self.publisher_keys,
            "platforms": list(self.platforms),
            "max_download_bytes": 536870912, "max_expanded_bytes": 1073741824,
            "smoke_timeout_sec": 120, "provision_timeout_sec": 600, "retain_versions": 2, "preview": False,
            **({"keep_running": True} if self.keep_running else {}),      # 印の無い物の写しは、今までと同じ中身のまま
        }


def _gh(args: list[str], *, token: str = "", stdout: IO[bytes] | int = subprocess.PIPE, timeout: float | None = 30) -> bytes:
    environment = {**os.environ, "GH_PROMPT_DISABLED": "1", "NO_COLOR": "1"}
    if token:
        environment["GH_TOKEN"] = token
    try:
        result = subprocess.run(["gh", *args], stdout=stdout, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
                                env=environment, timeout=timeout, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise PrivateCatalogError(f"gh を実行できません（{type(exc).__name__}）") from exc
    if result.returncode != 0:
        raise PrivateCatalogError("GitHub から読めません")
    return result.stdout or b""


class _Ask:
    """gh への 1 回の問い合わせ。返るまで裏で待つ。"""

    def __init__(self, user: tuple[str, ...]) -> None:
        self.user, self.token, self.started = user, "", time.monotonic()
        self.finished, self.done = 0.0, threading.Event()
        threading.Thread(target=self._run, name="gh-token", daemon=True).start()

    def _run(self) -> None:
        try:
            self.token = _gh(["auth", "token", "--hostname", "github.com", *self.user], timeout=None).decode().strip()
        except (PrivateCatalogError, UnicodeError):
            pass      # gh が無い・断られた・読めない。どれも「ログインが無い」と同じ扱い
        finally:
            self.finished = time.monotonic()
            self.done.set()

    def late(self) -> bool:
        return (self.finished or time.monotonic()) - self.started >= KEYRING_WAIT

    def usable(self) -> bool:
        """待っている途中か、遅れて届いたばかりか。ふだん（すぐ返る）は毎回尋ね直す。"""
        return not self.done.is_set() or bool(self.token) and self.late() and time.monotonic() - self.finished < LATE_TTL


def _ask_token(*user: str) -> str | None:
    """gh にトークンを尋ねる。無ければ空、KEYRING_WAIT のうちに返らなければ None（gh は止めない）。"""
    with _asking_lock:
        ask = _asking.get(user)
        if fresh := ask is None or not ask.usable():
            ask = _asking[user] = _Ask(user)
    if ask.done.wait(max(0.0, ask.started + KEYRING_WAIT - time.monotonic())):
        return ask.token
    if fresh:
        logger.warning("gh がトークンを返しません。鍵束がロックされているようです")
    return None


def _token() -> str:
    """gh に登録された所有者のトークン（今選ばれているアカウントが別でもよい）。通信はしない。

    鍵束が返らないときだけ、今選ばれているアカウントのトークン（gh の設定に書かれていれば鍵束を通らない）で代える。
    所有者のものかは _discover が GitHub に尋ねて確かめるので、別のアカウントなら何も出ない。"""
    token = _ask_token("--user", OWNER)
    return token if token is not None else _ask_token() or ""


def keyring_problem() -> str:
    """鍵束がロックされて、gh がすぐに返らないか（自己診断のため。gh は動かさない）。"""
    named, active = _asking.get(("--user", OWNER)), _asking.get(())
    if named is None or not named.usable() or not named.late():
        return ""
    if named.done.is_set():
        return f"返るまで {named.finished - named.started:.0f} 秒かかりました"
    if active is not None and active.late() and not active.done.is_set():
        return "GitHub のログインを確かめられません"
    return "今選ばれている GitHub のアカウントで代えています"


def _api(path: str, *, accept: str = "application/vnd.github+json", token: str = "", **options: Any) -> bytes:
    token = token or _token()
    if not token:
        raise PrivateCatalogError(f"GitHub に {OWNER} でログインしていません。ホストで gh auth login をしてください")
    ensure_external_allowed("非公開の Add-on の確認と取得")
    return _gh(["api", "--hostname", "github.com", "-H", f"Accept: {accept}", path], token=token, **options)


def _discover(token: str) -> dict[str, dict]:
    if json.loads(_api("user", token=token)).get("login") != OWNER:
        return {}
    repos = json.loads(_api("user/repos?affiliation=owner&visibility=private&sort=pushed&per_page=100", token=token))
    specs: dict[str, dict] = {}
    for repo in repos:
        name = str(repo.get("full_name"))
        if TOPIC not in (repo.get("topics") or []) or not name.startswith(OWNER + "/"):
            continue
        try:
            entry = Entry.model_validate_json(_api(f"repos/{name}/contents/{FILE}", accept=RAW, token=token))
        except (PrivateCatalogError, ValidationError) as exc:
            logger.warning("非公開の Add-on の目録を読めません（%s）", type(exc).__name__)
            continue
        specs[entry.id] = entry.spec(name)
    return specs


def visible() -> dict[str, dict]:
    """導入してよい非公開の Add-on。ログインは毎回、目録は TTL ごと（トークンが変わればすぐ）に確かめる。分からなければ出さない。"""
    global _found
    token = _token()
    if not token:
        _found = None
        return {}
    now = time.monotonic()
    mark = hashlib.sha256(token.encode()).hexdigest()
    if _found is None or now - _found[0] >= TTL or _found[1] != mark:
        try:
            _found = (now, mark, _discover(token))
        except (PrivateCatalogError, ValueError, AttributeError, RuntimeError) as exc:
            logger.warning("非公開の Add-on を確かめられません（%s）", type(exc).__name__)
            _found = None
            return {}
    return _found[2]


def installed() -> dict[str, dict]:
    """この PC に導入済みのもの。通信も gh も要らない。"""
    specs: dict[str, dict] = {}
    for path in (data_dir() / "features").glob(f"*/{SAVED}"):
        try:
            spec = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if (path.parent / "current").is_symlink() and isinstance(spec, dict) and spec.get("private_repo"):
            specs[path.parent.name] = spec
    return specs


def remember(feature_id: str, spec: dict[str, Any]) -> None:
    path: Path = data_dir() / "features" / feature_id / SAVED
    partial = path.with_suffix(".part")
    partial.write_text(json.dumps(spec, ensure_ascii=False), encoding="utf-8")
    partial.replace(path)


@contextlib.contextmanager
def remembering(feature_id: str, spec: dict[str, Any]) -> Iterator[None]:
    """導入・更新の間、目録の写しを先に書いておく（途中で本体が落ちても、起動時の復旧がこの機能を知っている）。

    失敗したら、元の写しへ戻す（初めての導入なら消す）。書くのは、呼んだ側が初めに読んだ目録の中身そのまま。"""
    path: Path = data_dir() / "features" / feature_id / SAVED
    before = path.read_bytes() if path.is_file() else None
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    remember(feature_id, spec)
    try:
        yield
    except BaseException:
        if before is None:
            path.unlink(missing_ok=True)
        else:
            partial = path.with_suffix(".part")
            partial.write_bytes(before)
            partial.replace(path)
        raise


def release(repo: str) -> bytes:
    return _api(f"repos/{repo}/releases/latest")


def asset(repo: str, item: dict[str, Any], limit: int, *, stdout: IO[bytes] | int = subprocess.PIPE) -> bytes:
    """Release の 1 ファイル。大きさは GitHub の申告で先に断り、受け取った後に呼び手が署名の値と照合する。"""
    if not 0 < int(item.get("size") or 0) <= limit:
        raise PrivateCatalogError("Release のファイルの大きさが上限の外です")
    return _api(f"repos/{repo}/releases/assets/{int(item['id'])}", accept=BINARY, stdout=stdout, timeout=1800)
