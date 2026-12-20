"""守る資料の関所（knowledge の外へ出す判定は、ここ 1 か所）。

利用者の決まり（2026-12-20）:
 R1 ローカルの LLM（この PC と home_lan の推論の機械）は資料を無制限に引ける（ai_use=prohibited も）。
 R2 外部のモデル（cloud:・RunPod などの VPS・手元と確認できない機械・クラウドの CLI の担い手）は守る資料を引けない。
 R3 鍵の会話は外部のモデルに切り替えられない（chat_persist が 409 で断る・選択肢に出さない）。
 R4 自分の特許の案件とアイデアだけは、会話に鍵があるときだけ検索できる。
 R5 判定はここ 1 か所。規則は表（access_rules.json）で持つ。検索語は検査しない（守るのは出ていく中身）。

- ``classify(doc)``: 資料の区分 public / protected / patent_idea（表は policy_sheet.ACCESS_CLASS）。
- ``decide(doc, tier=, locked=, purpose=, bound=)`` → ``Decision``。呼び手の区分は security/caller_tier。
- ``filter_hits(hits, ...)``: 検索結果を決定で絞る。外した理由・鍵が要る件・鍵を付けるべきかを返す。
- 規則の表: 既定 knowledge/access_rules.json、管理者の上書き data/knowledge/access_rules.json（あれば優先）。
  起動時に検査し（``check_on_startup``）、知らない値・欠けた列は既定へ戻して警告。変えたら監査に残す（``save_override``）。
documents.allowed_for・context の exclude_protected・protection.is_protected_doc・is_secret_doc は、この関所を読む窓口。
"""
from __future__ import annotations

import contextvars
import copy
import json
import logging
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Iterator, Mapping, NamedTuple

from app.knowledge import intake, policy_sheet, store
from app.security import caller_tier

logger = logging.getLogger("control_deck.knowledge.access_gate")

CLASSES = policy_sheet.ACCESS_CLASSES
TIERS = caller_tier.TIERS
ACTIONS = ("allow", "allow_and_lock", "require_lock", "deny")
PURPOSES = ("llm_context", "vector_index", "noesis_query", "export")
LOCAL_ONLY_AI_USE = intake.LOCAL_ONLY_AI_USE
NEED_LOCK_NOTICE = "自分の案件・アイデアの資料があります。会話に鍵をかけると検索できます"
EXTERNAL_NOTICE = "守る資料は外部のモデルには出しません"

PROTECTED_SHARDS = intake.PROTECTED_SHARDS

# 要求が名乗る資料の区分の語（data_class ヘッダ。RunPod・ゲートウェイの入口が読む）。語から区分（public / protected）を決める 1 か所。
# 名乗りは自己申告なので、公開と読める語だけを public とし、ほか（分からない・空）は守る側として扱う。
PROTECTED_CLASS_NAMES = frozenset({"confidential", "local_only", "prohibited", "protected", "secret", "standard", "standards",
                                   "patent", "patents", "unpublished", "patent_idea"})
PUBLIC_CLASS_NAMES = frozenset({"public", "open", "dev"})


def class_of_name(name: str) -> str:
    """要求が名乗る区分の語 → public / protected / unknown。"""
    cls = str(name or "").strip().lower()
    if cls in PROTECTED_CLASS_NAMES:
        return "protected"
    return "public" if cls in PUBLIC_CLASS_NAMES else "unknown"


# ---- 鍵（会話の confidential_at）の読み方。明示の指定（locked_scope）があればそれ、無ければ会話の秘密のスコープ ----
_locked: contextvars.ContextVar[bool | None] = contextvars.ContextVar("access_gate_locked", default=None)
_lock_after: contextvars.ContextVar[list | None] = contextvars.ContextVar("access_gate_lock_after", default=None)


def current_locked() -> bool:
    explicit = _locked.get()
    if explicit is not None:
        return explicit
    from app.security import offline

    return offline.in_confidential_scope()


@contextmanager
def locked_scope(locked: bool | None) -> Iterator[None]:
    """この中の判定は locked（None なら会話の秘密のスコープに従う）で行う。会話に結び付かない呼び手（特許の画面など）が明示する。"""
    token = _locked.set(locked)
    try:
        yield
    finally:
        _locked.reset(token)


@contextmanager
def collect_lock_requests() -> Iterator[list]:
    """この中で「読んだら鍵を付ける」（allow_and_lock）になった資料の参照を集める（会話を持つ呼び手が鍵を付けるため）。"""
    bucket: list = []
    token = _lock_after.set(bucket)
    try:
        yield bucket
    finally:
        _lock_after.reset(token)


# ---- 規則の表 ----
_RULES_FILE = Path(__file__).with_name("access_rules.json")
_state: dict = {"rules": None, "override": None, "problems": []}


def default_rules() -> dict:
    return copy.deepcopy(json.loads(_RULES_FILE.read_text(encoding="utf-8")))


def override_path() -> Path:
    from app.config import data_dir

    return data_dir() / "knowledge" / "access_rules.json"


def validate(raw: Mapping | None) -> tuple[dict, list[str]]:
    """表の検査。知らない値・欠けた列は既定へ戻す。戻りは (使える表, 問題の一覧)。"""
    base = default_rules()
    problems: list[str] = []
    if not isinstance(raw, Mapping):
        return base, ["表が辞書ではありません"] if raw is not None else []

    def clean_matrix(matrix, default, where: str) -> dict:
        out = copy.deepcopy(default)
        if not isinstance(matrix, Mapping):
            problems.append(f"{where}: 辞書ではありません")
            return out
        for cls, row in matrix.items():
            if cls not in CLASSES:
                problems.append(f"{where}: 知らない区分 {cls}")
                continue
            if not isinstance(row, Mapping):
                problems.append(f"{where}.{cls}: 辞書ではありません")
                continue
            for tier, action in row.items():
                if tier not in TIERS:
                    problems.append(f"{where}.{cls}: 知らない呼び手 {tier}")
                elif action not in ACTIONS:
                    problems.append(f"{where}.{cls}.{tier}: 知らない値 {action!r}（{list(ACTIONS)}）")
                else:
                    out[cls][tier] = action
        for cls in CLASSES:
            if cls not in matrix:
                problems.append(f"{where}: 区分 {cls} が欠けています（既定を使います）")
        return out

    rules = clean_matrix(raw.get("rules"), base["rules"], "rules")
    purposes = copy.deepcopy(base["purposes"])
    given = raw.get("purposes")
    if isinstance(given, Mapping):
        for name, value in given.items():
            if name not in PURPOSES:
                problems.append(f"purposes: 知らない用途 {name}")
            elif value == "inherit":
                purposes[name] = "inherit"
            else:
                default = purposes[name] if isinstance(purposes[name], Mapping) else rules
                purposes[name] = clean_matrix(value, default, f"purposes.{name}")
    elif given is not None:
        problems.append("purposes: 辞書ではありません")
    return {"version": int(raw.get("version") or 1), "rules": rules, "purposes": purposes}, problems


def rules() -> dict:
    """今の表（上書きがあれば優先）。検査済み。"""
    if _state["rules"] is None:
        _load()
    return _state["rules"]


def _load() -> None:
    raw = None
    path = override_path()
    problems: list[str] = []
    if path.exists():
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            problems.append(f"上書きの表を読めません: {type(exc).__name__}")
    table, found = validate(raw) if raw is not None else (default_rules(), [])
    _state.update(rules=table, override=raw is not None, problems=problems + found)


def reload() -> dict:
    _state["rules"] = None
    return rules()


def problems() -> list[str]:
    rules()
    return list(_state["problems"])


def check_on_startup() -> list[str]:
    """起動時の検査。問題は警告に出し、既定へ戻した表で動く。"""
    reload()
    for line in _state["problems"]:
        logger.warning("守る資料の規則の表: %s", line)
    return list(_state["problems"])


def set_rules_for_test(table: dict | None) -> None:
    """試験用: 表を差し替える（None で戻す）。"""
    if table is None:
        _state["rules"] = None
        return
    clean, _ = validate(table)
    _state.update(rules=clean, override=True, problems=[])


def save_override(table: dict, *, db=None, user=None) -> list[str]:
    """管理者の上書きを保存する。検査し、変えたことを監査に残す（中身ではなく変わった項目だけ）。"""
    clean, found = validate(table)
    before = rules()
    path = override_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(clean, ensure_ascii=False, indent=2), encoding="utf-8")
    reload()
    changed = [f"{cls}.{tier}: {before['rules'][cls][tier]}->{clean['rules'][cls][tier]}"
               for cls in CLASSES for tier in TIERS if before["rules"][cls][tier] != clean["rules"][cls][tier]]
    logger.warning("守る資料の規則の表を変えました: %s", changed or "（用途の上書きのみ）")
    if db is not None:
        from app.audit import service as audit

        audit.record(db, "knowledge.access_rules.change", user=user, resource_type="knowledge", resource_id="access_rules",
                     metadata={"changed": changed, "problems": found})
    return found


def action_for(cls: str, tier: str, purpose: str = "llm_context") -> str:
    table = rules()
    matrix = table["rules"]
    over = table["purposes"].get(purpose, "inherit")
    if isinstance(over, Mapping):
        matrix = over
    return str((matrix.get(cls) or {}).get(tier) or "deny")


# ---- 資料の区分 ----
def shard_of(doc: Mapping) -> str:
    """文書（または断片）の分野。参照（`shard:id`）の接頭辞を先に見る（DB を引かない）。無ければコレクション名から。"""
    shard = str(doc.get("shard") or "")
    if not shard:
        for key in ("ref", "doc_ref", "chunk_ref"):
            head, sep, _ = str(doc.get(key) or "").partition(":")
            if sep and head in store.SHARDS:
                shard = head
                break
    if not shard and doc.get("collection"):
        shard = collection_shard(str(doc["collection"]))
    return shard


def collection_shard(name: str) -> str:
    try:
        ref = store.find_collection(name)
    except store.KnowledgeError:
        return ""
    return ref.shard if ref is not None else ""


def facts_of(doc: Mapping) -> tuple[bool, bool]:
    """(守る資料か, 自分の案件・アイデアか)。入口（intake）が書いた方針（meta.policy）を読み、方針の無い古い文書・列と食い違う文書は
    分野・区分から推測する（安全側）。列が外へ出すなと言っている物・規格の分野は、方針が何と言っていても守る（二重の守り）。"""
    ai_use = str(doc.get("ai_use") or "allowed")
    shard = shard_of(doc)
    policy = intake.policy_of(dict(doc))
    idea = bool(policy is not None and (policy.get("kind") in policy_sheet.IDEA_KINDS or policy.get("patent_idea")))
    if ai_use in LOCAL_ONLY_AI_USE or ai_use not in ("allowed",) or shard == "standards":
        return True, idea
    if policy is not None:
        return bool(policy["protected"]) or idea, idea
    return intake.protected_for(shard, str(doc.get("sensitivity") or ""), ai_use), False


def collection_doc(name: str) -> dict:
    """資料集の単位の判定に使う、文書の形の事実（分野・区分・種類の既定の ai_use）。"""
    try:
        ref = store.find_collection(str(name))
    except store.KnowledgeError:
        ref = None
    if ref is None:
        return {"collection": name, "ai_use": "allowed", "sensitivity": "public"}
    return {"collection": name, "shard": ref.shard, "sensitivity": ref.sensitivity,
            "ai_use": intake.KIND_AI_USE_DEFAULT.get(ref.kind, "allowed")}


def classify(doc: Mapping) -> str:
    """資料の区分: public / protected / patent_idea / license_prohibited（ライセンスで AI 利用が禁じられた資料。ai_use=prohibited は
    standards_license.evaluate が入口で決めた結果）。"""
    protected, idea = facts_of(doc)
    return policy_sheet.access_class(protected=protected, patent_idea=idea, prohibited=str(doc.get("ai_use") or "") == "prohibited")


# ---- 判定 ----
@dataclass(frozen=True)
class Decision:
    visible: bool
    lock_after: bool          # 出してよいが、読んだ会話に鍵を付ける
    need_lock: bool           # 鍵があれば出せる（今は出さない）
    reason: str
    rule: str                 # 「区分/呼び手」＋用途。監査・画面の説明用
    cls: str = "public"


def _bound_ok(doc: Mapping, bound: Iterable[str]) -> bool:
    return str(doc.get("sensitivity") or "") == "public" or doc.get("collection") in set(bound)


def decide(doc: Mapping, *, tier: str, locked: bool | None = None, purpose: str = "llm_context",
           bound: Iterable[str] = ()) -> Decision:
    """この資料を、この呼び手（tier）へ、この用途で出してよいか。tier は human / local / external。"""
    if tier not in TIERS:
        tier = caller_tier.EXTERNAL
    if purpose not in PURPOSES:
        raise ValueError(f"purpose は {list(PURPOSES)}")
    locked = current_locked() if locked is None else bool(locked)
    cls = classify(doc)
    action = action_for(cls, tier, purpose)
    rule = f"{cls}/{tier}/{purpose}"
    if action == "deny":
        return Decision(False, False, False, EXTERNAL_NOTICE if tier == caller_tier.EXTERNAL else "この用途では出せません", rule, cls)
    if action == "require_lock" and not locked:
        return Decision(False, False, True, NEED_LOCK_NOTICE, rule, cls)
    if tier == caller_tier.EXTERNAL and purpose == "llm_context" and cls == "public" and not _bound_ok(doc, bound):
        # 機密だが守る資料でない（ai_use=allowed）文書は、外部へは会話に結び付けた資料集のものだけ
        return Decision(False, False, False, "会話に結び付いていない機密の資料は外部には出しません", rule, cls)
    after = action == "allow_and_lock" and tier == caller_tier.LOCAL and not locked
    return Decision(True, after, False, "", rule, cls)


def allowed(doc: Mapping, consumer: str, bound: Iterable[str] = (), *, purpose: str = "llm_context") -> bool:
    """旧 consumer（human / local / cloud）での窓口（documents.allowed_for が呼ぶ）。鍵は contextvar から。"""
    d = decide(doc, tier=caller_tier.tier_of_consumer(consumer), purpose=purpose, bound=bound)
    if d.visible and d.lock_after:
        bucket = _lock_after.get()
        if bucket is not None:
            bucket.append(str(doc.get("ref") or doc.get("doc_ref") or ""))
    return d.visible


class Filtered(NamedTuple):
    hits: list
    notices: list
    need_lock: bool


def filter_hits(hits: Iterable[Mapping], *, tier: str, locked: bool | None = None, purpose: str = "llm_context",
                bound: Iterable[str] = (), doc_of=None) -> Filtered:
    """検索結果を関所で絞る。戻りは (残った結果, 利用者へ出す説明, 鍵があれば出せる件があったか)。
    doc_of(hit) は、判定に要る事実（ai_use・sensitivity・policy・collection）を持つ辞書を返す（既定は hit そのもの）。
    読んだら鍵を付ける資料が残った場合は collect_lock_requests の中なら参照が集まる。"""
    kept: list = []
    notices: list[str] = []
    need = False
    bound = list(bound)
    for hit in hits:
        doc = doc_of(hit) if doc_of else hit
        d = decide(doc, tier=tier, locked=locked, purpose=purpose, bound=bound)
        if d.visible:
            kept.append(hit)
            if d.lock_after:
                bucket = _lock_after.get()
                if bucket is not None:
                    bucket.append(str(doc.get("ref") or ""))
        elif d.need_lock:
            need = True
    if need:
        notices.append(NEED_LOCK_NOTICE)
    return Filtered(kept, notices, need)


def lock_needed(docs: Iterable[Mapping]) -> bool:
    """読んだ（または返す）資料に、鍵を付けるべきもの（守る資料・案件・アイデア）があるか。"""
    return any(classify(d) != "public" for d in docs)
