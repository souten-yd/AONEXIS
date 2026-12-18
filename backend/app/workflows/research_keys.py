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
# 読むページ数と出典の上限（2026-11-23 利用者「ニュースを調べて 3 件くらいしか文献を調査していない。エビデンスを増やせるか」）
# llm_reserve: Deep Research が他の利用者のために空けておく枠（既定 0 = 空き枠を全部使う）
# verify_minutes: 検証の段が LLM で主張を照合する時間の予算（分）。件数ではなく時間で区切る。超えた分は not_checked（決定論の検査は全件）
# llm_parallel: 調査で LLM を呼ぶ処理の同時数。0 は自動（モデルの並列のスロット数から。会話に 1 つ残す）、1〜8 は固定の上書き
LIMITS = {"read_per_aspect": (2, 10, 5), "max_sources": (5, 30, 20), "llm_parallel": (0, 8, 0), "llm_reserve": (0, 4, 0),
          "verify_minutes": (1, 120, 20),
          # Deep Research の製品並み化（docs/PLAN-deepresearch-product-level.md）。0=従来どおり（既定）・1=入。環境変数 CD_DR_<名前>=0/1 が設定より優先（物差しの入・切の比較用）
          "dr_context": (0, 1, 0), "dr_search": (0, 1, 0), "dr_writing": (0, 1, 0), "dr_citation": (0, 1, 0),
          "dr_scale": (0, 1, 0), "dr_roles": (0, 1, 0), "dr_plan_confirm": (0, 1, 0), "dr_intent": (0, 1, 0),   # dr_intent: 計画の前に「求めていること」をブレストする（research_brainstorm）
          "dr_chunks_only": (0, 1, 0), "dr_snowball": (0, 1, 0),
          "dr_oa_fetch": (0, 12, 3),
          # 「比べる（表）」の段（research_compare）。dr_style: 既定の調べ方（0=指定なし・1=標準・2=比べる・3=根っこまで掘る・4=広く浅く・5=一次資料を掘る。チャットの明示が優先）。
          # dr_compare_auto: 計画が「比べる問い」と判定したとき自動で表の段を動かす（0=勧めるだけ・既定）。dr_compare_n: 並べる対象の上限
          "dr_style": (0, 5, 0), "dr_compare_auto": (0, 1, 0), "dr_compare_n": (2, 15, 8),
          # 「根っこまで掘る」の段（research_concepts）。dr_dig_auto: 計画が「仕組みを掘る問い」と判定したとき自動で掘る（0=勧めるだけ・既定）。dr_dig_depth: 掘る深さ（1〜2 段）。dr_dig_concepts: 鍵の概念の数の上限
          "dr_dig_auto": (0, 1, 0), "dr_dig_depth": (1, 2, 1), "dr_dig_concepts": (1, 8, 4)}   # dr_oa_fetch: 1 周に論文の本文（OA）を取りに行く件数（既定 3・上限 12。エキスパートの設定）
# 名前: (最小, 最大, 既定)。dr_chunks_only: 段 1 を「塊のみ」（学びのメモなし）にする。dr_context が 1 のときだけ効く（測り分け用）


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
    """観点ごとに読むページ数（ふつうの深さ。速い・深いはここから決まる）と出典の上限。範囲外・壊れた値は範囲へ寄せる。"""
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
    """段ごとの入・切（LIMITS の 0/1 の項目）。環境変数 CD_DR_<NAME> が設定より優先。"""
    import os

    env = os.environ.get(f"CD_{name.upper()}")
    if env in ("0", "1"):
        return env == "1"
    return bool(limits().get(name, LIMITS[name][2]))


ROLES = ("search", "extract", "verify", "write")   # 段 5: 検索の語の生成（計画・不足の評価）・資料の抜き出し（学びのメモ）・照合（検証・引用）・執筆（章・編集）
_ROLE_MODEL = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/@+\- ]{0,119}$")


def roles() -> dict[str, str]:
    """段ごとのモデル名（空＝今のモデル）。フラグ dr_roles が入のときだけ使われる。"""
    raw = _load().get("roles", {})
    return {r: str(raw.get(r) or "") for r in ROLES}


def set_roles(values: dict[str, str]) -> None:
    cleaned = {}
    for name, value in values.items():
        if name not in ROLES:
            raise ResearchKeyError("知らない項目です")
        text = str(value or "").strip()
        if text and not _ROLE_MODEL.match(text):
            raise ResearchKeyError("モデル名として使えません（英数字と . _ : / @ + - だけ）")
        cleaned[name] = text
    with _lock:
        raw = _load()
        raw["roles"] = {**raw.get("roles", {}), **cleaned}
        _save(raw)


def set_limits(values: dict[str, str]) -> None:
    """読むページ数・出典の上限を保存する（範囲外・数字でない値は拒む）。"""
    cleaned = {}
    for name, value in values.items():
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


def reset_roles() -> None:
    with _lock:
        raw = _load()
        raw.pop("roles", None)
        _save(raw)
