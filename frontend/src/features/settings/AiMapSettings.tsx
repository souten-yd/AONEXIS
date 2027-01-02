/** 設定 › まかせ方 › くわしく › 早見表: どの作業が、いま頼むとどのモデル・どこで動くか（設計 docs/design-ai-map.md）。
 *  表の真ん中が「配線の盤」: 場所ごとに 1 列。塗りの印＝いま動く所、数字の輪＝次の候補（順番）、破線＝指定だが今は使えない所。
 *  上の場所の札を押すと、その場所に頼る作業だけが残る（そこしか無い行には「ここだけ」）。
 *  ここは見るだけ。行を押すとその場で開き、道すじを言葉で出して、変える面へ送る。値を変える部品は置かない。
 *  携帯（〜767px）は盤を出さず 1 行 2 段。エキスパートが切の間は expert の行を隠す（確かめる行は隠さない）。 */
import { useMemo, useState, type CSSProperties, type ReactNode } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { useAiMap, type AiMapPlace, type AiMapPlaceState, type AiMapRow, type AiMapView } from "../../api/aiMap";
import { ExpertHint, useExpert } from "../../components/ExpertSwitch";
import { useIsMac } from "../../api/hooks";
import { MachineIcon } from "../machines/MachineIcon";
import { machineColor, machineShape, machineSlots, type MachineShape } from "../machines/colors";
import { MOOD, moodOf, type Rest } from "../machines/mood";
import { useRests, type RestView } from "../machines/machines";
import "./aimap.css";

const STATE: Record<AiMapPlaceState, string> = { ready: "使える", asleep: MOOD.silent.word, unreachable: "切れている", no_key: "鍵が無い", login: "ログインが要る", off: "切" };
/** 場所の様子の言葉。機械が応答しない時は、様子の表（features/machines/mood.ts）から（休ませた記録がある時だけ「休んでいます」）。 */
const stateOf = (p: { type: AiMapPlace["type"]; state: AiMapPlaceState; can_wake: boolean }, rest?: Rest | null) =>
  (p.type === "machine" && (p.state === "asleep" || p.state === "unreachable") ? MOOD[moodOf(p.state, rest)].word : STATE[p.state]) + (p.state === "asleep" && p.can_wake ? "・起こせる" : "");
const UNREAD = "読めませんでした";
const OUTSIDE = { never: "", allowed: "外も使う", always: "外へ出る" } as const;
/** 家の外の場所の印（字）と色。知らない id は名前の頭 2 字（重なったら 2 字目以降を使う）・色は墨。 */
const KNOWN: Record<string, { mark?: string; color: string }> = {
  openrouter: { mark: "Or", color: "var(--am-or)" }, claude: { mark: "Cl", color: "var(--am-claude)" }, anthropic: { color: "var(--am-claude)" }, codex: { mark: "Cx", color: "var(--am-codex)" },
  runpod: { mark: "Rp", color: "var(--am-runpod)" }, zen: { color: "var(--am-zen)" },
};
/** 長いモデル名（provider/model:free）は末尾の名前を主に出す。全体は開いた行で。 */
const short = (model: string) => model.slice(model.lastIndexOf("/") + 1) || model;
const limitText = (limit: string) => (/\d/.test(limit) ? `${limit} まで` : limit);

interface PlaceLook extends AiMapPlace { index: number; mark: string; color: string; shape: MachineShape | null }
type CellKind = "now" | "held" | number;

function lookOf(places: AiMapPlace[], mac: boolean): PlaceLook[] {
  const used = new Set<string>();
  const slots = machineSlots(places.filter((p) => p.type === "machine").map((p) => ({ id: p.id, here: p.id === "local", role: p.role })));
  return places.map((p, index) => {
    if (p.type === "machine") return { ...p, index, mark: "", color: machineColor(slots[p.id]), shape: machineShape({ role: p.role, kind: p.id === "local" ? (mac ? "mac" : "linux") : null }) };
    const known = KNOWN[p.id];
    const chars = [...p.name.replace(/\s+/g, "")];
    let mark = known?.mark ?? chars.slice(0, 2).join("");
    for (let i = 2; used.has(mark) && i < chars.length; i++) mark = chars[0] + chars[i];
    used.add(mark);
    return { ...p, index, mark, color: known?.color ?? "var(--lx-ink-2)", shape: null };
  });
}

const isParent = (r: AiMapRow) => (r.rows?.length ?? 0) > 0;
const isOff = (r: AiMapRow) => r.enabled === false;
const flat = (rows: AiMapRow[]): AiMapRow[] => rows.flatMap((r) => (r.rows ? [r, ...flat(r.rows)] : [r]));

/** その行の、場所ごとの役。 */
/** 盤と一覧に出す次の候補。いま動く所と同じ場所・同じ場所の 2 つ目は出さず、出す分だけで 1 から振る（本当の順は開いた行で）。 */
function nextOf(r: AiMapRow): { f: AiMapRow["fallback"][number]; n: number }[] {
  const seen = new Set<string>(r.now?.place && !isOff(r) ? [r.now.place] : []);
  const out: { f: AiMapRow["fallback"][number]; n: number }[] = [];
  for (const f of r.fallback) { if (f.place && !seen.has(f.place)) { seen.add(f.place); out.push({ f, n: out.length + 1 }); } }
  return out;
}
type Down = (place: string) => boolean;
function cellsOf(r: AiMapRow, down: Down): Map<string, CellKind> {
  const out = new Map<string, CellKind>();
  nextOf(r).forEach(({ f, n }) => out.set(f.place, n));
  // 指定した所と違う所で動く時・困りごとがある時だけ、指定を破線で出す（頼むまで決まらないだけの行には出さない）
  if (r.chosen?.place && r.chosen.place !== r.now?.place && (r.now?.place || r.warn || isOff(r))) out.set(r.chosen.place, "held");
  if (r.now?.place && !isOff(r)) out.set(r.now.place, (r.warn && !r.now.model) || r.now.ok === false || down(r.now.place) ? "held" : "now");      // 困りごとで動かせない所・つながらない機械は、塗らない
  return out;
}

const IconWarn = () => <svg className="am-ic am-warn" viewBox="0 0 24 24" aria-hidden><path d="M12 4 2.8 19.5h18.4z" /><path d="M12 10v4.5M12 17.2v.1" /></svg>;
const IconGo = () => <svg className="am-ic" viewBox="0 0 24 24" aria-hidden><path d="m9 6 6 6-6 6" /></svg>;
const IconOut = () => <svg className="am-ic" viewBox="0 0 24 24" aria-hidden><path d="M8 16 17 7M10 7h7v7" /></svg>;
const IconX = () => <svg className="am-ic" viewBox="0 0 24 24" aria-hidden><path d="m6 6 12 12M18 6 6 18" /></svg>;

/** 場所の印。kind: now（塗り）・held（破線）・数字（次の候補）・chip（札。場所の様子で見え方が替わる）。 */
function Glyph({ place, kind, usable = true }: { place: PlaceLook | undefined; kind: CellKind | "chip"; usable?: boolean }) {
  if (!place) return null;
  const k = typeof kind === "number" ? "next" : kind;
  return (
    <i className="am-g" style={{ "--c": place.color } as CSSProperties} data-type={place.type} data-k={k} data-s={kind === "chip" ? place.state : undefined} data-usable={usable ? undefined : "false"} aria-hidden>
      {typeof kind === "number" ? kind : place.shape ? <MachineIcon shape={place.shape} size={16} /> : place.mark}
    </i>
  );
}

export default function AiMapSettings() {
  const q = useAiMap();
  if (q.data) return <AiMap data={q.data} />;
  if (q.isError) return (
    <div className="am-empty" role="alert" data-testid="ai-map-error">
      <p>早見表を読めませんでした</p>
      <button type="button" className="am-btn" onClick={() => void q.refetch()}>もう一度読む</button>
    </div>
  );
  return <p className="am-empty" role="status">読み込んでいます…</p>;
}

function AiMap({ data }: { data: AiMapView }) {
  const expert = useExpert();
  const [params, setParams] = useSearchParams();
  const [open, setOpen] = useState<ReadonlySet<string>>(new Set());
  const mac = useIsMac();
  const places = useMemo(() => lookOf(data.places, mac), [data.places, mac]);
  const rests = useRests(data.places.some((p) => p.type === "machine" && (p.state === "asleep" || p.state === "unreachable")));
  const byId = useMemo(() => new Map(places.map((p) => [p.id, p])), [places]);
  // 読めなかった行は、黙って消さず、困りごとと同じ扱いで「読めませんでした」と出す
  const groups = useMemo(() => {
    const fix = (r: AiMapRow): AiMapRow => ({ ...r, warn: r.error ? r.warn ?? { kind: "other", text: UNREAD } : r.warn, rows: r.rows?.map(fix) });
    return data.groups.map((g) => ({ ...g, rows: g.rows.map(fix) }));
  }, [data.groups]);
  const all = useMemo(() => groups.flatMap((g) => flat(g.rows)), [groups]);
  const labels = useMemo(() => new Map(all.map((r) => [r.id, r.label])), [all]);
  const sel = byId.has(params.get("place") ?? "") ? params.get("place")! : null;
  const check = params.get("view") === "check";
  const down: Down = (id) => { const p = byId.get(id); return p?.type === "machine" && p.state !== "ready"; };
  const board = places.length > 1;      // 場所が 1 つだけなら、札も盤も出さない
  const set = (next: { place?: string | null; view?: "check" | null }) => setParams((prev) => {
    const p = new URLSearchParams(prev);
    p.delete("place"); p.delete("view");
    if (next.place) p.set("place", next.place);
    if (next.view) p.set("view", next.view);
    return p;
  }, { replace: true });

  const hiddenByExpert = (r: AiMapRow) => !expert && r.expert && !r.warn;
  const shown = (r: AiMapRow): boolean => {
    if (isParent(r)) return r.rows!.some(shown) || (check && !!r.warn);
    if (hiddenByExpert(r)) return false;
    if (check) return !!r.warn;
    if (sel) return cellsOf(r, down).has(sel);
    return true;
  };
  const leaves = all.filter((r) => !isParent(r));
  const warns = all.filter((r) => r.warn);
  const hidden = leaves.filter(hiddenByExpert);
  const countOf = (id: string) => leaves.filter((r) => !hiddenByExpert(r) && cellsOf(r, down).has(id)).length;
  const toggle = (id: string) => setOpen((prev) => { const next = new Set(prev); if (!next.delete(id)) next.add(id); return next; });

  const hit = sel ? leaves.filter((r) => !hiddenByExpert(r) && cellsOf(r, down).has(sel)) : [];
  const kindCount = (test: (k: CellKind) => boolean) => hit.filter((r) => test(cellsOf(r, down).get(sel!)!)).length;
  const solo = (r: AiMapRow) => { const c = cellsOf(r, down); return !!sel && c.size === 1 && c.has(sel); };
  const parts: [string, number][] = sel ? ([["いま", kindCount((k) => k === "now")], ["指定", kindCount((k) => k === "held")], ["控え", kindCount((k) => typeof k === "number")], ["ここだけ", hit.filter(solo).length]] as [string, number][]).filter(([, n]) => n > 0) : [];

  const renderRow = (r: AiMapRow, child: boolean): ReactNode => {
    const cells = cellsOf(r, down);
    const next = nextOf(r);
    const away = !!r.now?.place && (down(r.now.place) || r.now.ok === false);      // いまの行き先の機械につながらない・従う先が動かせない
    const parent = isParent(r);
    const off = isOff(r);
    const dead = !off && !!r.warn && !r.now?.model;      // 困りごとがあって、動くモデルが無い
    const open_ = !off && !dead && !r.now?.place;        // 頼むまで場所が決まらない（盤に印を置かず、理由を短く出す）
    const moved = !!r.chosen?.place && !!r.now?.place && r.chosen.place !== r.now.place;
    const summary = parent && !r.now;      // 子をまとめるだけの親（自分の行き先が無い）
    const nowPlace = r.now?.place ? byId.get(r.now.place) : undefined;
    const idx = [...cells.keys()].map((id) => byId.get(id)?.index ?? -1).filter((i) => i >= 0);
    const isOpen = open.has(r.id) !== (check && !!r.warn);      // 確かめる時は、困りごとの行を開いておく（押せば閉じる）
    const mode = parent ? `${r.rows!.filter(shown).length} 件` : r.mode === "auto" ? "自動で選ぶ" : r.mode === "inherit" ? `${(labels.get(r.inherit_from ?? "") ?? "").replace(/^AI アシスタントの/, "").replace(/([A-Za-z0-9)])$/, "$1 ")}に従う` : "指定";
    return (
      <li key={r.id} className="am-row" data-testid={`ai-map-row-${r.id}`} data-child={child ? "" : undefined} data-parent={parent ? "" : undefined} data-summary={summary ? "" : undefined} data-off={off ? "" : undefined}
        data-warn={r.warn?.kind} data-open={isOpen ? "" : undefined}>
        <div className="am-main">
          <button type="button" className="am-task" aria-expanded={isOpen} onClick={() => toggle(r.id)}>
            <span className="am-lb">{r.warn && <IconWarn />}<span className="am-t">{r.label}</span>{off && <span className="am-offtag">切</span>}{solo(r) && <span className="am-solo">ここだけ</span>}</span>
            {!summary && <span className="am-mo">{mode}</span>}
          </button>
          <span className="am-mode">{mode}</span>
          <div className="am-now">
            {summary ? <span className="am-md" data-quiet>{mode}</span>
              : off ? (r.now?.ok === false ? <span className="am-md" data-quiet data-if>{r.now.reason || "入れても、いまは動きません"}</span> : r.now?.model || r.now?.place ? <span className="am-md" data-quiet data-if>入れると {r.now.model ? short(r.now.model) : nowPlace?.name}{r.now.model && nowPlace ? `（${nowPlace.name}）` : ""}</span> : null)
              : dead ? <><span className="am-md" data-bad>{r.error ? UNREAD : "動かせない"}</span><span className="am-pl"><span className="am-why" data-bad>{r.error ? (r.error === UNREAD ? "" : r.error) : r.warn?.text ?? r.now?.reason ?? ""}</span></span></>
              : open_ ? <><span className="am-md" data-quiet={r.now?.model ? undefined : ""}>{r.now?.model ? short(r.now.model) : "頼むと決まる"}</span>{r.now?.reason && <span className="am-pl"><span className="am-why" data-note>{r.now.reason}</span></span>}</>
              : <>
                <span className="am-md">{r.now!.model ? short(r.now!.model) : nowPlace?.name ?? ""}</span>
                <span className="am-pl"><Glyph place={nowPlace} kind={away ? "held" : "now"} />{r.now!.model && <span className="am-pn">{nowPlace?.name}</span>}
                  {away ? <span className="am-why" data-note data-away>{r.now!.reason || (nowPlace!.state !== "ready" ? stateOf(nowPlace!, rests.get(nowPlace!.id)?.rest) : "いまは動きません")}</span> : r.warn ? <span className="am-why" data-bad>{r.warn.text}</span> : !r.now!.model && r.now!.reason ? <span className="am-why" data-note>{r.now!.reason}</span> : moved && <span className="am-why">指定は{byId.get(r.chosen!.place!)?.name}</span>}</span>
              </>}
          </div>
          <div className="am-next">
            {!off && !summary && <>
              {moved && <Glyph place={byId.get(r.chosen!.place!)} kind="held" />}
              {next.map(({ f, n }) => <Glyph key={n} place={byId.get(f.place)} kind={n} usable={f.usable !== false} />)}
            </>}
          </div>
          {board && <div className="am-mx" aria-hidden>
            {!summary && places.map((p) => {
              const k = cells.get(p.id);
              const fb = typeof k === "number" ? next[k - 1]?.f : undefined;
              return <span key={p.id} className="am-cell">{k !== undefined && <Glyph place={p} kind={k} usable={fb?.usable !== false} />}</span>;
            })}
            {!summary && idx.length > 1 && <span className="am-wire" style={{ "--a": Math.min(...idx), "--b": Math.max(...idx) } as CSSProperties} />}
          </div>}
          <div className="am-det num">{r.details.map((d) => <span key={d.label}><span className="am-k">{d.label}</span>{d.value}</span>)}</div>
          <div className="am-out">
            {!summary && !off && r.outside !== "never" && <>
              <span className="am-o" data-o={r.outside}><IconOut />{OUTSIDE[r.outside]}</span>
              {r.limit && <span className="am-lim num">{limitText(r.limit)}</span>}
            </>}
          </div>
          <EditLink row={r} className="am-go" label={`${r.label}を${r.edit.where}で変える`}><IconGo /></EditLink>
        </div>
        {isOpen && <Panel row={r} byId={byId} rests={rests} />}
      </li>
    );
  };

  return (
    <div className="am" data-testid="ai-map" data-board={board ? "" : undefined} data-sel={!check && sel ? "" : undefined}
      style={{ "--n": places.length, "--sel": sel ? byId.get(sel)!.index : 0, "--selc": sel ? byId.get(sel)!.color : undefined } as CSSProperties}>
      <div className="am-top">
      {warns.length > 0 && (
        <div className="am-chk" data-on={check ? "" : undefined} data-testid="ai-map-check">
          <button type="button" className="am-chk-h" aria-pressed={check} onClick={() => set({ view: check ? null : "check" })}><IconWarn /><span>確かめる</span><b className="num">{warns.length} 件</b></button>
          {!check && <ul>{warns.map((r) => <li key={r.id}><button type="button" onClick={() => set({ view: "check" })}><b>{r.label}</b><span>{r.warn!.text}</span></button></li>)}</ul>}
          {check && <button type="button" className="am-clear" onClick={() => set({})}><IconX /><span>全部を見る</span></button>}
        </div>
      )}
      {board && (
        <div className="am-places" role="group" aria-label="場所で絞る" data-testid="ai-map-places">
          {places.map((p, i) => (
            <button key={p.id} type="button" className="am-place" style={{ "--c": p.color } as CSSProperties} data-s={p.state} data-first-outside={p.type !== "machine" && places[i - 1]?.type === "machine" ? "" : undefined}
              aria-pressed={sel === p.id} data-testid={`ai-map-place-${p.id}`} onClick={() => set({ place: sel === p.id ? null : p.id })}>
              <Glyph place={p} kind="chip" /><span className="am-pn">{p.name}</span>
              <span className="am-ps">{(p.state !== "ready" || p.note) && <span className="am-st" data-calm={p.state === "ready" ? "" : undefined}>{p.note || stateOf(p, rests.get(p.id)?.rest)}</span>}<span className="num">{countOf(p.id)}</span></span>
            </button>
          ))}
        </div>
      )}
      </div>
      {sel && !check && (
        <div className="am-fbar" data-testid="ai-map-filter">
          <p><Glyph place={byId.get(sel)} kind="chip" /><b>{byId.get(sel)!.name} に頼る作業</b><span className="num">{hit.length}</span></p>
          <button type="button" className="am-clear" onClick={() => set({})}><IconX /><span>全部を見る</span></button>
          <ul className="num">{parts.map(([k, n]) => <li key={k} data-k={k}><span>{k}</span>{n}</li>)}</ul>
          {byId.get(sel)!.state !== "ready" || byId.get(sel)!.note ? <div className="am-fnote" data-testid="ai-map-filter-note">{byId.get(sel)!.note || stateOf(byId.get(sel)!, rests.get(sel)?.rest)}</div> : null}
        </div>
      )}
      {(data.errors?.length ?? 0) > 0 && <p className="am-errs" data-testid="ai-map-errors"><IconWarn /><span><b>読めなかった設定</b>{data.errors!.join("・")}<i>その分は、無い物として並べています</i></span></p>}
      <div className="am-tbl" data-testid="ai-map-table">
        <div className="am-head">
          <span>作業</span><span>いま使う物</span>
          {board && <span className="am-hmx">{places.map((p) => <span key={p.id} className="am-cell" title={`${p.name}（${stateOf(p, rests.get(p.id)?.rest)}）`}><Glyph place={p} kind="chip" /></span>)}</span>}
          <span className="am-hdet">細かい値</span><span>外・上限</span><span />
        </div>
        {groups.map((g) => {
          const rows = g.rows.filter(shown);
          if (rows.length === 0 && !(g.error && !sel)) return null;
          return (
            <section key={g.id} className="am-grp" aria-label={g.label} data-testid={`ai-map-group-${g.id}`}>
              <h3><span>{g.label}</span><span className="num">{flat(rows).filter((r) => !isParent(r) && shown(r)).length}</span></h3>
              {g.error && <p className="am-gerr" data-testid={`ai-map-group-error-${g.id}`}><IconWarn />{UNREAD}{g.error !== UNREAD && <span>{g.error}</span>}</p>}
              <ul>{rows.map((r) => [renderRow(r, false), ...(r.rows ?? []).filter(shown).map((c) => renderRow(c, true))])}</ul>
            </section>
          );
        })}
        {all.filter(shown).length === 0 && <p className="am-empty">当てはまる作業はありません</p>}
      </div>
      {board && (
        <p className="am-legend" aria-label="印の読み方">
          <span><i className="am-g" data-k="now" />いま動く所</span>
          <span><i className="am-g" data-k="next">1</i>次の候補</span>
          <span><i className="am-g" data-k="held" />指定（いま使えない）</span>
        </p>
      )}
      {!check && !sel && <ExpertHint items={hidden.map((r) => r.label)} />}
    </div>
  );
}

/** 変える面へ。行き先はアプリの中の道だけ（それ以外は出さない）。 */
function EditLink({ row, className, label, children }: { row: AiMapRow; className: string; label?: string; children: ReactNode }) {
  const to = row.edit.to.startsWith("/") && !row.edit.to.startsWith("//") ? row.edit.to : "/settings";
  return <Link to={to} state={row.edit.anchor ? { anchor: row.edit.anchor } : null} className={className} aria-label={label} title={label} data-testid={`ai-map-edit-${row.id}`}>{children}</Link>;
}

/** 開いた行: 道すじを言葉で（指定 → いま → 次）・細かい値・変える所。 */
function Panel({ row: r, byId, rests }: { row: AiMapRow; byId: Map<string, PlaceLook>; rests: Map<string, RestView> }) {
  const off = isOff(r);
  const moved = !!r.chosen?.place && r.chosen.place !== r.now?.place;
  const hops: { k: string; kind: CellKind; place: PlaceLook | undefined; model: string | null; note: string; usable: boolean }[] = [];
  if (r.chosen?.place && (moved || (off && !r.now))) {
    const p = byId.get(r.chosen.place);
    hops.push({ k: "指定", kind: "held", place: p, model: r.chosen.model, note: off || !p || p.state === "ready" ? "" : stateOf(p, rests.get(p.id)?.rest), usable: true });
  }
  const dead = !!r.warn && !r.now?.model;      // 動かせない所は「いま」と言わない
  const away = r.now?.ok === false || (!!r.now?.place && byId.get(r.now.place)?.type === "machine" && byId.get(r.now.place)?.state !== "ready");
  if (r.now && (r.now.place || r.now.model || r.now.reason)) hops.push({ k: off ? "入れると" : dead || away ? "指定" : "いま", kind: off || dead || away ? "held" : "now", place: r.now.place ? byId.get(r.now.place) : undefined, model: r.now.model, note: r.now.reason || (away && r.now.place && byId.get(r.now.place)?.state !== "ready" ? stateOf(byId.get(r.now.place)!, rests.get(r.now.place)?.rest) : away ? "いまは動きません" : r.now.ok === null ? "まだ確かめていない" : ""), usable: true });
  r.fallback.forEach((f, i) => { if (f.place !== r.now?.place || (f.model ?? null) !== (r.now?.model ?? null)) hops.push({ k: `次 ${i + 1}`, kind: i + 1, place: byId.get(f.place), model: f.model, note: f.usable === false ? "いまは使えない" : f.usable === null ? "まだ確かめていない" : "", usable: f.usable !== false }); });
  const facts = [...r.details.map((d) => [d.label, d.value]), ...(r.now && !off && r.outside !== "never" ? [["外", OUTSIDE[r.outside] + (r.limit ? `・${limitText(r.limit)}` : "")]] : [])];
  return (
    <div className="am-panel" data-testid={`ai-map-panel-${r.id}`}>
      <div className="am-pi">
      {r.warn && <p className="am-pw"><IconWarn />{r.warn.text}</p>}
      {hops.length > 0 && <ol className="am-hops">{hops.map((h, i) => (
        <li key={i}><span className="am-hk">{h.k}</span><Glyph place={h.place} kind={h.kind} usable={h.usable} />
          <span className="am-hv"><b>{h.model ?? h.place?.name ?? "頼むと決まる"}</b>{h.model && h.place && <span>{h.place.name}</span>}{h.note && <span className="am-hn">{h.note}</span>}</span></li>
      ))}</ol>}
      {facts.length > 0 && <dl className="am-facts num">{facts.map(([k, v]) => <div key={k}><dt>{k}</dt><dd>{v}</dd></div>)}</dl>}
      </div>
      <EditLink row={r} className="am-btn am-edit">{r.edit.where}で変える<IconGo /></EditLink>
    </div>
  );
}
