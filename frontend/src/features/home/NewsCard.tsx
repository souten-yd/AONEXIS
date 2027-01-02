/** ⑥ ニュース（文字だけ）: テロップ（既存の実装そのまま）・今日のまとめ 1 行・先頭の見出し・続き 2〜3 件。画像は News で。 */
import { useMemo, useRef } from "react";
import { Link } from "react-router-dom";
import { selectNews, useHomeSummary } from "../../api/homeSummary";
import { DEFAULT_PREFS, relativeTime, useNewsAction, type NewsItem } from "../../api/news";
import { ArticleLink } from "../news/ArticleLink";
import { digestLines, digestSummary, NewsTelop } from "../news/NewsHomeCard";
import { newsRootProps } from "../news/newsTheme";
import { useMediaQuery } from "../../hooks/useMediaQuery";
import { HomeCard } from "./parts";
import { useFitCount } from "./useHomeLive";

const TONES = ["var(--cd-accent)", "var(--cd-ram)", "var(--cd-ok)", "var(--cd-fan)"];
const toneOf = (key: string) => TONES[[...key].reduce((s, c) => s + c.charCodeAt(0), 0) % TONES.length];

/** 見出し: 記事にすでに訳した題（title_ja）があればそれ、無ければ原題。訳したときは原題を title 属性に残す。 */
export function Headline({ item }: { item: NewsItem }) {
  const ja = item.title_ja?.trim();
  if (!ja || ja === item.title) return <>{item.title}</>;
  return <span title={item.title} data-original={item.title}>{ja}</span>;
}

export function NewsCard() {
  const { data, isLoading } = useHomeSummary(selectNews);
  const act = useNewsAction();
  const items = useMemo(() => (data?.items ?? []).filter((i) => !i.state.hide), [data]);
  const digest = useMemo(() => digestSummary([data?.digests.daily]), [data]);
  // 今週のまとめ（大画面の列だけ。要約にある物をそのまま）
  const week = useMemo(() => { const w = data?.digests.weekly; return w && w.body && !w.fallback ? digestLines(w.body) : []; }, [data]);
  const pc = useMediaQuery("(min-width: 768px)");      // PC: まとめを下に出すので、テロップは見出しを流す（同じ文を 2 行続けない）
  const [first, ...rest] = items;
  const rows = useRef<HTMLUListElement>(null);
  const fit = useFitCount(rows, 36, 0, 12, 0, rest.length > 0);      // PC の盤は高さに入るだけ（最大 8）。縦に流れる配置は CSS が 3 件までにする
  const open = (id: number) => act.mutate({ id, action: "open" });
  return (
    <HomeCard title="ニュース" titleId="h-news" to="/news" moreLabel="開く" index={5} className="hm-news" testId="home-news">
      {data && (
        <div {...newsRootProps({ ...DEFAULT_PREFS.display, design: "text" })} className="nw nwh"><NewsTelop prefer={pc && digest ? "headlines" : "digest"} pauseMs={2500} /></div>
      )}
      {digest && (
        <Link to="/news" className="hm-digest" data-testid="home-digest" aria-label={`${digest.label}: ${digest.lines.join(" ")}`}>
          <span className="hm-tag">{digest.label}</span><span className="hm-digest-t">{digest.lines.map((l, i) => <span key={i}>{i > 0 && <i> ・ </i>}{l}</span>)}</span>
        </Link>
      )}
      {first ? (
        <>
          <article className="hm-lead" data-testid="home-lead" style={{ "--c": toneOf(first.source_key || first.source) } as React.CSSProperties}>
            <span className="hm-lead-bar" />
            <div>
              <p className="hm-meta"><span className="hm-ch">{first.source}</span>{relativeTime(first.published_at)}</p>
              <h3><ArticleLink item={first} onOpen={() => open(first.id)}><Headline item={first} /></ArticleLink></h3>
            </div>
          </article>
          <ul className="hm-rows" data-testid="home-rows" ref={rows}>
            {rest.slice(0, fit).map((i, n) => (
              <li key={i.id} className={n >= 2 ? "hm-opt-h" : ""}>
                <span className="hm-cdot" style={{ "--c": toneOf(i.source_key || i.source) } as React.CSSProperties} />
                <span className="hm-r-t"><ArticleLink item={i} onOpen={() => open(i.id)}><Headline item={i} /></ArticleLink></span>
                <span className="hm-r-m num">{relativeTime(i.published_at)}</span>
              </li>
            ))}
          </ul>
          {week.length > 0 && (
            <Link to="/news" className="hm-digest week" data-testid="home-digest-week">
              <span className="hm-tag">今週のまとめ</span><span className="hm-digest-t">{week.map((l, i) => <span key={i}>{l}</span>)}</span>
            </Link>
          )}
        </>
      ) : isLoading ? <p className="hm-empty">読み込み中</p> : (
        <div className="hm-blank" data-testid="home-news-empty">
          <p className="hm-empty">まだ記事がありません。ニュースのページで取得できます。</p>
          {/* PC の盤だけ: 何が届くかと、次の一手 */}
          <div className="hm-blank-x">
            <ul><li>分野ごとの新しい見出し</li><li>今日のまとめ（日刊）と、流れるテロップ</li><li>Noesis とつなぐと、変化・食い違い・地図</li></ul>
            <Link to="/news" className="lx-btn">ニュースを開く</Link>
          </div>
        </div>
      )}
    </HomeCard>
  );
}
