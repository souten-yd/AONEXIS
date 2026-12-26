import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { usePc } from "../features/lux/pc";
import "../features/news/news-desk.css";
import { useSwipe } from "../components/useSwipe";
import { relativeTime, DEFAULT_PREFS, LEGACY_DESIGNS, useNewsAction, useNewsChannels, useNewsHome, useNewsItems, useNewsPrefs, useNewsSources, useRefreshNews, useSemanticSearch, type NewsDesign, type NewsItem, type NewsView } from "../api/news";
import { noesisUsable, useNoesisStatus, useNoesisWatch } from "../api/newsNoesis";
import { useToasts } from "../stores";
import { DesignHome } from "../features/news/DesignHomes";
import { BroadcastHome } from "../features/news/BroadcastHome";
import { NewsCard } from "../features/news/NewsCard";
import { ArchiveDays } from "../features/news/NewsArchive";
import { DigestArchive, DigestCards } from "../features/news/DigestCards";
import { chNo, newsRootProps } from "../features/news/newsTheme";
import { ChangesPanel, MapPanel, NoesisBand, NoesisChip, NoesisSearchResults, TodayPanel } from "../features/news/noesis/NoesisPanels";
import { TopicsPanel } from "../features/news/noesis/TopicsPanel";
import { NoesisOpenContext, NoesisSheet, type NoesisOpen, type SheetTarget } from "../features/news/noesis/Sheets";
import "../styles/news.css";
import "../features/news/noesis/noesis.css";

/** News（2026-12-02 作り直し: Noesis の窓）。殻（題・Noesis の札・タブ・検索）は新しいホームと同じ見た目（--cd-*）。
 *  今日＝今日の要点（ダイジェスト）＋ Noesis の変化と食い違いの 1 行・分野ごとの今週の流れ＋放送局。新着＝分野（チャンネル）ごと。変化＝見張りの物の変化と食い違い。地図＝Noesis の知識の地図。
 *  記事・物は板で開き（訳・原文・関係する物）、同じものを Noesis の画面で開ける。Noesis につないでいないときは、変化・地図のタブを出さず、手元の記事だけで今までどおり動く。 */
type Tab = "home" | "topics" | "latest" | "changes" | "map" | "archive";
const TAB_LABEL: Record<Tab, string> = { home: "今日", topics: "話題", latest: "新着", changes: "変化", map: "地図", archive: "アーカイブ" };
const isTab = (v: string | null): v is Tab => v !== null && v in TAB_LABEL;
// フォーラムの chip は Reddit も含む（どちらも「人の話し合い」）
const CHIPS = [["", "すべて"], ["release", "更新"], ["news", "ニュース"], ["model", "モデル"], ["forum,reddit", "フォーラム"], ["event", "出来事"]] as const;
type SearchMode = "text" | "semantic" | "noesis";

export default function NewsPage() {
  const toast = useToasts((s) => s.show);
  const prefsQuery = useNewsPrefs();
  const prefs = prefsQuery.data ?? DEFAULT_PREFS;
  const [params, setParams] = useSearchParams();
  const pc = usePc();
  const noesis = useNoesisStatus();
  const linked = noesisUsable(noesis.data);
  const wanted = params.get("tab");
  const tab: Tab = isTab(wanted) && (linked || (wanted !== "changes" && wanted !== "map" && wanted !== "topics") || noesis.isLoading) ? wanted : "home";
  const focusThing = Number(params.get("thing")) || null;
  const setTab = useCallback((next: Tab, extra: Record<string, string> = {}) => {
    setParams(next === "home" && Object.keys(extra).length === 0 ? {} : { ...(next === "home" ? {} : { tab: next }), ...extra }, { replace: true });
  }, [setParams]);
  const [kinds, setKinds] = useState("");
  const [channel, setChannel] = useState("");
  const [draft, setDraft] = useState("");
  const [q, setQ] = useState("");
  const [date, setDate] = useState("");
  const [topic, setTopic] = useState(() => params.get("topic") ?? "");      // 読む画面の脇の話題から来たとき（?topic=）
  const [starred, setStarred] = useState(false);
  const [paused, setPaused] = useState(false);
  const [searchOpen, setSearchOpen] = useState(false);   // 狭い幅では検索窓はふだん虫めがねだけ。押すと広がる
  const [mode, setMode] = useState<SearchMode>("text");   // 検索のしかた: 全文（手元）・意味（RAG）・Noesis（道具 noesis_search と同じ道）
  const semantic = mode === "semantic";
  useEffect(() => {
    const t = setTimeout(() => setQ(draft), 300);
    return () => clearTimeout(t);
  }, [draft]);
  useEffect(() => { if (!linked && mode === "noesis") setMode("text"); }, [linked, mode]);

  // 記事・物の板（Noesis から読む）。板の中から次の板へ進める（戻るで 1 つ前）
  const [sheets, setSheets] = useState<SheetTarget[]>([]);
  const noesisOpen = useMemo<NoesisOpen | null>(() => (linked ? {
    base: noesis.data?.open_url ?? "",
    article: (id) => setSheets((s) => [...s, { kind: "article", id }]),
    thing: (id) => setSheets((s) => [...s, { kind: "thing", id }]),
    event: (id) => setSheets((s) => [...s, { kind: "event", id }]),
    map: (id) => { setSheets([]); setTab("map", { thing: String(id) }); },
  } : null), [linked, noesis.data?.open_url, setTab]);
  const watch = useNoesisWatch(linked);
  const conflicts = watch.data?.ok ? watch.data.n_conflicts : 0;

  const searching = q.trim() !== "";
  const noesisSearch = searching && mode === "noesis";
  const panel = !searching && (tab === "changes" || tab === "map" || tab === "topics");      // Noesis だけの区画（放送局の枠の外）
  const showHome = tab === "home" && !searching && !topic;
  const archiveList = tab === "archive" && !date && !starred && !searching;   // 日付の一覧を見せている間は記事を取らない
  const view: NewsView = starred && tab === "archive" ? "starred" : "latest";
  const home = useNewsHome();
  const channels = useNewsChannels();
  const useRag = semantic && searching;
  const items = useNewsItems({ view, kinds, q, date: tab === "archive" ? date : "", topic, source: "", channel }, !showHome && !archiveList && !useRag && !panel && !noesisSearch);
  const rag = useSemanticSearch(q, useRag);
  const sources = useNewsSources();
  const refresh = useRefreshNews();
  const act = useNewsAction();
  const hideRemoves = tab !== "archive" && !searching;
  const list = useMemo(
    () => (useRag ? rag.data?.items ?? [] : (items.data?.pages.flatMap((p) => p.items) ?? []).filter((item) => !(hideRemoves && item.state.hide))),
    [items.data, hideRemoves, useRag, rag.data],
  );
  const listLoading = useRag ? rag.isLoading : items.isLoading;
  const listError = useRag ? rag.isError : items.isError;
  const chList = (home.data?.channels ?? channels.data?.channels.map((c, i) => ({ ...c, number: i + 1 })) ?? []);
  const chById = new Map(chList.map((c) => [c.id, c]));
  const notes = (sources.data?.sources ?? []).filter((s) => s.skipped);

  // 新着が入る動き: 同じ並び（絞り込みが同じ）のまま増えた記事だけ、上からそっと入る（最初の表示・絞り込みを変えたときは動かさない）
  const listKey = `${tab}|${kinds}|${channel}|${q}|${date}|${topic}|${starred}|${mode}`;
  const seen = useRef<{ key: string; ids: Set<number> }>({ key: "", ids: new Set() });
  const fresh = useMemo(() => {
    const prev = seen.current, ids = new Set(list.map((i) => i.id));
    const added = prev.key === listKey && prev.ids.size > 0 ? new Set([...ids].filter((id) => !prev.ids.has(id) && list.findIndex((i) => i.id === id) < 6)) : new Set<number>();
    seen.current = { key: listKey, ids };
    return added;
  }, [list, listKey]);

  const pickTopic = (t: string) => { setTopic(t); if (tab === "home") setTab("latest"); };
  const pickChannel = (id: string) => { setChannel(id); setTab("latest"); setDate(""); setStarred(false); };
  const runRefresh = () => refresh.mutate(undefined, {
    onSuccess: (r) => toast(!r.started ? (r.reason === "running" ? "取得中です。しばらくお待ちください" : "直前に取得したばかりです")
      : `取り直しました（新着 ${r.new ?? 0} 件）`, r.started ? "success" : "info"),
    onError: () => toast("取り直せませんでした", "error"),
  });
  const title = searching ? `「${q.trim()}」の${useRag ? "意味での検索結果" : noesisSearch ? " Noesis での検索結果" : "検索結果"}` : topic ? `話題「${topic}」` : date ? `${date} の記事` : starred ? "保存した記事" : "";
  const root = newsRootProps(prefs.display, paused);
  const design = (LEGACY_DESIGNS[prefs.display.design] ?? prefs.display.design) as NewsDesign;
  // 新着・アーカイブの記事の一覧: 左右に指でずらすと前後のチャンネル（全チャンネル → CH 01 → …）
  const chOrder = ["", ...chList.map((c) => c.id)];
  const listSwipe = useSwipe<HTMLDivElement>({ index: Math.max(0, chOrder.indexOf(channel)), count: chOrder.length, onIndex: (n) => setChannel(chOrder[n]), mode: "swap", disabled: showHome || archiveList || useRag });
  const filtered = Boolean(searching || topic || date || starred || kinds || channel);
  const tabs: Tab[] = linked ? ["home", "topics", "latest", "changes", "map", "archive"] : ["home", "latest", "archive"];
  const pickTab = (id: Tab) => { setTab(id); setDate(""); setStarred(false); setTopic(""); if (id === "home") setChannel(""); };

  const side = (
    <>
        {showHome && <TodayPanel part="pulse" status={noesis.data} onChanges={() => setTab("changes")} />}
        {showHome && (
          <div {...root} className={`${root.className} nn-legacy nn-digest`} data-testid="news-digest-root">
            <DigestCards onTopic={pickTopic} channels={chList} onChannel={pickChannel} />
          </div>
        )}
        {showHome && <TodayPanel part="week" status={noesis.data} onChanges={() => setTab("changes")} />}
    </>
  );
  const paper = (
      <div {...root} className={`${root.className} nn-legacy`} data-testid="news-root" data-news-root>
        {notes.length > 0 && (
          <details className="nw-note">
            <summary style={{ cursor: "pointer" }}>取得していないソースがあります</summary>
            <ul style={{ margin: "6px 0 0", paddingLeft: 18 }}>
              {notes.map((s) => <li key={s.source_key}>{s.label}: {s.skipped}</li>)}
            </ul>
          </details>
        )}
        {showHome ? (
          home.isLoading ? <div className="nw-skel" aria-busy="true" aria-label="読み込み中" style={{ minHeight: 320 }} /> : home.isError || !home.data ? (
            <p role="alert" className="nw-note">放送を読み込めませんでした。</p>
          ) : home.data.sections.every((s) => s.items.length === 0) && !home.data.onair ? (
            <div className="nw-empty" data-testid="news-empty">
              <p>まだ記事がありません。</p>
              <button type="button" className="nw-btn on" onClick={runRefresh} disabled={refresh.isPending}>今すぐ取得する</button>
              {pc && (
                /* PC の空の姿: 次の一手と、ここでできること */
                <div className="nwd-empty">
                  <p>取得先（RSS・GitHub の Release・フォーラムなど）から記事を集め、チャンネルごとの紙面にします。最初の取得には少し時間がかかります。</p>
                  <div className="nwd-empty-acts">
                    <Link to="/news/sources" className="nw-btn">取得先を選ぶ</Link>
                    <Link to="/settings/news" className="nw-btn">デザインと取るタイミング</Link>
                    {!linked && <Link to="/settings/news?tab=hub" className="nw-btn">Noesis とつなぐ</Link>}
                  </div>
                  <ul>
                    <li>トップの見出し・いま／今日／今週の紙面（デザインは 5 種）</li>
                    <li>英語の記事は、要約と訳をつけて中で読めます</li>
                    <li>全文・意味での検索、日付ごとのアーカイブ、保存</li>
                  </ul>
                </div>
              )}
            </div>
          ) : design !== "broadcast" ? (
            <DesignHome design={design} home={home.data} prefs={prefs} onTopic={pickTopic} onOpen={(id) => act.mutate({ id, action: "open" })} onChannel={pickChannel} onArchive={() => pickTab("archive")} />
          ) : (
            <BroadcastHome home={home.data} prefs={prefs} paused={paused || prefs.display.reduce_motion} onPause={() => setPaused((p) => !p)} onTopic={pickTopic}
              onOpen={(id) => act.mutate({ id, action: "open" })} onChannel={pickChannel} onArchive={() => pickTab("archive")} />
          )
        ) : (
          <div>
            {!archiveList && (
              <>
                <div role="group" aria-label="チャンネル" className="nw-tabs" style={{ marginBottom: 8 }}>
                  <button type="button" className="nw-btn" aria-pressed={channel === ""} onClick={() => setChannel("")}>全チャンネル</button>
                  {chList.map((c) => <button key={c.id} type="button" className="nw-btn" aria-pressed={channel === c.id} onClick={() => setChannel(c.id)}>{chNo(c.number)} {c.name}</button>)}
                </div>
                <div role="group" aria-label="種類" className="nw-tabs" style={{ marginBottom: 12 }}>
                  {CHIPS.map(([id, label]) => <button key={id} type="button" className="nw-btn" aria-pressed={kinds === id} onClick={() => setKinds(id)}>{label}</button>)}
                </div>
              </>
            )}
            <div ref={listSwipe.ref} {...listSwipe.handlers} className="nw-swipe" data-testid="list-swipe">
            {(title || (tab === "archive" && !archiveList)) && (
              <div className="nw-top" style={{ justifyContent: "flex-start" }}>
                {tab === "archive" && !searching && (date || starred) && <button type="button" className="nw-btn" onClick={() => { setDate(""); setStarred(false); }}>← 日付の一覧へ</button>}
                {title && <h2 className="nw-head" style={{ fontSize: "1.3rem" }}>{title}</h2>}
                {searching && <span className="nn-origin" data-from="local" data-testid="origin-badge" style={{ color: "inherit", borderColor: "var(--nw-line)" }}>{useRag ? "AONEXIS・取り込んだ記事" : "AONEXIS・手元の記事"}</span>}
                {topic && <button type="button" className="nw-btn" onClick={() => setTopic("")}>話題の絞り込みを外す ×</button>}
              </div>
            )}
            {archiveList && (
              <>
                <button type="button" className="nw-btn" style={{ width: "100%", marginBottom: 8 }} onClick={() => setStarred(true)}>☆ 保存した記事を見る</button>
                <DigestArchive />
                <ArchiveDays onPick={setDate} />
              </>
            )}
            {!archiveList && (listLoading ? <div className="nw-skel" aria-busy="true" aria-label="読み込み中" /> : listError ? (
              <p role="alert" className="nw-note">記事を読み込めませんでした。</p>
            ) : list.length === 0 ? (
              <div className="nw-empty">
                <p>{filtered ? "該当する記事がありません。" : "まだ記事がありません。"}</p>
                {!filtered && <button type="button" className="nw-btn on" onClick={runRefresh} disabled={refresh.isPending}>今すぐ取得する</button>}
              </div>
            ) : (
              <>
                <div className="nw-grid">
                  {list.map((item: NewsItem) => <NewsCard key={item.id} item={item} channel={item.channel ? chById.get(item.channel) : channel ? chById.get(channel) : null}
                    hideRemoves={hideRemoves} dimRead={prefs.taste.dim_read} onTopic={pickTopic} fresh={fresh.has(item.id)} />)}
                </div>
                {!useRag && items.hasNextPage && <button type="button" className="nw-btn" style={{ width: "100%", marginTop: 12 }} onClick={() => items.fetchNextPage()} disabled={items.isFetchingNextPage}>{items.isFetchingNextPage ? "読み込み中…" : "もっと見る"}</button>}
              </>
            ))}
            </div>
          </div>
        )}
        {sources.data?.last.finished && <p className="nw-muted" style={{ fontSize: ".7rem", marginTop: 20 }}>最後に取得: {relativeTime(sources.data.last.finished)}</p>}
      </div>
  );

  return (
    <NoesisOpenContext.Provider value={noesisOpen}>
    <div className="nn" data-testid="news-shell" data-layout={pc ? "desk" : "stack"} data-tab={noesisSearch ? "search" : tab} data-noesis={noesis.data?.state ?? "loading"}>
        <header className="nn-bar" data-search={searchOpen || draft ? "open" : "closed"} data-testid="news-bar">
          <div className="nn-title">
            <h1 className="sr-only">News</h1>
            <NoesisChip status={noesis.data} />
          </div>
          <div className="nn-tools">
            <button type="button" className="nn-icon" aria-label="取り直す" title="取り直す" onClick={runRefresh} disabled={refresh.isPending}>
              <svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden className={refresh.isPending ? "nn-spin" : undefined}><path d="M20 11a8 8 0 1 0-2.3 5.7" /><path d="M20 4v7h-7" /></svg>
            </button>
            <button type="button" className="nn-icon nn-searchbtn" aria-label="検索を開く" title="検索" aria-expanded={searchOpen} onClick={() => setSearchOpen(true)}>
              <svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" aria-hidden><circle cx="11" cy="11" r="7" /><path d="m20 20-3.5-3.5" /></svg>
            </button>
            <Link to="/news/sources" className="nn-icon" aria-label="取得先の管理" title="取得先の管理" data-testid="news-sources-link">
              <svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden><path d="M4 11a9 9 0 0 1 9 9" /><path d="M4 4a16 16 0 0 1 16 16" /><circle cx="5" cy="19" r="1" /></svg>
            </Link>
            <Link to="/settings/news" className="nn-icon" aria-label="設定" title="設定">
              <svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden><circle cx="12" cy="12" r="3" /><path d="M19.4 15a1.7 1.7 0 0 0 .3 1.8l.1.1a2 2 0 1 1-2.8 2.8l-.1-.1a1.7 1.7 0 0 0-1.8-.3 1.7 1.7 0 0 0-1 1.5V21a2 2 0 1 1-4 0v-.1a1.7 1.7 0 0 0-1.1-1.5 1.7 1.7 0 0 0-1.8.3l-.1.1a2 2 0 1 1-2.8-2.8l.1-.1a1.7 1.7 0 0 0 .3-1.8 1.7 1.7 0 0 0-1.5-1H3a2 2 0 1 1 0-4h.1a1.7 1.7 0 0 0 1.5-1.1 1.7 1.7 0 0 0-.3-1.8l-.1-.1a2 2 0 1 1 2.8-2.8l.1.1a1.7 1.7 0 0 0 1.8.3H9a1.7 1.7 0 0 0 1-1.5V3a2 2 0 1 1 4 0v.1a1.7 1.7 0 0 0 1 1.5 1.7 1.7 0 0 0 1.8-.3l.1-.1a2 2 0 1 1 2.8 2.8l-.1.1a1.7 1.7 0 0 0-.3 1.8V9a1.7 1.7 0 0 0 1.5 1H21a2 2 0 1 1 0 4h-.1a1.7 1.7 0 0 0-1.5 1z" /></svg>
            </Link>
          </div>
          <div className="nn-tabs" role="tablist" aria-label="表示">
            {tabs.map((id) => (
              <button key={id} type="button" role="tab" aria-selected={tab === id} aria-pressed={tab === id} onClick={() => pickTab(id)}>
                {TAB_LABEL[id]}{id === "changes" && conflicts > 0 && <span className="nn-pip" aria-label={`食い違い ${conflicts} 組`}>{conflicts}</span>}
              </button>
            ))}
          </div>
          <div className="nn-search">
            <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" aria-hidden style={{ flex: "none", color: "var(--cd-ink-3)" }}><circle cx="11" cy="11" r="7" /><path d="m20 20-3.5-3.5" /></svg>
            <input type="search" aria-label="アーカイブ全体を検索" value={draft} onChange={(e) => setDraft(e.target.value)} placeholder={semantic ? "意味で探す" : mode === "noesis" ? "Noesis を探す" : "アーカイブ全体を検索"} />
            <div role="group" aria-label="検索のしかた" className="nn-seg">
              <button type="button" aria-pressed={mode === "text"} onClick={() => setMode("text")}>全文</button>
              <button type="button" aria-pressed={semantic} aria-label="意味で探す" onClick={() => setMode("semantic")} title="意味の近さで探します（取り込んだ記事。ニュースのデータベースから消えた古い記事も出ます）">意味</button>
              {linked && <button type="button" aria-pressed={mode === "noesis"} aria-label="Noesis を探す" onClick={() => setMode("noesis")} title="Noesis の記事・物・出来事を探します（AI アシスタントの noesis_search と同じ道）">Noesis</button>}
            </div>
            <button type="button" className="nn-x" aria-label="検索を閉じる" onClick={() => { setSearchOpen(false); setDraft(""); }}>×</button>
          </div>
        </header>
        <NoesisBand status={noesis.data} showOff={false} />
        {noesisSearch ? (
          <section>
            <div className="nn-h"><h2 style={{ fontSize: 15, color: "var(--cd-ink)" }}>{title}</h2></div>
            <NoesisSearchResults q={q} status={noesis.data} />
          </section>
        ) : panel ? (tab === "changes" ? <ChangesPanel status={noesis.data} /> : tab === "topics" ? <TopicsPanel status={noesis.data} /> : <MapPanel status={noesis.data} focusId={focusThing} />) : (
        <>
        {pc && showHome ? (
          /* PC（1360px〜）の今日: 左に紙面（選んだデザインの家）、右の脇に変化の 1 行・ダイジェスト・今週の流れ */
          <div className="nwd-today" data-testid="news-today-desk">
            <div className="nwd-main">{paper}</div>
            <aside className="nwd-side" aria-label="今日のまとめ" data-testid="news-today-side">{side}</aside>
          </div>
        ) : <>{side}{paper}</>}
        {/* つないでいないときの案内は下に 1 行（上に後から差し込むと、読み込みの後で画面がずれる） */}
        {showHome && noesis.data?.state === "off" && <div style={{ marginTop: 12 }}><NoesisBand status={noesis.data} showOff /></div>}
        </>
        )}
        {sheets.length > 0 && noesisOpen && (
          <NoesisSheet target={sheets[sheets.length - 1]} open={noesisOpen} onClose={() => setSheets([])} onBack={sheets.length > 1 ? () => setSheets((s) => s.slice(0, -1)) : undefined} />
        )}
    </div>
    </NoesisOpenContext.Provider>
  );
}
