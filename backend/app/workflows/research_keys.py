"""調査の道具（web_search・read_page）が使うキーと、調べるフォーラムの一覧（2026-11-23 利用者「Reddit の API を登録するところを作って、
入っていたらそれを使って検索できるように。XDA など技術的に有望なフォーラムも検索したい」）。

- キー: Reddit（OAuth のアプリ）と Stack Exchange（任意）。`knowledge/sources.py` と同じく Fernet で暗号化して data_dir/research/keys.json に置く。
  値は画面・ログ・API の応答・監査に出さない（設定済みか・末尾 4 文字だけ）。
- フォーラム: Discourse 系（公開の search.json が匿名で使える）の既定の一覧＋利用者が足したドメイン。ドメインの形だけ許す
  （小文字・英数字・ハイフン・ドット。IP・localhost・内部の名前は不可。通信は egress が内部アドレスも断る）。
"""
from __future__ import annotations

import re

from app.config import data_dir
from app.security import keystore

FIELDS = ("reddit_client_id", "reddit_client_secret", "reddit_username", "stackexchange_key", "github_token")

DEFAULT_FORUMS = (
    "forum.level1techs.com", "discuss.huggingface.co", "discuss.pytorch.org", "discourse.ubuntu.com",
    "discussion.fedoraproject.org", "community.frame.work", "discourse.nixos.org", "users.rust-lang.org",
    "community.home-assistant.io", "forums.developer.nvidia.com",
)
MAX_EXTRA = 30
# 調査の設定。名前: (最小, 最大, 既定)。調べる量（周・回数・資料・時間）は設定に持たせず、深さと形の表（research_budget）で決める
# llm_parallel: 調査で LLM を呼ぶ処理の同時数。0 は自動（モデルの並列のスロット数から。会話に 1 つ残す）、1〜8 は固定の上書き
# llm_reserve: Deep Research が他の利用者のために空けておく枠（既定 0 = 空き枠を全部使う）
# verify_minutes: 主張を LLM で照合する時間の上限（分）。表の時間より短くしたいときに効く。超えた分は「未照合」と記録する（決まりだけの検査は全件）
# dr_plan_confirm: 調べる前に計画を見せて、続ける・直す・やめるを選べる（環境変数 CD_DR_PLAN_CONFIRM=0/1 が優先）
LIMITS = {"llm_parallel": (0, 8, 0), "llm_reserve": (0, 4, 0), "verify_minutes": (1, 120, 20), "dr_plan_confirm": (0, 1, 0)}
# やめた設定（2026-12-25。docs/design-research-renewal.md §2.1）。古い画面・自動化が送ってきても断らず、保存しない。保存済みの値は読まない
RETIRED = frozenset({"read_per_aspect", "max_sources", "dr_context", "dr_search", "dr_writing", "dr_citation", "dr_scale", "dr_roles", "dr_intent",
                     "dr_chunks_only", "dr_snowball", "dr_oa_fetch", "dr_style", "dr_compare_auto", "dr_compare_n", "dr_dig_auto", "dr_dig_depth",
                     "dr_dig_concepts"})


class ResearchKeyError(ValueError):
    pass


_DOMAIN = re.compile(r"^(?=.{4,100}$)[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+$")


def _path():
    d = data_dir() / "research"
    d.mkdir(parents=True, exist_ok=True)
    return d / "keys.json"


_store = keystore.NamedKeys(lambda: _path())
_lock = _store.lock
_load = _store.load
_save = _store.save


def secret(name: str) -> str:
    return _store.secret(name)


def set_keys(values: dict[str, str]) -> None:
    """キーを保存する（空文字は削除）。知らない名前は拒む。"""
    _store.set_many(values, known=FIELDS.__contains__, unknown=lambda _n: ResearchKeyError("知らない項目です"))


def hint(name: str) -> str:
    """末尾 4 文字（短い値は出さない）。"""
    return keystore.tail_hint(secret(name))


def reddit() -> dict | None:
    """Reddit の認証情報。3 つそろったときだけ返す（UA にユーザー名が要る）。"""
    cred = {"client_id": secret("reddit_client_id"), "client_secret": secret("reddit_client_secret"),
            "username": secret("reddit_username")}
    return cred if all(cred.values()) else None


def valid_domain(text: str) -> str:
    """ドメインの形だけ許す。正規化した名前を返し、IP・localhost・形が違うものは ResearchKeyError。"""
    domain = re.sub(r"^[a-z]+://", "", str(text or "").strip().lower(), flags=re.I).split("/", 1)[0].split(":", 1)[0]
    domain = domain.removeprefix("www.")
    if re.fullmatch(r"[0-9.]+", domain) or domain.endswith((".local", ".localhost", ".internal", ".lan")) or not _DOMAIN.match(domain):
        raise ResearchKeyError(f"フォーラムのドメインとして使えません: {str(text)[:60]}")
    return domain


def extra_forums() -> list[str]:
    return [d for d in _load().get("forums", []) if isinstance(d, str)]


def set_extra_forums(domains: list[str]) -> None:
    """利用者が足した Discourse のドメイン（空のリストで全部消す）。"""
    cleaned = list(dict.fromkeys(valid_domain(d) for d in domains))
    if len(cleaned) > MAX_EXTRA:
        raise ResearchKeyError(f"足せるのは {MAX_EXTRA} 件までです")
    with _lock:
        raw = _load()
        raw["forums"] = cleaned
        _save(raw)


def forums() -> list[str]:
    """調べる Discourse のドメイン（既定＋足したもの）。"""
    return list(dict.fromkeys([*DEFAULT_FORUMS, *extra_forums()]))


def limits() -> dict[str, int]:
    """調査の設定（LIMITS）。範囲外・壊れた値は範囲へ寄せる。やめた設定の保存済みの値は読まない。"""
    raw = _load().get("limits", {})
    out = {}
    for name, (low, high, default) in LIMITS.items():
        try:
            out[name] = max(low, min(high, int(raw.get(name, default))))
        except (TypeError, ValueError):
            out[name] = default
    return out


_EMAIL = re.compile(r"^[A-Za-z0-9._%+\-]{1,64}@[A-Za-z0-9\-]+(\.[A-Za-z0-9\-]+)+$")


def contact_email() -> str:
    """学術 API（Unpaywall・OpenAlex）へ送る連絡先（利用者が任意に設定・既定は空）。空なら送らず、Unpaywall も呼ばない。"""
    return str(_load().get("contact_email") or "")


def set_contact_email(value: str) -> None:
    text = str(value or "").strip()
    if text and (not _EMAIL.match(text) or text.lower().endswith(("@example.com", "@example.org", "@example.net"))):
        raise ResearchKeyError("実在するメールアドレスの形で入れてください（空にすると送りません）")
    with _lock:
        raw = _load()
        if text:
            raw["contact_email"] = text
        else:
            raw.pop("contact_email", None)
        _save(raw)


def flag(name: str) -> bool:
    """入・切の設定（LIMITS の 0/1 の項目）。環境変数 CD_DR_<NAME> が設定より優先。"""
    import os

    env = os.environ.get(f"CD_{name.upper()}")
    if env in ("0", "1"):
        return env == "1"
    return bool(limits().get(name, LIMITS[name][2]))


def set_limits(values: dict[str, str]) -> None:
    """調査の設定を保存する（範囲外・数字でない値・知らない名前は拒む。やめた設定は受けて捨てる）。"""
    cleaned = {}
    for name, value in values.items():
        if name in RETIRED:
            continue
        if name not in LIMITS:
            raise ResearchKeyError("知らない項目です")
        low, high, _ = LIMITS[name]
        try:
            number = int(str(value).strip())
        except ValueError as exc:
            raise ResearchKeyError("数字で入れてください") from exc
        if not low <= number <= high:
            raise ResearchKeyError(f"{low}〜{high} の間で入れてください")
        cleaned[name] = number
    with _lock:
        raw = _load()
        raw["limits"] = {**raw.get("limits", {}), **cleaned}
        _save(raw)


def reset_limits() -> None:
    with _lock:
        raw = _load()
        raw.pop("limits", None)
        _save(raw)
