/** 記事と物の板（携帯は下から・PC は右の板）。中身は Noesis から読む（訳・原文・要点・関係する物・最近の記事）。同じものを Noesis の画面で開ける。 */
import { createContext, useContext, useState, type CSSProperties } from "react";
import { BottomSheet } from "../../../components/ui";
import { noesisUrl, recordSeen, THING_COLOR, THING_LABEL, useNoesisArticle, useNoesisEvent, useNoesisThing, type ThingTag } from "../../../api/newsNoesis";

export type SheetTarget = { kind: "article"; id: number } | { kind: "thing"; id: number } | { kind: "event"; id: number };
export interface NoesisOpen { article: (id: number) => void; thing: (id: number) => void; event: (id: number) => void; map: (thingId: number) => void; base: string }
/** News の画面のどこからでも板を開けるようにする（記事のカード・地図・変化・検索の結果）。Noesis とつながっていないときは null。 */
export const NoesisOpenContext = createContext<NoesisOpen | null>(null);
export const useNoesisOpen = () => useContext(NoesisOpenContext);

export const day = (iso: string) => (iso ? iso.slice(0, 10).replace(/-/g, "/") : "");
export function ThingChip({ thing, onClick }: { thing: ThingTag | { id: number | null; name: string; type: string }; onClick?: () => void }) {
  const style = { "--c": THING_COLOR[thing.type] ?? THING_COLOR.other } as CSSProperties;
  if (!onClick || !thing.id) return <span className="nn-thing" style={style}>{thing.name}</span>;
  return <button type="button" className="nn-thing" style={style} onClick={onClick} title={THING_LABEL[thing.type] ?? ""}>{thing.name}</button>;
}
const Ext = () => <svg viewBox="0 0 24 24" width="13" height="13" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden><path d="M14 4h6v6M20 4l-9 9M18 14v5a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V7a1 1 0 0 1 1-1h5" /></svg>;
export const OpenInNoesis = ({ href, label = "Noesis で開く" }: { href: string; label?: string }) =>
  (href ? <a className="nn-btn" href={href} target="_blank" rel="noopener noreferrer" data-testid="open-in-noesis">{label}<Ext /></a> : null);

function Unavailable({ message }: { message: string }) {
  return <p className="nn-empty" role="status">{message}</p>;
}

function ArticleBody({ id, open }: { id: number; open: NoesisOpen }) {
  const q = useNoesisArticle(id);
  const [orig, setOrig] = useState(false);
  if (q.isLoading) return <div className="nn-skel" aria-busy="true" aria-label="読み込み中" />;
  if (q.isError || !q.data) return <Unavailable message="記事を読み込めませんでした。" />;
  if (!q.data.ok) return <Unavailable message={q.data.message} />;
  const a = q.data.item, hasJa = Boolean(a.title_ja || a.summary_ja), showOrig = orig || !hasJa;
  const title = showOrig ? a.title : a.title_ja || a.title, summary = showOrig ? a.summary : a.summary_ja || a.summary;
  return (
    <div className="nn-sheet" data-testid="noesis-article">
      <div>
        <p className="nn-muted">{a.source}{a.published_at && ` ・ ${day(a.published_at)}`}</p>
        <h3 data-testid="noesis-article-title">{title}</h3>
        {!showOrig && a.title_ja && a.title_ja !== a.title && <p className="nn-orig">{a.title}</p>}
      </div>
      {hasJa && (
        <div className="nn-seg" role="group" aria-label="訳と原文">
          <button type="button" aria-pressed={!orig} onClick={() => setOrig(false)}>訳</button>
          <button type="button" aria-pressed={orig} onClick={() => setOrig(true)}>原文</button>
        </div>
      )}
      {a.gist && !orig && <p className="nn-gist">{a.gist}</p>}
      {summary && <p>{summary}</p>}
      {a.entities.length > 0 && (
        <section>
          <h4>関係する物</h4>
          <div className="nn-chips" data-testid="noesis-article-things">{a.entities.map((t) => <ThingChip key={t.id} thing={t} onClick={() => open.thing(t.id)} />)}</div>
        </section>
      )}
      {a.claims.length > 0 && (
        <section>
          <h4>この記事が述べていること</h4>
          <ul className="nn-list">{a.claims.map((c) => <li key={c.id}>{c.text}</li>)}</ul>
        </section>
      )}
      {a.events.length > 0 && (
        <section>
          <h4>出来事</h4>
          <div className="nn-acts">{a.events.map((e) => <OpenInNoesis key={e.id} href={noesisUrl(open.base, "event", e.id)} label={e.title} />)}</div>
        </section>
      )}
      {a.body && (
        <section>
          <h4>本文{a.lang && a.lang !== "ja" ? "（原文）" : ""}</h4>
          <p className="nn-body">{a.body}{a.truncated ? " …" : ""}</p>
        </section>
      )}
      <div className="nn-acts">
        {a.url && <a className="nn-btn pri" href={a.url} target="_blank" rel="noopener noreferrer">元の記事<Ext /></a>}
        <OpenInNoesis href={noesisUrl(open.base, "find", null, a.title)} />
      </div>
    </div>
  );
}

function ThingBody({ id, open }: { id: number; open: NoesisOpen }) {
  const q = useNoesisThing(id);
  if (q.isLoading) return <div className="nn-skel" aria-busy="true" aria-label="読み込み中" />;
  if (q.isError || !q.data) return <Unavailable message="物を読み込めませんでした。" />;
  if (!q.data.ok) return <Unavailable message={q.data.message} />;
  const t = q.data.thing;
  const groups = [...new Set(t.relations.map((r) => r.group))];
  return (
    <div className="nn-sheet" data-testid="noesis-thing">
      <div>
        <p className="nn-muted">{THING_LABEL[t.type] ?? t.type}{t.source_count > 0 && ` ・ 出どころ ${t.source_count}`}{t.updated && ` ・ ${day(t.updated)}`}</p>
        <h3>{t.name}</h3>
        {t.aliases.length > 0 && <p className="nn-orig">別名: {t.aliases.join("・")}</p>}
      </div>
      {t.definition && <p>{t.definition}</p>}
      {t.change_points.length > 0 && (
        <section><h4>変化点</h4><ul className="nn-list">{t.change_points.map((p) => <li key={p}>{p}</li>)}</ul></section>
      )}
      {groups.length > 0 && (
        <section>
          <h4>関係</h4>
          <div style={{ display: "grid", gap: 8 }}>
            {groups.map((g) => (
              <div key={g} className="nn-chips" style={{ alignItems: "center" }}>
                <span className="nn-tag">{g}</span>
                {t.relations.filter((r) => r.group === g).map((r, i) => <ThingChip key={`${r.id}-${i}`} thing={r} onClick={r.id ? () => open.thing(r.id!) : undefined} />)}
              </div>
            ))}
          </div>
        </section>
      )}
      {t.metrics.length > 0 && <section><h4>数値</h4><ul className="nn-list">{t.metrics.map((m) => <li key={m}>{m}</li>)}</ul></section>}
      {t.facts.length > 0 && <section><h4>述べられていること</h4><ul className="nn-list">{t.facts.map((f) => <li key={f}>{f}</li>)}</ul></section>}
      {t.timeline.length > 0 && (
        <section>
          <h4>最近の記事</h4>
          <div className="nn-tl" data-testid="noesis-thing-articles">
            {t.timeline.map((a) => <button key={a.id} type="button" onClick={() => open.article(a.id)}><span>{a.title}</span><small>{day(a.published_at)}</small></button>)}
          </div>
        </section>
      )}
      <div className="nn-acts">
        <button type="button" className="nn-btn pri" onClick={() => open.map(t.id)} data-testid="thing-to-map">地図で見る</button>
        <OpenInNoesis href={noesisUrl(open.base, "thing", t.id)} />
      </div>
    </div>
  );
}

/** 出来事 1 件の記事の一覧（話題の行を開いたとき）。行を押すと既存の記事の板へ進む。 */
function EventBody({ id, open }: { id: number; open: NoesisOpen }) {
  const q = useNoesisEvent(id);
  if (q.isLoading) return <div className="nn-skel" aria-busy="true" aria-label="読み込み中" />;
  if (q.isError || !q.data) return <Unavailable message="出来事を読み込めませんでした。" />;
  if (!q.data.ok) return <Unavailable message={q.data.message} />;
  const e = q.data.event;
  return (
    <div className="nn-sheet" data-testid="noesis-event">
      <div>
        <p className="nn-muted">記事 {e.n_articles} 件・{e.n_sources} 社{e.first_at && ` ・ ${day(e.first_at)}〜${day(e.last_at)}`}</p>
        <h3>{e.title}</h3>
      </div>
      {e.summary && <p>{e.summary}</p>}
      <section>
        <h4>この出来事の記事</h4>
        <div className="nn-tl" data-testid="noesis-event-articles">
          {e.articles.map((a) => <button key={a.id} type="button" onClick={() => { recordSeen([{ article_id: a.id, action: "open" }]); open.article(a.id); }}><span>{a.title}</span><small>{a.source} ・ {day(a.published_at)}</small></button>)}
        </div>
      </section>
      <div className="nn-acts"><OpenInNoesis href={noesisUrl(open.base, "event", e.id)} /></div>
    </div>
  );
}

export function NoesisSheet({ target, open, onClose, onBack }: { target: SheetTarget; open: NoesisOpen; onClose: () => void; onBack?: () => void }) {
  return (
    <BottomSheet title={target.kind === "article" ? "記事" : target.kind === "event" ? "出来事" : "物"} onClose={onClose} sideOnDesktop
      headerActions={onBack && <button type="button" onClick={onBack} className="grid h-11 min-w-11 place-items-center rounded-full px-2 text-sm text-zinc-600 hover:bg-zinc-100 dark:text-zinc-300 dark:hover:bg-zinc-800">戻る</button>}>
      {target.kind === "article" ? <ArticleBody key={target.id} id={target.id} open={open} /> : target.kind === "event" ? <EventBody key={target.id} id={target.id} open={open} /> : <ThingBody key={target.id} id={target.id} open={open} />}
    </BottomSheet>
  );
}
