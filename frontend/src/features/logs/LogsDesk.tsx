// Logs の PC 版（1360px〜）の外枠: 左にアプリ、右にログ（選んでいないときは「ログの今」）。最初の JS に入れないよう、pages/Logs.tsx から lazy で読む。
import type { ReactNode } from "react";
import { Link } from "react-router-dom";
import { IconGrid, IconLogs } from "../../components/icons";
import { EmptyStage, Lamp, SectionH, type Tone } from "../lux/kit";
import type { ManagedApp } from "../../types";

const APP_WORD: Record<string, string> = { RUNNING: "稼働中", STOPPED: "停止", FAILED: "失敗", DEGRADED: "不調", STARTING: "起動中", STOPPING: "停止中", RESTARTING: "再起動中", UNKNOWN: "不明" };
const appTone = (a: ManagedApp): Tone => (a.runtime.status === "RUNNING" ? "ok" : a.runtime.status === "FAILED" ? "err" : a.runtime.status === "STOPPED" || a.runtime.status === "UNKNOWN" ? "off" : "warn");

/** PC で、まだアプリを選んでいないときの右の列（空にしない）: いま流れているログへの入口と、ここでできること。 */
function LogsOverview({ apps, onPick }: { apps: ManagedApp[]; onPick: (id: number) => void }) {
  const running = apps.filter((a) => a.runtime.status === "RUNNING");
  const failed = apps.filter((a) => a.runtime.status === "FAILED" || a.runtime.status === "DEGRADED");
  return (
    <div className="min-h-0 flex-1 overflow-y-auto" style={{ padding: "var(--lx-pad) clamp(24px, 3vw, 64px)" }}>
      <div className="lb-pane lx-enter" data-testid="logs-overview" style={{ maxWidth: 1680 }}>
        <div className="lx-stat" data-size="lg"><span className="k">ログの今</span><span className="v">{running.length}<small>件のアプリが、いま書いています</small></span></div>
        <p className="max-w-[44em] text-[13.5px] leading-7 text-zinc-600 dark:text-zinc-400">アプリを選ぶと、ここにログが流れます。</p>
        {failed.length > 0 && (
          <section className="lx-section" aria-label="まず見る">
            <SectionH>まず見る</SectionH>
            <div className="grid gap-2">{failed.map((a) => <button key={a.id} type="button" className="lb-note flex items-center gap-3 text-left" data-tone="err" onClick={() => onPick(a.id)}><b className="font-semibold">{a.name}</b><span className="flex-1">{APP_WORD[a.runtime.status]}しています。ログで原因を見る</span>›</button>)}</div>
          </section>
        )}
        <div className="lb-cols">
          <section className="lx-section" aria-label="いま流れているログ">
            <SectionH>いま流れているログ</SectionH>
            {running.length ? (
              <div className="lb-tiles">{running.slice(0, 8).map((a) => (
                <button key={a.id} type="button" className="lb-tile" data-row="" onClick={() => onPick(a.id)} aria-label={`${a.name} のログを開く`}>
                  <Lamp tone="ok" /><span className="min-w-0 flex-1"><span className="lb-row-t">{a.name}</span><span className="lb-row-s">稼働中</span></span><span className="text-zinc-500">›</span>
                </button>
              ))}</div>
            ) : <p className="text-[12.5px] leading-6 text-zinc-500">動いているアプリはありません。止まっているアプリも、左の一覧から前のログを読めます。</p>}
          </section>
          <section className="lx-section" aria-label="ここでできること">
            <SectionH>ここでできること</SectionH>
            <ul className="lx-empty-can" style={{ borderTop: 0, paddingTop: 0, margin: 0 }}>
              <li>流れるログを追う。止めて読み、再開すると溜めた分が入ります。</li>
              <li>正規表現で探す。警告から・エラーだけに絞る。</li>
              <li>stdout・stderr・journal・アプリのログファイルを切り替える。</li>
              <li>ダウンロードとコピー（鍵などの値は伏せて出ます）。</li>
            </ul>
          </section>
        </div>
      </div>
    </div>
  );
}

export default function LogsDesk({ apps: shown, loaded, appId, onPick: pick, detail }: { apps: ManagedApp[]; loaded: boolean; appId: number | null; onPick: (id: number) => void; detail: ReactNode }) {
  return loaded && shown.length === 0 ? (
          <EmptyStage testid="logs-empty" mark={<IconLogs />} title="ログを見るアプリがまだありません"
            desc="Apps にサーバーやスクリプトを登録すると、その出力がここに流れます。"
            actions={<Link className="lx-btn" data-primary="" to="/apps?add=1"><IconGrid />アプリを登録</Link>}
            can={["流れるログを追う・止めて読む", "正規表現で探す・警告とエラーだけに絞る", "ダウンロード・コピー（鍵などの値は伏せて出ます）"]}
            ghost={[{ t: "Web サーバー", s: "stdout · 1,204 行", tone: "ok" }, { t: "夜間の集計", s: "停止中", tone: "off" }, { t: "画像の変換", s: "stderr · 警告 3", tone: "warn" }]} />
  ) : (
          <div className="lx-split flex-1" data-list="narrow">
            <nav className="lx-split-list" aria-label="アプリ" data-testid="logs-apps">
              <div className="lb-list-h"><span className="lx-eyebrow">アプリ</span></div>
              <ul className="grid gap-1">
                {shown.map((a) => (
                  <li key={a.id}>
                    <button type="button" className="lx-row lb-row" aria-current={a.id === appId ? "true" : undefined} onClick={() => pick(a.id)}>
                      <Lamp tone={appTone(a)} />
                      <span className="lb-row-main"><span className="lb-row-t">{a.name}</span><span className="lb-row-s">{APP_WORD[a.runtime.status] ?? a.runtime.status}</span></span>
                      <span className="lb-row-go">›</span>
                    </button>
                  </li>
                ))}
              </ul>
            </nav>
            <div className="lx-split-detail" data-flush="" data-testid="logs-detail">
              {appId == null ? <LogsOverview apps={shown} onPick={pick} /> : detail}
            </div>
          </div>
  );
}
