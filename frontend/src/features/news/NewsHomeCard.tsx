import { memo, useEffect, useMemo } from "react";
import type { Digest, DigestsResponse, NewsItem } from "../../api/news";
import { Marquee } from "../../components/Marquee";
import { countRender } from "../../lib/debugFlags";
import { selectNews, useHomeSummary } from "../../api/homeSummary";
import "../../styles/news.css";


/** 今日の日付（YYYY-MM-DD・利用者の端末の時刻）。日刊のまとめの day と比べる。 */
const dayString = (offset = 0) => { const d = new Date(); d.setDate(d.getDate() + offset); return d.toLocaleDateString("en-CA"); };
const today = () => dayString(0);

const clean = (line: string) => line.replace(/^[-・*]\s*/, "").replace(/\s*\[\d{1,3}\]/g, "").trim();
const TOP3 = /^#{1,4}\s*今日の\s*3\s*行/;

/** まとめの本文の概要の行。「## 今日の 3 行」があればその箇条書き（最大 4 行）、無ければ（古い形）最初の見出しでない 3 行。 */
export function digestLines(body: string): string[] {
  const rows = body.split("\n").map((l) => l.trim());
  const at = rows.findIndex((l) => TOP3.test(l));
  let picked: string[];
  if (at >= 0) {
    const rest = rows.slice(at + 1);
    const end = rest.findIndex((l) => l.startsWith("#"));
    picked = (end < 0 ? rest : rest.slice(0, end)).filter(Boolean);
  } else {
    picked = rows.filter((l) => l && !l.startsWith("#")).slice(0, 3);
  }
  return picked.map(clean).filter(Boolean).slice(0, 4);
}

export interface DigestSummary { label: string; lines: string[]; day: string }

/** 今日の日刊のまとめ、無ければ昨日の日刊のまとめの概要。どちらも作れていない（本文が空・見出しの一覧だけ）なら null。 */
export function digestSummary(digests: (Digest | null | undefined)[], day = today(), yesterday = dayString(-1)): DigestSummary | null {
  const daily = digests.filter((d): d is Digest => !!d && d.period === "daily" && !!d.body && !d.fallback);
  for (const [want, label] of [[day, "今朝のまとめ"], [yesterday, "昨日のまとめ"]] as const) {
    const found = daily.find((d) => d.day === want);
    const lines = found ? digestLines(found.body) : [];
    if (found && lines.length) return { label, lines, day: want };
  }
  return null;
}

/** ホームのニュースのデータ源: 要約の news 区画（おすすめの上位 4 件と日刊のまとめ）。
 *  チャンネル・好み（表示の設定）は要約に無いので今までどおり。 */
function useHomeNews(): { items: NewsItem[] | undefined; digests: DigestsResponse | undefined; isLoading: boolean; isError: boolean } {
  const summary = useHomeSummary(selectNews);
  const digests = useMemo(
    () => (summary.data ? { latest: summary.data.digests, digests: [] } as DigestsResponse : undefined), [summary.data]);
  // data が null は、権限・不具合でこの区画が作れなかったとき（旧い取得の isError と同じく、カードを出さない）
  return { items: summary.data?.items, digests, isLoading: summary.isLoading, isError: summary.isError || summary.data === null };
}

/** テロップだけの部品。自分でニュース・まとめを読み、流す文字が変わったときだけ Marquee へ新しい項目を渡す。
 *  ホームの 3 秒ごとの更新・カードの他の部分（記事の行・画像）の描き直しとは切り離してある（カードは中の部品を描き直さない）。
 *  データの取り直しはニュースの設定の間隔（既定 15 分）・ニュースの操作のときだけ。3 秒ごとには取らない。 */
export const NewsTelop = memo(function NewsTelop({ prefer = "digest", pauseMs }: { /** "headlines": まとめを隣に出している所では、見出しを流す（同じ文を 2 つ並べない） */ prefer?: "digest" | "headlines"; /** 頭で止まる時間（既定 1 秒）。ホームは、開いた時に頭から読めるよう長めにする */ pauseMs?: number } = {}) {
  useEffect(() => countRender("NewsTelop"));
  // 取り直しの間隔はカード本体が持つ（同じ query を見る）。ここでは取り直しの時計を持たない
  const { items, digests } = useHomeNews();
  const summary = useMemo(() => digestSummary([digests?.latest.daily, ...(digests?.digests ?? [])]), [digests]);
  // テロップに流す項目の配列（共通の Marquee 部品へつなぐ形）: まとめの各行、無ければ新しい見出しの上位数件
  // 依存は読み直しで毎回新しくなる配列ではなく「文字」（同じ文字なら同じ配列を返し、Marquee の項目を作り直さない）
  const text = summary && prefer === "digest" ? summary.lines.join("\n") : (items ?? []).filter((i) => !i.state.hide).slice(0, 5).map((i) => i.title_ja?.trim() || i.title).join("\n");
  const telopItems = useMemo(() => (text ? text.split("\n") : []).map((t, n) => ({ key: `${n}:${t}`, node: t })), [text]);
  if (telopItems.length === 0) return null;
  return (
    <div className="nw-ticker nwh-telop" data-testid="home-telop" role="group" aria-label="テロップ">
      <span className="nw-ticker-label">NEWS</span>
      {/* 流す項目は配列。複数なら 1 件ずつ流して縦にめくり、1 件ならそれを流し続ける（共通の Marquee）。ニュースの「動きを減らす」は CSS（data-reduce）で流れを止めて省略表示にする */}
      <Marquee className="min-w-0 flex-1 text-[.85rem]" items={telopItems} pauseMs={pauseMs} />
    </div>
  );
});
