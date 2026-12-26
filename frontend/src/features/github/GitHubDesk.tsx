/** GitHub の PC の姿（幅 1360px〜・一覧＋詳細。docs/design-lux-desktop.md 4.2）。
 *  左: リポジトリの一覧。右: 選んだリポジトリの今（枝・最新のコミット・記録の流れ）。選んでいないときは「リポジトリの今」（まとめ）。
 *  主操作は「更新」1 個。保存はその隣、リバート・削除はメニューの中（確認は前のシートのまま）。 */
import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { api } from "../../api/client";
import { useAuth } from "../../stores";
import { DropdownMenu, Skeleton } from "../../components/ui";
import { IconBranch, IconChevronRight, IconDots, IconDownload, IconFolder, IconKey, IconPlus, IconTerminal } from "../../components/icons";
import { EmptyStage, Lamp, NextList, SectionH, useEscape } from "../lux/kit";
import { timeAgo, type LogEntry, type Repo } from "./repo";

export interface GitHubDeskProps {
  repos: Repo[];
  auth?: { available: boolean; logged_in: boolean; account: string };
  busyId: number | null;
  selectedId: number | null;
  onSelect: (id: number | null) => void;
  onAdd: () => void;
  onLogin: () => void;
  onUpdate: (repo: Repo) => void;
  onSave: (repo: Repo) => void;
  onRevert: (repo: Repo) => void;
  onDelete: (repo: Repo) => void;
}

const tone = (r: Repo) => (!r.status.ok ? "err" : r.status.dirty ? "warn" : "ok");
const word = (r: Repo) => (!r.status.ok ? "読めません" : r.status.dirty ? "未保存の変更" : "保存済み");

export default function GitHubDesk(p: GitHubDeskProps) {
  const { repos, selectedId, onSelect } = p;
  const can = useAuth((s) => s.can);
  const selected = repos.find((r) => r.id === selectedId) ?? null;
  useEscape(selected != null, () => onSelect(null));
  if (repos.length === 0) {
    return (
      <EmptyStage testid="github-empty" mark={<IconBranch />} title="リポジトリを追加しましょう"
        desc="リポジトリ URL を追加すると、クローン・更新・保存・リバートをボタンで操作できます。"
        actions={can("apps.edit") && <>
          <button className="lx-btn" data-primary="" onClick={p.onAdd}><IconPlus />最初のリポジトリを追加</button>
          {p.auth?.available && !p.auth.logged_in && <button className="lx-btn" onClick={p.onLogin}>GitHub にログイン</button>}
        </>}
        can={["最新を取り込む（更新）と、いまの変更を記録する（保存）", "記録の流れを見て、選んだ時点へ戻す（リバート）", "非公開のリポジトリは、先に GitHub にログイン"]}
        ghost={[{ t: "sample-app", s: "main · 3 時間前 · 画面の文言を直す", tone: "ok" }, { t: "notes", s: "main · 2 日前 · 12 月の記録", tone: "warn", tag: "未保存" }, { t: "tools", s: "dev · 5 日前 · 変換の道具を追加", tone: "ok" }]} />
    );
  }
  return (
    <div className="lx-split flex-1">
      <div className="lx-split-list" data-testid="github-list">
        <div className="lb-list-h"><span className="lb-count"><b>{repos.length}</b> 件のリポジトリ</span></div>
        <ul className="grid gap-1">
          {repos.map((r, i) => (
            <li key={r.id}>
              <button type="button" className="lx-row lb-row lx-enter" style={{ "--i": Math.min(i, 8) } as React.CSSProperties} aria-current={r.id === selectedId ? "true" : undefined} onClick={() => onSelect(r.id)}>
                <span className="lb-mark"><IconBranch /></span>
                <span className="lb-row-main">
                  <span className="lb-row-t">{r.name}</span>
                  <span className="lb-row-s">{r.status.ok ? `${r.status.branch} · ${r.status.commit_message ?? ""}` : r.status.error}</span>
                </span>
                {r.status.dirty ? <span className="lx-tag" data-tone="warn">未保存の変更</span> : !r.status.ok ? <span className="lx-tag" data-tone="err">読めません</span>
                  : <span className="num flex-none text-[11.5px] text-zinc-500">{timeAgo(r.status.commit_time)}</span>}
              </button>
            </li>
          ))}
        </ul>
      </div>
      <div className="lx-split-detail" data-testid="github-detail">
        {selected ? <RepoPane key={selected.id} repo={selected} {...p} /> : <Overview {...p} />}
      </div>
    </div>
  );
}

function Overview({ repos, auth, onSelect, onAdd, onLogin }: GitHubDeskProps) {
  const can = useAuth((s) => s.can);
  const dirty = repos.filter((r) => r.status.dirty);
  const broken = repos.filter((r) => !r.status.ok);
  const recent = [...repos].filter((r) => r.status.ok).sort((a, b) => (b.status.commit_time ?? 0) - (a.status.commit_time ?? 0)).slice(0, 8);
  return (
    <div className="lb-pane lb-wide lx-enter" data-testid="github-overview">
      <div className="lb-head">
        <div className="lx-stat" data-size="lg"><span className="k">リポジトリの今</span><span className="v">{repos.length}<small>件{dirty.length > 0 && ` · 未保存 ${dirty.length} 件`}</small></span></div>
      </div>
      <p className="lb-sub">
        <Lamp tone={auth?.logged_in ? "ok" : "off"} />
        {auth?.logged_in ? `${auth.account} でログイン中` : auth?.available ? "GitHub にログインしていません（公開のリポジトリは使えます）" : "GitHub の道具（gh）が見つかりません"}
      </p>
      {(dirty.length > 0 || broken.length > 0) && (
        <section className="lx-section" aria-label="要対応" data-testid="github-care">
          <SectionH>要対応</SectionH>
          <ul className="grid gap-2">
            {[...broken, ...dirty].map((r) => (
              <li key={r.id}><button type="button" className="lb-note flex w-full items-center gap-3 text-left" data-tone={r.status.ok ? undefined : "err"} onClick={() => onSelect(r.id)}>
                <b className="font-semibold">{r.name}</b><span className="min-w-0 flex-1 truncate">{r.status.ok ? "保存していない変更があります" : r.status.error}</span><IconChevronRight />
              </button></li>
            ))}
          </ul>
        </section>
      )}
      <div className="lb-cols">
        <section className="lx-section" aria-label="最近の記録">
          <SectionH>最近の記録</SectionH>
          <ol className="lb-log">
            {recent.map((r) => (
              <li key={r.id}>
                <button type="button" onClick={() => onSelect(r.id)}>
                  <span className="lb-log-sha num">{r.status.commit}</span>
                  <span className="min-w-0 flex-1"><span className="lb-log-m">{r.status.commit_message}</span><span className="lb-log-s">{r.name} · {r.status.branch}</span></span>
                  <span className="lb-log-t num">{timeAgo(r.status.commit_time)}</span>
                </button>
              </li>
            ))}
          </ol>
        </section>
        <section className="lx-section" aria-label="次の一手">
          <SectionH>次の一手</SectionH>
          <NextList label="次の一手" items={[
            ...(can("apps.edit") ? [{ icon: <IconPlus />, title: "リポジトリを追加", desc: "URL からクローンして管理フォルダへ", onClick: onAdd }] : []),
            ...(can("apps.edit") && auth?.available && !auth.logged_in ? [{ icon: <IconKey />, title: "GitHub にログイン", desc: "非公開のリポジトリを使う前に", onClick: onLogin }] : []),
            { icon: <IconFolder />, title: "フォルダを見る", desc: "Files で中身を開く", to: "/files" },
            { icon: <IconTerminal />, title: "ターミナルを開く", desc: "細かい git の操作はこちら", to: "/terminal" },
          ]} />
        </section>
      </div>
      <p className="flex items-center gap-2 text-[11.5px] text-zinc-500"><kbd className="lx-kbd">Esc</kbd>詳細を閉じる</p>
    </div>
  );
}

function RepoPane({ repo, busyId, onSelect, onUpdate, onSave, onRevert, onDelete }: GitHubDeskProps & { repo: Repo }) {
  const can = useAuth((s) => s.can);
  const busy = busyId === repo.id;
  const { data: log, isLoading } = useQuery({ queryKey: ["gitrepo-log", repo.id], queryFn: () => api<LogEntry[]>(`/gitrepos/${repo.id}/log`), enabled: repo.status.ok, retry: false });
  return (
    <article className="lb-pane lb-wide lx-enter" aria-label={`${repo.name} の詳細`} data-testid="repo-pane">
      <header className="lb-head">
        <span className="lb-mark" data-size="lg"><IconBranch /></span>
        <div className="lb-head-main">
          <h2 className="lb-title">{repo.name}</h2>
          <p className="lb-sub">
            <Lamp tone={tone(repo)} /><span>{word(repo)}</span>
            {repo.status.ok && <span className="lx-tag" data-tone="metal">{repo.status.branch}</span>}
            {repo.status.ok && <span>{repo.status.commit} · {timeAgo(repo.status.commit_time)}</span>}
          </p>
        </div>
        <div className="lb-acts">
          {can("apps.edit") && <button className="lx-btn" disabled={busy} onClick={() => onSave(repo)}>保存</button>}
          {can("apps.edit") && <button className="lx-btn" data-primary="" disabled={busy} onClick={() => onUpdate(repo)}><IconDownload />{busy ? "実行中..." : "更新"}</button>}
          <DropdownMenu ariaLabel={`${repo.name} のメニュー`} trigger={<IconDots />} items={[
            ...(can("apps.edit") ? [{ label: "リバート（前の時点へ戻す）", onSelect: () => onRevert(repo) }] : []),
            ...(can("apps.delete") ? [{ label: "削除", danger: true, onSelect: () => onDelete(repo) }] : []),
            { label: "詳細を閉じる", onSelect: () => onSelect(null) },
          ]} />
        </div>
      </header>
      {!repo.status.ok && <div className="lb-note" data-tone="err">{repo.status.error}</div>}
      {repo.status.dirty && <div className="lb-note">保存していない変更があります。「保存」で記録すると、あとでリバートで戻せます。</div>}
      <div className="lb-cols">
        <section className="lx-section" aria-label="記録の流れ">
          <SectionH more={can("apps.edit") && <button type="button" className="lx-more" onClick={() => onRevert(repo)}>戻す時点を選ぶ<IconChevronRight /></button>}>記録の流れ</SectionH>
          {isLoading ? <Skeleton className="h-40" /> : (log ?? []).length === 0 ? <p className="text-[12.5px] leading-6 text-zinc-500">記録を読めませんでした。</p> : (
            <ol className="lb-log" data-rail="" data-testid="repo-log">
              {(log ?? []).map((l, i) => (
                <li key={l.sha} aria-current={i === 0 ? "true" : undefined}>
                  <div>
                    <span className="lb-log-sha num">{l.sha.slice(0, 7)}</span>
                    <span className="min-w-0 flex-1"><span className="lb-log-m">{l.message}</span></span>
                    <span className="lb-log-t num">{i === 0 ? "現在" : timeAgo(l.time)}</span>
                  </div>
                </li>
              ))}
            </ol>
          )}
        </section>
        <section className="lx-section" aria-label="場所">
          <SectionH more={<Link className="lx-more" to={`/files?path=${encodeURIComponent(repo.path)}`}>フォルダを開く<IconChevronRight /></Link>}>場所</SectionH>
          <dl className="lx-dl">
            <dt>URL</dt><dd className="font-mono text-[12px]">{repo.url}</dd>
            <dt>フォルダ</dt><dd className="font-mono text-[12px]">{repo.path}</dd>
            {repo.status.ok && <><dt>枝</dt><dd>{repo.status.branch}</dd><dt>最新</dt><dd>{repo.status.commit} · {repo.status.commit_message}</dd></>}
          </dl>
          <div className="mt-6">
            <NextList label="関連" items={[
              { icon: <IconFolder />, title: "フォルダを開く", desc: "Files で中身を見る・編集する", to: `/files?path=${encodeURIComponent(repo.path)}` },
              { icon: <IconTerminal />, title: "ターミナルを開く", desc: "細かい git の操作はこちら", to: "/terminal" },
            ]} />
          </div>
        </section>
      </div>
    </article>
  );
}
