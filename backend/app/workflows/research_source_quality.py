"""Deep Research の資料の質の印と、独立した出典の数。

- 質の印: primary（一次資料: 公式・論文・規格団体・メーカー・リポジトリ）/ secondary（報道・解説・Q&A）/ low（まとめサイト・SEO・
  匿名・宣伝調）。URL とタイトルだけで決める（LLM を呼ばない）。根拠を選ぶとき、一次を先に・低を後ろにする。
- 重要な結論（要約・結論の章）の文は、独立した 2 つ以上の出典（別の組織＝別のドメイン）を求める。単独のものには印を付ける。
"""
from __future__ import annotations

import re
from urllib.parse import urlsplit

PRIMARY_HOSTS = (
    "arxiv.org", "doi.org", "nature.com", "science.org", "sciencedirect.com", "springer.com", "ieee.org", "acm.org", "wiley.com",
    "pubmed.ncbi.nlm.nih.gov", "ncbi.nlm.nih.gov", "europepmc.org", "openalex.org", "semanticscholar.org", "aclanthology.org", "openreview.net",
    "iso.org", "iec.ch", "ietf.org", "w3.org", "etsi.org", "3gpp.org", "nist.gov", "jisc.go.jp", "pmc.ncbi.nlm.nih.gov",
    "github.com", "gitlab.com", "huggingface.co", "kernel.org", "python.org", "rust-lang.org", "mozilla.org",
    "edgar", "sec.gov", "patents.google.com", "patentsview.org", "uspto.gov", "wipo.int", "jpo.go.jp",
)
PRIMARY_LABELS = ("docs", "developer", "developers", "documentation", "support", "research", "engineering")
PRIMARY_TLD = (".gov", ".edu", ".go.jp", ".ac.jp", ".ac.uk", ".gov.uk", ".int")
LOW_HOSTS = ("medium.com", "quora.com", "pinterest.com", "linkedin.com", "slideshare.net", "scribd.com", "wikihow.com", "ehow.com",
             "answers.com", "ranker.com", "buzzfeed.com", "dev.to", "hackernoon.com")
LOW_TITLE = re.compile(r"(top\s*\d+|best\s+\w+.*\b(20\d\d|for)\b|\d+\s+best|ultimate guide|ランキング|おすすめ\d*選|徹底比較|まとめ|"
                       r"sponsored|advertorial|affiliate|PR\b|【PR】|buy now|discount|coupon)", re.I)
LOW_URL = re.compile(r"(/affiliate|/sponsored|[?&]utm_|/listicle|/top-\d+|/best-)", re.I)


def _host(url: str) -> str:
    return (urlsplit(str(url or "")).hostname or "").lower().removeprefix("www.")


def registrable(host: str) -> str:
    """組織の単位のドメイン（末尾 2 ラベル。co.jp など 2 段の公開サフィックスは 3 ラベル）。独立性の判定用の近似。"""
    parts = host.split(".")
    if len(parts) >= 3 and parts[-2] in {"co", "com", "ac", "go", "or", "ne", "org", "gov", "edu"} and len(parts[-1]) == 2:
        return ".".join(parts[-3:])
    return ".".join(parts[-2:]) if len(parts) >= 2 else host


def classify(source: dict) -> str:
    host = _host(source.get("url", ""))
    provider = str(source.get("source") or "").casefold()
    title = str(source.get("title") or "")
    if provider.startswith(("github", "local", "rag", "patent", "arxiv", "openalex", "crossref", "semanticscholar", "europepmc", "dblp", "doaj")) \
            or source.get("kind") == "paper":
        return "primary"
    if not host:
        return "secondary"
    if any(host == h or host.endswith("." + h) for h in LOW_HOSTS) or LOW_URL.search(str(source.get("url") or "")):
        return "low"
    if any(host == h or host.endswith("." + h) for h in PRIMARY_HOSTS) or host.endswith(PRIMARY_TLD) \
            or host.split(".")[0] in PRIMARY_LABELS:
        return "primary"
    if LOW_TITLE.search(title):
        return "low"
    return "secondary"


def apply_quality(sources: list[dict]) -> dict:
    counts = {"primary": 0, "secondary": 0, "low": 0}
    for source in sources:
        tier = classify(source)
        source["quality"] = tier
        counts[tier] += 1
    return counts


_KEY_SECTION = re.compile(r"サマリー|要約|結論|Summary|Conclusion", re.I)
_CITE = re.compile(r"\[(\d{1,3})\]")
SINGLE_MARK = "〔単独の出典〕"


def mark_single_source(report: str, sources: list[dict]) -> tuple[str, list[dict]]:
    """要約・結論の章で、引用先が独立した 1 組織だけの文に印を付ける。返り値は (本文, [{sentence, cited}])。
    引用の無い文・出典の番号が範囲外の文は見ない（印を付けるのは出典があって単独のときだけ。推測で足さない）。"""
    out_lines, flagged, in_key = [], [], False
    for line in report.split("\n"):
        if line.startswith("#"):
            in_key = bool(_KEY_SECTION.search(line))
            out_lines.append(line)
            continue
        if not in_key or not line.strip():
            out_lines.append(line)
            continue
        parts = re.split(r"(?<=。)", line)
        for i, part in enumerate(parts):
            nums = sorted({int(n) for n in _CITE.findall(part) if 1 <= int(n) <= len(sources)})
            if not nums or SINGLE_MARK in part:
                continue
            orgs = {registrable(_host(sources[n - 1].get("url", ""))) or f"#{n}" for n in nums}
            if len(orgs) == 1:
                body = part.rstrip()
                tail = part[len(body):]
                parts[i] = body + SINGLE_MARK + tail
                flagged.append({"sentence": _CITE.sub("", part).strip()[:160], "cited": nums})
        out_lines.append("".join(parts))
    return "\n".join(out_lines), flagged
