"""ベンチマークと参照の実装の索引を、Noesis（第二の脳）へ送る共通部（docs/PLAN-sim-knowledge.md §6 の S2）。

決まり:
- 別の置き場・別の検索を作らない。書くのは Noesis の POST /knowledge/documents（入口 intake）だけ、概念への結びは POST /atlas/mentions だけ。
  通信は news/hub_link.call の 1 本（新しい外への道を作らない）。この部品は **送らない道（dry_run）** を既定の確認として持つ。
- 資料の扱いは判定シート（knowledge/policy_sheet.decide）の 1 部品を通す。ベンチマークの基準値（公開の事実と出典）・OSS の公開コードの索引は、
  公開の資料（種類 public_source）。判定が「公開・AI 利用可・Noesis へ送ってよい」でなければ、ここで止める（守る側に倒れる）。
- 何度送っても同じ: 文書は同じ ident で上書き（中身が同じなら Noesis は unchanged）、概念への言及は同じ（文書・チャンク・概念・役割）で 1 行。
  文書の中身に時刻や乱数を入れない（入れると毎回「更新」になる）。
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from typing import Any, Iterable

from app.knowledge import policy_sheet
from app.news import hub_link

VERSION = "sim-s2-v1"            # 概念への言及の版（Noesis の version は 16 文字まで）
CHUNK_CHARS = 2400               # 1 チャンクの目安（Noesis の上限は 8000）
MENTIONS_PER_POST = 400          # Noesis の 1 回の上限は 500
SOURCE_FACT = {"kind": "public_source", "shard": "general"}      # 判定シートへ渡す事実（board/pitfalls.py の MATERIAL と同じ種類）
NONCOMMERCIAL_FACT = {"kind": "public_source", "shard": "general", "noncommercial_open": True}      # 非営利の公開資料（公開講座）。判定は policy_sheet の c-noncommercial-open
IDENT_RE = re.compile(r"^[a-z][a-z0-9_]{1,19}:\S{1,300}$")      # Noesis の knowledge/intake.py の _GENERIC_IDENT と同じ形


class PushError(Exception):
    """送る前の検査・判定で止めるとき（終了コード 2）。"""


@dataclass
class Doc:
    """Noesis へ送る文書 1 件（POST /knowledge/documents の中身 + 概念の札）。"""
    payload: dict
    concepts: list[tuple[str, str]] = field(default_factory=list)      # 概念の札の組 (ja, en)（同じ概念の日英の名前。重複なし・順序は表のとおり。片方が空でもよい）

    @property
    def shard(self) -> str:
        return self.payload["shard"]

    @property
    def ident(self) -> str:
        return self.payload["ident"]


def public_policy(basis: str, extra: dict | None = None) -> dict:
    """判定シートを通して、Noesis の入口へ渡す policy を作る。公開・AI 利用可・Noesis 同期可でなければ PushError。"""
    d = policy_sheet.decide(policy_sheet.Facts(**SOURCE_FACT))
    if not d.public_for_noesis():
        raise PushError(f"判定シートが公開・AI 利用可と答えませんでした（理由: {', '.join(d.reasons)}）。送りません")
    return {"ai_use": d.ai_use, "store_fulltext": d.store_fulltext, "basis": " ".join(basis.split())[:300],
            "decision": {**d.to_policy(), **(extra or {})}}


def noncommercial_policy(basis: str, extra: dict | None = None) -> dict:
    """非営利に限って再利用できる公開資料（CC BY-NC-* の公開講座など）の policy。判定シートを通し、区分 public・ai_use local_only・
    本文を持てる・Noesis の公開の分野へ可・クラウドの LLM へ出さない、でなければ PushError（1 件も送らない）。"""
    d = policy_sheet.decide(policy_sheet.Facts(**NONCOMMERCIAL_FACT))
    if not d.public_local_only_for_noesis():
        raise PushError(f"判定シートが「公開・手元の LLM だけ・Noesis へ可」と答えませんでした（理由: {', '.join(d.reasons)}）。送りません")
    return {"ai_use": d.ai_use, "store_fulltext": d.store_fulltext, "basis": " ".join(basis.split())[:300],
            "decision": {**d.to_policy(), **(extra or {})}}


def chunk_lines(text: str, limit: int = CHUNK_CHARS, first_line: int = 1) -> list[tuple[str, int, int]]:
    """行の境界で分ける。戻りは (チャンクの本文, 始まりの行, 終わりの行)。1 行が limit を超えるときは文字数で切る（行番号は同じ）。空だけのチャンクは作らない。"""
    units: list[tuple[str, int]] = []
    for i, line in enumerate(text.split("\n"), first_line):
        for k in range(0, max(len(line), 1), limit):
            units.append((line[k:k + limit], i))
    out: list[tuple[str, int, int]] = []
    buf: list[str] = []
    size = start = last = 0
    for piece, i in units:
        if buf and size + len(piece) + 1 > limit:
            out.append(("\n".join(buf), start, last))
            buf, size = [], 0
        if not buf:
            start = i
        buf.append(piece)
        size += len(piece) + 1
        last = i
    if buf:
        out.append(("\n".join(buf), start, last))
    return [(t, a, b) for t, a, b in out if t.strip()]


def concept_names(*groups: Iterable[str]) -> list[str]:
    seen: dict[str, None] = {}
    for g in groups:
        for n in g:
            n = " ".join(str(n).split())
            if n and n not in seen:
                seen[n] = None
    return list(seen)


def concept_pairs(*groups: tuple[Iterable[str], Iterable[str]]) -> list[tuple[str, str]]:
    """(ja の並び, en の並び) の組を、ja[i] と en[i] の対にして並べる（空白をそろえ、同じ対は 1 つ）。長さが違えば PushError（対がずれると別の概念に訳が付く）。"""
    seen: dict[tuple[str, str], None] = {}
    for ja, en in groups:
        ja, en = list(ja), list(en)
        if len(ja) != len(en):
            raise PushError(f"概念の札の ja と en の長さが違います（{len(ja)} と {len(en)}）: {ja[:2]}")
        for j, e in zip(ja, en):
            pair = (" ".join(str(j).split()), " ".join(str(e).split()))
            if pair[0] or pair[1]:
                seen[pair] = None
    return list(seen)


def names_of(docs: list["Doc"]) -> list[str]:
    return concept_names(*([j, e] for d in docs for j, e in d.concepts))


def check_docs(docs: list[Doc]) -> None:
    """送る前の形の検査（Noesis の入口と同じ制限）。1 件でも違えば PushError（途中まで送って止まらないよう、送る前に全件を見る）。"""
    seen: set[tuple[str, str]] = set()
    for d in docs:
        p = d.payload
        if not IDENT_RE.match(p["ident"]):
            raise PushError(f"識別子の形が Noesis の入口に通りません: {p['ident']}")
        if (p["shard"], p["ident"]) in seen:
            raise PushError(f"識別子が重複しています: {p['ident']}")
        seen.add((p["shard"], p["ident"]))
        if not p.get("chunks"):
            raise PushError(f"チャンクがありません: {p['ident']}")
        if len(p["abstract"]) > 6000 or len(p["title"]) > 400:
            raise PushError(f"題・要旨が長すぎます: {p['ident']}")


def _errmsg(exc: Exception) -> str:
    return getattr(exc, "message", None) or str(exc)


RETRY_WAITS = (5.0, 20.0, 60.0)      # つながらない・ハブの 5xx のときに待つ秒（3 回までやり直す）


def _post_document(payload: dict, sleep=time.sleep) -> dict:
    """1 件を送る。つながらない（status 0）・ハブの 5xx のときだけ、間を置いてやり直す（中身は同じ ident なので、やり直しても増えない）。
    2026-12-13: MIT OCW の取り込み（数時間）が、QNAP の Noesis の一瞬の無応答（ReadError）で 2 回止まった。4xx（形・鍵・分野）はやり直さない。"""
    for wait in (*RETRY_WAITS, None):
        try:
            return hub_link.call("POST", "/knowledge/documents", json_body=payload, timeout=120)
        except hub_link.HubError as exc:
            if wait is None or not (exc.status == 0 or exc.status >= 500):
                raise
            sleep(wait)
    raise AssertionError("unreachable")


def send_documents(docs: list[Doc]) -> dict:
    """文書を 1 件ずつ POST /knowledge/documents へ。最初の 1 件が通らないときは止める（分野が無い・鍵が足りない）。一瞬の無応答はやり直す（_post_document）。"""
    res = {"created": 0, "updated": 0, "unchanged": 0, "failed": []}
    for n, d in enumerate(docs):
        try:
            r = _post_document(d.payload)
        except hub_link.HubError as exc:
            if n == 0:
                raise PushError(f"最初の文書を Noesis が受けませんでした: {_errmsg(exc)}") from exc
            res["failed"].append({"ident": d.ident, "error": _errmsg(exc)})
            continue
        if r.get("unchanged"):
            res["unchanged"] += 1
        elif r.get("created"):
            res["created"] += 1
        else:
            res["updated"] += 1
    return res


def resolve_concepts(names: list[str], *, lookup: bool = True) -> tuple[dict[str, tuple[int, str] | None], dict]:
    """名前 → 概念の辞書（Wikipedia 由来の concept_dict）の同名の概念 (id, 当たり方 title|alias)。無ければ None。旧字体・表記ゆれの寄せは Noesis。"""
    hits: dict[str, tuple[int, str] | None] = {}
    lookup_failed = 0
    for n in names:
        found = None
        if lookup:
            try:
                got = hub_link.call("GET", "/atlas/concepts/lookup", params={"name": n, "limit": 3}, timeout=30).get("matches") or []
            except hub_link.HubError:
                lookup_failed += 1
                got = []
            best = next((m for m in got if m.get("via") == "title"), got[0] if got else None)
            if best and isinstance(best.get("id"), int):
                found = (best["id"], str(best.get("via") or "title"))
        hits[n] = found
    return hits, {"lookup_failed": lookup_failed}


def pair_entity(pair: tuple[str, str], hits: dict[str, tuple[int, str] | None]) -> tuple[int | None, str]:
    """組の日英の両方で引いた結果から、結ぶ概念の id と当たり方を決める。日の題 → 英の題 → 日の別名 → 英の別名の順。当たらなければ (None, "")。"""
    cands = [(hits.get(n), n) for n in pair if n]
    for want in ("title", "alias"):
        for h, _n in cands:
            if h and h[1] == want:
                return h[0], want
    return None, ""


def mention_rows(doc: Doc, hits: dict[str, tuple[int, str] | None]) -> list[dict]:
    """文書 1 件の概念の札 → 言及の行（先頭のチャンク＝題・概念の札を持つチャンクに結ぶ。引用は付けない＝概念の札の定義には出さない）。
    1 つの組（ja・en）が 1 行: 名前＝ja（無ければ en）・aliases＝en（日英が同じ綴りなら無し）。辞書に当たればその概念の entity_id も付ける。
    Noesis は名前で見つからないとき別名でも既存の概念を探し、日英を 1 つの概念にそろえる。"""
    rows = []
    for ja, en in doc.concepts:
        name = ja or en
        aliases = [x for x in (en,) if x and x != name]
        row = {"doc_ident": doc.ident, "chunk_ord": 0, "concept": name[:200], "role": "mention", "quote": "", "basis": "tag", "confidence": 0.8, "review_status": "pending"}
        if aliases:
            row["aliases"] = aliases
        eid, _how = pair_entity((ja, en), hits)
        if eid:
            row["entity_id"] = eid
        rows.append(row)
    return rows


def link_concepts(docs: list[Doc], *, lookup: bool = True) -> dict:
    hits, stat = resolve_concepts(names_of(docs), lookup=lookup)
    pairs = list(dict.fromkeys(p for d in docs for p in d.concepts))
    how = [pair_entity(p, hits)[1] for p in pairs]
    stat |= {"pairs": len(pairs), "matched_title": how.count("title"), "matched_alias": how.count("alias"), "unmatched": how.count("")}
    created = updated = 0
    rejected: list[dict] = []
    by_shard: dict[str, list[dict]] = {}
    for d in docs:
        by_shard.setdefault(d.shard, []).extend(mention_rows(d, hits))
    for shard, rows in by_shard.items():
        for i in range(0, len(rows), MENTIONS_PER_POST):
            r = hub_link.call("POST", "/atlas/mentions", json_body={"shard": shard, "version": VERSION, "mentions": rows[i:i + MENTIONS_PER_POST]}, timeout=120)
            created += int(r.get("created") or 0)
            updated += int(r.get("updated") or 0)
            rejected += [{"shard": shard, **x} for x in r.get("rejected") or []]
    return {**stat, "mentions": sum(len(v) for v in by_shard.values()), "created": created, "updated": updated, "rejected": rejected}


def push(docs: list[Doc], *, dry_run: bool = False, link: bool = True, lookup: bool = True) -> dict:
    """文書を送り、概念へ結ぶ。dry_run は検査と数えだけ（通信しない）。"""
    check_docs(docs)
    by_shard: dict[str, int] = {}
    for d in docs:
        by_shard[d.shard] = by_shard.get(d.shard, 0) + 1
    report: dict[str, Any] = {"docs": len(docs), "by_shard": by_shard, "dry_run": dry_run}
    if dry_run:
        report["concept_pairs"] = len({p for d in docs for p in d.concepts})
        return report
    if not hub_link.ready():
        raise PushError("Noesis とつながっていません（設定の「Noesis」でつないでください）")
    report["documents"] = send_documents(docs)
    if link:
        report["concepts"] = link_concepts(docs, lookup=lookup)
    return report
