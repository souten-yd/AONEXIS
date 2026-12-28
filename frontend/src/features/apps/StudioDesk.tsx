/** App Studio の PC の空の姿（幅 1360px〜）。次の一手（Workflows を開く）と、できること・書き出せる形式・流れ。 */
import { Link } from "react-router-dom";
import type { FlowAppFormatOption } from "../../api/flowApp";
import { IconDownload, IconSparkle } from "../../components/icons";

const STEPS: [string, string][] = [
  ["作る", "Workflows でフローを組む（AI アシスタントにも頼めます）"],
  ["書き出す", "形式を選んで押すだけ。入力と出力は自動で画面になります"],
  ["配る", "1 ファイルを渡すだけ。配布先に AONEXIS は要りません"],
];

export function StudioOverview({ formats, nodes, onOpenWorkflows }: { formats: FlowAppFormatOption[]; nodes: number; onOpenWorkflows: () => void }) {
  return (
    <div className="as-overview" data-testid="studio-overview">
      <div className="lx-empty lx-enter">
        <span className="lx-empty-mark"><IconDownload /></span>
        <p className="lx-eyebrow">APP STUDIO</p>
        <p className="lx-empty-t as-overview-t">ワークフローがありません</p>
        <p className="lx-empty-d">Workflows でフローを作ると、ここから配布用の実行ファイルに書き出せます。</p>
        <div className="lx-empty-acts">
          <button type="button" className="lx-btn" data-primary="" onClick={onOpenWorkflows}>Workflows を開く</button>
          <Link className="lx-btn" to="/assistant"><IconSparkle />AI アシスタントに作らせる</Link>
        </div>
        <ul className="lx-empty-can">
          <li>ワークフローを 1 ファイルの実行アプリにします（GUI つき）</li>
          <li>書き出す前に、入力・出力と、書き出せないノードを確かめられます</li>
          <li>書き出した物は一覧に残り、いつでも取り出せます（sha256 つき）</li>
          {nodes > 0 && <li>対応ノード {nodes} 種。AONEXIS の基盤が要るノードは書き出せません</li>}
        </ul>
      </div>
      <div className="as-overview-right">
        <section className="lx-section">
          <div className="lx-section-h"><h2>流れ</h2></div>
          <ol className="as-steps">
            {STEPS.map(([t, d], i) => (
              <li key={t} className="lx-enter" style={{ "--i": i + 2 } as React.CSSProperties}><span className="as-step-n num">{i + 1}</span><b>{t}</b><small>{d}</small></li>
            ))}
          </ol>
        </section>
        {formats.length > 0 && (
          <section className="lx-section">
            <div className="lx-section-h"><h2>書き出せる形式</h2></div>
            <dl className="as-formats">
              {formats.map((f) => (
                <div key={f.id}>
                  <dt>{f.label}{!f.available && <span className="lx-tag" data-tone="warn">準備が要ります</span>}</dt>
                  <dd><span className="num">{f.size} · {f.buildTime}</span>{f.requires}</dd>
                </div>
              ))}
            </dl>
          </section>
        )}
      </div>
    </div>
  );
}
