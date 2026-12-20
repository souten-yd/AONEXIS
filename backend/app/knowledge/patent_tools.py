"""AI アシスタント（チャットの道具・MCP）が特許を扱う道具 2 本の中身: patent_get（番号で取る）・patent_search（語で探す）。

- `patent_get(number)`: 公開番号 → ナレッジ（patent-sources）に無ければ Google Patents から 1 件取り込む（既にあれば読むだけ）→
  書誌・要約・独立請求項・課題・解決手段（meta にあれば。形は doc-schema-20261202）を短く返す。外へ出るのは公開番号だけ。
- `patent_search(query, approved)`: 語 → 検索エンジン（site: の /patent/）→ 番号・題名・出願人の最大 5 行。**検索語は外へ出る**ので、
  ① 秘密の会話（守る資料に触れた会話）では断る ② patents/egress.check（案件の未公開の文章の写しの検査）で止める
  ③ 利用者の承認（approved=true）が無ければ送らず、承認を求める文を返す。
  承認の真偽: チャットはモデルの引数を見ず、画面のカードをサーバーが結び付けた 1 回きりの承認（workflows/patent_approval）で決める。
  MCP は引数 approved（OpenCode 側の承認の印）を見て監査に残す。
- 取得・取り込みは既存の道だけ（knowledge/sources の gpatents → Web 収集の fetch.collect。別の取得の道は作らない）。
- 返すのは件数＋最大 5 行。例外にせず文で返す（会話・橋が止まらないように）。クラウド宛て（MCP）は守る資料を返さない。
"""
from __future__ import annotations

import asyncio
import json
import logging
import re

from app.knowledge import protection, sources, store
from app.security import offline

logger = logging.getLogger("control_deck.knowledge.patent_tools")

GET_NAME, SEARCH_NAME = "patent_get", "patent_search"
MCP_GET, MCP_SEARCH = "control_deck.patent_get", "control_deck.patent_search"
MCP_TOOLS = (MCP_GET, MCP_SEARCH)
COLLECTION = "patent-sources"
MAX_ROWS = 5
TEXT_MAX = 3_500
CLAIM_CHARS = 300
_NUMBER = re.compile(r"^[A-Za-z]{2}[A-Za-z0-9/,.\-]{4,22}$")
_DEPENDENT = re.compile(r"\b(?:of|to|in|with) (?:any (?:one )?of )?claims? \d+|請求項\s*\d+", re.I)

GET_DESCRIPTION = ("特許の公開番号（例 US6285999B1・JP2020123456A・EP1234567A1）から、書誌・要約・独立請求項・課題・解決手段を短く返す。"
                   "ナレッジに無ければ Google Patents から取り込む（外へ出るのは番号だけ）。番号が分かっているときに使う。")
SEARCH_DESCRIPTION = ("語で特許を探し、番号・題名・出願人を最大 5 行で返す（公開の特許検索）。検索語は外のサービスへ送られるので、"
                      "利用者に検索語を見せて承認を得てから approved=true で呼ぶ（承認なしで呼ぶと承認を求める文が返る）。"
                      "利用者の案件・自分のアイデア・未公開の内容の語は入れない。")
CHAT_SEARCH_DESCRIPTION = ("語で特許を探し、番号・題名・出願人を最大 5 行で返す（公開の特許検索）。検索語は外のサービスへ送られるので、"
                           "呼ぶと画面に承認のカード（検索語つき）が出て、利用者が押すまで検索は実行されない（承認はあなたには付けられない）。"
                           "承認済みなら同じ検索語で呼んだときに実行される。利用者の案件・自分のアイデア・未公開の内容の語は入れない。")


def _schema(search: bool, *, with_approved: bool = True) -> dict:
    props = {"query": {"type": "string", "minLength": 1, "maxLength": 200, "description": "公開されている技術用語・出願人名など。例: 無線給電 コイル 位置合わせ"}} if search else {
        "number": {"type": "string", "minLength": 6, "maxLength": 30, "description": "公開番号。例: US6285999B1"}}
    if search and with_approved:
        props["approved"] = {"type": "boolean", "description": "利用者が、この検索語を外へ送ることを承認したときだけ true"}
    return {"type": "object", "additionalProperties": False, "required": ["query" if search else "number"], "properties": props}


def chat_tool_definitions() -> list[dict]:
    """チャットの道具。承認の引数は無い（承認は画面のカードで取り、サーバーが印を持つ）。"""
    return [{"type": "function", "function": {"name": n, "description": d, "parameters": _schema(n == SEARCH_NAME, with_approved=False)}}
            for n, d in ((GET_NAME, GET_DESCRIPTION), (SEARCH_NAME, CHAT_SEARCH_DESCRIPTION))]


def mcp_tool_definitions() -> list[dict]:
    return [{"name": n, "description": d, "inputSchema": _schema(n == MCP_SEARCH)} for n, d in ((MCP_GET, GET_DESCRIPTION), (MCP_SEARCH, SEARCH_DESCRIPTION))]


def _number_of(raw: str) -> str:
    """公開番号の正規形。番号でなければ空。"""
    raw = (raw or "").strip()
    if not _NUMBER.match(raw) or not re.search(r"\d{3}", raw):
        return ""
    found = sources._patent_numbers(raw)
    return found[0] if len(found) == 1 else ""


def _read(number: str, consumer: str) -> dict | None:
    """ナレッジ（patent-sources）から番号の文書を読む。無ければ None。クラウド宛てで守る資料なら {"protected": True}。"""
    ref = store.find_collection(COLLECTION)
    if ref is None:
        return None
    conn = store.connect(ref.shard)
    try:
        row = conn.execute("SELECT id, title, url, sensitivity, meta FROM documents WHERE collection_id=? AND ext_id=?",
                           (ref.id, f"gpat:{number}")).fetchone()
        if row is None:
            return None
        body = conn.execute("SELECT text FROM bodies WHERE doc_id=?", (row["id"],)).fetchone()
    finally:
        conn.close()
    try:
        meta = json.loads(row["meta"] or "{}")
    except json.JSONDecodeError:
        meta = {}
    if consumer == "cloud" and protection.is_protected_doc({"collection": COLLECTION, "sensitivity": row["sensitivity"], "meta": meta}):
        return {"protected": True}
    return {"title": row["title"], "url": row["url"], "meta": meta, "body": body["text"] if body else ""}


def _section(body: str, head: str) -> str:
    m = re.search(rf"^## {head}[^\n]*\n(.*?)(?=^## |\Z)", body, re.S | re.M)
    return m.group(1).strip() if m else ""


def _independent_claims(meta: dict, body: str) -> list[str]:
    claims = meta.get("claims")
    if isinstance(claims, list) and claims and isinstance(claims[0], dict):   # doc-schema の形（wt-patfields）
        indep = set(meta.get("independent_claims") or [c.get("n") for c in claims if c.get("independent")])
        return [f"{c.get('n')}. {str(c.get('text') or '')}" for c in claims if c.get("n") in indep]
    text = _section(body, "請求項")
    items = [c.strip() for c in re.split(r"\n(?=\s*\d+\s*[.．])", text) if c.strip()]
    return [c for c in items if not _DEPENDENT.search(c[:200])]


def _clip(text: str, n: int) -> str:
    text = re.sub(r"\s+", " ", str(text or "")).strip()
    return text if len(text) <= n else text[:n] + "…"


def render(number: str, doc: dict) -> str:
    meta, body = doc["meta"], doc["body"]
    biblio = meta.get("biblio") or {}
    pick = lambda key: meta.get(key) or biblio.get(key)           # noqa: E731 - meta（doc-schema）が先、無ければ取得時の書誌
    applicants = pick("assignees") or pick("applicants") or []
    lines = [f"{number} {doc['title'] or ''}".strip(), f"出典: {doc['url']}",
             f"出願人: {'、'.join(applicants[:4]) or '—'} / 公開日: {pick('pub_date') or biblio.get('publication_date') or '—'} / 優先日: {pick('priority_date') or '—'}"
             f" / CPC: {', '.join((pick('cpc') or [])[:5]) or '—'}"]
    for label, key in (("課題", "problem"), ("解決手段", "solution"), ("効果", "effects")):
        if meta.get(key):
            lines.append(f"{label}: {_clip(meta[key], 300)}")
    abstract = _section(body, "要約")
    if abstract:
        lines.append(f"要約: {_clip(abstract, 500)}")
    indep = _independent_claims(meta, body)
    if indep:
        lines.append(f"独立請求項（{len(indep)} 件。最大 3 件）:")
        lines += [f"- {_clip(c, CLAIM_CHARS)}" for c in indep[:3]]
    return "\n".join(lines)[:TEXT_MAX]


async def get(number: str, *, consumer: str) -> tuple[str, dict]:
    """番号で取る（無ければ取り込む）。(モデルへ返す文, 記録)。"""
    record = {"name": GET_NAME, "number": str(number)[:40]}
    num = await asyncio.to_thread(_number_of, str(number))
    if not num:
        return "公開番号の形ではありません（例: US6285999B1・JP2020123456A）。語で探すなら patent_search を使ってください。", {**record, "error": "bad_number"}
    doc = await asyncio.to_thread(_read, num, consumer)
    fetched = False
    if doc is None:
        if offline.external_research_blocked():
            return "秘密の会話なので外のサイト（Google Patents）へは取りに行きません。", {**record, "error": "confidential"}
        try:
            records = await asyncio.to_thread(sources.fetch, "gpatents", num, 1)
            if not records or "取得できません" in records[0]["title"]:
                return f"{num} を Google Patents から取得できませんでした（{(records[0]['body'] if records else '')[:80]}）。取れなかったことを伝えてください。", {**record, "error": "fetch_failed"}
            await sources.ingest(records)
        except Exception as exc:  # noqa: BLE001 - 取得の失敗は文にして返す
            logger.warning("特許の取得に失敗しました: %s", exc)
            return f"{num} の取得に失敗しました（{type(exc).__name__}）。取れなかったことを伝えてください。", {**record, "error": type(exc).__name__}
        fetched = True
        doc = await asyncio.to_thread(_read, num, consumer)
    if doc is None or doc.get("protected"):
        return "この特許は守る資料のため、このモデルへは渡せません。", {**record, "error": "protected"}
    return render(num, doc), {**record, "number": num, "count": 1, "fetched": fetched}


def _check_query(query: str) -> str:
    """外へ出す前の検査（patents/egress.check）。止めるなら理由の文、通れば空。"""
    from app.patents import egress

    try:
        egress.check(query, None)
    except egress.QueryBlocked as blocked:
        detail = blocked.detail()
        return f"{detail['message']} 未公開の文章をそのまま検索語にせず、公開されている技術用語に言い換えてください。"
    return ""


def _row(hit: dict, consumer: str) -> str:
    doc = _read(hit["number"], consumer)
    biblio = (doc or {}).get("meta", {}).get("biblio") or {}
    owner = "、".join((biblio.get("applicants") or [])[:2])
    return f"- {hit['number']} {hit['title'] or '（題名なし）'}" + (f" / {owner}" if owner else "") + (" [取り込み済み]" if doc else "")


async def search(query: str, *, approved: bool, consumer: str) -> tuple[str, dict]:
    """語で探す。承認と守りを通ったときだけ外の検索へ送る。"""
    query = str(query or "").strip()[:200]
    record = {"name": SEARCH_NAME, "query_chars": len(query), "approved": bool(approved)}
    if not query:
        return "query が空です。検索語を指定してください。", {**record, "error": "empty"}
    if offline.external_research_blocked():
        return "秘密の会話なので、外の特許検索へは語を送りません。", {**record, "error": "confidential"}
    refusal = await asyncio.to_thread(_check_query, query)      # 案件の写しは、承認を求める前に止める（押させても送れないため）
    if refusal:
        return refusal, {**record, "error": "blocked"}
    if not approved:
        return (f"この検索語は外の検索サービスへ送られます: 「{query}」。利用者に確認し、承認を得てから approved=true で呼び直してください。"
                "利用者の案件・アイデア・未公開の内容に関わる語は送らないでください。"), {**record, "error": "approval_required"}
    try:
        hits = await asyncio.to_thread(sources.search_hits, query, MAX_ROWS)
    except Exception as exc:  # noqa: BLE001 - 検索の失敗は文にして返す
        logger.warning("特許の検索に失敗しました: %s", exc)
        return f"特許の検索に失敗しました（{type(exc).__name__}）。検索できなかったことを伝えてください。", {**record, "error": type(exc).__name__}
    if not hits:
        return "該当する特許は見つかりませんでした。語を変えてみてください。", {**record, "count": 0}
    rows = [await asyncio.to_thread(_row, h, consumer) for h in hits[:MAX_ROWS]]
    return f"{len(hits)} 件（最大 {MAX_ROWS} 行）。中身は patent_get に番号を渡して読む。\n" + "\n".join(rows), {**record, "count": len(hits)}
