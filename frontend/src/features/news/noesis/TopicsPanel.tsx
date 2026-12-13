/** 話題のランキング（2026-12-13 利用者「News の内容を読み切れない。上位人気もしくは記事が多い議題を 20 件ずつ、カテゴリなど指定に応じて再ソートして表示」）。
 *  Noesis の出来事を 並べ方（記事が多い・出どころが多い・伸び・新しい）・分野・期間 で並べ直した上位 20 件。LLM なし（Noesis の GET /events/ranking を読むだけ）。
 *  行を押すと、その出来事の記事の一覧の板（既存の記事の板へ進める）。選んだ並べ方・分野・期間は次回も覚える。 */
import { useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { relativeTime } from "../../../api/news";
import { noesisUsable, recordSeen, useNoesisRanking, type NoesisStatus, type RankDays, type RankRow, type RankSort } from "../../../api/newsNoesis";
import { useNoesisOpen } from "./Sheets";

const SORTS: [RankSort, string][] = [["recommend", "おすすめ"], ["size", "記事が多い"], ["sources", "出どころが多い"], ["surge", "伸び"], ["recent", "新しい"]];
const DAYS: [RankDays, string][] = [[1, "24時間"], [7, "7日"], [30, "30日"]];
const LS = "control-deck:news-topics";
interface Pick { sort: RankSort; field: string; days: RankDays }

function load(): Pick {
  try {
    const v = JSON.parse(localStorage.getItem(LS) ?? "{}") as Partial<Pick>;
    return { sort: SORTS.some(([k]) => k === v.sort) ? (v.sort as RankSort) : "recommend", field: typeof v.field === "string" ? v.field : "", days: DAYS.some(([k]) => k === v.days) ? (v.days as RankDays) : 7 };
  } catch { return { sort: "recommend", field: "", days: 7 }; }
}

function Row({ row, rank, sort, onOpen }: { row: RankRow; rank: number; sort: RankSort; onOpen: () => void }) {
  return (
    <li>
      <button type="button" className="nn-tp-row" onClick={onOpen} data-testid="topic-row">
        <span className="nn-tp-rank num" aria-hidden>{rank}</span>
        <span className="nn-tp-main">
          <strong>{row.title}</strong>
          {row.why ? <span className="nn-tp-why" data-testid="topic-why">{row.why}</span> : row.summary && <span className="nn-tp-sum">{row.summary}</span>}
          <small className="nn-tp-meta">
            <span className="num">記事 {row.n_articles}</span><span className="num">{row.n_sources} 社</span>
            {sort === "surge" && row.n_24h !== null && <span className="nn-tp-up num">24時間で +{row.n_24h}</span>}
            <span>{relativeTime(row.last_at)}</span>
            {row.field && <span className="nn-tag" style={{ borderLeft: `3px solid ${row.field.color || "var(--cd-accent)"}` }}>{row.field.name}</span>}
          </small>
        </span>
      </button>
    </li>
  );
}

export function TopicsPanel({ status }: { status?: NoesisStatus }) {
  const on = noesisUsable(status);
  const open = useNoesisOpen();
  const [pick, setPick] = useState<Pick>(load);
  const set = (next: Partial<Pick>) => setPick((p) => { const v = { ...p, ...next }; try { localStorage.setItem(LS, JSON.stringify(v)); } catch { /* 覚えられなくても動く */ } return v; });
  const q = useNoesisRanking(pick.sort, pick.field, pick.days, on);
  const seenRef = useRef(new Set<number>());
  const pages = q.data?.pages ?? [];
  const first = pages[0];
  const rows = pages.flatMap((p) => (p.ok ? p.items : []));
  const fields = (pages.find((p) => p.ok) as { fields: { id: string; name: string; color: string }[] } | undefined)?.fields ?? [];
  const shownKey = rows.map((r) => r.id).join(",");
  useEffect(() => {      // 表示した出来事をまとめて 1 回で送る（1 秒おいて・同じ出来事は 1 回だけ）
    const fresh = rows.filter((r) => !seenRef.current.has(r.id));
    if (fresh.length === 0) return;
    const t = setTimeout(() => { fresh.forEach((r) => seenRef.current.add(r.id)); recordSeen(fresh.map((r) => ({ event_id: r.id, action: "view" as const }))); }, 1000);
    return () => clearTimeout(t);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [shownKey]);
  const interest = first && first.ok ? first.interest : undefined;
  if (!on) return null;
  return (
    <section className="nn-sec nn-tp" aria-label="話題のランキング" data-testid="topics-panel">
      <div className="nn-tp-ctl">
        <div className="nn-seg" role="group" aria-label="並べ方">
          {SORTS.map(([k, label]) => <button key={k} type="button" aria-pressed={pick.sort === k} onClick={() => set({ sort: k })}>{label}</button>)}
        </div>
        <div className="nn-seg" role="group" aria-label="期間">
          {DAYS.map(([k, label]) => <button key={k} type="button" aria-pressed={pick.days === k} onClick={() => set({ days: k })}>{label}</button>)}
        </div>
      </div>
      {fields.length > 0 && (
        <div className="nn-tp-fields" role="group" aria-label="分野">
          <button type="button" className="nn-thing" aria-pressed={pick.field === ""} onClick={() => set({ field: "" })}>すべて</button>
          {fields.map((f) => <button key={f.id} type="button" className="nn-thing" style={{ "--c": f.color || undefined } as React.CSSProperties} aria-pressed={pick.field === f.id} onClick={() => set({ field: f.id })}>{f.name}</button>)}
        </div>
      )}
      {pick.sort === "recommend" && interest && !interest.text && interest.reads === 0 && (
        <p className="nn-muted" data-testid="topics-interest-hint">関心の文を書くと、あなたに近い順になります。<Link to="/settings/news#news-taste" className="nn-link">設定へ</Link></p>
      )}
      {q.isLoading ? <div className="nn-skel" aria-busy="true" aria-label="読み込み中" />
        : first && !first.ok ? <p className="nn-empty" role="status">{first.reason === "unreachable" ? "Noesis に届きません。つながると、ここに戻ります。" : first.message}</p>
        : q.isError ? <p className="nn-empty" role="status">話題を読み込めませんでした。</p>
        : rows.length === 0 ? <p className="nn-empty" role="status" data-testid="topics-empty">この条件の話題はまだありません。期間を長くするか、分野を「すべて」にしてください。</p>
        : (
          <ol className="nn-tp-list" data-testid="topics-list" data-fetching={q.isFetching && !q.isFetchingNextPage}>
            {rows.map((r, i) => <Row key={r.id} row={r} rank={i + 1} sort={pick.sort} onOpen={() => { recordSeen([{ event_id: r.id, action: "open", text: `${r.title} ${r.summary}`.trim() }]); open?.event(r.id); }} />)}
          </ol>
        )}
      {pick.sort !== "recommend" && q.hasNextPage && <button type="button" className="nn-link nn-more-btn" onClick={() => q.fetchNextPage()} disabled={q.isFetchingNextPage} data-testid="topics-more">{q.isFetchingNextPage ? "読み込み中" : "次の 20 件"}</button>}
    </section>
  );
}
