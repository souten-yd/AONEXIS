/** 改修班（その 2）の画面で共通に使う、PC の型の小さな部品。土台は styles/lux.css、決まりは docs/design-lux-desktop.md。
 *  PC（幅 1360px〜）の姿でだけ使う。携帯と 1360px 未満は、各画面の前の並びのまま。 */
import { useEffect, type ReactNode } from "react";
import { Link } from "react-router-dom";
import { useMediaQuery } from "../../hooks/useMediaQuery";
import { IconChevronRight } from "../../components/icons";
import "./kit.css";

/** 一覧＋詳細・机の PC の姿に切り替える幅（docs/design-lux-desktop.md 6 章）。 */
export const usePc = () => useMediaQuery("(min-width: 1360px)");

/** Esc で詳細を閉じる（入力中・シートが開いている間は何もしない）。 */
export function useEscape(active: boolean, onEscape: () => void) {
  useEffect(() => {
    if (!active) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== "Escape" || e.defaultPrevented || document.querySelector(".cd-overlay") || (e.target instanceof HTMLElement && e.target.closest("input, textarea, select, [contenteditable]"))) return;
      onEscape();
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }); // 毎回付け直す（onEscape が最新の状態を見る）
}

export type Tone = "ok" | "warn" | "err" | "accent" | "off";
/** 状態の灯。色だけで伝えないよう、隣に必ず言葉を置く。 */
export const Lamp = ({ tone }: { tone: Tone }) => <i className="lb-lamp" data-tone={tone} aria-hidden />;

export interface NextStep { icon: ReactNode; title: string; desc?: string; to?: string; onClick?: () => void; disabled?: boolean; testid?: string }
/** 次の一手・関連の行き先。面は持たない。 */
export function NextList({ items, label }: { items: readonly NextStep[]; label: string }) {
  return (
    <nav className="lb-next" aria-label={label}>
      {items.map((it) => {
        const inner = (<><span className="lb-next-i">{it.icon}</span><span className="min-w-0"><span className="lb-next-t">{it.title}</span>{it.desc && <span className="lb-next-d">{it.desc}</span>}</span><IconChevronRight className="lb-next-go" /></>);
        return it.to ? <Link key={it.title} to={it.to} data-testid={it.testid}>{inner}</Link>
          : <button key={it.title} type="button" onClick={it.onClick} disabled={it.disabled} data-testid={it.testid}>{inner}</button>;
      })}
    </nav>
  );
}

export interface GhostRow { t: string; s: string; tone?: Tone; tag?: string }
/** 空の姿（画面まるごと）。左に 題 → 何が出るか → 次の一手 → できること、右に「こう並びます」の見本。 */
export function EmptyStage({ mark, title, desc, actions, can, ghost, ghostLabel = "こう並びます", testid }: {
  mark: ReactNode; title: string; desc: ReactNode; actions?: ReactNode; can: readonly string[]; ghost: readonly GhostRow[]; ghostLabel?: string; testid?: string;
}) {
  return (
    <div className="lb-void" data-testid={testid}>
      <div className="lx-empty lx-enter">
        <span className="lx-empty-mark">{mark}</span>
        <p className="lx-empty-t">{title}</p>
        <p className="lx-empty-d">{desc}</p>
        {actions && <div className="lx-empty-acts">{actions}</div>}
        <ul className="lx-empty-can">{can.map((c) => <li key={c}>{c}</li>)}</ul>
      </div>
      <div className="lx-panel lb-ghost lx-enter" style={{ "--i": 2 } as React.CSSProperties} aria-hidden>
        <div className="lb-ghost-list">
          <span className="lx-eyebrow">{ghostLabel}</span>
          {ghost.map((g, i) => (
            <div key={g.t} className="lx-row lb-row lx-enter" style={{ "--i": 3 + i } as React.CSSProperties} aria-current={i === 0 ? "true" : undefined}>
              <span className="lb-mark">{g.t[0]}</span>
              <span className="lb-row-main"><span className="lb-row-t">{g.t}</span><span className="lb-row-s">{g.s}</span></span>
              {g.tag ? <span className="lx-tag" data-tone={g.tone === "off" ? undefined : g.tone}>{g.tag}</span> : <Lamp tone={g.tone ?? "off"} />}
            </div>
          ))}
        </div>
        <div className="lb-ghost-detail">
          <div className="flex items-center gap-3"><span className="lb-mark" data-size="lg">{ghost[0]?.t[0]}</span><div className="min-w-0"><p className="lb-title">{ghost[0]?.t}</p><p className="lb-sub">{ghost[0]?.s}</p></div></div>
          <div className="lb-ghost-line" style={{ width: "72%" }} /><div className="lb-ghost-line" style={{ width: "54%" }} /><div className="lb-ghost-line" style={{ width: "63%" }} /><div className="lb-ghost-line" style={{ width: "38%" }} /><div className="lb-ghost-line" style={{ width: "58%" }} />
        </div>
      </div>
    </div>
  );
}

/** 区画の題（真鍮の小さな字＋右へ伸びる線）。右に行き先を置ける。 */
export const SectionH = ({ children, more }: { children: ReactNode; more?: ReactNode }) => (
  <div className="lx-section-h"><h2>{children}</h2>{more && <span className="lx-section-x">{more}</span>}</div>
);

/** 割合の行: 名前・棒・値。 */
export const Meter = ({ name, p, value }: { name: ReactNode; p: number; value: ReactNode }) => (
  <div className="lb-meter"><span>{name}</span><span className="lx-bar lb-bar-in"><i style={{ "--p": Math.max(0, Math.min(1, p)) } as React.CSSProperties} /></span><span>{value}</span></div>
);
