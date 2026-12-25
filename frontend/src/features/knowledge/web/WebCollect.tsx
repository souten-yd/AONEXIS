/** Knowledge ›「入れる」の「Web から集める」（サイトの巡回。Web 収集 W3 と 2026-12-26 の刷新）。
 *
 *  - URL を入れると、その場で巡回してよいか（robots.txt）を示す（GET /web-collector/check）。
 *  - bot を断っているサイトは既定で取らない。設定を変えられるのは settings.manage を持つ人だけで、入れるときに確認を 1 回取る
 *    （相手の意思に反すること・利用規約・間隔 10 秒以上・ログインや CAPTCHA は回避しない）。変えたサイトの一覧と元に戻す操作は下の折りたたみ。
 *  - 巡回の行: 状態、新しい・変わった・同じ、PDF の数、取れなかった理由、Knowledge に入れる、くり返しと次の予定。
 *  - 既定（エキスパート切）に出すのは毎回使う操作と要対応の印だけ。上限の数値・要求数はエキスパートの中。
 *  API の約束は docs/PLAN-knowledge-patent-refresh.md §4。 */
import { useEffect, useState } from "react";
import { useExpert } from "../../../components/ExpertSwitch";
import { BottomSheet, ConfirmDialog, DropdownMenu, primaryButtonClass, secondaryButtonClass, type MenuItem } from "../../../components/ui";
import { IconDots } from "../../../components/icons";
import { useAuth, useToasts } from "../../../stores";
import {
  robotsDenied, useCrawlActions, useCrawlPages, useCrawlSkipped, useCrawls, useSiteCheck, useSiteRules,
  type Crawl, type CrawlScope, type RepeatHours, type SiteCheck, type SiteMode,
} from "../../../api/webCollector";
import { Fold } from "../../news/settingsUi";
import { JobProgress } from "../JobProgress";
import { collectionLabels, useCollections } from "../collections";

const input = "min-h-11 w-full min-w-0 rounded-xl border border-zinc-300 bg-white px-3 text-base sm:text-sm dark:border-zinc-700 dark:bg-zinc-900";
const select = "min-h-11 min-w-0 max-w-full rounded-xl border border-zinc-300 bg-white px-2 text-sm dark:border-zinc-700 dark:bg-zinc-900";
const textButton = "min-h-11 rounded-lg px-2 text-sm text-accent-700 underline-offset-2 hover:underline disabled:opacity-40 dark:text-accent-300";
const STATE: Record<string, [string, string]> = {
  active: ["巡回中", "text-accent-700 dark:text-accent-300"], paused: ["止まっています", "text-amber-700 dark:text-amber-300"],
  finished: ["終わりました", "text-zinc-600 dark:text-zinc-300"], cancelled: ["取り消しました", "text-zinc-500"],
};
export const REPEATS: ReadonlyArray<readonly [RepeatHours, string]> = [[0, "1 回だけ"], [24, "毎日"], [168, "毎週"], [720, "毎月"]];
const SCOPES: ReadonlyArray<readonly [CrawlScope, string]> = [["path", "この場所の下だけ"], ["site", "サイトの全体"]];
/** 取れなかった・対象外の理由（backend/app/web_collector/crawl.py の TERMINAL と同じ語）。知らない語はそのまま出す。 */
export const SKIP_LABEL: Record<string, string> = {
  robots_denied: "サイトが断っている（robots.txt）", noindex: "登録を断る印がある（noindex）", blocked: "アクセスを断られた",
  login_required: "ログインが要る", captcha: "ロボット確認が出た", needs_js: "JavaScript が要る（「Web 収集のブラウザ」を入れると読めます）",
  out_of_scope: "範囲の外へ転送された", duplicate: "同じ中身がもうある", unsupported: "読めない種類", too_large: "大きすぎる", empty: "本文が無い",
  timeout: "時間切れ", http_error: "取れない", security_rejected: "安全の検査で止めた", cancelled: "取り消した", budget_exhausted: "上限に達した",
};
const skipLabel = (status: string) => SKIP_LABEL[status] ?? status;
const LAST_COLLECTION = "controldeck.knowledge.intake-collection";
export const rememberedCollection = () => { try { return localStorage.getItem(LAST_COLLECTION) ?? ""; } catch { return ""; } };
export const rememberCollection = (name: string) => { try { localStorage.setItem(LAST_COLLECTION, name); } catch { /* 覚えられない環境 */ } };

function httpUrl(text: string): string {
  const t = text.trim();
  if (/\s/.test(t) || !/^(https?:\/\/)?[^\s/.]+(\.[^\s/.]+)*\.[a-z]{2,}([/:?#].*)?$/i.test(t)) return "";
  try { return new URL(/^https?:\/\//i.test(t) ? t : `https://${t}`).href; } catch { return ""; }
}
function hostOf(url: string) { try { return new URL(url).host; } catch { return url; } }
function useDebounced<T>(value: T, ms: number): T {
  const [out, setOut] = useState(value);
  useEffect(() => { const t = setTimeout(() => setOut(value), ms); return () => clearTimeout(t); }, [value, ms]);
  return out;
}
function when(t: number | null | undefined) {
  return t ? new Date(t * 1000).toLocaleString("ja-JP", { month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit" }) : "";
}

/** 断っているサイトも取る設定に変える前の確認（1 回）。 */
function AllowConfirm({ host, unknown, busy, onConfirm, onClose }: { host: string; unknown: boolean; busy: boolean; onConfirm: () => void; onClose: () => void }) {
  return (
    <ConfirmDialog title={`${host} を、断られていても取る設定にしますか？`} confirmLabel="設定を変える" danger={false} busy={busy} onConfirm={onConfirm} onClose={onClose}
      message={unknown ? "このサイトが bot の巡回を断っているか、確かめられませんでした。設定を変えると、確かめないまま取ります。"
        : "このサイトは robots.txt で bot の巡回を断っています。設定を変えると、その意思に反して取ります。"}>
      <ul className="mt-3 list-disc space-y-1 pl-5 text-sm leading-relaxed text-zinc-600 dark:text-zinc-400" data-testid="crawl-allow-terms">
        <li>サイトの利用規約は自分で確かめてください。</li>
        <li>巡回だけでなく、アシスタントや調査がこのサイトのページを読む・保存するときにも効きます。</li>
        <li>巡回の間隔は 10 秒以上あけ、同じサイトの中だけを上限つきで読みます。</li>
        <li>ログイン・CAPTCHA・アクセスの制限は回避しません（そこで止まります）。</li>
        <li>この変更は記録に残ります。あとで元に戻せます。</li>
      </ul>
    </ConfirmDialog>
  );
}

/** 巡回してよいかの知らせ（URL の下）。断っているサイトは、設定を変えるスイッチをここに出す。 */
function SiteStatus({ check, canManage, onMode, busy }: { check: SiteCheck; canManage: boolean; onMode: (mode: SiteMode) => void; busy: boolean }) {
  const denied = check.robots !== "allowed";
  const tone = check.allowed && !denied ? "border-emerald-200 bg-emerald-50 text-emerald-900 dark:border-emerald-800 dark:bg-emerald-500/10 dark:text-emerald-100"
    : "border-amber-300 bg-amber-50 text-amber-900 dark:border-amber-700 dark:bg-amber-500/10 dark:text-amber-100";
  const delay = check.crawl_delay ? `サイトの指定で ${check.crawl_delay} 秒ずつあけます。` : "";
  let text: string;
  if (check.mode === "deny") text = "このサイトは「いつも取らない」にしています。";
  else if (denied && check.mode === "allow") text = "このサイトは bot の巡回を断っています（robots.txt）が、取る設定にしてあります。間隔は 10 秒以上あけます。";
  else if (check.robots === "denied") text = "このサイトは bot の巡回を断っています（robots.txt）。既定では巡回しません。";
  else if (check.robots === "unknown") text = "robots.txt を読めませんでした。断っている扱いにして、既定では巡回しません。";
  else text = `巡回できます（robots.txt が許しています）。${delay}`;
  return (
    <div role="status" data-testid="crawl-check" data-robots={check.robots} data-mode={check.mode} data-allowed={check.allowed ? "yes" : "no"}
      className={`space-y-1 rounded-xl border px-3 py-2 text-sm leading-relaxed ${tone}`}>
      <p><span className="font-medium">{check.host}</span>: {text}</p>
      {check.reason && denied && <p className="text-xs opacity-80 [overflow-wrap:anywhere]">{check.reason}</p>}
      {denied && check.mode !== "deny" && (canManage ? (
        <label className="flex min-h-11 cursor-pointer items-center gap-2 text-sm font-medium">
          <button type="button" role="switch" aria-checked={check.mode === "allow"} aria-label={`${check.host} は断られていても取る`} disabled={busy}
            data-testid="crawl-allow-switch" onClick={() => onMode(check.mode === "allow" ? "default" : "allow")}
            className={`relative h-6 w-11 shrink-0 rounded-full transition disabled:opacity-50 ${check.mode === "allow" ? "bg-accent-600" : "bg-zinc-400 dark:bg-zinc-600"}`}>
            <span className={`absolute top-0.5 h-5 w-5 rounded-full bg-white shadow transition-all ${check.mode === "allow" ? "left-[22px]" : "left-0.5"}`} />
          </button>
          <span>このサイトは断られていても取る（{check.mode === "allow" ? "入" : "切"}）</span>
        </label>
      ) : (
        <p className="text-xs" data-testid="crawl-allow-locked">この設定を変えられるのは、設定を管理できる人だけです。</p>
      ))}
      {check.mode === "deny" && canManage && (
        <button type="button" className={`${textButton} -ml-2 !text-inherit underline`} disabled={busy} onClick={() => onMode("default")}>元に戻す（robots.txt に従う）</button>
      )}
    </div>
  );
}

/** 取れたページの一覧（行を開いたとき）。 */
function Pages({ id }: { id: string }) {
  const { data } = useCrawlPages(id, true);
  if (!data) return null;
  const CHANGE: Record<string, string> = { new: "新しい", changed: "変わった", same: "同じ", gone: "無くなった" };
  return (
    <ul className="max-h-56 space-y-1 overflow-y-auto text-xs" data-testid="crawl-pages">
      {data.length === 0 && <li className="text-zinc-500">まだ取れたページはありません</li>}
      {data.map((p) => (
        <li key={p.url} className="flex min-w-0 items-baseline gap-1.5 text-zinc-700 dark:text-zinc-300" title={p.url}>
          {p.kind === "pdf" && <span className="shrink-0 rounded bg-zinc-100 px-1 text-[10px] font-medium dark:bg-zinc-800">PDF</span>}
          <span className="min-w-0 flex-1 truncate">{p.title || p.url}</span>
          {p.change && <span className="shrink-0 text-zinc-500">{CHANGE[p.change] ?? p.change}</span>}
          {p.knowledge_ref && (p.stale ? <span className="shrink-0 text-amber-700 dark:text-amber-300">入れた後に変わった</span> : <span className="shrink-0 text-emerald-700 dark:text-emerald-300">入れた</span>)}
          <span className="num shrink-0 text-zinc-400">{p.chars.toLocaleString()} 字</span>
        </li>
      ))}
    </ul>
  );
}

/** 取れなかった・対象外のページと理由（行の「取れなかった n」を押したとき）。 */
function Skipped({ id }: { id: string }) {
  const { data, isError } = useCrawlSkipped(id, true);
  if (isError) return <p className="text-xs text-zinc-500">理由の一覧を読めませんでした。</p>;
  if (!data) return null;
  return (
    <ul className="max-h-48 space-y-1 overflow-y-auto text-xs" data-testid="crawl-skipped">
      {data.map((p) => (
        <li key={p.url} className="min-w-0 sm:flex sm:items-baseline sm:gap-2">
          <span className="block min-w-0 truncate text-zinc-600 sm:flex-1 dark:text-zinc-300" title={p.url}>{p.url}</span>
          <span className="block text-amber-700 sm:max-w-[60%] sm:shrink-0 dark:text-amber-300">{skipLabel(p.status)}{p.http_status >= 400 ? `（${p.http_status}）` : ""}</span>
        </li>
      ))}
    </ul>
  );
}

/** 集めた物を Knowledge に入れる（置き場所を選ぶ。既定は「まだ入れていない物の全部」）。 */
function ImportSheet({ crawl, pending, onClose }: { crawl: Crawl; pending: number; onClose: () => void }) {
  const show = useToasts((s) => s.show);
  const act = useCrawlActions();
  const { data: cols } = useCollections();
  const mine = (cols ?? []).filter((c) => !c.fixed && c.shard !== "standards" && c.shard !== "news" && c.category !== "conversation");
  const [collection, setCollection] = useState(crawl.collection || rememberedCollection());
  const chosen = mine.some((c) => c.collection === collection) ? collection : mine[0]?.collection ?? "";
  const [jobId, setJobId] = useState<string | null>(null);
  const start = () => act.importTo.mutate({ id: crawl.id, collection: chosen }, {
    onSuccess: ({ job_id }) => { rememberCollection(chosen); setJobId(job_id); },
    onError: (e) => show(e instanceof Error ? e.message : "入れられませんでした", "error"),
  });
  return (
    <BottomSheet title="Knowledge に入れる" onClose={onClose}>
      <div className="space-y-3" data-testid="crawl-import">
        <p className="text-sm leading-relaxed text-zinc-600 dark:text-zinc-300">
          <span className="font-medium">{hostOf(crawl.root)}</span> で集めた物のうち、まだ入れていない <span className="num font-semibold">{pending.toLocaleString()}</span> 件を入れます。入れた資料は「資料」に並び、探せます。
        </p>
        {mine.length === 0 ? (
          <p className="text-sm text-zinc-500">入れる先の置き場所がありません。下の「置き場所」の ＋ で 1 つ作ってください。</p>
        ) : (
          <label className="block text-xs font-medium text-zinc-500">置き場所
            <select className={`${select} mt-1 w-full`} value={chosen} onChange={(e) => setCollection(e.target.value)} data-testid="crawl-import-collection">
              {mine.map((c) => <option key={c.collection} value={c.collection}>{c.label || c.collection}</option>)}
            </select>
          </label>
        )}
        {jobId ? (
          <JobProgress jobId={jobId} onFinished={(job) => {
            if (job.status === "succeeded") { show("Knowledge に入れました"); onClose(); } else { setJobId(null); show(job.error || "入れられませんでした", "error"); }
          }} />
        ) : (
          <button type="button" className={`${primaryButtonClass} w-full`} disabled={!chosen || act.importTo.isPending} onClick={start} data-testid="crawl-import-start">入れる</button>
        )}
      </div>
    </BottomSheet>
  );
}

function Row({ c, can, labels }: { c: Crawl; can: boolean; labels: Record<string, string> }) {
  const expert = useExpert();
  const act = useCrawlActions();
  const show = useToasts((s) => s.show);
  const [open, setOpen] = useState<"pages" | "skipped" | null>(null);
  const [importing, setImporting] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const [label, tone] = c.running ? STATE.active : (STATE[c.state] ?? STATE.finished);
  const fail = (e: unknown) => show(e instanceof Error ? e.message : "できませんでした", "error");
  const path = (() => { try { const u = new URL(c.root); return u.pathname === "/" ? "" : u.pathname; } catch { return ""; } })();
  const resumable = !c.running && (c.state === "paused" || c.state === "finished" || c.state === "active") && c.counts.queued !== undefined;
  const pending = c.to_import ?? Math.max(0, c.saved - (c.imported ?? 0));
  const again = c.state === "finished";      // 終わった巡回の「再開」は、もう一度集めて前の回と比べる
  const compared = Boolean(c.changes) && c.run_no !== 1;      // 1 回目は比べる相手が無いので「新しい・変わった」を出さない
  const skippedTotal = Object.values(c.skipped ?? {}).reduce((a, b) => a + b, 0);
  const topSkip = Object.entries(c.skipped ?? {}).sort((a, b) => b[1] - a[1])[0];
  const menu: MenuItem[] = [
    ...(c.running ? [{ label: "止める", onSelect: () => act.stop.mutate(c.id, { onError: fail }) }] : []),
    ...(resumable ? [{ label: again ? "もう一度集める" : "続きから集める", onSelect: () => act.resume.mutate(c.id, { onError: fail }) }] : []),
    ...(c.state !== "cancelled" && c.state !== "finished" ? [{ label: "取り消す", onSelect: () => act.cancel.mutate(c.id, { onError: fail }) }] : []),
    { label: "記録を消す", danger: true, separated: true, onSelect: () => setDeleting(true) },
  ];
  return (
    <li className="space-y-2 rounded-xl border border-zinc-200 p-3 dark:border-zinc-700" data-testid="crawl-row">
      <div className="flex items-start gap-2">
        <button type="button" className="min-h-11 min-w-0 flex-1 text-left" onClick={() => setOpen(open === "pages" ? null : "pages")} aria-expanded={open === "pages"}
          aria-label={`${hostOf(c.root)}${path} の取れたページ`}>
          <span className="block truncate text-sm font-semibold">{hostOf(c.root)}<span className="font-normal text-zinc-500">{path}</span></span>
          <span className="num block text-xs text-zinc-500"><span className={`font-medium ${tone}`} data-testid="crawl-state">{label}</span> · {c.done} / {c.total} 件 · 保存 {c.saved} 件</span>
        </button>
        {can && c.running && <button type="button" className={`${secondaryButtonClass} shrink-0 !px-3`} disabled={act.stop.isPending} onClick={() => act.stop.mutate(c.id, { onError: fail })}>止める</button>}
        {can && !c.running && resumable && c.state === "paused" && <button type="button" className={`${secondaryButtonClass} shrink-0 !px-3`} disabled={act.resume.isPending} onClick={() => act.resume.mutate(c.id, { onError: fail })}>続きから</button>}
        {can && <DropdownMenu ariaLabel={`${hostOf(c.root)} の巡回の操作`} trigger={<IconDots />} items={menu} />}
      </div>
      {c.note && <p className="text-xs text-amber-700 dark:text-amber-300" data-testid="crawl-note">{c.note}</p>}
      {(compared || Boolean(c.files) || skippedTotal > 0) && (
        <p className="num flex flex-wrap items-center gap-x-3 gap-y-0.5 text-xs text-zinc-600 dark:text-zinc-300" data-testid="crawl-changes">
          {compared && c.changes && <><span>新しい <b className="font-semibold">{c.changes.new}</b></span><span>変わった <b className="font-semibold">{c.changes.changed}</b></span><span>同じ {c.changes.same}</span>{c.changes.gone ? <span>無くなった {c.changes.gone}</span> : null}</>}
          {Boolean(c.files) && <span>PDF {c.files}</span>}
          {skippedTotal > 0 && (
            <button type="button" className="min-h-9 text-amber-700 underline underline-offset-2 dark:text-amber-300" aria-expanded={open === "skipped"} data-testid="crawl-skipped-open"
              onClick={() => setOpen(open === "skipped" ? null : "skipped")}>取れなかった {skippedTotal}{topSkip ? `（${skipLabel(topSkip[0])}${Object.keys(c.skipped ?? {}).length > 1 ? " ほか" : ""}）` : ""}</button>
          )}
        </p>
      )}
      {(c.saved > 0 || c.repeat_hours !== undefined) && (
        <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
          {can && pending > 0 && <button type="button" className={`${c.running ? secondaryButtonClass : primaryButtonClass} !px-3`} onClick={() => setImporting(true)} data-testid="crawl-import-open">Knowledge に入れる（{pending.toLocaleString()}）</button>}
          {c.saved > 0 && pending === 0 && c.imported !== undefined && <span className="text-xs text-emerald-700 dark:text-emerald-300" data-testid="crawl-imported">Knowledge に入れてあります（{c.imported.toLocaleString()} 件）</span>}
          {c.repeat_hours !== undefined && (
            <label className="flex items-center gap-1.5 text-xs text-zinc-500">くり返し
              <select className={`${select} text-xs`} value={c.repeat_hours} disabled={!can || act.patch.isPending} aria-label={`${hostOf(c.root)} のくり返し`} data-testid="crawl-repeat"
                onChange={(e) => act.patch.mutate({ id: c.id, repeat_hours: Number(e.target.value) as RepeatHours }, { onError: fail })}>
                {REPEATS.map(([h, name]) => <option key={h} value={h}>{name}</option>)}
              </select>
            </label>
          )}
          {Boolean(c.repeat_hours) && c.next_run_at ? <span className="num text-xs text-zinc-500" data-testid="crawl-next">次は {when(c.next_run_at)}</span> : null}
          {c.collection && <span className="text-xs text-zinc-500">終わると「{labels[c.collection] ?? c.collection}」へ自動で入れます</span>}
        </div>
      )}
      {open === "pages" && <Pages id={c.id} />}
      {open === "skipped" && <Skipped id={c.id} />}
      {expert && (
        <p className="num text-[11px] text-zinc-400" data-testid="crawl-usage">
          上限 {c.limits.max_pages} ページ・深さ {c.limits.max_depth}・間隔 {c.limits.interval} 秒 / 要求 {c.usage.requests} 回・{(c.usage.bytes / 1024).toFixed(0)} KiB・{c.usage.elapsed} 秒
          {c.scope ? ` / 範囲 ${c.scope === "site" ? "サイトの全体" : "場所の下"}` : ""}{c.mode && c.mode !== "default" ? ` / 設定 ${c.mode}` : ""}
        </p>
      )}
      {importing && <ImportSheet crawl={c} pending={pending} onClose={() => setImporting(false)} />}
      {deleting && (
        <ConfirmDialog title="巡回の記録を消しますか？" message="この巡回の記録と、集めた本文を消します。Knowledge に入れた資料は残ります。取り消せません。"
          confirmLabel="消す" busy={act.remove.isPending} onClose={() => setDeleting(false)}
          onConfirm={() => act.remove.mutate(c.id, { onSuccess: () => { setDeleting(false); show("消しました"); }, onError: fail })} />
      )}
    </li>
  );
}

/** 既定と違う設定にしたサイトの一覧（元に戻す・いつも取らない・断られていても取る）。 */
function SiteRules({ canManage, onAllow, onMode, busy }: { canManage: boolean; onAllow: (host: string) => void; onMode: (host: string, mode: SiteMode) => void; busy: boolean }) {
  const expert = useExpert();
  const { data } = useSiteRules();
  const [host, setHost] = useState("");
  const clean = host.trim().replace(/^https?:\/\//i, "").replace(/\/.*$/, "").toLowerCase();
  if (!data?.length && !canManage) return null;
  return (
    <Fold id="crawl-sites" title={`サイトごとの設定${data?.length ? `（${data.length}）` : ""}`}>
      <p className="text-xs leading-relaxed text-zinc-500">既定は robots.txt に従います（断っているサイトは取りません）。ここで変えた設定は、巡回と、アシスタントや調査がページを読む・保存するときの両方に効きます。</p>
      {data && data.length > 0 ? (
        <ul className="divide-y divide-zinc-100 dark:divide-zinc-800" data-testid="crawl-sites">
          {data.map((s) => (
            <li key={s.host} className="flex flex-wrap items-center gap-x-2 gap-y-1 py-1.5">
              <span className="min-w-0 flex-1 basis-40">
                <span className="block truncate text-sm font-medium">{s.host}</span>
                <span className={`block text-xs ${s.mode === "allow" ? "text-amber-700 dark:text-amber-300" : "text-zinc-500"}`}>
                  {s.mode === "allow" ? "断られていても取る" : "いつも取らない"}{expert && ` · ${s.by} · ${when(s.updated_at)}`}
                </span>
              </span>
              {canManage && (
                <>
                  <button type="button" className={textButton} disabled={busy} onClick={() => onMode(s.host, "default")}>元に戻す</button>
                  {s.mode === "allow" && <button type="button" className={textButton} disabled={busy} onClick={() => onMode(s.host, "deny")}>いつも取らない</button>}
                </>
              )}
            </li>
          ))}
        </ul>
      ) : <p className="text-sm text-zinc-500">設定を変えたサイトはありません。</p>}
      {canManage ? (
        <form className="flex flex-wrap items-center gap-2" onSubmit={(e) => { e.preventDefault(); if (clean) { onMode(clean, "deny"); setHost(""); } }}>
          <input className={`${input} flex-1 basis-40`} value={host} onChange={(e) => setHost(e.target.value)} placeholder="example.com" aria-label="設定するサイト（ホスト名）" inputMode="url" autoCapitalize="none" />
          <button type="submit" className={`${secondaryButtonClass} !px-3`} disabled={!clean || busy}>いつも取らない</button>
          <button type="button" className={`${secondaryButtonClass} !px-3`} disabled={!clean || busy} onClick={() => { onAllow(clean); setHost(""); }}>断られていても取る</button>
        </form>
      ) : <p className="text-xs text-zinc-500">設定を変えられるのは、設定を管理できる人だけです。</p>}
    </Fold>
  );
}

export function WebCollect({ preset }: {
  /** 「入れる」の口から渡された URL（押すたびに n が変わる） */
  preset?: { url: string; n: number };
}) {
  const canFn = useAuth((s) => s.can);
  const can = canFn("workflows.edit");
  const canManage = canFn("settings.manage");
  const expert = useExpert();
  const { data } = useCrawls();
  const { data: cols } = useCollections();
  const labels = collectionLabels(cols);
  const mine = (cols ?? []).filter((c) => !c.fixed && c.shard !== "standards" && c.shard !== "news" && c.category !== "conversation");
  const act = useCrawlActions();
  const show = useToasts((s) => s.show);
  const [url, setUrl] = useState("");
  const [scope, setScope] = useState<CrawlScope>("path");
  const [repeat, setRepeat] = useState<RepeatHours>(0);
  const [collection, setCollection] = useState("");
  const [options, setOptions] = useState(false);
  const [pages, setPages] = useState(50);
  const [depth, setDepth] = useState(2);
  const [interval, setInterval_] = useState(2);
  const [allowing, setAllowing] = useState<string | null>(null);
  const [refused, setRefused] = useState<SiteCheck | null>(null);   // 始めようとして断られた（409）。check が無い・古いサーバーでも知らせる
  useEffect(() => { if (preset?.url) { setUrl(preset.url); setRefused(null); } }, [preset?.n]); // eslint-disable-line react-hooks/exhaustive-deps
  const target = useDebounced(httpUrl(url), 400);
  const check = useSiteCheck(target);
  const info: SiteCheck | null = target ? check.data ?? null : null;
  // 始めるときに断られた（409）なら、先の確認（check）が「できる」でも、断られた方を出す
  const shown = refused && target && refused.host === hostOf(target) ? refused : info;
  const blocked = shown ? !shown.allowed : false;
  const setMode = (host: string, mode: SiteMode) => act.setSite.mutate({ host, mode }, {
    onSuccess: () => { setRefused(null); show(mode === "allow" ? `${host} は、断られていても取る設定にしました` : mode === "deny" ? `${host} は、いつも取らない設定にしました` : `${host} を元に戻しました（robots.txt に従います）`); },
    onError: (e) => show(e instanceof Error ? e.message : "変えられませんでした", "error"),
  });
  const go = () => act.start.mutate({
    url: httpUrl(url) || url.trim(), max_pages: pages, max_depth: depth, interval, scope, repeat_hours: repeat, ...(collection ? { collection } : {}),
  }, {
    onSuccess: () => { setUrl(""); setRefused(null); show(repeat ? "巡回を始めました（くり返します）" : "巡回を始めました"); },
    onError: (e) => {
      const denied = robotsDenied(e);
      if (denied) setRefused({ url: url.trim(), host: denied.host || hostOf(url.trim()), allowed: false, robots: "denied", reason: denied.message, crawl_delay: null, mode: "default" });
      else show(e instanceof Error ? e.message : "始められませんでした", "error");
    },
  });
  const summary = [SCOPES.find(([id]) => id === scope)?.[1], REPEATS.find(([h]) => h === repeat)?.[1], collection ? `終わったら「${labels[collection] ?? collection}」へ入れる` : "Knowledge へはあとで入れる"].join(" · ");
  return (
    <section aria-label="Web から集める" data-testid="web-collect" id="web-collect" className="mt-6 scroll-mt-16 space-y-3">
      <div>
        <h2 className="text-sm font-semibold">Web から集める</h2>
        <p className="mt-0.5 text-xs leading-relaxed text-zinc-500">公開のサイトを少しずつ読んで集めます。bot を断っているサイトは、既定では巡回しません。</p>
      </div>
      {can ? (
        <form className="space-y-2" onSubmit={(e) => { e.preventDefault(); if (url.trim() && !blocked) go(); }}>
          <div className="flex gap-2">
            <input className={input} value={url} onChange={(e) => { setUrl(e.target.value); setRefused(null); }} placeholder="https://example.com/docs/" inputMode="url" autoCapitalize="none"
              aria-label="巡回するサイトの URL" data-testid="crawl-url" />
            <button type="submit" disabled={!url.trim() || blocked || act.start.isPending} className={`${primaryButtonClass} shrink-0`} data-testid="crawl-start">始める</button>
          </div>
          {shown && <SiteStatus check={shown} canManage={canManage} busy={act.setSite.isPending}
            onMode={(mode) => (mode === "allow" ? setAllowing(shown.host) : setMode(shown.host, mode))} />}
          {target && check.isFetching && !shown && <p className="text-xs text-zinc-500" role="status">巡回してよいかを確かめています…</p>}
          <div className="flex flex-wrap items-center gap-x-2 text-xs text-zinc-500">
            <span data-testid="crawl-summary">{summary}</span>
            <button type="button" className={`${textButton} !text-xs`} aria-expanded={options} onClick={() => setOptions(!options)} data-testid="crawl-options-toggle">{options ? "閉じる" : "変える"}</button>
          </div>
          {options && (
            <div className="grid gap-2 rounded-xl border border-zinc-200 p-3 sm:grid-cols-3 dark:border-zinc-700" data-testid="crawl-options">
              <label className="block text-xs text-zinc-500">集める範囲
                <select className={`${select} mt-1 w-full`} value={scope} onChange={(e) => setScope(e.target.value as CrawlScope)} data-testid="crawl-scope">
                  {SCOPES.map(([id, name]) => <option key={id} value={id}>{name}</option>)}
                </select>
              </label>
              <label className="block text-xs text-zinc-500">くり返し
                <select className={`${select} mt-1 w-full`} value={repeat} onChange={(e) => setRepeat(Number(e.target.value) as RepeatHours)} data-testid="crawl-repeat-new">
                  {REPEATS.map(([h, name]) => <option key={h} value={h}>{name}</option>)}
                </select>
              </label>
              <label className="block text-xs text-zinc-500">Knowledge へ
                <select className={`${select} mt-1 w-full`} value={collection} onChange={(e) => setCollection(e.target.value)} data-testid="crawl-collection">
                  <option value="">あとで入れる（選んで入れる）</option>
                  {mine.map((c) => <option key={c.collection} value={c.collection}>終わったら「{c.label || c.collection}」へ</option>)}
                </select>
              </label>
            </div>
          )}
          {expert && (
            <div className="grid grid-cols-3 gap-2 text-xs text-zinc-500" data-testid="crawl-limits">
              <label>ページ数<input type="number" min={1} max={200} className={input} value={pages} onChange={(e) => setPages(Number(e.target.value))} /></label>
              <label>深さ<input type="number" min={0} max={3} className={input} value={depth} onChange={(e) => setDepth(Number(e.target.value))} /></label>
              <label>間隔（秒）<input type="number" min={1} max={30} className={input} value={interval} onChange={(e) => setInterval_(Number(e.target.value))} /></label>
            </div>
          )}
        </form>
      ) : <p className="text-sm text-zinc-500">巡回を始める権限がありません。</p>}
      {(data ?? []).length > 0 && <ul className="space-y-2" data-testid="crawl-list">{data!.map((c) => <Row key={c.id} c={c} can={can} labels={labels} />)}</ul>}
      <SiteRules canManage={canManage} busy={act.setSite.isPending} onAllow={setAllowing} onMode={setMode} />
      {allowing && (
        <AllowConfirm host={allowing} unknown={info?.host === allowing && info.robots === "unknown"} busy={act.setSite.isPending} onClose={() => setAllowing(null)}
          onConfirm={() => act.setSite.mutate({ host: allowing, mode: "allow" }, {
            onSuccess: () => { show(`${allowing} は、断られていても取る設定にしました`); setRefused(null); setAllowing(null); },
            onError: (e) => { show(e instanceof Error ? e.message : "変えられませんでした", "error"); setAllowing(null); },
          })} />
      )}
    </section>
  );
}
