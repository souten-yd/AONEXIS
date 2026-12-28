"""知識の DB（knowledge の各 shard）へ文書を書き込む唯一の入口。

利用者の決定（2026-11-29）「ライセンス判定は入り口を統合して、その前で判定してから DB に登録する流れに。
いろんな経路でライセンス判定する経路は入れない」。

- 区分（分野・守る資料か）とライセンスの判定（standards_license.evaluate）は **この中だけ**で行う。
  本文を保存してよいか（store_fulltext）・埋め込み・LLM に使ってよいか（ai_use）は ``admit`` が決め、
  文書の付加情報（meta の license）として ``write`` が書く。後の段（ingest・埋め込み）は値に従うだけで判定しない。
- 流れ: ``admit(collection, license_input)`` → 本文の分割・埋め込み（Admission の値に従う）→ ``write(admission, ...)``。
  分割・埋め込みが要らない経路は ``intake(...)`` 1 回で両方を行う。
- 規格の分野（shard=standards）は license_input（入手経路など）が無いと admit が断る。汎用の口（資料集の文書追加・
  取り込みジョブ・PDF・グラフ・コピー・RAG ノード・一括取り込み）は license_input を持たないので、規格へは入れない。
  経路ごとに「規格なら 422」を書かない。規格は knowledge/standards.py（利用者の入力から license_input を作る）だけが入れる。
- ``store.add_document`` を呼んでよいのはこのファイルだけ（tests/test_knowledge_documents.py が入口の外からの呼び出しを
  コードで検出する）。
- **方針（policy）**: 区分（sensitivity）・AI 利用（ai_use）・守る資料か（protected）・本文の保存の可否は ``admit`` が
  1 回だけ決め、文書の meta.policy に書く。後の段（分割・埋め込み・図表の説明・作り直し・外部 LLM への送信の関門）は
  この値を読むだけで、自分では判定しない。読み出し側（knowledge/protection.py）は meta.policy を読む（policy が無い古い
  文書だけ、従来どおり分野・区分から ``protected_for`` で推測する＝安全側）。種類（kind）ごとの既定は KIND_RULES の表。
"""
from __future__ import annotations

import asyncio
import json
from dataclasses import asdict, dataclass, field, replace

from app.knowledge import standards_license as sl
from app.knowledge import store

STANDARDS_SHARD = "standards"
STANDARDS_ENTRY_MESSAGE = ("規格は Knowledge › 規格 から登録してください"
                           "（購入した規格は本文の保存・AI 利用のライセンス判定を通す必要があり、汎用の口からは足せません）")

LicenseInput = sl.LicenseRecord

POLICY_VERSION = 1
LOCAL_ONLY_AI_USE = ("local_only", "prohibited")
# 守る資料の分野（自分のアイデア＝特許の分野・規格）。公開と明示された特許の分野の文書だけ守らない。
PROTECTED_SHARDS = ("patents", "standards")

# 種類（kind）ごとの区分の規則。経路（API・ノード・取得ループ）は種類を名乗るだけで、区分は自分では決めない。
#   public: 公開情報（インターネット・公式 API から取ったもの）。区分は常に public
#   confidential: 常に機密（会話の資料。公開へは上げない）
#   それ以外は、利用者の指定 → 資料集の区分の順。機密の資料集へ public を入れるには allow_public が要る
KIND_RULES: dict[str, str] = {
    "document": "inherit",           # 画面・API・ノードからの汎用の取り込み
    "bulk": "inherit",               # 一括取り込み（NDJSON/CSV）
    "workflow": "inherit",           # ワークフローのノード
    "patent_literature": "inherit",  # 特許・論文の文献（既定は機密。公開済みの公報だけ allow_public で public）
    "rebuild": "inherit",            # 作り直し（既存の文書の区分を引き継ぐ）
    "standard": "inherit",           # 規格（ライセンス判定は license_input）
    "news": "public",                # ニュースの記事
    "public_source": "public",       # 公式 API・フィードから取った公開データ
    "conversation": "confidential",  # 会話の添付・会話の資料
    # 保存の道がまだ無い種類（Web 調査の結果・生成物を知識へ載せるときは、新しい経路を作らずこの種類で入口を通す。
    # 既定は機密＝守る側。生成物は入力のうち最も厳しい区分を継承する規則を、保存の道を作るときに足す）
    "web_research": "inherit",
    "generated": "inherit",
    # 読み取りハーネスの種類（knowledge/reader/profiles.py）。論文はライセンスが分かれば公開（呼び出し側が public を渡す）・分からなければ
    # ai_use=local_only（reader/register.py が入口へ渡す 1 か所）。本は購入した資料の想定で常に機密・既定は手元の LLM だけ（KIND_AI_USE_DEFAULT）
    "paper": "inherit",
    "book": "confidential",
    # 調査と根拠の資料（knowledge/research.py。2026-12-02）。調査＝会話の答えの記録は常に機密（c-conversation と同じ）。
    # 根拠の Web ページは資料集の区分を継ぐ（守る側に結び付かない公開のページだけ、research.py が公開の宣言＝public を渡す）
    "research": "confidential",
    "web_source": "inherit",
    # 保護期間満了の公開資料（docs/PLAN-knowledge-atlas.md §4.3）。区分は常に公開。
    # 許諾・裁定の資料は admit(bibliography_only=True) で書誌だけ持つ（本文の保存の可否は判定シートの事実から決まる）
    "public_domain": "public",
    # 自分の特許の案件・アイデア（2026-12-20 R4）。常に機密・手元の LLM だけ（c-idea-case）。資料の区分は patent_idea（鍵のある会話のローカルだけが検索できる）
    "idea": "confidential",
    "case": "confidential",
}
# 種類ごとの AI 利用の既定（呼び出し元が指定しなかったとき）。無い種類は allowed。
KIND_AI_USE_DEFAULT: dict[str, str] = {"book": "local_only", "idea": "local_only", "case": "local_only"}


@dataclass(frozen=True)
class _AssetAdmission:
    scope: tuple[str, int, bytes]
    stamp: tuple[bytes, str]
    arguments: str
    fingerprint: str
    actor: tuple | None


@dataclass(frozen=True)
class Admission:
    """入口の判定の結果（方針）。write だけがこれを受け取って DB へ書く。後の段は値を読むだけ。"""
    collection: str
    shard: str
    store_fulltext: bool = True
    ai_use: str | None = None          # admit が必ず決める。None は入口を通っていない入れ物（write が断る）
    meta: dict = field(default_factory=dict)
    decision: dict | None = None
    kind: str = "document"
    sensitivity: str | None = None
    policy: dict | None = None
    use: dict | None = None            # 資料の区分の表（行ごとの設定）が決めた使い道（access_gate.use_for。取得の処理の入切）
    asset_witness: _AssetAdmission | None = field(default=None, repr=False, compare=False)

    @property
    def embed_allowed(self) -> bool:
        """埋め込み・図表の説明など AI 処理をしてよいか（本文を保存する文書で、利用が禁止でなく、資料の区分の表で埋め込みが入のとき）。後の段はこれを読む。"""
        return bool(self.store_fulltext and self.ai_use in ("local_only", "allowed") and (self.use is None or self.use["embed"]))

    @property
    def fts_allowed(self) -> bool:
        """全文検索の索引へ入れてよいか（資料の区分の表の「全文検索に入れる」）。"""
        return bool(self.use is None or self.use["fts"])


def protected_for(shard: str, sensitivity: str, ai_use: str) -> bool:
    """守る資料か。規則の本体は資料の関所（knowledge/access_gate.protected_for）。ここは入口が方針を書くための窓口。"""
    from app.knowledge import access_gate

    return access_gate.protected_for(shard, sensitivity, ai_use)


def _gate_protected_for(shard: str, sensitivity: str, ai_use: str) -> bool:
    from app.knowledge import access_gate

    return access_gate.protected_for(shard, sensitivity, ai_use)


def policy_of(doc: dict) -> dict | None:
    """文書（検索の行・文書の辞書）に付いた方針を読む。区分・AI 利用が文書の列と食い違う（列だけ後から変わった）ものは
    古い方針として使わない（None＝従来の推測へ戻る）。"""
    raw = doc.get("policy")
    if raw is None:
        meta = doc.get("meta")
        if isinstance(meta, str):
            try:
                meta = json.loads(meta or "{}")
            except json.JSONDecodeError:
                meta = None
        if isinstance(meta, dict):
            raw = meta.get("policy")
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except json.JSONDecodeError:
            return None
    if not isinstance(raw, dict) or "protected" not in raw:
        return None
    if "sensitivity" in doc and doc["sensitivity"] != raw.get("sensitivity"):
        return None
    if "ai_use" in doc and doc["ai_use"] != raw.get("ai_use"):
        return None
    return raw


def effective_policy(doc: dict) -> dict:
    """後の段（作り直し・要旨・分析・API）が文書の方針を読む唯一の口。**読むだけで判定しない**。
    入口が付けた方針があればそれ、方針の無い古い文書（や列と食い違う方針）は、文書の列の値から今までと同じ結果になる
    方針（legacy=True）に読み替える。読み替えはここ 1 か所だけ（後の段が自分で ai_use を見て分岐しない）。"""
    policy = policy_of(doc)
    if policy is not None:
        return policy
    ai_use = str(doc.get("ai_use") or "allowed")
    level = str(doc.get("sensitivity") or "")
    shard = str(doc.get("shard") or "")
    return {"v": 0, "legacy": True, "kind": "", "shard": shard, "sensitivity": level, "ai_use": ai_use,
            "protected": _gate_protected_for(shard, level, ai_use), "store_fulltext": True, "decided_by": "legacy"}


def evaluate_license(record: LicenseInput) -> sl.Decision:
    """ライセンスの判定（画面の「登録前の試算」も同じ関数。判定はここだけ）。"""
    from app.knowledge import access_gate

    return access_gate.license_decision(record)


def license_from_meta(meta: dict) -> LicenseInput | None:
    """登録済みの規格の meta から、作り直し（PDF の再取り込み）用の入力を復元する。"""
    inp = (meta or {}).get("license_input")
    std = (meta or {}).get("standard") or {}
    if not inp:
        return None
    return sl.LicenseRecord(designation=std.get("designation", ""), instrument=inp.get("instrument", "unknown"),
                            permission_ref=inp.get("permission_ref", ""), reviewer=inp.get("reviewer", ""),
                            reviewed_on=inp.get("reviewed_on", ""), storage=inp.get("storage"), ai_use=inp.get("ai_use"),
                            distribution=inp.get("distribution", ""))


def _decide_sensitivity(ref: store.CollectionRef, kind: str, requested: str | None, allow_public: bool) -> tuple[str, bool]:
    """区分を決める。戻りは (区分, 公開の指定を機密のまま保ったか)。"""
    if requested is not None and requested not in store.SENSITIVITY:
        raise store.KnowledgeError(f"不正な機密区分: {requested}")
    rule = KIND_RULES[kind]
    if rule == "public":
        return "public", False
    if rule == "confidential":
        return "confidential", requested == "public"
    level = requested or ref.sensitivity
    if level == "public" and ref.sensitivity == "confidential" and not allow_public:
        return "confidential", True      # 機密の資料集は下げない（公開にするのは allow_public を明示したときだけ）
    return level, False


def admit(collection: str, license_input: LicenseInput | None = None, *, kind: str = "document",
          sensitivity: str | None = None, ai_use: str | None = None, allow_public: bool = False,
          public: bool = False, bibliography_only: bool = False, patent_idea: bool = False,
          _ref: store.CollectionRef | None = None) -> Admission:
    """書き込んでよいかと、区分・保存・AI 利用の範囲（方針）を決める（同期。スレッドで呼んでもよい）。

    kind: 種類（KIND_RULES）。sensitivity / ai_use: 利用者・呼び出し元の指定（規則で上書きされうる）。
    allow_public: 機密の資料集へ公開の文書を入れてよい（利用者が明示したとき）。
    public: 利用者が「公開済みの資料」と明示した（公開の指定と allow_public を合わせたもの。公開化の唯一の道）。
    bibliography_only: 書誌だけを持つ資料（public_domain の許諾・裁定。本文は保存しない）。規格以外の store_fulltext は
    判定シート（policy_sheet.decide）が事実から決める（規格はライセンスの判定表）。"""
    if kind not in KIND_RULES:
        raise store.KnowledgeError(f"不明な種類: {kind}")
    if ai_use is not None and ai_use not in store.AI_USE:
        raise store.KnowledgeError(f"不正な ai_use: {ai_use}")
    ref = _ref or store.require_collection(collection)
    if ref.name != collection:
        raise store.KnowledgeError("取り込み先の資料集が変わりました")
    meta: dict = {}
    decision: dict | None = None
    store_fulltext = True
    us_public = False
    if ref.shard == STANDARDS_SHARD:
        if license_input is None:
            raise store.KnowledgeError(STANDARDS_ENTRY_MESSAGE)
        decided = evaluate_license(license_input)
        decision = decided.to_dict()
        from app.knowledge import access_gate

        store_fulltext = access_gate.decide_license(decided, "store")      # 本文を保存してよいかも関所の用途 store で決める
        ai_use = decided.ai_use          # 規格の利用は判定の値（呼び出し元の指定は効かない）
        meta = {"license": decision,
                "license_input": {"instrument": license_input.instrument, "permission_ref": license_input.permission_ref,
                                  "reviewer": license_input.reviewer, "reviewed_on": license_input.reviewed_on,
                                  "storage": license_input.storage, "ai_use": license_input.ai_use,
                                  "distribution": license_input.distribution}}
        kind = "standard"
        # 米国政府の公開文書（FAA・DoD 配布区分 A）は著作権の対象でなく AI 利用も可（判定表）。守る資料にしない
        if decided.instrument == "us_gov_public" and decided.ai_use == "allowed" and store_fulltext:
            public = us_public = True
    else:
        from app.knowledge import policy_sheet

        # 規格以外の本文の保存の可否は判定シートの事実（種類・書誌だけか）から決める（新しい種類の行は表へ足す）
        store_fulltext = policy_sheet.decide(policy_sheet.Facts(kind=kind, shard=ref.shard, collection=collection,
                                                                collection_kind=ref.kind, collection_sensitivity=ref.sensitivity,
                                                                bibliography_only=bibliography_only)).store_fulltext
    if public:
        sensitivity, allow_public = "public", True
    level, kept = _decide_sensitivity(ref, kind, sensitivity, allow_public)
    ai_use = ai_use or KIND_AI_USE_DEFAULT.get(kind, "allowed")
    policy = {"v": POLICY_VERSION, "kind": kind, "shard": ref.shard, "sensitivity": level, "ai_use": ai_use,
              "protected": _gate_protected_for(ref.shard, level, ai_use) and not us_public, "store_fulltext": store_fulltext,
              "sensitivity_kept": kept, "decided_by": "intake"}
    if patent_idea or kind in ("idea", "case"):
        policy["patent_idea"] = True      # 自分の案件・アイデアの印。資料の区分（access_gate.classify）が読む。公開は不可（機密のまま）
        if public:
            raise store.KnowledgeError("自分の案件・アイデアの資料は公開にできません")
    # 使い道は資料の区分の表（行ごとの取得の処理）が決める。保存しない設定の行は本文を持たない
    from app.knowledge import access_gate

    use = access_gate.use_for({"shard": ref.shard, "kind": kind, "collection": collection, "sensitivity": level, "ai_use": ai_use,
                               "protected": policy["protected"], "patent_idea": bool(policy.get("patent_idea")),
                               "store_fulltext": store_fulltext, "us_gov_open": us_public, "noncommercial_open": False, "bound": False,
                               "collection_kind": ref.kind, "collection_sensitivity": ref.sensitivity})
    store_fulltext = policy["store_fulltext"] = bool(use["store_fulltext"])
    return Admission(collection=collection, shard=ref.shard, store_fulltext=store_fulltext, ai_use=ai_use,
                     meta={**meta, "policy": policy}, decision=decision, kind=kind, sensitivity=level, policy=policy, use=use)


def create_collection(name: str, *, policy_kind: str = "document", **kwargs) -> store.CollectionRef:
    """資料集を作る。既定の区分は種類（KIND_RULES）で決まる（公開の種類だけ public・それ以外は機密）。
    経路は区分を自分では渡せない（公開の資料集を作る道は、公開の種類を名乗る入口だけ）。"""
    if policy_kind not in KIND_RULES:
        raise store.KnowledgeError(f"不明な種類: {policy_kind}")
    if "sensitivity" in kwargs:
        raise store.KnowledgeError("資料集の区分は種類で決まります（intake.create_collection へ渡せません）")
    sensitivity = "public" if KIND_RULES[policy_kind] == "public" else "confidential"
    return store.create_collection(name, sensitivity=sensitivity, **kwargs)


def write(admission: Admission, chunks: list[store.NewChunk], *, meta: dict | None = None,
          body: str | None = None, stages: dict | None = None, **kwargs) -> dict:
    """判定済みの文書を DB へ書く。保存が許されないなら本文は書かない。区分・AI 利用は方針の値だけを使う。"""
    if not isinstance(admission, Admission) or not admission.policy or admission.ai_use is None:
        raise store.KnowledgeError("入口（intake.admit）の判定がありません")
    if "sensitivity" in kwargs or "ai_use" in kwargs:
        raise store.KnowledgeError("区分・AI 利用は入口（intake.admit）で決めます。write へは渡せません")
    # 入れ物（Admission）は入口の外でも作れてしまうので、書く直前に本当の分野を確かめ直す。分野を偽った入れ物や、
    # 判定の記録の無い規格の入れ物では書かない（2026-11-29 Claude のレビュー）。
    if store.require_collection(admission.collection).shard != admission.shard:
        raise store.KnowledgeError("入口の判定と資料集の分野が合いません")
    if admission.shard == STANDARDS_SHARD and not admission.decision:
        raise store.KnowledgeError(STANDARDS_ENTRY_MESSAGE)
    if not admission.store_fulltext:
        chunks = [c for c in chunks if (c.locator or {}).get("kind") == "metadata"]   # 保存が許されない本文は書かない
        if not chunks:
            raise store.KnowledgeError("保存が許されない文書は題名などの断片だけを渡してください")
    merged = {**(meta or {}), **admission.meta}
    # 段の版の記録（parser・splitter は呼び出し元が stages.describe で渡す。方針の版・埋め込みの版はここで付ける）
    embedded = any(c.vector is not None for c in chunks)
    record = {**(stages or {}), "policy_ver": int(admission.policy.get("v", POLICY_VERSION)),
              "embed_model": str(kwargs.get("model") or "") if embedded else ""}
    out = store.add_document(admission.collection, chunks, ai_use=admission.ai_use, sensitivity=admission.sensitivity,
                             meta=merged or None, body=body if admission.store_fulltext else None, stages=record,
                             fts=admission.fts_allowed, **kwargs)
    try:      # 検索の索引は取り込みの後段で差分を更新する（検索のときに重い処理をしない）
        from app.knowledge import search_index

        ref = store.find_collection(admission.collection)
        search_index.after_write(ref.shard if ref else "general")
    except Exception:  # noqa: BLE001 - 索引の更新の失敗で取り込みを失敗にしない
        pass
    return out


def _asset_admission_fingerprint(admission: Admission) -> str:
    values = dict(vars(admission))
    values.pop("asset_witness")
    return json.dumps(values, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _asset_actor(job, collection: str, collection_kind: str, *, request_user_id: int | None = None) -> tuple | None:
    """Use a Host-owned active Job, not a caller-supplied owner parameter."""
    from app.knowledge.collection_groups import conversation_id_of

    conversation_id = conversation_id_of(collection)
    private_scope = bool(conversation_id or collection_kind == "conversation")
    if job is None and request_user_id is None:
        if private_scope:
            raise store.KnowledgeError("会話の資料集の持ち主を確認できません")
        return None   # Existing trusted in-process/CLI caller, not a public request.
    from app.jobs import service as jobs
    from app.database import SessionLocal
    from app.models import Conversation, User
    from app.security.deps import user_permissions
    from app.auth.policy import totp_required_for

    # The reader adds a trusted progress prefix, not a new execution principal.
    # Never unwrap arbitrary lookalike objects or skip the registered identity.
    from app.knowledge.reader.refresh import _Prefixed
    if type(job) is _Prefixed:
        if not isinstance(job._job, jobs.Job):
            raise store.KnowledgeError("取り込みを実行する利用者を確認できません")
        job = job._job
    if job is not None and not isinstance(job, jobs.Job):
        raise store.KnowledgeError("取り込みを実行する利用者を確認できません")
    kind = job.kind if job is not None else "request"
    management_kinds = ("knowledge.rebuild", "knowledge.reader_refresh", "knowledge.table_refine")
    permission = "settings.manage" if kind in management_kinds else "workflows.edit"
    source_kind = kind == "patents.fetch" and collection == "standards" and collection_kind == "standard"
    if job is not None and ((not source_kind and kind not in (*management_kinds, "knowledge.pdf", "knowledge.standard", "rag.ingest_url"))
            or not job.owner_user_id or jobs.get(job.id) is not job or job.status != "running"
            or job.cancel_requested or job.pause_requested
            or (request_user_id is not None and job.owner_user_id != request_user_id)):
        raise store.KnowledgeError("取り込みを実行する利用者を確認できません")
    with SessionLocal() as db:
        user = db.get(User, job.owner_user_id if job is not None else request_user_id)
        if (user is None or not user.is_active or permission not in user_permissions(user)
                or (totp_required_for(user) and not user.totp_enabled)):
            raise store.KnowledgeError("取り込みを実行する権限がありません")
        scope = None
        if private_scope:
            conv = db.get(Conversation, conversation_id) if conversation_id else None
            if conv is None or conv.owner_user_id != user.id:
                raise store.KnowledgeError("会話の資料集の持ち主を確認できません")
            scope = (conv.id, conv.owner_user_id, conv.created_at)
        return (job.id if job is not None else None, kind, user.id, user.role_id, user.created_at, user.updated_at,
                tuple(sorted(user_permissions(user))), scope)


def _verify_late_asset_actor(actor: tuple | None, collection: str, collection_kind: str) -> None:
    from app.jobs import service as jobs

    job = jobs.get(actor[0]) if actor is not None else None
    if (actor is not None and job is None) or _asset_actor(job, collection, collection_kind) != actor:
        raise store.KnowledgeError("取り込みを実行する利用者の状態が変わりました")


@dataclass(frozen=True)
class ProcessingScope:
    collection: str
    scope: tuple[str, int, bytes]
    stamp: tuple[bytes, str]
    actor: tuple | None


def capture_processing_scope(collection: str, *, job=None, request_user_id=None) -> ProcessingScope:
    """Revalidate the authenticated origin before URL discovery or pre-admission work."""
    from app.knowledge import access_gate

    ref = store.require_collection(collection)
    actor = _asset_actor(job, ref.name, ref.kind, request_user_id=request_user_id)
    with access_gate.asset_policy_scope() as stamp:
        current = stamp()
        access_gate.verify_asset_policy(current, current)
        ref, generation = store.capture_asset_collection(collection)
        if _asset_actor(job, ref.name, ref.kind, request_user_id=request_user_id) != actor:
            raise store.KnowledgeError("取り込みを実行する利用者の状態が変わりました")
        return ProcessingScope(ref.name, (ref.shard, ref.id, generation), current, actor)


def _validate_processing_scope(scope: ProcessingScope, stamp, *, job=None, request_user_id=None) -> store.CollectionRef:
    from app.knowledge import access_gate

    access_gate.verify_asset_policy(scope.stamp, stamp)
    ref = store.require_collection(scope.collection)
    conn = store.connect(ref.shard)
    try:
        ref = store._verify_admitted_collection(conn, ref, scope.scope)
    finally:
        conn.close()
    if _asset_actor(job, ref.name, ref.kind, request_user_id=request_user_id) != scope.actor:
        raise store.KnowledgeError("取り込みを実行する利用者の状態が変わりました")
    return ref


def verify_processing_scope(scope: ProcessingScope, *, job=None, request_user_id=None) -> None:
    from app.knowledge import access_gate

    with access_gate.asset_policy_scope() as stamp:
        _validate_processing_scope(scope, stamp(), job=job, request_user_id=request_user_id)


def verify_asset_stage(admission: Admission, *, job=None) -> None:
    """Check the same admission before starting delayed work; no lock spans an await."""
    from app.knowledge import access_gate

    witness = admission.asset_witness
    if not admission.store_fulltext and witness is None and job is None:
        ref = store.require_collection(admission.collection)
        _asset_actor(job, ref.name, ref.kind)
        return
    if witness is None or witness.fingerprint != _asset_admission_fingerprint(admission):
        raise store.KnowledgeError("取り込み前の許可を確認できません")
    scope = ProcessingScope(admission.collection, witness.scope, witness.stamp, witness.actor)
    with access_gate.asset_policy_scope() as stamp:
        ref = _validate_processing_scope(scope, stamp(), job=job)
        _verify_asset_decision(admission, ref)


def _verify_asset_decision(admission: Admission, ref: store.CollectionRef) -> None:
    from app.knowledge import access_gate

    witness = admission.asset_witness
    args = json.loads(witness.arguments)
    license_input = LicenseInput(**args["license"]) if args["license"] is not None else None
    fresh = admit(admission.collection, license_input, _ref=ref, **args["kwargs"])
    if _asset_admission_fingerprint(fresh) != witness.fingerprint:
        raise store.KnowledgeError("現在の資料の規則では本文を登録できません")
    if admission.store_fulltext:
        doc = {"shard": fresh.shard, "collection": fresh.collection, "collection_kind": ref.kind,
               "collection_sensitivity": ref.sensitivity, "meta": fresh.meta,
               "ai_use": fresh.ai_use, "sensitivity": fresh.sensitivity}
        if not (access_gate.processing_of(doc)["store_fulltext"]
                and access_gate.decide(doc, tier="human", locked=False, purpose="store").visible):
            raise store.KnowledgeError("現在の資料の規則では本文を登録できません")


def admit_for_assets(collection: str, license_input: LicenseInput | None = None, *, job=None, **kwargs) -> Admission:
    """Pin the decision before delayed PDF/EPUB extraction; never upgrade a declined body."""
    from app.knowledge import access_gate

    preliminary = store.require_collection(collection)
    actor = _asset_actor(job, preliminary.name, preliminary.kind)
    preview = admit(collection, license_input, **kwargs)
    if not preview.store_fulltext and job is None:
        return preview   # Metadata-only keeps its existing no-asset flow.
    arguments = json.dumps({"kwargs": kwargs, "license": asdict(license_input) if license_input else None},
                           ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    with access_gate.asset_policy_scope() as current_stamp:
        stamp = current_stamp()
        access_gate.verify_asset_policy(stamp, stamp)
        ref, generation = store.capture_asset_collection(collection)
        current = admit(collection, license_input, _ref=ref, **kwargs)
        if _asset_admission_fingerprint(current) != _asset_admission_fingerprint(preview):
            raise store.KnowledgeError("取り込み前の資料の規則が変わったため、登録しません")
        if _asset_actor(job, ref.name, ref.kind) != actor:
            raise store.KnowledgeError("取り込みを実行する利用者の状態が変わりました")
        if not current.store_fulltext and job is None:
            return current
        witness = _AssetAdmission((ref.shard, ref.id, generation), stamp, arguments,
                                  _asset_admission_fingerprint(current), actor)
        return replace(current, asset_witness=witness)


def write_for_assets(admission: Admission, chunks: list[store.NewChunk], *, job=None, **kwargs) -> tuple[dict, store.AssetIncarnation | None]:
    """Body, chunks, vectors and FTS are guarded before the first persistent write."""
    from app.knowledge import access_gate

    if not admission.store_fulltext:
        if job is not None:
            verify_asset_stage(admission, job=job)
        else:
            ref = store.require_collection(admission.collection)
            _asset_actor(job, ref.name, ref.kind)
        return write(admission, chunks, **kwargs), None
    witness = admission.asset_witness
    if witness is None or witness.fingerprint != _asset_admission_fingerprint(admission):
        raise store.KnowledgeError("取り込み前の許可を確認できません")
    with access_gate.asset_policy_scope() as current_stamp:
        def validate(ref: store.CollectionRef) -> None:
            access_gate.verify_asset_policy(witness.stamp, current_stamp())
            if _asset_actor(job, ref.name, ref.kind) != witness.actor:
                raise store.KnowledgeError("取り込みを実行する利用者の状態が変わりました")
            _verify_asset_decision(admission, ref)
        validate(store.require_collection(admission.collection))
        if any(c.vector is not None for c in chunks) and not admission.embed_allowed:
            raise store.KnowledgeError("現在の資料の規則では埋め込みを登録できません")
        result = write(admission, chunks, _asset_receipt=True, _asset_rule_stamp=witness.stamp,
                       _asset_collection_scope=witness.scope, _asset_validate=validate, _asset_actor_witness=witness.actor, **kwargs)
    return result, result.pop("_asset_incarnation", None)


def intake(collection: str, chunks: list[store.NewChunk], *, license_input: LicenseInput | None = None,
           kind: str = "document", sensitivity: str | None = None, ai_use: str | None = None,
           allow_public: bool = False, patent_idea: bool = False, **kwargs) -> dict:
    """判定して書く（分割・埋め込みの前後に判定の値が要らない経路の入口）。"""
    return write(admit(collection, license_input, kind=kind, sensitivity=sensitivity, ai_use=ai_use,
                       allow_public=allow_public, patent_idea=patent_idea), chunks, **kwargs)


async def aintake(collection: str, chunks: list[store.NewChunk], **kwargs) -> dict:
    return await asyncio.to_thread(lambda: intake(collection, chunks, **kwargs))
