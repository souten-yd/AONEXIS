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
PURPOSES = ("llm_context", "vector_index", "noesis_query", "export", "store", "fts")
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
    return protected_for(shard, str(doc.get("sensitivity") or ""), ai_use), False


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


# ======================================================================================================
# 守る資料の判定の本体（旧 knowledge/protection.py から移した。protection.py は同じ名前を再公開する窓口）
# ======================================================================================================
REFUSAL = "規格・自分のアイデアのコレクションはローカル LLM だけで使えます"
EXPORT_REFUSAL = ("規格・自分のアイデア（特許の分野の非公開の文書）を含むコレクションは、外へ出す書き出しができません"
                  "（ローカルのバックアップを使ってください）")
AUTO_LOCK_NOTICE = "保護された資料を使ったため、この会話は以後ローカル LLM 専用です"


class ProtectedLocalOnly(Exception):
    """守るデータを、ローカルでない接続先へ渡そうとした。実行前に断る。"""


def protected_for(shard: str, sensitivity: str, ai_use: str) -> bool:
    """守る資料か（外へ出さない・ローカル LLM だけ）。方針を作るとき（intake.admit）・方針の無い古い文書・資料集の単位の判定が同じ規則を使う。"""
    if ai_use in LOCAL_ONLY_AI_USE:
        return True
    if shard == "standards":
        return True
    return shard == "patents" and sensitivity != "public"


def is_protected_doc(doc: Mapping) -> bool:
    """この文書を、ローカル LLM 以外へ渡してはならないか（区分が public 以外）。"""
    return classify(doc) != "public"


def is_noesis_vault_shard(shard_id: str) -> bool:
    """Noesis（QNAP）の分野の名前が守る資料（金庫）か。Noesis の決まり（`_vault` で終わる・standards は常に金庫）と ControlDeck の
    守る分野名（PROTECTED_SHARDS）。PC の写し（knowledge/noesis_replica）が、Noesis の申告が無くても金庫として扱うために使う（fail-closed）。"""
    name = str(shard_id or "")
    return name.endswith("_vault") or name == "standards" or name in PROTECTED_SHARDS


# 家の中の道（Noesis）を止める理由になる「秘密」の種類。守る対象はアイデア・案件と規格だけ（2026-11-29 の定義）。
SECRET_KINDS = ("idea", "case")


def is_secret_doc(doc: dict) -> bool:
    """家の中の道（Noesis への問い）を止める理由になる文書か。is_protected_doc より狭い。
    - 守る: 規格の分野（米国政府の公開規格を除く）・特許の分野の非公開（案件・アイデア）・種類が idea / case の文書。
    - 止める理由にしない: 購入した本などの local_only。これは中身をクラウドの LLM へ出さない印で、問いの言葉を家の Noesis へ送ることは止めない。
      本の中身を外へ出さない守り（is_protected_doc）は変えない。
    根拠: 2026-12-12 利用者「無駄に止めなくて良い。必要な防御のみ徹底して」。購入した本が結果にあるだけで、技術の問いの横断検索が Noesis を問わなくなっていた。"""
    shard = shard_of(doc)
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
    return collection_shard(str(name)) in ("standards", "patents")


def is_public_us_gov_standard(doc: dict) -> bool:
    """規格の分野の文書のうち、**米国政府の公開文書**（FAA の AC・Order、DoD 配布区分 A。著作権の対象でなく AI 利用も可と判定されたもの）を、Noesis の公開の分野へ送ってよいか。
    is_protected_doc は規格の分野を常に守る側に保つ（これは変えない）。この関数は送る道（noesis_migrate の standards）だけが呼ぶ **唯一の例外**で、全部が揃うときだけ真:
    規格の分野・区分 public・ai_use allowed・方針の protected が偽（方針あり）・入口の判定の道具が us_gov_public・判定の結果が AI 利用可で保存可・DoD は配布区分 A。足りない・壊れているものは偽（守る側）。"""
    if shard_of(doc) != "standards" or str(doc.get("sensitivity") or "") != "public" or str(doc.get("ai_use") or "") != "allowed":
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
    return protected_for(ref.shard, ref.sensitivity, intake.KIND_AI_USE_DEFAULT.get(ref.kind, "allowed"))


def protected_collections(names) -> list[str]:
    return [n for n in dict.fromkeys(names or []) if is_protected_collection(n)]


def sources_protected(sources) -> bool:
    """知識の道具が返した出典（context.build の sources）のうち、守るデータが 1 つでもあるか。"""
    return any(bool(s.get("protected")) or is_protected_collection(str(s.get("collection") or ""))
               for s in sources or [] if isinstance(s, dict))


def collection_has_protected_docs(ref: store.CollectionRef) -> bool:
    """書き出しを断る判定。standards の分野、または patents の分野に公開でない文書があれば True。
    （ai_use だけが local_only の一般の文書は、利用者が自分で決めた区分なので書き出しは今までどおり）"""
    if protected_for(ref.shard, "public", "allowed"):
        return True      # 区分に関係なく守る分野（規格）
    if not protected_for(ref.shard, "confidential", "allowed"):
        return False     # 区分で決まる分野（特許）以外は、ai_use だけの文書を書き出しから除く対象にしない
    conn = store.connect(ref.shard)
    try:
        return conn.execute("SELECT 1 FROM documents WHERE collection_id=? AND sensitivity!='public' LIMIT 1",
                            (ref.id,)).fetchone() is not None
    finally:
        conn.close()


def is_local_endpoint(base_url: str, model: str) -> bool:
    """接続先がローカル（この PC・home_lan の手元のノード）か。判定は security/caller_tier の 1 か所。解決できない・分からないものは False（守る側）。"""
    from app.security import caller_tier

    return caller_tier.is_local_target(base_url, model)


def require_local_endpoint(base_url: str, model: str) -> None:
    """守るデータを渡す接続先がローカルでなければ ProtectedLocalOnly。"""
    if not is_local_endpoint(base_url, model):
        raise ProtectedLocalOnly(REFUSAL)


def require_local_for(collections, base_url: str, model: str) -> None:
    """collections のどれかが守るコレクションなら、接続先がローカルでなければ実行前に断る（ProtectedLocalOnly）。
    守るコレクションが無ければ何もしない（今までどおり）。"""
    if protected_collections(collections):
        require_local_endpoint(base_url, model)


def refuse_external_model(base_url: str, model: str) -> str:
    """鍵の会話で選ばれたモデルが外部なら断りの理由（空なら通す）。外部の区分は caller_tier（cloud:・外部 URL・手元と確認できない機械）。
    自分のゲートウェイの auto と、解決できない名前は断らない（ローカルの中だけで選ぶ）。"""
    from fastapi import HTTPException

    from app.models_mgmt import gateway
    from app.models_mgmt.runtime_provider import resolve_target

    reason = "守る資料を含む会話なので、外部のモデルは使えません。この PC か手元の機械（home_lan）のモデルを選んでください"
    if str(model or "").startswith("cloud:"):
        return reason
    try:
        resolved = resolve_target(base_url, model)
    except HTTPException:
        return ""
    if caller_tier.tier_of_target(base_url, model) == caller_tier.EXTERNAL:
        if not gateway.is_gateway_url(resolved[0]) or model not in ("", gateway.AUTO_MODEL):
            return reason
    return ""


def attachments_refused(protected_names: list[str], local_only: bool) -> bool:
    """Nexarch の依頼に添える資料に守る資料があるとき、閉じたチーム（local_only）でなければ断るか。呼び手＝担い手の区分は external
    （クラウドの CLI の担い手）で、閉じたチームは担い手がすべてローカルのときだけ。"""
    return bool(protected_names) and not local_only


# ---- 規格のライセンスの判定（standards_license）は、この関所の中でだけ使う部品 ----
def license_decision(record):
    """入手経路・許諾の記録 → 保存・AI 利用の判定（standards_license.evaluate。365 日の再確認の期限を含む）。判定の窓口はここだけ。"""
    from app.knowledge import standards_license as sl

    return sl.evaluate(record)


def license_instruments() -> dict:
    from app.knowledge import standards_license as sl

    return sl.INSTRUMENTS


_LICENSE_OPERATION = {"store": "fulltext_store", "fts": "fulltext_search", "vector_index": "embed", "llm_context": "local_llm"}


def decide_license(decision, purpose: str, tier: str = "local") -> bool:
    """ライセンスの判定（license_decision の結果）が、この用途を許すか。store=本文の保存・fts=全文検索への登録・
    vector_index=埋め込み・llm_context=LLM への受け渡し（external は cloud_llm）。取り込み・検索・LLM の「してよいか」の根拠。"""
    from app.knowledge import standards_license as sl

    op = "cloud_llm" if (purpose == "llm_context" and tier == "external") else _LICENSE_OPERATION.get(purpose)
    return bool(op) and sl.allowed(decision, op)
