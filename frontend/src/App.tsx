import { lazy, Suspense, useEffect } from "react";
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
import AppsPage from "./pages/Apps";
import LogsPage from "./pages/Logs";
import SystemPage from "./pages/System";
import SettingsPage from "./pages/Settings";
import FilesPage from "./pages/Files";
import TerminalPage from "./pages/Terminal";
import CommanderPage from "./pages/Commander";
import WorkflowsPage from "./pages/Workflows";
import WorkflowRunnerPage from "./pages/WorkflowRunner";
import RemotePage from "./pages/Remote";
import GitHubPage from "./pages/GitHub";
import KnowledgePage from "./pages/Knowledge";
const PatentsPage = lazy(() => import("./pages/Patents"));
const NewsPage = lazy(() => import("./pages/News"));
const NewsReaderPage = lazy(() => import("./pages/NewsReader"));
const NewsSourcesPage = lazy(() => import("./pages/NewsSources"));
const PatentCasePage = lazy(() => import("./pages/PatentCase"));
const KnowledgeFlowPage = lazy(() => import("./pages/KnowledgeFlow"));
import ModelsPage from "./pages/Models";
import AssistantPage from "./pages/Assistant";
import AddonHostPage from "./pages/AddonHost";

/** 再デプロイ後、開きっぱなしの旧画面は消えたchunkを読みに行き
 *  "Importing a module script failed" で落ちる。1度だけ自動再読み込みして復帰する。 */
function lazyPage<P extends object>(load: () => Promise<{ default: React.ComponentType<P> }>) {
  return lazy<React.ComponentType<P>>(async () => {
    try {
      return await load();
    } catch (error) {
      const last = Number(sessionStorage.getItem("cd-chunk-reload") || 0);
      if (Date.now() - last > 10_000) {
        sessionStorage.setItem("cd-chunk-reload", String(Date.now()));
        location.reload();
        await new Promise(() => {});  // reload完了までエラー画面を出さない
      }
      throw error;
    }
  });
}

const OpenCodePage = lazyPage(() => import("./features/opencode/OpenCodePage"));
const DiagnosticsPage = lazyPage(() => import("./pages/Diagnostics"));
const RouteMapPage = lazyPage(() => import("./pages/RouteMap"));
const ApplicationsPage = lazyPage(() => import("./pages/Applications"));
const ProjectLabPage = lazyPage(() => import("./pages/ProjectLab"));
const ProjectCastPage = lazyPage(() => import("./features/projectlab/cast/CastPage"));

function LazyPage({ children }: { children: React.ReactNode }) {
  return <Suspense fallback={<LoadingView />}>{children}</Suspense>;
}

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
    element: <FeatureRoute feature="opencode-v2"><Suspense fallback={<LoadingView label="OpenCode を読み込み中" />}><OpenCodePage runtime="v2" /></Suspense></FeatureRoute>,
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
      { path: "diagnostics", element: <Suspense fallback={null}><DiagnosticsPage /></Suspense> },
      { path: "route-map", element: <Suspense fallback={null}><RouteMapPage /></Suspense> },
      { path: "files", element: <FilesPage /> },
      { path: "terminal", element: <TerminalPage /> },
      { path: "commander", element: <CommanderPage /> },
      { path: "workflows", element: <WorkflowsPage /> },
      { path: "runner", element: <WorkflowRunnerPage /> },
      { path: "workflows/:id", element: <WorkflowsPage /> },
      { path: "applications", element: <LazyPage><ApplicationsPage /></LazyPage> },
      { path: "project-lab", element: <LazyPage><ProjectLabPage /></LazyPage> },
      { path: "project-lab/:project/cast", element: <LazyPage><ProjectCastPage /></LazyPage> },
      { path: "project-lab/:project/cast/:person", element: <LazyPage><ProjectCastPage /></LazyPage> },
      { path: "remote", element: <RemotePage /> },
      { path: "github", element: <GitHubPage /> },
      { path: "knowledge", element: <KnowledgePage /> },
      { path: "knowledge/flow", element: <LazyPage><KnowledgeFlowPage /></LazyPage> },
      { path: "patents", element: <LazyPage><PatentsPage /></LazyPage> },
      { path: "patents/:id", element: <LazyPage><PatentCasePage /></LazyPage> },
      { path: "news", element: <LazyPage><NewsPage /></LazyPage> },
      { path: "news/sources", element: <LazyPage><NewsSourcesPage /></LazyPage> },
      { path: "news/read/:id", element: <LazyPage><NewsReaderPage /></LazyPage> },
      { path: "models", element: <ModelsPage /> },
      { path: "assistant", element: <AssistantPage /> },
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
