import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { CastBand } from "../features/projectlab/cast/CastBand";
import { MachineCopies, useMachineCopy } from "../features/desk/MachineCopy";
import { HERE } from "../features/desk/machines";
import { useCastSummary } from "../features/projectlab/cast/castSummary";
import { useAuth } from "../stores";
import { api } from "../api/client";
import { useMeta } from "../api/hooks";
import {
  projectLabApi,
  type ProjectLabArtifact,
  type ProjectLabDetail,
  type ProjectLabRun,
  type ProjectLabSummary,
  type ProjectLabPublishState,
} from "../api/projectLab";
import { CodeViewer } from "../features/projectlab/CodeViewer";
import { RunMachine } from "../features/projectlab/RunMachine";
import { BottomSheet, ConfirmDialog, Popover, Skeleton } from "../components/ui";
import { IconDots, IconDownload, IconPlay, IconRestart, IconSearch, IconStop, IconX } from "../components/icons";
import { useToasts } from "../stores";
import { ContextActionsMenu } from "../features/addons/ContextActionsMenu";
import { WorkspaceLab } from "../features/workflows/WorkspaceLab";
import { WS_STATES, WorkspaceBadge, WorkspaceResultCard, ago, type WorkspaceProgressItem } from "../features/workflows/DevWorkspace";
import { LS_CONV } from "../features/workflows/workspaceTargets";
import { LabNoFiles, LabOverview, LabSide } from "../features/projectlab/LabDesk";
import { useMediaQuery } from "../hooks/useMediaQuery";

type SheetKind = "projects" | "files" | "info" | "runs" | null;
/** Project Lab の表示: プロジェクト（CodeDEV）か作業場（AONEXIS 本体の複製の箱）か。一覧は 1 つ（2026-11-28） */
type LabView = "projects" | "workspaces";


const TEXTUAL: ProjectLabArtifact["kind"][] = ["code", "text", "markdown", "log", "json", "table"];
const ACTIVE_STATES = ["QUEUED", "RUNNING"];

function formatBytes(value: number): string {
  if (value < 1024) return `${value} B`;
  if (value < 1024 * 1024) return `${(value / 1024).toFixed(1)} KB`;
  return `${(value / 1024 / 1024).toFixed(1)} MB`;
}

const KIND_TONES: Record<string, string> = {
  html: "bg-orange-100 text-orange-700 dark:bg-orange-500/15 dark:text-orange-300",
  code: "bg-violet-100 text-violet-700 dark:bg-violet-500/15 dark:text-violet-300",
  image: "bg-sky-100 text-sky-700 dark:bg-sky-500/15 dark:text-sky-300",
  table: "bg-emerald-100 text-emerald-700 dark:bg-emerald-500/15 dark:text-emerald-300",
  json: "bg-amber-100 text-amber-700 dark:bg-amber-500/15 dark:text-amber-300",
  markdown: "bg-blue-100 text-blue-700 dark:bg-blue-500/15 dark:text-blue-300",
  pdf: "bg-red-100 text-red-700 dark:bg-red-500/15 dark:text-red-300",
  audio: "bg-pink-100 text-pink-700 dark:bg-pink-500/15 dark:text-pink-300",
  video: "bg-pink-100 text-pink-700 dark:bg-pink-500/15 dark:text-pink-300",
};

/** 拡張子を一つに決める。バッジと絞り込みで同じものを見せるため、ここに集める。
 *
 *  別々に求めると、バッジが PNG なのに絞り込みの一覧に PNG が無い、という形で
 *  ずれる。ずれても動くので気づけない。 */
function artifactExtension(artifact: ProjectLabArtifact): string {
  const name = artifact.name;
  const dot = name.lastIndexOf(".");
  // 先頭のドットは拡張子ではない（.gitignore は「拡張子なし」として扱う）。
  if (dot <= 0 || dot === name.length - 1) return "";
  return name.slice(dot + 1).toUpperCase().slice(0, 4);
}

function KindBadge({ artifact, size = "sm" }: { artifact: ProjectLabArtifact; size?: "sm" | "xs" }) {
  const extension = artifactExtension(artifact) || "?";
  const tone = KIND_TONES[artifact.kind] ?? "bg-zinc-100 text-zinc-600 dark:bg-zinc-800 dark:text-zinc-300";
  return (
    <span className={`grid shrink-0 place-items-center rounded-lg font-semibold ${tone} ${size === "sm" ? "h-9 w-9 text-[9px]" : "h-6 w-8 text-[8px]"}`}>
      {extension}
    </span>
  );
}

/** 成果物のうち最初に見せるべきものを選ぶ（HTML → 画像 → それ以外の順）。 */
function pickDefaultArtifact(artifacts: ProjectLabArtifact[]): ProjectLabArtifact | undefined {
  return artifacts.find((item) => item.name.toLowerCase() === "index.html")
    ?? artifacts.find((item) => item.kind === "html")
    ?? artifacts.find((item) => item.kind === "image")
    ?? artifacts[0];
}

export default function ProjectLabPage() {
  const show = useToasts((state) => state.show);
  const queryClient = useQueryClient();
  const can = useAuth((state) => state.can);
  const [projectId, setProjectId] = useState<string | null>(null);
  const [artifactPath, setArtifactPath] = useState<string | null>(null);
  const [sheet, setSheet] = useState<SheetKind>(null);
  const [sourceMode, setSourceMode] = useState(false);
  const [reloadToken, setReloadToken] = useState(0);
  // 既定は実寸。枠と同じ幅で描画するとページ側のmedia queryとタッチ判定が実機どおりに働く。
  // 「全体」はPC幅1024pxで描いて縮小する全景モードで、操作より確認を優先したいとき用。
  const [fitWidth, setFitWidth] = useState(false);
  // 外部CDNの読み込みは既定で遮断し、利用者が明示的に許可したファイルだけ通す。
  const [externalAllowed, setExternalAllowed] = useState<Record<string, boolean>>({});
  const [openRun, setOpenRun] = useState<number | null>(null);
  // 通知から開いたとき（/project-lab?project=…&run=…）は、その project の実行結果を開く。
  const [searchParams, setSearchParams] = useSearchParams();
  useEffect(() => {
    const linkedProject = searchParams.get("project");
    if (!linkedProject) return;
    const linkedRun = Number(searchParams.get("run"));
    setProjectId(linkedProject);
    if (Number.isInteger(linkedRun) && linkedRun > 0) {
      setOpenRun(linkedRun);
      setSheet("runs");
    }
    setSearchParams({}, { replace: true });
  }, [searchParams, setSearchParams]);
  // 取り消せない操作なので、確認を挟む。対象は選択中のプロジェクト。
  const [deleting, setDeleting] = useState<{ id: string; name: string } | null>(null);
  // 一覧の切り替え: プロジェクト（残る）｜作業場（一時の写し）。作業場は OpenCode が使える人にだけ見せる
  const [labView, setLabView] = useState<LabView>("projects");
  const [wsName, setWsName] = useState<string | null>(null);
  const navigate = useNavigate();
  const desk = useMediaQuery("(min-width: 1360px)");
  const { data: appMeta } = useMeta();
  const workspacesAvailable = !!appMeta?.enabled_features?.includes("opencode-v2") && can("terminal.use");
  const wsProgressQuery = useQuery({
    queryKey: ["opencode-workspaces-progress"],
    queryFn: () => api<{ workspaces: WorkspaceProgressItem[]; active: number }>("/opencode/workspaces/progress"),
    // タブの印（動いている作業場の数）はプロジェクトを見ている間にも出すので、タブに関係なく 1 回は読む
    enabled: workspacesAvailable,
    staleTime: 10_000,
    // 見張るのは作業場のタブを見ていて動いているものがあるときだけ（プロジェクトを見ている間は読まない）
    refetchInterval: (query) => (labView === "workspaces" && (query.state.data?.active ?? 0) > 0 ? 10_000 : false),
  });
  const wsItems = useMemo(() => wsProgressQuery.data?.workspaces ?? [], [wsProgressQuery.data]);
  const wsActive = wsProgressQuery.data?.active ?? 0;
  const currentWs = wsItems.find((w) => w.name === wsName) ?? null;
  useEffect(() => {
    if (labView !== "workspaces" || wsItems.length === 0) return;
    // 選んだ作業場が消えても（AI アシスタントで消す）残りの先頭を選び直す
    if (wsName === null || !wsItems.some((w) => w.name === wsName)) setWsName(wsItems[0].name);
  }, [labView, wsItems, wsName]);
  /** AI アシスタントのその会話へ（AssistantChat は localStorage の会話 ID から始まる） */
  const openWsConversation = (conversationId: string) => {
    localStorage.setItem(LS_CONV, conversationId);
    navigate("/assistant");
  };

  const projectsQuery = useQuery({ queryKey: ["project-lab"], queryFn: projectLabApi.list });
  const projects = useMemo(() => projectsQuery.data ?? [], [projectsQuery.data]);
  const detailQuery = useQuery({
    queryKey: ["project-lab", projectId],
    queryFn: () => projectLabApi.detail(projectId as string),
    enabled: projectId !== null,
  });
  const detail = detailQuery.data;
  // 「声と立ち絵」の帯（見出しの下）。人物が 0 人・権限なし・作業場の表示のときは出さない
  const copy = useMachineCopy(HERE, true);
  const castSummary = useCastSummary(labView === "projects" && can("project_lab.view") ? (detail?.id ?? "") : "");
  // チームの作業場所なら見出しに「AI チーム」の札（押すと情報の枠の「AI チームの成果」）
  const teamQuery = useQuery({
    queryKey: ["project-lab-team", detail?.id], queryFn: () => projectLabApi.team(detail?.id ?? ""),
    enabled: !!detail?.id, refetchInterval: 15_000,
  });
  const settingsQuery = useQuery({ queryKey: ["project-lab-settings"], queryFn: projectLabApi.settings });
  const allowExternalAlways = settingsQuery.data?.allow_external_preview === true;
  // 置き場は設定で変わるので、案内文はサーバーが返す実際のパスを出す。
  const projectRoot = settingsQuery.data?.project_root ?? "プロジェクトフォルダ";
  const saveSettings = useMutation({
    mutationFn: (allow: boolean) => projectLabApi.saveSettings({ allow_external_preview: allow }),
    onSuccess: async (settings) => {
      queryClient.setQueryData(["project-lab-settings"], settings);
      setReloadToken((value) => value + 1);
      show(settings.allow_external_preview ? "外部CDNを常に許可します" : "外部CDNの読み込みを遮断します");
    },
    onError: (error) => show(error instanceof Error ? error.message : "設定を保存できません", "error"),
  });

  const deleteProject = useMutation({
    mutationFn: (id: string) => projectLabApi.remove(id),
    onSuccess: async (result) => {
      setDeleting(null);
      setSheet(null);
      if (projectId === result.id) {
        setProjectId(null);
        setArtifactPath(null);
      }
      await queryClient.invalidateQueries({ queryKey: ["project-lab"] });
      show(`${result.name} を削除しました`);
    },
    onError: (error) => show(error instanceof Error ? error.message : "削除できません", "error"),
  });

  const renameProject = useMutation({
    mutationFn: ({ id, name }: { id: string; name: string }) => projectLabApi.rename(id, name),
    onSuccess: async (result) => {
      await queryClient.invalidateQueries({ queryKey: ["project-lab"] });
      show(`名前を「${result.name}」に変えました`);
    },
    onError: (error) => show(error instanceof Error ? error.message : "名前を変えられません", "error"),
  });

  const runsQuery = useQuery({
    queryKey: ["project-lab-runs", projectId],
    queryFn: () => projectLabApi.runs(projectId as string),
    enabled: projectId !== null,
    refetchInterval: (query) =>
      (query.state.data ?? []).some((run) => ACTIVE_STATES.includes(run.status)) ? 1500 : false,
  });
  const runs = useMemo(() => runsQuery.data ?? [], [runsQuery.data]);
  const activeRun = runs.find((run) => ACTIVE_STATES.includes(run.status)) ?? null;

  useEffect(() => {
    if (projectId === null && projects.length > 0) setProjectId(projects[0].id);
  }, [projects, projectId]);
  useEffect(() => {
    setArtifactPath(null);
    setSourceMode(false);
  }, [projectId]);

  const artifacts = useMemo(() => detail?.artifacts ?? [], [detail]);
  const artifact = useMemo(
    () => artifacts.find((item) => item.path === artifactPath) ?? pickDefaultArtifact(artifacts),
    [artifacts, artifactPath],
  );

  // 「実行」を動かす機械（空は仕事の配り方のとおり）。この機械でしか動かせない物では使わない
  const [machine, setMachine] = useState("");
  const machineOf = (target: string) => (detail?.staysHere?.[target] ? "" : machine);
  const startFileRun = useMutation({
    mutationFn: (target: ProjectLabArtifact) => projectLabApi.startFileRun(projectId as string, target.path, undefined, machineOf("")),
    onSuccess: (run) => {
      setOpenRun(run.id);
      setSheet("runs");
      void queryClient.invalidateQueries({ queryKey: ["project-lab-runs", projectId] });
    },
    onError: (error) => show(error instanceof Error ? error.message : "実行を開始できません", "error"),
  });
  const startProfileRun = useMutation({
    mutationFn: (profile: { id: string; type: string }) =>
      projectLabApi.startRun(projectId as string, profile.id, profile.type === "web" ? 3600 : 600, machineOf(profile.id)),
    onSuccess: (run) => {
      setOpenRun(run.id);
      setSheet("runs");
      void queryClient.invalidateQueries({ queryKey: ["project-lab-runs", projectId] });
    },
    onError: (error) => show(error instanceof Error ? error.message : "実行を開始できません", "error"),
  });

  const selectArtifact = (path: string) => {
    setArtifactPath(path);
    setSourceMode(false);
    setSheet(null);
  };

  return (
    <div className="pl-root flex h-full min-h-0 flex-col overflow-hidden bg-zinc-100 dark:bg-zinc-950">
      <header className="flex h-12 shrink-0 items-center gap-2 px-2 md:px-3">
        <div className="relative min-w-0 max-w-[60%]">
          <button
            type="button"
            aria-haspopup="dialog"
            aria-expanded={sheet === "projects"}
            onClick={() => setSheet(sheet === "projects" ? null : "projects")}
            className="flex min-h-10 w-full min-w-0 items-center gap-1.5 rounded-xl px-2.5 text-left hover:bg-white dark:hover:bg-zinc-900"
          >
            <span className="min-w-0 truncate text-sm font-semibold">
              {labView === "workspaces" ? (currentWs?.name ?? "作業場") : (detail?.name ?? "Project Lab")}
            </span>
            <svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" strokeWidth="2.4" strokeLinecap="round" strokeLinejoin="round" className={`shrink-0 text-zinc-400 transition-transform ${sheet === "projects" ? "rotate-180" : ""}`} aria-hidden>
              <path d="m6 9 6 6 6-6" />
            </svg>
          </button>
          {/* 起点のボタン直下（左上基点）から開く。中央のシートだと視線と操作位置がずれる。 */}
          <Popover open={sheet === "projects"} label={labView === "workspaces" ? "作業場" : "プロジェクト"} onClose={() => setSheet(null)}>
            {/* 1 つの一覧（2026-11-28 利用者「プロジェクトと作業場を分ける必要ある？ControlDeck の改修以外は同じ所で良い」）:
                プロジェクト（CodeDEV。AI チーム・AI アシスタントの作業場所もここ）。作業場（箱）は AONEXIS 本体の改修
                （本体の複製とミラー）のときだけなので、あるときだけ下に小見出しを付けて並べる。 */}
            <p className="px-2.5 pb-1 pt-1.5 text-[10px] font-semibold uppercase tracking-wider text-zinc-400">プロジェクト</p>
            {projects.map((project) => (
              <ProjectRow
                key={project.id}
                project={project}
                selected={labView === "projects" && project.id === projectId}
                onSelect={() => {
                  setLabView("projects");
                  setProjectId(project.id);
                  setSheet(null);
                }}
              />
            ))}
            {projects.length === 0 && (
              <p className="px-2.5 py-4 text-xs leading-relaxed text-zinc-500">{projectRoot} にフォルダを置くと自動で表示されます。</p>
            )}
            {workspacesAvailable && wsItems.length > 0 && (
              <>
                <p className="mt-2 border-t border-zinc-100 px-2.5 pb-1 pt-2.5 text-[10px] font-semibold uppercase tracking-wider text-zinc-400 dark:border-zinc-800">
                  AONEXIS の改修（本体の複製）{wsActive > 0 && `・動いている ${wsActive}`}
                </p>
                {wsItems.map((w) => (
                  <WorkspaceRow key={w.name} item={w} selected={labView === "workspaces" && w.name === wsName}
                    onSelect={() => { setLabView("workspaces"); setWsName(w.name); setSheet(null); }} />
                ))}
              </>
            )}
          </Popover>
        </div>
        <div className="ml-auto flex items-center gap-1">
          {projectId && <ContextActionsMenu contextType="project" resourceId={projectId} />}
          <button
            type="button"
            onClick={() => setSheet("runs")}
            aria-label="実行ログ"
            className="relative grid h-10 w-10 place-items-center rounded-xl text-zinc-500 hover:bg-white dark:hover:bg-zinc-900"
          >
            <IconPlay />
            {activeRun && <span className="absolute right-2 top-2 h-2 w-2 animate-pulse rounded-full bg-emerald-500" />}
          </button>
          {teamQuery.data?.team && (
            <button type="button" onClick={() => setSheet("info")} data-team-chip
              className="min-h-9 shrink-0 rounded-full bg-accent-100 px-3 text-[11px] font-semibold text-accent-700 dark:bg-accent-900/40 dark:text-accent-200">
              AI チーム
            </button>
          )}
          <div className="relative">
            <button
              type="button"
              onClick={() => setSheet(sheet === "info" ? null : "info")}
              aria-label="プロジェクト情報"
              aria-haspopup="dialog"
              aria-expanded={sheet === "info"}
              className="grid h-10 w-10 place-items-center rounded-xl text-zinc-500 hover:bg-white dark:hover:bg-zinc-900"
            >
              <svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" aria-hidden>
                <circle cx="12" cy="12" r="9" /><path d="M12 11v5M12 8h.01" />
              </svg>
            </button>
            <Popover open={sheet === "info" && detail !== undefined} label="プロジェクト情報" align="right" onClose={() => setSheet(null)}>
              {detail && (
                <InfoPanel
                  detail={detail}
                  busy={startProfileRun.isPending}
                  onRunProfile={(profile) => startProfileRun.mutate(profile)}
                  machine={machine}
                  onMachine={setMachine}
                  allowExternal={allowExternalAlways}
                  onToggleExternal={(allow) => saveSettings.mutate(allow)}
                  canExport={can("project_lab.export")}
                  canPublish={can("project_lab.publish")}
                  canDelete={can("project_lab.delete")}
                  canRename={can("project_lab.run")}
                  onRename={(name) => renameProject.mutateAsync({ id: detail.id, name }).then(() => undefined, () => undefined)}
                  onDelete={() => setDeleting({ id: detail.id, name: detail.name })}
                  copy={copy.label ? { label: copy.label, start: () => copy.open({ path: detail.path, name: detail.name }) } : undefined}
                  castStart={castSummary.data?.people === 0 ? () => { setSheet(null); navigate(`/project-lab/${encodeURIComponent(detail.id)}/cast`); } : undefined}
                />
              )}
            </Popover>
          </div>
        </div>
      </header>

      {labView === "projects" && detail && <CastBand project={detail.id} summary={castSummary.data} />}

      <div className="pl-body flex min-h-0 flex-1 gap-3 px-2 pb-2 md:px-3 md:pb-3" data-empty={labView === "projects" && !projectsQuery.isLoading && !projectsQuery.error && projects.length === 0}>
        <aside className="pl-list hidden w-72 shrink-0 flex-col overflow-hidden rounded-2xl border border-zinc-200 bg-white dark:border-zinc-800 dark:bg-zinc-900 md:flex">
          <div className="min-h-0 flex-1 overflow-y-auto p-2">
            {labView === "projects" ? (
              <>
                <p className="px-2 pb-1 pt-1 text-[10px] font-semibold uppercase tracking-wider text-zinc-400">プロジェクト</p>
                {projectsQuery.isLoading && <Skeleton className="mx-2 h-14 rounded-xl" />}
                {projects.map((project) => (
                  <ProjectRow key={project.id} project={project} selected={project.id === projectId} onSelect={() => setProjectId(project.id)} />
                ))}
                {projects.length > 0 && (
                  <>
                    <p className="px-2 pb-1 pt-3 text-[10px] font-semibold uppercase tracking-wider text-zinc-400">ファイル</p>
                    {artifacts.map((item) => (
                      <FileRow key={item.path} artifact={item} selected={item.path === artifact?.path} onSelect={() => selectArtifact(item.path)} />
                    ))}
                    {artifacts.length === 0 && <p className="px-2 text-xs text-zinc-400">表示できるファイルがありません</p>}
                  </>
                )}
                {workspacesAvailable && wsItems.length > 0 && (
                  <>
                    <p className="mt-3 border-t border-zinc-100 px-2 pb-1 pt-2.5 text-[10px] font-semibold uppercase tracking-wider text-zinc-400 dark:border-zinc-800">
                      AONEXIS の改修（本体の複製）
                    </p>
                    {wsItems.map((w) => (
                      <WorkspaceRow key={w.name} item={w} selected={false} onSelect={() => { setLabView("workspaces"); setWsName(w.name); }} />
                    ))}
                  </>
                )}
              </>
            ) : (
              <>
                <button type="button" onClick={() => setLabView("projects")}
                  className="mb-1 min-h-9 w-full rounded-lg px-2 text-left text-xs font-medium text-accent-600 hover:bg-zinc-50 dark:text-accent-400 dark:hover:bg-zinc-800">
                  ← プロジェクトの一覧
                </button>
                <p className="px-2 pb-1 pt-1 text-[10px] font-semibold uppercase tracking-wider text-zinc-400">AONEXIS の改修（本体の複製）</p>
                {wsProgressQuery.isLoading && <Skeleton className="mx-2 h-14 rounded-xl" />}
                {wsItems.map((w) => (
                  <WorkspaceRow key={w.name} item={w} selected={w.name === wsName} onSelect={() => setWsName(w.name)} />
                ))}
                {wsItems.length === 0 && !wsProgressQuery.isLoading && (
                  <p className="px-2 text-xs leading-relaxed text-zinc-400">
                    AONEXIS 本体の複製（作業場）はありません。ふつうのプロジェクトは上の一覧（CodeDEV）にあります。
                  </p>
                )}
              </>
            )}
          </div>
        </aside>

        {labView === "workspaces" ? (
          <section className="pl-stage relative min-h-0 min-w-0 flex-1 overflow-y-auto rounded-2xl border border-zinc-200 bg-white shadow-sm dark:border-zinc-800 dark:bg-zinc-900">
            <WorkspaceStage
              item={currentWs}
              loading={wsProgressQuery.isLoading}
              error={wsProgressQuery.error}
              onOpenConversation={openWsConversation}
            />
          </section>
        ) : (
          <section className="pl-stage relative min-h-0 min-w-0 flex-1 overflow-hidden rounded-2xl border border-zinc-200 bg-white shadow-sm dark:border-zinc-800 dark:bg-zinc-900">
            <Stage
              desk={desk}
              projectRoot={projectRoot}
              projects={projects}
              loading={projectsQuery.isLoading || (projectId !== null && detailQuery.isLoading)}
              error={projectsQuery.error ?? detailQuery.error}
              detail={detail}
              artifact={artifact}
              sourceMode={sourceMode}
              reloadToken={reloadToken}
              fit={fitWidth}
              externalAllowed={allowExternalAlways || (artifact ? externalAllowed[artifact.path] === true : false)}
              onAllowExternal={() => {
                if (!artifact) return;
                setExternalAllowed((current) => ({ ...current, [artifact.path]: true }));
                setReloadToken((value) => value + 1);
              }}
            />
            {artifact && detail && (
              <Dock
                detail={detail}
                artifact={artifact}
                sourceMode={sourceMode}
                fit={fitWidth}
                onToggleFit={() => setFitWidth((value) => !value)}
                running={startFileRun.isPending || Boolean(activeRun)}
                onFiles={() => setSheet("files")}
                onReload={() => setReloadToken((value) => value + 1)}
                onToggleSource={() => setSourceMode((value) => !value)}
                onRun={() => startFileRun.mutate(artifact)}
                machine={machine}
                onMachine={setMachine}
                onRuns={() => setSheet("runs")}
                onInfo={() => setSheet("info")}
                onCast={() => navigate(`/project-lab/${encodeURIComponent(detail.id)}/cast`)}
              />
            )}
          </section>
        )}
        {/* PC（1360px〜）: このプロジェクトの今。いまある値を読むだけ（実行・停止には触らない） */}
        {desk && labView === "projects" && !projectsQuery.isLoading && (
          <LabSide detail={detail} runs={runs} activeRun={activeRun}
            castTo={detail && can("project_lab.view") ? `/project-lab/${encodeURIComponent(detail.id)}/cast` : undefined}
            onOpenRun={(id) => { setOpenRun(id); setSheet("runs"); }} onRuns={() => setSheet("runs")} onInfo={() => setSheet("info")} />
        )}
      </div>

      {sheet === "files" && detail && (
        <FilesSheet artifacts={artifacts} selected={artifact?.path ?? null} onSelect={selectArtifact} onClose={() => setSheet(null)} />
      )}

      {sheet === "runs" && (
        <RunsSheet
          projectId={projectId}
          runs={runs}
          openRun={openRun}
          onOpenRun={setOpenRun}
          onClose={() => setSheet(null)}
        />
      )}

      {copy.sheet}
      {deleting && (
        <ConfirmDialog
          title="プロジェクトを削除"
          message={`${deleting.name} をフォルダごと削除します。元に戻せません。`}
          confirmLabel="削除する"
          busy={deleteProject.isPending}
          onConfirm={() => deleteProject.mutate(deleting.id)}
          onClose={() => setDeleting(null)}
        />
      )}
    </div>
  );
}


const CREATED_BY_LABELS: Record<string, string> = { nexarch: "Nexarch", team: "チーム", chat: "AI アシスタント" };

/** どこから作られた作業場所かの小さな印 */
function CreatedByBadge({ createdBy }: { createdBy: string }) {
  return (
    <span data-testid="created-by" className="inline-block shrink-0 rounded bg-zinc-100 px-1.5 py-0.5 text-[10px] font-medium text-zinc-500 dark:bg-zinc-800 dark:text-zinc-400">
      {CREATED_BY_LABELS[createdBy] ?? createdBy}
    </span>
  );
}

/** 表示名をその場で書き換える（フォルダ名は変わらない） */
function ProjectNameEditor({ name, canRename, onRename }: { name: string; canRename: boolean; onRename: (name: string) => Promise<void> }) {
  const [editing, setEditing] = useState(false);
  const [value, setValue] = useState(name);
  const [saving, setSaving] = useState(false);
  if (!editing) {
    return (
      <div className="flex items-center gap-1.5">
        <p className="min-w-0 flex-1 truncate text-sm font-semibold" data-testid="project-name">{name}</p>
        {canRename && (
          <button
            type="button"
            aria-label="名前を変える"
            onClick={() => { setValue(name); setEditing(true); }}
            className="grid h-9 w-9 shrink-0 place-items-center rounded-lg text-sm text-zinc-500 hover:bg-zinc-100 dark:hover:bg-zinc-800"
          >
            <span aria-hidden>✏️</span>
          </button>
        )}
      </div>
    );
  }
  const trimmed = value.trim();
  const save = async () => {
    if (!trimmed || saving) return;
    setSaving(true);
    await onRename(trimmed);
    setSaving(false);
    setEditing(false);
  };
  return (
    <form className="flex items-center gap-1.5" onSubmit={(event) => { event.preventDefault(); void save(); }}>
      <input
        autoFocus
        value={value}
        maxLength={80}
        onChange={(event) => setValue(event.target.value)}
        onKeyDown={(event) => { if (event.key === "Escape") setEditing(false); }}
        aria-label="プロジェクトの表示名"
        className="h-9 min-w-0 flex-1 rounded-lg border border-zinc-300 bg-white px-2 text-sm dark:border-zinc-700 dark:bg-zinc-900"
      />
      <button type="submit" disabled={!trimmed || saving} className="h-9 shrink-0 rounded-lg bg-accent-600 px-3 text-xs font-semibold text-white disabled:opacity-40">保存</button>
      <button type="button" onClick={() => setEditing(false)} className="h-9 shrink-0 rounded-lg px-2 text-xs text-zinc-500">取消</button>
    </form>
  );
}

function ProjectRow({ project, selected, onSelect }: { project: ProjectLabSummary; selected: boolean; onSelect: () => void }) {
  return (
    <button
      type="button"
      onClick={onSelect}
      aria-current={selected}
      className={`mb-1 flex min-h-12 w-full items-center gap-2.5 rounded-xl px-2.5 py-2 text-left transition ${
        selected ? "bg-accent-50 text-accent-900 dark:bg-accent-500/15 dark:text-accent-200" : "hover:bg-zinc-100 dark:hover:bg-zinc-800"
      }`}
    >
      <span className={`grid h-9 w-9 shrink-0 place-items-center rounded-lg text-xs font-bold ${selected ? "bg-accent-600 text-white" : "bg-zinc-100 text-zinc-500 dark:bg-zinc-800 dark:text-zinc-400"}`}>
        {project.name.slice(0, 1).toUpperCase()}
      </span>
      <span className="min-w-0 flex-1">
        <span className="flex min-w-0 items-center gap-1.5">
          <span className="truncate text-sm font-medium">{project.name}</span>
          {project.createdBy && <CreatedByBadge createdBy={project.createdBy} />}
        </span>
        <span className="num block truncate text-[11px] text-zinc-400">
          {project.artifactCount} files
          {project.git ? ` · ${project.git.branch}${project.git.dirty ? " *" : ""}` : ""}
          {project.technologies.length ? ` · ${project.technologies.slice(0, 3).join(" ")}` : ""}
        </span>
      </span>
    </button>
  );
}

/** 作業場の行（一覧）。進み具合の短い印と、動いているものの点を出す */
function WorkspaceRow({ item, selected, onSelect }: { item: WorkspaceProgressItem; selected: boolean; onSelect: () => void }) {
  const progress = item.progress;
  const state = progress ? WS_STATES[progress.state] : null;
  return (
    <button
      type="button"
      onClick={onSelect}
      aria-current={selected}
      data-testid="workspace-row"
      className={`mb-1 flex min-h-12 w-full items-center gap-2.5 rounded-xl px-2.5 py-2 text-left transition ${
        selected ? "bg-accent-50 text-accent-900 dark:bg-accent-500/15 dark:text-accent-200" : "hover:bg-zinc-100 dark:hover:bg-zinc-800"
      }`}
    >
      <span className="grid h-9 w-9 shrink-0 place-items-center rounded-lg bg-sky-100 text-base dark:bg-sky-500/15" aria-hidden>🧪</span>
      <span className="min-w-0 flex-1">
        <span className="block truncate text-sm font-medium">{item.name}</span>
        <span className="num block truncate text-[11px] text-zinc-400">
          {item.source_label}{item.target_label ? ` · ${item.target_label}` : ""}
          {state ? ` · ${state.short}` : ""}
          {progress?.todo ? ` ${progress.todo.done}/${progress.todo.total}` : ""}
        </span>
      </span>
      {progress && (progress.state === "working" || progress.state === "waiting") && (
        <span className="h-2 w-2 shrink-0 animate-pulse rounded-full bg-sky-500" role="img" aria-label="動いています" />
      )}
    </button>
  );
}

/** 作業場のカード: 元・開発対象の札・進み具合・ToDo・最後に動いた時刻・会話を開く・結果（関門・差分・取り込み） */
function WorkspaceCard({ item, onOpenConversation }: { item: WorkspaceProgressItem; onOpenConversation: (conversationId: string) => void }) {
  const progress = item.progress ?? null;
  const state = progress ? WS_STATES[progress.state] : null;
  const lastActive = progress?.last_active_at ? ago(progress.last_active_at) : "";
  return (
    <div data-testid="workspace-card" className="space-y-2">
      <div className="rounded-2xl border border-zinc-200 bg-white p-3 dark:border-zinc-800 dark:bg-zinc-900">
        <div className="flex min-w-0 flex-wrap items-center gap-2">
          <span className="min-w-0 truncate text-sm font-semibold">{item.name}</span>
          <WorkspaceBadge target={item.target} />
          <span className="min-w-0 flex-1 truncate text-[11px] text-zinc-500 dark:text-zinc-400">
            元: {item.source_label}・{item.branch || "ブランチ不明"}
          </span>
        </div>
        <p className="mt-1.5 min-w-0 text-[11px] leading-relaxed text-zinc-500 dark:text-zinc-400">
          {progress ? (
            <>
              <span className={`font-medium ${state?.tone ?? ""}`} data-testid="workspace-progress-state">
                {state?.label ?? progress.state}{state?.pulse ? "…" : ""}
              </span>
              {progress.todo && <span className="tabular-nums">・ToDo {progress.todo.done}/{progress.todo.total}</span>}
              {lastActive && `・最後に動いた: ${lastActive}`}
            </>
          ) : (
            "まだ会話がありません。AI アシスタントでこの作業場を選んで話しかけてください。"
          )}
        </p>
        {progress && (
          <button
            type="button"
            onClick={() => onOpenConversation(progress.conversation_id)}
            className="mt-2 inline-flex min-h-11 items-center rounded-xl border border-zinc-300 px-4 text-sm font-medium hover:border-zinc-400 dark:border-zinc-700 dark:hover:border-zinc-600"
          >
            会話を開く{progress.title ? `（${progress.title}）` : ""}
          </button>
        )}
        <WorkspaceLab name={item.name} />
      </div>
      {/* 変更・関門・差分・取り込みは既存の結果のカード（AI アシスタントと同じ部品） */}
      <WorkspaceResultCard workspace={item} busy={progress?.state === "working"} />
    </div>
  );
}

function WorkspaceStage({
  item, loading, error, onOpenConversation,
}: {
  item: WorkspaceProgressItem | null;
  loading: boolean;
  error: unknown;
  onOpenConversation: (conversationId: string) => void;
}) {
  if (loading) return <div className="grid h-full place-items-center"><Skeleton className="h-24 w-48 rounded-2xl" /></div>;
  if (error) {
    return (
      <Centered>
        <p className="text-sm text-red-600 dark:text-red-400">{error instanceof Error ? error.message : "読み込みに失敗しました"}</p>
      </Centered>
    );
  }
  if (!item) {
    return (
      <Centered>
        <p className="text-base font-semibold">作業場がありません</p>
        <p className="mt-1.5 text-sm leading-relaxed text-zinc-500">
          AI アシスタントの作業フォルダの選択欄の「🧪 ＋ 新しい作業場」から作れます（AONEXIS を直す・試すための、元から隔離した箱です）。
        </p>
      </Centered>
    );
  }
  return (
    <div className="mx-auto max-w-2xl p-3 md:p-4">
      <WorkspaceCard item={item} onOpenConversation={onOpenConversation} />
    </div>
  );
}

function FileRow({ artifact, selected, onSelect }: { artifact: ProjectLabArtifact; selected: boolean; onSelect: () => void }) {
  return (
    <button
      type="button"
      onClick={onSelect}
      aria-current={selected}
      className={`mb-1 flex min-h-12 w-full items-center gap-2.5 rounded-xl px-2.5 py-2 text-left transition ${
        selected ? "bg-accent-50 text-accent-900 dark:bg-accent-500/15 dark:text-accent-200" : "hover:bg-zinc-100 dark:hover:bg-zinc-800"
      }`}
    >
      <KindBadge artifact={artifact} />
      <span className="min-w-0 flex-1">
        <span className="block truncate text-sm">{artifact.name}</span>
        <span className="num block truncate text-[11px] text-zinc-400">{formatBytes(artifact.size)} · {artifact.path}</span>
      </span>
      {artifact.runnable && (
        <span className="shrink-0 rounded-md bg-emerald-100 px-1.5 py-0.5 text-[9px] font-semibold text-emerald-700 dark:bg-emerald-500/15 dark:text-emerald-300">RUN</span>
      )}
    </button>
  );
}

function Stage({
  projects, loading, error, detail, artifact, sourceMode, reloadToken, fit, externalAllowed,
  onAllowExternal, projectRoot, desk,
}: {
  desk: boolean;
  projects: ProjectLabSummary[];
  loading: boolean;
  error: unknown;
  detail: ProjectLabDetail | undefined;
  artifact: ProjectLabArtifact | undefined;
  sourceMode: boolean;
  reloadToken: number;
  fit: boolean;
  externalAllowed: boolean;
  onAllowExternal: () => void;
  projectRoot: string;
}) {
  if (loading) return <div className="grid h-full place-items-center"><Skeleton className="h-24 w-48 rounded-2xl" /></div>;
  if (error) {
    return (
      <Centered>
        <p className="text-sm text-red-600 dark:text-red-400">{error instanceof Error ? error.message : "読み込みに失敗しました"}</p>
      </Centered>
    );
  }
  if (projects.length === 0) {
    if (desk) return <LabOverview projectRoot={projectRoot} />;
    return (
      <Centered>
        <p className="text-base font-semibold">プロジェクトがありません</p>
        <p className="mt-1.5 text-sm text-zinc-500">{projectRoot} 直下にフォルダを置くと自動で検出します。実行はボタンを押したときだけ行われます。</p>
      </Centered>
    );
  }
  if (!detail || !artifact) {
    if (desk) return <LabNoFiles castTo={detail ? `/project-lab/${encodeURIComponent(detail.id)}/cast` : undefined} />;
    return (
      <Centered>
        {detail && (
          <Link to={`/project-lab/${encodeURIComponent(detail.id)}/cast`} className="mb-3 inline-flex min-h-11 items-center rounded-xl border border-zinc-300 px-4 text-sm font-medium dark:border-zinc-700">声と立ち絵</Link>
        )}
        <p className="text-base font-semibold">表示できるファイルがありません</p>
        <p className="mt-1.5 text-sm text-zinc-500">HTML・画像・CSV・JSON・Markdown・PDF・音声・動画・Python・JavaScript・CSS などを検出します。</p>
      </Centered>
    );
  }
  return (
    <ArtifactView
      detail={detail} artifact={artifact} sourceMode={sourceMode} reloadToken={reloadToken} fit={fit}
      externalAllowed={externalAllowed} onAllowExternal={onAllowExternal}
    />
  );
}

function Centered({ children }: { children: ReactNode }) {
  return <div className="grid h-full place-items-center p-8"><div className="max-w-sm text-center">{children}</div></div>;
}

/** デスクトップ幅前提のHTMLでも端が切れないよう、論理幅1024pxで描画して枠幅へ縮小表示する。 */
function HtmlFrame({ name, url, fit }: { name: string; url: string; fit: boolean }) {
  const BASE_WIDTH = 1024;
  const boxRef = useRef<HTMLDivElement>(null);
  const [box, setBox] = useState({ width: 0, height: 0 });
  useEffect(() => {
    const element = boxRef.current;
    if (!element) return;
    const observer = new ResizeObserver(([entry]) => {
      setBox({ width: entry.contentRect.width, height: entry.contentRect.height });
    });
    observer.observe(element);
    return () => observer.disconnect();
  }, []);
  const scale = fit && box.width > 0 ? Math.min(1, box.width / BASE_WIDTH) : 1;
  const scaled = scale < 1;
  return (
    <div ref={boxRef} className="h-full w-full overflow-hidden bg-white">
      <iframe
        title={`${name} preview`}
        src={url}
        sandbox="allow-scripts allow-modals allow-forms allow-popups allow-downloads"
        style={scaled
          ? { width: BASE_WIDTH, height: box.height / scale, transform: `scale(${scale})`, transformOrigin: "top left" }
          : undefined}
        className={`border-0 bg-white ${scaled ? "" : "h-full w-full"}`}
      />
    </div>
  );
}

function ArtifactView({
  detail, artifact, sourceMode, reloadToken, fit, externalAllowed, onAllowExternal,
}: {
  detail: ProjectLabDetail;
  artifact: ProjectLabArtifact;
  sourceMode: boolean;
  reloadToken: number;
  fit: boolean;
  externalAllowed: boolean;
  onAllowExternal: () => void;
}) {
  const url = projectLabApi.artifactUrl(detail.id, artifact.path, { external: externalAllowed });
  const asText = sourceMode || TEXTUAL.includes(artifact.kind);
  const preview = useQuery({
    queryKey: ["project-lab-preview", detail.id, artifact.path],
    queryFn: () => projectLabApi.preview(detail.id, artifact.path),
    enabled: asText,
  });
  // HTMLはtoken付きURLで配信する。sandboxのiframeは不透明originになるため、そこから出る
  // 相対参照（js/css/画像）にはcookieが乗らず、artifactの通常URLだと401になる。
  const previewToken = useQuery({
    queryKey: ["project-lab-preview-token", detail.id],
    queryFn: () => projectLabApi.previewToken(detail.id),
    enabled: !asText && artifact.kind === "html",
    staleTime: 10 * 60_000,
    refetchInterval: 10 * 60_000,
  });

  if (!asText) {
    if (artifact.kind === "html") {
      if (!previewToken.data) {
        return <div className="grid h-full place-items-center"><Skeleton className="h-24 w-48 rounded-2xl" /></div>;
      }
      const previewUrl = projectLabApi.previewUrl(previewToken.data.token, artifact.path,
        { external: externalAllowed });
      return (
        <div className="relative h-full w-full">
          <HtmlFrame key={`${artifact.path}-${reloadToken}`} name={artifact.name} url={previewUrl} fit={fit} />
          {artifact.external && !externalAllowed && (
            <div className="pointer-events-none absolute inset-x-0 top-0 flex justify-center p-3">
              <div className="pointer-events-auto flex max-w-full items-center gap-2 rounded-2xl border border-amber-300 bg-amber-50/95 px-3 py-2 text-[11px] leading-snug text-amber-900 shadow-lg backdrop-blur dark:border-amber-800 dark:bg-amber-950/90 dark:text-amber-200">
                <span className="min-w-0">外部CDNの読み込みを遮断しています。動かない場合はこちら</span>
                <button
                  type="button"
                  onClick={onAllowExternal}
                  className="min-h-9 shrink-0 rounded-xl bg-amber-600 px-3 text-[11px] font-semibold text-white hover:bg-amber-700"
                >
                  許可して再読み込み
                </button>
              </div>
            </div>
          )}
        </div>
      );
    }
    if (artifact.kind === "image") {
      return (
        <div className="grid h-full place-items-center overflow-auto bg-[repeating-conic-gradient(#f4f4f5_0_25%,transparent_0_50%)] bg-[length:20px_20px] p-4 dark:bg-[repeating-conic-gradient(#18181b_0_25%,transparent_0_50%)]">
          <img src={url} alt={artifact.name} className="max-h-full max-w-full object-contain" />
        </div>
      );
    }
    if (artifact.kind === "pdf") return <iframe title={artifact.name} src={url} className="h-full w-full border-0 bg-white" />;
    // Centered は文言用で、grid の place-items-center が中身を内容幅まで縮める。
    // audio は内容幅を持たないので 0 になり、再生器が押せなくなる（携帯で発覚）。
    if (artifact.kind === "audio") {
      return (
        <div className="flex h-full items-center justify-center p-6">
          <audio src={url} controls className="w-full max-w-sm" />
        </div>
      );
    }
    if (artifact.kind === "video") return <div className="grid h-full place-items-center bg-black p-2"><video src={url} controls className="max-h-full max-w-full" /></div>;
  }

  if (preview.isLoading) return <div className="grid h-full place-items-center"><Skeleton className="h-24 w-48 rounded-2xl" /></div>;
  if (artifact.kind === "table" && !sourceMode) return <TableView value={preview.data?.structuredPreview} />;
  const text = preview.data?.previewText;
  if (!text) {
    return (
      <Centered>
        <p className="text-sm text-zinc-500">プレビューできる内容がありません。サイズ上限（256KB）を超えている場合は保存して確認してください。</p>
      </Centered>
    );
  }
  const language = sourceMode && artifact.kind === "html" ? "xml" : artifact.language || artifact.kind;
  return <CodeViewer text={text} language={language} wrap={artifact.kind === "markdown" || artifact.kind === "text"} />;
}

function TableView({ value }: { value: unknown }) {
  const table = value as { headers?: string[]; rows?: string[][]; truncated?: boolean } | null;
  if (!table?.headers?.length) return <Centered><p className="text-sm text-zinc-500">表を解析できませんでした。</p></Centered>;
  return (
    <div className="h-full overflow-auto pb-24">
      <table className="min-w-full border-collapse text-xs">
        <thead className="sticky top-0 z-10">
          <tr>
            {table.headers.map((header, index) => (
              <th key={`${header}-${index}`} className="border-b border-zinc-200 bg-zinc-50 px-3 py-2 text-left font-semibold dark:border-zinc-800 dark:bg-zinc-800">{header}</th>
            ))}
          </tr>
        </thead>
        <tbody>
          {table.rows?.map((row, rowIndex) => (
            <tr key={rowIndex} className="odd:bg-zinc-50/60 dark:odd:bg-zinc-800/30">
              {row.map((cell, cellIndex) => (
                <td key={cellIndex} className="num max-w-64 break-words border-b border-zinc-100 px-3 py-1.5 dark:border-zinc-800/60">{cell}</td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
      {table.truncated && <p className="px-3 py-2 text-[11px] text-amber-600 dark:text-amber-400">先頭200行だけ表示しています。</p>}
    </div>
  );
}

function Dock({
  detail, artifact, sourceMode, fit, onToggleFit, running, onFiles, onReload, onToggleSource, onRun, machine, onMachine, onRuns, onInfo, onCast,
}: {
  detail: ProjectLabDetail;
  artifact: ProjectLabArtifact;
  sourceMode: boolean;
  fit: boolean;
  onToggleFit: () => void;
  running: boolean;
  onFiles: () => void;
  onReload: () => void;
  onToggleSource: () => void;
  onRun: () => void;
  machine: string;
  onMachine: (machine: string) => void;
  onRuns: () => void;
  onInfo: () => void;
  onCast: () => void;
}) {
  const [menuOpen, setMenuOpen] = useState(false);
  // プレビュー中のアプリ自身が画面下部にボタンを置くことがあるため、ドックは畳める。
  const [collapsed, setCollapsed] = useState(false);
  const menuRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!menuOpen) return;
    const close = (event: MouseEvent) => {
      if (!menuRef.current?.contains(event.target as Node)) setMenuOpen(false);
    };
    const onKey = (event: KeyboardEvent) => event.key === "Escape" && setMenuOpen(false);
    document.addEventListener("mousedown", close);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", close);
      document.removeEventListener("keydown", onKey);
    };
  }, [menuOpen]);

  const items: Array<{ label: string; onSelect: () => void }> = [
    ...(artifact.kind === "html" ? [{ label: sourceMode ? "プレビューに戻す" : "ソースを表示", onSelect: onToggleSource }] : []),
    { label: "声と立ち絵", onSelect: onCast },
    { label: "実行ログ", onSelect: onRuns },
    { label: "プロジェクト情報", onSelect: onInfo },
  ];

  if (collapsed) {
    return (
      <button
        type="button"
        onClick={() => setCollapsed(false)}
        aria-label="操作パネルを表示"
        className="absolute bottom-3 left-3 grid h-11 w-11 place-items-center rounded-full border border-zinc-200/80 bg-white/90 text-zinc-500 shadow-lg backdrop-blur dark:border-zinc-700/70 dark:bg-zinc-900/90"
      >
        <IconDots />
      </button>
    );
  }

  return (
    <div className="pointer-events-none absolute inset-x-0 bottom-0 flex flex-col items-center gap-1.5 p-3">
      {artifact.runnable && (
        <RunMachine stays={detail.staysHere?.[""]} value={machine} onChange={onMachine}
          className="pointer-events-auto w-full max-w-sm rounded-2xl border border-zinc-200/80 bg-white/90 p-2 shadow-lg backdrop-blur dark:border-zinc-700/70 dark:bg-zinc-900/90" />
      )}
      <div className="pointer-events-auto flex max-w-full items-center gap-1 rounded-2xl border border-zinc-200/80 bg-white/90 p-1.5 shadow-lg backdrop-blur dark:border-zinc-700/70 dark:bg-zinc-900/90">
        <button
          type="button"
          onClick={onFiles}
          className="flex min-h-10 min-w-0 items-center gap-2 rounded-xl px-2 hover:bg-zinc-100 dark:hover:bg-zinc-800"
        >
          <KindBadge artifact={artifact} size="xs" />
          <span className="min-w-0 max-w-[9rem] truncate text-xs font-medium sm:max-w-[16rem]">{artifact.name}</span>
        </button>
        <span className="h-6 w-px shrink-0 bg-zinc-200 dark:bg-zinc-700" />
        {artifact.kind === "html" && !sourceMode && (
          <>
            <button
              type="button"
              onClick={onToggleFit}
              aria-pressed={fit}
              title={fit ? "実寸に戻す（タップ操作は実寸が確実）" : "PC幅1024pxで全景を表示（縮小・操作は実寸推奨）"}
              className={`h-10 shrink-0 rounded-xl px-2.5 text-[11px] font-semibold ${
                fit ? "bg-zinc-100 text-zinc-700 dark:bg-zinc-800 dark:text-zinc-200" : "text-zinc-500 hover:bg-zinc-100 dark:hover:bg-zinc-800"
              }`}
            >
              {fit ? "全体" : "実寸"}
            </button>
            <button type="button" onClick={onReload} aria-label="プレビューを再読み込み" className="grid h-10 w-10 shrink-0 place-items-center rounded-xl text-zinc-500 hover:bg-zinc-100 dark:hover:bg-zinc-800">
              <IconRestart />
            </button>
          </>
        )}
        {artifact.runnable && (
          <button
            type="button"
            onClick={onRun}
            disabled={running}
            className="flex h-10 shrink-0 items-center gap-1.5 rounded-xl bg-accent-600 px-3 text-xs font-semibold text-white hover:bg-accent-700 disabled:opacity-40"
          >
            <IconPlay />
            {running ? "実行中" : "実行"}
          </button>
        )}
        <a
          href={projectLabApi.artifactUrl(detail.id, artifact.path, { download: true })}
          aria-label="保存"
          className="grid h-10 w-10 shrink-0 place-items-center rounded-xl text-zinc-500 hover:bg-zinc-100 dark:hover:bg-zinc-800"
        >
          <IconDownload />
        </a>
        <button
          type="button"
          onClick={() => setCollapsed(true)}
          aria-label="操作パネルを隠す"
          title="アプリの操作を邪魔する場合は隠せます"
          className="grid h-10 w-8 shrink-0 place-items-center rounded-xl text-zinc-400 hover:bg-zinc-100 dark:hover:bg-zinc-800"
        >
          <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" strokeWidth="2.4" strokeLinecap="round" strokeLinejoin="round" aria-hidden>
            <path d="m6 9 6 6 6-6" />
          </svg>
        </button>
        <div className="relative shrink-0" ref={menuRef}>
          <button
            type="button"
            aria-label="その他の操作"
            aria-haspopup="menu"
            aria-expanded={menuOpen}
            onClick={() => setMenuOpen((value) => !value)}
            className="grid h-10 w-10 place-items-center rounded-xl text-zinc-500 hover:bg-zinc-100 dark:hover:bg-zinc-800"
          >
            <IconDots />
          </button>
          {menuOpen && (
            <div role="menu" className="absolute bottom-full right-0 z-40 mb-2 w-44 overflow-hidden rounded-xl border border-zinc-200 bg-white py-1 shadow-xl dark:border-zinc-700 dark:bg-zinc-800">
              {items.map((item) => (
                <button
                  key={item.label}
                  role="menuitem"
                  onClick={() => {
                    setMenuOpen(false);
                    item.onSelect();
                  }}
                  className="block w-full px-4 py-2.5 text-left text-sm hover:bg-zinc-100 dark:hover:bg-zinc-700"
                >
                  {item.label}
                </button>
              ))}
            </div>
          )}
        </div>
      </div>
    </div>
  );
}

function FilesSheet({
  artifacts, selected, onSelect, onClose,
}: {
  artifacts: ProjectLabArtifact[];
  selected: string | null;
  onSelect: (path: string) => void;
  onClose: () => void;
}) {
  const [query, setQuery] = useState("");
  const [filter, setFilter] = useState<"all" | "artifact" | "code">("all");
  const [extension, setExtension] = useState("all");
  // 形式の一覧は **この企画に実際にあるもの** だけを並べる。固定の一覧にすると、
  // 一つも無い形式が選べてしまい、選んだ先が必ず空になる。
  //
  // 種類（成果物 / コード）で絞ったあとの数を出す。「コード」を選んでいるのに
  // PNG が 42 件と出ていたら、数の意味が無い。
  const byKind = artifacts.filter((item) => {
    if (filter === "code" && item.kind !== "code") return false;
    if (filter === "artifact" && item.kind === "code") return false;
    return true;
  });
  const extensionCounts = new Map<string, number>();
  for (const item of byKind) {
    const value = artifactExtension(item);
    if (!value) continue;
    extensionCounts.set(value, (extensionCounts.get(value) ?? 0) + 1);
  }
  // 多い順。同数なら名前順にして、開くたびに並びが変わらないようにする。
  const extensions = [...extensionCounts.entries()].sort(
    (left, right) => right[1] - left[1] || left[0].localeCompare(right[0]),
  );
  // 種類を切り替えて選んでいた形式が無くなったら、黙って「すべて」に戻す。
  // 残したままだと、一件も出ない一覧を見て「ファイルが消えた」と読まれる。
  const activeExtension = extension !== "all" && !extensionCounts.has(extension) ? "all" : extension;
  const filtered = byKind.filter((item) => {
    if (activeExtension !== "all" && artifactExtension(item) !== activeExtension) return false;
    return item.path.toLowerCase().includes(query.trim().toLowerCase());
  });
  return (
    <BottomSheet title="ファイル" onClose={onClose} stable>
      <div className="sticky top-0 -mx-5 mb-2 bg-white px-5 pb-2 dark:bg-zinc-900">
        <div className="flex items-center gap-2 rounded-xl bg-zinc-100 px-3 dark:bg-zinc-800">
          <IconSearch className="shrink-0 text-zinc-400" />
          <input
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            placeholder="ファイル名で絞り込み"
            aria-label="ファイル名で絞り込み"
            className="min-h-11 w-full bg-transparent text-sm outline-none"
          />
          {query && (
            <button type="button" aria-label="検索条件を消す" onClick={() => setQuery("")} className="shrink-0 text-zinc-400">
              <IconX />
            </button>
          )}
        </div>
        <div className="mt-2 flex flex-wrap items-center gap-1.5">
          {([["all", "すべて"], ["artifact", "成果物"], ["code", "コード"]] as const).map(([value, label]) => (
            <button
              key={value}
              type="button"
              onClick={() => setFilter(value)}
              aria-pressed={filter === value}
              className={`min-h-9 rounded-full px-3 text-xs font-medium ${
                filter === value ? "bg-accent-600 text-white" : "bg-zinc-100 text-zinc-600 dark:bg-zinc-800 dark:text-zinc-300"
              }`}
            >
              {label}
            </button>
          ))}
          {/* 形式での絞り込み。携帯で使うので、自前の吹き出しではなく select に
              する——iOS も Android も、こちらのほうが指で回せる本来の選択器が出る。 */}
          {extensions.length > 1 && (
            <label className="relative ml-auto inline-flex min-h-9 shrink-0 items-center">
              <span className="sr-only">ファイル形式で絞り込み</span>
              <select
                value={activeExtension}
                onChange={(event) => setExtension(event.target.value)}
                className={`min-h-9 appearance-none rounded-full py-0 pl-3 pr-7 text-xs font-medium outline-none ${
                  activeExtension === "all"
                    ? "bg-zinc-100 text-zinc-600 dark:bg-zinc-800 dark:text-zinc-300"
                    : "bg-accent-600 text-white"
                }`}
              >
                <option value="all">すべての形式</option>
                {extensions.map(([value, count]) => (
                  <option key={value} value={value}>{value}（{count}）</option>
                ))}
              </select>
              <span aria-hidden="true" className={`pointer-events-none absolute right-2.5 text-[9px] ${
                activeExtension === "all" ? "text-zinc-500 dark:text-zinc-400" : "text-white"
              }`}>▼</span>
            </label>
          )}
        </div>
      </div>
      {filtered.map((item) => (
        <FileRow key={item.path} artifact={item} selected={item.path === selected} onSelect={() => onSelect(item.path)} />
      ))}
      {filtered.length === 0 && <p className="py-6 text-center text-sm text-zinc-500">該当するファイルがありません</p>}
    </BottomSheet>
  );
}

function InfoPanel({
  detail, busy, onRunProfile, machine, onMachine, allowExternal, onToggleExternal, canExport, canPublish,
  canDelete, onDelete, canRename, onRename, castStart, copy,
}: {
  detail: ProjectLabDetail;
  busy: boolean;
  onRunProfile: (profile: { id: string; type: string }) => void;
  machine: string;
  onMachine: (machine: string) => void;
  allowExternal: boolean;
  onToggleExternal: (allow: boolean) => void;
  canExport: boolean;
  canPublish: boolean;
  canDelete: boolean;
  onDelete: () => void;
  canRename: boolean;
  onRename: (name: string) => Promise<void>;
  /** 人物がまだいないプロジェクトで「声と立ち絵」を始める入口（人物がいれば見出しの下の帯から入る） */
  castStart?: () => void;
  /** ほかの機械へ写す入口（使える機械があるときだけ） */
  copy?: { label: string; start: () => void };
}) {
  const profiles = detail.manifest?.profiles ?? [];
  return (
    <div className="px-2 pb-2 pt-1">
      <ProjectNameEditor key={detail.id} name={detail.name} canRename={canRename} onRename={onRename} />
      {detail.createdBy && <p className="mt-1"><CreatedByBadge createdBy={detail.createdBy} /></p>}
      <p className="mt-0.5 break-all font-mono text-[11px] text-zinc-400">{detail.path}</p>
      {detail.description && <p className="mt-2 text-sm text-zinc-600 dark:text-zinc-300">{detail.description}</p>}
      {castStart && <button type="button" onClick={castStart} className="mt-2 min-h-11 w-full rounded-xl border border-zinc-300 px-3 text-sm font-medium dark:border-zinc-700">声と立ち絵を始める</button>}
      {copy && <button type="button" onClick={copy.start} className="mt-2 min-h-11 w-full rounded-xl border border-zinc-300 px-3 text-sm font-medium dark:border-zinc-700">{copy.label}</button>}
      {copy && <MachineCopies only={detail.path.slice(detail.path.lastIndexOf("/") + 1)} />}
      <dl className="mt-3 grid grid-cols-2 gap-2">
        <Fact label="技術" value={detail.technologies.join(" · ") || "未検出"} />
        <Fact label="Git" value={detail.git ? `${detail.git.branch}${detail.git.dirty ? "（変更あり）" : detail.git.dirty === false ? "（clean）" : ""}` : "未使用"} />
        <Fact label="ファイル" value={`${detail.artifacts.length} 件`} />
        <Fact label="実行profile" value={`${profiles.length} 件`} />
      </dl>
      {detail.diagnostics.map((diagnostic) => (
        <p key={`${diagnostic.code}-${diagnostic.message}`} className="mt-2 rounded-xl bg-red-50 p-3 text-xs text-red-700 dark:bg-red-950/30 dark:text-red-300">
          <strong>{diagnostic.code}</strong> {diagnostic.message}
        </p>
      ))}
      {profiles.length > 0 && (
        <div className="mt-4 space-y-2">
          <h3 className="text-xs font-semibold uppercase tracking-wider text-zinc-400">実行profile</h3>
          {profiles.some((profile) => !detail.staysHere?.[profile.id]) && <RunMachine value={machine} onChange={onMachine} />}
          {profiles.map((profile) => {
            const runnable = ["cli", "test", "web"].includes(profile.type) && profile.command.length > 0 && profile.secretRefs.length === 0;
            return (
              <div key={profile.id} className="rounded-xl border border-zinc-200 p-3 dark:border-zinc-800">
                <div className="flex items-center gap-2">
                  <strong className="min-w-0 flex-1 truncate text-sm">{profile.label}</strong>
                  <span className="shrink-0 rounded bg-zinc-100 px-2 py-0.5 text-[10px] dark:bg-zinc-800">{profile.type}</span>
                  <button
                    type="button"
                    disabled={!runnable || busy}
                    onClick={() => onRunProfile(profile)}
                    className="min-h-9 shrink-0 rounded-xl bg-accent-600 px-3 text-xs font-semibold text-white disabled:opacity-40"
                  >
                    {profile.type === "web" ? "起動" : "実行"}
                  </button>
                </div>
                <p className="mt-1 break-all font-mono text-[10px] text-zinc-400">{profile.command.join(" ") || "commandなし"}</p>
                {runnable && detail.staysHere?.[profile.id] && <RunMachine stays={detail.staysHere[profile.id]} value="" onChange={onMachine} className="mt-1" />}
              </div>
            );
          })}
        </div>
      )}
      <label className="mt-4 flex items-start gap-2.5 rounded-xl border border-zinc-200 p-3 dark:border-zinc-800">
        <input
          type="checkbox"
          checked={allowExternal}
          onChange={(event) => onToggleExternal(event.target.checked)}
          className="mt-0.5 h-5 w-5 shrink-0 accent-current"
        />
        <span className="min-w-0">
          <span className="block text-xs font-medium">外部CDNを常に許可</span>
          <span className="mt-0.5 block text-[11px] leading-relaxed text-zinc-400">
            three.js などをCDNから読み込むページを、毎回の確認なしで表示します。プレビューは常に隔離（sandbox）のままなので、
            AONEXIS の情報へは到達できません。
          </span>
        </span>
      </label>
      <TeamSection projectId={detail.id} />
      {canExport && <ExportSection projectId={detail.id} />}
      {canPublish && <PublishSection projectId={detail.id} />}
      <p className="mt-3 text-[11px] leading-relaxed text-zinc-400">
        実行は隔離された systemd user unit（ホームは読み取り専用、書き込みはプロジェクト配下のみ）で行われ、ボタンを押したときだけ開始します。
      </p>
      {canDelete && (
        /* 取り消せない操作なので、他の操作と線で区切ってメニューのいちばん下へ置く。 */
        <div className="mt-3 border-t border-zinc-200 pt-3 dark:border-zinc-800">
          <button
            type="button"
            onClick={onDelete}
            className="min-h-11 w-full rounded-xl border border-red-300 px-3 text-sm font-medium text-red-600 hover:bg-red-50 dark:border-red-900 dark:text-red-400 dark:hover:bg-red-950/30"
          >
            プロジェクトを削除
          </button>
          <p className="mt-1.5 text-[11px] leading-relaxed text-zinc-400">
            フォルダごと消えます。実行中・公開中のものは削除できません。
          </p>
        </div>
      )}
    </div>
  );
}

/** プロジェクトをまとめてZIPで持ち出す。
 *
 * 押したらすぐ落とす、にはしない。ここはソース一式が対象なので、何が入って
 * 何が落ちたかを先に見せる。秘密情報は自動で落とすが、落とした事実が見えないと
 * 「入っているはずの file が無い」としか分からず、逆に落とし漏れにも気づけない。
 */
const TEAM_STATUS: Record<string, string> = {
  running: "進行中", done: "完了", stopped: "止まっている", failed: "失敗", limited: "上限で止まっている", blocked: "止まっている",
};
const TASK_STATUS: Record<string, string> = {
  todo: "待ち", doing: "作業中", review: "確認待ち", done: "完了", rejected: "差し戻し", blocked: "止まっている",
};

/** プロジェクトが Nexarch の AI チームの作業場所なら、チームの状態・仕事・チームのブランチの変更ファイルと差分を出す。
 *  チームの成果は作業場所の中の別のブランチ（nexarch/<チーム>）にあり、プロジェクトのファイル（元のブランチ）には出ない。
 *  2026-11-28 利用者「プロジェクトラボでチームの成果物を見れるようにしてほしい」。読むだけ。 */
export function TeamSection({ projectId }: { projectId: string }) {
  const [file, setFile] = useState<string | null>(null);
  const { data } = useQuery({ queryKey: ["project-lab-team", projectId], queryFn: () => projectLabApi.team(projectId),
    refetchInterval: 15_000 });
  const diff = useQuery({
    queryKey: ["project-lab-team-diff", projectId, file], queryFn: () => projectLabApi.teamDiff(projectId, file ?? ""),
    enabled: file !== null,
  });
  const team = data?.team;
  if (!team) return null;
  return (
    <div className="mt-4 rounded-xl border border-accent-200 p-3 dark:border-accent-900" data-project-team={team.id}>
      <div className="flex flex-wrap items-center gap-2">
        <span className="min-w-0 flex-1 text-xs font-semibold">AI チームの成果: {team.name}</span>
        <span className="rounded-full bg-zinc-100 px-2 py-0.5 text-[10px] dark:bg-zinc-800">
          {team.landed ? "取り込み済み" : TEAM_STATUS[team.leader_status] ?? (team.leader_status || "未開始")}
        </span>
        <a href={`/commander?team=${encodeURIComponent(team.id)}`} className="text-[11px] font-medium text-accent-600 underline dark:text-accent-400">
          Nexarch で開く
        </a>
      </div>
      {team.summary && <p className="mt-1.5 whitespace-pre-wrap text-[11px] leading-relaxed text-zinc-500">{team.summary}</p>}
      {team.team_branch && (
        <p className="mt-1.5 text-[11px] text-zinc-500">
          成果はブランチ <span className="font-mono">{team.team_branch}</span> にあります（元の <span className="font-mono">{team.base_branch}</span> から
          {team.files_error ? <> 変更ファイルを読めませんでした: {team.files_error}</>
            : <><span className="num"> +{team.added} −{team.removed}</span>・{team.files.length} ファイル</>}）
        </p>
      )}
      {team.files.length > 0 && (
        <ul className="mt-2 max-h-56 space-y-0.5 overflow-auto">
          {team.files.map((f) => (
            <li key={f.path}>
              <button type="button" onClick={() => setFile(file === f.path ? null : f.path)} aria-expanded={file === f.path}
                className={`flex min-h-9 w-full items-center gap-2 rounded-lg px-2 text-left text-[11px] hover:bg-zinc-50 dark:hover:bg-zinc-800 ${file === f.path ? "bg-zinc-100 dark:bg-zinc-800" : ""}`}>
                <span className="min-w-0 flex-1 truncate font-mono">{f.path}</span>
                <span className="num shrink-0 text-emerald-600">+{f.added ?? "?"}</span>
                <span className="num shrink-0 text-red-500">−{f.removed ?? "?"}</span>
              </button>
            </li>
          ))}
        </ul>
      )}
      {(team.outputs?.length ?? 0) > 0 && (
        <details className="mt-2" data-team-outputs>
          <summary className="cursor-pointer text-[11px] text-zinc-500">
            保管された成果物（絵など）{team.outputs?.length} 件・箱の片付けのあとも残ります
          </summary>
          <ul className="mt-1 max-h-56 space-y-0.5 overflow-auto">
            {team.outputs?.map((o) => (
              <li key={o.path}>
                <a href={projectLabApi.teamOutputUrl(projectId, o.path)} download
                  className="flex min-h-9 items-center gap-2 rounded-lg px-2 text-[11px] hover:bg-zinc-50 dark:hover:bg-zinc-800">
                  <span className="min-w-0 flex-1 truncate font-mono">{o.path}</span>
                  <span className="num shrink-0 text-zinc-500">{Math.ceil(o.size / 1024)} KB</span>
                </a>
              </li>
            ))}
          </ul>
        </details>
      )}
      {file && (
        <pre className="mt-2 max-h-80 overflow-auto rounded-lg bg-zinc-950 p-2 text-[10px] leading-relaxed text-zinc-100" data-team-diff>
          {diff.isLoading ? "読んでいます…" : (diff.data?.diff ?? "").split("\n").map((line, i) => (
            <span key={i} className={line.startsWith("+") && !line.startsWith("+++") ? "text-emerald-300"
              : line.startsWith("-") && !line.startsWith("---") ? "text-red-300" : line.startsWith("@@") ? "text-sky-300" : ""}>
              {line}{"\n"}
            </span>
          ))}
          {diff.data?.truncated && "…（長いので途中まで）"}
        </pre>
      )}
      {team.tasks.length > 0 && (
        <details className="mt-2">
          <summary className="cursor-pointer text-[11px] text-zinc-500">仕事 {team.tasks.length} 件</summary>
          <ul className="mt-1 space-y-0.5">
            {team.tasks.map((t) => (
              <li key={t.id} className="flex gap-2 text-[11px]">
                <span className="num shrink-0 text-zinc-400">#{t.id}</span>
                <span className="min-w-0 flex-1">{t.title}</span>
                <span className="shrink-0 text-zinc-500">{TASK_STATUS[t.status] ?? t.status}{t.model && `・${t.model}`}</span>
              </li>
            ))}
          </ul>
        </details>
      )}
    </div>
  );
}

function ExportSection({ projectId }: { projectId: string }) {
  const [open, setOpen] = useState(false);
  const [showExcluded, setShowExcluded] = useState(false);
  const plan = useQuery({
    queryKey: ["project-lab-export-plan", projectId],
    queryFn: () => projectLabApi.exportPlan(projectId),
    enabled: open,
  });

  return (
    <div className="mt-4 rounded-xl border border-zinc-200 p-3 dark:border-zinc-800">
      <div className="flex items-center gap-2">
        <span className="min-w-0 flex-1 text-xs font-medium">プロジェクトをZIPで書き出す</span>
        <button
          type="button"
          onClick={() => setOpen((value) => !value)}
          className="min-h-9 shrink-0 rounded-xl bg-zinc-100 px-3 text-xs font-semibold hover:bg-zinc-200 dark:bg-zinc-800 dark:hover:bg-zinc-700"
        >
          {open ? "閉じる" : "中身を確認"}
        </button>
      </div>
      {!open && (
        <p className="mt-1 text-[11px] leading-relaxed text-zinc-400">
          鍵や認証情報らしき file、node_modules や .git は自動で除外します。
        </p>
      )}
      {open && plan.isPending && <p className="mt-3 text-xs text-zinc-400">確認しています…</p>}
      {open && plan.isError && (
        <p className="mt-3 text-xs text-red-600 dark:text-red-400">
          {plan.error instanceof Error ? plan.error.message : "確認に失敗しました"}
        </p>
      )}
      {open && plan.data && (
        <div className="mt-3">
          <p className="text-xs">
            <strong>{plan.data.fileCount} 件</strong>（{formatBytes(plan.data.totalBytes)}）を書き出します。
          </p>
          {plan.data.excluded.length > 0 ? (
            <>
              <button
                type="button"
                onClick={() => setShowExcluded((value) => !value)}
                className="mt-1 text-[11px] text-accent-600 underline underline-offset-2 dark:text-accent-400"
              >
                {plan.data.excluded.length} 件を除外しました{showExcluded ? "（隠す）" : "（内訳を見る）"}
              </button>
              {showExcluded && (
                <ul className="mt-2 max-h-40 space-y-1 overflow-y-auto rounded-xl bg-zinc-100 p-2 dark:bg-zinc-800/60">
                  {plan.data.excluded.map((item) => (
                    <li key={item.path} className="text-[11px] leading-relaxed">
                      <span className="break-all font-mono">{item.path}</span>
                      <span className="text-zinc-400"> — {item.reason}</span>
                    </li>
                  ))}
                  {plan.data.excludedTruncated && (
                    <li className="text-[11px] text-zinc-400">… 以降は省略しました</li>
                  )}
                </ul>
              )}
            </>
          ) : (
            <p className="mt-1 text-[11px] text-zinc-400">除外した file はありません。</p>
          )}
          <a
            href={projectLabApi.archiveUrl(projectId)}
            className="mt-3 flex min-h-9 items-center justify-center gap-1.5 rounded-xl bg-accent-600 px-3 text-xs font-semibold text-white hover:bg-accent-700"
          >
            <IconDownload />
            ZIPをダウンロード
          </a>
        </div>
      )}
    </div>
  );
}

/** 公開先リポジトリ名の既定値。
 *
 *  `lab-` を付けて、Project Lab から公開したものだと一覧で分かるようにする。
 *  GitHub のリポジトリ名は英数字と `.` `-` `_` しか通らないので、プロジェクト名が
 *  日本語だと何も残らない。その場合は `lab-project` にして、利用者が直す前提にする
 *  （空欄を出すより、直せる形が出ている方が迷わない）。
 */
export function defaultRepositoryName(projectId: string): string {
  const slug = projectId
    .normalize("NFKD")
    .replace(/[^A-Za-z0-9._-]+/g, "-")
    .replace(/^[-._]+|[-._]+$/g, "")
    .replace(/-{2,}/g, "-")
    .slice(0, 90)
    .toLowerCase();
  return slug ? `lab-${slug}` : "lab-project";
}

/** 公開したページのアドレス。
 *
 * 公開してもアドレスが画面に残らないと、後から開く手段が無い。ここに置いて
 * コピーと移動（開く）をその場でできるようにする。取り下げも同じ場所に置く
 * ——公開した事実とその取り消しは、離して置くと見つからない。
 */
function PublishedAddress({
  state, onUnpublish, busy, onUpdate, updating, fileCount,
}: {
  state: ProjectLabPublishState;
  onUnpublish: () => void;
  busy: boolean;
  onUpdate: () => void;
  updating: boolean;
  fileCount?: number;
}) {
  const [copied, setCopied] = useState(false);
  const [confirming, setConfirming] = useState(false);
  const { show } = useToasts.getState();

  const copy = async () => {
    try {
      await navigator.clipboard.writeText(state.url);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1500);
    } catch {
      // 安全でない文脈（平文HTTP）では clipboard API が使えない。
      // 黙って何も起きないと壊れて見えるので、理由を出す。
      show("この接続ではコピーできません。長押しで選択してください", "error");
    }
  };

  return (
    <div className="rounded-xl border border-zinc-200 p-2.5 dark:border-zinc-800">
      <div className="flex items-center gap-2">
        <span className="text-[10px] font-semibold uppercase tracking-wider text-zinc-400">
          公開中
        </span>
        <span className="rounded bg-zinc-100 px-1.5 py-0.5 text-[10px] dark:bg-zinc-800">
          {state.visibility}
        </span>
      </div>
      <p className="mt-1 break-all font-mono text-[11px]">{state.url}</p>
      <div className="mt-2 flex flex-wrap gap-1.5">
        <button
          type="button"
          onClick={copy}
          className="min-h-9 rounded-xl bg-zinc-100 px-3 text-xs font-semibold hover:bg-zinc-200 dark:bg-zinc-800 dark:hover:bg-zinc-700"
        >
          {copied ? "コピーしました" : "URLをコピー"}
        </button>
        <a
          href={state.url}
          target="_blank"
          rel="noreferrer noopener"
          className="flex min-h-9 items-center rounded-xl bg-zinc-100 px-3 text-xs font-semibold hover:bg-zinc-200 dark:bg-zinc-800 dark:hover:bg-zinc-700"
        >
          開く
        </a>
        {/*
          出し直しに設定を選ばせない。初回に選ぶのは「どこへ、どこまで見せるか」
          であって、同じ場所への出し直しでそれは変わらない。毎回選ばせると、
          内容を差し替えるだけの操作に公開範囲の判断が紛れ込む。
        */}
        <button
          type="button"
          disabled={updating || busy}
          onClick={onUpdate}
          className="min-h-9 rounded-xl bg-violet-600 px-3 text-xs font-semibold text-white hover:bg-violet-700 disabled:opacity-40"
        >
          {updating ? "更新しています…" : "最新の内容に更新"}
        </button>
        <button
          type="button"
          disabled={busy}
          onClick={() => (confirming ? onUnpublish() : setConfirming(true))}
          className={`min-h-9 rounded-xl px-3 text-xs font-semibold disabled:opacity-40 ${
            confirming
              ? "bg-red-600 text-white hover:bg-red-700"
              : "text-red-600 hover:bg-red-50 dark:text-red-400 dark:hover:bg-red-950/30"
          }`}
        >
          {busy ? "取り下げ中…" : confirming ? "取り下げる（確定）" : "公開を取り下げる"}
        </button>
      </div>
      {!confirming && (
        <p className="mt-1.5 text-[11px] leading-relaxed text-zinc-400">
          更新は同じ場所（{state.repository} / {state.visibility}）へ、いまの
          {fileCount === undefined ? "" : ` ${fileCount} 件の`}file を出し直します。
          公開範囲を変えるときは、取り下げてから公開し直してください。
        </p>
      )}
      {confirming && !busy && (
        <p className="mt-1.5 text-[11px] leading-relaxed text-zinc-400">
          ページは 404 になり、公開していた内容も消えます。リポジトリ {state.repository} 自体は残ります。
        </p>
      )}
    </div>
  );
}

/** 静的ホスティング（GitHub Pages）へ公開する。
 *
 * ダウンロードとは別に置く。あちらは手元に落とすだけだが、こちらは押した瞬間に
 * インターネットへ出る。取り消しても索引や cache には残るので、
 *   1. 何が出るかを必ず先に見せる
 *   2. public / private は毎回選ばせる（既定値を持たない）
 * の2つは省かない。
 */
function PublishSection({ projectId }: { projectId: string }) {
  const [open, setOpen] = useState(false);
  const [directory, setDirectory] = useState<string | undefined>(undefined);
  const [repository, setRepository] = useState(() => defaultRepositoryName(projectId));
  const [visibility, setVisibility] = useState<"public" | "private" | "">("");
  const [showExcluded, setShowExcluded] = useState(false);
  const show = useToasts((state) => state.show);

  const plan = useQuery({
    queryKey: ["project-lab-publish-plan", projectId, directory],
    queryFn: () => projectLabApi.publishPlan(projectId, directory),
    enabled: open,
  });
  const queryClient = useQueryClient();
  const unpublish = useMutation({
    mutationFn: () => projectLabApi.unpublish(projectId),
    onSuccess: (result) => {
      // 何が残っているかで言い方を変える。public repository は API から Pages を
      // 止められないので、設定だけが残る（次に公開すると同じ URL が生き返る）。
      show(
        result.pagesSettingRemains
          ? `公開を取り下げました。${result.repository} の Pages 設定は残るので、再公開すると同じURLになります`
          : `公開を取り下げました。リポジトリ ${result.repository} は残っています`,
        "success",
      );
      queryClient.invalidateQueries({ queryKey: ["project-lab-publish-plan", projectId] });
    },
    onError: (error) => show(error instanceof Error ? error.message : "取り下げに失敗しました", "error"),
  });
  const update = useMutation({
    mutationFn: () => projectLabApi.republish(projectId),
    onSuccess: (state) => {
      show(`最新の内容を公開しました: ${state.url}`, "success");
      queryClient.invalidateQueries({ queryKey: ["project-lab-publish-plan", projectId] });
    },
    onError: (error) => show(error instanceof Error ? error.message : "更新に失敗しました", "error"),
  });
  const run = useMutation({
    mutationFn: () => projectLabApi.publish(projectId, {
      repository,
      visibility: visibility as "public" | "private",
      directory: directory ?? null,
    }),
    onSuccess: (state) => {
      show(`公開しました: ${state.url}`, "success");
      queryClient.invalidateQueries({ queryKey: ["project-lab-publish-plan", projectId] });
    },
    onError: (error) => show(error instanceof Error ? error.message : "公開に失敗しました", "error"),
  });

  const github = plan.data?.github;
  const blocked = github ? !github.available || !github.loggedIn : false;
  const ready = Boolean(plan.data?.hasIndex) && visibility !== "" && repository.trim() !== "" && !blocked;

  return (
    <div className="mt-3 rounded-xl border border-zinc-200 p-3 dark:border-zinc-800">
      <div className="flex items-center gap-2">
        <span className="min-w-0 flex-1 text-xs font-medium">静的サイトとして公開</span>
        <button
          type="button"
          onClick={() => setOpen((value) => !value)}
          className="min-h-9 shrink-0 rounded-xl bg-zinc-100 px-3 text-xs font-semibold hover:bg-zinc-200 dark:bg-zinc-800 dark:hover:bg-zinc-700"
        >
          {open ? "閉じる" : "公開の設定"}
        </button>
      </div>
      {!open && (
        <p className="mt-1 text-[11px] leading-relaxed text-zinc-400">
          GitHub Pages へ公開します。鍵や認証情報らしき file は自動で除外します。
        </p>
      )}
      {open && plan.isPending && <p className="mt-3 text-xs text-zinc-400">確認しています…</p>}
      {open && plan.isError && (
        <p className="mt-3 text-xs text-red-600 dark:text-red-400">
          {plan.error instanceof Error ? plan.error.message : "確認に失敗しました"}
        </p>
      )}
      {open && plan.data && (
        <div className="mt-3 space-y-3">
          {plan.data.current && (
            <PublishedAddress
              state={plan.data.current}
              onUnpublish={() => unpublish.mutate()}
              busy={unpublish.isPending}
              onUpdate={() => update.mutate()}
              updating={update.isPending}
              fileCount={plan.data.fileCount}
            />
          )}
          {blocked && (
            <p className="rounded-xl bg-red-50 p-2 text-[11px] text-red-700 dark:bg-red-950/30 dark:text-red-300">
              {github?.available
                ? "gh が GitHub にログインしていません。サーバー上で `gh auth login` を実行してください。"
                : "サーバーに gh CLI がありません。GitHub Pages への公開には gh が必要です。"}
            </p>
          )}

          <label className="block">
            <span className="text-[10px] font-semibold uppercase tracking-wider text-zinc-400">公開ディレクトリ</span>
            <select
              value={plan.data.directory}
              onChange={(event) => setDirectory(event.target.value)}
              className="mt-1 h-10 w-full rounded-xl border border-zinc-200 bg-transparent px-2 text-xs dark:border-zinc-700"
            >
              {plan.data.candidates.map((candidate) => (
                <option key={candidate.directory} value={candidate.directory}>
                  {candidate.directory === "" ? "（プロジェクト直下）" : candidate.directory}
                  {candidate.hasIndex ? " — index.html あり" : " — index.html なし"}
                </option>
              ))}
            </select>
          </label>
          {!plan.data.hasIndex && (
            <p className="text-[11px] text-amber-600 dark:text-amber-400">
              このディレクトリに index.html がありません。ビルド後の出力先を選んでください。
            </p>
          )}

          <label className="block">
            <span className="text-[10px] font-semibold uppercase tracking-wider text-zinc-400">リポジトリ名</span>
            <input
              value={repository}
              onChange={(event) => setRepository(event.target.value)}
              className="mt-1 h-10 w-full rounded-xl border border-zinc-200 bg-transparent px-2 font-mono text-xs dark:border-zinc-700"
            />
            {github?.account && (
              <span className="mt-1 block text-[11px] text-zinc-400">{github.account}/{repository || "…"} に push します</span>
            )}
          </label>

          <fieldset>
            <legend className="text-[10px] font-semibold uppercase tracking-wider text-zinc-400">公開範囲</legend>
            <div className="mt-1 space-y-1">
              {(["private", "public"] as const).map((value) => (
                <label key={value} className="flex items-start gap-2 text-[11px]">
                  <input
                    type="radio"
                    name={`visibility-${projectId}`}
                    checked={visibility === value}
                    onChange={() => setVisibility(value)}
                    className="mt-0.5 h-4 w-4 shrink-0 accent-current"
                  />
                  <span>
                    <strong>{value}</strong>
                    <span className="block text-zinc-400">
                      {value === "private"
                        ? "リポジトリは非公開。無料プランでは Pages が有効にできない場合があります。"
                        : "リポジトリごと世界に公開されます。中身を確認してから選んでください。"}
                    </span>
                  </span>
                </label>
              ))}
            </div>
          </fieldset>

          <div>
            <p className="text-xs">
              <strong>{plan.data.fileCount} 件</strong>（{formatBytes(plan.data.totalBytes)}）を公開します。
            </p>
            {plan.data.excluded.length > 0 && (
              <>
                <button
                  type="button"
                  onClick={() => setShowExcluded((value) => !value)}
                  className="mt-1 text-[11px] text-accent-600 underline underline-offset-2 dark:text-accent-400"
                >
                  {plan.data.excluded.length} 件を除外しました{showExcluded ? "（隠す）" : "（内訳を見る）"}
                </button>
                {showExcluded && (
                  <ul className="mt-2 max-h-40 space-y-1 overflow-y-auto rounded-xl bg-zinc-100 p-2 dark:bg-zinc-800/60">
                    {plan.data.excluded.map((item) => (
                      <li key={item.path} className="text-[11px] leading-relaxed">
                        <span className="break-all font-mono">{item.path}</span>
                        <span className="text-zinc-400"> — {item.reason}</span>
                      </li>
                    ))}
                  </ul>
                )}
              </>
            )}
          </div>

          <button
            type="button"
            disabled={!ready || run.isPending}
            onClick={() => run.mutate()}
            className="flex min-h-10 w-full items-center justify-center rounded-xl bg-accent-600 px-3 text-xs font-semibold text-white hover:bg-accent-700 disabled:opacity-40"
          >
            {run.isPending ? "公開しています…" : visibility === "" ? "公開範囲を選んでください" : `${visibility} で公開する`}
          </button>
        </div>
      )}
    </div>
  );
}

function Fact({ label, value }: { label: string; value: string }) {
  return (
    <div className="rounded-xl bg-zinc-100 px-3 py-2 dark:bg-zinc-800/60">
      <dt className="text-[10px] font-semibold uppercase tracking-wider text-zinc-400">{label}</dt>
      <dd className="mt-0.5 break-words text-sm">{value}</dd>
    </div>
  );
}

function RunsSheet({
  projectId, runs, openRun, onOpenRun, onClose,
}: {
  projectId: string | null;
  runs: ProjectLabRun[];
  openRun: number | null;
  onOpenRun: (id: number | null) => void;
  onClose: () => void;
}) {
  const queryClient = useQueryClient();
  const show = useToasts((state) => state.show);
  const current = runs.find((run) => run.id === openRun) ?? runs[0] ?? null;
  const active = current !== null && ACTIVE_STATES.includes(current.status);
  const logs = useQuery({
    queryKey: ["project-lab-run-logs", current?.id],
    queryFn: () => projectLabApi.runLogs(current?.id as number),
    enabled: current !== null,
    refetchInterval: active ? 1500 : false,
  });
  const cancel = useMutation({
    mutationFn: projectLabApi.cancelRun,
    onSuccess: () => void queryClient.invalidateQueries({ queryKey: ["project-lab-runs", projectId] }),
    onError: (error) => show(error instanceof Error ? error.message : "停止できません", "error"),
  });

  return (
    <BottomSheet title="実行" onClose={onClose} stable>
      {runs.length === 0 && <p className="py-6 text-center text-sm text-zinc-500">まだ実行していません。Python / JavaScript ファイルを開いて「実行」を押すと、ここにログが出ます。</p>}
      {runs.length > 0 && (
        <div className="-mx-1 mb-3 flex gap-1.5 overflow-x-auto px-1 pb-1">
          {runs.slice(0, 12).map((run) => (
            <button
              key={run.id}
              type="button"
              onClick={() => onOpenRun(run.id)}
              aria-pressed={current?.id === run.id}
              className={`min-h-9 shrink-0 rounded-full px-3 text-xs font-medium ${
                current?.id === run.id ? "bg-accent-600 text-white" : "bg-zinc-100 text-zinc-600 dark:bg-zinc-800 dark:text-zinc-300"
              }`}
            >
              #{run.id} {run.profileId}
            </button>
          ))}
        </div>
      )}
      {current && (
        <>
          <div className="mb-2 flex flex-wrap items-center gap-2">
            <StatusChip status={current.status} />
            {current.machine && <span data-run-on className="min-w-0 truncate text-xs font-semibold">{current.machine}</span>}
            <span className="num text-[11px] text-zinc-400">
              {new Date(current.startedAt).toLocaleString("ja-JP")}
              {current.elapsedMs !== null ? ` · ${current.elapsedMs} ms` : " · 実行中"}
              {current.exitCode !== null ? ` · exit ${current.exitCode}` : ""}
            </span>
            {active && (
              <button
                type="button"
                onClick={() => cancel.mutate(current.id)}
                disabled={cancel.isPending}
                className="ml-auto flex min-h-9 items-center gap-1 rounded-xl px-3 text-xs font-semibold text-red-600 hover:bg-red-50 disabled:opacity-40 dark:hover:bg-red-950/40"
              >
                <IconStop /> 停止
              </button>
            )}
          </div>
          <p className="mb-2 break-all font-mono text-[10px] text-zinc-400">{current.command.join(" ")}</p>
          {current.error && <p className="mb-2 rounded-xl bg-red-50 p-3 text-xs text-red-700 dark:bg-red-950/30 dark:text-red-300">{current.error}</p>}
          {current.profileType === "web" && current.previewReady && current.previewUrl && (
            <iframe title="Web preview" src={current.previewUrl} sandbox="allow-scripts allow-forms" className="mb-2 h-64 w-full rounded-xl border border-zinc-200 bg-white dark:border-zinc-700" />
          )}
          <pre className="max-h-[46dvh] overflow-auto whitespace-pre-wrap break-words rounded-xl bg-zinc-950 p-3 font-mono text-[11px] leading-relaxed text-zinc-100">
            {logs.isLoading ? "ログを読み込み中..." : logs.data?.logs || "出力はありません"}
          </pre>
          {current.artifacts.length > 0 && (
            <div className="mt-2 flex flex-wrap gap-1">
              {current.artifacts.map((item) => (
                <span key={item.id} className="rounded-md bg-zinc-100 px-2 py-1 text-[10px] dark:bg-zinc-800">{item.changeType}: {item.path}</span>
              ))}
            </div>
          )}
        </>
      )}
    </BottomSheet>
  );
}

function StatusChip({ status }: { status: ProjectLabRun["status"] }) {
  const tone = status === "SUCCEEDED"
    ? "bg-emerald-100 text-emerald-700 dark:bg-emerald-500/15 dark:text-emerald-300"
    : ACTIVE_STATES.includes(status)
      ? "bg-blue-100 text-blue-700 dark:bg-blue-500/15 dark:text-blue-300"
      : "bg-red-100 text-red-700 dark:bg-red-500/15 dark:text-red-300";
  return <span className={`rounded-full px-2.5 py-1 text-[10px] font-bold ${tone}`}>{status}</span>;
}
