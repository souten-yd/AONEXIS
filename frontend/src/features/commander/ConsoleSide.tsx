/** Nexarch のコンソールの脇の列と空の姿（PC・幅 1360px〜 だけに出る。commander-desk.css）。
 *  いまある値（コンソールの一覧・CLI の名前・チームの要約）を数えて出すだけで、新しい取得はしない。 */
import { IconChevronRight, IconLock, IconPlus, IconTerminal, IconWarning } from "../../components/icons";
import type { CommanderConsole } from "../../api/commander";
import "./commander-desk.css";

const STATES: [string, string, string][] = [
  ["working", "作業中", "accent"], ["waiting", "入力待ち", "ok"], ["limited", "上限で停止", "warn"], ["error", "エラー", "err"], ["exited", "終了", ""],
];

export function ConsoleSide({ items, cliName, stuck, teams, onOpen, onNew, onTeams }: {
  items: CommanderConsole[]; cliName: (id: string) => string;
  stuck: { id: string; title: string }[]; teams: number;
  onOpen: (id: string) => void; onNew: () => void; onTeams: () => void;
}) {
  const total = items.length;
  const by = (key: (c: CommanderConsole) => string) => { const m = new Map<string, number>(); for (const c of items) m.set(key(c), (m.get(key(c)) ?? 0) + 1); return m; };
  const states = by((c) => c.commander_state ?? "waiting");
  const clis = [...by((c) => c.commander_cli)].sort((a, b) => b[1] - a[1]);
  const locked = items.filter((c) => c.commander_locked).length;
  const halted = items.filter((c) => c.commander_state === "limited" || c.commander_state === "error");
  const name = (c: CommanderConsole) => c.commander_label || cliName(c.commander_cli);
  return (
    <aside className="nx-side" data-testid="nexarch-side" aria-label="コンソールの今">
      <section className="lx-section lx-enter">
        <div className="lx-section-h"><h2>コンソールの今</h2></div>
        <div className="nx-now">
          <div className="lx-stat" data-size="lg"><span className="k">開いている</span><span className="v">{total}<small>個</small></span></div>
          <dl className="lx-dl">
            {STATES.filter(([id]) => states.get(id)).map(([id, label, tone]) => (
              <div key={id} className="contents"><dt><i data-tone={tone} />{label}</dt><dd>{states.get(id)}</dd></div>
            ))}
            {locked > 0 && <div className="contents"><dt><IconLock aria-hidden />ロック中</dt><dd>{locked}</dd></div>}
          </dl>
        </div>
      </section>

      {(halted.length > 0 || stuck.length > 0) && (
        <section className="lx-section lx-enter" style={{ "--i": 1 } as React.CSSProperties} data-testid="nexarch-side-attention">
          <div className="lx-section-h"><h2>要対応</h2><span className="lx-section-x num">{halted.length + stuck.length} 件</span></div>
          <ul className="nx-list">
            {halted.map((c) => (
              <li key={c.id}><button type="button" className="lx-row" onClick={() => onOpen(c.id)}>
                <span className="lx-tag" data-tone={c.commander_state === "error" ? "err" : "warn"}><IconWarning aria-hidden />{c.commander_state === "error" ? "エラー" : "上限で停止"}</span>
                <b>{name(c)}</b><small>{c.commander_detail || c.commander_last_line || ""}</small>
              </button></li>
            ))}
            {stuck.map((s) => (
              <li key={`s-${s.id}`}><button type="button" className="lx-row" onClick={() => onOpen(s.id)}>
                <span className="lx-tag" data-tone="warn"><IconWarning aria-hidden />引き継ぎ先なし</span><b>{s.title}</b><small>コンソールのカードで引き継ぎ先を選べます</small>
              </button></li>
            ))}
          </ul>
        </section>
      )}

      {total > 0 && (
        <section className="lx-section lx-enter" style={{ "--i": 2 } as React.CSSProperties}>
          <div className="lx-section-h"><h2>CLI ごと</h2></div>
          <ul className="nx-bars">
            {clis.map(([id, n]) => (
              <li key={id}><span>{cliName(id)}</span><span className="lx-bar"><i style={{ "--p": n / total } as React.CSSProperties} /></span><span className="num">{n}</span></li>
            ))}
          </ul>
        </section>
      )}

      <section className="lx-section lx-enter" style={{ "--i": 3 } as React.CSSProperties}>
        <div className="lx-section-h"><h2>次の一手</h2></div>
        <div className="nx-next">
          <button type="button" className="lx-row" onClick={onNew}><IconPlus aria-hidden /><span><b>コンソールを開く</b><small>CLI とアカウントを選んで、何個でも</small></span><IconChevronRight aria-hidden /></button>
          <button type="button" className="lx-row" onClick={onTeams}><IconTerminal aria-hidden /><span><b>AI のチームに頼む</b><small>{teams > 0 ? `${teams} チームが動いています。管制室で見る` : "一文で頼むと、チームリーダーが進めます"}</small></span><IconChevronRight aria-hidden /></button>
        </div>
      </section>
    </aside>
  );
}

/** コンソールが 1 つも無いときの PC の姿。 */
export function ConsoleEmpty({ onNew }: { onNew: () => void }) {
  return (
    <div className="nx-empty lx-empty lx-enter" data-testid="nexarch-empty">
      <span className="lx-empty-mark"><IconTerminal /></span>
      <p className="lx-empty-t">コンソールはまだ開いていません</p>
      <p className="lx-empty-d">Claude Code・Codex・OpenCode などの CLI を、アカウントごとに開いて 1 つの画面に並べます。中身を見ながら、止まった物だけに手を入れられます。</p>
      <div className="lx-empty-acts"><button type="button" className="lx-btn" data-primary="" onClick={onNew}><IconPlus aria-hidden />コンソールを開く</button></div>
      <ul className="lx-empty-can">
        <li>上限で止まったら、枠が戻る時刻に自動で再開します</li>
        <li>ロックしたコンソールは、まとめて閉じても残ります</li>
        <li>再起動のあとも、開いていたコンソールを自動で戻します</li>
        <li>チームに頼むと、リーダーがコンソールを開いて担い手へ振ります（管制室）</li>
      </ul>
    </div>
  );
}
