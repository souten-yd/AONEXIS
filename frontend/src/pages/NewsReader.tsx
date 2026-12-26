import { Fragment, useEffect, useRef, useState, type ReactNode } from "react";
import { Link, useParams } from "react-router-dom";
import { DEFAULT_PREFS, relativeTime, useNewsItems, useNewsPrefs, useReader, useReaderAction, type NewsItem, type ReaderBlock, type ReaderPage } from "../api/news";
import { ArticleLink } from "../features/news/ArticleLink";
import { usePc } from "../features/lux/pc";
import "../features/news/news-desk.css";
import { newsRootProps } from "../features/news/newsTheme";
import "../styles/news.css";
import { prefersReducedMotion } from "../lib/motion";
import { OriginalLine, TranslateButton, useTranslation } from "../features/news/Translate";

/** ニュースリーダー（/news/read/<記事の id>）。上から 要約 → 元の記事のリンク → 本文（英語なら日本語の訳）。
 *  取り出した本文をすぐ出し、要約と訳ができた段落から順に差し替える（2026-11-24 利用者の要望）。 */
const PHASES: Record<string, string> = {
  fetching: "本文を取り出しています…", queued: "CPU の LLM の順番を待っています（起動に少しかかります）…",
  summarizing: "要約を作っています…", translating: "訳しています…",
};

/** **太字** と `コード` だけを描く（外から来た文は平文。リンクや HTML は作らない）。 */
function inline(text: string): ReactNode {
  return text.split(/(\*\*[^*]+\*\*|`[^`]+`)/g).map((part, i) => {
    if (part.startsWith("**") && part.endsWith("**") && part.length > 4) return <strong key={i}>{part.slice(2, -2)}</strong>;
    if (part.startsWith("`") && part.endsWith("`") && part.length > 2) return <code key={i}>{part.slice(1, -1)}</code>;
    return <Fragment key={i}>{part}</Fragment>;
  });
}

function Block({ block, showSrc, anchor }: { block: ReaderBlock; showSrc: boolean; anchor?: string }) {
  const translatable = block.ja !== undefined;
  const pending = translatable && block.ja === null && !block.fail;
  const text = translatable && block.ja ? block.ja : block.src;
  const cls = pending ? "nr-pending" : undefined;
  const state = pending ? "pending" : block.ja ? "done" : block.fail ? "fail" : "plain";
  const body = (value: string): ReactNode => {
    if (block.t === "h") return null;
    if (block.t === "ul") return <ul>{value.split("\n").map((line, i) => <li key={i}>{inline(line)}</li>)}</ul>;
    if (block.t === "q") return <blockquote>{inline(value)}</blockquote>;
    return <p>{inline(value)}</p>;
  };
  if (block.t === "img") return <figure className="nr-fig"><img src={block.src} alt={block.alt ?? ""} loading="lazy" referrerPolicy="no-referrer" /></figure>;
  if (block.t === "code") return <pre className="nr-code"><code>{block.src}</code></pre>;
  if (block.t === "table") return <pre className="nr-code">{block.src}</pre>;
  const Heading = `h${Math.min(Math.max((block.level ?? 2) + 1, 2), 5)}` as "h2";
  return (
    <div id={anchor} className={`nr-block ${cls ?? ""}`} data-state={state} data-testid="reader-block">
      {block.t === "h" ? <Heading className="nr-h">{inline(text)}</Heading> : body(text)}
      {showSrc && translatable && block.ja && <div className="nr-src">{block.t === "h" ? block.src : body(block.src)}</div>}
      {block.fail && <p className="nr-note">この段落は訳せませんでした（原文のまま）。</p>}
    </div>
  );
}

function Summary({ page, retry }: { page: ReaderPage; retry: () => void }) {
  const lines = page.summary ? page.summary.split(/\n+/).filter(Boolean) : [];
  return (
    <section className="nr-summary" aria-labelledby="nr-sum-h" data-testid="reader-summary">
      <h2 id="nr-sum-h" className="nr-label">要約</h2>
      {lines.length > 0 ? lines.map((line, i) => <p key={i}>{line}</p>)
        : page.llm_error ? <p className="nr-muted">要約を作れませんでした: {page.llm_error} <button type="button" className="nw-btn" onClick={retry}>もう一度</button></p>
        : <p className="nr-muted" aria-live="polite">{(page.working && PHASES[page.phase]) || PHASES.summarizing}</p>}
    </section>
  );
}

const KIND_LABEL: Record<string, string> = { news: "ニュース", release: "更新", model: "モデル", forum: "フォーラム", paper: "論文", event: "催し", video: "動画" };

/** PC の脇の列の、記事の短い一覧（題と出どころ・時刻）。 */
function SideList({ title, items, testid }: { title: string; items: NewsItem[]; testid: string }) {
  if (items.length === 0) return null;
  return (
    <section className="nrd-sec" data-testid={testid}>
      <h2 className="nr-label">{title}</h2>
      <ul className="nrd-list">
        {items.map((it) => (
          <li key={it.id}>
            <ArticleLink item={it} className="nrd-link">
              {it.image_url && <img className="nrd-thumb" src={it.image_url} alt="" loading="lazy" referrerPolicy="no-referrer" onError={(e) => { e.currentTarget.style.display = "none"; }} />}
              <span className="nrd-text"><strong>{it.title_ja || it.title}</strong><span>{it.source} · {relativeTime(it.published_at)}</span></span>
            </ArticleLink>
          </li>
        ))}
      </ul>
    </section>
  );
}

/** PC（1360px〜）の脇: 出どころと、同じ話題・同じ出どころの記事。新着の一覧（いまある API）から選ぶ。記事の中身は増やさない。 */
function ReaderSide({ page }: { page: ReaderPage }) {
  const latest = useNewsItems({ view: "latest", kinds: "", q: "", date: "", topic: "", source: "" });
  const all = (latest.data?.pages ?? []).flatMap((p) => p.items);
  const self = all.find((it) => it.id === page.item.id);
  const others = all.filter((it) => it.id !== page.item.id);
  const topics = self?.topics ?? [];
  const sameTopic = topics.length ? others.filter((it) => it.topics.some((t) => topics.includes(t))).slice(0, 5) : [];
  const taken = new Set(sameTopic.map((it) => it.id));
  const sameSource = others.filter((it) => it.source === page.item.source && !taken.has(it.id)).slice(0, 4);
  for (const it of sameSource) taken.add(it.id);
  const rest = others.filter((it) => !taken.has(it.id)).slice(0, Math.max(3, 8 - taken.size));
  const published = page.item.published_at ? new Date(page.item.published_at).toLocaleString("ja-JP", { year: "numeric", month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit" }) : "—";
  return (
    <aside className="nrd-side" aria-label="この記事の文脈" data-testid="reader-side">
      <section className="nrd-sec" data-testid="reader-source">
        <h2 className="nr-label">出どころ</h2>
        <dl className="nrd-dl">
          <dt>ソース</dt><dd>{page.item.source}</dd>
          {page.domain && <><dt>サイト</dt><dd>{page.domain}</dd></>}
          <dt>公開</dt><dd>{published}</dd>
          <dt>種類</dt><dd>{KIND_LABEL[page.item.kind] ?? page.item.kind}</dd>
          <dt>言語</dt><dd>{page.lang === "ja" ? "日本語" : page.lang ? `${page.lang}（日本語に訳して表示）` : "—"}</dd>
          {page.lang !== "ja" && page.progress.total > 0 && <><dt>訳</dt><dd>{page.progress.done}/{page.progress.total} 段落</dd></>}
        </dl>
        {topics.length > 0 && (
          <p className="nrd-topics">{topics.map((t) => <Link key={t} to={`/news?topic=${encodeURIComponent(t)}`} >{t}</Link>)}</p>
        )}
      </section>
      <SideList title="同じ話題" items={sameTopic} testid="reader-same-topic" />
      <SideList title={`${page.item.source} から`} items={sameSource} testid="reader-same-source" />
      <SideList title="ほかの新着" items={rest} testid="reader-latest" />
    </aside>
  );
}

/** PC の左の柱: 見出しの目次（見出しのある記事だけ）。押すとその見出しへ。 */
function ReaderToc({ page }: { page: ReaderPage }) {
  const heads = page.blocks.map((b, i) => ({ b, i })).filter(({ b }) => b.t === "h");
  if (heads.length < 2) return <div className="nrd-toc" aria-hidden />;
  return (
    <nav className="nrd-toc" aria-label="目次" data-testid="reader-toc">
      <h2 className="nr-label">目次</h2>
      <ol>
        {heads.map(({ b, i }) => (
          <li key={i} data-level={b.level ?? 2}>
            <button type="button" onClick={() => document.getElementById(`nr-h-${i}`)?.scrollIntoView({ behavior: prefersReducedMotion() ? "auto" : "smooth", block: "start" })}>{b.ja || b.src}</button>
          </li>
        ))}
      </ol>
    </nav>
  );
}

export default function NewsReaderPage() {
  const id = Number(useParams().id);
  const pc = usePc();
  const prefs = (useNewsPrefs().data ?? DEFAULT_PREFS).display;
  const query = useReader(id);
  const more = useReaderAction(id, "more");
  const retry = useReaderAction(id, "retry");
  const [showSrc, setShowSrc] = useState(false);
  const page = query.data;
  const tTitle = useTranslation(page?.item?.title ?? "", page?.item?.id, "title");
  // 一番上へ戻るボタン: 左上の「← ニュース」が見えている間は出さない（2026-11-24 利用者の要望）。
  // 画面の外側の入れ物が縦に流れても window が流れても効くよう、見えるかどうかは IntersectionObserver で見る
  const topRef = useRef<HTMLDivElement | null>(null);
  const [barVisible, setBarVisible] = useState(true);
  const ready = page?.status === "ready" || page?.status === "fetching";
  useEffect(() => {
    const el = topRef.current;
    if (!el || typeof IntersectionObserver === "undefined") return;
    const io = new IntersectionObserver(([entry]) => setBarVisible(entry.isIntersecting), { threshold: 0 });
    io.observe(el);
    return () => io.disconnect();
  }, [ready]);
  // 本文を取り出せなかった記事は、失敗の画面を挟まず元の記事へ移る（同じタブ。新しいタブは iPhone で止められる。2026-11-24 利用者の要望）
  const jumpTo = page?.status === "failed" && /^https?:\/\//.test(page.source_url) ? page.source_url : "";
  useEffect(() => { if (jumpTo) window.location.replace(jumpTo); }, [jumpTo]);
  const root = newsRootProps(prefs);
  const back = <Link to="/news" className="nw-btn" data-testid="reader-back">← ニュース</Link>;
  if (query.isError || !Number.isFinite(id)) {
    return <div {...root}><div className="nr"><p>{back}</p><p role="alert">記事を読み込めませんでした。</p></div></div>;
  }
  if (!page) return <div {...root}><div className="nr"><p>{back}</p><p className="nr-muted">読み込んでいます…</p></div></div>;
  if (page.status === "failed") {
    return <div {...root}><div className="nr"><p className="nr-muted" role="status" data-testid="reader-redirecting">元の記事へ移動しています…</p>{!jumpTo && <p>{back}</p>}</div></div>;
  }
  const item = page.item;
  const translating = page.lang !== "ja" && page.progress.total > 0;
  const finished = page.progress.done >= page.progress.total;
  const generated = item.image_url?.startsWith("/api/v1/news/images/");
  const article = (
      <article className="nr" data-testid="reader" data-status={page.status}>
        <div className="nr-bar" ref={topRef}>{back}</div>
        <p className="nr-meta"><span>{item.source}</span><span>· {relativeTime(item.published_at)}</span></p>
        <h1 className="nr-title" data-testid="reader-title">{tTitle.tr?.ja ?? item.title}<TranslateButton state={tTitle} /></h1>
        {tTitle.tr && <OriginalLine text={item.title} tr={tTitle.tr} />}
        {item.image_url && <figure className="nr-hero"><img src={item.image_url} alt="" referrerPolicy="no-referrer" />{generated && <span className="nw-ai-mark">AI 生成のイメージ</span>}</figure>}

        <Summary page={page} retry={() => retry.mutate()} />

        {/* アドレスの全文は出さず、元の記事を開くボタンだけ（2026-11-24 利用者の要望） */}
        <p className="nr-origin" data-testid="reader-origin">
          <a href={page.source_url} target="_blank" rel="noopener noreferrer" className="nw-btn on" data-testid="reader-open-original">元の記事を開く ↗</a>
        </p>

        {page.status === "fetching" && <p className="nr-muted" aria-live="polite" data-testid="reader-fetching">{PHASES.fetching}</p>}
        {page.status === "ready" && (
          <>
            <div className="nr-tools">
              {translating && <span className="nr-progress" role="status" data-testid="reader-progress">訳 {page.progress.done}/{page.progress.total}{page.working && !finished ? "…" : ""}</span>}
              {page.lang === "ja" && <span className="nr-muted">日本語の記事なので、そのまま表示しています。</span>}
              {translating && <label className="nr-toggle"><input type="checkbox" checked={showSrc} onChange={(e) => setShowSrc(e.target.checked)} /> 原文も表示</label>}
              {page.working && page.phase === "queued" && <span className="nr-muted">{PHASES.queued}</span>}
            </div>
            {page.llm_error && translating && !finished && (
              <p className="nr-muted" role="status">訳が止まりました: {page.llm_error} <button type="button" className="nw-btn" onClick={() => retry.mutate()}>続きから訳す</button></p>
            )}
            <div className="nr-body" data-testid="reader-body">
              {page.blocks.map((block, i) => <Block key={i} block={block} showSrc={showSrc} anchor={block.t === "h" ? `nr-h-${i}` : undefined} />)}
            </div>
            {page.remaining > 0 && finished && !page.working && (
              <p><button type="button" className="nw-btn on" data-testid="reader-more" disabled={more.isPending} onClick={() => more.mutate()}>続きを訳す（残り {page.remaining} 段落）</button></p>
            )}
          </>
        )}
      </article>
  );
  return (
    <div {...root} data-reader-layout={pc ? "desk" : "stack"}>
      {pc ? (
        <div className="nrd" data-testid="reader-desk">
          <ReaderToc page={page} />
          {article}
          <ReaderSide page={page} />
        </div>
      ) : article}
      {!barVisible && (
        <button type="button" className="nr-top" aria-label="一番上へ戻る" title="一番上へ戻る" data-testid="reader-top"
          onClick={() => topRef.current?.scrollIntoView({ behavior: prefersReducedMotion() ? "auto" : "smooth", block: "start" })}>
          <svg viewBox="0 0 24 24" width="22" height="22" aria-hidden="true"><path d="M12 5l-7 7m7-7l7 7M12 5v14" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round" /></svg>
        </button>
      )}
    </div>
  );
}
