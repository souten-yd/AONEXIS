/** Project Lab の PC の姿（幅 1360px〜。docs/design-lux-desktop.md 4.2 一覧＋詳細）。
 *  - LabSide: 右の列。選んだプロジェクトの今（事実・実行の履歴・次の一手）。いまある値を読むだけで、実行・停止には触らない。
 *  - LabOverview: プロジェクトが無いときの姿。次の一手と、できること・流れ。
 *  - LabNoFiles: 表示できるファイルが無いときの姿。
 *  1360px 未満では、呼び出し側が前の姿（fallback）を出す。 */
import type { ReactNode } from "react";
import { Link } from "react-router-dom";
import { useMachine } from "../../api/machine";
import type { ProjectLabDetail, ProjectLabRun } from "../../api/projectLab";
import { IconChevronRight, IconFlask, IconFolder, IconMic, IconPlay, IconSparkle } from "../../components/icons";
import "./projectlab-desk.css";

const RUN_LABEL: Record<ProjectLabRun["status"], [string, string]> = {
  QUEUED: ["順番待ち", "accent"], RUNNING: ["実行中", "accent"], SUCCEEDED: ["成功", "ok"], FAILED: ["失敗", "err"],
  CANCELED: ["停止", ""], TIMED_OUT: ["時間切れ", "warn"], INTERRUPTED: ["中断", "warn"],
};
function ago(iso: string): string {
  const t = Date.parse(iso); if (Number.isNaN(t)) return "";
  const m = Math.max(0, Math.round((Date.now() - t) / 60_000));
  return m < 1 ? "たった今" : m < 60 ? `${m}分前` : m < 1440 ? `${Math.round(m / 60)}時間前` : `${Math.round(m / 1440)}日前`;
}
const took = (ms: number | null) => (ms === null ? "" : ms < 1000 ? `${ms} ms` : ms < 60_000 ? `${(ms / 1000).toFixed(1)} 秒` : `${Math.round(ms / 60_000)} 分`);

const STEPS: [string, string][] = [
  ["置く", "フォルダを置く・AI に作らせる"],
  ["見る", "HTML・画像・表・PDF・音・動画をその場で"],
  ["動かす", "ボタンで実行して、ログと成果物を残す"],
  ["配る", "ZIP に書き出す・家の中へ公開する"],
];

function Steps() {
  return (
    <ol className="pl-steps" aria-label="流れ">
      {STEPS.map(([t, d], i) => (
        <li key={t} className="lx-enter" style={{ "--i": i + 2 } as React.CSSProperties}>
          <span className="pl-step-n num">{i + 1}</span><b>{t}</b><small>{d}</small>
        </li>
      ))}
    </ol>
  );
}

export function LabOverview({ projectRoot }: { projectRoot: string }) {
  const { link } = useMachine();
  return (
    <div className="pl-overview" data-testid="lab-overview">
      <div className="lx-empty lx-enter">
        <span className="lx-empty-mark"><IconFlask /></span>
        <p className="lx-eyebrow">PROJECT LAB</p>
        <p className="lx-empty-t pl-overview-t">プロジェクトがありません</p>
        <p className="lx-empty-d">{projectRoot} 直下にフォルダを置くと自動で検出します。実行はボタンを押したときだけ行われます。</p>
        <div className="lx-empty-acts">
          <Link className="lx-btn" data-primary="" to={link("/assistant")}><IconSparkle />AI アシスタントで作る</Link>
          <Link className="lx-btn" to={link("/files")}><IconFolder />Files で置き場を開く</Link>
        </div>
        <ul className="lx-empty-can">
          <li>作った物を、その場で見て確かめられます（HTML は隔離した枠の中で動きます）</li>
          <li>Python・JavaScript をボタンで実行し、ログと変わったファイルを残します</li>
          <li>物語の人物の「声と立ち絵」を作れます</li>
          <li>AI チーム・AI アシスタントの作業場所も、ここに並びます</li>
        </ul>
      </div>
      <section className="lx-section pl-overview-flow" aria-label="Project Lab の流れ">
        <div className="lx-section-h"><h2>流れ</h2></div>
        <Steps />
      </section>
    </div>
  );
}

/** AI アシスタントを、同じ機械のそのプロジェクトを作業フォルダにした新しい会話で開く道。 */
const continueIn = (project: string) => `/assistant?project=${encodeURIComponent(project)}`;

export function LabNoFiles({ castTo, project, children }: { castTo?: string; project?: string; children?: ReactNode }) {
  const { link } = useMachine();
  return (
    <div className="pl-nofiles">
      <div className="lx-empty lx-enter" data-center="">
        <span className="lx-empty-mark"><IconFolder /></span>
        <p className="lx-empty-t">表示できるファイルがありません</p>
        <p className="lx-empty-d">HTML・画像・CSV・JSON・Markdown・PDF・音声・動画・Python・JavaScript・CSS などを検出します。</p>
        <div className="lx-empty-acts">
          <Link className="lx-btn" data-primary="" to={link(project ? continueIn(project) : "/assistant")}><IconSparkle />AI アシスタントで作る</Link>
          {castTo && <Link className="lx-btn" to={castTo}><IconMic />声と立ち絵</Link>}
        </div>
        {children}
      </div>
    </div>
  );
}

export function LabSide({ detail, runs, activeRun, castTo, onOpenRun, onRuns, onInfo }: {
  detail: ProjectLabDetail | undefined; runs: ProjectLabRun[]; activeRun: ProjectLabRun | null; castTo?: string;
  onOpenRun: (id: number) => void; onRuns: () => void; onInfo: () => void;
}) {
  const { link } = useMachine();
  if (!detail) {
    return (
      <aside className="pl-side" data-testid="lab-side" aria-label="Project Lab でできること">
        <section className="lx-section">
          <div className="lx-section-h"><h2>守り</h2></div>
          <ul className="lx-empty-can pl-can">
            <li>実行は、ボタンを押したときだけ</li>
            <li>プレビューは外部の読み込みを既定で止めます</li>
            <li>削除・公開は、権限のある人が確認してから</li>
          </ul>
        </section>
      </aside>
    );
  }
  const profiles = detail.manifest?.profiles ?? [];
  const runnable = detail.artifacts.filter((a) => a.runnable).length;
  return (
    <aside className="pl-side" data-testid="lab-side" aria-label="このプロジェクトの今">
      <section className="lx-section">
        <div className="lx-section-h"><h2>プロジェクト</h2>
          <button type="button" className="lx-section-x lx-more" onClick={onInfo}>情報と操作<IconChevronRight /></button></div>
        <p className="pl-side-name">{detail.name}</p>
        {detail.description && <p className="pl-side-desc">{detail.description}</p>}
        {detail.technologies.length > 0 && <p className="pl-tags">{detail.technologies.slice(0, 6).map((t) => <span key={t} className="lx-tag">{t}</span>)}</p>}
        <div className="pl-stats">
          <div className="lx-stat"><span className="k">ファイル</span><span className="v">{detail.artifacts.length}</span></div>
          <div className="lx-stat"><span className="k">実行できる</span><span className="v">{runnable + profiles.length}</span></div>
          <div className="lx-stat"><span className="k">実行の履歴</span><span className="v">{runs.length}</span></div>
        </div>
        <dl className="lx-dl pl-dl">
          <dt>Git</dt><dd>{detail.git ? `${detail.git.branch}${detail.git.dirty ? "（変更あり）" : detail.git.dirty === false ? "（clean）" : ""}` : "未使用"}</dd>
          <dt>更新</dt><dd>{ago(detail.modifiedAt) || "—"}</dd>
        </dl>
        {detail.diagnostics.map((d) => (
          <p key={`${d.code}-${d.message}`} className="pl-diag"><span className="lx-tag" data-tone={d.severity === "error" ? "err" : "warn"}>{d.code}</span>{d.message}</p>
        ))}
      </section>

      <section className="lx-section" data-testid="lab-side-runs">
        <div className="lx-section-h"><h2>実行</h2>
          {activeRun && <span className="lx-tag" data-tone="accent">動いています</span>}
          <button type="button" className="lx-section-x lx-more" onClick={onRuns}>ログ<IconChevronRight /></button></div>
        {runs.length ? (
          <ul className="pl-runs">
            {runs.slice(0, 7).map((run, i) => {
              const [label, tone] = RUN_LABEL[run.status] ?? [run.status, ""];
              return (
                <li key={run.id} className="lx-enter" style={{ "--i": i } as React.CSSProperties}>
                  <button type="button" className="lx-row pl-run" data-tone={tone || undefined} onClick={() => onOpenRun(run.id)}>
                    <i aria-hidden />
                    <span className="min-w-0"><b className="truncate">{run.profileId}</b><small className="num">#{run.id} · {ago(run.startedAt)}{run.elapsedMs !== null ? ` · ${took(run.elapsedMs)}` : ""}</small></span>
                    <span className="lx-tag" data-tone={tone || undefined}>{label}</span>
                  </button>
                </li>
              );
            })}
          </ul>
        ) : (
          <p className="pl-none"><IconPlay aria-hidden />まだ実行していません。Python / JavaScript のファイルを開いて「実行」を押すと、ここに並びます。</p>
        )}
      </section>

      <section className="lx-section">
        <div className="lx-section-h"><h2>次の一手</h2></div>
        <ul className="pl-next">
          {castTo && <li><Link to={castTo} className="lx-row pl-next-row"><IconMic aria-hidden /><span><b>声と立ち絵</b><small>人物・台詞・声を作る</small></span><IconChevronRight aria-hidden /></Link></li>}
          <li><Link to={link(continueIn(detail.id))} className="lx-row pl-next-row"><IconSparkle aria-hidden /><span><b>AI アシスタントで続きを作る</b><small>このプロジェクトを作業フォルダにして始める</small></span><IconChevronRight aria-hidden /></Link></li>
          <li><button type="button" onClick={onInfo} className="lx-row pl-next-row"><IconFolder aria-hidden /><span><b>書き出す・公開する</b><small>ZIP・家の中のアドレス・名前の変更</small></span><IconChevronRight aria-hidden /></button></li>
        </ul>
      </section>
    </aside>
  );
}
