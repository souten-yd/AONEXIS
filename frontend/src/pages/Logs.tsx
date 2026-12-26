import {
  Suspense,
  lazy,
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { useSearchParams } from "react-router-dom";
import { api, wsUrl } from "../api/client";
import { discardSocket, looksAlive, retryDelayMs, watchForReturn } from "../lib/liveConnection";
import { useApps } from "../api/hooks";
import { useAuth, useToasts } from "../stores";
import { BottomSheet, DropdownMenu } from "../components/ui";
import { IconDots, IconPause, IconPlay, IconSearch } from "../components/icons";
import { PageHeader } from "../components/PageHeader";
import { usePc } from "../features/lux/pc";

const LogsDesk = lazy(() => import("../features/logs/LogsDesk"));

const MAX_LINES = 20000;
const ROW_HEIGHT = 20;

export default function LogsPage() {
  const { data: apps } = useApps();
  const [params, setParams] = useSearchParams();
  const appId = params.get("app") ? Number(params.get("app")) : null;
  const source = params.get("source") ?? (params.get("stream") === "stderr" ? "stderr" : "stdout");
  const app = apps?.find((a) => a.id === appId) ?? null;
  const can = useAuth((s) => s.can);
  const show = useToasts((s) => s.show);

  const [lines, setLines] = useState<string[]>([]);
  const [paused, setPaused] = useState(false);
  const [query, setQuery] = useState("");
  const [wrap, setWrap] = useState(false);
  const [confirmDelete, setConfirmDelete] = useState(false);
  const [sources, setSources] = useState<Array<{ id: string; label: string; kind: "file" | "journal"; deletable: boolean }>>([]);
  const pausedRef = useRef(paused);
  pausedRef.current = paused;
  const pendingRef = useRef<string[]>([]);
  const partialRef = useRef("");

  useEffect(() => {
    if (appId == null) { setSources([]); return; }
    api<Array<{ id: string; label: string; kind: "file" | "journal"; deletable: boolean }>>(`/apps/${appId}/log-sources`)
      .then((items) => {
        setSources(items);
        if (!items.some((item) => item.id === source)) {
          setParams({ app: String(appId), source: "stdout" });
        }
      })
      .catch(() => setSources([]));
  }, [appId]); // eslint-disable-line react-hooks/exhaustive-deps

  // WebSocket 接続
  useEffect(() => {
    if (appId == null) return;
    setLines([]);
    partialRef.current = "";
    let closed = false;
    let ws: WebSocket | null = null;
    let retryTimer: ReturnType<typeof setTimeout>;
    let retry = 0;
    let lastMessageAt = Date.now();

    if (source === "journal") {
      const refresh = () => api<{ lines: string[] }>(`/apps/${appId}/logs?source=journal&lines=500`)
        .then((result) => { if (!closed && !pausedRef.current) setLines(result.lines.slice(-MAX_LINES)); })
        .catch(() => undefined);
      void refresh();
      const timer = setInterval(refresh, 2000);
      return () => { closed = true; clearInterval(timer); };
    }

    const connect = () => {
      if (closed) return;
      ws = new WebSocket(wsUrl(`/apps/${appId}/logs/stream?source=${encodeURIComponent(source)}`));
      ws.onopen = () => { retry = 0; lastMessageAt = Date.now(); };
      ws.onmessage = (ev) => {
        lastMessageAt = Date.now();
        const msg = JSON.parse(ev.data) as
          | { type: "initial"; lines: string[] }
          | { type: "append"; data: string };
        if (msg.type === "initial") {
          setLines(msg.lines);
          return;
        }
        const text = partialRef.current + msg.data;
        const parts = text.split("\n");
        partialRef.current = parts.pop() ?? "";
        if (parts.length === 0) return;
        if (pausedRef.current) {
          pendingRef.current.push(...parts);
        } else {
          setLines((old) => [...old, ...parts].slice(-MAX_LINES));
        }
      };
      ws.onclose = () => {
        if (!closed) retryTimer = setTimeout(connect, retryDelayMs(retry++));
      };
      ws.onerror = () => ws?.close();
    };

    // 携帯で別のアプリへ移って戻ると、経路は切れても socket は OPEN のまま
    // 残る。ここには復帰の手当てが無く、log が静かに止まったままだった。
    const revive = () => {
      if (closed) return;
      if (ws?.readyState === WebSocket.CONNECTING) return;
      if (ws?.readyState === WebSocket.OPEN && looksAlive(lastMessageAt)) return;
      discardSocket(ws);
      ws = null;
      clearTimeout(retryTimer);
      retry = 0;
      connect();
    };
    const stopWatching = watchForReturn(revive);
    connect();
    return () => {
      closed = true;
      clearTimeout(retryTimer);
      stopWatching();
      discardSocket(ws);
    };
  }, [appId, source]);

  const togglePause = () => {
    if (paused && pendingRef.current.length > 0) {
      const pending = pendingRef.current;
      pendingRef.current = [];
      setLines((old) => [...old, ...pending].slice(-MAX_LINES));
    }
    setPaused(!paused);
  };

  // PC（幅 1360px〜）: 左にアプリの一覧・右にログ。重さ（警告・エラー）で絞れる。それより狭い幅は前の並びのまま。
  const pc = usePc();
  const [level, setLevel] = useState<"all" | "warn" | "err">("all");
  const levels = useMemo(() => {
    let warn = 0; let err = 0;
    if (pc) for (const l of lines) { if (ERR_RE.test(l)) err++; else if (WARN_RE.test(l)) warn++; }
    return { warn, err };
  }, [lines, pc]);
  const filtered = useMemo(() => {
    const byLevel = !pc || level === "all" ? lines : lines.filter((l) => ERR_RE.test(l) || (level === "warn" && WARN_RE.test(l)));
    if (!query.trim()) return byLevel;
    try {
      const re = new RegExp(query, "i");
      return byLevel.filter((l) => re.test(l));
    } catch {
      const q = query.toLowerCase();
      return byLevel.filter((l) => l.toLowerCase().includes(q));
    }
  }, [lines, query, level, pc]);

  const download = () => {
    if (appId != null)
      window.open(`/api/v1/apps/${appId}/logs/download?source=${encodeURIComponent(source)}`, "_blank");
  };

  const copyAll = async () => {
    await navigator.clipboard.writeText(filtered.join("\n"));
    show("コピーしました", "info");
  };

  const deleteLogs = async () => {
    if (appId == null) return;
    try {
      await api(`/apps/${appId}/logs?source=${encodeURIComponent(source)}`, { method: "DELETE" });
      setLines([]);
      show("ログを削除しました");
    } catch (e) {
      show(e instanceof Error ? e.message : "削除に失敗しました", "error");
    }
    setConfirmDelete(false);
  };

  const sourceSelect = appId != null && (
          <select
            aria-label="ログソース"
            value={source}
            onChange={(event) => setParams({ app: String(appId), source: event.target.value })}
            className="max-w-[32vw] rounded-lg border border-zinc-300 bg-white px-2 py-1.5 text-sm dark:border-zinc-700 dark:bg-zinc-900"
          >
            {(sources.length ? sources : [{ id: "stdout", label: "stdout", kind: "file" as const, deletable: true }, { id: "stderr", label: "stderr", kind: "file" as const, deletable: true }]).map((item) => (
              <option key={item.id} value={item.id}>{item.label}</option>
            ))}
          </select>
        );
  const searchBox = (
        <div className="relative min-w-0 flex-1">
          <IconSearch className="pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2 text-sm text-zinc-400" />
          <input
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="検索（正規表現可）"
            aria-label="ログ検索"
            className="w-full rounded-lg border border-zinc-300 bg-white py-1.5 pl-8 pr-2 text-sm dark:border-zinc-700 dark:bg-zinc-900"
          />
        </div>
  );
  const pauseButton = (
        <button
          onClick={togglePause}
          aria-label={paused ? "追従を再開" : "一時停止"}
          className={`rounded-lg p-2 ${paused ? "bg-amber-100 text-amber-700 dark:bg-amber-900/50 dark:text-amber-400" : "text-zinc-500 hover:bg-zinc-100 dark:hover:bg-zinc-800"}`}
        >
          {paused ? <IconPlay /> : <IconPause />}
        </button>
  );
  const menu = (
        <DropdownMenu
          ariaLabel="Log menu"
          trigger={<IconDots />}
          items={[
            { label: wrap ? "Disable Line Wrap" : "Wrap Lines", onSelect: () => setWrap(!wrap) },
            { label: "Download", onSelect: download },
            { label: "Copy All", onSelect: copyAll },
            ...(can("logs.delete") && source !== "journal" && sources.find((item) => item.id === source)?.deletable !== false
              ? [{ label: "Delete Logs", danger: true, onSelect: () => setConfirmDelete(true) }]
              : []),
          ]}
        />
  );
  const footer = (
    <div className="shrink-0 border-t border-zinc-200 px-3 py-1 text-[11px] text-zinc-400 dark:border-zinc-800">
      {app ? `${app.name} · ${sources.find((item) => item.id === source)?.label ?? source} · ${filtered.length.toLocaleString()} 行` : ""}
      {paused && " · 一時停止中"}
    </div>
  );
  const confirm = confirmDelete && (
    <BottomSheet title="ログを削除しますか？" onClose={() => setConfirmDelete(false)}>
      <p className="text-sm text-zinc-500">
        選択中のログを削除します。この操作は取り消せません。
      </p>
      <div className="mt-4 flex justify-end gap-2">
        <button
          onClick={() => setConfirmDelete(false)}
          className="rounded-xl px-4 py-2 text-sm font-medium hover:bg-zinc-100 dark:hover:bg-zinc-800"
        >
          キャンセル
        </button>
        <button
          onClick={deleteLogs}
          className="rounded-xl bg-red-600 px-4 py-2 text-sm font-medium text-white hover:bg-red-700"
        >
          削除する
        </button>
      </div>
    </BottomSheet>
  );

  if (pc) {
    const shown = (apps ?? []).filter((a) => a.application_type !== "url_shortcut");
    const pick = (id: number) => setParams({ app: String(id), source: "stdout" });
    return (
      <div className="flex h-full min-h-0 flex-col" data-testid="logs-page" data-layout="split">
        <PageHeader title="Logs" />
        <Suspense fallback={null}>
          <LogsDesk apps={shown} loaded={Boolean(apps)} appId={appId} onPick={pick} detail={<>
                <div className="lb-band">
                  <h2 className="lb-title !text-[15px]">{app?.name ?? "…"}</h2>
                  {sourceSelect}
                  <label className="lb-field"><IconSearch /><input value={query} onChange={(e) => setQuery(e.target.value)} placeholder="検索（正規表現可）" aria-label="ログ検索" /></label>
                  <div className="flex flex-none gap-1.5" role="group" aria-label="重さで絞る">
                    {([["all", "すべて", lines.length], ["warn", "警告から", levels.warn + levels.err], ["err", "エラー", levels.err]] as const).map(([id, label, n]) => (
                      <button key={id} type="button" className="lb-chip" aria-pressed={level === id} onClick={() => setLevel(id)}>{label}<small>{n.toLocaleString()}</small></button>
                    ))}
                  </div>
                  {pauseButton}
                  {menu}
                </div>
                <LogViewer lines={filtered} follow={!paused} wrap={wrap} />
                {footer}
          </>} />
        </Suspense>
        {confirm}
      </div>
    );
  }

  return (
    <div className="flex h-full flex-col">
      <PageHeader title="Logs" className="mb-0 shrink-0 border-b border-zinc-200 px-4 py-4 dark:border-zinc-800" />
      {/* ツールバー（常時表示は最小限） */}
      <div className="flex shrink-0 items-center gap-2 border-b border-zinc-200 px-3 py-2 dark:border-zinc-800">
        <select
          value={appId ?? ""}
          onChange={(e) =>
            setParams(e.target.value ? { app: e.target.value, source } : {})
          }
          aria-label="アプリを選択"
          className="max-w-[40vw] rounded-lg border border-zinc-300 bg-white px-2 py-1.5 text-sm dark:border-zinc-700 dark:bg-zinc-900"
        >
          <option value="">アプリを選択</option>
          {apps?.map((a) => (
            <option key={a.id} value={a.id}>
              {a.name}
            </option>
          ))}
        </select>
        {sourceSelect}
        {searchBox}
        {pauseButton}
        {menu}
      </div>

      {/* 本体 */}
      {appId == null ? (
        <div className="grid flex-1 place-items-center p-8 text-center text-sm text-zinc-400">
          アプリを選択するとログが表示されます
        </div>
      ) : (
        <LogViewer lines={filtered} follow={!paused} wrap={wrap} />
      )}

      {footer}

      {confirm}
    </div>
  );
}

/** 仮想スクロールのログビューア。数万行でも軽快に動作する。 */
function LogViewer({
  lines,
  follow,
  wrap,
}: {
  lines: string[];
  follow: boolean;
  wrap: boolean;
}) {
  const containerRef = useRef<HTMLDivElement>(null);
  const [range, setRange] = useState({ start: 0, end: 100 });
  const stickToBottom = useRef(true);

  const recompute = useCallback(() => {
    const el = containerRef.current;
    if (!el) return;
    const start = Math.max(0, Math.floor(el.scrollTop / ROW_HEIGHT) - 20);
    const visible = Math.ceil(el.clientHeight / ROW_HEIGHT) + 40;
    setRange({ start, end: Math.min(lines.length, start + visible) });
    stickToBottom.current =
      el.scrollTop + el.clientHeight >= el.scrollHeight - ROW_HEIGHT * 3;
  }, [lines.length]);

  useEffect(() => {
    const el = containerRef.current;
    if (!el) return;
    if (follow && stickToBottom.current) {
      el.scrollTop = el.scrollHeight;
    }
    recompute();
  }, [lines, follow, recompute]);

  // 折り返しモードでは仮想化せず末尾 2000 行のみ表示（高さが可変になるため）
  if (wrap) {
    const shown = lines.slice(-2000);
    return (
      <div ref={containerRef} className="min-h-0 flex-1 overflow-auto bg-zinc-950 p-2">
        <pre className="whitespace-pre-wrap break-all font-mono text-[12px] leading-5 text-zinc-200">
          {shown.join("\n")}
        </pre>
      </div>
    );
  }

  return (
    <div
      ref={containerRef}
      onScroll={recompute}
      className="min-h-0 flex-1 overflow-auto bg-zinc-950"
      role="log"
      aria-label="アプリログ"
    >
      <div style={{ height: lines.length * ROW_HEIGHT, position: "relative" }}>
        {lines.slice(range.start, range.end).map((line, i) => (
          <div
            key={range.start + i}
            style={{
              position: "absolute",
              top: (range.start + i) * ROW_HEIGHT,
              height: ROW_HEIGHT,
              left: 0,
              right: 0,
            }}
            className={`overflow-hidden whitespace-pre px-2 font-mono text-[12px] leading-5 ${lineColor(line)}`}
          >
            {line || " "}
          </div>
        ))}
      </div>
    </div>
  );
}

const ERR_RE = /\b(ERROR|CRITICAL|FATAL|Traceback)\b/;
const WARN_RE = /\b(WARN|WARNING)\b/;

function lineColor(line: string): string {
  if (ERR_RE.test(line)) return "text-red-400";
  if (WARN_RE.test(line)) return "text-amber-400";
  return "text-zinc-200";
}
