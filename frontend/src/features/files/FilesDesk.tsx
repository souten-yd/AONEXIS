/** Files の PC の姿（幅 1360px〜・一覧＋下見。docs/design-lux-desktop.md 4.2）。
 *  上の帯: 置き場・パンくず・主操作（アップロード）＋メニュー。左: 一覧（名前・サイズ・更新で並べ替え）。右: 選んだファイルの下見（画像・PDF・音・動画・テキスト）と操作。
 *  選んでいないときは「このフォルダ」（数・種類の内訳・最近変わった物・次の一手）。フォルダは 1 回押すと入る。ファイルは 1 回で下見、2 回で開く（編集・大きな下見）。 */
import { useMemo, useState, type ReactNode } from "react";
import { useQuery } from "@tanstack/react-query";
import { useMachine } from "../../api/machine";
import { formatBytes } from "../../lib/format";
import { DropdownMenu, Skeleton, type MenuItem } from "../../components/ui";
import { IconDots, IconDownload, IconFile, IconFolder, IconPlus, IconUpload } from "../../components/icons";
import { ContextActionsMenu } from "../addons/ContextActionsMenu";
import { Meter, NextList, SectionH, useEscape } from "../lux/kit";
import { PlaceSelect } from "./PlaceSelect";
import { ARCHIVE_EXT, AUDIO_EXT, FilePreview, IMAGE_EXT, PDF_EXT, TEXT_EXT, VIDEO_EXT, isPreviewable, type Entry, type Preset } from "./fileView";
import "./files-desk.css";

export interface FilesDeskProps {
  /** 今の機械が使えないときの案内（使えるときは null）。 */
  away: ReactNode;
  path: string;
  presets: Preset[];
  activePreset?: Preset;
  crumbs: { label: string; path: string }[];
  entries: Entry[];
  loading: boolean;
  error: string | null;
  selected: Entry | null;
  onSelect: (e: Entry | null) => void;
  setPath: (p: string) => void;
  entryItems: (e: Entry) => MenuItem[];
  pageMenu: ReactNode;
  uploadBar: ReactNode;
  /** 届いている物（ほかの機械の成果物・URL から保存中の物）。 */
  arrivals: ReactNode;
  canEdit: boolean;
  onUpload: () => void;
  onNewFolder: () => void;
  onUrlSave: () => void;
  onEdit: (e: Entry) => void;
  onFullPreview: (e: Entry) => void;
}

type SortKey = "name" | "size" | "mtime";
const when = (t: number, long = false) => new Date(t * 1000).toLocaleString("ja-JP", long ? undefined : { month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit" });
const KINDS: [string, (e: Entry) => boolean][] = [
  ["フォルダ", (e) => e.is_dir], ["画像", (e) => IMAGE_EXT.test(e.name)], ["文書・コード", (e) => TEXT_EXT.test(e.name) || PDF_EXT.test(e.name)],
  ["音・動画", (e) => AUDIO_EXT.test(e.name) || VIDEO_EXT.test(e.name)], ["アーカイブ", (e) => ARCHIVE_EXT.test(e.name)], ["その他", () => true],
];
const kindOf = (e: Entry) => KINDS.find(([, test]) => test(e))![0];

export default function FilesDesk(p: FilesDeskProps) {
  const { entries, selected, onSelect, setPath } = p;
  const [sort, setSort] = useState<{ key: SortKey; desc: boolean }>({ key: "name", desc: false });
  useEscape(selected != null, () => onSelect(null));
  const sorted = useMemo(() => {
    const dir = sort.desc ? -1 : 1;
    const cmp = (a: Entry, b: Entry) => (sort.key === "name" ? a.name.localeCompare(b.name, "ja") : sort.key === "size" ? a.size - b.size : a.mtime - b.mtime) * dir;
    return [...entries].sort((a, b) => (a.is_dir === b.is_dir ? cmp(a, b) : a.is_dir ? -1 : 1));   // フォルダは常に先
  }, [entries, sort]);
  const open = (e: Entry) => { if (e.is_dir) setPath(e.path); else if (TEXT_EXT.test(e.name)) p.onEdit(e); else if (isPreviewable(e.name)) p.onFullPreview(e); };
  const head = (key: SortKey, label: string, cls = "") => (
    <button type="button" className={`fd-th ${cls}`} aria-pressed={sort.key === key} aria-label={`${label}で並べ替え`} onClick={() => setSort((s) => ({ key, desc: s.key === key ? !s.desc : key !== "name" }))}>
      {label}{sort.key === key && <span aria-hidden>{sort.desc ? " ↓" : " ↑"}</span>}
    </button>
  );
  /** 上下の矢印で行を移る（一覧の中だけ）。 */
  const onKeys = (ev: React.KeyboardEvent<HTMLUListElement>) => {
    if (ev.key !== "ArrowDown" && ev.key !== "ArrowUp" && ev.key !== "j" && ev.key !== "k") return;
    const rows = [...ev.currentTarget.querySelectorAll<HTMLElement>("[data-file-row]")]; const at = rows.indexOf(document.activeElement as HTMLElement);
    const next = rows[Math.max(0, Math.min(rows.length - 1, at + (ev.key === "ArrowDown" || ev.key === "j" ? 1 : -1)))];
    if (next) { ev.preventDefault(); next.focus(); }
  };
  return (
    <>
      <div className="lb-band">
        <PlaceSelect presets={p.presets} activePreset={p.activePreset} path={p.path} setPath={setPath} className="fd-select" />
        <nav aria-label="パス" className="lb-grow fd-crumbs">
          {p.crumbs.map((c, i) => (
            <span key={c.path} className="contents">
              {i > 0 && <span className="fd-sep" aria-hidden>/</span>}
              <button type="button" onClick={() => setPath(c.path)} aria-current={i === p.crumbs.length - 1 ? "location" : undefined}>{c.label}</button>
            </span>
          ))}
        </nav>
        {!p.away && <><span className="lb-count"><b>{entries.length.toLocaleString()}</b> 項目</span>
        {p.canEdit && <button type="button" className="lx-btn" data-primary="" onClick={p.onUpload} aria-label="ファイルをアップロード"><IconUpload />アップロード</button>}
        {p.pageMenu}</>}
      </div>
      <div className="fd-extra empty:hidden">{p.uploadBar}{p.arrivals}</div>
      {p.away ? <div className="min-h-0 flex-1 overflow-y-auto"><div className="max-w-2xl px-6 py-4">{p.away}</div></div> : <div className="lx-split flex-1">
        <div className="lx-split-list" data-testid="files-list">
          <div className="fd-head">{head("name", "名前", "fd-c-name")}{head("size", "サイズ", "fd-c-size")}{head("mtime", "更新", "fd-c-time")}<span className="fd-c-menu" /></div>
          {p.loading ? <div className="grid gap-2 py-2">{[0, 1, 2, 3].map((i) => <Skeleton key={i} className="h-10" />)}</div>
            : p.error ? <p className="lb-note mt-2" data-tone="err">{p.error}</p>
            : sorted.length === 0 ? <p className="px-3 py-8 text-sm text-zinc-500">空のフォルダです</p> : (
              <ul className="grid" onKeyDown={onKeys}>
                {sorted.map((e) => (
                  <li key={e.path} className="fd-li">
                    <div role="button" tabIndex={0} data-file-row className="lx-row fd-row" aria-current={selected?.path === e.path ? "true" : undefined}
                      onClick={() => (e.is_dir ? setPath(e.path) : onSelect(e))} onDoubleClick={() => open(e)}
                      onKeyDown={(ev) => { if (ev.target !== ev.currentTarget) return; if (ev.key === "Enter") { ev.preventDefault(); if (e.is_dir || selected?.path === e.path) open(e); else onSelect(e); } else if (ev.key === " ") { ev.preventDefault(); if (!e.is_dir) onSelect(e); } }}>
                      <span className="fd-ico" data-dir={e.is_dir || undefined} aria-hidden>{e.is_dir ? <IconFolder /> : <IconFile />}</span>
                      <span className="fd-c-name fd-name">{e.name}{e.is_symlink && " ↗"}</span>
                      <span className="fd-c-size num">{e.is_dir ? "—" : formatBytes(e.size)}</span>
                      <span className="fd-c-time num">{when(e.mtime)}</span>
                    </div>
                    <span className="fd-c-menu fd-menu">
                      {!e.is_dir && <ContextActionsMenu contextType="file" resourceId={e.path} />}
                      <DropdownMenu ariaLabel={`${e.name} のメニュー`} trigger={<IconDots />} items={p.entryItems(e)} />
                    </span>
                  </li>
                ))}
              </ul>
            )}
        </div>
        <div className="lx-split-detail" data-testid="files-detail">
          {selected ? <FilePane key={selected.path} e={selected} {...p} /> : <FolderOverview {...p} />}
        </div>
      </div>}
    </>
  );
}

function FolderOverview({ entries, crumbs, canEdit, loading, onSelect, setPath, onUpload, onNewFolder, onUrlSave }: FilesDeskProps) {
  const dirs = entries.filter((e) => e.is_dir).length;
  const files = entries.filter((e) => !e.is_dir);
  const total = files.reduce((n, e) => n + e.size, 0);
  const kinds = KINDS.map(([name]) => [name, entries.filter((e) => kindOf(e) === name).length] as const).filter(([, n]) => n > 0);
  const recent = [...entries].sort((a, b) => b.mtime - a.mtime).slice(0, 7);
  const name = crumbs[crumbs.length - 1]?.label ?? "";
  const next = canEdit ? [
    { icon: <IconUpload />, title: "ファイルをアップロード", desc: "この画面へ落としても入ります", onClick: onUpload },
    { icon: <IconPlus />, title: "新しいフォルダ", desc: "ここに作る", onClick: onNewFolder },
    { icon: <IconDownload />, title: "URL から保存", desc: "大きなファイルはサーバーが取りに行きます", onClick: onUrlSave },
  ] : [];
  if (!loading && entries.length === 0) {
    return (
      <div className="lb-pane lb-wide" data-testid="files-overview">
        <div className="lx-empty lx-enter">
          <span className="lx-empty-mark"><IconFolder /></span>
          <p className="lx-empty-t">「{name}」はまだ空です</p>
          <p className="lx-empty-d">ファイルをこの画面へ落とすか、アップロードで入れられます。入れた物は、選ぶとここで下見できます。</p>
          {canEdit && <div className="lx-empty-acts"><button className="lx-btn" data-primary="" onClick={onUpload}><IconUpload />アップロード</button><button className="lx-btn" onClick={onNewFolder}>新しいフォルダ</button></div>}
          <ul className="lx-empty-can"><li>画像・PDF・音・動画・テキストを、開かずに右で下見</li><li>テキストとコードは、その場で編集</li><li>圧縮・展開、URL からの保存、消した物はごみ箱から戻せます</li></ul>
        </div>
      </div>
    );
  }
  return (
    <div className="lb-pane lb-wide lx-enter" data-testid="files-overview">
      <div className="lb-head">
        <span className="lb-mark" data-size="lg"><IconFolder /></span>
        <div className="lx-stat" data-size="lg"><span className="k">{name}</span><span className="v">{entries.length.toLocaleString()}<small>項目 · フォルダ {dirs} · ファイル {files.length} · {formatBytes(total)}</small></span></div>
      </div>
      <p className="max-w-[44em] text-[13.5px] leading-7 text-zinc-600 dark:text-zinc-400">ファイルを選ぶと、ここに下見が出ます。2 回押すと開きます（テキストは編集、画像や PDF は大きく）。</p>
      <div className="lb-cols">
        <section className="lx-section" aria-label="最近変わった物">
          <SectionH>最近変わった物</SectionH>
          <ol className="lb-log">
            {recent.map((e) => (
              <li key={e.path}><button type="button" onClick={() => (e.is_dir ? setPath(e.path) : onSelect(e))}>
                <span className="fd-ico" data-dir={e.is_dir || undefined} aria-hidden>{e.is_dir ? <IconFolder /> : <IconFile />}</span>
                <span className="min-w-0 flex-1"><span className="lb-log-m">{e.name}</span></span>
                <span className="lb-log-t num">{e.is_dir ? "フォルダ" : formatBytes(e.size)} · {when(e.mtime)}</span>
              </button></li>
            ))}
          </ol>
        </section>
        <div className="grid gap-[var(--lx-gap)]">
          <section className="lx-section" aria-label="種類">
            <SectionH>種類</SectionH>
            {kinds.map(([k, n]) => <Meter key={k} name={k} p={n / entries.length} value={n.toLocaleString()} />)}
          </section>
          {next.length > 0 && <section className="lx-section" aria-label="次の一手"><SectionH>次の一手</SectionH><NextList label="次の一手" items={next} /></section>}
        </div>
      </div>
    </div>
  );
}

function FilePane({ e, canEdit, entryItems, onEdit, onFullPreview, onSelect }: FilesDeskProps & { e: Entry }) {
  const { api, url } = useMachine();
  const isText = TEXT_EXT.test(e.name);
  const media = isPreviewable(e.name);
  const text = useQuery({
    queryKey: ["file-peek", e.path, e.mtime],
    queryFn: () => api<{ content: string }>(`/files/text?path=${encodeURIComponent(e.path)}`),
    enabled: isText && e.size <= 400_000, retry: false, staleTime: 30_000,
  });
  const download = url(`/files/download?path=${encodeURIComponent(e.path)}`);
  const lines = text.data?.content.split("\n") ?? [];
  return (
    <article className="lb-pane lb-wide fd-pane lx-enter" aria-label={`${e.name} の下見`} data-testid="file-pane">
      <header className="lb-head">
        <span className="lb-mark" data-size="lg"><IconFile /></span>
        <div className="lb-head-main">
          <h2 className="lb-title">{e.name}</h2>
          <p className="lb-sub"><span className="lx-tag">{kindOf(e)}</span><span>{formatBytes(e.size)}</span><span>{when(e.mtime, true)}</span></p>
        </div>
        <div className="lb-acts">
          <a className="lx-btn" href={download} aria-label={`${e.name} をダウンロード`}><IconDownload />ダウンロード</a>
          {isText ? <button className="lx-btn" data-primary="" onClick={() => onEdit(e)}>{canEdit ? "編集" : "開く"}</button>
            : media ? <button className="lx-btn" data-primary="" onClick={() => onFullPreview(e)}>大きく見る</button> : null}
          <DropdownMenu ariaLabel={`${e.name} の操作`} trigger={<IconDots />} items={[...entryItems(e).filter((it) => !["Download", "Preview", "Edit", "Info"].includes(it.label)), { label: "下見を閉じる", onSelect: () => onSelect(null) }]} />
        </div>
      </header>
      <div className="fd-stage" data-kind={media ? (PDF_EXT.test(e.name) ? "pdf" : AUDIO_EXT.test(e.name) ? "audio" : "media") : isText ? "text" : "none"}>
        {media ? <FilePreview entry={e} />
          : isText ? (
            e.size > 400_000 ? <p className="fd-none">大きなテキスト（{formatBytes(e.size)}）なので、下見は出しません。「{canEdit ? "編集" : "開く"}」で開けます。</p>
              : text.isLoading ? <Skeleton className="h-48" />
              : text.isError ? <p className="fd-none">下見を読めませんでした。</p>
              : <pre className="fd-text" tabIndex={0} aria-label={`${e.name} の中身`}><code>{lines.slice(0, 600).join("\n")}{lines.length > 600 ? `\n… ほか ${(lines.length - 600).toLocaleString()} 行` : ""}</code></pre>
          ) : <p className="fd-none">この種類は、ここでは下見できません。ダウンロードして開いてください。</p>}
      </div>
      <dl className="lx-dl fd-facts">
        <dt>パス</dt><dd className="font-mono text-[12px]">{e.path}</dd>
        <dt>サイズ</dt><dd>{formatBytes(e.size)}（{e.size.toLocaleString()} バイト）</dd>
        <dt>更新</dt><dd>{when(e.mtime, true)}</dd>
        {isText && text.data && <><dt>行数</dt><dd>{lines.length.toLocaleString()}</dd></>}
      </dl>
    </article>
  );
}
