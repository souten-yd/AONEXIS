/** React Flow ベースのワークフローエディター（遅延ロードチャンク）。
 * モダンなグラフィック: アイコン付きノード、カテゴリ色、グラデーションエッジ、ドットグリッド。 */
import { memo, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useNavigate } from "react-router-dom";
import {
  Background,
  BackgroundVariant,
  Controls,
  Handle,
  MarkerType,
  MiniMap,
  Position,
  ReactFlow,
  addEdge,
  reconnectEdge,
  useEdgesState,
  useNodesState,
  type Connection,
  type Edge,
  type Node,
  type NodeProps,
  type NodeChange,
  type ReactFlowInstance,
} from "@xyflow/react";
import "@xyflow/react/dist/style.css";
import "./workflow-editor-lux.css";
import { api, ApiError } from "../../api/client";
import { useAuth, useToasts } from "../../stores";
import { BottomSheet, DropdownMenu } from "../../components/ui";
import { IconDots, IconPlay, IconPlus, IconTrash, IconX } from "../../components/icons";
import {
  CATEGORY_ORDER,
  JSON_SCHEMA_PRESETS,
  NODE_TYPES,
  registerAddonWorkflowNodeTypes,
  deleteSnippet,
  loadSnippets,
  newNodeId,
  saveSnippet,
  type FieldDef,
  type Snippet,
  type TriggerInputDef,
  type ExtractorDef,
} from "./nodeTypes";
import { ScrapeViewer } from "./ScrapeViewer";
import { InfoPanel } from "./InfoPanel";
import { RunSheet } from "./RunSheet";
import { TestCasesSheet } from "./TestCasesSheet";
import { ExecutionNodeRuns, type ExecutionNodeRun } from "./ExecutionNodeRuns";
import type { ManagedApp } from "../../types";
import { WorkflowOutline } from "./WorkflowOutline";
import { ProjectIntelligencePanel } from "./ProjectIntelligencePanel";
import { collapseGraph, groupPosition, type WorkflowGroup } from "./largeFlow";
import { ShellMenuButton } from "../../layouts/shell";
import { useWorkPlacement } from "../../api/placement";

interface DefNode {
  id: string;
  type: string;
  name?: string;
  config?: Record<string, unknown>;
  position?: { x: number; y: number };
  rotation?: number; // 0/90/180/270
  mirror?: boolean;
  node_version?: number;
  disabled?: boolean;
  group_id?: string | null;
  [key: string]: unknown;
}
interface DefEdge {
  id?: string;
  source: string;
  target: string;
  branch?: string | null;
  source_handle?: string | null;
  target_handle?: string | null;
  data_type?: string | null;
  route?: string | null;
  [key: string]: unknown;
}
interface WorkflowDefinition {
  nodes: DefNode[];
  edges: DefEdge[];
  groups?: WorkflowGroup[];
  [key: string]: unknown;
}
interface WorkflowDetail {
  id: number;
  name: string;
  enabled: boolean;
  state: "draft" | "published";
  published_version: number | null;
  published_version_id: number | null;
  updated_at: string;
  definition: WorkflowDefinition;
}
type FlowNodeData = { def: DefNode; running?: string; pinned?: boolean };
interface PinnedData {
  id: number;
  node_id: string;
  output: unknown;
  source_execution_id: number | null;
  updated_at: string;
}
interface NodeMetadata {
  type: string;
  version: number;
  description: string;
  side_effect: "none" | "read" | "write" | "external" | "process";
  capabilities: string[];
  config_schema: Record<string, { type: string; required?: boolean; default?: unknown; recommended?: unknown; reason?: string }>;
  initial_config: Record<string, unknown>;
  input_schema: Record<string, string>;
  output_schema: Record<string, string>;
  ui_hints: {
    help?: string;
    quick_start?: string;
    variable_picker?: boolean;
    show_recommended_defaults?: boolean;
    primary_input?: string | null;
    primary_output?: string | null;
    examples?: Array<{ title: string; config: Record<string, unknown> }>;
  };
  supports: { retry: boolean; cancel: boolean; progress: boolean; dry_run: boolean };
  addon?: { id: string; contribution_id: string; label: string };
}
// ---- カスタムノード（アイコン + カテゴリ色 + 状態） ----
const FlowNode = memo(function FlowNode({ data, selected }: NodeProps) {
  const d = data as FlowNodeData;
  const def = d.def;
  const meta = NODE_TYPES[def.type];
  const color = meta?.color ?? "#888";
  const statusRing =
    d.running === "RUNNING"
      ? "ring-2 ring-accent-400 animate-pulse"
      : d.running === "SUCCEEDED"
        ? "ring-2 ring-emerald-400"
        : d.running === "FAILED"
          ? "ring-2 ring-red-400"
          : "";
  const transform = `${def.rotation ? `rotate(${def.rotation}deg)` : ""} ${def.mirror ? "scaleX(-1)" : ""}`.trim();
  return (
    <div
      style={transform ? { transform } : undefined}
      aria-label={`${def.name || meta?.label || def.type}${def.disabled ? "（無効）" : ""}`}
      className={`group relative min-w-40 rounded-xl border bg-white shadow-sm transition-shadow hover:shadow-md dark:bg-zinc-900 ${
        selected ? "border-transparent ring-2 ring-accent-500" : "border-zinc-200 dark:border-zinc-700"
      } ${statusRing} ${def.disabled ? "opacity-55 grayscale" : ""}`}
    >
      {def.type !== "trigger" && (
        <Handle type="target" position={Position.Left} className="workflow-node-handle !h-3 !w-3 !border-2 !border-white !bg-zinc-400 dark:!border-zinc-900" />
      )}
      {/* カラーバー */}
      <div className="h-1 w-full rounded-t-[11px]" style={{ backgroundColor: color }} />
      {/* 内容はミラー/回転を打ち消して可読性を維持 */}
      <div
        className="flex items-center gap-2.5 px-3 py-2.5"
        style={transform ? { transform: `${def.mirror ? "scaleX(-1)" : ""} ${def.rotation ? `rotate(${-def.rotation}deg)` : ""}`.trim() } : undefined}
      >
        <span
          className="grid h-8 w-8 shrink-0 place-items-center rounded-lg text-sm"
          style={{ backgroundColor: `${color}1a`, color }}
        >
          {meta?.icon ?? "●"}
        </span>
        <div className="min-w-0">
          <p className="truncate text-xs font-semibold">{def.name || meta?.label || def.type}</p>
          <p className="truncate text-[10px] text-zinc-400">{meta?.label}</p>
        </div>
      </div>
      {/* 承認ゲート/リトライのバッジ */}
      {(def.type === "human.approval" || def.type === "human.form" || def.config?.require_approval || Number(def.config?.retry_count) > 0) && (
        <span className="pointer-events-none absolute left-1 top-1.5 text-[9px]">
          {def.type === "human.form" ? "▤" : (def.type === "human.approval" || def.config?.require_approval ? "✋" : "")}{Number(def.config?.retry_count) > 0 ? "↻" : ""}
        </span>
      )}
      {d.pinned && (
        <span className="pointer-events-none absolute right-2 top-2 rounded-full bg-amber-50 px-1.5 py-0.5 text-[9px] font-medium text-amber-700 shadow-sm dark:bg-amber-950/70 dark:text-amber-300" aria-label="固定データを使用中">
          📌 固定
        </span>
      )}
      {def.disabled && <span className="pointer-events-none absolute right-2 top-2 rounded bg-zinc-200 px-1.5 py-0.5 text-[9px] font-medium text-zinc-600 dark:bg-zinc-700 dark:text-zinc-300">無効</span>}
      {/* エラー分岐ハンドル（on_error=branch のとき） */}
      {def.config?.on_error === "branch" && def.type !== "trigger" && (
        <>
          <Handle id="error" type="source" position={Position.Bottom} style={{ left: "35%" }} className="workflow-node-handle !h-3 !w-3 !border-2 !border-white !bg-red-500 dark:!border-zinc-900" />
          <Handle id="timeout" type="source" position={Position.Bottom} style={{ left: "65%" }} className="workflow-node-handle !h-3 !w-3 !border-2 !border-white !bg-amber-500 dark:!border-zinc-900" />
          <span className="pointer-events-none absolute bottom-0.5 left-[35%] -translate-x-1/2 text-[8px] font-medium text-red-500">失敗</span>
          <span className="pointer-events-none absolute bottom-0.5 left-[65%] -translate-x-1/2 text-[8px] font-medium text-amber-500">時間切れ</span>
        </>
      )}
      {meta?.tryBranches ? (
        <>
          <Handle id="success" type="source" position={Position.Right} style={{ top: "45%" }} className="workflow-node-handle !h-3 !w-3 !border-2 !border-white !bg-emerald-500 dark:!border-zinc-900" />
          <Handle id="error" type="source" position={Position.Right} style={{ top: "75%" }} className="workflow-node-handle !h-3 !w-3 !border-2 !border-white !bg-red-500 dark:!border-zinc-900" />
          <span className="pointer-events-none absolute right-1 top-[38%] text-[8px] font-medium text-emerald-500">成功</span>
          <span className="pointer-events-none absolute right-1 top-[68%] text-[8px] font-medium text-red-500">エラー</span>
        </>
      ) : meta?.circuitBranches ? (
        <>
          <Handle id="allowed" type="source" position={Position.Right} style={{ top: "45%" }} className="workflow-node-handle !h-3 !w-3 !border-2 !border-white !bg-emerald-500 dark:!border-zinc-900" />
          <Handle id="blocked" type="source" position={Position.Right} style={{ top: "75%" }} className="workflow-node-handle !h-3 !w-3 !border-2 !border-white !bg-amber-500 dark:!border-zinc-900" />
          <span className="pointer-events-none absolute right-1 top-[38%] text-[8px] font-medium text-emerald-500">許可</span>
          <span className="pointer-events-none absolute right-1 top-[68%] text-[8px] font-medium text-amber-500">遮断</span>
        </>
      ) : meta?.branches ? (
        <>
          <Handle id="true" type="source" position={Position.Right} style={{ top: "45%" }} className="workflow-node-handle !h-3 !w-3 !border-2 !border-white !bg-emerald-500 dark:!border-zinc-900" />
          <Handle id="false" type="source" position={Position.Right} style={{ top: "75%" }} className="workflow-node-handle !h-3 !w-3 !border-2 !border-white !bg-red-400 dark:!border-zinc-900" />
          <span className="pointer-events-none absolute right-1 top-[38%] text-[8px] font-medium text-emerald-500">真</span>
          <span className="pointer-events-none absolute right-1 top-[68%] text-[8px] font-medium text-red-400">偽</span>
        </>
      ) : meta?.loop ? (
        <>
          <Handle id="body" type="source" position={Position.Right} style={{ top: "45%" }} className="workflow-node-handle !h-3 !w-3 !border-2 !border-white !bg-amber-500 dark:!border-zinc-900" />
          <Handle id="done" type="source" position={Position.Bottom} className="workflow-node-handle !h-3 !w-3 !border-2 !border-white !bg-zinc-400 dark:!border-zinc-900" />
          <span className="pointer-events-none absolute right-1 top-[38%] text-[8px] font-medium text-amber-500">反復</span>
        </>
      ) : def.type !== "flow.return" ? (
        <Handle type="source" position={Position.Right} className="workflow-node-handle !h-3 !w-3 !border-2 !border-white !bg-zinc-400 dark:!border-zinc-900" />
      ) : null}
    </div>
  );
});

const FlowGroupNode = memo(function FlowGroupNode({ data, selected }: NodeProps) {
  const group = (data as { group: WorkflowGroup }).group;
  return <div aria-label={`${group.name}（折りたたみ、${group.node_ids.length}ノード）`} className={`relative min-w-44 rounded-2xl border-2 border-dashed bg-white/95 px-4 py-3 shadow-md dark:bg-zinc-900/95 ${selected ? "border-accent-500 ring-2 ring-accent-300" : "border-accent-300 dark:border-accent-700"}`}>
    <Handle type="target" position={Position.Left} className="workflow-node-handle !h-3 !w-3 !bg-accent-400" />
    <p className="truncate text-xs font-semibold">▸ {group.name}</p>
    <p className="mt-1 text-[10px] text-zinc-400">{group.node_ids.length}ノードを折りたたみ中</p>
    <Handle type="source" position={Position.Right} className="workflow-node-handle !h-3 !w-3 !bg-accent-500" />
  </div>;
});

const nodeTypes = { cdNode: FlowNode, cdGroup: FlowGroupNode };

function edgeStyle(branch?: string | null): React.CSSProperties {
  if (branch === "error") return { strokeWidth: 2, stroke: "#ef4444", strokeDasharray: "6 4" };
  if (branch === "timeout") return { strokeWidth: 2, stroke: "#f59e0b", strokeDasharray: "3 4" };
  if (branch === "blocked") return { strokeWidth: 2, stroke: "#f59e0b", strokeDasharray: "6 4" };
  return { strokeWidth: 2 };
}

function toFlow(def: WorkflowDefinition): { nodes: Node[]; edges: Edge[]; groups: WorkflowGroup[] } {
  return {
    nodes: (def.nodes ?? []).map((n, i) => ({
      id: n.id,
      type: "cdNode",
      position: n.position ?? { x: 80 + i * 220, y: 160 },
      data: { def: n },
    })),
    edges: (def.edges ?? []).map((e, i) => ({
      id: e.id ?? `e${i}`,
      source: e.source,
      target: e.target,
      sourceHandle: e.source_handle ?? e.branch ?? undefined,
      targetHandle: e.target_handle ?? undefined,
      animated: true,
      markerEnd: { type: MarkerType.ArrowClosed },
      style: edgeStyle(e.source_handle ?? e.branch),
      data: { definition: e },
    })),
    groups: Array.isArray(def.groups) ? def.groups.filter((group): group is WorkflowGroup => Boolean(group && typeof group.id === "string" && Array.isArray(group.node_ids))) : [],
  };
}

export default function WorkflowEditor({ workflowId }: { workflowId: number }) {
  const navigate = useNavigate();
  const show = useToasts((s) => s.show);
  const can = useAuth((s) => s.can);
  const qc = useQueryClient();
  const [nodes, setNodes, onNodesChange] = useNodesState<Node>([]);
  const [edges, setEdges, onEdgesChange] = useEdgesState<Edge>([]);
  const [groups, setGroups] = useState<WorkflowGroup[]>([]);
  const [name, setName] = useState("");
  const [dirty, setDirty] = useState(false);
  const [selected, setSelected] = useState<string | null>(null);
  const [selectedEdge, setSelectedEdge] = useState<string | null>(null);
  const [paletteOpen, setPaletteOpen] = useState(false);
  const [palettePosition, setPalettePosition] = useState<{ x: number; y: number } | undefined>();
  const [executionsOpen, setExecutionsOpen] = useState(false);
  const [infoOpen, setInfoOpen] = useState(false);
  const [outlineOpen, setOutlineOpen] = useState(false);
  const [intelligenceOpen, setIntelligenceOpen] = useState(false);
  const [conflict, setConflict] = useState<{ updatedAt?: string } | null>(null);
  const [ctxMenu, setCtxMenu] = useState<{ nodeId: string; x: number; y: number } | null>(null);
  const [saving, setSaving] = useState(false);
  const [publishing, setPublishing] = useState(false);
  const fileRef = useRef<HTMLInputElement>(null);
  const flowRef = useRef<ReactFlowInstance<Node, Edge> | null>(null);
  const definitionExtrasRef = useRef<Record<string, unknown>>({});
  const revisionRef = useRef<string | null>(null);
  const initializedRef = useRef(false);
  const definitionStateRef = useRef("");
  const historyRef = useRef<Array<{ name: string; definition: WorkflowDefinition }>>([]);
  const historyIndexRef = useRef(-1);
  const historyRestoreRef = useRef(false);
  const [historyVersion, setHistoryVersion] = useState(0);
  const readOnly = !can("workflows.edit");
  const navigationOnly = nodes.length > 300;
  const editorReadOnly = readOnly || navigationOnly;

  const { data: wf } = useQuery({
    queryKey: ["workflow", workflowId],
    queryFn: () => api<WorkflowDetail>(`/workflows/${workflowId}`),
    staleTime: Infinity,
  });
  const { data: nodeCatalog } = useQuery({
    queryKey: ["workflow-node-catalog"],
    queryFn: () => api<NodeMetadata[]>("/workflows/node-catalog"),
    staleTime: 10_000,
    refetchInterval: 15_000,
  });
  if (nodeCatalog) registerAddonWorkflowNodeTypes(nodeCatalog);
  const { data: pinnedData } = useQuery({
    queryKey: ["workflow-pinned-data", workflowId],
    queryFn: () => api<PinnedData[]>(`/workflows/${workflowId}/pinned-data`),
    enabled: can("workflows.run"),
  });

  useEffect(() => {
    if (!wf) return;
    const flow = toFlow(wf.definition);
    setNodes(flow.nodes);
    setEdges(flow.edges);
    setGroups(flow.groups);
    setName(wf.name);
    revisionRef.current = wf.updated_at;
    definitionExtrasRef.current = Object.fromEntries(Object.entries(wf.definition).filter(([key]) => !["nodes", "edges", "groups"].includes(key)));
    const initial = { name: wf.name, definition: structuredClone(wf.definition) };
    historyRef.current = [initial];
    historyIndexRef.current = 0;
    initializedRef.current = true;
    setHistoryVersion((value) => value + 1);
    setConflict(null);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [wf]);

  useEffect(() => {
    const pinnedIds = new Set((pinnedData ?? []).map((item) => item.node_id));
    setNodes((current) => current.map((node) => {
      const data = node.data as FlowNodeData;
      const pinned = pinnedIds.has(node.id);
      return data.pinned === pinned ? node : { ...node, data: { ...data, pinned } };
    }));
  }, [pinnedData, setNodes]);

  const markDirty = useCallback(() => setDirty(true), []);

  const connectionDataType = useCallback((conn: Connection): string | null => {
    const source = nodes.find((node) => node.id === conn.source);
    if (!source) return null;
    const sourceDef = (source.data as FlowNodeData).def;
    const metadata = nodeCatalog?.find((item) => item.type === sourceDef.type);
    const key = conn.sourceHandle && metadata?.output_schema[conn.sourceHandle]
      ? conn.sourceHandle
      : metadata?.ui_hints.primary_output ?? Object.keys(metadata?.output_schema ?? {})[0];
    return key ? metadata?.output_schema[key] ?? null : null;
  }, [nodeCatalog, nodes]);

  const onConnect = useCallback(
    (conn: Connection) => {
      const dataType = connectionDataType(conn);
      setEdges((eds) =>
        addEdge({
          ...conn, animated: true, markerEnd: { type: MarkerType.ArrowClosed }, style: edgeStyle(conn.sourceHandle),
          data: { definition: { source: conn.source!, target: conn.target!, source_handle: conn.sourceHandle, target_handle: conn.targetHandle, data_type: dataType } },
        }, eds),
      );
      if (conn.source && conn.target) {
        setNodes((current) => {
          const source = current.find((node) => node.id === conn.source);
          const target = current.find((node) => node.id === conn.target);
          if (!source || !target) return current;
          const sourceDef = (source.data as FlowNodeData).def;
          const targetDef = (target.data as FlowNodeData).def;
          const targetMeta = nodeCatalog?.find((item) => item.type === targetDef.type);
          const inputKey = targetMeta?.ui_hints.primary_input;
          if (!inputKey || targetDef.config?.[inputKey] !== undefined && targetDef.config?.[inputKey] !== "") return current;
          const triggerInput = sourceDef.type === "trigger"
            ? ((sourceDef.config?.inputs as TriggerInputDef[] | undefined) ?? [])[0]?.key
            : undefined;
          const sourceMeta = nodeCatalog?.find((item) => item.type === sourceDef.type);
          const outputKey = triggerInput ?? sourceMeta?.ui_hints.primary_output ?? Object.keys(sourceMeta?.output_schema ?? {})[0];
          if (!outputKey) return current;
          return current.map((node) => node.id !== conn.target ? node : {
            ...node,
            data: {
              ...(node.data as FlowNodeData),
              def: { ...targetDef, config: { ...targetDef.config, [inputKey]: `{{${sourceDef.id}.${outputKey}}}` } },
            },
          });
        });
      }
      markDirty();
    },
    [setEdges, setNodes, markDirty, nodeCatalog, connectionDataType],
  );

  const onReconnect = useCallback(
    (oldEdge: Edge, connection: Connection) => {
      setEdges((current) => reconnectEdge(oldEdge, connection, current));
      setSelectedEdge(oldEdge.id);
      markDirty();
    },
    [markDirty, setEdges],
  );

  const buildDefinition = useCallback((): WorkflowDefinition => {
    return {
      ...definitionExtrasRef.current,
      nodes: nodes.map((n) => ({
        ...(n.data as FlowNodeData).def,
        id: n.id,
        position: { x: Math.round(n.position.x), y: Math.round(n.position.y) },
      })),
      edges: edges.map((e) => ({
        ...(((e.data as { definition?: DefEdge } | undefined)?.definition) ?? {}),
        id: e.id, source: e.source, target: e.target,
        branch: e.sourceHandle ?? null,
        source_handle: e.sourceHandle ?? null,
        target_handle: e.targetHandle ?? null,
      })),
      groups,
    };
  }, [nodes, edges, groups]);

  const currentSnapshot = useCallback(() => ({ name, definition: buildDefinition() }), [name, buildDefinition]);

  useEffect(() => {
    if (!initializedRef.current) return;
    const snapshot = currentSnapshot();
    const serialized = JSON.stringify(snapshot);
    definitionStateRef.current = serialized;
    if (historyRestoreRef.current) {
      historyRestoreRef.current = false;
      return;
    }
    const timer = window.setTimeout(() => {
      const current = historyRef.current[historyIndexRef.current];
      if (current && JSON.stringify(current) === serialized) return;
      historyRef.current = [...historyRef.current.slice(0, historyIndexRef.current + 1), structuredClone(snapshot)].slice(-50);
      historyIndexRef.current = historyRef.current.length - 1;
      setHistoryVersion((value) => value + 1);
    }, 600);
    return () => window.clearTimeout(timer);
  }, [currentSnapshot, nodes, edges, groups, name]);

  const restoreSnapshot = useCallback((snapshot: { name: string; definition: WorkflowDefinition }) => {
    const flow = toFlow(snapshot.definition);
    historyRestoreRef.current = true;
    setName(snapshot.name);
    setNodes(flow.nodes);
    setEdges(flow.edges);
    setGroups(flow.groups);
    setSelected(null);
    setSelectedEdge(null);
    setDirty(true);
  }, [setEdges, setNodes]);

  const undo = useCallback(() => {
    const current = currentSnapshot();
    const committed = historyRef.current[historyIndexRef.current];
    if (committed && JSON.stringify(current) !== JSON.stringify(committed)) {
      historyRef.current = [...historyRef.current.slice(0, historyIndexRef.current + 1), structuredClone(current)].slice(-50);
      restoreSnapshot(committed);
      setHistoryVersion((value) => value + 1);
      return;
    }
    if (historyIndexRef.current <= 0) return;
    historyIndexRef.current -= 1;
    restoreSnapshot(historyRef.current[historyIndexRef.current]);
    setHistoryVersion((value) => value + 1);
  }, [currentSnapshot, restoreSnapshot]);

  const redo = useCallback(() => {
    if (historyIndexRef.current >= historyRef.current.length - 1) return;
    historyIndexRef.current += 1;
    restoreSnapshot(historyRef.current[historyIndexRef.current]);
    setHistoryVersion((value) => value + 1);
  }, [restoreSnapshot]);

  const save = async (silent = false) => {
    if (conflict) return false;
    setSaving(true);
    const requestState = JSON.stringify({ name, definition: buildDefinition() });
    try {
      const result = await api<WorkflowDetail>(`/workflows/${workflowId}`, {
        method: "PATCH", json: { name, definition: buildDefinition(), expected_updated_at: revisionRef.current },
      });
      revisionRef.current = result.updated_at;
      if (definitionStateRef.current === requestState) setDirty(false);
      setConflict(null);
      if (!silent) show("保存しました");
      qc.invalidateQueries({ queryKey: ["workflows"] });
      return true;
    } catch (e) {
      if (e instanceof ApiError && e.status === 409 && (e.detail as { code?: string } | null)?.code === "WORKFLOW_CONFLICT") {
        setConflict({ updatedAt: (e.detail as { updated_at?: string }).updated_at });
        show("別の画面で更新されています。内容を確認して再読み込みしてください", "error");
        return false;
      }
      show(e instanceof Error ? e.message : "保存に失敗しました", "error");
      return false;
    } finally {
      setSaving(false);
    }
  };

  useEffect(() => {
    if (!dirty || readOnly || saving || publishing || conflict) return;
    const timer = window.setTimeout(() => { void save(true); }, 1200);
    return () => window.clearTimeout(timer);
    // saveは現在のeditor stateを読むため、状態依存値を明示してdebounceする。
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [dirty, readOnly, saving, publishing, conflict, nodes, edges, groups, name]);

  const publish = async () => {
    if (dirty && !await save()) return;
    setPublishing(true);
    try {
      const result = await api<{ version: number; warnings: string[] }>(`/workflows/${workflowId}/publish`, { method: "POST" });
      await Promise.all([
        qc.invalidateQueries({ queryKey: ["workflow", workflowId] }),
        qc.invalidateQueries({ queryKey: ["workflow-runner"] }),
      ]);
      show(`バージョン ${result.version} を公開しました${result.warnings.length ? `（警告 ${result.warnings.length}件）` : ""}`);
      return result;
    } catch (error) {
      show(error instanceof Error ? error.message : "公開検証に失敗しました", "error");
      return null;
    } finally {
      setPublishing(false);
    }
  };

  const [runOpen, setRunOpen] = useState(false);
  const [testCasesOpen, setTestCasesOpen] = useState(false);

  // 情報パネルからのライブ状態をキャンバスのノードに反映（点灯）
  const applyStatuses = useCallback(
    (statuses: Record<string, string>) => {
      setNodes((ns) =>
        ns.map((n) => {
          const s = statuses[n.id];
          const mapped = s === "RETRYING" ? "RUNNING" : s === "TIMED_OUT" ? "FAILED" : s;
          if ((n.data as FlowNodeData).running === mapped) return n;
          return { ...n, data: { ...(n.data as FlowNodeData), running: mapped } };
        }),
      );
    },
    [setNodes],
  );

  const addNode = (type: string, at?: { x: number; y: number }) => {
    const id = newNodeId();
    const meta = NODE_TYPES[type];
    const initialConfig = nodeCatalog?.find((item) => item.type === type)?.initial_config ?? {};
    const def: DefNode = { id, type, name: meta.label, config: structuredClone(initialConfig) };
    setNodes((ns) => [
      ...ns,
      { id, type: "cdNode", position: at ?? { x: 140 + ns.length * 30, y: 100 + ns.length * 40 }, data: { def } },
    ]);
    setPaletteOpen(false);
    setPalettePosition(undefined);
    setSelected(id);
    markDirty();
  };

  const insertSnippet = (snippet: Snippet) => {
    const idMap = new Map<string, string>();
    const offset = { x: 60, y: 60 };
    const newNodes = snippet.nodes.map((n) => {
      const nid = newNodeId();
      idMap.set(n.id, nid);
      return {
        id: nid,
        type: "cdNode" as const,
        position: { x: (n.position?.x ?? 100) + offset.x, y: (n.position?.y ?? 100) + offset.y },
        data: { def: { ...n, id: nid } },
      };
    });
    setNodes((ns) => [...ns, ...newNodes]);
    setEdges((es) => [
      ...es,
      ...snippet.edges
        .filter((e) => idMap.has(e.source) && idMap.has(e.target))
        .map((e, i) => ({
          id: `se${Date.now()}${i}`,
          source: idMap.get(e.source)!,
          target: idMap.get(e.target)!,
          sourceHandle: e.branch ?? undefined,
          animated: true,
          markerEnd: { type: MarkerType.ArrowClosed },
          style: edgeStyle(e.branch),
        })),
    ]);
    setPaletteOpen(false);
    markDirty();
    show(`スニペット「${snippet.name}」を挿入しました`);
  };

  const removeNode = (id: string) => {
    setNodes((ns) => ns.filter((n) => n.id !== id));
    setEdges((es) => es.filter((e) => e.source !== id && e.target !== id));
    setSelected(null);
    markDirty();
  };

  const removeEdge = (id: string) => {
    setEdges((current) => current.filter((edge) => edge.id !== id));
    setSelectedEdge(null);
    markDirty();
  };

  const updateNodeDef = (id: string, patch: Partial<DefNode>) => {
    setNodes((ns) =>
      ns.map((n) => (n.id === id ? { ...n, data: { ...(n.data as FlowNodeData), def: { ...(n.data as FlowNodeData).def, ...patch } } } : n)),
    );
    markDirty();
  };

  const duplicateNode = (id: string) => {
    const src = nodes.find((n) => n.id === id);
    if (!src) return;
    const srcDef = (src.data as FlowNodeData).def;
    if (srcDef.type === "trigger") return show("トリガーは複製できません", "error");
    const nid = newNodeId();
    setNodes((ns) => [
      ...ns,
      {
        id: nid,
        type: "cdNode",
        position: { x: src.position.x + 40, y: src.position.y + 40 },
        data: { def: { ...srcDef, id: nid, name: `${srcDef.name || NODE_TYPES[srcDef.type]?.label} のコピー` } },
      },
    ]);
    setSelected(nid);
    markDirty();
  };

  const rotateNode = (id: string) => {
    const def = (nodes.find((n) => n.id === id)?.data as FlowNodeData | undefined)?.def;
    updateNodeDef(id, { rotation: (((def?.rotation ?? 0) + 90) % 360) });
  };

  const mirrorNode = (id: string) => {
    const def = (nodes.find((n) => n.id === id)?.data as FlowNodeData | undefined)?.def;
    updateNodeDef(id, { mirror: !def?.mirror });
  };

  const selectedNodes = useMemo(() => nodes.filter((n) => n.selected), [nodes]);

  const createGroup = useCallback(() => {
    const ids = selectedNodes.map((node) => node.id);
    if (ids.length < 2) return show("2つ以上のノードを選択してください", "error");
    const id = `group-${crypto.randomUUID()}`;
    const group: WorkflowGroup = { id, name: `グループ ${groups.length + 1}`, node_ids: ids, collapsed: false };
    setGroups((current) => [...current.map((item) => ({ ...item, node_ids: item.node_ids.filter((nodeId) => !ids.includes(nodeId)) })).filter((item) => item.node_ids.length > 0), group]);
    setNodes((current) => current.map((node) => ids.includes(node.id) ? {
      ...node, data: { ...(node.data as FlowNodeData), def: { ...(node.data as FlowNodeData).def, group_id: id } },
    } : node));
    markDirty();
    setOutlineOpen(true);
  }, [groups.length, markDirty, selectedNodes, setNodes, show]);

  const toggleGroup = useCallback((id: string) => {
    setGroups((current) => current.map((group) => group.id === id ? { ...group, collapsed: !group.collapsed } : group));
    setSelected(null);
    markDirty();
  }, [markDirty]);

  const renameGroup = useCallback((id: string, groupName: string) => {
    setGroups((current) => current.map((group) => group.id === id ? { ...group, name: groupName.slice(0, 80) } : group));
    markDirty();
  }, [markDirty]);

  const ungroup = useCallback((id: string) => {
    setGroups((current) => current.filter((group) => group.id !== id));
    setNodes((current) => current.map((node) => {
      const data = node.data as FlowNodeData;
      return data.def.group_id === id ? { ...node, data: { ...data, def: { ...data.def, group_id: null } } } : node;
    }));
    markDirty();
  }, [markDirty, setNodes]);

  const focusNode = useCallback((id: string) => {
    const owner = groups.find((group) => group.collapsed && group.node_ids.includes(id));
    if (owner) setGroups((current) => current.map((group) => group.id === owner.id ? { ...group, collapsed: false } : group));
    setOutlineOpen(false);
    setSelected(null);
    setNodes((current) => current.map((node) => ({ ...node, selected: node.id === id })));
    window.setTimeout(() => {
      const instance = flowRef.current;
      const node = instance?.getNode(id);
      if (instance && node) void instance.fitView({ nodes: [node], duration: 250, padding: 1.8, maxZoom: 1.25 });
    }, owner ? 60 : 0);
  }, [groups, setNodes]);

  const fitSelection = useCallback(() => {
    const instance = flowRef.current;
    if (!instance) return;
    const targets = selectedNodes.length ? selectedNodes : nodes;
    void instance.fitView({ nodes: targets, duration: 250, padding: 0.25, maxZoom: 1.2 });
  }, [nodes, selectedNodes]);

  const runLayout = useCallback(async () => {
    const requestId = Date.now();
    const payload = {
      requestId,
      nodes: nodes.map((node) => ({ id: node.id, width: node.measured?.width, height: node.measured?.height })),
      edges: edges.map((edge) => ({ source: edge.source, target: edge.target })),
    };
    try {
      const positions = await new Promise<Array<{ id: string; x: number; y: number }>>((resolve, reject) => {
        const worker = new Worker(new URL("./workflowLayout.worker.ts", import.meta.url), { type: "module" });
        const timer = window.setTimeout(() => { worker.terminate(); reject(new Error("layout timeout")); }, 10_000);
        worker.onmessage = (event: MessageEvent<{ requestId: number; positions: Array<{ id: string; x: number; y: number }> }>) => {
          if (event.data.requestId !== requestId) return;
          window.clearTimeout(timer);
          worker.terminate();
          resolve(event.data.positions);
        };
        worker.onerror = (event) => { window.clearTimeout(timer); worker.terminate(); reject(event.error ?? new Error(event.message)); };
        worker.postMessage(payload);
      });
      const byId = new Map(positions.map((position) => [position.id, position]));
      setNodes((current) => current.map((node) => ({ ...node, position: byId.get(node.id) ?? node.position })));
      markDirty();
      window.setTimeout(() => fitSelection(), 0);
      show(`${nodes.length}ノードを自動配置しました`);
    } catch {
      show("自動配置に失敗しました", "error");
    }
  }, [edges, fitSelection, markDirty, nodes, setNodes, show]);

  const visibleGraph = useMemo(() => collapseGraph(nodes, edges, groups), [edges, groups, nodes]);
  const canvasEdges = useMemo(() => nodes.length > 100
    ? visibleGraph.edges.map((edge) => edge.animated ? { ...edge, animated: false } : edge)
    : visibleGraph.edges, [nodes.length, visibleGraph.edges]);

  const handleNodesChange = useCallback((changes: NodeChange<Node>[]) => {
    const canonical = changes.filter((change) => !("id" in change) || !change.id.startsWith("__group__"));
    if (canonical.length) onNodesChange(canonical);
    for (const change of changes) {
      if (!("id" in change) || !change.id.startsWith("__group__") || change.type !== "position" || !change.position) continue;
      const group = groups.find((item) => `__group__${item.id}` === change.id);
      if (!group) continue;
      const currentPosition = groupPosition(group, nodes);
      const dx = change.position.x - currentPosition.x;
      const dy = change.position.y - currentPosition.y;
      if (!dx && !dy) continue;
      setNodes((current) => current.map((node) => group.node_ids.includes(node.id) ? {
        ...node, position: { x: node.position.x + dx, y: node.position.y + dy },
      } : node));
    }
    if (changes.some((change) => change.type === "position" || change.type === "remove")) markDirty();
  }, [groups, markDirty, nodes, onNodesChange, setNodes]);

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      const target = event.target as HTMLElement | null;
      if (target?.closest("input, textarea, select, [contenteditable=true]")) return;
      const command = event.ctrlKey || event.metaKey;
      if (command && event.key.toLowerCase() === "z") {
        event.preventDefault();
        event.shiftKey ? redo() : undo();
      } else if (command && event.key.toLowerCase() === "y") {
        event.preventDefault(); redo();
      } else if (command && event.key.toLowerCase() === "f") {
        event.preventDefault(); setOutlineOpen(true);
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [redo, undo]);

  // 選択ノードをスニペットとして保存
  const saveAsSnippet = () => {
    const targets = selectedNodes.length > 0 ? selectedNodes : nodes.filter((n) => (n.data as FlowNodeData).def.type !== "trigger");
    if (targets.length === 0) return show("保存するノードがありません", "error");
    const label = prompt("スニペット名", "マイスニペット");
    if (!label) return;
    const ids = new Set(targets.map((n) => n.id));
    saveSnippet({
      id: `snip-${Date.now()}`,
      name: label,
      nodes: targets.map((n) => ({ ...(n.data as FlowNodeData).def, position: n.position })),
      edges: edges
        .filter((e) => ids.has(e.source) && ids.has(e.target))
        .map((e) => ({ source: e.source, target: e.target, branch: e.sourceHandle ?? null })),
      createdAt: Date.now(),
    });
    show(`スニペット「${label}」を保存しました`);
  };

  // ワークフロー JSON の出力・読み込み
  const exportJson = () => {
    const blob = new Blob([JSON.stringify({ name, definition: buildDefinition() }, null, 2)], { type: "application/json" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `${name || "workflow"}.json`;
    a.click();
    URL.revokeObjectURL(url);
  };

  const importJson = (file: File) => {
    const reader = new FileReader();
    reader.onload = () => {
      try {
        const data = JSON.parse(String(reader.result));
        const def = data.definition ?? data;
        const flow = toFlow(def);
        setNodes(flow.nodes);
        setEdges(flow.edges);
        setGroups(flow.groups);
        definitionExtrasRef.current = Object.fromEntries(Object.entries(def).filter(([key]) => !["nodes", "edges", "groups"].includes(key)));
        if (data.name) setName(data.name);
        markDirty();
        show("読み込みました");
      } catch {
        show("JSON の読み込みに失敗しました", "error");
      }
    };
    reader.readAsText(file);
  };

  const triggerInputs = useMemo(
    () => ((nodes.map((node) => (node.data as FlowNodeData).def).find((def) => def.type === "trigger")?.config?.inputs as TriggerInputDef[] | undefined) ?? []),
    [nodes],
  );

  const selectedDef = useMemo(() => {
    const node = nodes.find((n) => n.id === selected);
    return node ? (node.data as FlowNodeData).def : null;
  }, [nodes, selected]);
  const canUndo = historyVersion >= 0 && (historyIndexRef.current > 0 || dirty);
  const canRedo = historyIndexRef.current < historyRef.current.length - 1;

  const reloadFromServer = async () => {
    const latest = await api<WorkflowDetail>(`/workflows/${workflowId}`);
    qc.setQueryData(["workflow", workflowId], latest);
    setDirty(false);
    setConflict(null);
    show("サーバー側の最新版を読み込みました");
  };

  return (
    <div className="safe-top flex h-full flex-col">
      {/* ツールバー。殻の上の行は出さず、この行が兼ねる（キャンバスを広く使う）。
          ☰ は幅に余裕があるときだけ置く（狭い画面では名前の欄が潰れる。左端の × で
          一覧へ戻れば ☰ がある）。 */}
      <div className="relative z-30 flex shrink-0 items-center gap-1.5 border-b border-zinc-200 px-2 py-1.5 dark:border-zinc-800 sm:gap-2 sm:px-3 sm:py-2">
        <span className="hidden sm:contents"><ShellMenuButton /></span>
        <button onClick={() => navigate("/workflows")} aria-label="一覧へ戻る" className="grid min-h-11 min-w-11 place-items-center rounded-lg text-zinc-500 hover:bg-zinc-100 dark:hover:bg-zinc-800">
          <IconX />
        </button>
        <input
          value={name}
          onChange={(e) => { setName(e.target.value); markDirty(); }}
          disabled={readOnly}
          aria-label="ワークフロー名"
          className="min-w-0 flex-1 rounded-lg border border-transparent bg-transparent px-2 py-1.5 text-sm font-medium hover:border-zinc-200 focus:border-accent-500 focus:outline-none dark:hover:border-zinc-700"
        />
        <input ref={fileRef} type="file" accept="application/json,.json" className="hidden" onChange={(e) => { if (e.target.files?.[0]) importJson(e.target.files[0]); e.target.value = ""; }} />
        <span className={`hidden shrink-0 rounded-full px-2 py-1 text-[9px] font-semibold sm:inline ${wf?.state === "published" && !dirty ? "bg-emerald-50 text-emerald-700 dark:bg-emerald-950/40 dark:text-emerald-300" : "bg-amber-50 text-amber-700 dark:bg-amber-950/40 dark:text-amber-300"}`}>
          {wf?.state === "published" && !dirty ? `公開 v${wf.published_version}` : "下書き"}
        </span>
        <div className="hidden items-center gap-0.5 xl:flex" role="toolbar" aria-label="大規模フロー編集">
          <button type="button" onClick={undo} disabled={!canUndo} aria-label="元に戻す" title="元に戻す (Ctrl+Z)" className="grid h-11 w-11 place-items-center rounded-lg text-lg hover:bg-zinc-100 disabled:opacity-30 dark:hover:bg-zinc-800">↶</button>
          <button type="button" onClick={redo} disabled={!canRedo} aria-label="やり直す" title="やり直す (Ctrl+Y)" className="grid h-11 w-11 place-items-center rounded-lg text-lg hover:bg-zinc-100 disabled:opacity-30 dark:hover:bg-zinc-800">↷</button>
          <button type="button" onClick={() => void runLayout()} aria-label="ノードを自動配置" title="自動配置" className="grid h-11 w-11 place-items-center rounded-lg text-xs font-bold hover:bg-zinc-100 dark:hover:bg-zinc-800">整列</button>
          <button type="button" onClick={fitSelection} aria-label="選択範囲へ合わせる" title="選択範囲へ合わせる" className="grid h-11 w-11 place-items-center rounded-lg text-xs font-bold hover:bg-zinc-100 dark:hover:bg-zinc-800">Fit</button>
          <button type="button" onClick={() => setOutlineOpen(true)} aria-label="フロー内を検索" title="検索 (Ctrl+F)" className="grid h-11 w-11 place-items-center rounded-lg text-lg hover:bg-zinc-100 dark:hover:bg-zinc-800">⌕</button>
        </div>
        <DropdownMenu
          ariaLabel="More"
          trigger={<IconDots />}
          items={[
            ...(canUndo ? [{ label: "元に戻す", onSelect: undo }] : []),
            ...(canRedo ? [{ label: "やり直す", onSelect: redo }] : []),
            { label: "検索", onSelect: () => setOutlineOpen(true) },
            { label: "自動整列", onSelect: () => void runLayout() },
            { label: "実行履歴", onSelect: () => setExecutionsOpen(true), separated: true },
            ...(can("workflows.run") ? [{ label: "テストケース", onSelect: () => setTestCasesOpen(true) }] : []),
            ...(readOnly ? [] : [
              { label: "公開する", onSelect: () => void publish(), separated: true },
              { label: "配布ファイルを作る", onSelect: () => navigate("/applications") },
            ]),
            { label: "JSONで書き出す", onSelect: exportJson, separated: true },
            ...(readOnly ? [] : [
              { label: "JSONを読み込む", onSelect: () => fileRef.current?.click() },
              { label: "選択をスニペット保存", onSelect: saveAsSnippet },
            ]),
            ...(can("workflows.run") ? [{ label: "診断レポート", onSelect: () => setIntelligenceOpen(true), separated: true }] : []),
          ]}
        />
        {!readOnly && (
          <button onClick={() => void save()} disabled={saving || !dirty} className="hidden min-h-11 rounded-xl bg-zinc-100 px-3.5 py-1.5 text-sm font-medium text-zinc-700 hover:bg-zinc-200 disabled:opacity-40 dark:bg-zinc-800 dark:text-zinc-300 sm:block">
            {saving ? "保存中..." : dirty ? "保存" : "保存済み"}
          </button>
        )}
        {!readOnly && <span aria-label={saving ? "保存中" : dirty ? "未保存" : "保存済み"} title={saving ? "保存中" : dirty ? "未保存の変更があります" : "保存済み"} className={`h-2.5 w-2.5 shrink-0 rounded-full sm:hidden ${saving ? "animate-pulse bg-accent-500" : dirty ? "bg-amber-500" : "bg-zinc-300 dark:bg-zinc-600"}`} />}
        {can("workflows.run") && (
          <button
            onClick={() => setRunOpen(true)}
            disabled={publishing || saving}
            className="flex min-h-11 shrink-0 items-center gap-1.5 whitespace-nowrap rounded-xl bg-accent-600 px-4 text-sm font-semibold text-white hover:bg-accent-700 disabled:opacity-50"
          >
            <IconPlay /> 実行
          </button>
        )}
      </div>

      {conflict && <div role="alert" className="flex shrink-0 flex-wrap items-center gap-2 border-b border-amber-300 bg-amber-50 px-3 py-2 text-xs text-amber-900 dark:border-amber-800 dark:bg-amber-950/40 dark:text-amber-200">
        <span className="min-w-0 flex-1">別の画面で更新されました。自動保存を停止しています。</span>
        <button type="button" onClick={exportJson} className="min-h-11 rounded-lg px-3 font-semibold hover:bg-amber-100 dark:hover:bg-amber-900/50">手元をJSON保存</button>
        <button type="button" onClick={() => void reloadFromServer()} className="min-h-11 rounded-lg bg-amber-900 px-3 font-semibold text-white">最新版を再読み込み</button>
      </div>}
      {navigationOnly && <div role="status" className="shrink-0 border-b border-sky-200 bg-sky-50 px-3 py-2 text-xs text-sky-800 dark:border-sky-900 dark:bg-sky-950/40 dark:text-sky-300">大きなフローのため表示専用モードです。検索と移動はできます。</div>}

      {/* キャンバス */}
      <div className="relative min-h-0 flex-1" onDoubleClickCapture={(event) => {
        if (editorReadOnly || !(event.target as HTMLElement).classList.contains("react-flow__pane")) return;
        event.preventDefault();
        setPalettePosition(flowRef.current?.screenToFlowPosition({ x: event.clientX, y: event.clientY }));
        setPaletteOpen(true);
      }}>
        <ReactFlow
          nodes={visibleGraph.nodes}
          edges={canvasEdges}
          onInit={(instance) => { flowRef.current = instance; }}
          onNodesChange={handleNodesChange}
          onEdgesChange={(c) => { onEdgesChange(c); if (c.some((ch) => ch.type === "remove")) markDirty(); }}
          onConnect={onConnect}
          onReconnect={onReconnect}
          onNodeClick={(_e, n) => {
            setSelectedEdge(null);
            if (n.id.startsWith("__group__")) { setOutlineOpen(true); return; }
            setSelected(n.id);
          }}
          onEdgeClick={(_e, edge) => { setSelected(null); setSelectedEdge(edge.id); }}
          onPaneClick={(event) => {
            setSelected(null); setSelectedEdge(null); setCtxMenu(null);
            if (event.detail >= 2 && !editorReadOnly) {
              setPalettePosition(flowRef.current?.screenToFlowPosition({ x: event.clientX, y: event.clientY }));
              setPaletteOpen(true);
            }
          }}
          onNodeContextMenu={(e, n) => {
            e.preventDefault();
            if (editorReadOnly) return;
            if (n.id.startsWith("__group__")) { setOutlineOpen(true); return; }
            setSelected(n.id);
            setCtxMenu({ nodeId: n.id, x: e.clientX, y: e.clientY });
          }}
          onMoveStart={() => setCtxMenu(null)}
          nodeTypes={nodeTypes}
          nodesDraggable={!editorReadOnly}
          nodesConnectable={!editorReadOnly}
          edgesReconnectable={!editorReadOnly}
          edgesFocusable
          connectionRadius={32}
          reconnectRadius={36}
          fitView
          onlyRenderVisibleElements={nodes.length > 100}
          minZoom={0.2}
          proOptions={{ hideAttribution: true }}
          defaultEdgeOptions={{ animated: true, markerEnd: { type: MarkerType.ArrowClosed }, style: { strokeWidth: 2 } }}
          className="!bg-zinc-50 dark:!bg-zinc-950"
        >
          <Background variant={BackgroundVariant.Dots} gap={22} size={1.5} className="!text-zinc-300 dark:!text-zinc-700" />
          <Controls showInteractive={false} className="!bottom-6 !rounded-lg !shadow-md" />
          {nodes.length <= 200 && <MiniMap
            pannable
            zoomable
            nodeColor={(n) => NODE_TYPES[(n.data as FlowNodeData)?.def?.type]?.color ?? "#888"}
            className="!hidden !rounded-lg md:!block"
            maskColor="rgb(0 0 0 / 0.08)"
          />}
        </ReactFlow>

        {!editorReadOnly && (
          <button onClick={() => { setPalettePosition(undefined); setPaletteOpen(true); }} aria-label="ノードを追加" className="absolute bottom-6 right-4 z-10 grid min-h-11 min-w-11 place-items-center rounded-2xl bg-accent-600 p-3.5 text-xl text-white shadow-lg hover:bg-accent-700">
            <IconPlus />
          </button>
        )}

        {selectedNodes.length >= 2 && !editorReadOnly && (
          <div role="toolbar" aria-label="選択ノードの操作" className="absolute bottom-20 left-1/2 z-20 flex max-w-[calc(100%-2rem)] -translate-x-1/2 items-center gap-2 rounded-2xl border border-zinc-200 bg-white/95 p-1.5 pl-3 shadow-xl dark:border-zinc-700 dark:bg-zinc-900/95">
            <span className="text-xs text-zinc-500">{selectedNodes.length}件選択</span>
            <button type="button" onClick={createGroup} className="min-h-11 rounded-xl bg-accent-600 px-3 text-xs font-semibold text-white">グループ化</button>
          </div>
        )}

        {selectedEdge && !editorReadOnly && edges.some((edge) => edge.id === selectedEdge) && (
          <div
            role="toolbar"
            aria-label="接続線の操作"
            className="absolute bottom-20 left-1/2 z-20 flex max-w-[calc(100%-2rem)] -translate-x-1/2 items-center gap-2 rounded-2xl border border-zinc-200 bg-white/95 p-1.5 pl-3 shadow-xl backdrop-blur dark:border-zinc-700 dark:bg-zinc-900/95"
          >
            <span className="truncate text-xs text-zinc-500">端の丸をドラッグして付け替え</span>
            <button
              type="button"
              onClick={() => removeEdge(selectedEdge)}
              aria-label="選択した接続線を削除"
              className="grid h-11 w-11 shrink-0 place-items-center rounded-xl text-red-600 hover:bg-red-50 dark:text-red-400 dark:hover:bg-red-950/40"
            >
              <IconTrash />
            </button>
          </div>
        )}

        {/* 実行の様子をキャンバスと並べて見るための非モーダルパネル */}
        <div className="absolute right-3 top-3 z-10">
          <button
            onClick={() => setInfoOpen((value) => !value)}
            aria-pressed={infoOpen}
            className={`min-h-10 rounded-xl px-3 text-xs font-medium shadow-md ${
              infoOpen ? "bg-accent-600 text-white" : "bg-white text-zinc-700 dark:bg-zinc-800 dark:text-zinc-200"
            }`}
          >
            実行の様子
          </button>
        </div>

        {/* 右クリックコンテキストメニュー */}
        {ctxMenu && (
          <NodeContextMenu
            x={ctxMenu.x}
            y={ctxMenu.y}
            isTrigger={(nodes.find((n) => n.id === ctxMenu.nodeId)?.data as FlowNodeData | undefined)?.def.type === "trigger"}
            onClose={() => setCtxMenu(null)}
            onAction={(act) => {
              const id = ctxMenu.nodeId;
              setCtxMenu(null);
              if (act === "delete") removeNode(id);
              else if (act === "duplicate") duplicateNode(id);
              else if (act === "rotate") rotateNode(id);
              else if (act === "mirror") mirrorNode(id);
              else if (act === "config") setSelected(id);
            }}
          />
        )}

        {runOpen && (
          <RunSheet
            workflowId={workflowId}
            inputs={triggerInputs}
            dirty={dirty}
            readOnly={readOnly}
            onSave={save}
            onStatuses={applyStatuses}
            onClose={() => setRunOpen(false)}
          />
        )}
        {infoOpen && (
          <InfoPanel
            workflowId={workflowId}
            nodeNames={Object.fromEntries(
              nodes.map((n) => {
                const d = (n.data as FlowNodeData).def;
                return [n.id, { name: d.name || NODE_TYPES[d.type]?.label || n.id, type: d.type }];
              }),
            )}
            onStatuses={applyStatuses}
            onClose={() => setInfoOpen(false)}
          />
        )}
      </div>

      {paletteOpen && <NodePalette onAdd={(type) => addNode(type, palettePosition)} onSnippet={insertSnippet} onClose={() => { setPaletteOpen(false); setPalettePosition(undefined); }} />}

      {outlineOpen && <WorkflowOutline
        nodes={nodes.map((node) => {
          const def = (node.data as FlowNodeData).def;
          return { id: node.id, name: def.name || NODE_TYPES[def.type]?.label || node.id, type: def.type, disabled: def.disabled };
        })}
        groups={groups}
        readOnly={editorReadOnly}
        onFocus={focusNode}
        onToggleGroup={toggleGroup}
        onRenameGroup={renameGroup}
        onUngroup={ungroup}
        onClose={() => setOutlineOpen(false)}
      />}

      {selectedDef && (
        <NodeConfigSheet
          workflowId={workflowId}
          def={selectedDef}
          allDefs={nodes.map((n) => (n.data as FlowNodeData).def)}
          edgeList={edges.map((e) => ({ source: e.source, target: e.target }))}
          readOnly={editorReadOnly}
          onChange={(patch) => updateNodeDef(selectedDef.id, patch)}
          dirty={dirty}
          onSave={async () => { await save(); }}
          onDelete={selectedDef.type !== "trigger" ? () => removeNode(selectedDef.id) : undefined}
          onClose={() => setSelected(null)}
        />
      )}

      {testCasesOpen && (
        <TestCasesSheet workflowId={workflowId} inputs={triggerInputs} onClose={() => setTestCasesOpen(false)} />
      )}

      {executionsOpen && <ExecutionsSheet workflowId={workflowId} onClose={() => setExecutionsOpen(false)} />}
      {intelligenceOpen && <ProjectIntelligencePanel
        workflowId={workflowId}
        dirty={dirty}
        getRevision={() => revisionRef.current}
        onEnsureSaved={async () => dirty ? save() : true}
        onApplied={reloadFromServer}
        onClose={() => setIntelligenceOpen(false)}
      />}
    </div>
  );
}

// ---- ノードパレット（カテゴリ別 + スニペット） ----
function NodePalette({
  onAdd,
  onSnippet,
  onClose,
}: {
  onAdd: (type: string) => void;
  onSnippet: (s: Snippet) => void;
  onClose: () => void;
}) {
  const [snippets, setSnippets] = useState<Snippet[]>(loadSnippets());
  const [search, setSearch] = useState("");
  const [availableOnly, setAvailableOnly] = useState(true);
  const [favorites, setFavorites] = useState<string[]>(() => {
    try {
      const value = JSON.parse(localStorage.getItem("control-deck.workflow-node-favorites") || "[]");
      return Array.isArray(value) ? value.filter((item): item is string => typeof item === "string") : [];
    } catch {
      return [];
    }
  });
  const { data: backendMetadata } = useQuery({
    queryKey: ["workflow-node-catalog"],
    queryFn: () => api<NodeMetadata[]>("/workflows/node-catalog"),
    staleTime: Infinity,
  });
  const registered = useMemo(() => new Set(backendMetadata?.map((item) => item.type) ?? []), [backendMetadata]);
  const toggleFavorite = (type: string) => {
    const next = favorites.includes(type) ? favorites.filter((item) => item !== type) : [...favorites, type];
    setFavorites(next);
    try {
      localStorage.setItem("control-deck.workflow-node-favorites", JSON.stringify(next));
    } catch {
      // storageを無効化したブラウザでも、その画面内のお気に入り操作は維持する。
    }
  };
  const byCategory = useMemo(() => {
    const map: Record<string, [string, (typeof NODE_TYPES)[string], boolean][]> = {};
    const needle = search.trim().toLocaleLowerCase();
    for (const [type, meta] of Object.entries(NODE_TYPES)) {
      if (type === "trigger") continue;
      const available = registered.has(type);
      if (availableOnly && !available) continue;
      if (needle && !`${type} ${meta.label} ${meta.desc ?? ""} ${meta.category}`.toLocaleLowerCase().includes(needle)) continue;
      (map[meta.category] ??= []).push([type, meta, available]);
    }
    return map;
  }, [availableOnly, registered, search]);
  const favoriteEntries = useMemo(
    () => Object.values(byCategory).flat().filter(([type]) => favorites.includes(type)),
    [byCategory, favorites],
  );
  const visibleCount = Object.values(byCategory).reduce((total, entries) => total + entries.length, 0);
  const nodeCard = ([type, meta, available]: [string, (typeof NODE_TYPES)[string], boolean]) => (
    <div key={type} className={`flex items-center rounded-xl border ${available ? "border-zinc-200 dark:border-zinc-700" : "border-dashed border-zinc-200 opacity-60 dark:border-zinc-700"}`}>
      <button
        onClick={() => available && onAdd(type)}
        disabled={!available}
        title={meta.desc}
        className="flex min-h-14 min-w-0 flex-1 items-center gap-2 px-2 py-2 text-left hover:bg-accent-500/10 disabled:cursor-not-allowed"
      >
        <span className="grid h-7 w-7 shrink-0 place-items-center rounded-lg text-sm" style={{ backgroundColor: `${meta.color}1a`, color: meta.color }}>
          {meta.icon}
        </span>
        <span className="min-w-0">
          <span className="block truncate text-[13px] font-medium leading-tight">{meta.label}</span>
          <span className="block truncate text-[10px] text-zinc-400">{available ? (meta.desc || type) : "未導入・利用不可"}</span>
        </span>
      </button>
      <button
        type="button"
        onClick={() => toggleFavorite(type)}
        aria-label={`${meta.label}を${favorites.includes(type) ? "お気に入りから削除" : "お気に入りに追加"}`}
        className="mr-1 rounded-lg p-2 text-lg text-amber-500 hover:bg-zinc-100 dark:hover:bg-zinc-800"
      >
        {favorites.includes(type) ? "★" : "☆"}
      </button>
    </div>
  );

  return (
    <BottomSheet title="ノードを追加" onClose={onClose} wide>
      <div className="mb-4 space-y-2">
        <input
          value={search}
          onChange={(event) => setSearch(event.target.value)}
          aria-label="ノードを検索"
          placeholder="名前・type・説明・カテゴリを検索"
          className="w-full rounded-xl border border-zinc-300 bg-white px-3.5 py-2.5 text-sm dark:border-zinc-700 dark:bg-zinc-900"
        />
        <div className="flex flex-wrap items-center justify-between gap-2 text-xs text-zinc-500">
          <label className="flex items-center gap-2">
            <input type="checkbox" checked={availableOnly} onChange={(event) => setAvailableOnly(event.target.checked)} />
            利用可能なノードのみ
          </label>
          <span>{backendMetadata ? `${visibleCount}件` : "利用可能ノードを確認中..."}</span>
        </div>
      </div>
      {snippets.length > 0 && (
        <div className="mb-4">
          <p className="mb-1 px-1 text-xs font-medium text-accent-600 dark:text-accent-400">マイスニペット</p>
          <div className="grid grid-cols-2 gap-2">
            {snippets.map((s) => (
              <div key={s.id} className="flex items-center gap-1 rounded-xl border border-accent-200 bg-accent-50/40 dark:border-accent-800 dark:bg-accent-600/10">
                <button onClick={() => onSnippet(s)} className="min-w-0 flex-1 truncate px-3 py-2.5 text-left text-sm">
                  ⧉ {s.name}
                </button>
                <button
                  onClick={() => { deleteSnippet(s.id); setSnippets(loadSnippets()); }}
                  aria-label="削除"
                  className="px-2 text-zinc-400 hover:text-red-500"
                >
                  ×
                </button>
              </div>
            ))}
          </div>
        </div>
      )}
      {favoriteEntries.length > 0 && (
        <div className="mb-3">
          <p className="mb-1 px-1 text-xs font-medium text-amber-600 dark:text-amber-400">お気に入り</p>
          <div className="grid grid-cols-2 gap-1.5 lg:grid-cols-3">{favoriteEntries.map(nodeCard)}</div>
        </div>
      )}
      {CATEGORY_ORDER.filter((c) => byCategory[c]).map((category) => (
        <div key={category} className="mb-3">
          <p className="mb-1 px-1 text-xs font-medium text-zinc-400">{category}</p>
          <div className="grid grid-cols-2 gap-1.5 lg:grid-cols-3">{byCategory[category].map(nodeCard)}</div>
        </div>
      ))}
      {backendMetadata && visibleCount === 0 && (
        <p className="rounded-xl bg-zinc-50 p-4 text-center text-sm text-zinc-500 dark:bg-zinc-800/60">条件に一致するノードはありません</p>
      )}
    </BottomSheet>
  );
}

// ---- ノード設定フォーム ----

/** 対象ノードの上流ノード（データを参照できるノード）を逆向き BFS で求める */
function upstreamDefs(nodeId: string, defs: DefNode[], edgeList: { source: string; target: string }[]): DefNode[] {
  const byId = new Map(defs.map((d) => [d.id, d]));
  const seen = new Set<string>();
  const queue = edgeList.filter((e) => e.target === nodeId).map((e) => e.source);
  const result: DefNode[] = [];
  while (queue.length) {
    const id = queue.shift()!;
    if (seen.has(id)) continue;
    seen.add(id);
    const d = byId.get(id);
    if (d) result.push(d);
    queue.push(...edgeList.filter((e) => e.target === id).map((e) => e.source));
  }
  return result;
}

function NodeConfigSheet({
  workflowId,
  def,
  allDefs,
  edgeList,
  readOnly,
  dirty,
  onSave,
  onChange,
  onDelete,
  onClose,
}: {
  workflowId: number;
  def: DefNode;
  allDefs: DefNode[];
  edgeList: { source: string; target: string }[];
  readOnly: boolean;
  dirty: boolean;
  onSave: () => Promise<void>;
  onChange: (patch: Partial<DefNode>) => void;
  onDelete?: () => void;
  onClose: () => void;
}) {
  const [tab, setTab] = useState<"settings" | "input" | "output" | "run" | "error" | "details">("settings");
  const meta = NODE_TYPES[def.type];
  const { data: backendMetadata } = useQuery({
    queryKey: ["workflow-node-catalog"],
    queryFn: () => api<NodeMetadata[]>("/workflows/node-catalog"),
    staleTime: Infinity,
  });
  const nodeMetadata = backendMetadata?.find((item) => item.type === def.type);
  const { data: apps } = useQuery({
    queryKey: ["apps"],
    queryFn: () => api<ManagedApp[]>("/apps"),
    enabled: meta?.fields.some((f) => f.type === "app") ?? false,
  });
  const { data: workflowList } = useQuery({
    queryKey: ["workflows"],
    queryFn: () => api<{ id: number; name: string }[]>("/workflows"),
    enabled: meta?.fields.some((f) => f.type === "workflow") ?? false,
  });
  const config = def.config ?? {};
  const setConfig = (key: string, value: unknown) => onChange({ config: { ...config, [key]: value } });
  const applyRecommended = () => {
    if (!nodeMetadata) return;
    const next = { ...config };
    for (const [key, value] of Object.entries(nodeMetadata.initial_config ?? {})) {
      if (next[key] === undefined || next[key] === "" || next[key] === null) next[key] = structuredClone(value);
    }
    for (const [key, schema] of Object.entries(nodeMetadata.config_schema)) {
      if ((next[key] === undefined || next[key] === "" || next[key] === null) && schema.recommended !== undefined) {
        next[key] = structuredClone(schema.recommended);
      }
    }
    onChange({ config: next });
  };
  const insertAtCursor = (key: string, expression: string) => {
    const element = document.getElementById(`node-config-${def.id}-${key}`) as HTMLInputElement | HTMLTextAreaElement | null;
    const current = String(config[key] ?? "");
    const start = element?.selectionStart ?? current.length;
    const end = element?.selectionEnd ?? start;
    setConfig(key, `${current.slice(0, start)}${expression}${current.slice(end)}`);
    requestAnimationFrame(() => {
      const nextElement = document.getElementById(`node-config-${def.id}-${key}`) as HTMLInputElement | HTMLTextAreaElement | null;
      nextElement?.focus();
      nextElement?.setSelectionRange(start + expression.length, start + expression.length);
    });
  };

  // webhook トリガー: トークン未設定なら自動生成
  useEffect(() => {
    if (def.type === "trigger" && config.mode === "webhook" && !config.webhook_token && !readOnly) {
      const bytes = new Uint8Array(16);
      crypto.getRandomValues(bytes);
      setConfig("webhook_token", Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join(""));
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [def.type, config.mode]);
  const visibleFields = (meta?.fields ?? []).filter((field) => {
    if (!field.showIf) return true;
    const conditions = Array.isArray(field.showIf) ? field.showIf : [field.showIf];
    return conditions.every(({ key, value }) => String(config[key] ?? "") === value);
  });
  const upstream = useMemo(() => upstreamDefs(def.id, allDefs, edgeList), [def.id, allDefs, edgeList]);
  // 上流で定義された名前付き変数（出力変数名）
  const namedVars = useMemo(
    () => upstream.map((d) => String(d.config?.output_var ?? "").trim()).filter(Boolean),
    [upstream],
  );
  const { data: latestExecutions } = useQuery({
    queryKey: ["executions", workflowId],
    queryFn: () => api<Array<{ id: number }>>(`/workflow-executions?workflow_id=${workflowId}&limit=1`),
  });
  const latestExecutionId = latestExecutions?.[0]?.id;
  const { data: latestExecution } = useQuery({
    queryKey: ["execution", latestExecutionId],
    queryFn: () => api<{ context: Record<string, { output?: unknown; status: string; finished_at?: string; error?: string; error_context?: Record<string, unknown> }> }>(`/workflow-executions/${latestExecutionId}`),
    enabled: latestExecutionId !== undefined,
  });
  const lastEntry = latestExecution?.context[def.id];
  const lastErrorContext = lastEntry?.error_context
    ?? (lastEntry?.output as { error?: unknown } | undefined)?.error;

  const inspectorTabs = [
    ["settings", "設定"], ["input", "入力"], ["output", "出力"],
    ["run", "実行"], ["error", "エラー"], ["details", "詳細"],
  ] as const;

  return (
    <BottomSheet
      title={meta?.label ?? def.type}
      onClose={onClose}
      wide
      stable
      headerActions={onDelete && !readOnly ? (
        <button
          type="button"
          onClick={onDelete}
          aria-label="このノードを削除"
          title="このノードを削除"
          className="grid h-11 w-11 place-items-center rounded-xl text-red-600 hover:bg-red-50 dark:text-red-400 dark:hover:bg-red-950/40"
        >
          <IconTrash />
        </button>
      ) : undefined}
    >
      <div className="-mx-1 mb-3 flex gap-1 overflow-x-auto pb-1" role="tablist" aria-label="ノードインスペクタ">
        {inspectorTabs.map(([key, label]) => (
          <button key={key} type="button" role="tab" aria-selected={tab === key} onClick={() => setTab(key)} className={`shrink-0 rounded-lg px-2.5 py-1.5 text-xs font-medium ${tab === key ? "bg-accent-50 text-accent-700 dark:bg-accent-600/15 dark:text-accent-400" : "text-zinc-500 hover:bg-zinc-100 dark:hover:bg-zinc-800"}`}>{label}</button>
        ))}
      </div>
      {def.type.startsWith("addon.workflow:") && !nodeMetadata && (
        <div role="status" className="mb-3 rounded-xl border border-amber-300 bg-amber-50 p-3 text-xs text-amber-900 dark:border-amber-800 dark:bg-amber-950/40 dark:text-amber-200">
          このノードに必要な拡張機能が無効、未導入、または現在利用できません。設定と接続は保持されています。拡張機能を有効化して再確認してください。
        </div>
      )}
      {meta?.desc && <p className="mb-3 rounded-lg bg-zinc-50 px-3 py-2 text-xs text-zinc-500 dark:bg-zinc-800/60">{meta.desc}</p>}
      {nodeMetadata && (
        <div className="mb-3 flex flex-wrap items-center gap-1.5 text-[10px]">
          <span className={`rounded-full px-2 py-1 font-medium ${
            nodeMetadata.side_effect === "none" ? "bg-emerald-50 text-emerald-700 dark:bg-emerald-950/40 dark:text-emerald-400" :
            nodeMetadata.side_effect === "read" ? "bg-sky-50 text-sky-700 dark:bg-sky-950/40 dark:text-sky-400" :
            "bg-amber-50 text-amber-700 dark:bg-amber-950/40 dark:text-amber-400"
          }`}>副作用: {nodeMetadata.side_effect}</span>
          {nodeMetadata.capabilities.map((capability) => (
            <span key={capability} className="rounded-full bg-zinc-100 px-2 py-1 text-zinc-500 dark:bg-zinc-800 dark:text-zinc-400">{capability}</span>
          ))}
        </div>
      )}
      {tab === "settings" && <div className="space-y-4">
        {nodeMetadata && !readOnly && (
          <div data-recommended-settings className="flex items-start justify-between gap-3 rounded-xl border border-accent-700 bg-accent-600 p-3 text-white shadow-sm dark:border-accent-500 dark:bg-accent-700">
            <div className="min-w-0">
              <p className="text-xs font-semibold text-white">迷ったら推奨設定で開始</p>
              <p className="mt-1 text-[11px] leading-relaxed text-white/90">空欄だけを補完します。入力済みの値、URL、Secret、環境固有設定は変更しません。</p>
            </div>
            <button type="button" onClick={applyRecommended} className="min-h-11 shrink-0 rounded-xl border border-zinc-950 bg-zinc-950 px-3 text-xs font-semibold text-white shadow-sm hover:bg-zinc-800 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-white focus-visible:ring-offset-2 focus-visible:ring-offset-accent-600">推奨値を適用</button>
          </div>
        )}
        {nodeMetadata && (
          <details className="rounded-xl border border-zinc-200 p-3 dark:border-zinc-700">
            <summary className="cursor-pointer text-xs font-semibold text-zinc-700 dark:text-zinc-200">このノードの使い方・推奨理由・構成例</summary>
            <p className="mt-2 whitespace-pre-wrap text-xs leading-relaxed text-zinc-500">{nodeMetadata.ui_hints.help || nodeMetadata.description}</p>
            {nodeMetadata.ui_hints.quick_start && <p className="mt-2 rounded-lg bg-accent-50 p-2.5 text-xs leading-relaxed text-accent-800 dark:bg-accent-950/30 dark:text-accent-300"><strong>最短手順:</strong> {nodeMetadata.ui_hints.quick_start}</p>}
            {(nodeMetadata.ui_hints.examples ?? []).length > 0 && <p className="mt-2 text-[11px] text-zinc-400">具体的な設定例は「詳細」タブから確認・反映できます。</p>}
          </details>
        )}
        <Field label="表示名">
          <input value={def.name ?? ""} onChange={(e) => onChange({ name: e.target.value })} disabled={readOnly} className="w-full rounded-xl border border-zinc-300 bg-white px-3.5 py-2.5 text-sm dark:border-zinc-700 dark:bg-zinc-900" />
        </Field>
        {def.type !== "trigger" && <Field label="ノードの状態" hint="無効化すると設定と接続を残したまま実行をスキップします">
          <label className="flex min-h-11 items-center justify-between rounded-xl border border-zinc-300 px-3 dark:border-zinc-700">
            <span className="text-sm">{def.disabled ? "無効（スキップ）" : "有効"}</span>
            <input type="checkbox" aria-label="ノードを有効にする" checked={!def.disabled} disabled={readOnly} onChange={(event) => onChange({ disabled: !event.target.checked })} className="h-5 w-5" />
          </label>
        </Field>}
        {def.type === "llm.chat" && !readOnly && (
          <LlmEndpointDetect
            onPick={(base, model) => {
              const next = { ...config, base_url: base } as Record<string, unknown>;
              if (model) next.model = model;
              onChange({ config: next });
            }}
          />
        )}
        {visibleFields.map((f) => {
          const schema = nodeMetadata?.config_schema[f.key];
          return (
          <Field key={f.key} label={`${f.label}${schema?.required ? "（必須）" : ""}`} hint={f.hint}>
            <ConfigInput inputId={`node-config-${def.id}-${f.key}`} field={f} value={config[f.key]} disabled={readOnly} apps={apps} workflows={workflowList} scrapeUrl={String(config.url ?? "")} onChange={(v) => setConfig(f.key, v)} />
            {(schema?.recommended !== undefined || schema?.reason) && (
              <div className="mt-1.5 rounded-lg bg-zinc-50 px-2.5 py-2 text-[11px] leading-relaxed text-zinc-500 dark:bg-zinc-800/60">
                {schema.recommended !== undefined && <p><strong className="text-zinc-600 dark:text-zinc-300">推奨:</strong> <code className="break-all font-mono">{typeof schema.recommended === "string" ? schema.recommended : JSON.stringify(schema.recommended)}</code></p>}
                {schema.reason && <p className={schema.recommended !== undefined ? "mt-1" : ""}><strong className="text-zinc-600 dark:text-zinc-300">理由:</strong> {schema.reason}</p>}
              </div>
            )}
            {f.key === "json_schema" && !readOnly && (
              <div className="mt-1.5 flex flex-wrap gap-1.5">
                {JSON_SCHEMA_PRESETS.map((p) => (
                  <button
                    key={p.label}
                    type="button"
                    onClick={() => setConfig("json_schema", JSON.stringify(p.schema, null, 2))}
                    className="rounded-lg bg-zinc-100 px-2 py-1 text-xs text-zinc-600 hover:bg-zinc-200 dark:bg-zinc-800 dark:text-zinc-400"
                  >
                    {p.label}
                  </button>
                ))}
              </div>
            )}
            {!readOnly && (f.type === "text" || f.type === "textarea" || f.type === "code") && (
              <VarPicker
                upstream={upstream}
                namedVars={namedVars}
                directIds={new Set(edgeList.filter((edge) => edge.target === def.id).map((edge) => edge.source))}
                metadata={backendMetadata ?? []}
                executionContext={latestExecution?.context}
                expectedType={schema?.type}
                onInsert={(expr) => insertAtCursor(f.key, expr)}
              />
            )}
          </Field>
        )})}
        {def.type !== "trigger" && (
          <Field label="出力変数名（任意）" hint={"設定すると全後段から {{vars.名前.フィールド}} で参照できます"}>
            <input
              value={String(config.output_var ?? "")}
              onChange={(e) => setConfig("output_var", e.target.value.replace(/[^\w-]/g, ""))}
              disabled={readOnly}
              placeholder="result"
              className="w-full rounded-xl border border-zinc-300 bg-white px-3.5 py-2.5 font-mono text-xs dark:border-zinc-700 dark:bg-zinc-900"
            />
          </Field>
        )}
      </div>}
      {tab === "input" && (
        <div className="space-y-2">
          <p className="text-xs text-zinc-400">このノードへ到達できる上流変数と、直近実行の値です。</p>
          {upstream.length === 0 ? <p className="rounded-xl border border-dashed border-zinc-300 p-3 text-xs text-zinc-400 dark:border-zinc-700">上流ノードはありません。</p> : upstream.map((node) => {
            const entry = latestExecution?.context[node.id];
            return <div key={node.id} className="rounded-xl border border-zinc-200 p-3 dark:border-zinc-700"><div className="flex gap-2 text-xs"><strong className="min-w-0 flex-1 truncate">{node.name || NODE_TYPES[node.type]?.label || node.id}</strong><code className="text-[10px] text-zinc-400">{node.type}</code></div><p className="mt-1 font-mono text-[10px] text-zinc-400">{node.id} · {entry?.status || "未実行"}</p>{entry?.output !== undefined && <pre className="mt-2 max-h-36 overflow-auto whitespace-pre-wrap break-words rounded-lg bg-zinc-50 p-2 font-mono text-[10px] dark:bg-zinc-950">{JSON.stringify(entry.output, null, 2)}</pre>}</div>;
          })}
        </div>
      )}
      {tab === "output" && (
        <div className="space-y-3">
          <Field label="出力 schema"><pre className="max-h-52 overflow-auto whitespace-pre-wrap break-words rounded-xl bg-zinc-50 p-3 font-mono text-xs dark:bg-zinc-950">{JSON.stringify(nodeMetadata?.output_schema ?? Object.fromEntries((meta?.outputs ?? []).map((item) => [item.key, "unknown"])), null, 2)}</pre></Field>
          <Field label="直近実行値">{lastEntry?.output !== undefined ? <pre className="max-h-64 overflow-auto whitespace-pre-wrap break-words rounded-xl bg-zinc-50 p-3 font-mono text-xs dark:bg-zinc-950">{JSON.stringify(lastEntry.output, null, 2)}</pre> : <p className="rounded-xl border border-dashed border-zinc-300 p-3 text-xs text-zinc-400 dark:border-zinc-700">実行値はまだありません。</p>}</Field>
        </div>
      )}
      {tab === "run" && (
        <div className="space-y-3">
          {def.type !== "trigger" && def.type !== "control.loop" && def.type !== "human.approval" && def.type !== "human.form" && !readOnly ? (
            <NodeTestRunner
              workflowId={workflowId}
              nodeId={def.id}
              type={def.type}
              config={config}
              latestExecutionId={latestExecutionId}
              latestOutput={lastEntry?.output}
              dirty={dirty}
              onSave={onSave}
            />
          ) : <p className="text-xs text-zinc-400">このノードは単体previewの対象外です。</p>}
        </div>
      )}
      {tab === "error" && (def.type === "trigger" ? <p className="text-xs text-zinc-400">トリガーにはノード単位のエラー処理設定はありません。</p> : (
        <div className="space-y-3">
          <ControlSection config={config} readOnly={readOnly} setConfig={setConfig} />
          {lastErrorContext !== undefined && lastErrorContext !== null && (
            <Field label="直近の Error Context" hint="secret・Authorization・API keyは保存前に伏せ字化されます">
              <pre className="max-h-64 overflow-auto whitespace-pre-wrap break-words rounded-xl bg-red-50 p-3 font-mono text-[10px] text-red-800 dark:bg-red-950/30 dark:text-red-200">{JSON.stringify(lastErrorContext, null, 2)}</pre>
            </Field>
          )}
        </div>
      ))}
      {tab === "details" && (
        <div className="space-y-3 text-xs">
          {nodeMetadata && (
            <section className="rounded-xl border border-zinc-200 p-3 dark:border-zinc-700">
              <h3 className="font-semibold text-zinc-700 dark:text-zinc-200">使い方と構成例</h3>
              {nodeMetadata.ui_hints.help && <p className="mt-2 whitespace-pre-wrap leading-relaxed text-zinc-500">{nodeMetadata.ui_hints.help}</p>}
              {nodeMetadata.ui_hints.quick_start && <p className="mt-2 rounded-lg bg-accent-50 p-2.5 leading-relaxed text-accent-800 dark:bg-accent-950/30 dark:text-accent-300"><strong>最短手順:</strong> {nodeMetadata.ui_hints.quick_start}</p>}
              {(nodeMetadata.ui_hints.examples ?? []).map((example) => (
                <div key={example.title} className="mt-2 rounded-lg bg-zinc-50 p-2.5 dark:bg-zinc-950">
                  <p className="font-medium">{example.title}</p>
                  <pre className="mt-1 overflow-auto whitespace-pre-wrap break-words font-mono text-[10px] text-zinc-500">{JSON.stringify(example.config, null, 2)}</pre>
                  {!readOnly && <button type="button" onClick={() => onChange({ config: { ...config, ...example.config } })} className="mt-2 min-h-9 rounded-lg border border-zinc-300 px-2.5 text-[11px] font-medium dark:border-zinc-700">この例を設定へ反映</button>}
                </div>
              ))}
            </section>
          )}
          <dl className="grid grid-cols-[7rem_1fr] gap-x-2 gap-y-2 rounded-xl border border-zinc-200 p-3 dark:border-zinc-700"><dt className="text-zinc-400">node ID</dt><dd className="break-all font-mono">{def.id}</dd><dt className="text-zinc-400">type</dt><dd className="font-mono">{def.type}</dd><dt className="text-zinc-400">version</dt><dd className="num">{nodeMetadata?.version ?? 1}</dd><dt className="text-zinc-400">side effect</dt><dd>{nodeMetadata?.side_effect ?? "unknown"}</dd><dt className="text-zinc-400">capabilities</dt><dd>{nodeMetadata?.capabilities.join(", ") || "なし"}</dd></dl>
          <Field label="JSON 設定"><pre className="max-h-64 overflow-auto whitespace-pre-wrap break-words rounded-xl bg-zinc-50 p-3 font-mono text-xs dark:bg-zinc-950">{JSON.stringify(def, null, 2)}</pre></Field>
          <p className="text-zinc-400">参照式: <code className="font-mono">{"{{"}{def.id}.フィールド{"}}"}</code></p>
        </div>
      )}
    </BottomSheet>
  );
}

/** 実行制御（全ノード共通）: リトライ / 失敗時の挙動 / 承認 / 合流 */
function ControlSection({
  config,
  readOnly,
  setConfig,
}: {
  config: Record<string, unknown>;
  readOnly: boolean;
  setConfig: (key: string, value: unknown) => void;
}) {
  const active =
    Number(config.retry_count) > 0 || !!config.require_approval ||
    Number(config.node_timeout) > 0 || (config.on_error && config.on_error !== "stop") || config.join === "all";
  const [open, setOpen] = useState(false);
  const cls = "w-full rounded-xl border border-zinc-300 bg-white px-3 py-2 text-sm dark:border-zinc-700 dark:bg-zinc-900";
  return (
    <div className="rounded-xl border border-zinc-200 dark:border-zinc-700">
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        className="flex w-full items-center justify-between px-3.5 py-2.5 text-xs font-medium text-zinc-600 dark:text-zinc-300"
      >
        <span>⚙ 実行制御（リトライ・失敗時・承認・合流）</span>
        <span className="text-zinc-400">{active && !open ? "設定あり " : ""}{open ? "▾" : "▸"}</span>
      </button>
      {open && (
        <div className="space-y-3 border-t border-zinc-200 px-3.5 py-3 dark:border-zinc-700">
          <div className="grid grid-cols-2 gap-2">
            <Field label="リトライ回数（0-5）">
              <input type="number" min={0} max={5} value={String(config.retry_count ?? 0)} disabled={readOnly}
                onChange={(e) => setConfig("retry_count", Math.max(0, Math.min(5, Number(e.target.value) || 0)))} className={cls} />
            </Field>
            <Field label="リトライ間隔（秒）">
              <input type="number" min={0} value={String(config.retry_wait ?? 5)} disabled={readOnly}
                onChange={(e) => setConfig("retry_wait", Number(e.target.value) || 0)} className={cls} />
            </Field>
          </div>
          <Field label="ノードのtimeout（秒）" hint="空欄はノード種別ごとの安全な既定値。0.1〜ワークフロー上限へ制限されます">
            <input type="number" min={0.1} step={0.1} value={String(config.node_timeout ?? "")} disabled={readOnly}
              placeholder="既定値を使用"
              onChange={(e) => setConfig("node_timeout", e.target.value === "" ? undefined : Math.max(0.1, Number(e.target.value) || 0.1))} className={cls} />
          </Field>
          <Field label="失敗したとき" hint={config.on_error === "branch" ? "ノード下部の赤い「失敗」と橙の「時間切れ」を個別に接続できます。時間切れ未接続時は失敗経路へ合流します" : undefined}>
            <select value={String(config.on_error ?? "stop")} disabled={readOnly}
              onChange={(e) => setConfig("on_error", e.target.value)} className={cls}>
              <option value="stop">フロー全体を停止（既定）</option>
              <option value="continue">無視して次へ進む</option>
              <option value="branch">「失敗時」の枝へ分岐</option>
            </select>
          </Field>
          <label className="flex items-center justify-between rounded-xl border border-zinc-200 px-3 py-2.5 dark:border-zinc-700">
            <span className="text-xs">✋ 実行前に承認を求める<span className="block text-[10px] text-zinc-400">情報パネルから承認/却下するまで一時停止します</span></span>
            <input type="checkbox" checked={!!config.require_approval} disabled={readOnly}
              onChange={(e) => setConfig("require_approval", e.target.checked || undefined)} className="h-4 w-4" />
          </label>
          <label className="flex items-center justify-between rounded-xl border border-zinc-200 px-3 py-2.5 dark:border-zinc-700">
            <span className="text-xs">⇥ 全入力を待って合流<span className="block text-[10px] text-zinc-400">複数の枝が全て終わってから 1 回だけ実行します（並列の待ち合わせ）</span></span>
            <input type="checkbox" checked={config.join === "all"} disabled={readOnly}
              onChange={(e) => setConfig("join", e.target.checked ? "all" : undefined)} className="h-4 w-4" />
          </label>
        </div>
      )}
    </div>
  );
}

/** ノード単体テスト: 安全preview、cache入力、固定データ、途中再開を同じ場所で扱う。 */
function NodeTestRunner({
  workflowId, nodeId, type, config, latestExecutionId, latestOutput, dirty, onSave,
}: {
  workflowId: number;
  nodeId: string;
  type: string;
  config: Record<string, unknown>;
  latestExecutionId?: number;
  latestOutput?: unknown;
  dirty: boolean;
  onSave: () => Promise<void>;
}) {
  const qc = useQueryClient();
  const show = useToasts((state) => state.show);
  const [result, setResult] = useState<Record<string, unknown> | null>(null);
  const [testedOutput, setTestedOutput] = useState<{ value: unknown; sourceExecutionId: number | null } | null>(null);
  const [busy, setBusy] = useState(false);
  const [inputMode, setInputMode] = useState<"latest_success" | "execution" | "manual" | "pinned">("latest_success");
  const [manualText, setManualText] = useState("{}");
  const [versionMode, setVersionMode] = useState<"current" | "historical">("current");
  const { data: pins } = useQuery({
    queryKey: ["workflow-pinned-data", workflowId],
    queryFn: () => api<PinnedData[]>(`/workflows/${workflowId}/pinned-data`),
  });
  const pin = pins?.find((item) => item.node_id === nodeId);
  const pinnableOutput = testedOutput?.value ?? latestOutput;
  const pinSourceExecutionId = testedOutput ? testedOutput.sourceExecutionId : latestExecutionId;

  const safePreview = async () => {
    setBusy(true);
    setResult(null);
    try {
      setResult(await api("/workflows/test-node", { method: "POST", json: { type, config, dry_run: true } }));
    } catch (e) {
      setResult({ ok: false, error: e instanceof Error ? e.message : "失敗しました" });
    } finally {
      setBusy(false);
    }
  };

  const nodeTest = async () => {
    let manualContext: Record<string, unknown> = {};
    if (inputMode === "manual") {
      try {
        const parsed: unknown = JSON.parse(manualText);
        if (!parsed || Array.isArray(parsed) || typeof parsed !== "object") throw new Error();
        manualContext = parsed as Record<string, unknown>;
      } catch {
        show("手動入力はJSON objectで指定してください", "error");
        return;
      }
    }
    setBusy(true);
    setResult(null);
    try {
      const response = await api<Record<string, unknown>>(`/workflows/${workflowId}/nodes/${encodeURIComponent(nodeId)}/test`, {
        method: "POST",
        json: {
          input_mode: inputMode,
          execution_id: inputMode === "execution" ? latestExecutionId : undefined,
          manual_context: manualContext,
          config_override: config,
        },
      });
      setResult(response);
      if (response.ok && "output" in response) {
        setTestedOutput({
          value: response.output,
          sourceExecutionId: typeof response.source_execution_id === "number" ? response.source_execution_id : null,
        });
      }
    } catch (error) {
      setResult({ ok: false, error: error instanceof Error ? error.message : "単体実行に失敗しました" });
    } finally {
      setBusy(false);
    }
  };

  const runGraph = async (kind: "to" | "from") => {
    if (dirty) await onSave();
    setBusy(true);
    try {
      const path = kind === "to"
        ? `/workflows/${workflowId}/nodes/${encodeURIComponent(nodeId)}/run-to`
        : `/workflows/${workflowId}/executions/${latestExecutionId}/resume-from/${encodeURIComponent(nodeId)}`;
      const json = kind === "to" ? {} : { version_mode: versionMode };
      const response = await api<{ execution_id: number }>(path, { method: "POST", json });
      await qc.invalidateQueries({ queryKey: ["executions", workflowId] });
      show(`${kind === "to" ? "このノードまで" : "このノードから"}実行を開始しました（#${response.execution_id}）`);
    } catch (error) {
      show(error instanceof Error ? error.message : "部分実行に失敗しました", "error");
    } finally {
      setBusy(false);
    }
  };

  const togglePin = async () => {
    setBusy(true);
    try {
      if (pin) {
        await api(`/workflows/${workflowId}/nodes/${encodeURIComponent(nodeId)}/pinned-data`, { method: "DELETE" });
        show("固定データを解除しました");
      } else {
        await api(`/workflows/${workflowId}/nodes/${encodeURIComponent(nodeId)}/pinned-data`, {
          method: "PUT", json: { output: pinnableOutput, source_execution_id: pinSourceExecutionId },
        });
        show("ノード出力を固定しました");
        setInputMode("pinned");
      }
      await qc.invalidateQueries({ queryKey: ["workflow-pinned-data", workflowId] });
    } catch (error) {
      show(error instanceof Error ? error.message : "固定データの更新に失敗しました", "error");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="space-y-3">
      <button
        type="button"
        onClick={safePreview}
        disabled={busy}
        className="w-full rounded-xl bg-zinc-100 py-2 text-xs font-medium text-zinc-700 hover:bg-zinc-200 disabled:opacity-50 dark:bg-zinc-800 dark:text-zinc-300"
      >
        {busy ? "確認中..." : "🛡 このノードを安全プレビュー"}
      </button>
      <p className="mt-1 text-[10px] text-zinc-400">executor・外部通信・書き込み・secret復号は行いません</p>
      <div className="rounded-xl border border-zinc-200 p-3 dark:border-zinc-700">
        <Field label="単体実行に使う入力">
          <select value={inputMode} onChange={(event) => setInputMode(event.target.value as typeof inputMode)} className="w-full rounded-xl border border-zinc-300 bg-white px-3 py-2 text-xs dark:border-zinc-700 dark:bg-zinc-900">
            <option value="latest_success">最新の成功実行</option>
            <option value="execution" disabled={!latestExecutionId}>直近の実行 #{latestExecutionId ?? "なし"}</option>
            <option value="manual">手動JSON入力</option>
            <option value="pinned" disabled={!pin}>固定データ{pin ? ` #${pin.id}` : "（なし）"}</option>
          </select>
        </Field>
        {inputMode === "manual" && (
          <textarea aria-label="単体実行の手動JSON入力" value={manualText} onChange={(event) => setManualText(event.target.value)} rows={5} spellCheck={false} className="mt-2 w-full rounded-xl border border-zinc-300 bg-white p-3 font-mono text-xs dark:border-zinc-700 dark:bg-zinc-900" />
        )}
        <button type="button" onClick={nodeTest} disabled={busy || (inputMode === "execution" && !latestExecutionId) || (inputMode === "pinned" && !pin)} className="mt-2 min-h-11 w-full rounded-xl bg-accent-600 px-3 text-xs font-semibold text-white disabled:opacity-50">
          {busy ? "実行中…" : inputMode === "manual" ? "編集した入力でこのノードだけ実行" : "このノードだけ実行"}
        </button>
      </div>
      <div className="grid grid-cols-2 gap-2">
        <button type="button" onClick={() => void runGraph("to")} disabled={busy} className="min-h-11 rounded-xl border border-zinc-300 px-2 text-xs font-medium dark:border-zinc-700">このノードまで実行</button>
        <button type="button" onClick={togglePin} disabled={busy || (!pin && pinnableOutput === undefined)} className="min-h-11 rounded-xl border border-zinc-300 px-2 text-xs font-medium disabled:opacity-50 dark:border-zinc-700">{pin ? "📌 固定を解除" : "出力を固定"}</button>
      </div>
      <div className="rounded-xl border border-zinc-200 p-3 dark:border-zinc-700">
        <Field label="途中から再実行する定義">
          <select value={versionMode} onChange={(event) => setVersionMode(event.target.value as typeof versionMode)} className="w-full rounded-xl border border-zinc-300 bg-white px-3 py-2 text-xs dark:border-zinc-700 dark:bg-zinc-900">
            <option value="current">現在のフロー</option>
            <option value="historical">当時のフロー</option>
          </select>
        </Field>
        <button type="button" onClick={() => void runGraph("from")} disabled={busy || !latestExecutionId} className="mt-2 min-h-11 w-full rounded-xl border border-accent-300 px-3 text-xs font-semibold text-accent-700 disabled:opacity-50 dark:border-accent-700 dark:text-accent-300">このノードから再実行</button>
        <p className="mt-1 text-[10px] text-zinc-400">上流は実行 #{latestExecutionId ?? "-"} の保存済み入力を使い、このノード以降だけを再計算します。</p>
      </div>
      {result && (
        <div className={`mt-1.5 rounded-xl border p-2.5 ${result.ok ? "border-emerald-300 dark:border-emerald-800" : "border-red-300 dark:border-red-800"}`}>
          <p className={`text-xs font-medium ${result.ok ? "text-emerald-600 dark:text-emerald-400" : "text-red-600 dark:text-red-400"}`}>
            {result.ok ? "✓ 実行可能な設定" : "✗ 設定を確認してください"}
          </p>
          {typeof result.error === "string" && <p className="mt-1 text-[11px] text-red-500">{result.error}</p>}
          <pre className="mt-1 max-h-48 overflow-auto rounded bg-zinc-50 p-2 font-mono text-[10px] dark:bg-zinc-950">{JSON.stringify(result, null, 1)}</pre>
        </div>
      )}
    </div>
  );
}

/** 変数ピッカー: 上流ノードの出力から選んで {{id.key}} を挿入する */
function VarPicker({
  upstream,
  namedVars,
  directIds,
  metadata,
  executionContext,
  expectedType,
  onInsert,
}: {
  upstream: DefNode[];
  namedVars: string[];
  directIds: Set<string>;
  metadata: NodeMetadata[];
  executionContext?: Record<string, { output?: unknown; status: string }>;
  expectedType?: string;
  onInsert: (expr: string) => void;
}) {
  const [open, setOpen] = useState(false);
  const [search, setSearch] = useState("");
  if (upstream.length === 0 && namedVars.length === 0) return null;
  const normalizedSearch = search.trim().toLocaleLowerCase();
  const renderNode = (d: DefNode) => {
    const m = NODE_TYPES[d.type];
    const nodeMeta = metadata.find((item) => item.type === d.type);
    // トリガーは定義済み入力フィールドも変数として提示
    const extra: { key: string; label: string; type?: string }[] =
      d.type === "trigger"
        ? ((d.config?.inputs as TriggerInputDef[] | undefined) ?? []).map((i) => ({ key: i.key, label: i.label || i.key, type: i.type }))
        : [];
    const scrapeOuts: { key: string; label: string; type?: string }[] =
      d.type === "web.scrape"
        ? ((d.config?.extractors as ExtractorDef[] | undefined) ?? [])
            .filter((x) => x.name)
            .map((x) => ({ key: x.name, label: x.name, type: "string" }))
        : [];
    const errorOuts: { key: string; label: string; type?: string }[] =
      d.config?.on_error === "branch"
        ? [
            { key: "error.message", label: "error.message", type: "string" },
            { key: "error.code", label: "error.code", type: "string" },
            { key: "error.retryable", label: "error.retryable", type: "boolean" },
            { key: "error.attempt", label: "error.attempt", type: "integer" },
            { key: "error.timestamp", label: "error.timestamp", type: "datetime" },
            { key: "error.input_summary", label: "error.input_summary", type: "object" },
          ]
        : [];
    const catalogOuts = Object.entries(nodeMeta?.output_schema ?? {}).map(([key, type]) => ({
      key, label: m?.outputs?.find((item) => item.key === key)?.label ?? key, type,
    }));
    const known = new Set(catalogOuts.map((item) => item.key));
    const legacyOuts = (m?.outputs ?? []).filter((item) => !known.has(item.key)).map((item) => ({ ...item, type: "any" }));
    const outs = [...catalogOuts, ...legacyOuts, ...scrapeOuts, ...extra, ...errorOuts].filter((output) => {
      if (!normalizedSearch) return true;
      return `${d.name ?? ""} ${d.id} ${d.type} ${output.key} ${output.label} ${output.type ?? ""}`.toLocaleLowerCase().includes(normalizedSearch);
    });
    if (outs.length === 0) return null;
    const outputValue = executionContext?.[d.id]?.output;
    return (
      <div key={d.id}>
        <p className="mb-1 flex items-center gap-1.5 text-[11px] font-medium text-zinc-500">
          <span style={{ color: m?.color }}>{m?.icon}</span>
          <span className="min-w-0 truncate">{d.name || m?.label}</span> <code className="font-mono text-[10px] text-zinc-400">{d.id}</code>
        </p>
        <div className="space-y-1">
          {outs.map((o) => {
            const sample = o.key.includes(".")
              ? undefined
              : outputValue && typeof outputValue === "object" ? (outputValue as Record<string, unknown>)[o.key] : undefined;
            return (
              <button
                key={o.key}
                type="button"
                onClick={() => onInsert(`{{${d.id}.${o.key}}}`)}
                title={`{{${d.id}.${o.key}}}`}
                className="flex min-h-10 w-full items-center gap-2 rounded-lg bg-zinc-50 px-2.5 text-left hover:bg-accent-100 dark:bg-zinc-800 dark:hover:bg-accent-950/40"
              >
                <span className="min-w-0 flex-1">
                  <span className="block truncate font-mono text-[11px] text-zinc-700 dark:text-zinc-200">{o.label}</span>
                  <span className="block truncate font-mono text-[9px] text-zinc-400">{`{{${d.id}.${o.key}}}`}{sample !== undefined ? ` · ${JSON.stringify(sample).slice(0, 80)}` : ""}</span>
                </span>
                <span className={`shrink-0 rounded px-1.5 py-0.5 font-mono text-[9px] ${expectedType && o.type && expectedType !== "string" && expectedType !== o.type && o.type !== "any" ? "bg-amber-100 text-amber-700 dark:bg-amber-950 dark:text-amber-300" : "bg-zinc-200 text-zinc-500 dark:bg-zinc-700 dark:text-zinc-300"}`}>{o.type ?? "any"}</span>
              </button>
            );
          })}
        </div>
      </div>
    );
  };
  const direct = upstream.filter((node) => directIds.has(node.id));
  const other = upstream.filter((node) => !directIds.has(node.id));
  return (
    <div className="mt-1">
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        className="text-xs font-medium text-accent-600 dark:text-accent-400"
      >
        {open ? "▾ 変数を挿入" : "▸ 変数を挿入（前段ノードの出力から選択）"}
      </button>
      {open && (
        <div className="mt-1.5 rounded-xl border border-zinc-200 p-2.5 dark:border-zinc-700">
          <input value={search} onChange={(event) => setSearch(event.target.value)} placeholder="ノード名・変数名・型で検索" aria-label="上流変数を検索" className="mb-2 min-h-11 w-full rounded-lg border border-zinc-300 bg-white px-3 text-xs dark:border-zinc-700 dark:bg-zinc-900" />
          <div className="max-h-72 space-y-3 overflow-y-auto overscroll-contain pr-1">
            {direct.length > 0 && <section><p className="mb-1.5 text-[10px] font-semibold uppercase tracking-wide text-accent-600">直前ノード</p><div className="space-y-2">{direct.map(renderNode)}</div></section>}
            {other.length > 0 && <section><p className="mb-1.5 text-[10px] font-semibold uppercase tracking-wide text-zinc-400">その他の上流ノード</p><div className="space-y-2">{other.map(renderNode)}</div></section>}
          {namedVars.length > 0 && (
            <div>
              <p className="mb-1 text-[11px] font-medium text-zinc-500">名前付き変数</p>
              <div className="flex flex-wrap gap-1">
                {namedVars.map((v) => (
                  <button
                    key={v}
                    type="button"
                    onClick={() => onInsert(`{{vars.${v}}}`)}
                    className="rounded-md bg-amber-50 px-1.5 py-0.5 font-mono text-[11px] text-amber-700 hover:bg-amber-100 dark:bg-amber-950/50 dark:text-amber-400"
                  >
                    vars.{v}
                  </button>
                ))}
              </div>
            </div>
          )}
          </div>
        </div>
      )}
    </div>
  );
}

/** 稼働中の OpenAI 互換サーバー検出（LLM ノード用） */
function LlmEndpointDetect({ onPick }: { onPick: (baseUrl: string, model?: string) => void }) {
  const [results, setResults] = useState<{ base_url: string; models: string[] }[] | null>(null);
  const [busy, setBusy] = useState(false);
  const detect = async () => {
    setBusy(true);
    try {
      setResults(await api<{ base_url: string; models: string[] }[]>("/workflows/llm-endpoints"));
    } catch {
      setResults([]);
    } finally {
      setBusy(false);
    }
  };
  return (
    <div className="rounded-xl bg-zinc-50 p-3 dark:bg-zinc-800/60">
      <div className="flex items-center justify-between">
        <span className="text-xs text-zinc-500">稼働中の LLM サーバー</span>
        <button type="button" onClick={detect} disabled={busy} className="rounded-lg bg-white px-2.5 py-1 text-xs font-medium text-accent-600 shadow-sm disabled:opacity-40 dark:bg-zinc-900 dark:text-accent-400">
          {busy ? "検出中..." : "検出"}
        </button>
      </div>
      {results !== null && (
        results.length === 0 ? (
          <p className="mt-1.5 text-xs text-zinc-400">見つかりませんでした（llama.cpp / LM Studio 等の稼働を確認）</p>
        ) : (
          <div className="mt-1.5 space-y-1.5">
            {results.map((r) => (
              <div key={r.base_url}>
                <button type="button" onClick={() => onPick(r.base_url)} className="font-mono text-xs font-medium text-accent-600 hover:underline dark:text-accent-400">
                  {r.base_url}
                </button>
                <div className="mt-0.5 flex flex-wrap gap-1">
                  {r.models.slice(0, 8).map((mo) => (
                    <button key={mo} type="button" onClick={() => onPick(r.base_url, mo)} className="rounded-md bg-white px-1.5 py-0.5 font-mono text-[11px] text-zinc-600 shadow-sm hover:text-accent-700 dark:bg-zinc-900 dark:text-zinc-300">
                      {mo}
                    </button>
                  ))}
                </div>
              </div>
            ))}
          </div>
        )
      )}
    </div>
  );
}

interface WorkflowSkill { id: string; name: string; enabled?: boolean; installed?: boolean; grants?: { scope?: string[] } }

/** LLM ノードへ差し込むスキルの選択（許可の範囲に Workflow があり、有効なものだけ。選んだ id の配列を持つ）。 */
function SkillsField({ inputId, value, disabled, onChange }: { inputId?: string; value: unknown; disabled: boolean; onChange: (v: unknown) => void }) {
  const { data } = useQuery({ queryKey: ["skills"], queryFn: () => api<{ items: WorkflowSkill[] }>("/skills") });
  const chosen = Array.isArray(value) ? (value as string[]) : typeof value === "string" && value ? value.split(",").map((v) => v.trim()) : [];
  const usable = (data?.items ?? []).filter((s) => s.installed && s.enabled && s.grants?.scope?.includes("workflow"));
  const missing = chosen.filter((id) => !usable.some((s) => s.id === id));
  const toggle = (id: string) => onChange(chosen.includes(id) ? chosen.filter((c) => c !== id) : [...chosen, id]);
  if (!usable.length && !missing.length) {
    return <p id={inputId} data-workflow-skills className="rounded-xl border border-dashed border-zinc-300 px-3 py-2 text-xs text-zinc-500 dark:border-zinc-700">使えるスキルがありません（設定 → スキルの「渡す範囲」で Workflow を選ぶ）</p>;
  }
  return (
    <div id={inputId} data-workflow-skills className="flex flex-col gap-1 rounded-xl border border-zinc-300 px-3 py-1.5 dark:border-zinc-700">
      {usable.map((s) => (
        <label key={s.id} className="flex min-h-9 items-center gap-2 text-sm">
          <input type="checkbox" aria-label={s.name} checked={chosen.includes(s.id)} disabled={disabled} onChange={() => toggle(s.id)} />{s.name}
        </label>
      ))}
      {missing.map((id) => (
        <label key={id} className="flex min-h-9 items-center gap-2 text-sm text-red-600">
          <input type="checkbox" checked disabled={disabled} onChange={() => toggle(id)} />{id}（使えません。外すか、許可の範囲を確かめてください）
        </label>
      ))}
    </div>
  );
}

/** 動かす機械の選択（設定に従う・この機械・登録した機械）。選べない機械は理由つき。値は機械の id。 */
function MachineField({ inputId, label, value, disabled, className, onChange }: { inputId?: string; label: string; value: string; disabled: boolean; className: string; onChange: (v: unknown) => void }) {
  const { data } = useWorkPlacement();
  const run = data?.kinds.find((k) => k.kind === "run");
  const choices = data?.machines.map((m) => ({ id: m.id, name: m.here ? `この機械（${m.name}）` : m.name, reason: run?.choices.find((c) => c.machine === m.id)?.reason ?? "" })) ?? [];
  const reason = choices.find((c) => c.id === value)?.reason;
  return (
    <>
      <select id={inputId} aria-label={label} value={value} disabled={disabled} onChange={(e) => onChange(e.target.value)} className={className}>
        <option value="">設定に従う</option>
        {choices.map((c) => <option key={c.id} value={c.id} disabled={c.reason !== "" && c.id !== value}>{c.name}{c.reason && `（選べません: ${c.reason}）`}</option>)}
        {value && data && !choices.some((c) => c.id === value) && <option value={value}>{value}（登録がありません）</option>}
      </select>
      {reason && <p className="mt-1 text-xs text-amber-800 dark:text-amber-300">いまは動かせません: {reason}</p>}
    </>
  );
}

function ConfigInput({
  inputId, field, value, disabled, apps, workflows, scrapeUrl, onChange,
}: {
  inputId?: string;
  field: FieldDef;
  value: unknown;
  disabled: boolean;
  apps?: ManagedApp[];
  workflows?: { id: number; name: string }[];
  scrapeUrl?: string;
  onChange: (v: unknown) => void;
}) {
  const cls = "w-full rounded-xl border border-zinc-300 bg-white px-3.5 py-2.5 text-sm dark:border-zinc-700 dark:bg-zinc-900";
  if (field.type === "inputs") {
    return <TriggerInputsEditor value={(value as TriggerInputDef[]) ?? []} disabled={disabled} onChange={onChange} />;
  }
  if (field.type === "workflow") {
    return (
      <select id={inputId} aria-label={field.label} value={String(value ?? "")} onChange={(e) => onChange(e.target.value ? Number(e.target.value) : null)} disabled={disabled} className={cls}>
        <option value="">選択してください</option>
        {workflows?.map((w) => <option key={w.id} value={w.id}>{w.name}</option>)}
      </select>
    );
  }
  if (field.type === "machine") {
    return <MachineField inputId={inputId} label={field.label} value={String(value ?? "")} disabled={disabled} className={cls} onChange={onChange} />;
  }
  if (field.type === "skills") {
    return <SkillsField inputId={inputId} value={value} disabled={disabled} onChange={onChange} />;
  }
  if (field.type === "extractors") {
    return <ExtractorsField value={(value as ExtractorDef[]) ?? []} url={scrapeUrl ?? ""} disabled={disabled} onChange={onChange} />;
  }
  if (field.type === "select") {
    return (
      <select id={inputId} aria-label={field.label} value={String(value ?? field.options?.[0]?.value ?? "")} onChange={(e) => onChange(e.target.value)} disabled={disabled} className={cls}>
        {field.options?.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
      </select>
    );
  }
  if (field.type === "checkbox") {
    return <label className="flex min-h-11 items-center justify-between rounded-xl border border-zinc-300 px-3 dark:border-zinc-700"><span className="text-xs text-zinc-500">{value ? "有効" : "無効"}</span><input id={inputId} aria-label={field.label} type="checkbox" checked={Boolean(value)} disabled={disabled} onChange={(e) => onChange(e.target.checked)} className="h-5 w-5" /></label>;
  }
  if (field.type === "app") {
    return (
      <select id={inputId} aria-label={field.label} value={String(value ?? "")} onChange={(e) => onChange(e.target.value ? Number(e.target.value) : null)} disabled={disabled} className={cls}>
        <option value="">選択してください</option>
        {apps?.map((a) => <option key={a.id} value={a.id}>{a.name}</option>)}
      </select>
    );
  }
  if (field.type === "textarea" || field.type === "code") {
    const structuredCode = field.type === "code" && ["payload", "items", "input_json"].includes(field.key);
    const displayValue = structuredCode && value !== null && typeof value === "object"
      ? JSON.stringify(value, null, 2)
      : String(value ?? "");
    return (
      <textarea
        id={inputId}
        aria-label={field.label}
        value={displayValue}
        onChange={(e) => {
          if (!structuredCode) {
            onChange(e.target.value);
            return;
          }
          try {
            const parsed: unknown = JSON.parse(e.target.value);
            onChange(parsed !== null && typeof parsed === "object" ? parsed : e.target.value);
          } catch {
            onChange(e.target.value);
          }
        }}
        disabled={disabled}
        rows={field.type === "code" ? 6 : 3}
        placeholder={field.placeholder}
        spellCheck={false}
        className={`${cls} font-mono text-xs`}
      />
    );
  }
  return (
    <input
      id={inputId}
      aria-label={field.label}
      type={field.type === "number" ? "number" : "text"}
      value={String(value ?? "")}
      onChange={(e) => onChange(field.type === "number" ? (e.target.value === "" ? null : Number(e.target.value)) : e.target.value)}
      disabled={disabled}
      placeholder={field.placeholder}
      className={cls}
    />
  );
}

/** トリガーの入力フィールド定義エディタ（Dify の User Input 相当） */
function TriggerInputsEditor({
  value,
  disabled,
  onChange,
}: {
  value: TriggerInputDef[];
  disabled: boolean;
  onChange: (v: TriggerInputDef[]) => void;
}) {
  const update = (i: number, patch: Partial<TriggerInputDef>) =>
    onChange(value.map((v, j) => (j === i ? { ...v, ...patch } : v)));
  const cls = "rounded-lg border border-zinc-300 bg-white px-2 py-1.5 text-xs dark:border-zinc-700 dark:bg-zinc-900";
  return (
    <div className="space-y-2">
      {value.map((inp, i) => (
        <div key={i} className="rounded-xl border border-zinc-200 p-2.5 dark:border-zinc-700">
          <div className="flex flex-wrap items-center gap-1.5">
            <input value={inp.key} onChange={(e) => update(i, { key: e.target.value.replace(/[^\w-]/g, "") })} disabled={disabled} placeholder="変数名" className={`${cls} w-24 font-mono`} />
            <input value={inp.label ?? ""} onChange={(e) => update(i, { label: e.target.value })} disabled={disabled} placeholder="ラベル" className={`${cls} min-w-0 flex-1`} />
            <select value={inp.type} onChange={(e) => update(i, { type: e.target.value as TriggerInputDef["type"] })} disabled={disabled} className={cls}>
              <option value="text">テキスト</option>
              <option value="paragraph">長文</option>
              <option value="number">数値</option>
              <option value="boolean">真偽</option>
              <option value="select">選択</option>
              <option value="multi_select">複数選択</option>
              <option value="date">日付</option>
              <option value="datetime">日時</option>
              <option value="file">ファイル</option>
              <option value="file_list">複数ファイル</option>
              <option value="json">JSON</option>
              <option value="json_array">JSON配列</option>
              <option value="key_value">Key-value</option>
              <option value="secret_reference">Secret参照</option>
            </select>
            <label className="flex items-center gap-1 text-[11px] text-zinc-500">
              <input type="checkbox" checked={!!inp.required} onChange={(e) => update(i, { required: e.target.checked })} disabled={disabled} />必須
            </label>
            {!disabled && (
              <button type="button" onClick={() => onChange(value.filter((_, j) => j !== i))} aria-label="削除" className="px-1 text-zinc-400 hover:text-red-500">×</button>
            )}
          </div>
          {(inp.type === "select" || inp.type === "multi_select") && (
            <input value={inp.options ?? ""} onChange={(e) => update(i, { options: e.target.value })} disabled={disabled} placeholder="選択肢（カンマ区切り: A,B,C）" className={`${cls} mt-1.5 w-full`} />
          )}
          <div className="mt-1.5 grid grid-cols-1 gap-1.5 sm:grid-cols-2">
            <input value={inp.description ?? ""} onChange={(e) => update(i, { description: e.target.value })} disabled={disabled} placeholder="説明" className={cls} />
            <input value={inp.placeholder ?? ""} onChange={(e) => update(i, { placeholder: e.target.value })} disabled={disabled} placeholder="placeholder" className={cls} />
            <input value={typeof inp.default === "string" || typeof inp.default === "number" ? String(inp.default) : ""} onChange={(e) => update(i, { default: inp.type === "number" && e.target.value !== "" ? Number(e.target.value) : e.target.value })} disabled={disabled} placeholder="初期値" className={cls} />
            <input type="number" min={1} value={inp.maxLength ?? ""} onChange={(e) => update(i, { maxLength: e.target.value ? Number(e.target.value) : undefined })} disabled={disabled} placeholder="最大長" className={cls} />
          </div>
        </div>
      ))}
      {!disabled && (
        <button
          type="button"
          onClick={() => onChange([...value, { key: `input${value.length + 1}`, label: "", type: "text" }])}
          className="w-full rounded-xl border border-dashed border-zinc-300 py-2 text-xs font-medium text-zinc-500 hover:border-accent-400 hover:text-accent-600 dark:border-zinc-700"
        >
          + 入力フィールドを追加
        </button>
      )}
    </div>
  );
}

/** 実行時の入力ダイアログ（トリガーの入力フィールド定義に基づく） */
function ExtractorsField({
  value,
  url,
  disabled,
  onChange,
}: {
  value: ExtractorDef[];
  url: string;
  disabled: boolean;
  onChange: (v: ExtractorDef[]) => void;
}) {
  const [viewerOpen, setViewerOpen] = useState(false);
  return (
    <div className="space-y-2">
      {value.length === 0 ? (
        <p className="text-xs text-zinc-400">抽出項目がありません。ビューワでページから選択できます。</p>
      ) : (
        <ul className="space-y-1">
          {value.map((ex, i) => (
            <li key={i} className="flex items-center gap-2 rounded-lg border border-zinc-200 px-2 py-1.5 text-xs dark:border-zinc-700">
              <code className="shrink-0 font-mono font-medium text-accent-600 dark:text-accent-400">{ex.name || "(無名)"}</code>
              <span className="min-w-0 flex-1 truncate font-mono text-[11px] text-zinc-400">{ex.selector}</span>
              <span className="shrink-0 text-[10px] text-zinc-400">{ex.multiple ? "複数" : "単体"}</span>
              {!disabled && (
                <button onClick={() => onChange(value.filter((_, j) => j !== i))} aria-label="削除" className="shrink-0 text-zinc-400 hover:text-red-500">×</button>
              )}
            </li>
          ))}
        </ul>
      )}
      {!disabled && (
        <button
          type="button"
          onClick={() => setViewerOpen(true)}
          className="w-full rounded-xl bg-accent-50 py-2 text-xs font-medium text-accent-700 hover:bg-accent-100 dark:bg-accent-600/15 dark:text-accent-400"
        >
          🔍 抽出ビューワを開く（クリックで選択・結果を確認）
        </button>
      )}
      {viewerOpen && (
        <ScrapeViewer url={url} extractors={value} onChange={onChange} onClose={() => setViewerOpen(false)} />
      )}
    </div>
  );
}

function Field({ label, hint, children }: { label: string; hint?: string; children: React.ReactNode }) {
  return (
    <div>
      <span className="mb-1 block text-xs font-medium text-zinc-500">{label}</span>
      {children}
      {hint && <p className="mt-1 text-xs text-zinc-400">{hint}</p>}
    </div>
  );
}

// ---- 実行履歴 ----
interface ExecutionSummary {
  id: number;
  status: string;
  trigger_type: string;
  started_at: string;
  finished_at: string | null;
  error: string;
}

function ExecutionsSheet({ workflowId, onClose }: { workflowId: number; onClose: () => void }) {
  const [detailId, setDetailId] = useState<number | null>(null);
  const [retrying, setRetrying] = useState<"current" | "historical" | null>(null);
  const qc = useQueryClient();
  const show = useToasts((state) => state.show);
  const { data: executions } = useQuery({
    queryKey: ["executions", workflowId],
    queryFn: () => api<ExecutionSummary[]>(`/workflow-executions?workflow_id=${workflowId}`),
    refetchInterval: 2000,
  });
  const { data: detail } = useQuery({
    queryKey: ["execution", detailId],
    queryFn: () => api<ExecutionSummary & { workflow_version_id: number | null; context: Record<string, { status: string; output?: unknown; error?: string }> }>(`/workflow-executions/${detailId}`),
    enabled: detailId !== null,
    refetchInterval: (q) => (q.state.data && ["QUEUED", "RUNNING"].includes(q.state.data.status) ? 1500 : false),
  });
  const { data: nodeRuns } = useQuery({
    queryKey: ["execution-node-runs", workflowId, detailId],
    queryFn: () => api<ExecutionNodeRun[]>(`/workflows/${workflowId}/executions/${detailId}/nodes`),
    enabled: detailId !== null,
    refetchInterval: detail && ["QUEUED", "RUNNING", "WAITING"].includes(detail.status) ? 1500 : false,
  });
  const retryExecution = async (versionMode: "current" | "historical") => {
    if (detailId === null) return;
    setRetrying(versionMode);
    try {
      const result = await api<{ execution_id: number }>(`/workflows/${workflowId}/executions/${detailId}/retry`, {
        method: "POST", json: { version_mode: versionMode },
      });
      await qc.invalidateQueries({ queryKey: ["executions", workflowId] });
      setDetailId(result.execution_id);
      show(versionMode === "historical" ? "当時のフローで再実行しました" : "現在のフローで再実行しました");
    } catch (error) {
      show(error instanceof Error ? error.message : "再実行に失敗しました", "error");
    } finally {
      setRetrying(null);
    }
  };
  const statusCls: Record<string, string> = {
    SUCCEEDED: "text-emerald-600 dark:text-emerald-400",
    FAILED: "text-red-600 dark:text-red-400",
    RUNNING: "text-accent-600 dark:text-accent-400",
    TIMED_OUT: "text-amber-600 dark:text-amber-400",
  };
  return (
    <BottomSheet title={detailId ? `実行 #${detailId}` : "実行履歴"} onClose={detailId ? () => setDetailId(null) : onClose} wide>
      {detailId === null ? (
        !executions || executions.length === 0 ? (
          <p className="py-6 text-center text-sm text-zinc-400">実行履歴はありません</p>
        ) : (
          <ul className="divide-y divide-zinc-100 dark:divide-zinc-800">
            {executions.map((ex) => (
              <li key={ex.id}>
                <button onClick={() => setDetailId(ex.id)} className="flex w-full items-center gap-3 py-2.5 text-left text-sm">
                  <span className={`w-16 shrink-0 text-xs font-medium ${statusCls[ex.status] ?? "text-zinc-400"}`}>{ex.status}</span>
                  <span className="num min-w-0 flex-1 truncate text-xs text-zinc-400">
                    {new Date(ex.started_at + (ex.started_at.endsWith("Z") ? "" : "Z")).toLocaleString("ja-JP")} · {ex.trigger_type === "manual" ? "手動" : "スケジュール"}
                  </span>
                </button>
              </li>
            ))}
          </ul>
        )
      ) : detail ? (
        <div className="space-y-3">
          <div className="flex flex-wrap items-center gap-2">
            <p className={`text-sm font-medium ${statusCls[detail.status] ?? ""}`}>{detail.status}</p>
            {detail.workflow_version_id && <span className="rounded-full bg-zinc-100 px-2 py-1 font-mono text-[10px] text-zinc-500 dark:bg-zinc-800">version #{detail.workflow_version_id}</span>}
          </div>
          <div className="grid grid-cols-2 gap-2">
            <button type="button" disabled={retrying !== null} onClick={() => void retryExecution("current")} className="min-h-11 rounded-xl bg-accent-600 px-3 py-2 text-xs font-semibold text-white disabled:opacity-50">{retrying === "current" ? "再実行中…" : "現在のフローで再実行"}</button>
            <button type="button" disabled={retrying !== null || !detail.workflow_version_id} onClick={() => void retryExecution("historical")} className="min-h-11 rounded-xl border border-zinc-300 px-3 py-2 text-xs font-semibold disabled:opacity-50 dark:border-zinc-700">{retrying === "historical" ? "再実行中…" : "当時のフローで再実行"}</button>
          </div>
          {detail.error && <p className="rounded-lg bg-red-50 px-3 py-2 text-xs text-red-600 dark:bg-red-950/40 dark:text-red-400">{detail.error}</p>}
          <ExecutionNodeRuns runs={nodeRuns ?? Object.entries(detail.context).map(([node_id, row], index) => ({
            // 仮の番号は負にする。本物の番号（1〜）と重なると、読み込みの間に選んだノードが別のノードに替わる
            id: -1 - index, node_id, node_type: "", status: row.status, outputs: row.output,
            resolved_inputs: {}, error: { message: row.error }, logs: [], artifacts: [],
            started_at: null, finished_at: null, elapsed_ms: null, attempt: 0, retry_count: 0,
            token_usage: {}, input_size: 0, output_size: 0, cache_source: "",
          }))} statusClass={statusCls} />
        </div>
      ) : (
        <p className="py-6 text-center text-sm text-zinc-400">読み込み中...</p>
      )}
    </BottomSheet>
  );
}

// ---- ノード右クリックメニュー ----
function NodeContextMenu({
  x, y, isTrigger, onClose, onAction,
}: {
  x: number;
  y: number;
  isTrigger: boolean;
  onClose: () => void;
  onAction: (action: "delete" | "duplicate" | "rotate" | "mirror" | "config") => void;
}) {
  useEffect(() => {
    const close = () => onClose();
    document.addEventListener("click", close);
    document.addEventListener("scroll", close, true);
    return () => {
      document.removeEventListener("click", close);
      document.removeEventListener("scroll", close, true);
    };
  }, [onClose]);
  const items: { label: string; action: "delete" | "duplicate" | "rotate" | "mirror" | "config"; danger?: boolean; icon: string }[] = [
    { label: "Edit Settings", action: "config", icon: "⚙" },
    ...(isTrigger ? [] : [{ label: "Duplicate", action: "duplicate" as const, icon: "⧉" }]),
    { label: "Rotate", action: "rotate", icon: "↻" },
    { label: "Mirror", action: "mirror", icon: "⇋" },
    ...(isTrigger ? [] : [{ label: "Delete", action: "delete" as const, danger: true, icon: "🗑" }]),
  ];
  return createPortal(
    <div
      style={{ left: x, top: y }}
      onClick={(e) => e.stopPropagation()}
      className="fixed z-[60] w-40 overflow-hidden rounded-xl border border-zinc-200 bg-white py-1 shadow-xl dark:border-zinc-700 dark:bg-zinc-800"
    >
      {items.map((it) => (
        <button
          key={it.action}
          onClick={() => onAction(it.action)}
          className={`flex w-full items-center gap-2.5 px-3 py-2 text-left text-sm hover:bg-zinc-100 dark:hover:bg-zinc-700 ${
            it.danger ? "text-red-600 dark:text-red-400" : ""
          }`}
        >
          <span className="w-4 text-center">{it.icon}</span>
          {it.label}
        </button>
      ))}
    </div>,
    document.body,
  );
}
