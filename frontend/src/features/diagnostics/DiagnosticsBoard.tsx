/** Diagnostics の PC の盤の主役（Lux・docs/design-lux-desktop.md の「盤」）。
 *  左: 自己診断。注意と異常を上に大きく出し、正常は数だけにして畳む（開けば全部読める）。
 *  右: 本体の再起動を、時間の帯の上の印で見せる（更新・手動・異常・OOM）。下に異常の一覧。
 *  値は診断の要約（/diagnostics/summary）にある物だけ。 */
import { useState, type CSSProperties } from "react";
import { IconChevronDown } from "../../components/icons";
import "./diagnostics.css";

type Status = "ok" | "warn" | "fail";
interface Check { name: string; status: Status; detail: string; seconds: number }
interface Restart { ts: number; cause: string; details: string[] }
interface Oom { ts: number; process: string }

const LABEL: Record<Status, string> = { ok: "正常", warn: "注意", fail: "異常" };
const TAG: Record<Status, string> = { ok: "ok", warn: "warn", fail: "err" };
const clock = (ts: number, withDay: boolean) => new Date(ts * 1000).toLocaleString("ja-JP", withDay ? { month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit" } : { hour: "2-digit", minute: "2-digit" });
export const restartKind = (cause: string, noCause: string): "update" | "manual" | "bad" =>
  cause === "更新" ? "update" : cause === "手動・通常の再起動" || cause === noCause ? "manual" : "bad";

export function SelftestPanel({ overall, checks, busy, onRerun }: { overall: Status; checks: Check[]; busy: boolean; onRerun: () => void }) {
  const [open, setOpen] = useState(false);
  const loud = checks.filter((c) => c.status !== "ok").sort((a, b) => Number(b.status === "fail") - Number(a.status === "fail"));
  const calm = checks.filter((c) => c.status === "ok");
  const fails = loud.filter((c) => c.status === "fail").length, warns = loud.length - fails;
  return (
    <section className="dg-self" aria-labelledby="dg-self-h">
      <header className="dg-h">
        <h2 id="dg-self-h" className="lx-eyebrow">自己診断</h2>
        <button type="button" className="lx-btn" data-quiet onClick={onRerun} disabled={busy}>{busy ? "実行中…" : "もう一度"}</button>
      </header>
      <p className="dg-verdict" data-tone={TAG[overall]} data-testid="selftest-verdict">
        <b>{overall === "ok" ? "すべて正常" : [fails ? `異常 ${fails}` : "", warns ? `注意 ${warns}` : ""].filter(Boolean).join("・") || LABEL[overall]}</b>
        <span className="num">{checks.length} 項目のうち 正常 {calm.length}</span>
      </p>
      {loud.length > 0 && (
        <ul className="dg-loud" data-testid="selftest-loud">
          {loud.map((c) => (
            <li key={c.name} data-tone={TAG[c.status]}>
              <span className="lx-tag" data-tone={TAG[c.status]}>{LABEL[c.status]}</span>
              <div><b>{c.name}</b><p>{c.detail}</p></div>
            </li>
          ))}
        </ul>
      )}
      {calm.length > 0 && (
        <div className="dg-calm">
          <button type="button" className="dg-calm-t" aria-expanded={open} aria-controls="dg-calm-list" onClick={() => setOpen(!open)}>
            <span className="lx-key" data-tone="ok">正常 <b className="num">{calm.length}</b> 件</span>
            <span>{open ? "畳む" : "開いて見る"}</span><IconChevronDown aria-hidden />
          </button>
          {open && (
            <ul id="dg-calm-list" className="dg-calm-l" data-testid="selftest-calm">
              {calm.map((c) => <li key={c.name}><b>{c.name}</b><span>{c.detail}</span></li>)}
            </ul>
          )}
        </div>
      )}
    </section>
  );
}

export function RestartBand({ restarts, ooms, hours, now, noCause }: { restarts: Restart[]; ooms: Oom[]; hours: number; now: number; noCause: string }) {
  const from = now - hours * 3600;
  const at = (ts: number) => `${(Math.max(0, Math.min(1, (ts - from) / (hours * 3600))) * 100).toFixed(2)}%`;
  const kinds = restarts.map((r) => restartKind(r.cause, noCause));
  const n = (k: string) => kinds.filter((x) => x === k).length;
  const bad = restarts.filter((_, i) => kinds[i] === "bad");
  const hangs = bad.filter((r) => r.cause.startsWith("終了処理")).length;
  const ticks = hours <= 6 ? 6 : hours <= 24 ? 4 : hours / 24;
  const summary = `更新 ${n("update")} 回 · 手動など ${n("manual")} 回 · 異常 ${bad.length} 回${hangs ? `（うち終了処理の詰まり ${hangs} 回）` : ""}（直近 ${hours} 時間）`;
  return (
    <section className="dg-restart" aria-labelledby="dg-restart-h">
      <header className="dg-h">
        <h2 id="dg-restart-h" className="lx-eyebrow">本体の再起動</h2>
        <span className="lx-tag num" data-tone={bad.length ? "err" : undefined}>{restarts.length}</span>
      </header>
      <p className="dg-verdict" data-tone={bad.length ? "err" : "ok"}>
        <b>{bad.length ? `異常 ${bad.length} 回` : restarts.length ? "異常な再起動なし" : "再起動なし"}</b>
        <span className="num" data-testid="restart-summary">{summary}</span>
      </p>
      <div className="dg-band" role="img" aria-label={`再起動の時間の帯。${summary}${ooms.length ? `。OOM ${ooms.length} 回` : ""}`} data-testid="restart-band">
        <div className="dg-band-rail">
          {Array.from({ length: ticks + 1 }, (_, i) => <i key={i} className="g" style={{ left: `${(i / ticks) * 100}%` }} />)}
          {restarts.map((r, i) => <i key={`r${r.ts}`} className="m" data-kind={kinds[i]} title={`${clock(r.ts, true)} ${r.cause}`} style={{ left: at(r.ts) } as CSSProperties} />)}
          {ooms.map((o) => <i key={`o${o.ts}${o.process}`} className="m" data-kind="oom" title={`${clock(o.ts, true)} OOM ${o.process}`} style={{ left: at(o.ts) } as CSSProperties} />)}
        </div>
        <p className="dg-band-x num"><span>{clock(from, true)}</span><span>{clock(from + hours * 1800, hours > 24)}</span><span>いま</span></p>
      </div>
      <p className="dg-legend"><span className="lx-key" data-tone="metal">更新</span><span className="lx-key" data-tone="dim">手動など</span><span className="lx-key" data-tone="err">異常</span><span className="lx-key" data-tone="warn">OOM</span></p>
      {bad.length > 0 ? (
        <ul className="dg-bad">
          {bad.slice(-6).reverse().map((r) => <li key={r.ts}><span className="num">{clock(r.ts, true)}</span><b>{r.cause}</b></li>)}
        </ul>
      ) : <p className="dg-none">更新以外の再起動はありません</p>}
    </section>
  );
}
