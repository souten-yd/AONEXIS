/** Remote の PC の姿（幅 1360px〜・一覧＋詳細。docs/design-lux-desktop.md 4.2）。
 *  左: 接続先の一覧（この PC が先頭）。右: 選んだ接続先（つなぐ・行き先）。選んでいないときは「リモートの今」（中継の状態・できること）。
 *  つなぐと、前と同じく画面いっぱいのビューアへ替わる。削除はメニューの中（確認は前のまま）。 */
import type { ReactNode } from "react";
import { useAuth } from "../../stores";
import { DropdownMenu } from "../../components/ui";
import { IconDots, IconPlus, IconSettings, IconTerminal } from "../../components/icons";
import { EmptyStage, Lamp, NextList, SectionH, useEscape } from "../lux/kit";
import { PROTO_LABEL, type Connection, type RemoteStatus } from "./remoteTypes";

export interface RemoteDeskProps {
  connections: Connection[];
  status?: RemoteStatus;
  notices: ReactNode;
  selectedId: number | null;
  onSelect: (id: number | null) => void;
  onConnect: (c: Connection) => void;
  onAdd: () => void;
  onDelete: (c: Connection) => void;
}

const IconScreen = () => (
  <svg viewBox="0 0 24 24" width="1em" height="1em" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" aria-hidden><rect x="3" y="4.5" width="18" height="12" rx="2" /><path d="M8.5 20h7M12 16.5V20" /></svg>
);
const where = (c: Connection) => `${c.username ? `${c.username}@` : ""}${c.host}:${c.port}`;

export default function RemoteDesk(p: RemoteDeskProps) {
  const { connections, status, selectedId, onSelect } = p;
  const can = useAuth((s) => s.can);
  const ordered = [...connections.filter((c) => c.is_self), ...connections.filter((c) => !c.is_self)];
  const selected = ordered.find((c) => c.id === selectedId) ?? null;
  const canConnect = !!status?.guacd_available;
  useEscape(selected != null, () => onSelect(null));
  if (ordered.length === 0) {
    return (
      <div className="flex min-h-0 flex-1 flex-col overflow-y-auto">
        <div className="px-[var(--lx-pad)] pt-4 empty:hidden">{p.notices}</div>
        <EmptyStage testid="remote-empty" mark={<IconScreen />} title="接続先を追加しましょう"
          desc="RDP / VNC / SSH の接続を追加してブラウザから操作できます。"
          actions={can("remote_desktop.use") && <button className="lx-btn" data-primary="" onClick={p.onAdd}><IconPlus />接続を追加</button>}
          can={["Windows・Linux のデスクトップを、ブラウザの中でそのまま操作", "SSH の端末も同じ画面から", "パスワードはサーバーに預け、画面には出しません"]}
          ghost={[{ t: "この PC", s: "RDP · localhost", tone: "ok" }, { t: "作業用の Windows", s: "RDP · 192.0.2.10:3389", tone: "off" }, { t: "検証のサーバー", s: "SSH · 192.0.2.20:22", tone: "off" }]} />
      </div>
    );
  }
  return (
    <div className="lx-split flex-1">
      <div className="lx-split-list" data-testid="remote-list">
        <div className="lb-list-h"><span className="lb-count"><b>{ordered.length}</b> 件の接続先</span></div>
        <ul className="grid gap-1">
          {ordered.map((c, i) => (
            <li key={c.id}>
              <button type="button" className="lx-row lb-row lx-enter" style={{ "--i": Math.min(i, 8) } as React.CSSProperties} aria-current={c.id === selectedId ? "true" : undefined}
                onClick={() => onSelect(c.id)} onDoubleClick={() => { if (canConnect) p.onConnect(c); }}>
                <span className="lb-mark">{c.is_self ? <IconScreen /> : c.protocol === "ssh" ? <IconTerminal /> : <IconScreen />}</span>
                <span className="lb-row-main"><span className="lb-row-t">{c.name}</span><span className="lb-row-s">{c.is_self ? "この PC の画面" : where(c)}</span></span>
                <span className="lx-tag" data-tone={c.is_self ? "accent" : undefined}>{c.is_self ? "この PC" : PROTO_LABEL[c.protocol] ?? c.protocol}</span>
              </button>
            </li>
          ))}
        </ul>
      </div>
      <div className="lx-split-detail" data-testid="remote-detail">
        {selected ? <ConnPane key={selected.id} c={selected} canConnect={canConnect} {...p} /> : <Overview {...p} ordered={ordered} canConnect={canConnect} />}
      </div>
    </div>
  );
}

const LAST_KEY = "cd-remote-last";      // 最後につないだ接続先の id（この端末だけ。名前や行き先は入れない）

function Overview({ ordered, status, notices, canConnect, onConnect, onAdd, onSelect }: RemoteDeskProps & { ordered: Connection[]; canConnect: boolean }) {
  const can = useAuth((s) => s.can);
  const self = ordered.find((c) => c.is_self);
  const selfDown = status?.self_connection_configured && status.self_connection_available === false;
  // 主操作は 1 つ: 最後につないだ先（この端末が覚えている id）。無ければ「この PC の画面」、それも無ければ先頭。
  const lastId = (() => { try { return Number(localStorage.getItem(LAST_KEY)) || 0; } catch { return 0; } })();
  const main = ordered.find((c) => c.id === lastId) ?? self ?? ordered[0];
  const connect = (c: Connection) => { try { localStorage.setItem(LAST_KEY, String(c.id)); } catch { /* 覚えられなくても、つなぐ */ } onConnect(c); };
  return (
    <div className="lb-pane lb-wide lx-enter" data-testid="remote-overview">
      <div className="lb-head">
        <div className="lx-stat" data-size="lg"><span className="k">リモートの今</span><span className="v">{ordered.length}<small>件の接続先</small></span></div>
        {main && (
          <div className="lb-acts">
            <button type="button" className="lx-btn" data-primary="" disabled={!canConnect} onClick={() => connect(main)} aria-label={`${main.name} へ接続`}>
              <IconScreen />{main.is_self ? "この PC の画面を開く" : `${main.name} へ接続`}
            </button>
          </div>
        )}
      </div>
      <p className="lb-sub"><Lamp tone={canConnect ? (selfDown ? "warn" : "ok") : "warn"} />{canConnect ? (selfDown ? "中継は動いていますが、この PC の RDP が止まっています" : "中継（guacd）は動いています。すぐにつなげます") : "中継（guacd）が動いていないので、いまはつなげません"}</p>
      <div className="grid gap-3 empty:hidden">{notices}</div>
      <div className="lb-cols" data-even="">
        <section className="lx-section" aria-label="ここでできること">
          <SectionH>ここでできること</SectionH>
          <ul className="lx-empty-can" style={{ borderTop: 0, paddingTop: 0, margin: 0 }}>
            <li>この PC の画面を、ブラウザからそのまま操作する。</li>
            <li>ほかの機械へ RDP・VNC・SSH でつなぐ。</li>
            <li>パスワードは預かったまま使い、画面には出しません。</li>
          </ul>
        </section>
        <section className="lx-section" aria-label="次の一手">
          <SectionH>次の一手</SectionH>
          <NextList label="次の一手" items={[
            ...(can("remote_desktop.use") ? [{ icon: <IconPlus />, title: "接続を追加", desc: "RDP・VNC・SSH の行き先を登録", onClick: onAdd }] : []),
            ...(self ? [{ icon: <IconScreen />, title: "この PC の設定を見る", desc: "行き先・使う決まり", onClick: () => onSelect(self.id) }] : []),
            { icon: <IconSettings />, title: "リモートデスクトップの入り切り", desc: "設定 › 静かさと電力", to: "/settings/machine" },
          ]} />
        </section>
      </div>
      <p className="flex items-center gap-2 text-[11.5px] text-zinc-500">一覧の行を 2 回押すと、すぐつなぎます<kbd className="lx-kbd">Esc</kbd>詳細を閉じる</p>
    </div>
  );
}

function ConnPane({ c, canConnect, notices, onConnect, onDelete, onSelect }: RemoteDeskProps & { c: Connection; canConnect: boolean }) {
  const can = useAuth((s) => s.can);
  return (
    <article className="lb-pane lb-wide lx-enter" aria-label={`${c.name} の詳細`} data-testid="remote-pane">
      <header className="lb-head">
        <span className="lb-mark" data-size="lg"><IconScreen /></span>
        <div className="lb-head-main">
          <h2 className="lb-title">{c.name}</h2>
          <p className="lb-sub"><span className="lx-tag" data-tone={c.is_self ? "accent" : undefined}>{c.is_self ? "この PC" : PROTO_LABEL[c.protocol] ?? c.protocol}</span><span>{where(c)}</span></p>
        </div>
        <div className="lb-acts">
          <button className="lx-btn" data-primary="" disabled={!canConnect} onClick={() => onConnect(c)}>接続</button>
          <DropdownMenu ariaLabel={`${c.name} のメニュー`} trigger={<IconDots />} items={[
            ...(!c.is_self && can("remote_desktop.use") ? [{ label: "削除", danger: true, onSelect: () => onDelete(c) }] : []),
            { label: "詳細を閉じる", onSelect: () => onSelect(null) },
          ]} />
        </div>
      </header>
      <div className="grid gap-3 empty:hidden">{notices}</div>
      <div className="lb-cols">
        <section className="lx-section" aria-label="行き先">
          <SectionH>行き先</SectionH>
          <dl className="lx-dl">
            <dt>種類</dt><dd>{PROTO_LABEL[c.protocol] ?? c.protocol}</dd>
            <dt>ホスト</dt><dd className="font-mono text-[12px]">{c.host}</dd>
            <dt>ポート</dt><dd>{c.port}</dd>
            <dt>ユーザー名</dt><dd>{c.username || "—"}</dd>
            <dt>パスワード</dt><dd>{c.has_password ? "預かっています（表示しません）" : "なし（つなぐときに聞かれます）"}</dd>
          </dl>
        </section>
        <section className="lx-section" aria-label="つないだ後">
          <SectionH>つないだ後</SectionH>
          <ul className="lx-empty-can" style={{ borderTop: 0, paddingTop: 0, margin: 0 }}>
            <li>画面いっぱいのビューアに替わります。左上の戻るで、この一覧へ帰ります。</li>
            <li>キーボード・マウス・クリップボードは、ブラウザからそのまま届きます。</li>
            <li>{c.is_self ? "この PC の接続は消せません（設定で入り切りします）。" : "いらなくなった接続は、右上のメニューから削除できます。"}</li>
          </ul>
        </section>
      </div>
    </article>
  );
}
