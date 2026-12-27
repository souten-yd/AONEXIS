import { useEffect } from "react";
import { LoadingView } from "./components/Loader";
import {
  createBrowserRouter,
  Navigate,
  RouterProvider,
  useLocation,
} from "react-router-dom";
import { setUnauthorizedHandler } from "./api/client";
import { useMe, useMeta } from "./api/hooks";
import { useAuth } from "./stores";
import AppLayout from "./layouts/AppLayout";
import LoginPage from "./pages/Login";
import HomeRoute from "./pages/Home";
import { lazyPage, preloadPages } from "./lib/lazyPage";
import { MachineScope } from "./features/machines/MachineScope";

// 画面は開いたときに読む（最初に読むのは、入口・殻・Home だけ）。よく使う画面は、手の空いた時間に先に読んでおく。
const AppsPage = lazyPage(() => import("./pages/Apps"));
const LogsPage = lazyPage(() => import("./pages/Logs"));
const SystemPage = lazyPage(() => import("./pages/System"));
const SettingsPage = lazyPage(() => import("./pages/Settings"));
const FilesPage = lazyPage(() => import("./pages/Files"));
const TerminalPage = lazyPage(() => import("./pages/Terminal"));
const CommanderPage = lazyPage(() => import("./pages/Commander"));
const WorkflowsPage = lazyPage(() => import("./pages/Workflows"));
const WorkflowRunnerPage = lazyPage(() => import("./pages/WorkflowRunner"));
const RemotePage = lazyPage(() => import("./pages/Remote"));
const GitHubPage = lazyPage(() => import("./pages/GitHub"));
const KnowledgePage = lazyPage(() => import("./pages/Knowledge"));
const KnowledgeFlowPage = lazyPage(() => import("./pages/KnowledgeFlow"));
const PatentsPage = lazyPage(() => import("./pages/Patents"));
const PatentCasePage = lazyPage(() => import("./pages/PatentCase"));
const NewsPage = lazyPage(() => import("./pages/News"));
const NewsReaderPage = lazyPage(() => import("./pages/NewsReader"));
const NewsSourcesPage = lazyPage(() => import("./pages/NewsSources"));
const ModelsPage = lazyPage(() => import("./pages/Models"));
const AssistantPage = lazyPage(() => import("./pages/Assistant"));
const AddonHostPage = lazyPage(() => import("./pages/AddonHost"));
const OpenCodePage = lazyPage(() => import("./features/opencode/OpenCodePage"), <LoadingView label="OpenCode を読み込み中" />);
const DiagnosticsPage = lazyPage(() => import("./pages/Diagnostics"));
const RouteMapPage = lazyPage(() => import("./pages/RouteMap"));
const ApplicationsPage = lazyPage(() => import("./pages/Applications"));
const ProjectLabPage = lazyPage(() => import("./pages/ProjectLab"));
const ProjectCastPage = lazyPage(() => import("./features/projectlab/cast/CastPage"));

/** 先に読む順（よく使う順）。残りは開いたときに読む。 */
const PRELOAD = [AssistantPage, NewsPage, KnowledgePage, SettingsPage, AppsPage, ModelsPage, TerminalPage, CommanderPage, SystemPage,
  FilesPage, WorkflowsPage, PatentsPage, GitHubPage, RemotePage, LogsPage, ProjectLabPage, ApplicationsPage, DiagnosticsPage];

function RequireAuth({ children }: { children: React.ReactNode }) {
  const user = useAuth((s) => s.user);
  const setUser = useAuth((s) => s.setUser);
  const location = useLocation();
  const { data, isLoading, isError } = useMe(user === null);

  useEffect(() => {
    if (data) setUser(data);
  }, [data, setUser]);

  useEffect(() => {
    setUnauthorizedHandler(() => setUser(null));
  }, [setUser]);

  const resolvedUser = user ?? data;
  const signedIn = !!resolvedUser;
  useEffect(() => (signedIn ? preloadPages(PRELOAD) : undefined), [signedIn]);
  if (resolvedUser) {
    if (resolvedUser.totp_required && !resolvedUser.totp_enabled && !location.pathname.startsWith("/settings")) {
      return <Navigate to="/settings" replace />;
    }
    return <>{children}</>;
  }
  if (isLoading)
    return <LoadingView full />;
  if (isError || !data)
    return <Navigate to="/login" state={{ from: location }} replace />;
  return <>{children}</>;
}

/** 機能で切り替わる画面は、route ごと出し入れせずに中で判定する。
 *
 * route 表を作り直すと RouterProvider に別の router を渡すことになる。React Router は
 * router の差し替えを想定していないので、差し替わった瞬間に画面全体が消える。 */
function FeatureRoute({ feature, children }: { feature: string; children: React.ReactNode }) {
  const { data: meta, isLoading } = useMeta();
  if (isLoading) return <LoadingView />;
  if (!(meta?.enabled_features ?? []).includes(feature)) return <Navigate to="/" replace />;
  return <>{children}</>;
}

/** /opencode → /opencode-v2。クエリ（?session=…）はそのまま渡す。 */
function OpenCodeRedirect() {
  const location = useLocation();
  return <Navigate to={`/opencode-v2${location.search}`} replace />;
}

function buildRouter() {
  const featureRoutes = [];
  // OpenCode は v2 だけ。旧 v1 の /opencode（チャットからの ?session= を含む）は v2 画面へ送る。
  featureRoutes.push({
    path: "opencode-v2",
    element: <FeatureRoute feature="opencode-v2"><OpenCodePage runtime="v2" /></FeatureRoute>,
  });
  featureRoutes.push({ path: "opencode", element: <OpenCodeRedirect /> });
  return createBrowserRouter([
  { path: "/login", element: <LoginPage /> },
  {
    path: "/",
    element: (
      <RequireAuth>
        <AppLayout />
      </RequireAuth>
    ),
    children: [
      { index: true, element: <HomeRoute /> },
      { path: "apps", element: <AppsPage /> },
      { path: "logs", element: <LogsPage /> },
      { path: "diagnostics", element: <DiagnosticsPage /> },
      { path: "route-map", element: <RouteMapPage /> },
      // ほかの機械の物も開く画面（?on=<機械>）は、宛先と控えを機械ごとに分ける外枠に入れる
      { path: "files", element: <MachineScope><FilesPage /></MachineScope> },
      { path: "terminal", element: <MachineScope><TerminalPage /></MachineScope> },
      { path: "commander", element: <CommanderPage /> },
      { path: "workflows", element: <WorkflowsPage /> },
      { path: "runner", element: <WorkflowRunnerPage /> },
      { path: "workflows/:id", element: <WorkflowsPage /> },
      { path: "applications", element: <ApplicationsPage /> },
      { path: "project-lab", element: <MachineScope><ProjectLabPage /></MachineScope> },
      { path: "project-lab/:project/cast", element: <MachineScope><ProjectCastPage /></MachineScope> },
      { path: "project-lab/:project/cast/:person", element: <MachineScope><ProjectCastPage /></MachineScope> },
      { path: "remote", element: <RemotePage /> },
      { path: "github", element: <GitHubPage /> },
      { path: "knowledge", element: <KnowledgePage /> },
      { path: "knowledge/flow", element: <KnowledgeFlowPage /> },
      { path: "patents", element: <PatentsPage /> },
      { path: "patents/:id", element: <PatentCasePage /> },
      { path: "news", element: <NewsPage /> },
      { path: "news/sources", element: <NewsSourcesPage /> },
      { path: "news/read/:id", element: <NewsReaderPage /> },
      { path: "models", element: <ModelsPage /> },
      { path: "assistant", element: <MachineScope><AssistantPage /></MachineScope> },
      { path: "system", element: <SystemPage /> },
      { path: "settings", element: <SettingsPage /> },
      { path: "settings/:section", element: <SettingsPage /> },
      { path: "x/:addonId/:viewId/*", element: <AddonHostPage /> },
      ...featureRoutes,
      { path: "*", element: <Navigate to="/" replace /> },
    ],
  },
  ]);
}

// router は 1 度だけ作る。作り直すと画面が消えるため、module 直下に置いて固定する。
const router = buildRouter();

export default function App() {
  const { isLoading } = useMeta();
  if (isLoading) return <LoadingView full />;
  return <RouterProvider router={router} />;
}
