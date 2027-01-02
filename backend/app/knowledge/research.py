"""調査の結果を、根拠の資料ごと知識の DB に入れ、根拠として参照できるようにする（種類 research・web_source）。

利用者の決定（2026-12-02）「AI アシスタントなどでも調査した結果は、その根拠となる資料含めてデータベースに格納し、根拠資料として参照できるようにすること」。

- **調査**（kind=research）1 件 = 1 文書（資料集 ``research``）。題は問い、本文は問い・答え・要点。meta は ``category=research`` と
  ``research``（下の形）。結果の文の各主張から根拠への結び付け（どの文がどの根拠のどこに拠るか）は ``research.claims``。
- **根拠の資料**（evidence）は 1 件ずつ文書にする。Web ページ = kind=web_source の文書（資料集 ``research-sources``・URL・取得日時・題名・
  本文の要所の抜き書き・可能なら本文の写し）。知識の中に既にある文書（特許・規格・登録した資料）・Noesis の記事は **新しく作らず ref で結ぶ**。
  同じ Web ページは ext_id（URL の正規形の指紋）で 1 件にまとまり、何度調べても重ねて作らない。
- **入口は intake の 1 本**。扱いは判定シート（policy_sheet の c-research-bound など）。守る資料・守る会話（confidential）に結び付いた調査は、
  調査も根拠の Web ページも機密・手元の LLM だけ（ai_use=local_only）。結び付かない根拠の Web ページは公開の情報として公開。
- 保存先は meta（``research`` の形）:
  ``{"v":1, "question", "answer", "points":[…], "created_by": assistant|nexarch|workflow|mcp, "created", "conversation": 会話 ID,
     "bound": 守る側か, "evidence":[{"id":"e1","type":web|doc|noesis|patent|standard,"label":"R1","title","url","fetched_at","excerpt",
     "doc_ref": 知識の文書の ref, "noesis_ref","number"}], "claims":[{"text","evidence":[{"id":"e1","quote","at"}],"verdict":{"label":未判定|Supported…,"scores":{支持度・出典の信頼性・技術的正確性・適用可能性},"note","by","at"}}]}``
- 自動で入れる道（AI アシスタントの答え）は ``from_chat``。設定 ``auto_save_mode``（deep=既定・all・off）。守る資料の会話は手元の資料集へ入る（外へ出ない）。
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
import threading
from datetime import datetime, timezone
from urllib.parse import urlsplit, urlunsplit

from app.config import data_dir
from app.knowledge import documents, intake, policy_sheet, store

COLLECTION = "research"
SOURCES = "research-sources"
CREATED_BY = ("assistant", "nexarch", "workflow", "mcp")
# 主張ごとの判定（外部評価 2026-12-03 の 8 章）。判定を付けるのは後の段（別の班）で、ここは入れ物・保存・表示まで。
# label は未判定（None）か VERDICTS のどれか。支持度・出典の信頼性・技術的正確性・適用可能性は一つの一致率にまとめず、別々の値（0〜1）で持つ。
VERDICTS = ("supported", "partially_supported", "contradicted", "derived", "inferred", "not_found", "unverifiable")
VERDICT_AXES = ("support", "source_reliability", "technical_accuracy", "applicability")
# 7 値に入らない明示の値: 検証の予算を超えた・検証の対象にならなかった主張。「判定の無い主張が黙って残らない」ための印（未判定 None とは別）。
NOT_CHECKED = "not_checked"
VERDICT_LABELS = VERDICTS + (NOT_CHECKED,)
MAX_CHECK_ATOMS = 8
EVIDENCE_TYPES = ("web", "doc", "noesis", "patent", "standard")
MAX_EVIDENCE = 40
BODY_MAX = 200_000
EXCERPT_MAX = 1_500
_lock = threading.Lock()
logger = logging.getLogger(__name__)
_SENTENCE = re.compile(r"(?<=[。．！？!?])|(?<=[.])\s+")
_MARK = re.compile(r"[\[【]\s*([A-Za-z]{1,2}\d{1,4}|[A-Za-z]{1,2}[0-9a-z]{1,3})\s*[\]】]")


# ---------------------------------------------------------------------------------------------
# 設定（既定は入）
# ---------------------------------------------------------------------------------------------
def _settings_path():
    return data_dir() / "knowledge" / "research.json"


AUTO_SAVE_MODES = ("deep", "all", "off")   # deep=Deep Research と OpenCode 前の調べものだけ・all=会話の検索も全部・off=自動では入れない
DEFAULT_AUTO_SAVE_MODE = "deep"


def _mode_of(raw) -> str:
    if not isinstance(raw, dict):
        return DEFAULT_AUTO_SAVE_MODE
    mode = raw.get("auto_save_mode")
    if mode in AUTO_SAVE_MODES:
        return mode
    if "auto_save" in raw:   # 古い設定（真偽）の読み替え: 入だった人は deep・切は off
        return "deep" if raw["auto_save"] else "off"
    return DEFAULT_AUTO_SAVE_MODE


def settings() -> dict:
    try:
        raw = json.loads(_settings_path().read_text("utf-8"))
    except (OSError, json.JSONDecodeError):
        raw = {}
    return {"auto_save_mode": _mode_of(raw)}


def set_settings(auto_save_mode: str) -> dict:
    if auto_save_mode not in AUTO_SAVE_MODES:
        raise ValueError(f"auto_save_mode は {', '.join(AUTO_SAVE_MODES)} のどれか")
    with _lock:
        path = _settings_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"auto_save_mode": auto_save_mode}), "utf-8")
    return settings()


def auto_save_allows(kind: str) -> bool:
    """自動で入れてよい道か。kind: chat=普通の会話の検索・deep=Deep Research・code=OpenCode の前の調べもの。"""
    mode = settings()["auto_save_mode"]
    return mode == "all" or (mode == "deep" and kind in ("deep", "code"))


# ---------------------------------------------------------------------------------------------
# 部品
# ---------------------------------------------------------------------------------------------
def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def canonical_url(url: str) -> str:
    """URL の正規形（同じページを 1 件にまとめる鍵。fragment・末尾の / ・host の大文字小文字を落とす）。"""
    parts = urlsplit((url or "").strip())
    if not parts.scheme or not parts.netloc:
        return (url or "").strip()
    path = parts.path.rstrip("/") or ""
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), path, parts.query, ""))


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _ensure(name: str, *, public_source: bool = False) -> None:
    if store.find_collection(name) is None:
        intake.create_collection(name, policy_kind="research", description="調査と根拠の資料（自動で入る）")


def _chunks(text: str, kind: str, limit: int = 900) -> list[store.NewChunk]:
    """段落をまとめて 900 字ほどの断片へ。ベクトルは付けない（全文検索は使える。埋め込みは「作り直し」で付く）。"""
    pieces: list[str] = []
    cur = ""
    for para in re.split(r"\n{2,}", (text or "").strip()):
        para = para.strip()
        while len(para) > limit:
            if cur:
                pieces.append(cur)
                cur = ""
            pieces.append(para[:limit])
            para = para[limit:]
        if para and len(cur) + len(para) + 2 > limit:
            pieces.append(cur)
            cur = ""
        cur = f"{cur}\n\n{para}" if cur else para
    if cur.strip():
        pieces.append(cur)
    return [store.NewChunk(text=p, locator={"kind": kind}) for p in pieces if p.strip()]


def _doc_policy(ref: str) -> tuple[dict | None, bool]:
    """知識の文書の ref → (get_document の辞書, 守る資料か)。無い・読めないときは (None, False)。"""
    try:
        doc = documents.get_document(ref)
    except store.KnowledgeError:
        return None, False
    return doc, bool(policy_sheet.read(doc)["protected"])   # 守るかは判定シートの決定を読むだけ


def _sentences(text: str) -> list[str]:
    return [s.strip() for s in _SENTENCE.split(text or "") if s and s.strip()]


def locate(sentence: str, source_text: str, width: int = 160) -> tuple[str, int]:
    """主張の文が、根拠の本文のどこに拠るか。2 文字の連なりの一致が最も多い窓を返す（抜き書きと本文内の位置）。見つからなければ ("", -1)。"""
    def grams(t: str) -> set[str]:
        t = re.sub(r"[\s\[\]【】()（）、。,.]", "", t)
        return {t[i:i + 2] for i in range(len(t) - 1)}

    want = grams(re.sub(_MARK, "", sentence))
    if not want or not source_text:
        return "", -1
    best, best_at = 0.0, -1
    step = max(20, width // 4)
    for at in range(0, max(1, len(source_text) - width // 2), step):
        hit = len(want & grams(source_text[at:at + width])) / len(want)
        if hit > best:
            best, best_at = hit, at
    if best < 0.2 or best_at < 0:
        return "", -1
    return source_text[best_at:best_at + width].strip(), best_at


# ---------------------------------------------------------------------------------------------
# 根拠の資料の入れ方
# ---------------------------------------------------------------------------------------------
def _norm_evidence(raw: list[dict]) -> list[dict]:
    out: list[dict] = []
    for i, item in enumerate(raw[:MAX_EVIDENCE], 1):
        if not isinstance(item, dict):
            continue
        kind = str(item.get("type") or ("doc" if item.get("ref") or item.get("doc_ref") else "web"))
        if kind not in EVIDENCE_TYPES:
            raise store.KnowledgeError(f"根拠の種類が違います: {kind}")
        ev = {"id": str(item.get("id") or f"e{i}")[:20], "type": kind, "label": str(item.get("label") or item.get("reference_id") or "")[:20],
              "title": str(item.get("title") or "")[:300], "url": str(item.get("url") or "")[:2048],
              "fetched_at": str(item.get("fetched_at") or ""), "excerpt": str(item.get("excerpt") or "")[:EXCERPT_MAX],
              "doc_ref": str(item.get("doc_ref") or item.get("ref") or ""), "noesis_ref": str(item.get("noesis_ref") or ""),
              "number": str(item.get("number") or ""), "_body": str(item.get("body") or "")[:BODY_MAX]}
        if kind == "web" and not ev["url"]:
            raise store.KnowledgeError("Web の根拠には url が要ります")
        if kind in ("doc", "patent", "standard") and not (ev["doc_ref"] or ev["number"]):
            raise store.KnowledgeError("知識の中の根拠には ref（または番号）が要ります")
        out.append(ev)
    ids = [e["id"] for e in out]
    if len(set(ids)) != len(ids):
        raise store.KnowledgeError("根拠の id が重なっています")
    return out


def _resolve_evidence(ev: dict) -> bool:
    """知識の中の根拠を ref で結ぶ（新しく作らない）。守る資料なら True。特許は番号から patent-sources の文書を探す。"""
    ref = ev["doc_ref"]
    if not ref and ev["type"] == "patent" and ev["number"]:
        ref = _patent_ref(ev["number"])
        ev["doc_ref"] = ref
    if not ref:
        return False
    doc, prot = _doc_policy(ref)
    if doc is None:
        raise store.KnowledgeError(f"根拠の資料が知識にありません: {ref}")
    ev["title"] = ev["title"] or str(doc.get("title") or "")
    ev["url"] = ev["url"] or str(doc.get("url") or "")
    return prot


def _patent_ref(number: str) -> str:
    ref = store.find_collection("patent-sources")
    if ref is None:
        return ""
    conn = store.connect(ref.shard)
    try:
        row = conn.execute("SELECT id FROM documents WHERE collection_id=? AND ext_id=?", (ref.id, f"gpat:{number}")).fetchone()
    finally:
        conn.close()
    return f"{ref.shard}:{row['id']}" if row else ""


def _write_web_source(ev: dict, *, bound: bool, conversation: str) -> str:
    """Web ページを根拠の文書として 1 件入れる（同じ URL は ext_id で 1 件）。守る側へ結び付くなら別の名前空間（機密・手元だけ）。戻りは ref。"""
    url = canonical_url(ev["url"])
    body = ev["_body"] or ev["excerpt"] or f"{ev['title']}\n{ev['url']}"
    ext_id = f"web:{'p' if bound else 'o'}:{_digest(url)[:24]}"
    fetched = ev["fetched_at"] or _now()
    admission = intake.admit(SOURCES, kind="web_source", ai_use="local_only" if bound else None, public=not bound)
    meta = {"category": "general", "summary": ev["excerpt"][:400],
            "web_source": {"v": 1, "url": ev["url"], "canonical": url, "fetched_at": fetched, "title": ev["title"],
                           "excerpt": ev["excerpt"], "has_copy": bool(ev["_body"]), "bound": bound}}
    done = intake.write(admission, _chunks(f"{ev['title']}\n{ev['url']}\n\n{body}", "web_source"), source=url, title=ev["title"] or url,
                        url=ev["url"], ext_id=ext_id, sha256=_digest(body), meta=meta, body=body, basis="source_fact")
    shard = store.require_collection(SOURCES).shard
    return f"{shard}:{done['doc_id']}"


def _bound(conversation_confidential: bool, evidence: list[dict]) -> bool:
    bound = bool(conversation_confidential)
    for ev in evidence:
        if _resolve_evidence(ev):
            bound = True
    return bound


# ---------------------------------------------------------------------------------------------
# 主張と根拠の結び付け
# ---------------------------------------------------------------------------------------------
_ANNOTATION = re.compile(r"（(?:推論|計算:[^）]*)）")
_NUM_CITE = re.compile(r"\[\d{1,3}\]")


def claim_id(text: str) -> str:
    """主張の ID（文の中身で決まる。引用の印・書き分けの注記・空白・大文字小文字を無視した指紋）。
    検証の段（workflows/research_verify）も同じ関数で原子の元の文の ID を作り、保存の側と ID で結ぶ（文字列の近さに頼らない）。"""
    t = _ANNOTATION.sub("", _NUM_CITE.sub("", re.sub(_MARK, "", text or "")))
    return "k" + hashlib.sha1(re.sub(r"[\s　*#>\-]+", "", t).casefold().encode()).hexdigest()[:10]


_LEAD_MARKS = re.compile(r"^(?:\s*[\[【]\s*[A-Za-z0-9]{1,6}\s*[\]】])+")


def sentence_spans(text: str) -> list[tuple[int, str]]:
    """答えを文に分け、各文の始まりの位置（オフセット）つきで返す。claims_from_answer と検証の段が同じ分け方を使う。
    句点の後ろに付いた引用の印（「…である。[R1]」）は、前の文のものとして前の文へ付ける。"""
    out: list[tuple[int, str]] = []
    pos = 0
    for s in _SENTENCE.split(text or ""):
        if not s:
            continue
        at = (text or "").find(s, pos)
        at = pos if at < 0 else at
        pos = at + len(s)
        if not s.strip():
            continue
        lead = _LEAD_MARKS.match(s)
        if lead and out:
            out[-1] = (out[-1][0], out[-1][1] + lead.group(0).strip())
            at, s = at + lead.end(), s[lead.end():]
            if not s.strip():
                continue
        out.append((at + len(s) - len(s.lstrip()), s.strip()))
    return out


def claims_from_answer(answer: str, evidence: list[dict]) -> list[dict]:
    """答えの文のうち、根拠の印（[R1]・[D2] など。evidence の label）が付いた文を主張にする。根拠の本文のどこに拠るかも付ける。"""
    by_label = {e["label"].upper(): e for e in evidence if e.get("label")}
    claims: list[dict] = []
    for at, sentence in sentence_spans(answer):
        links = []
        for m in _MARK.finditer(sentence):
            ev = by_label.get(m.group(1).upper())
            if ev is None or any(link["id"] == ev["id"] for link in links):
                continue
            text = ev.get("_body") or ev.get("excerpt") or ""
            quote, at = locate(sentence, text)
            links.append({"id": ev["id"], "quote": quote, "at": at})
        if links:
            text = re.sub(_MARK, "", sentence).strip()
            claims.append({"id": claim_id(sentence), "at": at, "text": text, "evidence": links, "verdict": empty_verdict()})
    return claims


def empty_verdict() -> dict:
    return {"label": None, "scores": {}, "note": "", "by": "", "at": ""}


def clean_verdict(raw) -> dict:
    """判定の入れ物を検査して整える。label は未判定（None）か VERDICTS。scores は VERDICT_AXES の 0〜1 だけ。"""
    if raw is None:
        return empty_verdict()
    if not isinstance(raw, dict):
        raise store.KnowledgeError("verdict は {label, scores, note, by} の形です")
    label = raw.get("label")
    if label is not None and label not in VERDICT_LABELS:
        raise store.KnowledgeError(f"判定は {', '.join(VERDICT_LABELS)} のどれか（または未判定）")
    scores = {}
    for key, value in (raw.get("scores") or {}).items():
        if key not in VERDICT_AXES or isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value <= 1:
            raise store.KnowledgeError(f"scores は {', '.join(VERDICT_AXES)} の 0〜1 の数だけです")
        scores[key] = float(value)
    return {"label": label, "scores": scores, "note": str(raw.get("note") or "")[:1000], "by": str(raw.get("by") or "")[:80],
            "at": str(raw.get("at") or (_now() if label else ""))}


def verdict_counts(claims: list[dict]) -> dict:
    out = {v: 0 for v in VERDICT_LABELS}
    out["pending"] = 0
    for c in claims:
        label = (c.get("verdict") or {}).get("label")
        out[label if label in VERDICT_LABELS else "pending"] += 1
    return out


def _clean_checks(raw) -> dict | None:
    """主張と検証の原子の結び付き（どの原子がどの根拠で何と判定されたか）。形と大きさを整える。"""
    if not isinstance(raw, dict):
        return None
    atoms = []
    for a in (raw.get("atoms") or [])[:MAX_CHECK_ATOMS]:
        if isinstance(a, dict):
            atoms.append({"id": str(a.get("id") or "")[:40], "text": str(a.get("text") or "")[:300], "label": str(a.get("label") or "")[:30],
                          "quote": str(a.get("quote") or "")[:400], "evidence": [str(x)[:20] for x in (a.get("evidence") or [])][:6]})
    return {"link": str(raw.get("link") or "")[:20], "total": int(raw.get("total") or len(atoms)), "atoms": atoms}


def set_verdicts(ref: str, verdicts: list[dict]) -> dict:
    """主張ごとの判定を書く（後の段が呼ぶ）。verdicts = [{"claim": 主張の番号（0 から）か "id": 主張の ID, "label", "scores", "note", "by",
    "checks": {"link", "atoms": [...]}（任意）}]。id は同じ ID の主張すべてへ書く（ID の無い古い調査の主張は文から ID を作って照らす）。"""
    shard, doc_id = documents.parse_ref(ref)
    done: dict = {}

    def apply(meta: dict) -> dict:
        research = meta.get("research")
        if not isinstance(research, dict):
            raise store.KnowledgeError("調査ではありません")
        claims = research.get("claims") or []
        for item in verdicts:
            if item.get("id") is not None:
                targets = [c for c in claims if (c.get("id") or claim_id(c.get("text", ""))) == item["id"]]
                if not targets:
                    raise store.KnowledgeError(f"主張の ID が違います: {item['id']}")
            else:
                i = item.get("claim")
                if not isinstance(i, int) or not 0 <= i < len(claims):
                    raise store.KnowledgeError(f"主張の番号が違います: {i}")
                targets = [claims[i]]
            for claim in targets:
                claim.setdefault("id", claim_id(claim.get("text", "")))
                claim["verdict"] = clean_verdict({k: item.get(k) for k in ("label", "scores", "note", "by")})
                checks = _clean_checks(item.get("checks"))
                if checks is not None:
                    claim["checks"] = checks
        done.update(verdict_counts(claims))
        meta["verdict_counts"] = dict(done)
        return meta

    store.update_meta(shard, doc_id, apply)
    return {"ref": ref, "counts": done}


def _clean_claims(claims: list[dict] | None, evidence: list[dict]) -> list[dict]:
    ids = {e["id"] for e in evidence}
    out = []
    for c in claims or []:
        if not isinstance(c, dict) or not str(c.get("text") or "").strip():
            continue
        links = []
        for link in c.get("evidence") or []:
            link = {"id": link} if isinstance(link, str) else link
            if isinstance(link, dict) and link.get("id") in ids:
                links.append({"id": link["id"], "quote": str(link.get("quote") or "")[:400], "at": int(link.get("at", -1))})
        text = str(c["text"]).strip()[:1000]
        item = {"id": str(c.get("id") or claim_id(text))[:40], "text": text, "evidence": links, "verdict": clean_verdict(c.get("verdict"))}
        if isinstance(c.get("at"), int):
            item["at"] = c["at"]
        if c.get("checks") is not None and _clean_checks(c["checks"]) is not None:
            item["checks"] = _clean_checks(c["checks"])
        out.append(item)
    return out


# ---------------------------------------------------------------------------------------------
# 保存・読み出し
# ---------------------------------------------------------------------------------------------
def save(*, question: str, answer: str, evidence: list[dict], claims: list[dict] | None = None, points: list[str] | None = None,
         created_by: str = "mcp", conversation_id: str = "", confidential: bool = False) -> dict:
    """調査 1 件と、その根拠の資料を知識の DB へ入れる（入口は intake の 1 本）。同じ会話・同じ問いの保存は置き換える。
    戻りは {ref, evidence: [{id, doc_ref}], bound, new_sources, reused_sources}。"""
    question, answer = (question or "").strip(), (answer or "").strip()
    if not question or not answer:
        raise store.KnowledgeError("問いと答えが要ります")
    if created_by not in CREATED_BY:
        raise store.KnowledgeError(f"created_by は {', '.join(CREATED_BY)}")
    evidence = _norm_evidence(evidence or [])
    if not evidence:
        raise store.KnowledgeError("根拠の資料が 1 件以上要ります")
    bound = _bound(confidential, evidence)
    _ensure(COLLECTION)
    _ensure(SOURCES)
    new_sources = reused = 0
    for ev in evidence:
        if ev["type"] == "web":
            before = _exists_web(ev["url"], bound)
            ev["doc_ref"] = _write_web_source(ev, bound=bound, conversation=conversation_id)
            new_sources, reused = (new_sources, reused + 1) if before else (new_sources + 1, reused)
    stored_claims = _clean_claims(claims, evidence) if claims is not None else claims_from_answer(answer, evidence)
    points = [str(p).strip()[:300] for p in (points or []) if str(p).strip()][:12]
    public_ev = [{k: v for k, v in e.items() if not k.startswith("_")} for e in evidence]
    created = _now()
    research = {"v": 1, "question": question, "answer": answer, "points": points, "created_by": created_by, "created": created,
                "conversation": conversation_id, "bound": bound, "evidence": public_ev, "claims": stored_claims}
    text = f"問い: {question}\n\n答え: {answer}\n" + ("\n要点:\n" + "\n".join(f"- {p}" for p in points) if points else "")
    meta = {"category": "research", "summary": answer[:400], "title": question, "created_by": created_by,
            "conversation": conversation_id, "evidence_count": len(public_ev), "claims_count": len(stored_claims), "verdict_counts": verdict_counts(stored_claims),
            "research": research}
    admission = intake.admit(COLLECTION, kind="research", ai_use="local_only" if bound else None)
    key = _digest(f"{conversation_id}\n{question}" if conversation_id else f"{created_by}\n{question}")[:24]
    done = intake.write(admission, _chunks(text, "research"), source=f"調査: {question[:60]}", title=question[:300],
                        ext_id=f"research:{key}", sha256=_digest(json.dumps(research, ensure_ascii=False, sort_keys=True)),
                        meta=meta, body=text, basis="model_inference")
    shard = store.require_collection(COLLECTION).shard
    return {"ref": f"{shard}:{done['doc_id']}", "bound": bound, "new_sources": new_sources, "reused_sources": reused,
            "evidence": [{"id": e["id"], "doc_ref": e["doc_ref"]} for e in public_ev], "claims": len(stored_claims)}


def _exists_web(url: str, bound: bool) -> bool:
    ref = store.find_collection(SOURCES)
    if ref is None:
        return False
    conn = store.connect(ref.shard)
    try:
        return conn.execute("SELECT 1 FROM documents WHERE collection_id=? AND ext_id=?",
                            (ref.id, f"web:{'p' if bound else 'o'}:{_digest(canonical_url(url))[:24]}")).fetchone() is not None
    finally:
        conn.close()


def get(ref: str) -> dict:
    """調査と根拠を読む。根拠ごとに、知識の中の文書（doc_ref）の題・守る資料かも付ける。"""
    doc = documents.get_document(ref)
    research = (doc.get("meta") or {}).get("research")
    if not isinstance(research, dict):
        raise store.KnowledgeError("調査ではありません")
    evidence = []
    for ev in research.get("evidence") or []:
        item = dict(ev)
        if item.get("doc_ref"):
            sub, prot = _doc_policy(item["doc_ref"])
            item["available"] = sub is not None
            item["protected"] = prot
        evidence.append(item)
    claims = [{**c, "id": c.get("id") or claim_id(c.get("text", ""))} for c in research.get("claims") or [] if isinstance(c, dict)]
    return {"ref": ref, **{k: research.get(k) for k in ("question", "answer", "points", "created_by", "created", "conversation", "bound")},
            "claims": claims, "evidence": evidence, "sensitivity": doc["sensitivity"], "ai_use": doc["ai_use"]}


def stats() -> dict:
    """保存の件数と紐付けの状況（診断用・読むだけ）。調査の数・主張の数・根拠のある主張・ID を持つ主張・判定の内訳・未検証の数。"""
    out = {"researches": 0, "claims": 0, "with_evidence": 0, "with_id": 0, "with_checks": 0, "no_claims": 0,
           "verdicts": {v: 0 for v in VERDICT_LABELS} | {"pending": 0}}
    col = store.find_collection(COLLECTION)
    if col is None:
        return out
    conn = store.connect(col.shard)
    try:
        rows = conn.execute("SELECT meta FROM documents WHERE collection_id=?", (col.id,)).fetchall()
    finally:
        conn.close()
    for r in rows:
        try:
            research = (json.loads(r["meta"] or "{}")).get("research") or {}
        except json.JSONDecodeError:
            continue
        out["researches"] += 1
        claims = [c for c in research.get("claims") or [] if isinstance(c, dict)]
        out["no_claims"] += 0 if claims else 1
        out["claims"] += len(claims)
        out["with_evidence"] += sum(1 for c in claims if c.get("evidence"))
        out["with_id"] += sum(1 for c in claims if c.get("id"))
        out["with_checks"] += sum(1 for c in claims if c.get("checks"))
        for k, n in verdict_counts(claims).items():
            out["verdicts"][k] += n
    return out


def diagnose() -> tuple[object, str]:
    """(ok か "warn" か, 説明)。保存の件数・紐付けの状況を出し、判定の無い主張（未判定が残る）・ID の無い主張・根拠の無い調査を警告する。"""
    st = stats()
    if not st["researches"]:
        return True, "調査の保存は 0 件"
    v = st["verdicts"]
    judged = st["claims"] - v["pending"]
    text = (f"調査 {st['researches']} 件・主張 {st['claims']}（根拠あり {st['with_evidence']}・ID あり {st['with_id']}・判定あり {judged}"
            f"〔未検証 {v[NOT_CHECKED]}〕・未判定 {v['pending']}）・判定 " + " ".join(f"{k}={n}" for k, n in v.items() if n and k != "pending"))
    warns = []
    if v["pending"]:
        warns.append(f"判定の付いていない主張が {v['pending']} 件（検証をしなかった調査か、結び付かなかった主張）")
    if st["claims"] - st["with_id"]:
        warns.append(f"ID の無い主張 {st['claims'] - st['with_id']} 件（古い形。判定の書き込みは文から ID を作って結ぶ）")
    if st["no_claims"]:
        warns.append(f"主張が 0 件の調査 {st['no_claims']} 件")
    return ("warn", text + "。" + "; ".join(warns)) if warns else (True, text)


def cited_by(ref: str) -> list[dict]:
    """この資料（知識の文書・根拠の Web ページ）を根拠にした調査の一覧（逆引き）。"""
    col = store.find_collection(COLLECTION)
    if col is None:
        return []
    conn = store.connect(col.shard)
    try:
        rows = conn.execute("SELECT id, title, created, ai_use, sensitivity, meta FROM documents WHERE collection_id=? ORDER BY created DESC",
                            (col.id,)).fetchall()
    finally:
        conn.close()
    out = []
    for r in rows:
        try:
            research = (json.loads(r["meta"] or "{}")).get("research") or {}
        except json.JSONDecodeError:
            continue
        hits = [e["id"] for e in research.get("evidence") or [] if e.get("doc_ref") == ref]
        if hits:
            claims = sum(1 for c in research.get("claims") or [] if any(l.get("id") in hits for l in c.get("evidence") or []))
            out.append({"ref": f"{col.shard}:{r['id']}", "question": r["title"], "created": r["created"], "claims": claims,
                        "protected": bool(research.get("bound"))})
    return out


def brief(ref: str) -> str:
    """MCP の research_get 用の短い文（答え・主張ごとの根拠・根拠の一覧）。"""
    got = get(ref)
    lines = [f"問い: {got['question']}", f"答え: {got['answer']}"]
    ev_by_id = {e["id"]: e for e in got["evidence"]}
    for n, claim in enumerate(got.get("claims") or [], 1):
        refs = ", ".join(f"{link['id']}" + (f"「{link['quote'][:60]}」" if link.get("quote") else "") for link in claim["evidence"])
        label = (claim.get("verdict") or {}).get("label")
        lines.append(f"主張{n}: {claim['text']} ← {refs}" + (f" [判定: {label}]" if label else " [未判定]"))
    for e in got["evidence"]:
        lines.append(f"根拠 {e['id']} [{e['type']}] {e.get('title') or e.get('url') or e.get('number')}"
                     + (f" ref={e['doc_ref']}" if e.get("doc_ref") else "") + (f" {e['url']}" if e.get("url") and e["type"] == "web" else ""))
    _ = ev_by_id
    return "\n".join(lines)


# ---------------------------------------------------------------------------------------------
# AI アシスタントの答えから自動で入れる
# ---------------------------------------------------------------------------------------------
def evidence_from_chat(web_sources: list[dict], tool_log: list[dict], answer: str, conversation_id: str) -> list[dict]:
    """会話で使った Web 調査の出典（reference_id・題・URL）と、知識の検索の結果（ref）から根拠の一覧を作る。
    答えの中で印（[R1]）に触れられたものを先にし、使っていない出典は入れない（触れた物が 1 つも無ければ全部）。"""
    cited = {m.group(1).upper() for m in _MARK.finditer(answer or "")}
    excerpts = _reference_excerpts(conversation_id, [str(s.get("reference_id") or "") for s in web_sources])
    web = [s for s in web_sources if s.get("url")]
    used = [s for s in web if str(s.get("reference_id") or "").upper() in cited] or []
    evidence: list[dict] = []
    for s in used:
        rid = str(s.get("reference_id") or "")
        evidence.append({"type": "web", "label": rid, "title": s.get("title") or "", "url": s["url"],
                         "excerpt": excerpts.get(rid, "") or str(s.get("excerpt_preview") or "")})
    seen = {e["doc_ref"] for e in evidence if e.get("doc_ref")}
    for rec in tool_log or []:
        for src in rec.get("sources") or []:
            ref = str(src.get("ref") or "")
            if ref and ref not in seen and str(src.get("label") or "").upper() in cited:
                seen.add(ref)
                evidence.append({"type": "doc", "label": src.get("label"), "title": src.get("title") or "", "doc_ref": ref})
    return evidence


def _reference_excerpts(conversation_id: str, ids: list[str]) -> dict[str, str]:
    """この会話で読んだ Web ページの抜き書き（会話の文献の控え）。発言の文は入っていない。"""
    if not conversation_id or not ids:
        return {}
    from sqlalchemy import select
    from sqlalchemy.exc import SQLAlchemyError

    from app.database import SessionLocal
    from app.models import ChatReference

    try:
        with SessionLocal() as db:
            rows = db.execute(select(ChatReference).where(ChatReference.conversation_id == conversation_id,
                                                          ChatReference.short_id.in_(ids))).scalars().all()
            return {r.short_id: (r.excerpt or "") for r in rows}
    except SQLAlchemyError:          # 抜き書きが読めなくても調査は入れる
        logger.warning("会話の文献の控えを読めません（調査は、抜き書きなしで残します）", exc_info=True)
        return {}


def from_chat(*, conversation_id: str, question: str, answer: str, web_sources: list[dict], tool_log: list[dict],
              confidential: bool, created_by: str = "assistant", force: bool = False, kind: str = "chat") -> dict | None:
    """会話の終わり（か利用者の「保存」＝force）に、答えと根拠を調査として入れる。設定が自動で入れない道（kind: chat/deep/code）・根拠が無い・答えが短いときは入れない（None）。
    失敗は呼び出し側で握る（答えの保存には影響させない）。"""
    if not force and not auto_save_allows(kind):
        return None
    if len((answer or "").strip()) < 80 or not (question or "").strip():
        return None
    evidence = evidence_from_chat(web_sources, tool_log, answer, conversation_id)
    if not evidence:
        return None
    return save(question=question, answer=answer, evidence=evidence, created_by=created_by, conversation_id=conversation_id,
                confidential=confidential)


# ---------------------------------------------------------------------------------------------
# MCP の道具（research_save・research_get）。MCP の相手は cloud とみなす: 守る資料に結び付いた調査は返さない
# ---------------------------------------------------------------------------------------------
MCP_SAVE, MCP_GET = "control_deck.research_save", "control_deck.research_get"
MCP_TOOLS = (MCP_SAVE, MCP_GET)


def mcp_tool_definitions() -> list[dict]:
    ev = {"type": "object", "additionalProperties": False, "required": ["type"], "properties": {
        "type": {"type": "string", "enum": list(EVIDENCE_TYPES), "description": "web=Web ページ・doc=知識の中の文書・noesis=Noesis の記事・patent=特許・standard=規格"},
        "id": {"type": "string", "maxLength": 20, "description": "結び付け用の短い id（省くと e1・e2…）"},
        "label": {"type": "string", "maxLength": 20, "description": "答えの文中の印（[R1] なら R1）。印の付いた文が主張になる"},
        "title": {"type": "string", "maxLength": 300}, "url": {"type": "string", "maxLength": 2048, "description": "web は必須"},
        "fetched_at": {"type": "string", "description": "取得日時（ISO）"}, "excerpt": {"type": "string", "maxLength": EXCERPT_MAX, "description": "本文の要所の抜き書き"},
        "body": {"type": "string", "description": "本文の写し（任意）"},
        "ref": {"type": "string", "description": "知識の中の文書の ref（例 general:12）。既にある物は新しく作らず結ぶ"},
        "noesis_ref": {"type": "string"}, "number": {"type": "string", "description": "特許・規格の番号"}}}
    return [
        {"name": MCP_SAVE, "description": (
            "調べた結果を、根拠の資料ごと知識の DB に保存する（調査）。答えの文に [R1] のような印を付け、根拠の label と合わせると、"
            "どの文がどの根拠のどこに拠るかも残る。知識の中に既にある資料は ref で結ぶ。保存した調査は Knowledge の「調査」で見られる。"),
         "inputSchema": {"type": "object", "additionalProperties": False, "required": ["question", "answer", "evidence"], "properties": {
             "question": {"type": "string", "minLength": 1, "maxLength": 2000}, "answer": {"type": "string", "minLength": 1, "maxLength": 100000},
             "points": {"type": "array", "items": {"type": "string", "maxLength": 300}, "maxItems": 12},
             "evidence": {"type": "array", "items": ev, "minItems": 1, "maxItems": MAX_EVIDENCE}}}},
        {"name": MCP_GET, "description": "保存した調査（ref）と根拠を読む: 問い・答え・主張ごとの根拠・根拠の一覧。守る資料に結び付いた調査は返らない。",
         "inputSchema": {"type": "object", "additionalProperties": False, "required": ["ref"],
                         "properties": {"ref": {"type": "string", "description": "save が返した ref（例 general:7）"}}}},
    ]


def run_mcp(name: str, arguments: dict) -> dict:
    """誤りは例外にせず is_error＋fix で返す（橋が HTTP エラーを握りつぶすため）。"""
    try:
        if name == MCP_SAVE:
            if not set(arguments) <= {"question", "answer", "evidence", "points"}:
                return {"is_error": True, "error": "引数が違います", "fix": "question・answer・evidence・points だけを渡してください"}
            done = save(question=str(arguments.get("question") or ""), answer=str(arguments.get("answer") or ""),
                        evidence=list(arguments.get("evidence") or []), points=arguments.get("points"), created_by="mcp")
            return {"ref": done["ref"], "bound": done["bound"], "claims": done["claims"], "new_sources": done["new_sources"],
                    "reused_sources": done["reused_sources"], "note": "Knowledge の「調査」で見られます"}
        if set(arguments) != {"ref"} or not isinstance(arguments["ref"], str):
            return {"is_error": True, "error": "引数が違います", "fix": "ref だけを渡してください"}
        doc = documents.get_document(arguments["ref"])
        # クラウド宛て: 守る資料に結び付いた調査と、会話から自動で入った調査（機密）は返さない。MCP 自身が保存した調査だけ読み返せる
        decided = policy_sheet.read(doc)
        own = ((doc.get("meta") or {}).get("research") or {}).get("created_by") == "mcp"
        if decided["protected"] or not (own or decided["cloud_llm"] == "yes"):
            return {"is_error": True, "error": "この調査は読み返せません（守る資料に結び付いている、または会話から入った調査）", "fix": "手元の画面（Knowledge › 調査）で読む"}
        return {"text": brief(arguments["ref"])}
    except store.KnowledgeError as exc:
        return {"is_error": True, "error": str(exc), "fix": "引数・ref を直して呼び直す"}
