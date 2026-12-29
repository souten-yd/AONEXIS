"""1 ページの取得（W1: HTTP）。Deep Research・Workflow・公開データの取得・Patent の調査が同じ `collect` を使う。

- 接続は egress（解決した IP にそのまま接続）。リダイレクトは各段で同じ検査を通して最大 MAX_REDIRECTS 段。
- 応答の大きさに上限。`timeout` は 1 ページ全体の締め切り（リダイレクト・robots・API・PDF・ブラウザを含む）。
- HTML・PDF の読みは extract（別プロセスの worker）。PDF が読めないときと、表の桁をそろえる取り込みは pdf_ingest。
- 読む前に、リダイレクトの各段でも robots.txt の関所（robots.check）を通る。断られたら `robots_denied`（設定で変えられる）。
- 失敗は例外にせず `status` で返す（blocked / timeout / empty / security_rejected / http_error / too_large /
  unsupported / captcha / robots_denied）。呼び出し側は status を見て扱いを決める。
- 応答の形は docs/PLAN-web-collector.md §2（設計案 §7）に合わせる。
"""
from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import hashlib
import logging
import re
from urllib.parse import urljoin, urlsplit

import httpx

from app.security.offline import ExternalResearchBlocked
from app.web_collector import egress, extract, robots

logger = logging.getLogger("control_deck.web_collector.fetch")

MAX_BYTES = 20 * 1024 * 1024
MAX_REDIRECTS = 5
TIMEOUT_S = 30
PDF_MAX_PAGES = 80
UA = "Mozilla/5.0 (X11; Linux x86_64) ControlDeck-WebCollector/1.0"
# ロボット確認のページ。普通のページも reCAPTCHA・Cloudflare の script を持つので、部品の名前だけでは決めない
_CHALLENGE = re.compile(r"just a moment|(?:verifying|checking) (?:your browser|you are (?:a )?human|if the site connection)|attention required"
                        r"|verify (?:that )?you(?:'re| are) (?:not a (?:ro)?bot|(?:a )?human)|making sure you(?:'re| are) not a bot|are you a (?:robot|human)|prove your humanity"
                        r"|access denied|enable javascript and cookies|cookies must be enabled|unusual traffic"
                        r"|ロボットではありません|ボットで(?:は)?ないこと|人間であることを", re.I)
_CHALLENGE_PAGE = re.compile(r"_cf_chl_opt|cf-chl-|cf_captcha_kind|px-captcha|captcha-delivery\.com|anubis_challenge", re.I)   # 確認のページだけに出る部品
_CAPTCHA_PART = re.compile(r"captcha|challenge-platform|cf-turnstile", re.I)
_CHALLENGE_CHARS = 1500      # 確認のページの文字はこれより少ない（本文のある記事の中の言葉では当てない）


def is_challenge(html: str, text: str, title: str = "") -> bool:
    """ロボット確認のページか（回避はしない。本文として通さず、普通のページを誤って捨てないための判定）。text は見えている文字。"""
    size = len(" ".join(text.split()))
    if size >= _CHALLENGE_CHARS:
        return False
    return bool(_CHALLENGE.search(f"{title}\n{text[:600]}") or _CHALLENGE_PAGE.search(html[:200_000])
                or size < 200 and _CAPTCHA_PART.search(html[:200_000]))


_HIDDEN = re.compile(r"<(script|style|template|noscript)\b", re.I)
_CLOSING = {tag: re.compile(rf"</{tag}\s*>", re.I) for tag in ("script", "style", "template", "noscript")}


def visible_text(html: str) -> str:
    """script・style とタグを除いた文字（ロボット確認の判定用。本文の抽出は extract）。
    イベントループの上で動くので、閉じていない印が何万個続いても、文字数に比例した時間で終わる作りにする。"""
    out, at, unclosed = [], 0, set()
    while hit := _HIDDEN.search(html, at):
        tag = hit.group(1).lower()
        end = None if tag in unclosed else _CLOSING[tag].search(html, hit.end())
        if end is None:      # 閉じる印がもう無い。次からは探さない
            unclosed.add(tag)
            out.append(html[at:hit.end()])
            at = hit.end()
        else:
            out += [html[at:hit.start()], " "]
            at = end.end()
    return re.sub(r"<[^<>]*>", " ", "".join([*out, html[at:]]))


_META_CHARSET = re.compile(rb"""<meta[^>]+charset\s*=\s*["']?([A-Za-z0-9_\-]+)""", re.I)
_META = re.compile(r"""<meta\s[^<>]{0,300}?(?:name|property)\s*=\s*["']([^"'<>]{1,200})["'][^<>]{0,300}?content\s*=\s*["']([^"']*)["']""", re.I)
# 書誌のメタデータ（Highwire Press の citation_*・Dublin Core の DC.*・Open Graph）。Google Patents・Google Scholar に載る論文・
# J-STAGE・arXiv などが持つ。本文に出ない出願人・発明者・著者・DOI がここにある（2026-11-21 本番の評価: Google Patents の
# 出願人・発明者は本文に無く、meta の DC.contributor にだけあった）。
_BIBLIO_KEYS = {
    "citation_title": "題名", "dc.title": "題名", "citation_patent_publication_number": "公開番号",
    "citation_patent_application_number": "出願番号", "citation_patent_number": "特許番号", "citation_author": "著者",
    "dc.contributor": "出願人・発明者", "citation_publisher": "発行者", "citation_journal_title": "掲載誌",
    "citation_publication_date": "発行日", "citation_date": "日付", "dc.date": "日付", "citation_doi": "DOI",
    "citation_pdf_url": "PDF", "dc.type": "種類", "article:published_time": "公開日時", "og:site_name": "サイト",
}


def biblio(html: str) -> dict[str, list[str]]:
    """head の meta から書誌を拾う（同じ名前は出た順に並べ、重複を除く）。"""
    import html as htmllib

    out: dict[str, list[str]] = {}
    for name, content in _META.findall(html[:300000]):
        label = _BIBLIO_KEYS.get(name.strip().casefold())
        value = " ".join(htmllib.unescape(content).split())[:300]
        if label and value and value not in out.setdefault(label, []):
            out[label].append(value)
    # 種別記号の付いた番号（US6285999B1）は meta に無く <title> にある。質問は種別記号付きで書かれやすいので足す
    if "patent" in [v.casefold() for v in out.get("種類", [])]:
        title_tag = re.search(r"<title[^<>]*>([^<]{0,300})", html[:300000], re.I)
        for number in _PATENT_NO.findall(title_tag.group(1) if title_tag else ""):
            if number not in out.setdefault("公開番号", []):
                out["公開番号"].insert(0, number)
    # DC.contributor は発明者と出願人（権利者）が混ざる。法人の印で分ける（2026-11-21 本番の評価: 「出願人は？」に答えられなかった）
    mixed = out.pop("出願人・発明者", [])
    if mixed:
        orgs = [v for v in mixed if _ORG.search(v)]
        people = [v for v in mixed if v not in orgs]
        if orgs:
            out["出願人・権利者（法人）"] = orgs
        if people:
            out["発明者・著者"] = people
    return {k: v[:30] for k, v in out.items() if v}


_PATENT_NO = re.compile(r"\b([A-Z]{2}\d{4,12}[A-Z]\d?)\b")
_ORG = re.compile(r"株式会社|有限会社|合同会社|大学|研究所|機構|法人|\b(?:Inc|Corp|Corporation|Co|Ltd|LLC|GmbH|AG|SA|BV|NV|"
                  r"PLC|KK|Limited|University|Universit[aäé]t?|Institute|Foundation|Laboratories|Labs|Company)\b\.?", re.I)


def biblio_block(data: dict[str, list[str]]) -> str:
    """書誌を本文の先頭に置く Markdown（RAG で出願人・日付も見つかるように）。"""
    if not data:
        return ""
    lines = []
    for label, values in data.items():
        if label == "PDF":
            continue
        if label in ("公開番号", "出願番号", "特許番号"):
            # meta は "US:6285999" "JP:2026116114:A" の形。質問は "US6285999B1" "特開2026-116114" と書くので、詰めた形も並べる
            values = [*values, *[v.replace(":", "").replace("/", "").replace(",", "") for v in values]]
        lines.append(f"- {label}: {'、'.join(dict.fromkeys(values))}")
    if not lines:
        return ""
    # 見出しに番号と題名を入れる。見出しは分けた断片の先頭（パンくず）に付くので、「US6285999B1 の出願人は？」のように
    # 番号で聞かれたとき、ほかの文献の書誌より上に来る（2026-11-21 本番の評価で、番号の無い見出しだと別の文献の書誌が先に出た）
    number = next((v.replace(":", "").replace("/", "").replace(",", "") for key in ("公開番号", "特許番号", "出願番号")
                   for v in data.get(key, [])), "")
    title = (data.get("題名") or [""])[0]
    name = " ".join(x for x in (number, title[:80]) if x)
    return f"## 書誌（{name}）\n\n" + "\n".join(lines) if name else "## 書誌（ページのメタデータ）\n\n" + "\n".join(lines)


_CANONICAL = re.compile(r"""<link\s[^<>]{0,300}?rel=["']?canonical["']?[^<>]{0,300}?href=["']([^"'<>]+)["']""", re.I)


def _now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def _page(url: str, status: str, **fields) -> dict:
    base = {"url": url, "final_url": url, "canonical_url": "", "status": status, "fetch_method": "http",
            "http_status": 0, "title": "", "content_type": "", "markdown": "", "language": "", "links": [],
            "metadata": {}, "biblio": {}, "content_sha256": "", "fetched_at": _now(), "warnings": [], "extractor": "", "error": ""}
    base.update(fields)
    return base


def _decode(content: bytes, content_type: str) -> str:
    """本文を文字にする。文字コードは、先頭の印（BOM）→ 応答の申告 → HTML の申告 → 中身から推す順。"""
    charset = ""
    match = re.search(r"charset=[\"']?([\w\-]+)", content_type or "", re.I)
    if content[:2] in (b"\xff\xfe", b"\xfe\xff"):
        charset = "utf-16"
    elif match:
        charset = match.group(1)
    else:
        meta = _META_CHARSET.search(content[:4096])
        if meta:
            charset = meta.group(1).decode("ascii", "ignore")
        elif b"\x1b$B" in content:
            charset = "iso2022_jp"
    for candidate in filter(None, (charset, "utf-8")):
        with contextlib.suppress(LookupError, UnicodeDecodeError):
            return content.decode(candidate)
    return _japanese(content) or content.decode("utf-8", errors="replace")


_EUC_USUAL = frozenset({0xA1, 0xA3, 0xA4, 0xA5, *range(0xB0, 0xD0)})       # 記号・英数字・かな・よく使う漢字（第 1 水準）の 1 バイト目
_VOICED = re.compile(rb"[\xb3\xb6-\xc4\xca-\xce]\xde|[\xca-\xce]\xdf")     # 半角カナの濁音・半濁音


def _japanese(content: bytes) -> str:
    """申告の無い Shift_JIS・EUC-JP を見分けて読む。どちらとも言えなければ空（半角カナの並びに化けた物を、本文として返さない）。
    Shift_JIS のかな・漢字は 0x81〜0x9F のバイトを必ず含み、それがあると EUC-JP としては読めない。紛れるのは、半角カナだけの Shift_JIS と、
    0xA1〜0xDF だけで書ける短い EUC-JP の表（「容量,型番,電圧」など）で、そこは濁点とよく使う漢字の割合で決める。"""
    kana_only = not re.search(rb"[\x80-\xa0\xe0-\xff]", content)
    pairs = re.findall(rb"[\xa1-\xfe]{2}", content[:65536])
    usual = sum(pair[0] in _EUC_USUAL for pair in pairs)
    with contextlib.suppress(UnicodeDecodeError):
        text = content.decode("euc-jp")
        if usual == len(pairs) >= 4 and not _VOICED.search(content) if kana_only else usual >= len(pairs) * 0.9:
            return text
    if kana_only or re.search(rb"[\x81-\x9f]", content):
        with contextlib.suppress(UnicodeDecodeError):
            return content.decode("cp932")
    return ""


async def _pdf_text(content: bytes, limit_chars: int, layout: bool = False) -> tuple[str, str]:
    """PDF の (本文, 読んだ物)。時間のかかる OCR はしない。

    調査は文字だけあればよいので、pypdfium2 を別プロセスで使う（2026-12-25 の実測: 14 件で 8〜13 秒 → 0.5〜0.7 秒）。
    読めない・文字が無いときと、知識への取り込み（layout。表の桁をそろえる）は、知識の取り込みと同じ pdf_ingest。"""
    if not layout:
        try:
            text = await extract.pdf_text(content, max_pages=PDF_MAX_PAGES, limit_chars=limit_chars)
            if text.strip():
                return text, "pypdfium2"
        except (RuntimeError, OSError) as exc:
            logger.info("PDF を pdf_ingest で読み直します: %s", exc)
    from app.knowledge import pdf_ingest

    text, _ = await pdf_ingest.extract_text(content, max_pages=PDF_MAX_PAGES, ocr=False)
    return text[:limit_chars], "pdftotext"


async def collect(url: str, *, mode: str = "article", timeout: float = TIMEOUT_S, max_bytes: int = MAX_BYTES,
                  policy: egress.Policy | None = None, limit_chars: int = 2_000_000,
                  keep_html: bool = False, render: str = "never", data_api: bool = True, pdf_layout: bool = False,
                  stop_at_pdf: bool = False, include_body_url: bool = False) -> dict:
    """公開の URL を 1 つ取得して本文を取り出す。`timeout` 秒で必ず返る（1 ページ全体の締め切り）。

    render: "never"（静的な HTTP だけ）/ "auto"（静的で足りず、JavaScript が要ると判定したら、機能「Web 収集のブラウザ」が
    有効なときだけブラウザへ。初期 JSON に本文があればブラウザを使わずそこから取る）。
    pdf_layout: PDF の表の桁をそろえて読む（知識への取り込み用。遅い）。
    stop_at_pdf: 中身が PDF なら、先頭だけで止めて status "pdf" を返す（原本を save.save_url で取る呼び出し側が、ページの判定に使う）。"""
    seen: dict = {"url": url, "http_observations": []}            # 締め切りで止めたときに返す、そこまでの結果
    try:
        async with asyncio.timeout(timeout) as clock:
            page = await _collect(url, mode, timeout, max_bytes, policy or egress.DEFAULT_POLICY, limit_chars, render, data_api,
                                  pdf_layout, seen, clock, stop_at_pdf)
    except TimeoutError:
        page = seen.get("page")
        if page is None:
            page = _page(url, "timeout", final_url=seen["url"], error=f"{timeout:g} 秒で読み終わりません")
        else:
            page = {**page, "warnings": [*page["warnings"], f"ブラウザの描画が {timeout:g} 秒に間に合わず、静的な取得の結果です"]}
    if include_body_url:
        page["_http_observations"] = tuple(seen["http_observations"])
    if not include_body_url:
        page.pop("body_url", None)
        page.pop("_entity_sha256", None)
        page.pop("_acquisition_path", None)
        page.pop("_entity_format", None)
    html = page.pop("_html", "")
    if keep_html and html:
        page["html"] = html
    return page


async def _collect(url: str, mode: str, timeout: float, max_bytes: int, policy: egress.Policy, limit_chars: int, render: str,
                   data_api: bool, pdf_layout: bool, seen: dict, clock: asyncio.Timeout, stop_at_pdf: bool = False) -> dict:
    try:
        parts = urlsplit(url)
        good = parts.scheme in ("http", "https") and parts.hostname and parts.port != 0      # ポートが数でなければ ValueError
    except ValueError:
        good = False
    if not good:
        return _page(url, "security_rejected", error="http(s) の公開 URL だけを取得します")
    pre_warnings: list[str] = []
    if data_api:
        from app.web_collector import data_api as api

        async def own_turn(seconds: float) -> None:
            """こちらが決めた間隔（Google Patents は 10 秒おき）の順番待ち。相手の遅さではないので、締め切りに数えない。"""
            clock.reschedule((clock.when() or 0) + seconds)
            await asyncio.sleep(seconds)

        try:
            got = await api.fetch(url, policy=policy, timeout=min(timeout, 25), limit_chars=limit_chars, wait=own_turn)
        except ExternalResearchBlocked as exc:
            return _page(url, "security_rejected", error=str(exc))
        if got is not None and got["status"] == "success":
            return _page(url, "success", fetch_method="data_api", http_status=200, content_type="application/json",
                         title=got["title"], markdown=got["markdown"], links=got["links"], language=got["language"],
                         metadata=got["metadata"], warnings=got["warnings"], extractor=got["extractor"],
                         content_sha256=hashlib.sha256(got["markdown"].encode()).hexdigest(),
                         canonical_url=url)
        if got is not None and got["status"] != "fallback":   # 403/429・内部アドレスなどは止める（別経路で取り直さない）
            return _page(url, "blocked" if got["status"] == "blocked" else got["status"], fetch_method="data_api",
                         http_status=got.get("http_status", 0), error=got["error"])
        if got is not None:
            pre_warnings.append(f"公開 API では取れませんでした（HTML で取ります）: {got['error']}"[:300])
    current = url
    try:
        async with egress.guarded_client(timeout=timeout, policy=policy,
                                         headers={"User-Agent": UA, "Accept": "text/html,application/xhtml+xml,application/pdf;q=0.9,*/*;q=0.5",
                                                  "Accept-Language": "ja,en;q=0.8"}) as client:
            for _hop in range(MAX_REDIRECTS + 1):
                if urlsplit(current).scheme not in ("http", "https"):
                    return _page(url, "security_rejected", final_url=current, error="http(s) 以外へのリダイレクト")
                allowed, reason = await robots.check(current, policy=policy)
                if not allowed:
                    return _page(url, "robots_denied", final_url=current, error=reason)
                async with client.stream("GET", current) as response:
                    seen["http_observations"].append((current, response.status_code))
                    nxt = egress.redirect_target(current, response)
                    if nxt is not None:
                        current = seen["url"] = nxt
                        continue
                    content_type = response.headers.get("content-type", "").casefold()
                    declared = int(response.headers.get("content-length") or 0)
                    if declared > max_bytes and not stop_at_pdf:
                        return _page(url, "too_large", final_url=current, http_status=response.status_code,
                                     content_type=content_type, error=f"{declared} バイト")
                    chunks, size = [], 0
                    async for chunk in response.aiter_bytes():
                        size += len(chunk)
                        if size > max_bytes:
                            return _page(url, "too_large", final_url=current, http_status=response.status_code,
                                         content_type=content_type, error=f"{max_bytes} バイトを超えました")
                        chunks.append(chunk)
                        if stop_at_pdf and response.status_code < 400 and size - len(chunk) < 1024 and (
                                b"%PDF-" in (head := b"".join(chunks)[:1024]) and head.lstrip()[:1] != b"<"):
                            return _page(url, "pdf", final_url=current, http_status=response.status_code, content_type=content_type)
                    content = b"".join(chunks)
                    status_code = response.status_code
                    mitigated = response.headers.get("cf-mitigated", "") == "challenge"
                    break
            else:
                return _page(url, "http_error", final_url=current, error="リダイレクトが多すぎます")
    except egress.EgressRejected as exc:
        return _page(url, "security_rejected", final_url=current, error=str(exc))
    except ExternalResearchBlocked as exc:  # オフライン調査（取得の前に止まった）
        return _page(url, "security_rejected", final_url=current, error=str(exc))
    except httpx.TimeoutException:
        return _page(url, "timeout", final_url=current, error=f"{timeout:g} 秒で応答がありません")
    except httpx.ConnectError as exc:      # robots.txt を見に行く所でも、ページを取る所でも同じ
        return _page(url, "http_error", final_url=current, error=egress.down_reason(current, exc))
    except (httpx.InvalidURL, ValueError):      # 移動先の形がおかしい
        return _page(url, "http_error", error="URL の形が正しくありません")
    except (httpx.HTTPError, OSError) as exc:
        return _page(url, "http_error", final_url=current, error=f"{type(exc).__name__}: {exc}"[:300])

    digest = hashlib.sha256(content).hexdigest()
    base = {"final_url": current, "body_url": current, "http_status": status_code, "content_type": content_type, "content_sha256": digest, "_entity_sha256": digest, "_acquisition_path": "http",
            "_entity_format": "pdf" if content.startswith(b"%PDF-") else "unknown"}
    if status_code >= 400:
        snippet = _decode(content[:200_000], content_type) if content else ""
        if status_code in (403, 429, 503) and (mitigated or is_challenge(snippet, visible_text(snippet))):
            return _page(url, "captcha", **base, error=f"HTTP {status_code}（ロボット確認。回避しません）")
        return _page(url, "blocked" if status_code in (401, 403, 429) else "http_error", **base,
                     error=f"HTTP {status_code}")
    if "pdf" in content_type or current.casefold().endswith(".pdf") or content[:5] == b"%PDF-":
        try:
            text, reader = await _pdf_text(content, limit_chars, pdf_layout)
        except Exception as exc:  # noqa: BLE001 - 壊れた PDF
            return _page(url, "empty", **base, error=f"PDF を読めません: {exc}"[:300])
        return _page(url, "success" if text.strip() else "empty", **base, markdown=text, extractor=reader)
    if content_type and "html" not in content_type and not content_type.startswith("text/"):
        return _page(url, "unsupported", **base, error=f"本文として扱えない種類: {content_type}")
    html = _decode(content, content_type)
    if "html" not in content_type and "<html" not in html[:2000].casefold():
        return _page(url, "success" if html.strip() else "empty", **base, markdown=html[:limit_chars], extractor="text")
    result = await extract.extract(html, current, mode)
    if mitigated or is_challenge(html, result["markdown"] or visible_text(html[:200_000]), result.get("title", "")):
        return _page(url, "captcha", **base, title=result.get("title", ""), error="ロボット確認のページ（回避しません）")
    canonical = _CANONICAL.search(html[:200000])
    page = _page(url, "success" if result["markdown"].strip() else "empty", **base,
                 canonical_url=urljoin(current, canonical.group(1)) if canonical else "",
                 title=result.get("title", ""), markdown=result["markdown"][:limit_chars],
                 language=result.get("metadata", {}).get("language", ""), links=result.get("links", []),
                 metadata=result.get("metadata", {}), biblio=biblio(html), warnings=result.get("warnings", []),
                 extractor=result.get("extractor", ""), _html=html)
    page["warnings"] = [*pre_warnings, *page["warnings"]]
    if render == "auto" and page["status"] in ("success", "empty"):
        seen["page"] = page
        page = await _maybe_render(page, html, mode, policy, limit_chars, clock)
    return page


_closing: set[asyncio.Task] = set()     # 締め切りの後、裏で Chrome を片付けている描画
RENDER_MIN_S = 5                        # 残りがこれより短ければ、Chrome を起動しても間に合わない


async def _render(url: str, policy: egress.Policy, timeout_s: float) -> dict:
    """browser.render。締め切りで取り消されたら、Chrome の片付け（最大で十数秒）は裏で続けて、すぐ返る。"""
    from app.web_collector import browser

    task = asyncio.create_task(browser.render(url, policy=policy, timeout_s=timeout_s))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        _closing.add(task)
        task.add_done_callback(lambda t: (_closing.discard(t), t.cancelled() or t.exception()))
        task.cancel()
        raise


async def _maybe_render(page: dict, html: str, mode: str, policy: egress.Policy, limit_chars: int, clock: asyncio.Timeout) -> dict:
    """静的な取得で足りないときの段階: 初期 JSON → ブラウザ。止める条件（robots 拒否・403/429・CAPTCHA・ログイン）は回避せず、
    その状態を返す。ブラウザを起動できないなど環境の問題は、静的な結果に警告を足して返す（失敗にしない）。"""
    from app.web_collector import browser, js_detect

    verdict = js_detect.assess(html, page["markdown"])
    page["js_check"] = verdict.as_dict()
    if verdict.json_text:
        text = (page["markdown"].strip() + "\n\n" + verdict.json_text).strip()
        return {**page, "status": "success", "markdown": text[:limit_chars], "fetch_method": "data_api", "_acquisition_path": "embedded_json",
                "warnings": [*page["warnings"], f"初期 JSON（{verdict.json_source}）から本文を取りました（ブラウザは使っていません）"]}
    if not verdict.needs_js:
        return page
    if not await asyncio.to_thread(browser.is_enabled):
        return {**page, "warnings": [*page["warnings"], "JavaScript が要るページですが、機能「Web 収集のブラウザ」が使えません"]}
    left = (clock.when() or 0) - asyncio.get_running_loop().time()
    if left < RENDER_MIN_S:
        return {**page, "warnings": [*page["warnings"], "JavaScript が要るページですが、ブラウザで開く時間が残っていません"]}
    try:
        out = await _render(page["final_url"], policy, min(left, 30))
    except ExternalResearchBlocked as exc:
        return {**page, "status": "security_rejected", "error": str(exc)}
    except browser.BrowserError as exc:
        return {**page, "warnings": [*page["warnings"], f"ブラウザを使えませんでした: {exc}"]}
    stats = out.get("stats") or {}
    if out["status"] in ("blocked", "captcha", "login_required", "robots_denied", "security_rejected"):
        return {**page, "status": out["status"], "error": out["error"], "browser": stats}
    if out["status"] != "success":
        return {**page, "warnings": [*page["warnings"], f"ブラウザでも取れませんでした（{out['status']}: {out['error']}）"], "browser": stats}
    result = await extract.extract(out["html"], out["final_url"], mode)
    if len(result["markdown"].strip()) <= len(page["markdown"].strip()):
        return {**page, "warnings": [*page["warnings"], "ブラウザで開いても本文は増えませんでした"], "browser": stats}
    return {**page, "status": "success", "fetch_method": "browser", "_entity_sha256": None, "_entity_format": None, "_acquisition_path": "browser", "body_url": out["final_url"], "markdown": result["markdown"][:limit_chars],
            "title": result.get("title") or page["title"], "links": result.get("links", []) or page["links"],
            "metadata": result.get("metadata", {}) or page["metadata"], "extractor": result.get("extractor", ""),
            "warnings": [*page["warnings"], *(out.get("warnings") or []), "ブラウザで描画して取りました"],
            "browser": stats, "_html": out["html"]}
