"""守るデータ（自分のアイデア・案件・規格）の判定と、ローカル LLM だけに限る関門を 1 か所に集める。

利用者の決定（2026-11-29）: 「新しいアイデア（新規創出のアイデア情報）は絶対に外に出してはいけない。インターネットや API から
取ってきたデータは外に出ても大丈夫。AI アシスタントがロックされた時はローカル LLM 以外は使えない。規格データも外に出しては
いけない」。扱いは **守るデータはローカル LLM へは承認なしで使ってよい。それ以外（クラウドの LLM・会話に結び付けた例外・
書き出し）はすべて拒否**。AI の判断・指示文には頼らず、データを渡す直前の関数がここを呼ぶ。

守るデータ（保護データ）:
- (A) 利用者自身の発明・案件の情報: `app/patents/` の案件と、知識の patents の分野の **公開でない文書**（sensitivity != public）。
- (B) 規格: 知識の standards の分野の文書すべて。
- ai_use が local_only / prohibited の文書（利用者・規格の許諾判定が「外へ出すな」と決めたもの）。
公開の文書（patents の分野でも sensitivity=public）・インターネットや API から取った資料は守らない。

新しい LLM の呼び出し・道具・書き出しを足すときは、データを渡す前にここの `is_protected_*`・`require_local_for` を通す（AGENTS.md）。
"""
from __future__ import annotations

import json

from app.knowledge import intake, store

PROTECTED_SHARDS = intake.PROTECTED_SHARDS
LOCAL_ONLY_AI_USE = intake.LOCAL_ONLY_AI_USE

REFUSAL = "規格・自分のアイデアのコレクションはローカル LLM だけで使えます"
EXPORT_REFUSAL = ("規格・自分のアイデア（特許の分野の非公開の文書）を含むコレクションは、外へ出す書き出しができません"
                  "（ローカルのバックアップを使ってください）")
AUTO_LOCK_NOTICE = "保護された資料を使ったため、この会話は以後ローカル LLM 専用です"


class ProtectedLocalOnly(Exception):
    """守るデータを、ローカルでない接続先へ渡そうとした。実行前に断る。"""


def _shard_of(doc: dict) -> str:
    """文書（または断片）の分野。参照（`shard:id`）の接頭辞を先に見る（DB を引かない）。無ければコレクション名から。"""
    shard = str(doc.get("shard") or "")
    if not shard:
        for key in ("ref", "doc_ref", "chunk_ref"):
            head, sep, _ = str(doc.get(key) or "").partition(":")
            if sep and head in store.SHARDS:
                shard = head
                break
    if not shard and doc.get("collection"):
        shard = _collection_shard(str(doc["collection"]))
    return shard


def _collection_shard(name: str) -> str:
    try:
        ref = store.find_collection(name)
    except store.KnowledgeError:
        return ""    # 名前が不正＝存在しない。守る対象ではない
    return ref.shard if ref is not None else ""


def is_noesis_vault_shard(shard_id: str) -> bool:
    """Noesis（QNAP）の分野の名前が守る資料（金庫）か。Noesis の決まり（`_vault` で終わる・standards は常に金庫）と ControlDeck の
    守る分野名（PROTECTED_SHARDS）。PC の写し（knowledge/noesis_replica）が、Noesis の申告が無くても金庫として扱うために使う（fail-closed）。"""
    name = str(shard_id or "")
    return name.endswith("_vault") or name == "standards" or name in PROTECTED_SHARDS


def is_protected_doc(doc: dict) -> bool:
    """この文書を、ローカル LLM 以外へ渡してはならないか。入口（intake）が書いた方針（meta.policy）の protected を読む。
    方針の無い古い文書・方針と列が食い違う文書は、従来どおり分野・区分から推測する（同じ規則 intake.protected_for。安全側）。
    分野が分からない文書は ai_use だけで判定する。"""
    if str(doc.get("ai_use") or "allowed") in LOCAL_ONLY_AI_USE:
        return True      # 列が外へ出すなと言っているものは、方針が何と言っていても守る（二重の守り）
    if _shard_of(doc) == "standards":
        return True      # 規格の分野は方針の値に関係なく常に守る（方針が壊れても漏らさない。2026-11-30 Claude のレビュー）
    policy = intake.policy_of(doc)
    if policy is not None:
        return bool(policy["protected"])
    # patents の分野は、公開と明示された文書だけ守らない（欠けていたら守る側）
    return intake.protected_for(_shard_of(doc), str(doc.get("sensitivity") or ""), str(doc.get("ai_use") or "allowed"))


# 家の中の道（Noesis）を止める理由になる「秘密」の種類。守る対象はアイデア・案件と規格だけ（2026-11-29 の定義）。
SECRET_KINDS = ("idea", "case")


def is_secret_doc(doc: dict) -> bool:
    """家の中の道（Noesis への問い）を止める理由になる文書か。is_protected_doc より狭い。
    - 守る: 規格の分野（米国政府の公開規格を除く）・特許の分野の非公開（案件・アイデア）・種類が idea / case の文書。
    - 止める理由にしない: 購入した本などの local_only。これは中身をクラウドの LLM へ出さない印で、問いの言葉を家の Noesis へ送ることは止めない。
      本の中身を外へ出さない守り（is_protected_doc）は変えない。
    根拠: 2026-12-12 利用者「無駄に止めなくて良い。必要な防御のみ徹底して」。購入した本が結果にあるだけで、技術の問いの横断検索が Noesis を問わなくなっていた。"""
    shard = _shard_of(doc)
    if shard == "standards":
        return not is_public_us_gov_standard(doc)
    if shard == "patents":
        return is_protected_doc(doc)
    policy = intake.policy_of(doc)
    return bool(policy is not None and policy.get("kind") in SECRET_KINDS)


def is_secret_collection(name: str) -> bool:
    """範囲に指定された資料集が、家の中の道を止める理由になるか（規格・特許の分野の守る資料集だけ。本の資料集は数えない）。"""
    if not name or not is_protected_collection(name):
        return False
    return _collection_shard(str(name)) in ("standards", "patents")


def is_public_us_gov_standard(doc: dict) -> bool:
    """規格の分野の文書のうち、**米国政府の公開文書**（FAA の AC・Order、DoD 配布区分 A。著作権の対象でなく AI 利用も可と判定されたもの）を、Noesis の公開の分野へ送ってよいか。
    is_protected_doc は規格の分野を常に守る側に保つ（これは変えない）。この関数は送る道（noesis_migrate の standards）だけが呼ぶ **唯一の例外**で、全部が揃うときだけ真:
    規格の分野・区分 public・ai_use allowed・方針の protected が偽（方針あり）・入口の判定の道具が us_gov_public・判定の結果が AI 利用可で保存可・DoD は配布区分 A。足りない・壊れているものは偽（守る側）。"""
    if _shard_of(doc) != "standards" or str(doc.get("sensitivity") or "") != "public" or str(doc.get("ai_use") or "") != "allowed":
        return False
    policy = intake.policy_of(doc)
    if policy is None or policy.get("protected") is not False or policy.get("sensitivity") != "public" or policy.get("ai_use") != "allowed":
        return False
    meta = doc.get("meta")
    if isinstance(meta, str):
        try:
            meta = json.loads(meta or "{}")
        except json.JSONDecodeError:
            return False
    if not isinstance(meta, dict):
        return False
    given = meta.get("license_input") if isinstance(meta.get("license_input"), dict) else {}
    decided = meta.get("license") if isinstance(meta.get("license"), dict) else {}
    if given.get("instrument") != "us_gov_public" or decided.get("instrument") != "us_gov_public":
        return False
    if decided.get("ai_use") != "allowed" or decided.get("storage") != "shared_server" or policy.get("store_fulltext") is not True:
        return False
    if str(decided.get("publisher") or "") == "dod" and str(given.get("distribution") or "").strip().upper() != "A":
        return False
    return str(decided.get("publisher") or "") in ("faa", "dod")


def is_protected_collection(name: str) -> bool:
    """このコレクションの内容を LLM へ渡すとき、ローカルだけに限るか。standards の分野は常に。patents の分野は、
    公開のコレクション（公式 API・フィードから取った公報だけを入れる patent-sources など）を除いて守る。"""
    if not name:
        return False
    try:
        ref = store.find_collection(str(name))
    except store.KnowledgeError:
        return False
    if ref is None:
        return False
    # 種類の既定が守る側（本＝local_only）の資料集は、文書を読む前の関所（LLM を呼ぶ前の断り）でも守る側として扱う
    return intake.protected_for(ref.shard, ref.sensitivity, intake.KIND_AI_USE_DEFAULT.get(ref.kind, "allowed"))


def protected_collections(names) -> list[str]:
    return [n for n in dict.fromkeys(names or []) if is_protected_collection(n)]


def sources_protected(sources) -> bool:
    """知識の道具が返した出典（context.build の sources）のうち、守るデータが 1 つでもあるか。"""
    return any(bool(s.get("protected")) or is_protected_collection(str(s.get("collection") or ""))
               for s in sources or [] if isinstance(s, dict))


def collection_has_protected_docs(ref: store.CollectionRef) -> bool:
    """書き出しを断る判定。standards の分野、または patents の分野に公開でない文書があれば True。
    （ai_use だけが local_only の一般の文書は、利用者が自分で決めた区分なので書き出しは今までどおり）"""
    if intake.protected_for(ref.shard, "public", "allowed"):
        return True      # 区分に関係なく守る分野（規格）
    if not intake.protected_for(ref.shard, "confidential", "allowed"):
        return False     # 区分で決まる分野（特許）以外は、ai_use だけの文書を書き出しから除く対象にしない
    conn = store.connect(ref.shard)
    try:
        return conn.execute("SELECT 1 FROM documents WHERE collection_id=? AND sensitivity!='public' LIMIT 1",
                            (ref.id,)).fetchone() is not None
    finally:
        conn.close()


def is_local_endpoint(base_url: str, model: str) -> bool:
    """接続先が ControlDeck の管理するローカルの LLM か（local-only の契約 require_local_target と同じ判定）。
    ゲートウェイ宛・cloud: は実エンドポイントへ解決してから見る。解決できない・分からないものは False（守る側）。"""
    from fastapi import HTTPException

    from app.knowledge import context
    from app.models_mgmt.runtime_provider import resolve_target

    if str(model or "").startswith("cloud:"):
        return False
    try:
        resolved_url, resolved_model = resolve_target(base_url, model)
    except HTTPException:
        return False
    if str(resolved_model or "").startswith("cloud:"):
        return False
    return context.is_local_model(resolved_url, resolved_model)


def require_local_endpoint(base_url: str, model: str) -> None:
    """守るデータを渡す接続先がローカルでなければ ProtectedLocalOnly。"""
    if not is_local_endpoint(base_url, model):
        raise ProtectedLocalOnly(REFUSAL)


def require_local_for(collections, base_url: str, model: str) -> None:
    """collections のどれかが守るコレクションなら、接続先がローカルでなければ実行前に断る（ProtectedLocalOnly）。
    守るコレクションが無ければ何もしない（今までどおり）。"""
    if protected_collections(collections):
        require_local_endpoint(base_url, model)
