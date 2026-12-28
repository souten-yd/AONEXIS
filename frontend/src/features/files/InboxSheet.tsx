/** 受け取り箱の中身（見る・残す・Project Lab へ移す・消す）と、置き場の設定。 */
import { useState } from "react";
import { useNavigate } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../../api/client";
import { projectLabApi } from "../../api/projectLab";
import { BottomSheet, ConfirmDialog, DropdownMenu, SegmentedTabs, Skeleton } from "../../components/ui";
import { IconDots, IconFile, IconImages, IconPlay } from "../../components/icons";
import { formatBytes } from "../../lib/format";
import { useAuth, useToasts } from "../../stores";
import { ChoiceButtons, SettingRow, SettingRows, settingsInputClass, settingsSelectClass } from "../settings/primitives";
import { InboxNotice, inboxKey, useInbox, type InboxItem } from "./Inbox";

interface InboxSettings {
  place: "auto" | "temp" | "project"; project_id: string; external: string; keep_days: number; max_gb: number;
  drives: { path: string; name: string; free: number | null }[]; drive_note: string; notice: string;
}

const content = (item: InboxItem) => `/api/v1/addon-inbox/${item.id}/content`;
const message = (error: unknown) => (error instanceof Error ? error.message : "できませんでした");

function ProjectSelect({ value, onChange }: { value: string; onChange: (id: string) => void }) {
  const { data = [], isLoading } = useQuery({ queryKey: ["project-lab"], queryFn: projectLabApi.list, retry: false });
  return (
    <select aria-label="プロジェクト" value={value} onChange={(event) => onChange(event.target.value)} className={`${settingsSelectClass} w-full`}>
      <option value="">{isLoading ? "読み込んでいます" : data.length ? "プロジェクトを選ぶ" : "プロジェクトがありません"}</option>
      {data.map((project) => <option key={project.id} value={project.id}>{project.name}</option>)}
    </select>
  );
}

function Media({ item }: { item: InboxItem }) {
  if (item.content_type.startsWith("audio/")) return <audio aria-label={item.name} src={content(item)} controls preload="metadata" className="w-full" />;
  if (item.content_type.startsWith("video/")) return <video aria-label={item.name} src={content(item)} controls playsInline preload="metadata" className="mx-auto max-h-[50dvh] max-w-full rounded-lg bg-black" />;
  return <img src={content(item)} alt={item.name} className="mx-auto max-h-[50dvh] max-w-full rounded-lg object-contain" />;
}

function Row({ item, keepDays, onMove, onRemove }: { item: InboxItem; keepDays: number; onMove: () => void; onRemove: () => void }) {
  const can = useAuth((state) => state.can);
  const show = useToasts((state) => state.show);
  const qc = useQueryClient();
  const navigate = useNavigate();
  const [open, setOpen] = useState(false);
  const keep = useMutation({
    mutationFn: () => api(`/addon-inbox/${item.id}/keep`, { method: "PUT", json: { keep: !item.keep } }),
    onSuccess: () => show(item.keep ? "残す印を外しました" : "残す印を付けました"),
    onError: (error) => show(message(error), "error"),
    onSettled: () => qc.invalidateQueries({ queryKey: inboxKey }),
  });
  const temp = item.where !== "project";
  const days = Math.max(0, Math.ceil(keepDays - (Date.now() / 1000 - item.created_at) / 86400));
  const seen = item.viewable && item.available;
  const Icon = item.content_type.startsWith("image/") ? IconImages : item.viewable ? IconPlay : IconFile;
  const head = <>
    <span className="grid h-10 w-10 shrink-0 place-items-center overflow-hidden rounded-lg bg-zinc-100 text-zinc-500 dark:bg-zinc-800 dark:text-zinc-400"><Icon /></span>
    <span className="min-w-0 flex-1">
      <span className="block truncate text-sm">{item.name}</span>
      <span className="num block text-xs text-zinc-500 dark:text-zinc-400">
        {formatBytes(item.size)} · {item.addon_name || item.addon_id} · {new Date(item.created_at * 1000).toLocaleString("ja-JP", { month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit" })}
      </span>
      <span className="block text-xs text-zinc-500 dark:text-zinc-400">
        {!item.available ? "外付けにあります（つなぐと開けます）" : item.where === "external" ? "外付け" : temp ? "内蔵" : `Project Lab: ${item.project_id}`}
        {item.local_only && " · 守る資料"}
        {temp && (item.keep ? " · 残す" : ` · あと ${days} 日で消えます`)}
      </span>
    </span>
  </>;
  return (
    <li className="py-2" data-testid="inbox-item">
      <div className="flex items-center gap-1">
        {seen
          ? <button type="button" aria-expanded={open} aria-label={`${item.name} を${open ? "閉じる" : "見る"}`} onClick={() => setOpen(!open)} className="flex min-h-11 min-w-0 flex-1 items-center gap-3 rounded-lg text-left">{head}</button>
          : <div className="flex min-h-11 min-w-0 flex-1 items-center gap-3">{head}</div>}
        <DropdownMenu ariaLabel={`${item.name} の操作`} trigger={<IconDots />} items={[
          ...(item.available ? [{ label: "ダウンロード", onSelect: () => { const link = document.createElement("a"); link.href = content(item); link.download = item.name; link.click(); } }] : []),
          ...(temp && can("files.edit") ? [{ label: item.keep ? "残す印を外す" : "残す（自動で消さない）", onSelect: () => keep.mutate() }] : []),
          ...(temp && item.available && can("files.edit") && can("project_lab.view") ? [{ label: "Project Lab へ移す", onSelect: onMove }] : []),
          ...(!temp && can("project_lab.view") ? [{ label: "Project Lab で開く", onSelect: () => navigate(`/project-lab?project=${encodeURIComponent(item.project_id)}`) }] : []),
          ...(can("files.delete") ? [{ label: temp ? "消す" : "一覧から外す", danger: temp, separated: true, onSelect: onRemove }] : []),
        ]} />
      </div>
      {open && seen && <div className="mt-2"><Media item={item} /></div>}
    </li>
  );
}

function Items({ onFilesChanged }: { onFilesChanged: () => void }) {
  const { data, isLoading, error } = useInbox();
  const show = useToasts((state) => state.show);
  const qc = useQueryClient();
  const [asked, setAsked] = useState<{ act: "move" | "remove"; item: InboxItem } | null>(null);
  const [project, setProject] = useState("");
  const act = useMutation({
    mutationFn: ({ act: kind, item }: NonNullable<typeof asked>) => kind === "move"
      ? api(`/addon-inbox/${item.id}/project`, { method: "POST", json: { project_id: project } })
      : api(`/addon-inbox/${item.id}`, { method: "DELETE" }),
    onSuccess: (_, { act: kind, item }) => {
      show(kind === "move" ? "Project Lab へ移しました" : item.where === "project" ? "一覧から外しました" : "消しました");
      setAsked(null);
      onFilesChanged();
    },
    onError: (failure) => show(message(failure), "error"),
    onSettled: () => qc.invalidateQueries({ queryKey: inboxKey }),
  });
  if (isLoading) return <Skeleton className="h-24" />;
  if (!data) return <p role="alert" className="py-8 text-center text-sm text-red-600 dark:text-red-400">{message(error)}</p>;
  const item = asked?.item;
  return (
    <>
      {data.notice && <InboxNotice text={data.notice} />}
      {data.items.length === 0
        ? <p className="py-8 text-center text-sm leading-relaxed text-zinc-500 dark:text-zinc-400">まだありません。推論 PC などの Add-on で作った物が、ここに届きます。</p>
        : <>
          <p className="num mt-2 text-xs leading-relaxed text-zinc-500 dark:text-zinc-400">
            一時フォルダ {formatBytes(data.temp_bytes)} / {data.max_gb} GB。{data.keep_days} 日か上限を過ぎると、古い物から消えます（残す印の物は消えません）。
          </p>
          <ul aria-label="受け取った物" className="divide-y divide-zinc-100 dark:divide-zinc-800">
            {data.items.map((row) => <Row key={row.id} item={row} keepDays={data.keep_days}
              onMove={() => { setProject(""); setAsked({ act: "move", item: row }); }} onRemove={() => setAsked({ act: "remove", item: row })} />)}
          </ul>
          {data.count > data.items.length && <p className="num py-2 text-xs text-zinc-500">新しい {data.items.length} 件を出しています（全部で {data.count} 件）</p>}
        </>}
      {asked && item && (asked.act === "move"
        ? <ConfirmDialog title="Project Lab へ移す" confirmLabel="移す" danger={false} busy={act.isPending} disabled={!project}
            message={`「${item.name}」を、選んだプロジェクトの assets フォルダへ移します。${item.local_only ? "守る資料から作った物です。プロジェクトの中は、開発の AI（外の AI を使う設定ならそれも）が読めます。" : ""}`}
            onConfirm={() => act.mutate(asked)} onClose={() => setAsked(null)}>
            <div className="mt-3"><ProjectSelect value={project} onChange={setProject} /></div>
          </ConfirmDialog>
        : <ConfirmDialog title={item.where === "project" ? "一覧から外す" : "消す"} confirmLabel={item.where === "project" ? "外す" : "消す"} danger={item.where !== "project"} busy={act.isPending}
            message={item.where === "project" ? `「${item.name}」を、受け取った物の一覧から外します。Project Lab の物は残ります。` : `「${item.name}」を消します。元に戻せません。`}
            onConfirm={() => act.mutate(asked)} onClose={() => setAsked(null)} />)}
    </>
  );
}

function NumberRow({ label, unit, value, max, onSave }: { label: string; unit: string; value: number; max: number; onSave: (value: number) => void }) {
  const [text, setText] = useState(String(value));
  const save = () => {
    const next = Math.min(max, Math.max(1, Math.round(Number(text)) || value));
    setText(String(next));
    if (next !== value) onSave(next);
  };
  return (
    <SettingRow label={label} htmlFor={`inbox-${unit}`}>
      <input id={`inbox-${unit}`} type="number" inputMode="numeric" min={1} max={max} value={text} onChange={(event) => setText(event.target.value)}
        onBlur={save} onKeyDown={(event) => event.key === "Enter" && save()} className={`${settingsInputClass} num !w-24`} />
      <span className="text-sm">{unit}</span>
    </SettingRow>
  );
}

function Settings() {
  const qc = useQueryClient();
  const show = useToasts((state) => state.show);
  const key = [...inboxKey, "settings"];
  const { data, error } = useQuery({ queryKey: key, queryFn: () => api<InboxSettings>("/addon-inbox/settings"), retry: false });
  const [choosing, setChoosing] = useState(false);        // Project Lab を選んだが、プロジェクトはまだ
  const save = useMutation({
    mutationFn: (json: Partial<InboxSettings>) => api<InboxSettings>("/addon-inbox/settings", { method: "PUT", json }),
    onSuccess: (saved) => { qc.setQueryData(key, saved); void qc.invalidateQueries({ queryKey: inboxKey, exact: true }); setChoosing(false); show("設定を保存しました"); },
    onError: (failure) => show(message(failure), "error"),
  });
  if (!data) return error ? <p role="alert" className="py-8 text-center text-sm text-red-600 dark:text-red-400">{message(error)}</p> : <Skeleton className="h-40" />;
  const place = choosing ? "project" : data.place;
  const known = data.drives.some((drive) => drive.path === data.external);
  return (
    <div className="space-y-3" data-testid="inbox-settings">
      {data.notice && <InboxNotice text={data.notice} />}
      <SettingRows>
        <SettingRow label="受け取った物の置き場" hint={place === "auto" ? "Project Lab から頼んだ物はそのプロジェクトへ、ほかは一時フォルダへ置きます。" : place === "temp" ? "全部、一時フォルダへ置きます。" : "全部、選んだプロジェクトの assets フォルダへ置きます。守る資料の物は一時フォルダに置きます。"}>
          <ChoiceButtons ariaLabel="受け取った物の置き場" value={place} options={[["auto", "頼んだ場所に合わせる"], ["temp", "一時フォルダ"], ["project", "Project Lab"]]}
            onChange={(next) => { if (next === "project") setChoosing(true); else save.mutate({ place: next }); }} />
          {place === "project" && <ProjectSelect value={data.project_id} onChange={(id) => id && save.mutate({ place: "project", project_id: id })} />}
        </SettingRow>
        <SettingRow label="一時フォルダの場所" htmlFor="inbox-drive" hint={<>外付けにすると、本体の SSD への書き込みが減ります。この機械で動かす試験やコマンドの作業場所も、ここに置きます。守る資料の物は、いつも内蔵です。{data.drive_note}</>}>
          <select id="inbox-drive" value={data.external} disabled={save.isPending} onChange={(event) => save.mutate({ external: event.target.value })} className={settingsSelectClass}>
            <option value="">内蔵</option>
            {data.drives.map((drive) => <option key={drive.path} value={drive.path}>外付け: {drive.name}{drive.free !== null && `（空き ${formatBytes(drive.free)}）`}</option>)}
            {data.external && !known && <option value={data.external}>外付け: {data.external.split("/").pop()}（見えません）</option>}
          </select>
        </SettingRow>
        <NumberRow key={`d${data.keep_days}`} label="一時フォルダに置く日数" unit="日" value={data.keep_days} max={365} onSave={(keep_days) => save.mutate({ keep_days })} />
        <NumberRow key={`g${data.max_gb}`} label="一時フォルダの大きさの上限" unit="GB" value={data.max_gb} max={2000} onSave={(max_gb) => save.mutate({ max_gb })} />
      </SettingRows>
    </div>
  );
}

export default function InboxSheet({ settings, onTab, onClose, onFilesChanged }: { settings: boolean; onTab: (settings: boolean) => void; onClose: () => void; onFilesChanged: () => void }) {
  const manage = useAuth((state) => state.can)("settings.manage");
  return (
    <BottomSheet title="受け取った物" onClose={onClose} wide stable>
      {manage && <SegmentedTabs className="mb-3" ariaLabel="受け取った物の表示" tabs={[["items", "一覧"], ["settings", "置き場の設定"]]}
        value={settings ? "settings" : "items"} onChange={(tab) => onTab(tab === "settings")} />}
      {manage && settings ? <Settings /> : <Items onFilesChanged={onFilesChanged} />}
    </BottomSheet>
  );
}
