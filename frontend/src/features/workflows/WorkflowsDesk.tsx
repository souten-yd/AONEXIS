/** Workflows の一覧の PC の姿（幅 1360px〜・一覧＋詳細。docs/design-lux-desktop.md 4.2）。
 *  左: ワークフローの一覧。右: 選んだワークフローの小さな流れ図（読むだけ）・前回の実行・操作。選んでいないときは「ワークフローの今」（まとめ）。
 *  1 回押すと右に開き、2 回押すと編集（編集できない人はアプリ）へ入る。主操作は 1 個（編集 か アプリを開く）。削除はメニューの中（確認は前のまま）。 */
import { useMemo } from "react";
import { DropdownMenu, type MenuItem } from "../../components/ui";
import { IconBookOpen, IconChevronRight, IconDots, IconDownload, IconKey, IconPlay, IconPlus } from "../../components/icons";
import { EmptyStage, Lamp, NextList, SectionH, useEscape, type Tone } from "../lux/kit";
import { NODE_TYPES } from "./nodeTypes";
import type { WorkflowSummary } from "../../pages/Workflows";
import "./workflows-desk.css";

export interface WorkflowsDeskProps {
  workflows: WorkflowSummary[];
  canEdit: boolean;
  canRun: boolean;
  creating: boolean;
  selectedId: number | null;
  onSelect: (id: number | null) => void;
  onOpen: (wf: WorkflowSummary) => void;      // 編集（編集できない人はアプリ）
  onRun: (wf: WorkflowSummary) => void;       // 公開したアプリを開く
  onCreate: () => void;
  onSamples: () => void;
  onImport: () => void;
  onSecrets: () => void;
  menuItems: (wf: WorkflowSummary) => MenuItem[];
}

const STATUS: Record<string, { label: string; tone: Tone }> = {
  SUCCEEDED: { label: "成功", tone: "ok" }, FAILED: { label: "失敗", tone: "err" }, RUNNING: { label: "実行中", tone: "accent" },
  QUEUED: { label: "待機", tone: "off" }, WAITING: { label: "入力待ち", tone: "warn" }, CANCELED: { label: "中止", tone: "off" }, TIMED_OUT: { label: "時間切れ", tone: "warn" },
};
const last = (wf: WorkflowSummary) => (wf.last_execution ? STATUS[wf.last_execution.status] ?? { label: wf.last_execution.status, tone: "off" as Tone } : null);
const at = (iso?: string | null) => (iso ? new Date(iso + (/[zZ]|[+-]\d\d:?\d\d$/.test(iso) ? "" : "Z")).toLocaleString("ja-JP", { month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit" }) : "");
const IconFlow = () => (
  <svg viewBox="0 0 24 24" width="1em" height="1em" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" aria-hidden><rect x="3" y="4" width="7" height="5" rx="1.5" /><rect x="14" y="15" width="7" height="5" rx="1.5" /><path d="M10 6.5h3a3 3 0 0 1 3 3V15" /></svg>
);

export default function WorkflowsDesk(p: WorkflowsDeskProps) {
  const { workflows, selectedId, onSelect, canEdit } = p;
  const selected = workflows.find((w) => w.id === selectedId) ?? null;
  useEscape(selected != null, () => onSelect(null));
  if (workflows.length === 0) {
    return (
      <EmptyStage testid="workflows-empty" mark={<IconFlow />} title={canEdit ? "最初のワークフローを作りましょう" : "公開済みのワークフローはありません"}
        desc={canEdit ? "ワークフローはまだありません。ノードをつないで PC 操作を自動化できます。" : "公開済みのワークフローはありません。"}
        actions={canEdit && <>
          <button className="lx-btn" data-primary="" onClick={p.onCreate} disabled={p.creating}><IconPlus />最初のワークフローを作成</button>
          <button className="lx-btn" onClick={p.onSamples}><IconBookOpen />サンプルから始める</button>
        </>}
        can={["時刻・ファイルの変化・手動をきっかけに、決まった手順を流す", "AI・コマンド・通知・アプリの操作をノードでつなぐ", "公開すると、入力欄つきの小さなアプリになります"]}
        ghost={[{ t: "朝のまとめ", s: "ノード 6 個 · 毎朝 7:00", tone: "ok", tag: "成功" }, { t: "受け取った資料の整理", s: "ノード 9 個 · フォルダの変化", tone: "off" }, { t: "夜のバックアップ", s: "ノード 4 個 · 毎晩 2:00", tone: "ok", tag: "成功" }]} />
    );
  }
  return (
    <div className="lx-split flex-1">
      <div className="lx-split-list" data-testid="workflows-list">
        <div className="lb-list-h"><span className="lb-count"><b>{workflows.length}</b> 件のワークフロー</span></div>
        <ul className="grid gap-1">
          {workflows.map((wf, i) => {
            const st = last(wf);
            return (
              <li key={wf.id}>
                <button type="button" className="lx-row lb-row lx-enter" style={{ "--i": Math.min(i, 8) } as React.CSSProperties} aria-current={wf.id === selectedId ? "true" : undefined}
                  onClick={() => onSelect(wf.id)} onDoubleClick={() => p.onOpen(wf)}>
                  <span className="lb-mark"><IconFlow /></span>
                  <span className="lb-row-main">
                    <span className="lb-row-t">{wf.name}</span>
                    <span className="lb-row-s">{canEdit ? `ノード ${wf.definition.nodes?.length ?? 0} 個` : `Published v${wf.published_version}`}{wf.enabled && " · スケジュール有効"}</span>
                  </span>
                  {st ? <span className="flex flex-none items-center gap-2 text-[11.5px] text-zinc-500"><Lamp tone={st.tone} />前回 {st.label}</span> : wf.state === "draft" && <span className="lx-tag">下書き</span>}
                </button>
              </li>
            );
          })}
        </ul>
      </div>
      <div className="lx-split-detail" data-testid="workflows-detail">
        {selected ? <WorkflowPane key={selected.id} wf={selected} {...p} /> : <Overview {...p} />}
      </div>
    </div>
  );
}

function Overview({ workflows, canEdit, creating, onSelect, onCreate, onSamples, onImport, onSecrets }: WorkflowsDeskProps) {
  const published = workflows.filter((w) => w.published_version !== null).length;
  const scheduled = workflows.filter((w) => w.enabled).length;
  const failed = workflows.filter((w) => w.last_execution && ["FAILED", "TIMED_OUT"].includes(w.last_execution.status));
  const runs = workflows.filter((w) => w.last_execution).sort((a, b) => (b.last_execution!.started_at > a.last_execution!.started_at ? 1 : -1)).slice(0, 8);
  return (
    <div className="lb-pane lb-wide lx-enter" data-testid="workflows-overview">
      <div className="lb-head">
        <div className="lx-stat" data-size="lg"><span className="k">ワークフローの今</span><span className="v">{workflows.length}<small>件 · 公開 {published} · スケジュール {scheduled}</small></span></div>
      </div>
      <p className="max-w-[44em] text-[13.5px] leading-7 text-zinc-600 dark:text-zinc-400">左の一覧から選ぶと、ここに流れ図と前回の実行が出ます。2 回押すと{canEdit ? "編集" : "アプリ"}へ入ります。</p>
      {failed.length > 0 && (
        <section className="lx-section" aria-label="要対応" data-testid="workflows-care">
          <SectionH>要対応</SectionH>
          <ul className="grid gap-2">{failed.map((w) => (
            <li key={w.id}><button type="button" className="lb-note flex w-full items-center gap-3 text-left" data-tone="err" onClick={() => onSelect(w.id)}>
              <b className="font-semibold">{w.name}</b><span className="min-w-0 flex-1 truncate">前回の実行が{last(w)!.label}でした（{at(w.last_execution!.started_at)}）</span><IconChevronRight />
            </button></li>
          ))}</ul>
        </section>
      )}
      <div className="lb-cols">
        <section className="lx-section" aria-label="最近の実行">
          <SectionH>最近の実行</SectionH>
          {runs.length ? (
            <ol className="lb-log">{runs.map((w) => (
              <li key={w.id}><button type="button" onClick={() => onSelect(w.id)}>
                <Lamp tone={last(w)!.tone} />
                <span className="min-w-0 flex-1"><span className="lb-log-m">{w.name}</span></span>
                <span className="lb-log-t num">{last(w)!.label} · {at(w.last_execution!.started_at)}</span>
              </button></li>
            ))}</ol>
          ) : <p className="text-[12.5px] leading-6 text-zinc-500">まだ実行がありません。公開して動かすと、ここに新しい順に並びます。</p>}
        </section>
        {canEdit && (
          <section className="lx-section" aria-label="次の一手">
            <SectionH>次の一手</SectionH>
            <NextList label="次の一手" items={[
              { icon: <IconPlus />, title: "新しいワークフロー", desc: "白紙から作る", onClick: onCreate, disabled: creating },
              { icon: <IconBookOpen />, title: "サンプルブック", desc: "見本の流れと、ノードの説明", onClick: onSamples },
              { icon: <IconDownload />, title: "JSON を取り込む", desc: "書き出した定義から作る", onClick: onImport },
              { icon: <IconKey />, title: "シークレット管理", desc: "API キーを預けて {{secrets.名前}} で使う", onClick: onSecrets },
            ]} />
          </section>
        )}
      </div>
      <p className="flex items-center gap-2 text-[11.5px] text-zinc-500"><kbd className="lx-kbd">Esc</kbd>詳細を閉じる</p>
    </div>
  );
}

function WorkflowPane({ wf, canEdit, canRun, onOpen, onRun, onSelect, menuItems }: WorkflowsDeskProps & { wf: WorkflowSummary }) {
  const st = last(wf);
  const kinds = useMemo(() => {
    const count = new Map<string, number>();
    for (const n of (wf.definition.nodes ?? []) as { type?: string }[]) { const label = NODE_TYPES[n.type ?? ""]?.category ?? "その他"; count.set(label, (count.get(label) ?? 0) + 1); }
    return [...count.entries()].sort((a, b) => b[1] - a[1]);
  }, [wf.definition.nodes]);
  const runnable = canRun && wf.published_version !== null;
  return (
    <article className="lb-pane lb-wide lx-enter" aria-label={`${wf.name} の詳細`} data-testid="workflow-pane">
      <header className="lb-head">
        <span className="lb-mark" data-size="lg"><IconFlow /></span>
        <div className="lb-head-main">
          <h2 className="lb-title">{wf.name}</h2>
          <p className="lb-sub">
            {wf.published_version !== null ? <span className="lx-tag" data-tone="accent">公開 v{wf.published_version}</span> : <span className="lx-tag">下書き</span>}
            {wf.enabled && <span className="lx-tag" data-tone="ok">スケジュール有効</span>}
            {st && <span className="flex items-center gap-2"><Lamp tone={st.tone} />前回 {st.label} · {at(wf.last_execution!.started_at)}</span>}
          </p>
        </div>
        <div className="lb-acts">
          {canEdit && runnable && <button className="lx-btn" onClick={() => onRun(wf)} aria-label={`${wf.name} Open App`}><IconPlay />アプリを開く</button>}
          {canEdit ? <button className="lx-btn" data-primary="" onClick={() => onOpen(wf)}>編集</button>
            : runnable && <button className="lx-btn" data-primary="" onClick={() => onRun(wf)} aria-label={`${wf.name} Open App`}><IconPlay />アプリを開く</button>}
          <DropdownMenu ariaLabel={`${wf.name} のメニュー`} trigger={<IconDots />} items={[...menuItems(wf).filter((it) => it.label !== "Edit"), { label: "詳細を閉じる", onSelect: () => onSelect(null) }]} />
        </div>
      </header>
      {wf.description && <p className="max-w-[44em] text-[13.5px] leading-7 text-zinc-600 dark:text-zinc-400">{wf.description}</p>}
      {canEdit && (
        <section className="lx-section" aria-label="流れ図">
          <SectionH more={<button type="button" className="lx-more" onClick={() => onOpen(wf)}>編集で開く<IconChevronRight /></button>}>流れ</SectionH>
          <FlowMini definition={wf.definition} onOpen={() => onOpen(wf)} />
        </section>
      )}
      <div className="lb-cols" data-even="">
        <section className="lx-section" aria-label="あらまし">
          <SectionH>あらまし</SectionH>
          <dl className="lx-dl">
            <dt>状態</dt><dd>{wf.published_version !== null ? `公開 v${wf.published_version}` : "下書き（まだ公開していません）"}</dd>
            <dt>スケジュール</dt><dd>{wf.enabled ? "有効" : "無効"}</dd>
            {canEdit && <><dt>ノード</dt><dd>{wf.definition.nodes?.length ?? 0} 個 · つなぎ {wf.definition.edges?.length ?? 0} 本</dd></>}
            <dt>前回の実行</dt><dd>{st ? `${st.label} · ${at(wf.last_execution!.started_at)}${wf.last_execution!.finished_at ? ` 〜 ${at(wf.last_execution!.finished_at)}` : ""}` : "まだありません"}</dd>
          </dl>
        </section>
        {canEdit && kinds.length > 0 && (
          <section className="lx-section" aria-label="使っているノード">
            <SectionH>使っているノード</SectionH>
            <div className="flex flex-wrap gap-2">{kinds.map(([k, n]) => <span key={k} className="lx-tag" data-tone="metal">{k}<b className="num font-semibold">{n}</b></span>)}</div>
          </section>
        )}
      </div>
    </article>
  );
}

interface MiniNode { id: string; type?: string; name?: string; position?: { x: number; y: number } }
interface MiniEdge { source: string; target: string }
const NW = 168; const NH = 46;
/** 小さな流れ図（読むだけ）。置いた位置のまま縮めて描く。位置を持たないノードは左から順に並べる。 */
function FlowMini({ definition, onOpen }: { definition: WorkflowSummary["definition"]; onOpen: () => void }) {
  const { nodes, edges, box } = useMemo(() => {
    const raw = (definition.nodes ?? []) as MiniNode[];
    const nodes = raw.slice(0, 80).map((n, i) => ({ ...n, x: n.position?.x ?? 80 + i * 220, y: n.position?.y ?? 160 }));
    const by = new Map(nodes.map((n) => [n.id, n]));
    const edges = ((definition.edges ?? []) as MiniEdge[]).map((e) => [by.get(e.source), by.get(e.target)] as const).filter((e): e is readonly [typeof nodes[number], typeof nodes[number]] => !!e[0] && !!e[1]);
    const xs = nodes.map((n) => n.x); const ys = nodes.map((n) => n.y);
    const box = nodes.length ? { x: Math.min(...xs) - 28, y: Math.min(...ys) - 28, w: Math.max(...xs) - Math.min(...xs) + NW + 56, h: Math.max(...ys) - Math.min(...ys) + NH + 56 } : { x: 0, y: 0, w: 400, h: 120 };
    return { nodes, edges, box };
  }, [definition]);
  if (nodes.length === 0) return <p className="text-[12.5px] leading-6 text-zinc-500">まだノードがありません。編集で最初のノードを置きましょう。</p>;
  return (
    <button type="button" className="wd-flow lb-tile" onClick={onOpen} aria-label="流れ図を編集で開く" data-testid="workflow-flow">
      <svg viewBox={`${box.x} ${box.y} ${box.w} ${box.h}`} preserveAspectRatio="xMidYMid meet" role="img" aria-label={`ノード ${nodes.length} 個の流れ図`} style={{ aspectRatio: `${box.w} / ${Math.max(box.h, box.w / 5)}` }}>
        {edges.map(([a, b], i) => { const x1 = a.x + NW; const y1 = a.y + NH / 2; const x2 = b.x; const y2 = b.y + NH / 2; const dx = Math.max(40, Math.abs(x2 - x1) / 2);
          return <path key={i} className="wd-edge" d={`M${x1} ${y1} C${x1 + dx} ${y1} ${x2 - dx} ${y2} ${x2} ${y2}`} />; })}
        {nodes.map((n) => (
          <g key={n.id} className="wd-node" data-trigger={n.type === "trigger" || undefined} transform={`translate(${n.x} ${n.y})`}>
            <rect width={NW} height={NH} rx="11" />
            <circle cx="17" cy={NH / 2} r="4" />
            <text x="31" y={NH / 2 + 5}>{(n.name || NODE_TYPES[n.type ?? ""]?.label || n.type || "").slice(0, 11)}</text>
          </g>
        ))}
      </svg>
    </button>
  );
}
