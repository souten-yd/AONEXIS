"""守る資料の関所（knowledge の外へ出す判定は、ここ 1 か所）。

利用者の決まり（2026-12-20）:
 R1 ローカルの LLM（この PC と home_lan の推論の機械）は資料を無制限に引ける（ai_use=prohibited も）。
 R2 外部のモデル（cloud:・RunPod などの VPS・手元と確認できない機械・クラウドの CLI の担い手）は守る資料を引けない。
 R3 鍵の会話は外部のモデルに切り替えられない（chat_persist が 409 で断る・選択肢に出さない）。
 R4 自分の特許の案件とアイデアだけは、会話に鍵があるときだけ検索できる。
 R5 判定はここ 1 か所。規則は表（access_rules.json）で持つ。検索語は検査しない（守るのは出ていく中身）。

- ``classify(doc)``: 資料の区分 public / protected / patent_idea / license_prohibited。表 access_rules.json の categories（カテゴリの表）を上から当てて
  最初に当たった行の区分（管理者が設定で変えられる。2026-12-20）。コードに区分の決め打ちは置かない。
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
    categories = default_categories()
    if "categories" in raw:
        given_rows, found_rows = validate_categories(raw.get("categories"))
        problems += found_rows
        if not found_rows:
            categories = given_rows      # 1 つでも問題があれば表ごと既定へ戻す（行だけ落とすと、後ろの行が公開に倒す抜けになるため）
    return {"version": int(raw.get("version") or 1), "rules": rules, "categories": categories, "purposes": purposes}, problems


# ---- カテゴリの表（資料 → 区分）。行は上から当て、最初に当たった行が勝つ。最後は条件なしの行 ----
CATEGORY_FACTS = ("shard", "kind", "collection", "sensitivity", "ai_use", "protected", "patent_idea")
_FACT_VALUES = {"shard": store.SHARDS, "kind": policy_sheet.KINDS, "sensitivity": policy_sheet.SENSITIVITY, "ai_use": policy_sheet.AI_USE}
_BOOL_FACTS = ("protected", "patent_idea")
MAX_CATEGORY_ROWS = 60
_ID_CHARS = frozenset("abcdefghijklmnopqrstuvwxyz0123456789-_")


def default_categories() -> list[dict]:
    return copy.deepcopy(json.loads(_RULES_FILE.read_text(encoding="utf-8")).get("categories") or [])


def _clean_when(when, where: str, problems: list[str]) -> dict:
    out: dict = {}
    if not isinstance(when, Mapping):
        problems.append(f"{where}: when が辞書ではありません")
        return out
    for fact, want in when.items():
        negate = isinstance(want, Mapping) and set(want) == {"not"}
        inner = want["not"] if negate else want
        values = list(inner) if isinstance(inner, (list, tuple)) else [inner]
        if fact not in CATEGORY_FACTS:
            problems.append(f"{where}: 知らない事実 {fact}（{list(CATEGORY_FACTS)}）")
        elif not values or any(isinstance(v, (Mapping, list, tuple)) for v in values):
            problems.append(f"{where}.{fact}: 値が空か入れ子です")
        elif fact in _BOOL_FACTS and any(not isinstance(v, bool) for v in values):
            problems.append(f"{where}.{fact}: true / false で書きます")
        elif fact == "collection" and any(not isinstance(v, str) or not v.strip() for v in values):
            problems.append(f"{where}.{fact}: 資料集の名前（文字）で書きます")
        elif fact in _FACT_VALUES and any(v not in _FACT_VALUES[fact] for v in values):
            problems.append(f"{where}.{fact}: 知らない値 {[v for v in values if v not in _FACT_VALUES[fact]]}（{list(_FACT_VALUES[fact])}）")
        else:
            out[fact] = {"not": inner} if negate else inner
    return out


def validate_categories(raw) -> tuple[list[dict], list[str]]:
    """カテゴリの表の検査。戻りは (正規化した行, 問題)。問題が 1 つでもあれば行は使わない（呼び手が既定へ戻す・API は 422）。"""
    problems: list[str] = []
    if not isinstance(raw, list) or not raw:
        return [], ["categories: 1 行以上の配列にしてください"]
    if len(raw) > MAX_CATEGORY_ROWS:
        return [], [f"categories: 行が多すぎます（{MAX_CATEGORY_ROWS} まで）"]
    rows: list[dict] = []
    seen: set[str] = set()
    for i, row in enumerate(raw):
        where = f"categories[{i}]"
        if not isinstance(row, Mapping):
            problems.append(f"{where}: 辞書ではありません")
            continue
        rid = str(row.get("id") or "")
        if not rid or set(rid) - _ID_CHARS or len(rid) > 60:
            problems.append(f"{where}: id は英小文字・数字・- _ の 60 字まで")
        elif rid in seen:
            problems.append(f"{where}: id {rid} が重なっています")
        seen.add(rid)
        cls = row.get("class")
        if cls not in CLASSES:
            problems.append(f"{where}: 知らない区分 {cls!r}（{list(CLASSES)}）")
        text = {k: str(row.get(k) or "")[:600] for k in ("label", "why", "basis")}
        rows.append({"id": rid, "label": text["label"] or rid, "when": _clean_when(row.get("when", {}), where, problems),
                     "class": cls, "why": text["why"], "basis": text["basis"]})
    if rows and not problems and rows[-1]["when"]:
        problems.append("categories: 最後の行は条件なし（when が空）にしてください。どれにも当たらない資料を受ける行です")
    return rows, problems


def row_matches(when: Mapping, facts: Mapping) -> bool:
    for fact, want in when.items():
        negate = isinstance(want, Mapping)
        inner = want["not"] if negate else want
        hit = facts.get(fact) in inner if isinstance(inner, (list, tuple)) else facts.get(fact) == inner
        if hit == negate:
            return False
    return True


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
    changed += category_changes(before["categories"], clean["categories"])
    logger.warning("守る資料の規則の表を変えました: %s", changed or "（用途の上書きのみ）")
    if db is not None:
        from app.audit import service as audit

        audit.record(db, "knowledge.access_rules.change", user=user, resource_type="knowledge", resource_id="access_rules",
                     metadata={"changed": changed, "problems": found})
    return found


def action_for(cls: str, tier: str, purpose: str = "llm_context", table: Mapping | None = None) -> str:
    table = table or rules()
    matrix = table["rules"]
    over = table["purposes"].get(purpose, "inherit")
    if isinstance(over, Mapping):
        matrix = over
    return str((matrix.get(cls) or {}).get(tier) or "deny")


# ---- 管理者が表を読む・変える（設定の画面・API が呼ぶ。判定は上の classify / decide と同じ表だけを使う） ----
class AccessRulesError(ValueError):
    """保存しようとした表が検査に通らない（API は 422）。"""

    def __init__(self, problems: list[str]):
        super().__init__("; ".join(problems))
        self.problems = problems


class NeedConfirmation(Exception):
    """AI 利用不可（license_prohibited）を下げる変更。理由を見せて利用者が確かめるまで保存しない（API は 409）。"""

    def __init__(self, reasons: list[str]):
        super().__init__("; ".join(reasons))
        self.reasons = reasons


_PROBE_PROHIBITED = {"ai_use": "prohibited", "sensitivity": "confidential"}


def license_downgrades(before: Mapping, after: Mapping) -> list[str]:
    """表の変更が「AI 利用不可」を緩めるなら、その理由（空なら緩めない）。ライセンスで禁じられた資料（ai_use=prohibited）が別の区分に
    当たるようになる／license_prohibited の「ローカル・外部に出さない」が外れる、のどちらか。"""
    out: list[str] = []
    row = match_category(category_facts(_PROBE_PROHIBITED), after["categories"])
    now = str(row["class"]) if row else "protected"
    if now != "license_prohibited":
        out.append(f"ライセンスで AI 利用が禁じられた資料が「{policy_sheet.ACCESS_CLASS_LABELS.get(now, now)}」に当たるようになります")
    for purpose in ("llm_context", "vector_index"):
        for tier in (caller_tier.LOCAL, caller_tier.EXTERNAL):
            if action_for("license_prohibited", tier, purpose, before) == "deny" and action_for("license_prohibited", tier, purpose, after) != "deny":
                out.append(f"AI 利用不可の資料を {tier} へ出せるようになります（{purpose}）")
    return out


def save_table(body: Mapping, *, db=None, user=None, confirm_license: bool = False) -> dict:
    """管理者が表を保存する入口。body は rules・categories・purposes（無い項目は今のまま）。検査に通らなければ AccessRulesError、
    AI 利用不可を緩めるのに確認が無ければ NeedConfirmation。通れば上書きの表へ書き、監査に残す。"""
    before = rules()
    merged = {"version": before.get("version", 1), "rules": body.get("rules", before["rules"]),
              "categories": body.get("categories", before["categories"]), "purposes": body.get("purposes", before["purposes"])}
    clean, found = validate(merged)
    if found:
        raise AccessRulesError(found)
    reasons = license_downgrades(before, clean)
    if reasons and not confirm_license:
        raise NeedConfirmation(reasons)
    save_override(clean, db=db, user=user)
    return report()


def reset_override(*, db=None, user=None) -> dict:
    """上書きを消して既定の表へ戻す（これも AI 利用不可を緩める変更になりうるが、既定へ戻すのは常に安全側）。"""
    before = rules()
    path = override_path()
    if path.exists():
        path.unlink()
    reload()
    changed = category_changes(before["categories"], rules()["categories"]) + [
        f"{cls}.{tier}: {before['rules'][cls][tier]}->{rules()['rules'][cls][tier]}"
        for cls in CLASSES for tier in TIERS if before["rules"][cls][tier] != rules()["rules"][cls][tier]]
    if db is not None:
        from app.audit import service as audit

        audit.record(db, "knowledge.access_rules.reset", user=user, resource_type="knowledge", resource_id="access_rules",
                     metadata={"changed": changed})
    return report()


def _doc_groups(shard: str, collection_id: int | None = None) -> list[tuple[dict, int]]:
    """分野（と資料集）の文書を、判定に効く事実の組ごとにまとめた (文書の形の辞書, 件数)。ごみ箱を除く。文書を 1 件ずつ読まない。"""
    try:
        if not store.shard_path(shard).exists():
            return []
        conn = store.connect(shard)
    except store.KnowledgeError:
        return []
    try:
        groups = conn.execute(
            "SELECT col.name AS collection, d.sensitivity AS sensitivity, d.ai_use AS ai_use, "
            "json_extract(d.jm,'$.policy.protected') AS p_protected, json_extract(d.jm,'$.policy.kind') AS p_kind, "
            "json_extract(d.jm,'$.policy.patent_idea') AS p_idea, json_extract(d.jm,'$.policy.sensitivity') AS p_sens, "
            "json_extract(d.jm,'$.policy.ai_use') AS p_ai, COUNT(*) AS n "
            "FROM (SELECT *, CASE WHEN json_valid(meta) THEN meta ELSE '{}' END AS jm FROM documents) d "
            "JOIN collections col ON col.id=d.collection_id WHERE col.kind!='trash' "
            + ("AND col.id=? " if collection_id is not None else "") + "GROUP BY 1,2,3,4,5,6,7,8",
            (collection_id,) if collection_id is not None else ()).fetchall()
    finally:
        conn.close()
    out: list[tuple[dict, int]] = []
    for g in groups:
        doc = {"shard": shard, "collection": g["collection"], "sensitivity": g["sensitivity"], "ai_use": g["ai_use"]}
        if g["p_protected"] is not None:
            doc["policy"] = {"protected": bool(g["p_protected"]), "kind": g["p_kind"] or "", "patent_idea": bool(g["p_idea"]),
                             "sensitivity": g["p_sens"], "ai_use": g["p_ai"]}
        out.append((doc, g["n"]))
    return out


def category_counts(categories: list | None = None) -> tuple[dict[str, int], int]:
    """カテゴリの行ごとに「最初に当たる」資料の件数と総数（ごみ箱を除く）。"""
    cats = rules()["categories"] if categories is None else categories
    counts = {r["id"]: 0 for r in cats}
    total = 0
    for shard in store.SHARDS:
        for doc, n in _doc_groups(shard):
            row = match_category(category_facts(doc), cats)
            total += n
            if row:
                counts[row["id"]] += n
    return counts, total


def report() -> dict:
    """設定の画面が読む表の全体: 区分の名前・カテゴリの行（当てはまる件数つき）・規則の表・既定のカテゴリ・上書きの有無・検査の問題。"""
    table = rules()
    counts, total = category_counts(table["categories"])
    return {"classes": [{"id": c, "label": policy_sheet.ACCESS_CLASS_LABELS.get(c, c), "hint": policy_sheet.ACCESS_CLASS_HINTS.get(c, "")} for c in CLASSES], "tiers": list(TIERS),
            "facts": {"shard": list(store.SHARDS), "kind": list(policy_sheet.KINDS), "sensitivity": list(policy_sheet.SENSITIVITY),
                      "ai_use": list(policy_sheet.AI_USE)},
            "categories": [{**r, "count": counts.get(r["id"], 0)} for r in table["categories"]], "total": total,
            "default_categories": default_categories(), "rules": table["rules"], "purposes": table["purposes"],
            "override": bool(_state["override"]), "problems": problems()}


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


def category_facts(doc: Mapping) -> dict:
    """カテゴリの表が読む、資料の事実（分野・種類・資料集・区分・AI 利用・守る資料か・自分の案件か）。"""
    protected, idea = facts_of(doc)
    policy = intake.policy_of(dict(doc))
    return {"shard": shard_of(doc), "kind": str((policy or {}).get("kind") or ""), "collection": str(doc.get("collection") or ""),
            "sensitivity": str(doc.get("sensitivity") or ""), "ai_use": str(doc.get("ai_use") or "allowed"),
            "protected": bool(protected), "patent_idea": bool(idea)}


def match_category(facts: Mapping, categories: list | None = None) -> dict | None:
    """事実に最初に当たったカテゴリの行（当たらなければ None）。"""
    for row in rules()["categories"] if categories is None else categories:
        if row_matches(row["when"], facts):
            return row
    return None


def classify(doc: Mapping) -> str:
    """資料の区分: public / protected / patent_idea / license_prohibited。カテゴリの表（access_rules.json の categories）を上から当てる。
    どの行にも当たらなければ守る側（protected）。表の既定は、ai_use=prohibited＝license_prohibited・自分の案件＝patent_idea・守る資料＝protected・ほか public。"""
    row = match_category(category_facts(doc))
    return str(row["class"]) if row else "protected"


def category_changes(before: list, after: list) -> list[str]:
    """カテゴリの表の変更の要約（監査用。資料の中身は含めない）。"""
    old = {r["id"]: r for r in before}
    new = {r["id"]: r for r in after}
    out = [f"categories.{i}: 追加（{r['class']}）" for i, r in new.items() if i not in old]
    out += [f"categories.{i}: 削除" for i in old if i not in new]
    out += [f"categories.{i}: {old[i]['class']}->{r['class']}" for i, r in new.items() if i in old and old[i]["class"] != r["class"]]
    out += [f"categories.{i}: 条件を変更" for i, r in new.items() if i in old and old[i]["when"] != r["when"]]
    if [r["id"] for r in before if r["id"] in new] != [r["id"] for r in after if r["id"] in old]:
        out.append("categories: 順番を変更")
    return out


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
    # 種類の既定が守る側（本＝local_only）の資料集は、文書を読む前の関所（LLM を呼ぶ前の断り）でも守る側として扱う。
    # 資料集の単位の区分も、文書と同じカテゴリの表（classify）で決める（表を変えたら両方が同じに動く）
    return classify(collection_doc(name)) != "public"


def protected_collections(names) -> list[str]:
    return [n for n in dict.fromkeys(names or []) if is_protected_collection(n)]


def sources_protected(sources) -> bool:
    """知識の道具が返した出典（context.build の sources）のうち、守るデータが 1 つでもあるか。"""
    return any(bool(s.get("protected")) or is_protected_collection(str(s.get("collection") or ""))
               for s in sources or [] if isinstance(s, dict))


def collection_has_protected_docs(ref: store.CollectionRef) -> bool:
    """書き出しを断る判定。資料集の中の文書の区分を classify（カテゴリの表）で決め、用途 export の表で外部（書き出した先）へ出せない区分
    （守る資料・自分の案件・AI 利用不可）の文書が 1 件でもあれば True。判定は表だけが決める（2026-12-20）。"""
    return any(action_for(classify(doc), caller_tier.EXTERNAL, "export") == "deny" for doc, _ in _doc_groups(ref.shard, ref.id))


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
