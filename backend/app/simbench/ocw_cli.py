"""./deck.sh ocw plan|push（大学の公開講座の写し→ Noesis の engineering・種類 lecture。docs/PLAN-sim-knowledge.md「S3 の道具」）"""
from __future__ import annotations

import argparse
import json
import sys

from app.news import hub_link

from . import ocw_push
from .noesis_push import PushError


def _common(p: argparse.ArgumentParser) -> None:
    p.add_argument("--source", choices=list(ocw_push.SOURCES), default="tudelft", help="写しの出どころ（tudelft＝既定・mit）")
    p.add_argument("--course", action="append", help="講座の slug（複数可）")
    p.add_argument("--from-tier", type=int, choices=[1, 2, 3], default=1, help="この段から（既定 1）")
    p.add_argument("--limit-courses", type=int, help="先頭からこの数の講座だけ")
    p.add_argument("--ocr", action="store_true", help="文字の取れない PDF を手元の VLM で読んで入れる（既定は切＝数えて送らない。GPU を使う・夜に流す）")
    p.add_argument("--ocr-device", choices=("gpu", "cpu"), default="gpu", help="--ocr の読み方。gpu＝今のゲートウェイの VLM（既定）／cpu＝GPU を使わず CPU だけ（PaddleOCR-VL・nice 10・回の間だけ起動）")
    p.add_argument("--ocr-max-docs", type=int, help="--ocr で新しく VLM を使う PDF の数の上限（覚えたページだけの PDF は数えない）")
    p.add_argument("--ocr-max-pages", type=int, default=60, help="1 PDF で読むページの上限（既定 60）")
    p.add_argument("--ocr-page-timeout", type=float, default=240.0, help="1 ページの秒の上限（既定 240）")
    p.add_argument("--full", action="store_true", help="Noesis に入っている文書も全部読み直して送る（既定は目録で入っている ident を飛ばす。PDF や道具の版が変わったとき）")
    p.add_argument("--jobs", type=int, default=2, help="PDF の文字の取り出しの並列数（既定 2）")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="deck.sh ocw")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("plan", help="送らずに、段ごと・講座ごとの文書の数・文字なしの PDF の数・合計の文字数を出す")
    _common(p)
    p = sub.add_parser("push", help="講座を段の順に Noesis へ送る（何度流しても同じ。止まったら同じ命令を流し直す）")
    _common(p)
    p.add_argument("--dry-run", action="store_true", help="通信せず、文書を作って形を検査するだけ")
    a = ap.parse_args(argv)
    kw = dict(courses=a.course, from_tier=a.from_tier, limit=a.limit_courses, jobs=max(1, a.jobs), source=a.source,
              ocr=ocw_push.OcrOptions(max_pages=max(1, a.ocr_max_pages), page_timeout=a.ocr_page_timeout, max_docs=a.ocr_max_docs, device=a.ocr_device) if a.ocr else None)
    try:
        if a.cmd == "plan":
            known = None if a.full else ocw_push.load_ingested(a.source)
            rep = ocw_push.plan(known=known, **kw)
            for c in rep["courses"]:
                print(f"第{c['tier']}段 {c['slug']:62} 文書 {c['docs']:3}（PDF {c['pdf_docs']:3}）文字なし {c['no_text']:2} 読めない {c['unreadable']:2} PDF以外 {c['non_pdf']:2} 重複 {c['duplicates']:2} 送らない {c['no_license'] + c['skipped']:2} 飛ばした {c['already']:3} 文字 {c['chars']:>9,}")
            print(json.dumps({k: rep[k] for k in ("tiers", "total", "missing", "extra")}, ensure_ascii=False, indent=2))
            return 0
        report = ocw_push.push(dry_run=a.dry_run, full=a.full, **kw)
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 1 if report["documents"]["failed"] else 0
    except (KeyError, ValueError, OSError, PushError, hub_link.HubError, RuntimeError) as exc:
        print(f"エラー: {getattr(exc, 'message', None) or exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
