import type { Page } from "@playwright/test";

/** PC 版の刷新（その 2: Apps・Files・GitHub・Logs・Remote・Workflows・News）の E2E 用の模擬。
 *  見本環境には中身がほとんど無いので、API の返事を差し替えて「いっぱいの姿」を作る。本物の GitHub・リモート接続にはつながない。 */
const MB = 1024 ** 2;
const json = (body: unknown) => ({ status: 200, contentType: "application/json", body: JSON.stringify(body) });

const runtime = (status: string, over: Record<string, unknown> = {}) => ({
  status, pid: status === "RUNNING" ? 4242 : null, uptime_seconds: status === "RUNNING" ? 3 * 86400 + 4 * 3600 : null, started_at: status === "RUNNING" ? "2026-12-23T08:12:00" : null,
  restart_count: 0, cpu_percent: null, memory_bytes: null, gpu_percent: null, vram_bytes: null, listening_ports: [], health: null, ...over,
});
const app = (id: number, name: string, rt: Record<string, unknown>, over: Record<string, unknown> = {}) => ({
  id, name, description: "", application_type: "python_script", icon_path: null, working_directory: "/srv/demo/" + id, executable_path: null, script_path: "main.py", python_path: "/srv/demo/venv/bin/python",
  url: null, web_port: null, arguments: ["--port", String(8000 + id)], environment_masked: {}, auto_start: true, restart_policy: "on-failure", stop_timeout_seconds: 10,
  health_check: { type: "none", host: "", port: null, url: "", expected_status: 200, body_contains: "", path: "", command_id: "", timeout_seconds: 5 },
  log_files: [], systemd_unit_name: `demo-${id}.service`, systemd_scope: "user", system_service_id: null, systemd_actions: ["start", "stop", "restart", "kill"],
  created_at: "2026-12-01T00:00:00", updated_at: "2026-12-20T00:00:00", runtime: rt, env_warnings: [], ...over,
});
export const demoApps = () => [
  app(1, "見本の Web サーバー", runtime("RUNNING", { cpu_percent: 12.4, memory_bytes: 820 * MB, listening_ports: [8001] }), { web_port: 8001, description: "社内の見本ページ" }),
  app(2, "画像の変換", runtime("RUNNING", { cpu_percent: 41, memory_bytes: 2300 * MB, gpu_percent: 38, vram_bytes: 6100 * MB, uptime_seconds: 740 })),
  app(3, "夜間の集計", runtime("STOPPED"), { auto_start: false }),
  app(4, "通知の中継", runtime("FAILED", { restart_count: 5 }), { env_warnings: ["環境変数 DEMO_TOKEN が空です"] }),
  app(5, "検索の索引", runtime("RUNNING", { cpu_percent: 3.1, memory_bytes: 410 * MB, uptime_seconds: 86400 * 12 })),
  app(6, "見本の資料", runtime("URL"), { application_type: "url_shortcut", url: "https://example.com/docs" }),
];
const LOG = [
  "2026-12-26 09:00:01 INFO  server started on :8001", "2026-12-26 09:00:02 INFO  worker 1 ready", "2026-12-26 09:02:11 INFO  GET /health 200 3ms",
  "2026-12-26 09:04:40 WARNING slow request 1.8s /report", "2026-12-26 09:05:02 INFO  GET /items 200 12ms", "2026-12-26 09:07:19 ERROR upstream timeout (demo)", "2026-12-26 09:07:20 INFO  retry ok",
];
export async function mockApps(page: Page, apps: unknown[] = demoApps()) {
  await page.route(/\/api\/v1\/apps(\?.*)?$/, (route) => (route.request().method() === "GET" ? route.fulfill(json(apps)) : route.fallback()));
  await page.route(/\/api\/v1\/apps\/\d+\/logs(\?.*)?$/, (route) => (route.request().method() === "GET" ? route.fulfill(json({ stream: "stdout", lines: Array.from({ length: 9 }, () => LOG).flat(), size_bytes: 4096 })) : route.fallback()));
  await page.route(/\/api\/v1\/apps\/\d+\/log-sources$/, (route) => route.fulfill(json([{ id: "stdout", label: "stdout", kind: "file", deletable: true }, { id: "stderr", label: "stderr", kind: "file", deletable: true }])));
}
export const demoLogLines = () => Array.from({ length: 40 }, () => LOG).flat();
