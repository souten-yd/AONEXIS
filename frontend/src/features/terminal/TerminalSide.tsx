/** Terminal の一覧の脇の列と空の姿（PC・幅 1360px〜 だけ。terminal-desk.css）。一覧の値を数えて出すだけで、端末の中身・大きさの計算には触らない。 */
import { IconPlus, IconTerminal } from "../../components/icons";
import { useMachineView } from "../machines/machines";
import "./terminal-desk.css";

export function TerminalSide({ total, running, persistent, tmux }: { total: number; running: number; persistent: number; tmux: boolean }) {
  return (
    <aside className="tm-side" data-testid="terminal-side" aria-label="端末の今">
      <section className="lx-section lx-enter">
        <div className="lx-section-h"><h2>端末の今</h2></div>
        <div className="tm-now">
          <div className="lx-stat" data-size="lg"><span className="k">セッション</span><span className="v">{total}<small>個</small></span></div>
          <dl className="lx-dl">
            <dt>実行中</dt><dd>{running}</dd>
            <dt>待機</dt><dd>{total - running}</dd>
            <dt>再起動後も残る</dt><dd>{tmux ? persistent : 0}</dd>
          </dl>
        </div>
      </section>
      <section className="lx-section lx-enter" style={{ "--i": 1 } as React.CSSProperties}>
        <div className="lx-section-h"><h2>できること</h2></div>
        <ul className="lx-empty-can tm-can">
          <li>セッションは画面を閉じても動き続け、どの端末からでも続きを開けます</li>
          <li>左のつまみで並べ替え・名前の横のボタンで自動化（Snippets）</li>
          <li>AI の CLI を並べて見るなら Nexarch</li>
        </ul>
      </section>
    </aside>
  );
}

export function TerminalEmpty({ onNew, label }: { onNew: () => void; label: string }) {
  const { machine, name } = useMachineView();
  return (
    <div className="tm-empty lx-empty lx-enter" data-testid="terminal-empty">
      <span className="lx-empty-mark"><IconTerminal /></span>
      <p className="lx-empty-t">開いているセッションはありません</p>
      <p className="lx-empty-d">{machine.here ? "この PC" : name} のシェルを、ブラウザから開きます。始めたセッションは、画面を閉じても動き続けます。</p>
      <div className="lx-empty-acts"><button type="button" className="lx-btn" data-primary="" onClick={onNew}><IconPlus aria-hidden />{label}</button></div>
    </div>
  );
}
