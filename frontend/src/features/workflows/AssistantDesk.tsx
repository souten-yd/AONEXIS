/** Assistant の PC の机（幅 1360px〜。docs/design-lux-desktop.md 4.3）。
 *  - AssistantSide: 会話の脇の列。守り（鍵・外へ出るか）・モデル・この会話の出典と成果物。いまある値を読むだけで、送受信には触らない。
 *  - AssistantWelcome: 新しい会話の姿。時刻のあいさつ・続きから・試せること（押すと入力欄に書き出しが入るだけ。送らない）。
 *  どちらも 1360px 未満では出ない（assistant-desk.css）。 */
import { useMemo } from "react";
import { webUrl } from "../../api/machine";
import { IconBook, IconChat, IconChevronRight, IconChip, IconFile, IconLock, IconLockOpen, IconSearch, IconSparkle, IconTerminal } from "../../components/icons";
import { MachineTag } from "../machines/MachineParts";
import type { ConversationSummary } from "./ConversationHistory";
import type { Msg, SourceItem } from "./chatState";
import "./assistant-desk.css";

const hello = (h: number) => (h < 5 ? "遅くまでおつかれさまです" : h < 11 ? "おはようございます" : h < 18 ? "こんにちは" : "こんばんは");
const isWeb = (url: string) => !!webUrl(url);
const host = (url: string) => { try { return new URL(url).hostname.replace(/^www\./, ""); } catch { return ""; } };

function ago(updatedAt: string): string {
  const iso = updatedAt.endsWith("Z") || /[+-]\d\d:\d\d$/.test(updatedAt) ? updatedAt : `${updatedAt}Z`;
  const t = Date.parse(iso); if (Number.isNaN(t)) return "";
  const m = Math.max(0, Math.round((Date.now() - t) / 60_000));
  return m < 1 ? "たった今" : m < 60 ? `${m}分前` : m < 1440 ? `${Math.round(m / 60)}時間前` : `${Math.round(m / 1440)}日前`;
}

export interface Starter { id: string; label: string; hint: string; text: string; icon: JSX.Element; outside?: boolean; code?: boolean }
const STARTERS: Starter[] = [
  { id: "think", label: "考えを整理する", hint: "論点・選択肢・次の一手に分ける", text: "次のことについて、論点を整理してください: ", icon: <IconChat /> },
  { id: "web", label: "Web で調べる", hint: "検索して、根拠つきで答える", text: "次のことを Web で調べて、根拠つきでまとめてください: ", icon: <IconSearch />, outside: true },
  { id: "docs", label: "手元の資料から答える", hint: "Knowledge の資料を引いて答える", text: "Knowledge の資料をもとに答えてください: ", icon: <IconBook /> },
  { id: "report", label: "調査して報告にする", hint: "分解して集め、引用つきの報告（数分）", text: "次のテーマを調査して、引用つきの報告にしてください: ", icon: <IconSparkle />, outside: true },
  { id: "code", label: "コードを書いてもらう", hint: "OpenCode がこの会話の中で作業する", text: "次の機能を実装してください: ", icon: <IconTerminal />, code: true },
];

export function AssistantWelcome({ name, secret, canCode, recent, onOpen, onStarter }: {
  name: string; secret: boolean; canCode: boolean; recent: ConversationSummary[];
  onOpen: (conversation: ConversationSummary) => void; onStarter: (text: string) => void;
}) {
  const starters = STARTERS.filter((s) => (!s.outside || !secret) && (!s.code || canCode)).slice(0, 4);
  const rows = recent.filter((c) => !c.archived).slice(0, 4);
  return (
    <div className="ad-welcome" data-testid="assistant-welcome">
      <p className="lx-eyebrow lx-enter">{hello(new Date().getHours())}</p>
      <h2 className="ad-welcome-t lx-enter" style={{ "--i": 1 } as React.CSSProperties}>今日は、何から始めますか。</h2>
      <p className="ad-welcome-d lx-enter" style={{ "--i": 2 } as React.CSSProperties}>
        {name}は、内容に合わせて対話・検索・調査・ワークフローを自動で選びます。
        {secret && <span className="lx-tag ml-2 align-middle" data-tone="lock"><IconLock />秘密の会話として始めます</span>}
      </p>
      <div className="ad-welcome-grid">
        <section className="lx-section lx-enter" style={{ "--i": 3 } as React.CSSProperties} aria-label="試せること">
          <div className="lx-section-h"><h3>試せること</h3></div>
          <ul className="ad-starters">
            {starters.map((s) => (
              <li key={s.id}>
                <button type="button" className="ad-starter" data-starter={s.id} onClick={() => onStarter(s.text)} title="入力欄に書き出しを入れます（送りません）">
                  <span className="ad-starter-i" aria-hidden>{s.icon}</span>
                  <span className="min-w-0"><b>{s.label}</b><small>{s.hint}</small></span>
                  <IconChevronRight className="ad-starter-go" aria-hidden />
                </button>
              </li>
            ))}
          </ul>
        </section>
        <section className="lx-section lx-enter" style={{ "--i": 4 } as React.CSSProperties} aria-label="続きから">
          <div className="lx-section-h"><h3>続きから</h3></div>
          {rows.length ? (
            <ul className="ad-recent">
              {rows.map((c) => (
                <li key={`${c.on ?? ""}:${c.id}`}>
                  <button type="button" className="lx-row ad-recent-row" onClick={() => onOpen(c)}>
                    <span className="truncate">{c.title}</span>
                    {c.on && <MachineTag id={c.on} />}
                    {c.confidential && <span className="lx-tag" data-tone="lock"><IconLock />秘密</span>}
                    <time>{ago(c.updated_at)}</time>
                  </button>
                </li>
              ))}
            </ul>
          ) : (
            <p className="ad-none">まだ会話がありません。最初の 1 通を送ると、ここから続きを開けます。</p>
          )}
        </section>
      </div>
    </div>
  );
}

export function AssistantSide({ isNew, secret, away = "", brain = "", externalName, modelPill, modeLabel, modeHint, messages, onOpenSettings, onLock, settingsOpen }: {
  /** 会話を置いている、ほかの機械の名前（手元なら空） */ away?: string;
  /** 答えるモデルのある機械の名前（会話を置いている機械なら空） */ brain?: string;
  isNew: boolean; secret: boolean; externalName: string; modelPill: string; modeLabel: string; modeHint: string;
  messages: Msg[]; onOpenSettings: () => void; onLock: () => void; settingsOpen: boolean;
}) {
  const { sources, files, images, turns } = useMemo(() => {
    const seen = new Set<string>(); const src: SourceItem[] = []; const fl = new Map<string, { add: number; del: number }>(); let img = 0; let n = 0;
    for (let i = messages.length - 1; i >= 0; i -= 1) {
      const m = messages[i]; if (m.role === "user") n += 1;
      for (const s of [...(m.knowledgeSources ?? []), ...(m.sources ?? [])]) {
        const key = s.url || s.title; if (!key || seen.has(key)) continue; seen.add(key); src.push(s);
      }
      if (!m.reverted) for (const c of m.changes ?? []) { const f = fl.get(c.file) ?? { add: 0, del: 0 }; fl.set(c.file, { add: f.add + c.additions, del: f.del + c.deletions }); }
      img += (m.outputImages?.length ?? 0) + (m.media?.items.length ?? 0);
    }
    return { sources: src, files: [...fl.entries()], images: img, turns: n };
  }, [messages]);
  const guarded = sources.filter((s) => s.protected_doc).length;
  return (
    <aside className="ad-side" data-assistant-context aria-label="この会話">
      <section className="lx-section">
        <div className="lx-section-h"><h2>守り</h2></div>
        {secret ? (
          <div className="ad-guard" data-tone="lock">
            <IconLock aria-hidden /><div><b>秘密の会話</b><p>外部への調査と外部の AI を使いません。この機械のモデルだけで答えます。解除はできません。</p></div>
          </div>
        ) : externalName ? (
          <div className="ad-guard" data-tone="warn">
            <IconLockOpen aria-hidden /><div><b>外部の AI へ送ります</b><p>会話・添付・検索や道具の結果が {externalName} へ送られます。</p>
              {!away && <button type="button" className="lx-more" onClick={onLock}>この会話を秘密にする<IconChevronRight /></button>}</div>
          </div>
        ) : (
          <div className="ad-guard">
            <IconLockOpen aria-hidden /><div><b>{brain || away ? `${brain || away} ` : "この機械"}のモデルで答えます</b><p>{away ? `会話とファイルは ${away} に置かれます。` : "Web の検索や調査を使うと、検索の言葉は外へ出ます。"}</p>
              {!away && <button type="button" className="lx-more" onClick={onLock}>この会話を秘密にする<IconChevronRight /></button>}</div>
          </div>
        )}
      </section>

      <section className="lx-section">
        <div className="lx-section-h"><h2>動かし方</h2>
          <button type="button" className="lx-section-x lx-more" onClick={onOpenSettings} aria-expanded={settingsOpen}>変える<IconChevronRight /></button></div>
        <dl className="lx-dl ad-dl">
          <dt><IconChip aria-hidden />モデル</dt><dd>{modelPill || "自動"}</dd>
          <dt><IconSparkle aria-hidden />進め方</dt><dd>{modeLabel}<small>{modeHint}</small></dd>
        </dl>
      </section>

      {isNew ? (
        <section className="lx-section">
          <div className="lx-section-h"><h2>できること</h2></div>
          <ul className="lx-empty-can ad-can">
            <li>画像・PDF・圧縮ファイルを添えて聞けます（＋ から）</li>
            <li>答えの出典は、この列にまとまります</li>
            <li>声で話す・読み上げる（＋ → 会話モード）</li>
            {!away && <li>鍵をかけると、外へ出さずに続けられます</li>}
          </ul>
          <p className="ad-keys"><kbd className="lx-kbd">Enter</kbd>送る<kbd className="lx-kbd">Shift</kbd><kbd className="lx-kbd">Enter</kbd>改行<kbd className="lx-kbd">Ctrl K</kbd>どこへでも</p>
        </section>
      ) : (
        <>
          <section className="lx-section" data-assistant-context-sources>
            <div className="lx-section-h"><h2>出典</h2>{sources.length > 0 && <span className="lx-section-x num">{sources.length} 件</span>}</div>
            {sources.length ? (
              <ol className="ad-sources">
                {sources.slice(0, 12).map((s, i) => {
                  const body = <><b>{s.title || host(s.url) || "無題"}</b><small>{s.protected_doc ? "守る資料" : isWeb(s.url) ? host(s.url) : s.source || "資料"}</small></>;
                  return (
                    <li key={`${s.url}-${i}`} data-guarded={s.protected_doc || undefined}>
                      <span className="ad-source-n num">{s.reference_id || i + 1}</span>
                      {isWeb(s.url) ? <a href={s.url} target="_blank" rel="noreferrer noopener">{body}</a> : <span>{body}</span>}
                      {s.protected_doc && <IconLock className="ad-source-lock" aria-label="守る資料" />}
                    </li>
                  );
                })}
              </ol>
            ) : <p className="ad-none">検索・調査・資料を使った答えの出典が、ここに並びます。</p>}
            {sources.length > 12 && <p className="ad-none">ほか {sources.length - 12} 件は、各回答の下にあります。</p>}
            {guarded > 0 && <p className="ad-none"><span className="lx-tag" data-tone="lock"><IconLock />守る資料 {guarded} 件</span></p>}
          </section>
          <section className="lx-section">
            <div className="lx-section-h"><h2>この会話</h2></div>
            <div className="ad-stats">
              <div className="lx-stat"><span className="k">やり取り</span><span className="v">{turns}<small>回</small></span></div>
              <div className="lx-stat"><span className="k">変更</span><span className="v">{files.length}<small>件</small></span></div>
              <div className="lx-stat"><span className="k">画像</span><span className="v">{images}<small>枚</small></span></div>
            </div>
            {files.length > 0 && (
              <ul className="ad-files">
                {files.slice(0, 8).map(([f, d]) => (
                  <li key={f} title={f}><IconFile aria-hidden /><span className="truncate">{f.split("/").pop()}</span><span className="num ad-add">+{d.add}</span><span className="num ad-del">−{d.del}</span></li>
                ))}
              </ul>
            )}
          </section>
        </>
      )}
    </aside>
  );
}
