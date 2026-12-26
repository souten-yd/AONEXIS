/** 期限を「時間の上の位置」で見せる 2 つの形。
 *  - DeadlineRail: 一覧の上。全案件の次の期限を 1 本の線（今日 → 1 年先）に点で並べ、手を打つもの（超過・14 日以内）を下に挙げる。
 *  - CaseTimeline: 案件の「期限」。記録した出来事（過去）→ 今日 → 期限の目安（これから）を 1 本の縦の線でつなぐ。
 *  2026-11-29 利用者「使いやすい UI/UX・見てて楽しくなるデザイン」。これまでは文字の一覧だけで、期限の遠さと、超過した案件が
 *  一覧のどこにあるかが分からなかった。色と閾値は shared.tsx（urgencyOf）だけで決める。 */
import type { ReactNode } from "react";
import { Link } from "react-router-dom";
import type { CaseSummary, Deadline, PatentEvent } from "../../api/patents";
import { IconChevronRight } from "../../components/icons";
import { DeadlineChip, URGENCY_DOT, card, needsAction, subheading, urgencyOf } from "./shared";

const TODAY_AT = 16;      // 線の上の「今日」の位置（%）。左は超過の帯
const HORIZON = 365;      // 右端（日）。それより先は右端に寄せる
const TICKS: [number, string][] = [[30, "1 か月"], [90, "3 か月"], [180, "半年"], [365, "1 年"]];
/** 近い期限ほど間を広く取る（平方根）。1 年先まで等間隔だと、手を打つ 14 日以内が左端に固まって見分けられない。 */
function position(days: number) {
  if (days < 0) return Math.max(2, TODAY_AT - 3 - Math.min(11, Math.sqrt(-days) * 2));
  return TODAY_AT + (100 - TODAY_AT - 3) * Math.sqrt(Math.min(days, HORIZON) / HORIZON);
}

export function DeadlineRail({ cases }: { cases: CaseSummary[] }) {
  const dated = cases.filter((c) => c.next_deadline).sort((a, b) => a.next_deadline!.days_left - b.next_deadline!.days_left);
  if (dated.length === 0) return null;
  const urgent = dated.filter((c) => needsAction(c.next_deadline!.days_left));
  const shown = urgent.length > 0 ? urgent : dated.slice(0, 1);
  // 同じ位置に重なる点は、上下へ少しずらす
  const rows: number[] = [];
  const placed = dated.map((c) => {
    const x = position(c.next_deadline!.days_left);
    let row = 0;
    while (rows[row] !== undefined && x - rows[row] < 3.5) row += 1;
    rows[row] = x;
    return { c, x, row };
  });
  return (
    <section aria-labelledby="patent-rail-title" className={`${card} nx-enter mb-4`}>
      <div className="flex items-baseline gap-2">
        <h2 id="patent-rail-title" className="text-sm font-semibold">期限</h2>
        <p className="min-w-0 flex-1 truncate text-xs text-zinc-500">
          {urgent.length > 0 ? <>手を打つ期限が <span className="num font-semibold text-amber-700 dark:text-amber-300">{urgent.length}</span> 件あります</> : "14 日以内の期限はありません"}
        </p>
      </div>
      {/* 線と点は目で見るための図。同じ内容は下の一覧と各カードにあるので、読み上げからは外す */}
      <div aria-hidden className="relative mt-3 h-14 select-none">
        <div className="absolute inset-y-2 left-0 rounded-l-lg bg-amber-500/10" style={{ width: `${TODAY_AT}%` }} />
        <div className="absolute left-0 right-0 top-1/2 h-px bg-zinc-200 dark:bg-zinc-700" />
        <div className="absolute inset-y-1 w-px bg-accent-600 dark:bg-accent-400" style={{ left: `${TODAY_AT}%` }} />
        <span className="absolute -bottom-1 -translate-x-1/2 text-[10px] font-semibold text-accent-700 dark:text-accent-300" style={{ left: `${TODAY_AT}%` }}>今日</span>
        <span className="absolute -bottom-1 left-1 text-[10px] text-amber-700 dark:text-amber-300">超過</span>
        {TICKS.map(([d, label]) => (
          <span key={d} className="absolute -bottom-1 -translate-x-1/2 whitespace-nowrap text-[10px] text-zinc-400" style={{ left: `${position(d)}%` }}>{label}</span>
        ))}
        {placed.map(({ c, x, row }) => {
          const days = c.next_deadline!.days_left;
          return (
            <Link key={c.id} to={`/patents/${c.id}?s=deadlines`} tabIndex={-1} title={`${c.title} — ${c.next_deadline!.label}（${c.next_deadline!.due}）`}
              className={`absolute top-1/2 h-3.5 w-3.5 -translate-x-1/2 rounded-full ring-2 ring-white transition-transform hover:scale-125 dark:ring-zinc-900 ${URGENCY_DOT[urgencyOf(days)]} ${needsAction(days) ? "cd-calm nx-breathe" : ""}`}
              style={{ left: `${x}%`, marginTop: `${-7 + (row % 2 ? 1 : -1) * Math.ceil(row / 2) * 11}px` }} />
          );
        })}
      </div>
      <ul className="mt-3 divide-y divide-zinc-100 dark:divide-zinc-800">
        {shown.map((c) => (
          <li key={c.id}>
            <Link to={`/patents/${c.id}?s=deadlines`} aria-label={`${c.title} の期限を開く`} className="flex min-h-11 items-center gap-2 py-1.5 text-sm hover:text-accent-700 dark:hover:text-accent-300">
              <span className="min-w-0 flex-1">
                <span className="block truncate font-medium">{c.title}</span>
                <span className="block truncate text-xs text-zinc-500">{c.next_deadline!.label}<span className="num"> · {c.next_deadline!.due}</span></span>
              </span>
              <DeadlineChip days={c.next_deadline!.days_left} />
              <IconChevronRight className="shrink-0 text-zinc-400" aria-hidden />
            </Link>
          </li>
        ))}
      </ul>
    </section>
  );
}

/** PC（1360px〜）の案件の盤の主役。同じ線を大きく描き、左に「手を打つ期限」の数、右に近い順の期限を並べる。
 *  hot は、案件の一覧でいま指している案件（その点が大きくなり、名前が出る）。見た目は patents-desk.css。 */
export function DeadlineHero({ cases, hot, onHot }: { cases: CaseSummary[]; hot: number | null; onHot: (id: number | null) => void }) {
  const dated = cases.filter((c) => c.next_deadline).sort((a, b) => a.next_deadline!.days_left - b.next_deadline!.days_left);
  const urgent = dated.filter((c) => needsAction(c.next_deadline!.days_left));
  const shown = dated.slice(0, Math.max(4, Math.min(urgent.length, 6)));
  const rows: number[] = [];
  const placed = dated.map((c) => {
    const x = position(c.next_deadline!.days_left);
    let row = 0;
    while (rows[row] !== undefined && x - rows[row] < 2.2) row += 1;
    rows[row] = x;
    return { c, x, row };
  });
  const tally: [string, number, string][] = [
    ["超過", dated.filter((c) => urgencyOf(c.next_deadline!.days_left) === "over").length, "over"],
    ["14 日以内", dated.filter((c) => urgencyOf(c.next_deadline!.days_left) === "soon").length, "soon"],
    ["90 日以内", dated.filter((c) => urgencyOf(c.next_deadline!.days_left) === "near").length, "near"],
    ["その先", dated.filter((c) => urgencyOf(c.next_deadline!.days_left) === "far").length, "far"],
    ["期限なし", cases.length - dated.length, "none"],
  ];
  const hotCase = placed.find((p) => p.c.id === hot);
  return (
    <section aria-labelledby="patent-rail-title" className="lx-panel lx-enter pt-hero" data-hero="" data-testid="patent-hero">
      <div className="pt-hero-main">
        <div className="pt-hero-head">
          <div className="lx-stat" data-size="lg">
            <h2 id="patent-rail-title" className="k">期限</h2>
            <span className="v" data-alert={urgent.length > 0 || undefined}>{urgent.length}<small>件 · 手を打つ期限</small></span>
            <span className="s">{urgent.length > 0 ? "超過と 14 日以内。右の一覧から、その案件の期限へ行けます" : dated.length ? "14 日以内の期限はありません" : "出願日などの出来事を記録すると、期限の目安がここに並びます"}</span>
          </div>
          <dl className="pt-tally">
            {tally.map(([label, n, tone]) => (
              <div key={label} data-tone={tone} data-zero={n === 0 || undefined}><dt><i aria-hidden />{label}</dt><dd className="num">{n}</dd></div>
            ))}
          </dl>
        </div>
        <div aria-hidden className="pt-rail">
          <div className="pt-rail-over" style={{ width: `${TODAY_AT}%` }} />
          <div className="pt-rail-line" />
          {TICKS.map(([d, label]) => (
            <span key={d} className="pt-rail-tick" style={{ left: `${position(d)}%` }}><i />{label}</span>
          ))}
          <span className="pt-rail-today" style={{ left: `${TODAY_AT}%` }}><i />今日</span>
          <span className="pt-rail-tick" data-over="" style={{ left: "1%" }}>超過</span>
          {placed.map(({ c, x, row }, i) => {
            const days = c.next_deadline!.days_left;
            return (
              <Link key={c.id} to={`/patents/${c.id}?s=deadlines`} tabIndex={-1} title={`${c.title} — ${c.next_deadline!.label}（${c.next_deadline!.due}）`}
                onMouseEnter={() => onHot(c.id)} onMouseLeave={() => onHot(null)} data-hot={hot === c.id || undefined}
                className={`pt-dot ${URGENCY_DOT[urgencyOf(days)]}`}
                style={{ left: `${x}%`, marginTop: `${(row % 2 ? 1 : -1) * Math.ceil(row / 2) * 15}px`, "--i": i } as React.CSSProperties} />
            );
          })}
          {hotCase && (
            <span className="pt-rail-name" data-side={hotCase.x > 60 ? "left" : "right"} style={{ left: `${hotCase.x}%` }}>
              {hotCase.c.title}<small className="num">{hotCase.c.next_deadline!.due}</small>
            </span>
          )}
        </div>
      </div>
      <div className="pt-hero-list">
        <p className="lx-eyebrow">近い順</p>
        {shown.length === 0 ? <p className="pt-none">期限のある案件はまだありません。</p> : (
          <ul>
            {shown.map((c) => (
              <li key={c.id}>
                <Link to={`/patents/${c.id}?s=deadlines`} aria-label={`${c.title} の期限を開く`} className="lx-row pt-hero-row" data-hot={hot === c.id || undefined}
                  onMouseEnter={() => onHot(c.id)} onMouseLeave={() => onHot(null)}>
                  <span className="min-w-0 flex-1">
                    <span className="block truncate font-medium">{c.title}</span>
                    <span className="block truncate text-xs text-zinc-500">{c.next_deadline!.label}<span className="num"> · {c.next_deadline!.due}</span></span>
                  </span>
                  <DeadlineChip days={c.next_deadline!.days_left} />
                  <IconChevronRight className="shrink-0 text-zinc-400" aria-hidden />
                </Link>
              </li>
            ))}
          </ul>
        )}
      </div>
    </section>
  );
}

function localToday() {
  const d = new Date();
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
}

type Entry =
  | { type: "event"; date: string; event: PatentEvent }
  | { type: "today"; date: string }
  | { type: "deadline"; date: string; deadline: Deadline };

/** 出来事（過去）→ 今日 → 期限（これから）の縦の線。超過した期限は「今日」より上に来るので、過ぎたことが位置で分かる。 */
export function CaseTimeline({ events, deadlines, eventLabel, eventAction }: {
  events: PatentEvent[]; deadlines: Deadline[]; eventLabel: (e: PatentEvent) => string; eventAction?: (e: PatentEvent) => ReactNode;
}) {
  const today = localToday();
  const order = { event: 0, today: 1, deadline: 2 };
  const all: Entry[] = [
    ...events.map((event): Entry => ({ type: "event", date: event.date, event })),
    { type: "today", date: today },
    ...deadlines.map((deadline): Entry => ({ type: "deadline", date: deadline.due, deadline })),
  ];
  const entries = all.sort((a, b) => a.date.localeCompare(b.date) || order[a.type] - order[b.type]);
  const todayAt = entries.findIndex((e) => e.type === "today");
  return (
    <section aria-labelledby="patent-timeline-title">
      <h3 id="patent-timeline-title" className={`${subheading} mb-2`}>これまでとこれから</h3>
      <ol className="relative">
        {entries.map((e, i) => {
          const past = i < todayAt;
          const last = i === entries.length - 1;
          // 線: 今日までは実線、これからは破線
          const line = !last && <span aria-hidden className={`absolute left-[7px] top-6 -bottom-1 w-px ${past ? "bg-accent-600/40 dark:bg-accent-500/40" : "border-l border-dashed border-zinc-300 dark:border-zinc-600"}`} />;
          if (e.type === "today") {
            return (
              <li key="today" className="relative flex min-h-9 items-center gap-3 pb-1 pl-7">
                {line}
                <span aria-hidden className="cd-calm nx-breathe absolute left-0 top-2 h-[15px] w-[15px] rounded-full bg-accent-600 ring-4 ring-accent-600/15 dark:bg-accent-400" />
                <span className="text-xs font-semibold text-accent-700 dark:text-accent-300">今日</span>
                <span className="num text-xs text-zinc-500">{e.date}</span>
                <span aria-hidden className="h-px flex-1 bg-accent-600/30" />
              </li>
            );
          }
          if (e.type === "event") {
            return (
              <li key={`e${e.event.id}`} className="relative flex min-h-11 items-center gap-2 pb-1 pl-7 text-sm">
                {line}
                <span aria-hidden className="absolute left-[3px] top-[15px] h-[9px] w-[9px] rounded-full bg-accent-600/60 dark:bg-accent-500/60" />
                <span className="num shrink-0 text-xs text-zinc-500">{e.date}</span>
                <span className="min-w-0 flex-1 break-words">{eventLabel(e.event)}</span>
                {eventAction?.(e.event)}
              </li>
            );
          }
          const d = e.deadline;
          const u = urgencyOf(d.days_left);
          return (
            <li key={`d${d.key}`} className="relative pb-3 pl-7 pt-1.5 text-sm">
              {line}
              <span aria-hidden className={`absolute left-[1px] top-[11px] h-[13px] w-[13px] rounded-full ring-2 ring-white dark:ring-zinc-900 ${URGENCY_DOT[u]} ${needsAction(d.days_left) ? "cd-calm nx-breathe" : ""}`} />
              <span className="flex items-start gap-2">
                <span className="min-w-0 flex-1 break-words font-medium">{d.label}</span>
                <DeadlineChip days={d.days_left} />
              </span>
              <span className="num mt-0.5 block text-xs text-zinc-500">{d.due} · {d.basis}</span>
            </li>
          );
        })}
      </ol>
    </section>
  );
}
