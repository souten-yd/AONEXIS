"""米国政府の公開規格の取得: FAA（Advisory Circular・Order）と DoD（ASSIST-QuickSearch、配布区分 A だけ）。

- 規約（2026-12-02 に公式を確認。判定は knowledge/standards_license.py の faa・dod）:
  * faa.gov: robots.txt は /search/・/admin/ などだけ禁止（/documentLibrary/・/regulations_policies/ は可）。連邦政府の著作物は
    著作権の対象でない（17 U.S.C. 105）。一覧（document.list?q=）→ 詳細（document.information）→ PDF（documentLibrary）の順で取る。
  * quicksearch.dla.mil（ASSIST-QuickSearch）: robots.txt は無い（404）。「公開情報であり配布・複製してよい」（qsPrivacy.aspx）。
    ログイン無し。検索（qsSearch の POST）→ 詳細（qsDocDetails）→ ImageRedirector → WMX → /Transient/*.pdf。
    詳細の改訂履歴の「Dist Stmt」が A のものだけ取る。B〜F・不明・輸出管理の印のあるものは取らない。
- 守ること: 出口は egress（解決した IP に接続・各リダイレクトを検査）・許可ホストだけ・同じサイトへ 10 秒以上あける
  （1 分 6 回以下）・403/429 は止めて回避しない・robots の確認（faa.gov）・PDF は %PDF で始まるものだけ。
- 取得物は PDF のバイト列と書誌（番号・題名・改訂・発行日・状態・配布区分・説明）。取り込みは knowledge/public_standards.py。
"""
from __future__ import annotations

import asyncio
import html
import re
import threading
import time
from dataclasses import dataclass, field
from urllib.parse import urlencode, urljoin, urlsplit

import httpx

from app.web_collector import egress

FAA_HOST = "www.faa.gov"
ASSIST_HOST = "quicksearch.dla.mil"
ALLOWED_HOSTS = frozenset({FAA_HOST, ASSIST_HOST})
MIN_INTERVAL_S = 10.0           # 同じサイトへ 1 分 6 回以下
HTML_MAX = 8 * 1024 * 1024
PDF_MAX = 100 * 1024 * 1024
MAX_REDIRECTS = 5
UA = "Mozilla/5.0 (X11; Linux x86_64) ControlDeck-WebCollector/1.0"
FAA_LISTS = {"ac": "/regulations_policies/advisory_circulars/index.cfm/go/document.list/",
             "order": "/regulations_policies/orders_notices/index.cfm/go/document.list/"}
FAA_DETAIL = {"ac": "/regulations_policies/advisory_circulars/index.cfm/go/document.information/documentID/{id}",
              "order": "/regulations_policies/orders_notices/index.cfm/go/document.information/documentID/{id}"}


class PublicStandardError(RuntimeError):
    def __init__(self, message: str, *, stop: bool = False) -> None:
        super().__init__(message)
        self.stop = stop


@dataclass
class StdDoc:
    publisher: str                 # FAA / DoD
    source: str                    # faa / assist
    designation: str               # AC 20-115D / MIL-STD-810H
    title: str
    revision: str = ""
    issue_date: str = ""
    status: str = "current"        # current / superseded / withdrawn / unknown
    distribution: str = ""         # DoD の配布区分（FAA は空）
    description: str = ""          # 公式の説明・Scope（英語）
    source_url: str = ""
    pdf_url: str = ""
    pages: int | None = None
    pdf: bytes = b""
    extra: dict = field(default_factory=dict)


# ---- 通信（同じサイトへの間隔・許可ホスト・リダイレクトの各段の検査） ----

_gate = {"lock": threading.Lock(), "last": {}}


async def _wait_turn(host: str) -> None:
    with _gate["lock"]:
        slot = max(time.monotonic(), _gate["last"].get(host, 0.0) + MIN_INTERVAL_S)
        _gate["last"][host] = slot
    if slot > time.monotonic():
        await asyncio.sleep(slot - time.monotonic())


class Session:
    """1 回の取得の通信（Cookie を保つ。ASSIST のダウンロードは同じセッションで順に辿る）。"""

    def __init__(self, *, policy: egress.Policy = egress.DEFAULT_POLICY, timeout: float = 60, check_robots: bool = True) -> None:
        self._policy, self._check_robots = policy, check_robots
        self._client = egress.guarded_client(timeout=timeout, policy=policy, headers={"User-Agent": UA})
        self.requests = 0

    async def __aenter__(self) -> "Session":
        return self

    async def __aexit__(self, *exc) -> None:
        await self._client.aclose()

    async def get(self, url: str, *, max_bytes: int = HTML_MAX, data: dict | None = None, headers: dict | None = None) -> tuple[int, dict, bytes, str]:
        """(状態, ヘッダー, 本文, 最後の URL)。403/429 は止める。許可ホスト・https 以外へは出ない。"""
        current, method, body = url, "POST" if data is not None else "GET", urlencode(data).encode() if data is not None else None
        try:
            for _hop in range(MAX_REDIRECTS + 1):
                parts = urlsplit(current)
                if parts.scheme != "https" or (parts.hostname or "").lower() not in ALLOWED_HOSTS:
                    raise PublicStandardError(f"許可リスト外への移動を止めました: {parts.hostname}", stop=True)
                if self._check_robots and parts.hostname == FAA_HOST:
                    from app.web_collector import robots

                    ok, reason = await robots.check(current, policy=self._policy)
                    if not ok:
                        raise PublicStandardError(reason, stop=True)
                await _wait_turn(parts.hostname)
                self.requests += 1
                hdr = {"Accept": "*/*", **(headers or {})}
                if body is not None:
                    hdr["Content-Type"] = "application/x-www-form-urlencoded"
                async with self._client.stream(method, current, content=body, headers=hdr) as response:
                    nxt = egress.redirect_target(current, response)
                    if nxt is not None:
                        current, method, body = nxt, "GET", None
                        continue
                    if response.status_code in (403, 429):
                        raise PublicStandardError(f"{parts.hostname} が断りました HTTP {response.status_code}。回避しません", stop=True)
                    chunks, size = [], 0
                    async for chunk in response.aiter_bytes():
                        size += len(chunk)
                        if size > max_bytes:
                            raise PublicStandardError(f"応答が大きすぎます（{max_bytes // 1024 // 1024} MB 超）")
                        chunks.append(chunk)
                    return response.status_code, {k.lower(): v for k, v in response.headers.items()}, b"".join(chunks), current
            raise PublicStandardError("リダイレクトが多すぎます")
        except egress.EgressRejected as exc:
            raise PublicStandardError(str(exc), stop=True) from exc
        except httpx.TimeoutException as exc:
            raise PublicStandardError("応答がありません（時間切れ）") from exc
        except httpx.HTTPError as exc:
            raise PublicStandardError(f"{type(exc).__name__}: {exc}"[:200]) from exc


def _text(fragment: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", fragment))).strip()


def _pdf(body: bytes, what: str) -> bytes:
    if not body.startswith(b"%PDF"):
        raise PublicStandardError(f"{what} が PDF ではありません（ログインや別のページ）")
    return body


# ---- FAA ----

def parse_faa_list(page: str) -> list[dict]:
    """一覧の表（AC: 番号・題名・状態・担当・日付。Order: 種別・番号・題名・状態・担当・日付）。"""
    out = []
    for row in re.findall(r"<tr>(.*?)</tr>", page, flags=re.S):
        link = re.search(r'<a href="[^"]*documentID/(\d+)"[^>]*>(.*?)</a>', row, flags=re.S)
        if not link:
            continue
        cells = [_text(c) for c in re.findall(r"<td[^>]*>(.*?)</td>", row, flags=re.S)]
        idx = next((i for i, c in enumerate(re.findall(r"<td[^>]*>(.*?)</td>", row, flags=re.S)) if link.group(0) in c), 1)
        number = cells[idx - 1] if idx >= 1 else ""
        kind = cells[0] if idx >= 2 else "AC"
        desc = re.search(r'class="small lineClamp">\s*<p>(.*?)</p>', row, flags=re.S)
        out.append({"doc_id": link.group(1), "kind": kind, "number": number, "title": _text(link.group(2)),
                    "status": cells[idx + 1] if len(cells) > idx + 1 else "", "office": cells[idx + 2] if len(cells) > idx + 2 else "",
                    "date": cells[idx + 3] if len(cells) > idx + 3 else "", "description": _text(desc.group(1)) if desc else ""})
    return out


def parse_faa_detail(page: str, base: str) -> dict | None:
    m = re.search(r'<dl class="documentInfoList">(.*?)</dl>', page, flags=re.S)
    if not m:
        return None
    pairs = re.findall(r"<dt>(.*?)</dt>\s*<dd>(.*?)</dd>", m.group(1), flags=re.S)
    info = {_text(k): _text(v) for k, v in pairs}
    pdfs = [urljoin(base, href) for href in re.findall(r'href="([^"]+\.pdf)"', m.group(1), flags=re.I)]
    info["pdfs"] = pdfs
    return info


def faa_designation(kind: str, number: str) -> str:
    number = number.strip()
    return f"FAA Order {number}" if kind.lower().startswith(("order", "notice")) else f"AC {number}"


def faa_query_kind(query: str) -> tuple[str, str]:
    """検索語 → (ac|order, 一覧の q)。番号なら番号だけを渡す。"""
    q = query.strip()
    if re.match(r"(?i)^(faa\s+)?order\b", q):
        return "order", re.sub(r"(?i)^(faa\s+)?order\s*", "", q)
    if re.match(r"(?i)^ac\b", q):
        return "ac", re.sub(r"(?i)^ac\s*", "", q)
    return "ac", q


def _faa_status(raw: str) -> str:
    raw = raw.lower()
    return "current" if raw.startswith("active") else "withdrawn" if raw.startswith(("cancel", "inactive")) else "unknown"


def _split_rev(number: str) -> tuple[str, str]:
    m = re.match(r"^(.*\d)([A-Z])$", number.strip())
    return (m.group(1), m.group(2)) if m else (number.strip(), "")


async def faa_find(session: Session, query: str, limit: int) -> list[dict]:
    kind, q = faa_query_kind(query)
    url = f"https://{FAA_HOST}{FAA_LISTS[kind]}?{urlencode({'q': q})}"
    status, _h, body, _u = await session.get(url)
    if status >= 400:
        raise PublicStandardError(f"FAA の一覧が取れません HTTP {status}")
    rows = parse_faa_list(body.decode("utf-8", "replace"))
    for row in rows:
        row["list_kind"] = kind
    exact = re.fullmatch(r"\d{1,3}(?:\.\d+)?(?:/\d+)?-\d+(?:-\d+)?[A-Z]?|\d{3,4}\.\d+[A-Z]?", q.strip().upper())
    if exact:
        want = q.strip().upper()
        hit = [r for r in rows if r["number"].upper() == want]
        if not hit:      # 改訂の文字を省いた指定（AC 20-115）は、同じ番号の現行を選ぶ
            hit = [r for r in rows if _split_rev(r["number"].upper())[0] == want and _faa_status(r["status"]) == "current"]
        return hit[:1]
    return [r for r in rows if r["kind"].lower() in ("ac", "order") or kind == "ac"][:limit]


async def faa_document(session: Session, row: dict, *, with_pdf: bool = True) -> StdDoc:
    kind = row.get("list_kind", "ac")
    detail_url = f"https://{FAA_HOST}{FAA_DETAIL[kind].format(id=row['doc_id'])}"
    status, _h, body, final = await session.get(detail_url)
    if status >= 400:
        raise PublicStandardError(f"{faa_designation(row['kind'], row['number'])} の詳細が取れません HTTP {status}")
    info = parse_faa_detail(body.decode("utf-8", "replace"), final)
    if info is None or not info["pdfs"]:
        raise PublicStandardError(f"{faa_designation(row['kind'], row['number'])} に PDF がありません（Word・別の形式だけ）")
    pdf_url = info["pdfs"][0]
    if urlsplit(pdf_url).hostname != FAA_HOST:
        raise PublicStandardError(f"PDF が FAA の外にあります: {urlsplit(pdf_url).hostname}")
    number = info.get("Number", row["number"])
    revision = _split_rev(number)[1]
    doc = StdDoc("FAA", "faa", faa_designation(row["kind"], number), info.get("Title", row["title"]), revision,
                 info.get("Date issued", row["date"]), _faa_status(info.get("Status", row["status"])), "",
                 info.get("Description", row.get("description", "")), detail_url, pdf_url,
                 extra={"office": info.get("Office of Primary Responsibility", row.get("office", ""))})
    if with_pdf:
        code, _hd, data, _u = await session.get(pdf_url, max_bytes=PDF_MAX)
        if code >= 400:
            raise PublicStandardError(f"{doc.designation} の PDF が取れません HTTP {code}")
        doc.pdf = _pdf(data, doc.designation)
    return doc


# ---- DoD（ASSIST-QuickSearch） ----

_ASSIST = f"https://{ASSIST_HOST}"


def _hidden_fields(page: str) -> dict:
    fields = {}
    for m in re.finditer(r"<input\b([^>]*)>", page):
        attrs = m.group(1)
        name = re.search(r'name="([^"]+)"', attrs)
        kind = re.search(r'type="([^"]+)"', attrs)
        if not name or (kind and kind.group(1) in ("checkbox", "submit")):
            continue
        value = re.search(r'value="([^"]*)"', attrs)
        fields[name.group(1)] = html.unescape(value.group(1)) if value else ""
    for m in re.finditer(r'<select name="([^"]+)"[^>]*>(.*?)</select>', page, flags=re.S):
        sel = re.search(r'<option selected="selected" value="([^"]*)"', m.group(2)) or re.search(r'<option[^>]*value="([^"]*)"', m.group(2))
        fields[m.group(1)] = sel.group(1) if sel else ""
    return fields


def split_assist_id(doc_id: str) -> tuple[str, str]:
    """"MIL-STD-810H(1)" → ("MIL-STD-810", "H")。ASSIST は番号と改訂の英字を分けて持つ。"""
    text = re.sub(r"\(\d+\)$", "", doc_id.strip().upper())
    m = re.match(r"^(.*\d)([A-Z])$", text)
    return (m.group(1), m.group(2)) if m else (text, "")


def parse_assist_results(page: str) -> list[dict]:
    out, seen = [], set()
    for row in re.findall(r"<tr[^>]*>(.*?)</tr>", page, flags=re.S):
        m = re.search(r"qsDocDetails\.aspx\?ident_number=(\d+)", row)
        if not m or m.group(1) in seen:
            continue
        seen.add(m.group(1))
        cells = [_text(c) for c in re.findall(r"<td[^>]*>(.*?)</td>", row, flags=re.S)]
        # 列: Img | Document ID | Status | FSC/Area | Doc Date | Title
        if len(cells) >= 6:
            anchors = [_text(a) for a in re.findall(r"qsDocDetails\.aspx\?ident_number=\d+'[^>]*>(.*?)</a>", row, flags=re.S)]
            shown = re.sub(r"\s+", "", max(anchors, key=len)) if anchors else cells[1]
            out.append({"ident": m.group(1), "doc_id": shown, "status": cells[2], "fsc": cells[3], "date": cells[4], "title": cells[5]})
    return out


def parse_assist_details(page: str) -> dict | None:
    head = re.search(r"Document ID:\s*</[^>]+>\s*<[^>]+>\s*([^<]+)", page) or re.search(r"Document ID:.{0,200}?>([A-Z][A-Z0-9/.\-]+)<", page, flags=re.S)
    text = _text(re.sub(r"<script.*?</script>|<style.*?</style>", "", page, flags=re.S))
    mid = re.search(r"Document ID:\s*(\S+)", text)
    if not mid:
        return None
    title = re.search(r"Title:\s*(.*?)\s+Scope:", text)
    scope = re.search(r"Scope:\s*(.*?)\s+Status:", text)
    status = re.search(r"Status:\s*(\w+)", text)
    revisions = []
    for row in re.findall(r"<tr[^>]*>(.*?)</tr>", page, flags=re.S):
        tok = re.search(r"ImageRedirector\.aspx\?token=([0-9.]+)", row)
        if not tok:
            continue
        cells = [_text(c) for c in re.findall(r"<td[^>]*>(.*?)</td>", row, flags=re.S)]
        # 列: Media | Document Part Description | Dist Stmt | Document Date | Pages | Size
        if len(cells) >= 6:
            revisions.append({"token": tok.group(1), "part": cells[1], "dist": cells[2], "date": cells[3],
                              "pages": int(cells[4]) if cells[4].isdigit() else None, "size": cells[5]})
    return {"doc_id": mid.group(1), "title": title.group(1) if title else "", "scope": scope.group(1) if scope else "",
            "status": status.group(1) if status else "", "revisions": revisions, "head": head.group(1) if head else ""}


def _is_full_text(part: str) -> bool:
    return not re.search(r"(?i)notice", part) or "incorporated" in part.lower()


def _assist_rev_letter(part: str) -> str:
    m = re.match(r"(?i)^Revision\s+([A-Z]{1,2})\b", part.strip())
    return m.group(1).upper() if m else ""


def _assist_status(raw: str) -> str:
    raw = raw.lower()
    return "current" if raw.startswith("active") else "withdrawn" if raw.startswith(("cancel", "inactive")) else "unknown"


async def assist_search(session: Session, query: str, limit: int) -> list[dict]:
    """番号（MIL-STD-810H）か語（題名・キーワード・適用範囲）で探す。番号は英字の改訂を落として探す。"""
    q = query.strip()
    is_number = bool(re.match(r"(?i)^(MIL|DOD)-", q))
    status, _h, page, _u = await session.get(f"{_ASSIST}/qsSearch.aspx")
    if status >= 400:
        raise PublicStandardError(f"ASSIST の検索画面が取れません HTTP {status}")
    fields = _hidden_fields(page.decode("utf-8", "replace"))
    fields["GetFilteredButton"] = "Search"
    if is_number:
        fields["DocumentIDTextBox"] = split_assist_id(q)[0]
        fields["DropDownListStatus"] = ""
    else:
        fields["DocumentTitleKeyWords"] = q
        fields["DropDownListStatus"] = "1"       # Active
    status, _h, page, _u = await session.get(f"{_ASSIST}/qsSearch.aspx", data=fields)
    if status >= 400:
        raise PublicStandardError(f"ASSIST の検索が失敗しました HTTP {status}")
    rows = parse_assist_results(page.decode("utf-8", "replace"))
    if is_number:
        base = split_assist_id(q)[0]
        exact = [r for r in rows if split_assist_id(r["doc_id"])[0] == base]
        rows = exact or rows
    return rows[:limit]


async def assist_document(session: Session, ident: str, *, want_revision: str = "", with_pdf: bool = True) -> StdDoc:
    """詳細 → 配布区分 A の最新の版だけ取る。最新の版が A でなければ取らない（古い A の版で代えない）。"""
    url = f"{_ASSIST}/qsDocDetails.aspx?ident_number={ident}"
    status, _h, body, _u = await session.get(url)
    if status >= 400:
        raise PublicStandardError(f"ASSIST の詳細が取れません HTTP {status}")
    info = parse_assist_details(body.decode("utf-8", "replace"))
    if info is None or not info["revisions"]:
        raise PublicStandardError("ASSIST の詳細の形ではありません（文書の画像が無い）")
    # 通知（Notice - Validation・Cancellation・Change Notice）は 1〜数ページの追補で、規格の本体ではない。本体（Revision X・change incorporated）だけを選ぶ
    revs = sorted((r for r in info["revisions"] if _is_full_text(r["part"])), key=lambda r: _assist_date_key(r["date"]), reverse=True)
    if want_revision:
        revs = [r for r in revs if _assist_rev_letter(r["part"]) == want_revision.upper()] or revs
    if not revs:
        raise PublicStandardError("規格の本体（通知ではない版）が見つかりません")
    top = revs[0]
    base = info["doc_id"]
    letter = _assist_rev_letter(top["part"])
    designation = f"{base}{letter}" if letter and not base.upper().endswith(letter) else base
    if (top["dist"] or "").strip().upper() != "A":
        raise PublicStandardError(f"{designation} は配布区分 {top['dist'] or '不明'}（A＝公開だけを取る）。取りません", stop=False)
    doc = StdDoc("DoD", "assist", designation, info["title"], letter, _assist_date_iso(top["date"]), _assist_status(info["status"]),
                 "A", info["scope"], url, "", top["pages"], extra={"ident_number": ident, "revision_part": top["part"],
                                                                    "size": top["size"], "token": top["token"]})
    if with_pdf:
        doc.pdf, doc.pdf_url = await assist_download(session, top["token"], ident, designation)
    return doc


async def assist_download(session: Session, token: str, ident: str, designation: str) -> tuple[bytes, str]:
    """ImageRedirector（自動で次へ進む HTML）→ WMX → /Transient/*.pdf。"""
    status, _h, body, final = await session.get(f"{_ASSIST}/ImageRedirector.aspx?token={token}")
    if status >= 400:
        raise PublicStandardError(f"{designation} の画像の入口が取れません HTTP {status}")
    link = re.search(r'id="LinkButton"[^>]*>', body.decode("utf-8", "replace")) and re.search(
        r'<a href="([^"]*WMX/Default\.aspx\?token=[0-9]+)" id="LinkButton"', body.decode("utf-8", "replace"))
    if not link:
        raise PublicStandardError(f"{designation} の文書の画像へ進めません（ログインが要る・区分が違う可能性）")
    status, headers, data, final = await session.get(urljoin(final, html.unescape(link.group(1))), max_bytes=PDF_MAX)
    if status >= 400:
        raise PublicStandardError(f"{designation} の PDF が取れません HTTP {status}")
    return _pdf(data, designation), final


def _assist_date_key(text: str) -> str:
    return _assist_date_iso(text) or "0000-00-00"


def _assist_date_iso(text: str) -> str:
    m = re.match(r"(\d{1,2})-([A-Za-z]{3})-(\d{4})", (text or "").strip())
    if not m:
        return ""
    months = ["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"]
    try:
        return f"{m.group(3)}-{months.index(m.group(2).upper()) + 1:02d}-{int(m.group(1)):02d}"
    except ValueError:
        return ""
