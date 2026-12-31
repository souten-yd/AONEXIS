import { lazy, Suspense, useEffect, useMemo, useRef, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useSearchParams } from "react-router-dom";
import { useMachine, type Machine } from "../api/machine";
import { useAuth, useToasts } from "../stores";
import { formatBytes } from "../lib/format";
import { BottomSheet, DropdownMenu, Skeleton } from "../components/ui";
import { IconDots, IconFile, IconTrash, IconUpload } from "../components/icons";
import { PageHeader } from "../components/PageHeader";
import { ContextActionsMenu } from "../features/addons/ContextActionsMenu";
import { UrlSaveDialog, UrlSaveList } from "../features/files/UrlSaves";
import { InboxBar } from "../features/files/Inbox";
import { PlaceSelect, placesQuery } from "../features/files/PlaceSelect";
import { MachineNotice, MachineTag } from "../features/machines/MachineParts";
import { useMachines, useMachineView } from "../features/machines/machines";
import { remember } from "../features/machines/seen";
import { MachineCopies, useMachineCopy } from "../features/desk/MachineCopy";

import { ARCHIVE_EXT, FilePreview, TEXT_EXT, isPreviewable, type Entry } from "../features/files/fileView";
import { usePc } from "../features/lux/pc";

const TextEditor = lazy(() => import("../features/files/TextEditor"));
const InboxSheet = lazy(() => import("../features/files/InboxSheet"));
/** PC の姿は、携帯では使わないので最初に読む JS に入れない。 */
const FilesDesk = lazy(() => import("../features/files/FilesDesk"));

interface TrashEntry {
  id: string;
  name: string;
  original_path: string;
  is_dir: boolean;
  size: number;
  deleted_at: number;
}

/** ファイルマネージャーの開始位置。許可ルート全部ではない。 */
interface ArchiveInspection {
  path: string;
  format: string;
  entries: number;
  bytes: number;
  top_level: string[];
  single_root: string | null;
}

/** 取り込み中のアーカイブは隠しファイル名で置き、展開後に片付ける。 */
function stagingName(file: File) {
  return `.cd-import-${file.size}-${file.name}`;
}

export default function FilesPage() {
  const can = useAuth((s) => s.can);
  const show = useToasts((s) => s.show);
  const qc = useQueryClient();
  // 送る先は、この画面を開いた機械に固定（途中で別の機械へ切り替えても、続きの要求はここへ行く）
  const machine = useMachine();
  const { api, url, here } = machine;
  const { name: machineName, ready } = useMachineView();
  const { others } = useMachines();
  /** 知らせの文に添える機械の名前（手元では付けない）。 */
  const at = (particle: string) => (here ? "" : `${machineName} ${particle}`);
  const alive = useRef(true);
  useEffect(() => { alive.current = true; return () => { alive.current = false; }; }, []);
  const [params, setParams] = useSearchParams();
  const pc = usePc();
  const [showHidden, setShowHidden] = useState(false);
  const [detail, setDetail] = useState<Entry | null>(null);
  const [editing, setEditing] = useState<string | null>(null);
  const [previewing, setPreviewing] = useState<Entry | null>(null);
  const [archiveDialog, setArchiveDialog] = useState<{ kind: "create" | "extract"; entry: Entry } | null>(null);
  const [trashOpen, setTrashOpen] = useState(false);
  const [urlSaveOpen, setUrlSaveOpen] = useState(false);
  /** 受け取り箱は URL で開く（?inbox=1・?inbox=settings。設定の検索と通知から直接開ける）。 */
  const inbox = params.get("inbox");
  const setInbox = (value: string | null) => setParams((prev) => { const next = new URLSearchParams(prev); if (value) next.set("inbox", value); else next.delete("inbox"); return next; }, { replace: true });
  const [uploading, setUploading] = useState<{ name: string; received: number; total: number } | null>(null);
  const [dialog, setDialog] = useState<
    | { kind: "mkdir" }
    | { kind: "rename"; entry: Entry }
    | { kind: "copy" | "move"; entry: Entry }
    | null
  >(null);
  const [importing, setImporting] = useState<
    { archive: string; sourceName: string; inspection: ArchiveInspection } | null
  >(null);
  const fileInputRef = useRef<HTMLInputElement>(null);
  const projectInputRef = useRef<HTMLInputElement>(null);
  const uploadAbort = useRef<AbortController | null>(null);

  const { data: presets } = useQuery({ ...placesQuery(machine), enabled: ready });

  const path = params.get("path") || presets?.[0]?.path || "";
  // 閉じた後（別の機械へ切り替えた後）に終わった作業が、今の画面を動かさない
  const setPath = (p: string) => { if (alive.current) setParams({ ...(!here && { on: machine.id }), path: p }); };

  // プリセット外（パス直指定で来た場所）でも選択とパンくずが壊れないようにする。
  const activePreset = useMemo(() => {
    if (!path || !presets) return undefined;
    return [...presets]
      .sort((a, b) => b.path.length - a.path.length)
      .find((preset) => path === preset.path || path.startsWith(`${preset.path}/`));
  }, [path, presets]);

  const { data: listing, isLoading, error } = useQuery({
    queryKey: ["files", path],
    queryFn: () => api<{ path: string; entries: Entry[] }>(`/files/list?path=${encodeURIComponent(path)}`),
    enabled: ready && path !== "",
  });
  useEffect(() => {
    remember(machine.id, `files:${path}`, listing, (list) => list.entries.filter((e) => !e.hidden)
      .map((e) => ({ id: e.path, name: e.name, folder: e.is_dir, detail: e.is_dir ? "" : formatBytes(e.size) })));
  }, [machine.id, path, listing]);

  const { data: trash = [], refetch: refreshTrash } = useQuery({
    queryKey: ["file-trash"],
    queryFn: () => api<TrashEntry[]>("/files/trash"),
    enabled: trashOpen,
  });

  useEffect(() => {
    if (params.get("upload") === "1") {
      fileInputRef.current?.click();
      setPath(path);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const entries = useMemo(
    () => (listing?.entries ?? []).filter((e) => showHidden || !e.hidden),
    [listing, showHidden],
  );

  const refresh = () => qc.invalidateQueries({ queryKey: ["files", path] });

  const upload = async (selected: FileList | null) => {
    if (!selected || selected.length === 0) return;
    for (const file of Array.from(selected)) {
      const controller = new AbortController();
      uploadAbort.current = controller;
      const progress = (received: number) => setUploading({ name: file.name, received, total: file.size });
      try {
        progress(0);
        await apiUpload(machine, path, file, false, progress, controller.signal);
        show(`${at("へ ")}${file.name} をアップロードしました`);
      } catch (e) {
        if (controller.signal.aborted) {
          show(`${file.name} のアップロードを中止しました`);
          continue;
        }
        if (e instanceof Error && e.message.includes("既に存在") && confirm(`${at("の")}${file.name} は既に存在します。上書きしますか？`)) {
          try {
            await apiUpload(machine, path, file, true, progress, controller.signal);
            show(`${at("の")}${file.name} を上書きしました`);
          } catch (e2) {
            show(e2 instanceof Error ? e2.message : "アップロード失敗", "error");
          }
        } else {
          show(e instanceof Error ? e.message : "アップロード失敗", "error");
        }
      }
    }
    uploadAbort.current = null;
    setUploading(null);
    refresh();
  };

  /** アーカイブを上げて中身を確認し、配置先を決める画面へ渡す。 */
  const importProject = async (selected: FileList | null) => {
    const file = selected?.[0];
    if (!file) return;
    if (!ARCHIVE_EXT.test(file.name)) {
      show("zip / tar.gz / tgz を選択してください", "error");
      return;
    }
    const controller = new AbortController();
    uploadAbort.current = controller;
    let archive: string | null = null;
    try {
      setUploading({ name: file.name, received: 0, total: file.size });
      archive = await apiUpload(
        machine, path, file, true,
        (received) => setUploading({ name: file.name, received, total: file.size }),
        controller.signal, stagingName(file),
      );
      const inspection = await api<ArchiveInspection>("/files/archive/inspect", {
        method: "POST", json: { archive },
      });
      setImporting({ archive, sourceName: file.name, inspection });
    } catch (e) {
      if (archive) await discardStaged(machine, archive);
      show(
        controller.signal.aborted
          ? `${file.name} のアップロードを中止しました`
          : e instanceof Error ? e.message : "取り込みに失敗しました",
        controller.signal.aborted ? "info" : "error",
      );
    } finally {
      uploadAbort.current = null;
      setUploading(null);
      refresh();
    }
  };

  const openEntry = (e: Entry) => {
    if (e.is_dir) return setPath(e.path);
    if (isPreviewable(e.name)) return setPreviewing(e);
    if (TEXT_EXT.test(e.name)) return setEditing(e.path);
    setDetail(e);
  };

  const crumbs = useMemo(() => {
    if (!path) return [];
    if (!activePreset) return [{ label: path, path }];
    const rest = path.slice(activePreset.path.length).split("/").filter(Boolean);
    const list = [{ label: activePreset.label, path: activePreset.path }];
    let acc = activePreset.path;
    for (const part of rest) {
      acc = `${acc}/${part}`.replace("//", "/");
      list.push({ label: part, path: acc });
    }
    return list;
  }, [path, activePreset]);

  const copy = useMachineCopy(machine.id);       // hook は、下の早い return より前に（置き場が 0 件の機械でも、呼ぶ数を変えない）

  if (presets && presets.length === 0) {
    return (
      <div className="grid h-full place-items-center p-8 text-center text-sm text-zinc-400">
        <div>
          {(others.length > 0 || !here) && <PlaceSelect presets={presets} path="" setPath={setPath} className="" wide={`mb-4 ${WIDE_PLACE}`} />}
          <p>{at("の")}ファイルアクセスが設定されていません。</p>
          <p className="mt-1">config.yaml の files.allowed_roots に許可ディレクトリを追加してください。</p>
        </div>
      </div>
    );
  }

  // 行のメニュー（狭い幅の一覧と PC の机が共に使う）
  const entryItems = (e: Entry) => [
                    ...(!e.is_dir
                      ? [{ label: "Download", onSelect: () => window.open(url(`/files/download?path=${encodeURIComponent(e.path)}`), "_blank") }]
                      : []),
                    ...(!e.is_dir && isPreviewable(e.name)
                      ? [{ label: "Preview", onSelect: () => setPreviewing(e) }]
                      : []),
                    ...(!e.is_dir && TEXT_EXT.test(e.name) && can("files.edit")
                      ? [{ label: "Edit", onSelect: () => setEditing(e.path) }]
                      : []),
                    ...(can("files.edit")
                      ? [
                          { label: "Compress", onSelect: () => setArchiveDialog({ kind: "create", entry: e }) },
                          ...(ARCHIVE_EXT.test(e.name) && !e.is_dir
                            ? [{ label: "Extract", onSelect: () => setArchiveDialog({ kind: "extract" as const, entry: e }) }]
                            : []),
                          { label: "Rename", onSelect: () => setDialog({ kind: "rename", entry: e }) },
                          { label: "Copy", onSelect: () => setDialog({ kind: "copy", entry: e }) },
                          { label: "Move", onSelect: () => setDialog({ kind: "move", entry: e }) },
                        ]
                      : []),
                    ...copy.items(e),
                    { label: "Info", onSelect: () => setDetail(e) },
                    ...(can("files.delete")
                      ? [{ label: "Move to Trash", onSelect: async () => {
                          try {
                            await api(`/files?path=${encodeURIComponent(e.path)}`, { method: "DELETE" });
                            show(`${at("の")}ごみ箱に移動しました`);
                            refresh();
                          } catch (err) {
                            show(err instanceof Error ? err.message : "移動に失敗しました", "error");
                          }
                        } }]
                      : []),
                  ];
  const pageMenu = (
        <DropdownMenu
          ariaLabel="File menu"
          trigger={<IconDots />}
          items={[
            { label: showHidden ? "隠しファイルを隠す" : "隠しファイルを表示", onSelect: () => setShowHidden(!showHidden) },
            ...(can("files.edit")
              ? [
                  { label: "New Folder", onSelect: () => setDialog({ kind: "mkdir" }) },
                  { label: "URL から保存", onSelect: () => setUrlSaveOpen(true) },
                  { label: "プロジェクトを展開して配置", onSelect: () => projectInputRef.current?.click() },
                ]
              : []),
            ...(here ? [{ label: "受け取った物", onSelect: () => setInbox("1") }] : []),
            { label: "Trash", onSelect: () => setTrashOpen(true) },
            { label: "Refresh", onSelect: refresh },
          ]}
        />
  );
  const uploadBar = uploading && (
        <div className="mb-3 rounded-xl border border-zinc-200 bg-white p-3 text-xs dark:border-zinc-800 dark:bg-zinc-900">
          <div className="flex items-center gap-3">
            <span className="min-w-0 flex-1 truncate">{uploading.name}</span>
            <span className="num text-zinc-400">{Math.round((uploading.received / Math.max(1, uploading.total)) * 100)}%</span>
            <button onClick={() => uploadAbort.current?.abort()} className="rounded-lg px-2 py-1 text-red-600 hover:bg-red-50 dark:hover:bg-red-950/30">中止</button>
          </div>
          <div className="mt-2 h-1.5 overflow-hidden rounded-full bg-zinc-100 dark:bg-zinc-800">
            <div className="h-full bg-accent-500 transition-[width]" style={{ width: `${(uploading.received / Math.max(1, uploading.total)) * 100}%` }} />
          </div>
        </div>
      );
  /** 一覧の上に出す、届いている物（ほかの機械の成果物と、URL から保存中の物）。 */
  const arrivals = (<>
      {here && <InboxBar onOpen={() => setInbox("1")} />}
      {can("files.edit") && ready && <UrlSaveList onSaved={() => qc.invalidateQueries({ queryKey: ["files"] })} />}
      <MachineCopies onDone={() => qc.invalidateQueries({ queryKey: ["files"] })} />
  </>);
  const dialogs = (<>
      {copy.sheet}
      {inbox && here && (
        <Suspense fallback={null}>
          <InboxSheet settings={inbox === "settings"} onTab={(settings) => setInbox(settings ? "settings" : "1")} onClose={() => setInbox(null)}
            onFilesChanged={() => qc.invalidateQueries({ queryKey: ["files"] })} />
        </Suspense>
      )}
      {can("files.edit") && (
        <>
          <input
            ref={fileInputRef}
            type="file"
            multiple
            className="hidden"
            onChange={(e) => {
              upload(e.target.files);
              e.target.value = "";
            }}
          />
          <input
            ref={projectInputRef}
            type="file"
            accept=".zip,.gz,.tgz,application/zip,application/gzip"
            className="hidden"
            onChange={(e) => {
              importProject(e.target.files);
              e.target.value = "";
            }}
          />
        </>
      )}

      {/* ダイアログ群 */}
      {urlSaveOpen && <UrlSaveDialog directory={path} onClose={() => setUrlSaveOpen(false)} />}
      {dialog && (
        <PathDialog
          dialog={dialog}
          currentPath={path}
          onClose={() => setDialog(null)}
          onDone={() => {
            setDialog(null);
            refresh();
          }}
        />
      )}
      {archiveDialog && (
        <ArchiveDialog
          dialog={archiveDialog}
          currentPath={path}
          onClose={() => setArchiveDialog(null)}
          onDone={() => {
            setArchiveDialog(null);
            refresh();
          }}
        />
      )}
      {importing && (
        <ImportProjectDialog
          archive={importing.archive}
          sourceName={importing.sourceName}
          inspection={importing.inspection}
          currentPath={path}
          onClose={async () => {
            const staged = importing.archive;
            setImporting(null);
            await discardStaged(machine, staged);
            refresh();
          }}
          onDone={(placed) => {
            setImporting(null);
            refresh();
            setPath(placed);
          }}
        />
      )}
      {trashOpen && (
        <BottomSheet title="ごみ箱" onClose={() => setTrashOpen(false)} headerActions={<MachineTag />}>
          <div className="mb-3 flex items-center justify-between gap-3 text-xs text-zinc-500">
            <span>保持期間または容量上限を超えると古い項目から削除されます</span>
            {trash.length > 0 && can("files.delete") && (
              <button className="shrink-0 rounded-lg px-2 py-1 text-red-600 hover:bg-red-50 dark:hover:bg-red-950/30"
                onClick={async () => {
                  if (!confirm(`${at("の")}ごみ箱を空にしますか？この操作は取り消せません。`)) return;
                  await api("/files/trash", { method: "DELETE" });
                  await refreshTrash();
                  show("ごみ箱を空にしました");
                }}>空にする</button>
            )}
          </div>
          {trash.length === 0 ? <p className="py-8 text-center text-sm text-zinc-400">ごみ箱は空です</p> : (
            <ul className="divide-y divide-zinc-100 dark:divide-zinc-800">
              {trash.map((item) => (
                <li key={item.id} className="flex items-center gap-3 py-3">
                  <IconTrash className="shrink-0 text-zinc-400" />
                  <div className="min-w-0 flex-1">
                    <p className="truncate text-sm">{item.name}</p>
                    <p className="truncate text-xs text-zinc-400">{item.original_path} · {new Date(item.deleted_at * 1000).toLocaleString("ja-JP")}</p>
                  </div>
                  {can("files.delete") && <DropdownMenu ariaLabel={`${item.name} trash actions`} trigger={<IconDots />} items={[
                    { label: "Restore", onSelect: async () => { try { await api(`/files/trash/${item.id}/restore`, { method: "POST" }); await refreshTrash(); refresh(); show("復元しました"); } catch (e) { show(e instanceof Error ? e.message : "復元失敗", "error"); } } },
                    { label: "Delete Permanently", danger: true, onSelect: async () => { if (!confirm(`${at("から")}完全に削除しますか？`)) return; await api(`/files/trash/${item.id}`, { method: "DELETE" }); await refreshTrash(); show("完全に削除しました"); } },
                  ]} />}
                </li>
              ))}
            </ul>
          )}
        </BottomSheet>
      )}
      {detail && (
        <BottomSheet title={detail.name} onClose={() => setDetail(null)}>
          <dl className="space-y-2 text-sm">
            {!here && <InfoRow k="機械" v={machineName} />}
            <InfoRow k="パス" v={detail.path} />
            <InfoRow k="種類" v={detail.is_dir ? "フォルダ" : "ファイル"} />
            {!detail.is_dir && <InfoRow k="サイズ" v={formatBytes(detail.size)} />}
            <InfoRow k="更新" v={new Date(detail.mtime * 1000).toLocaleString("ja-JP")} />
          </dl>
        </BottomSheet>
      )}
      {previewing && (
        <BottomSheet
          title={previewing.name}
          onClose={() => setPreviewing(null)}
          wide
          stable
          sideOnDesktop
          headerActions={<>
            <MachineTag />
            <a
              href={url(`/files/download?path=${encodeURIComponent(previewing.path)}`)}
              aria-label={`${previewing.name} をダウンロード`}
              className="rounded-lg px-3 py-2 text-xs font-medium text-accent-600 hover:bg-accent-50 dark:hover:bg-accent-950/30"
            >
              Download
            </a>
          </>}
        >
          <FilePreview entry={previewing} />
        </BottomSheet>
      )}
      {editing && (
        <Suspense
          fallback={
            <div className="fixed inset-0 z-50 grid place-items-center bg-black/40 text-sm text-white">
              エディターを読み込み中...
            </div>
          }
        >
          <TextEditor path={editing} onClose={() => setEditing(null)} readOnly={!can("files.edit")} />
        </Suspense>
      )}
  </>);
  const dropHandlers = {
    onDragOver: (e: React.DragEvent) => e.preventDefault(),
    onDrop: (e: React.DragEvent) => { e.preventDefault(); if (can("files.edit")) upload(e.dataTransfer.files); },
  };

  // PC（幅 1360px〜）は一覧＋下見（features/files/FilesDesk）。選んだファイルは URL（?sel=）に持つ。それより狭い幅は前の並びのまま。
  if (pc) {
    return (
      <div className="flex h-full min-h-0 flex-col" data-testid="files-page" data-layout="split" {...dropHandlers}>
        <PageHeader title="Files" />
        <Suspense fallback={null}>
          <FilesDesk away={ready ? null : <MachineNotice seen={`files:${path}`} />} path={path} presets={presets ?? []} activePreset={activePreset} crumbs={crumbs} entries={entries} loading={isLoading} error={error instanceof Error ? error.message : error ? "読み込みに失敗しました" : null}
            selected={entries.find((e) => e.name === params.get("sel")) ?? null}
            onSelect={(e) => setParams((prev) => { const next = new URLSearchParams(prev); next.set("path", path); if (e) next.set("sel", e.name); else next.delete("sel"); return next; }, { replace: true })}
            setPath={setPath} entryItems={entryItems} pageMenu={pageMenu} uploadBar={uploadBar} canEdit={can("files.edit")}
            onUpload={() => fileInputRef.current?.click()} onNewFolder={() => setDialog({ kind: "mkdir" })} onUrlSave={() => setUrlSaveOpen(true)}
            onEdit={(e) => setEditing(e.path)} onFullPreview={setPreviewing}
            arrivals={arrivals} />
        </Suspense>
        {dialogs}
      </div>
    );
  }

  return (
    <div
      className="mx-auto flex h-full max-w-5xl flex-col p-4 md:p-6"
      onDragOver={(e) => e.preventDefault()}
      onDrop={(e) => {
        e.preventDefault();
        if (can("files.edit")) upload(e.dataTransfer.files);
      }}
    >
      <PageHeader title="Files" />
      {(others.length > 0 || !here) && <PlaceSelect presets={presets ?? []} activePreset={activePreset} path={path} setPath={setPath} className="" wide={`mb-2 shrink-0 ${WIDE_PLACE}`} />}
      {/* パンくず + 操作 */}
      <div className="mb-3 flex items-center gap-2">
        <nav aria-label="パス" className="min-w-0 flex-1 overflow-x-auto whitespace-nowrap text-sm">
          {others.length === 0 && here && <PlaceSelect presets={presets ?? []} activePreset={activePreset} path={path} setPath={setPath}
            className="mr-2 rounded-lg border border-zinc-300 bg-white px-2 py-1 text-xs dark:border-zinc-700 dark:bg-zinc-900" />}
          {crumbs.map((c, i) => (
            <span key={c.path}>
              {i > 0 && <span className="mx-1 text-zinc-300 dark:text-zinc-700">/</span>}
              <button
                onClick={() => setPath(c.path)}
                className={`rounded px-1 py-0.5 hover:bg-zinc-100 dark:hover:bg-zinc-800 ${
                  i === crumbs.length - 1 ? "font-semibold" : "text-zinc-500"
                }`}
              >
                {c.label}
              </button>
            </span>
          ))}
        </nav>
        {can("files.edit") && ready && (
          <button
            onClick={() => fileInputRef.current?.click()}
            aria-label="ファイルをアップロード"
            title="ファイルをアップロード"
            className="grid h-9 w-9 shrink-0 place-items-center rounded-xl bg-accent-600 text-white shadow-sm hover:bg-accent-700"
          >
            <IconUpload />
          </button>
        )}
        {ready && pageMenu}
      </div>

      {uploadBar}

      {arrivals}

      {/* 一覧 */}
      {!ready ? <div className="min-h-0 flex-1 overflow-y-auto"><MachineNotice seen={`files:${path}`} /></div> : (
      <div className="min-h-0 flex-1 overflow-y-auto rounded-2xl border border-zinc-200 dark:border-zinc-800">
        {isLoading ? (
          <div className="space-y-2 p-4">
            {[0, 1, 2, 3].map((i) => <Skeleton key={i} className="h-10" />)}
          </div>
        ) : error ? (
          <p className="p-6 text-center text-sm text-red-500">
            {error instanceof Error ? error.message : "読み込みに失敗しました"}
          </p>
        ) : entries.length === 0 ? (
          <p className="p-8 text-center text-sm text-zinc-400">空のフォルダです</p>
        ) : (
          <ul className="divide-y divide-zinc-100 dark:divide-zinc-800">
            {entries.map((e) => (
              <li
                key={e.path}
                className="flex cursor-pointer items-center gap-3 bg-white px-3 py-2.5 hover:bg-zinc-50 dark:bg-zinc-900 dark:hover:bg-zinc-800/60"
                onClick={() => openEntry(e)}
              >
                <span className="text-lg" aria-hidden>
                  {e.is_dir ? "📁" : <IconFile className="text-zinc-400" />}
                </span>
                <div className="min-w-0 flex-1">
                  <p className="truncate text-sm">{e.name}{e.is_symlink && " ↗"}</p>
                  <p className="num text-xs text-zinc-400">
                    {e.is_dir ? "フォルダ" : formatBytes(e.size)} ·{" "}
                    {new Date(e.mtime * 1000).toLocaleString("ja-JP", { month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit" })}
                  </p>
                </div>
                {!e.is_dir && <ContextActionsMenu contextType="file" resourceId={e.path} />}
                <DropdownMenu
                  ariaLabel={`${e.name} のメニュー`}
                  trigger={<IconDots />}
                  items={entryItems(e)}
                />
              </li>
            ))}
          </ul>
        )}
      </div>
      )}

      {dialogs}
    </div>
  );
}

const WIDE_PLACE = "min-h-11 w-full rounded-xl border border-zinc-300 bg-white px-3 text-sm dark:border-zinc-700 dark:bg-zinc-900";

function archiveBaseName(name: string) {
  return name.replace(/\.(?:tar\.gz|tgz|zip)$/i, "") || "archive";
}

function ArchiveDialog({
  dialog,
  currentPath,
  onClose,
  onDone,
}: {
  dialog: { kind: "create" | "extract"; entry: Entry };
  currentPath: string;
  onClose: () => void;
  onDone: () => void;
}) {
  const show = useToasts((state) => state.show);
  const { api } = useMachine();
  const [format, setFormat] = useState<"zip" | "tar.gz">("zip");
  const [destination, setDestination] = useState(
    dialog.kind === "create"
      ? `${currentPath}/${dialog.entry.name}.zip`
      : `${currentPath}/${archiveBaseName(dialog.entry.name)}`,
  );
  const [busy, setBusy] = useState(false);

  const changeFormat = (next: "zip" | "tar.gz") => {
    setFormat(next);
    setDestination((value) => value.replace(/\.(?:tar\.gz|tgz|zip)$/i, "") + `.${next}`);
  };
  const run = async () => {
    setBusy(true);
    try {
      if (dialog.kind === "create") {
        await api("/files/archive", {
          method: "POST",
          json: { source: dialog.entry.path, destination, format },
        });
        show("圧縮しました");
      } else {
        await api("/files/extract", {
          method: "POST",
          json: { archive: dialog.entry.path, destination },
        });
        show("展開しました");
      }
      onDone();
    } catch (error) {
      show(error instanceof Error ? error.message : "アーカイブ操作に失敗しました", "error");
      setBusy(false);
    }
  };

  return (
    <BottomSheet title={dialog.kind === "create" ? "圧縮" : "展開"} onClose={onClose}>
      <p className="mb-3 break-all text-xs text-zinc-500">対象: {dialog.entry.path}</p>
      {dialog.kind === "create" && (
        <label className="mb-3 block text-sm">
          <span className="mb-1 block text-xs text-zinc-500">形式</span>
          <select aria-label="アーカイブ形式" value={format} onChange={(event) => changeFormat(event.target.value as "zip" | "tar.gz")} className="min-h-11 w-full rounded-xl border border-zinc-300 bg-white px-3 dark:border-zinc-700 dark:bg-zinc-900">
            <option value="zip">ZIP</option>
            <option value="tar.gz">tar.gz</option>
          </select>
        </label>
      )}
      <label className="block text-sm">
        <span className="mb-1 block text-xs text-zinc-500">{dialog.kind === "create" ? "保存先" : "展開先（新規フォルダ）"}</span>
        <input aria-label={dialog.kind === "create" ? "アーカイブ保存先" : "アーカイブ展開先"} value={destination} onChange={(event) => setDestination(event.target.value)} className="min-h-11 w-full rounded-xl border border-zinc-300 bg-white px-3 font-mono text-sm dark:border-zinc-700 dark:bg-zinc-900" />
      </label>
      <p className="mt-2 text-xs text-zinc-500">既存項目は上書きしません。リンク・特殊ファイル・危険な展開パスは拒否します。</p>
      <div className="mt-4 flex justify-end gap-2">
        <button onClick={onClose} className="min-h-11 rounded-xl px-4 text-sm hover:bg-zinc-100 dark:hover:bg-zinc-800">キャンセル</button>
        <button onClick={run} disabled={busy || !destination.trim()} className="min-h-11 rounded-xl bg-accent-600 px-4 text-sm font-medium text-white disabled:opacity-40">
          {busy ? "処理中..." : dialog.kind === "create" ? "圧縮する" : "展開する"}
        </button>
      </div>
    </BottomSheet>
  );
}

/** 取り込み用に置いたアーカイブを消す。失敗しても本処理は止めない。 */
async function discardStaged(machine: Machine, archive: string) {
  await machine.api(`/files?path=${encodeURIComponent(archive)}&permanent=true`, { method: "DELETE" })
    .catch(() => undefined);
}

function ImportProjectDialog({
  archive,
  sourceName,
  inspection,
  currentPath,
  onClose,
  onDone,
}: {
  archive: string;
  sourceName: string;
  inspection: ArchiveInspection;
  currentPath: string;
  onClose: () => void;
  onDone: (placedPath: string) => void;
}) {
  const show = useToasts((state) => state.show);
  const machine = useMachine();
  const { api } = machine;
  const root = inspection.single_root;
  const [folder, setFolder] = useState(root ?? archiveBaseName(sourceName));
  const [stripRoot, setStripRoot] = useState(root !== null);
  const [keepArchive, setKeepArchive] = useState(false);
  const [busy, setBusy] = useState(false);

  const destination = `${currentPath}/${folder.trim()}`;
  const invalidName = folder.trim() === "" || /[/\\]/.test(folder.trim()) || [".", ".."].includes(folder.trim());

  const run = async () => {
    setBusy(true);
    try {
      await api("/files/extract", {
        method: "POST",
        json: { archive, destination, strip_root: stripRoot },
      });
      if (keepArchive) {
        try {
          await api("/files/rename", { method: "PATCH", json: { path: archive, new_name: sourceName } });
        } catch {
          show(`展開しました。アーカイブは ${archive.split("/").pop()} のまま残しました`, "info");
          onDone(destination);
          return;
        }
      } else {
        await discardStaged(machine, archive);
      }
      show(`${folder.trim()} に配置しました（${inspection.entries.toLocaleString()} 項目）`);
      onDone(destination);
    } catch (error) {
      show(error instanceof Error ? error.message : "展開に失敗しました", "error");
      setBusy(false);
    }
  };

  return (
    <BottomSheet title="プロジェクトを展開して配置" onClose={onClose}>
      <dl className="mb-3 space-y-2 text-sm">
        <InfoRow k="ファイル" v={sourceName} />
        <InfoRow k="形式" v={inspection.format} />
        <InfoRow k="項目数" v={`${inspection.entries.toLocaleString()} 件 / ${formatBytes(inspection.bytes)}`} />
        <InfoRow k="直下" v={inspection.top_level.slice(0, 5).join(", ") + (inspection.top_level.length > 5 ? " …" : "")} />
      </dl>
      <label className="block text-sm">
        <span className="mb-1 block text-xs text-zinc-500">配置先フォルダ名</span>
        <input
          aria-label="配置先フォルダ名"
          value={folder}
          onChange={(event) => setFolder(event.target.value)}
          className="min-h-11 w-full rounded-xl border border-zinc-300 bg-white px-3 font-mono text-sm dark:border-zinc-700 dark:bg-zinc-900"
        />
      </label>
      <p className="mt-1 break-all text-xs text-zinc-500">{destination}</p>
      {root && (
        <label className="mt-3 flex items-start gap-2 text-sm">
          <input type="checkbox" checked={stripRoot} onChange={(event) => setStripRoot(event.target.checked)} className="mt-1" />
          <span>
            アーカイブ直下の「{root}」フォルダを取り除く
            <span className="block text-xs text-zinc-500">{folder.trim() || "フォルダ"}/{root}/… の二重階層を避けます</span>
          </span>
        </label>
      )}
      <label className="mt-2 flex items-start gap-2 text-sm">
        <input type="checkbox" checked={keepArchive} onChange={(event) => setKeepArchive(event.target.checked)} className="mt-1" />
        <span>
          アーカイブも残す
          <span className="block text-xs text-zinc-500">残さない場合、展開後に削除します</span>
        </span>
      </label>
      <p className="mt-3 text-xs text-zinc-500">既存フォルダへは配置しません。リンク・特殊ファイル・危険な展開パスは拒否します。</p>
      <div className="mt-4 flex justify-end gap-2">
        <button onClick={onClose} disabled={busy} className="min-h-11 rounded-xl px-4 text-sm hover:bg-zinc-100 disabled:opacity-40 dark:hover:bg-zinc-800">キャンセル</button>
        <button onClick={run} disabled={busy || invalidName} className="min-h-11 rounded-xl bg-accent-600 px-4 text-sm font-medium text-white disabled:opacity-40">
          {busy ? "展開中..." : "配置する"}
        </button>
      </div>
    </BottomSheet>
  );
}

async function apiUpload(
  machine: Machine, directory: string, file: File, overwrite = false,
  onProgress: (received: number) => void, signal: AbortSignal,
  filename = file.name,
): Promise<string> {
  const { api } = machine;
  const resumeKey = machine.key(`cd-upload:${directory}:${filename}:${file.size}:${file.lastModified}`);
  let uploadId = localStorage.getItem(resumeKey);
  let received = 0;
  if (uploadId) {
    try {
      const status = await api<{ received: number; size: number }>(`/files/uploads/${uploadId}`);
      if (status.size === file.size) received = status.received;
      else uploadId = null;
    } catch { uploadId = null; }
  }
  if (!uploadId) {
    const created = await api<{ id: string }>("/files/uploads", {
      method: "POST", json: { directory, filename, size: file.size, overwrite }, signal,
    });
    uploadId = created.id;
    localStorage.setItem(resumeKey, uploadId);
  }
  try {
    onProgress(received);
    const chunkSize = 4 * 1024 * 1024;
    while (received < file.size) {
      const chunk = file.slice(received, Math.min(file.size, received + chunkSize));
      const result = await api<{ received: number }>(`/files/uploads/${uploadId}/chunk?offset=${received}`, {
        method: "PUT", body: chunk, headers: { "Content-Type": "application/octet-stream" }, signal,
      });
      received = result.received;
      onProgress(received);
    }
    const done = await api<{ path: string }>(`/files/uploads/${uploadId}/complete`, { method: "POST", signal });
    localStorage.removeItem(resumeKey);
    return done.path;
  } catch (e) {
    if (signal.aborted && uploadId) {
      await api(`/files/uploads/${uploadId}`, { method: "DELETE" }).catch(() => undefined);
      localStorage.removeItem(resumeKey);
    }
    throw e;
  }
}

function InfoRow({ k, v }: { k: string; v: string }) {
  return (
    <div className="flex gap-4">
      <dt className="w-16 shrink-0 text-zinc-400">{k}</dt>
      <dd className="num min-w-0 break-all">{v}</dd>
    </div>
  );
}

function PathDialog({
  dialog,
  currentPath,
  onClose,
  onDone,
}: {
  dialog: { kind: "mkdir" } | { kind: "rename"; entry: Entry } | { kind: "copy" | "move"; entry: Entry };
  currentPath: string;
  onClose: () => void;
  onDone: () => void;
}) {
  const show = useToasts((s) => s.show);
  const { api } = useMachine();
  const [value, setValue] = useState(
    dialog.kind === "mkdir" ? "" : dialog.kind === "rename" ? dialog.entry.name : currentPath,
  );
  const [busy, setBusy] = useState(false);
  const titles = { mkdir: "新しいフォルダ", rename: "名前を変更", copy: "コピー先フォルダ", move: "移動先フォルダ" };

  const run = async () => {
    setBusy(true);
    try {
      if (dialog.kind === "mkdir") {
        await api("/files/directory", { method: "POST", json: { path: `${currentPath}/${value}` } });
      } else if (dialog.kind === "rename") {
        await api("/files/rename", { method: "PATCH", json: { path: dialog.entry.path, new_name: value } });
      } else {
        await api(`/files/${dialog.kind}`, {
          method: "POST",
          json: { source: dialog.entry.path, destination_dir: value },
        });
      }
      show("完了しました");
      onDone();
    } catch (e) {
      show(e instanceof Error ? e.message : "操作に失敗しました", "error");
      setBusy(false);
    }
  };

  return (
    <BottomSheet title={titles[dialog.kind]} onClose={onClose}>
      <input
        value={value}
        onChange={(e) => setValue(e.target.value)}
        onKeyDown={(e) => e.key === "Enter" && value.trim() && run()}
        autoFocus
        className="w-full rounded-xl border border-zinc-300 bg-white px-3.5 py-2.5 font-mono text-sm outline-none focus:border-accent-500 dark:border-zinc-700 dark:bg-zinc-900"
        placeholder={dialog.kind === "mkdir" ? "フォルダ名" : dialog.kind === "rename" ? "新しい名前" : "/path/to/dir"}
      />
      <div className="mt-4 flex justify-end gap-2">
        <button onClick={onClose} className="rounded-xl px-4 py-2 text-sm font-medium hover:bg-zinc-100 dark:hover:bg-zinc-800">
          キャンセル
        </button>
        <button
          onClick={run}
          disabled={busy || !value.trim()}
          className="rounded-xl bg-accent-600 px-4 py-2 text-sm font-medium text-white hover:bg-accent-700 disabled:opacity-40"
        >
          実行
        </button>
      </div>
    </BottomSheet>
  );
}
