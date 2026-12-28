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

const now = () => Math.floor(Date.now() / 1000);
const repo = (id: number, name: string, message: string, ago: number, over: Record<string, unknown> = {}) => ({
  id, name, url: `https://github.com/example/${name}.git`, path: `/srv/demo/repos/${name}`,
  status: { ok: true, branch: "main", commit: (0xabc1230 + id * 7919).toString(16).slice(0, 7), commit_time: now() - ago, commit_message: message, dirty: false, ...over },
});
export const demoRepos = () => [
  repo(1, "sample-app", "画面の文言を直す", 3 * 3600),
  repo(2, "notes", "12 月の記録", 2 * 86400, { dirty: true }),
  repo(3, "tools", "変換の道具を追加", 5 * 86400, { branch: "dev" }),
  repo(4, "old-site", "", 0, { ok: false, error: "フォルダが見つかりません" }),
];
/** GitHub の画面の模擬。本物の GitHub にはつながない（一覧・ログイン状態・記録だけ返す）。 */
export async function mockGitHub(page: Page, repos: unknown[] = demoRepos()) {
  await page.route(/\/api\/v1\/gitrepos$/, (route) => (route.request().method() === "GET" ? route.fulfill(json(repos)) : route.fallback()));
  await page.route(/\/api\/v1\/gitrepos\/auth-status$/, (route) => route.fulfill(json({ available: true, logged_in: true, account: "example-user" })));
  await page.route(/\/api\/v1\/gitrepos\/\d+\/log$/, (route) => route.fulfill(json(
    ["画面の文言を直す", "一覧の並びを新しい順に", "試験を足す", "設定の読み込みを 1 か所に", "依存を更新", "最初の版"].map((message, i) => ({ sha: (0xfeed0000 + i * 104729).toString(16).padEnd(40, "0"), time: now() - (3 + i * 29) * 3600, message })),
  )));
}

const conn = (id: number, name: string, protocol: string, host: string, port: number, over: Record<string, unknown> = {}) => ({ id, name, protocol, host, port, username: "demo", has_password: true, is_self: false, ...over });
export const demoConnections = () => [
  conn(1, "ServerPC", "rdp", "localhost", 3389, { is_self: true }),
  conn(2, "作業用の Windows", "rdp", "192.0.2.10", 3389),
  conn(3, "検証のサーバー", "ssh", "192.0.2.20", 22, { has_password: false }),
  conn(4, "古い計測機", "vnc", "192.0.2.30", 5900),
];
/** Remote の画面の模擬。生の接続はしない（一覧と中継の状態だけ返す）。 */
export async function mockRemote(page: Page, connections: unknown[] = demoConnections(), status: Record<string, unknown> = {}) {
  await page.route(/\/api\/v1\/remote\/connections$/, (route) => (route.request().method() === "GET" ? route.fulfill(json(connections)) : route.fallback()));
  await page.route(/\/api\/v1\/remote\/status$/, (route) => route.fulfill(json({ guacd_available: true, guacd_install: "sudo apt install guacd", self_connection_configured: true, self_connection_available: true, self_connection_protocol: "rdp", self_connection_port: 3389, recovery_hint: null, ...status })));
}

const T0 = 1798250000;
const file = (name: string, size: number, ago: number, over: Record<string, unknown> = {}) => ({ name, path: `/mock/${name}`, is_dir: false, is_symlink: false, size, mtime: T0 - ago * 3600, hidden: false, ...over });
export const demoFiles = () => [
  file("project", 0, 2, { is_dir: true }), file("資料", 0, 30, { is_dir: true }), file("archive", 0, 400, { is_dir: true }),
  file("README.md", 2140, 1), file("設計メモ.md", 8300, 5), file("config.yaml", 640, 50), file("main.py", 4200, 3), file("report.pdf", 482000, 20),
  file("diagram.svg", 9200, 8), file("photo.png", 1840000, 70), file("voice.mp3", 3200000, 90), file("clip.mp4", 28400000, 120), file("bundle.zip", 12800000, 200), file("data.bin", 640000, 300),
];
const README = ["# 見本のプロジェクト", "", "これは画面の確認のための見本です。", "", "## 使い方", "", "1. フォルダを開く", "2. ファイルを選ぶと、右に下見が出ます", "3. 2 回押すと開きます", "",
  "```python", "def main() -> None:", "    print(\"hello\")", "```", "", ...Array.from({ length: 30 }, (_, i) => `- 項目 ${i + 1}: 見本の行です`)].join("\n");
const SVG = `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 640 400"><rect width="640" height="400" fill="#1b2430"/><g fill="none" stroke="#cdb98f" stroke-width="2"><rect x="60" y="70" width="160" height="90" rx="10"/><rect x="420" y="70" width="160" height="90" rx="10"/><rect x="240" y="250" width="160" height="90" rx="10"/><path d="M220 115h200M140 160l160 90M500 160l-160 90"/></g><g fill="#ecebe6" font-family="sans-serif" font-size="18" text-anchor="middle"><text x="140" y="122">入口</text><text x="500" y="122">処理</text><text x="320" y="302">保存</text></g></svg>`;
/** Files の画面の模擬。置き場は /mock だけ（本物のフォルダは読まない）。 */
export async function mockFiles(page: Page, entries: unknown[] = demoFiles()) {
  await page.route(/\/api\/v1\/files\/presets$/, (route) => route.fulfill(json([{ id: "mock", label: "見本の置き場", path: "/mock" }, { id: "mock2", label: "資料", path: "/mock/資料" }])));
  await page.route(/\/api\/v1\/files\/list\?/, (route) => { const path = new URL(route.request().url()).searchParams.get("path") ?? "/mock"; return route.fulfill(json({ path, entries: path === "/mock" ? entries : [] })); });
  await page.route(/\/api\/v1\/files\/text\?/, (route) => route.fulfill(json({ content: README })));
  await page.route(/\/api\/v1\/files\/preview\?/, (route) => route.fulfill({ status: 200, contentType: "image/svg+xml", body: SVG }));
  await page.route(/\/api\/v1\/files\/url-saves/, (route) => route.fulfill(json([])));
}

const node = (id: string, type: string, name: string, x: number, y: number) => ({ id, type, name, config: {}, position: { x, y } });
const flow = (id: number, name: string, nodes: unknown[], edges: [string, string][], over: Record<string, unknown> = {}) => ({
  id, name, description: "", definition: { nodes, edges: edges.map(([source, target]) => ({ source, target })) }, enabled: false, state: "draft", published_version: null, last_execution: null, ...over,
});
const run = (status: string, hoursAgo: number) => ({ id: 100 + hoursAgo, status, started_at: new Date(Date.now() - hoursAgo * 3600e3).toISOString(), finished_at: new Date(Date.now() - hoursAgo * 3600e3 + 42e3).toISOString() });
export const demoWorkflows = () => [
  flow(1, "朝のまとめ", [node("t", "trigger", "毎朝 7:00", 80, 160), node("a", "http_request", "見出しを取る", 330, 80), node("b", "http_request", "天気を取る", 330, 240), node("c", "llm", "要約する", 590, 160), node("d", "notify", "通知する", 850, 160)],
    [["t", "a"], ["t", "b"], ["a", "c"], ["b", "c"], ["c", "d"]], { description: "朝の見出しと天気を集めて、短くまとめて通知します。", enabled: true, state: "published", published_version: 3, last_execution: run("SUCCEEDED", 2) }),
  flow(2, "受け取った資料の整理", [node("t", "trigger", "フォルダの変化", 80, 160), node("a", "file_read", "読む", 330, 160), node("b", "llm", "分類する", 590, 160), node("c", "file_write", "置き場へ移す", 850, 100), node("d", "notify", "知らせる", 850, 230)],
    [["t", "a"], ["a", "b"], ["b", "c"], ["b", "d"]], { state: "published", published_version: 1, last_execution: run("FAILED", 5) }),
  flow(3, "夜のバックアップ", [node("t", "trigger", "毎晩 2:00", 80, 160), node("a", "command", "書き出す", 330, 160), node("b", "notify", "結果を知らせる", 590, 160)], [["t", "a"], ["a", "b"]], { enabled: true, state: "published", published_version: 2, last_execution: run("SUCCEEDED", 9) }),
  flow(4, "下書き: 週の振り返り", [node("t", "trigger", "手動", 80, 160)], []),
];
/** Workflows の一覧の模擬（編集できる人の一覧）。 */
export async function mockWorkflows(page: Page, workflows: unknown[] = demoWorkflows()) {
  await page.route(/\/api\/v1\/workflows$/, (route) => (route.request().method() === "GET" ? route.fulfill(json(workflows)) : route.fallback()));
}

/** 公開したワークフローのアプリ（Runner）の模擬。 */
export async function mockRunner(page: Page) {
  await page.route(/\/api\/v1\/workflow-runner\/1$/, (route) => route.fulfill(json({
    id: 1, name: "朝のまとめ", description: "朝の見出しと天気を集めて、短くまとめて通知します。", version: 3, published_at: "2026-12-20T07:00:00Z", enabled: true, input_count: 2, output_count: 1, side_effects: ["read", "external"],
    input_schema: { "x-control-deck-fields": [{ key: "topic", label: "話題", type: "text", required: true, default: "ローカル LLM" }, { key: "length", label: "長さ", type: "select", options: "短く,ふつう,くわしく", default: "短く" }] },
    output_schema: { "x-control-deck-outputs": [{ name: "summary", type: "text", title: "まとめ" }] },
  })));
  await page.route(/\/api\/v1\/workflow-runner\/1\/runs/, (route) => route.fulfill(json([3, 2, 1].map((id) => ({ id, status: id === 2 ? "FAILED" : "SUCCEEDED", trigger_type: "manual", started_at: `2026-12-2${3 + id}T07:00:00Z`, finished_at: `2026-12-2${3 + id}T07:00:40Z` })))));
}

// ---- News（読む画面・取得先の管理）----
const ago = (hours: number) => new Date(Date.now() - hours * 3_600_000).toISOString().replace(/\.\d+Z$/, "Z");

/** 読む画面（/news/read/1）: 見出しつきの訳し終えた記事。一覧（新着）は support/news-mock.ts の mockNews を先に呼んでおく。 */
export async function mockReader(page: Page) {
  const para = (src: string, ja: string) => ({ t: "p", src, ja });
  const blocks = [
    para("A new Qwen model was released today with GGUF builds available from day one.", "Qwen の新しいモデルが今日公開され、GGUF 版も初日から配られています。量子化の済んだ版がそろっているので、手元の機械ですぐ試せます。"),
    { t: "h", level: 2, src: "What changed", ja: "何が変わったか" },
    para("The context window grew and the tokenizer was revised.", "文脈の長さが伸び、トークナイザーが見直されました。長い資料をそのまま読ませても、途中で話がずれにくくなっています。"),
    { t: "ul", src: "Longer context\nFaster decoding\nSmaller memory", ja: "文脈が長い\n復号が速い\nメモリが小さい" },
    { t: "h", level: 2, src: "Running locally", ja: "手元で動かす" },
    para("llama.cpp works out of the box; other runtimes follow.", "llama.cpp ではそのまま動きます。ほかのランタイムも順に対応する見込みです。"),
    { t: "code", src: "llama-server -m qwen-new-q4.gguf -c 32768" },
    { t: "h", level: 2, src: "Benchmarks", ja: "測った値" },
    para("Early numbers show a modest but consistent gain.", "初めの数字では、控えめながら一貫した伸びが出ています。量子化による落ち込みも小さく、同じメモリで 1 段上の大きさを選べます。"),
    { t: "q", src: "Measure on your own workload.", ja: "自分の仕事で測ること。" },
  ];
  await page.route(/\/api\/v1\/news\/items\/1\/reader$/, (route) => route.fulfill({ json: {
    item: { id: 1, title: "Qwen の新しいモデルが公開、GGUF 版の配布も同時に始まる", source: "ITmedia NEWS", kind: "news", published_at: ago(0.6), url: "https://example.com/qwen", image_url: null },
    status: "ready", working: false, phase: "", excerpt: "", blocks, summary: "Qwen の新しいモデルが公開された。\nGGUF 版が初日から配られ、llama.cpp でそのまま動く。\n同じメモリで 1 段上の大きさを選べる。",
    progress: { done: 9, total: 9 }, remaining: 0, domain: "example.com", source_url: "https://example.com/qwen", lang: "en", error: "", llm_error: "", model: "",
  } }));
}

/** 取得先の管理（/news/sources）: 正常・失敗中・止まっている・無効が混ざった一覧。 */
export async function mockNewsSources(page: Page, count = 14) {
  const names = ["公式ブログ", "リリースの更新", "研究の速報", "フォーラムの話題", "ハードの記事", "開発ツールの更新", "特許の公報"];
  const items = Array.from({ length: count }, (_, i) => {
    const kind = i % 3 === 1 ? "github" : "rss"; const bad = i === 2; const old = i === 5; const off = i === 9;
    return {
      key: `${kind}:src-${i}`, kind, value: kind === "github" ? `example/repo-${i}` : `https://site-${i}.example/feed.xml`, name: `${names[i % names.length]} ${i + 1}`, format: kind, domain: kind === "github" ? "github.com" : `site-${i}.example`,
      enabled: !off, interval: i % 4 === 0 ? 30 : 0, groups: [i % 2 ? "gh-llm" : "ai-official"], last_at: off ? "" : ago(0.2 + i * 0.3), last_ok_at: off ? "" : old ? ago(24 * 20) : ago(0.2 + i * 0.3),
      last_ok: off ? null : !bad, last_error: bad ? "HTTP 403" : "", last_count: bad ? 0 : 12, last_status: bad ? 403 : 200, last_skipped: "",
      week: off ? [null, null, null, null, null, null, null] : bad ? [100, 80, 40, 0, 0, 0, 0] : [100, 100, 90, 100, 100, 100, 100], total: 40 + i * 37,
    };
  });
  await page.route(/\/api\/v1\/news\/sources\/manage$/, (r) => r.fulfill({ json: { items, groups: [{ id: "ai-official", label: "AI・公式", hint: "", count: 7 }, { id: "gh-llm", label: "GitHub・LLM推論", hint: "", count: 7 }],
    default_interval: 30, reddit_key: true, limit: 500, interval_range: [5, 10080], running: false, formats: { rss: "RSS/Atom", github: "GitHub" } } }));
}
