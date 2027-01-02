/** 手元と相手（pc）の 2 台を、同じ道・同じ名前の中身で模擬する（docs/one-desk.md の口の形）。
 *  - どちらの機械に、どの頼みが届いたかを log に残す。切り替えた後の頼みが別の機械へ行かないことを、ここで確かめる。
 *  - 相手が通す道の一覧（backend/app/addons/desk.py の ROUTES）があれば、無い道は 404 にして refused に残す。 */
import { existsSync, readFileSync } from "node:fs";
import type { Page, Route, WebSocketRoute } from "@playwright/test";

export type State = "ready" | "asleep" | "not_allowed" | "old_version" | "unreachable";
export interface Call { on: string; method: string; path: string; body: unknown; raw: string }
interface Message { id: string; role: "user" | "assistant"; content: string; status: string; thinking: string; error: string; job_id: string | null; meta: Record<string, unknown> }
interface Chat { id: string; title: string; updated_at: string; messages: Message[] }

const PNG = Buffer.from("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==", "base64");
const WRITES = new Set(["POST", "PUT", "PATCH", "DELETE"]);
const ROUTES_FILE = "../backend/app/addons/desk.py";

/** 相手が通す道。まだ無い枝では null（どれも通す）。 */
function allowed(): RegExp[] | null {
  if (!existsSync(ROUTES_FILE)) return null;
  const table = /ROUTES = """\n([\s\S]*?)"""/.exec(readFileSync(ROUTES_FILE, "utf8"))?.[1];
  return (table ?? "").trim().split("\n").flatMap((line) => {
    const words = line.trim().split(/\s+/).slice(1);          // 頭は、要る許可の種類
    const path = words.pop()!.replace(/\{\w+:path\}/g, ".+").replace(/\{\w+\}/g, "[^/]+");
    return words.map((method) => new RegExp(`^${method} /${path}$`));
  });
}

const now = (minutesAgo = 0) => new Date(Date.now() - minutesAgo * 60_000).toISOString().replace("Z", "");
export const message = (id: string, role: "user" | "assistant", content: string, extra: Partial<Message> = {}): Message =>
  ({ id, role, content, status: "completed", thinking: "", error: "", job_id: null, meta: {}, ...extra });

class Box {
  files = new Map<string, string>();
  projects: { id: string; name: string; model?: string }[] = [];
  /** 手元のほかの機械の AI（名前つきで一覧に並ぶ） */
  models: { id: string; name: string; machine: string; hint: string; off?: boolean }[] = [];
  code = true;
  chats: Chat[] = [];
  runs: Record<string, unknown>[] = [];
  terminals: Record<string, unknown>[] = [];
  uploads = new Map<string, { path: string; got: Buffer; size: number }>();
  /** 生成の流れ（返事の id → つながっている線） */
  streams = new Map<string, WebSocketRoute>();
  /** ファイルの置き場（config.yaml の files.allowed_roots）が 1 つも無い機械 */
  bare = false;
  /** 許した置き場 */
  roots: string[];
  constructor(readonly on: string, readonly root: string) { this.roots = [root]; }
}

export class Desk {
  readonly here = new Box("", "/data/work");
  readonly pc = new Box("pc", "/data/work");
  readonly log: Call[] = [];
  readonly refused: string[] = [];
  /** /at に並ぶ機械。空なら手元だけ。 */
  machines = [{ id: "pc", name: "推論PC", state: "ready" as State, can_wake: false, message: "", shell_refusal: "" }];
  wakes = 0;
  /** 次の答えを止めておく（切り替えの途中を作る）。道の一部 → 開ける約束。 */
  holds: { match: RegExp; until: Promise<void> }[] = [];
  /** 機械の間の写しの頼み（結果は jobs に置く） */
  readonly copies: { from: { machine: string; path: string }; to: { machine: string; path: string }; skip_rebuilt?: boolean }[] = [];
  jobs: Record<string, unknown>[] = [];
  /** 端末の線（つないだ順） */
  readonly shells: WebSocketRoute[] = [];
  private seq = 0;
  private readonly routes = allowed();

  constructor() {
    for (const box of [this.here, this.pc]) {
      const mark = box.on || "here";
      box.files.set("/data/work/notes.md", `# ${mark}\n`);
      box.files.set("/data/work/data/readme.txt", mark);
      box.projects = [{ id: "app", name: "app" }, { id: `only-${mark}`, name: `only-${mark}` }];
      box.chats = [{ id: "aaaaaaaaaaaaaaaa", title: `${mark} の会話`, updated_at: now(box.on ? 5 : 1), messages: [message(`u-${mark}`, "user", "頼み"), message(`a-${mark}`, "assistant", `${mark} の答え`)] }];
    }
    this.pc.chats.push({ id: "bbbbbbbbbbbbbbbb", title: "相手だけの会話", updated_at: now(60), messages: [message("u2", "user", "相手の頼み")] });
  }

  box(on: string) { return on ? this.pc : this.here; }
  /** その機械に届いた、変える頼み。 */
  writes(on: string) { return this.log.filter((call) => call.on === on && WRITES.has(call.method) && !/preview-token|chat\/route|searxng/.test(call.path)).map((call) => `${call.method} ${call.path}`); }
  /** 生成中の返事へ、流れの 1 行を送る。 */
  say(on: string, value: unknown) { for (const socket of this.box(on).streams.values()) socket.send(JSON.stringify(value)); }
  /** 生成中の返事を終える（読み直しても終わったまま）。 */
  finish(on: string, content: string, meta: Record<string, unknown> = {}) {
    const box = this.box(on);
    for (const chat of box.chats) for (const one of chat.messages) if (one.status === "generating") Object.assign(one, { content, status: "completed", job_id: null, meta: { ...one.meta, ...meta } });
    this.say(on, { type: "done", status: "succeeded", reply_completed: true });
    for (const socket of box.streams.values()) void socket.close();   // 本物も、終わると線を閉じる
    box.streams.clear();
  }
  hold(match: RegExp) { let open!: () => void; const until = new Promise<void>((done) => { open = done; }); this.holds.push({ match, until }); return open; }
  set(state: State, extra: Partial<{ can_wake: boolean; message: string; shell_refusal: string }> = {}) { this.machines = [{ ...this.machines[0], state, can_wake: state === "asleep", message: "", ...extra }]; }

  async install(page: Page) {
    await page.route(/\/api\/v1\/meta$/, async (route) => {
      const response = await route.fetch();
      const meta = await response.json();
      const features = new Set<string>([...(meta.enabled_features ?? []), "opencode-v2"]);
      if (!this.here.code) features.delete("opencode-v2");
      return route.fulfill({ response, json: { ...meta, enabled_features: [...features] } });
    });
    await page.route(/\/api\/v1\/at$/, (route) => route.fulfill({ json: this.machines }));
    await page.route(/\/api\/v1\/at\/transfers$/, (route) => {
      this.copies.push(route.request().postDataJSON());
      return route.fulfill({ status: 202, json: { id: "copy" } });
    });
    await page.route(/\/api\/v1\/inference-nodes\/pc\/wake$/, (route) => { this.wakes += 1; return route.fulfill({ json: { id: "pc" } }); });
    await page.route(/\/api\/v1\/commander\//, (route) => route.fulfill({ json: /teams\/attention/.test(route.request().url()) ? { items: [], total: 0 } : /team-machines/.test(route.request().url()) ? {} : { teams: [], items: [] } }));
    await page.route(/\/api\/v1\/workflows\/llm-endpoints$/, (route) => route.fulfill({ json: [{ base_url: "http://here.invalid/v1", models: ["auto"], managed: true, selected: true }] }));
    await page.route(/\/api\/v1\/(files|project-lab|chat|opencode|jobs|terminals|workflows\/model-choices)([/?]|$)/, (route) => this.answer(route, ""));
    await page.route(/\/api\/v1\/at\/pc\//, (route) => this.answer(route, "pc"));
    await page.routeWebSocket(/\/api\/v1\/(at\/pc\/)?(chat\/messages|terminals)\//, (socket) => {
      const [, at, path] = /\/api\/v1\/(at\/pc\/)?([^?]*)/.exec(socket.url())!;
      const on = at ? "pc" : "";
      this.log.push({ on, method: "WS", path: `/${path}`, body: null, raw: "" });
      const id = /chat\/messages\/([^/]+)\/stream/.exec(path)?.[1];
      if (id) this.box(on).streams.set(id, socket); else this.shells.push(socket);
    });
  }

  private async answer(route: Route, on: string) {
    const request = route.request();
    const url = new URL(request.url());
    const path = url.pathname.replace(on ? "/api/v1/at/pc" : "/api/v1", "");
    const raw = request.postDataBuffer()?.toString("latin1") ?? "";
    let body: unknown = null;
    try { body = request.postDataJSON(); } catch { /* 本文が JSON でない */ }
    this.log.push({ on, method: request.method(), path, body, raw });
    for (const { match, until } of this.holds) if (match.test(`${on} ${request.method()} ${path}`)) await until;
    const fail = (status: number, code: string, said: string) => route.fulfill({ status, json: { detail: { code, message: said } } }).catch(() => undefined);
    if (on) {
      const { state } = this.machines[0] ?? { state: "not_allowed" };
      if (state === "asleep") return route.fulfill({ status: 409, json: { detail: { code: "machine_asleep", message: "推論PC: 応答がありません（休んでいるか、電源が切れています）", can_wake: true } } });
      if (state === "old_version") return fail(409, "desk_version", "推論PC と版が違います");
      if (state === "not_allowed") return fail(403, "desk_not_allowed", "許可がありません");
      if (state === "unreachable") return fail(503, "machine_unreachable", "推論PC が応答しません");
      if (this.routes && !this.routes.some((one) => one.test(`${request.method()} ${decodeURIComponent(path)}`))) {
        this.refused.push(`${request.method()} ${path}`);
        return fail(404, "desk_not_offered", "この操作は、ほかの機械からは使えません");
      }
    }
    const json = (value: unknown, status = 200) => route.fulfill({ status, json: value }).catch(() => undefined);
    const reply = this.serve(this.box(on), request.method(), path, url.searchParams, (body ?? {}) as Record<string, unknown>, request.postDataBuffer());
    if (reply === undefined) return json({ detail: `模擬に無い道です: ${request.method()} ${path}` }, 404);
    if (Buffer.isBuffer(reply)) return route.fulfill({ contentType: "image/png", body: reply }).catch(() => undefined);
    return json(reply);
  }

  private serve(box: Box, method: string, path: string, query: URLSearchParams, body: Record<string, unknown>, bytes: Buffer | null): unknown {
    const mark = box.on || "here";
    const is = (verb: string, shape: RegExp) => (method === verb ? shape.exec(path) : null);
    let hit: RegExpExecArray | null;
    // ---- files
    const entry = (full: string, dir: boolean) => ({ name: full.split("/").pop(), path: full, is_dir: dir, is_symlink: false, size: dir ? 0 : (box.files.get(full) ?? "").length, mtime: 1_798_000_000, hidden: false });
    if (is("GET", /^\/files\/(presets)$/)) return box.bare ? [] : [{ id: "work", label: "作業", path: box.root }];
    if (is("GET", /^\/files\/roots$/)) return box.roots;
    if (is("GET", /^\/files\/list$/)) {
      const at = query.get("path") || box.root;
      const names = new Map<string, boolean>();
      for (const file of box.files.keys()) if (file.startsWith(`${at}/`)) { const [first, ...rest] = file.slice(at.length + 1).split("/"); names.set(first, rest.length > 0); }
      return { path: at, entries: [...names].map(([name, dir]) => entry(`${at}/${name}`, dir)) };
    }
    if (is("GET", /^\/files\/text$/)) return { content: box.files.get(query.get("path") ?? "") ?? "" };
    if (is("PUT", /^\/files\/text$/)) { box.files.set(String(body.path), String(body.content)); return { ok: true }; }
    if (is("DELETE", /^\/files$/)) { const at = query.get("path") ?? ""; for (const file of [...box.files.keys()]) if (file === at || file.startsWith(`${at}/`)) box.files.delete(file); return { ok: true }; }
    if (is("GET", /^\/files\/(trash|url-saves)$/)) return [];
    if (is("GET", /^\/files\/(download|preview)$/)) return PNG;
    if (is("POST", /^\/files\/directory$/)) return { ok: true };
    if (is("PATCH", /^\/files\/rename$/)) return { ok: true };
    if (is("POST", /^\/files\/uploads$/)) { const id = `up${++this.seq}-${mark}`; box.uploads.set(id, { path: `${body.directory}/${body.filename}`, got: Buffer.alloc(0), size: Number(body.size) }); return { id }; }
    if ((hit = is("PUT", /^\/files\/uploads\/([^/]+)\/chunk$/))) { const up = box.uploads.get(hit[1]); if (!up) return undefined; up.got = Buffer.concat([up.got, bytes ?? Buffer.alloc(0)]); return { received: up.got.length }; }
    if ((hit = is("POST", /^\/files\/uploads\/([^/]+)\/complete$/))) { const up = box.uploads.get(hit[1]); if (!up) return undefined; box.files.set(up.path, up.got.toString("latin1")); return { path: up.path }; }
    if ((hit = is("GET", /^\/files\/uploads\/([^/]+)$/))) { const up = box.uploads.get(hit[1]); return up && { received: up.got.length, size: up.size }; }
    if (is("DELETE", /^\/files\/uploads\/[^/]+$/)) return { ok: true };
    // ---- project-lab
    const summary = (p: { id: string; name: string }) => ({ id: p.id, name: p.name, description: "", createdBy: null, modifiedAt: "2026-12-28T06:00:00+00:00", technologies: ["python"], git: { branch: "main", dirty: false },
      diagnostics: [], capabilities: {}, artifactCount: 1, profileCount: 1 });
    const project = (id: string) => box.projects.find((p) => p.id === decodeURIComponent(id));
    if (is("GET", /^\/project-lab\/settings$/)) return { allow_external_preview: false, project_root: "/CodeDEV" };
    if (is("GET", /^\/project-lab\/projects$/)) return box.projects.map(summary);
    if (is("GET", /^\/project-lab\/runs$/)) return box.runs.filter((run) => run.projectId === query.get("project_id"));
    if ((hit = is("GET", /^\/project-lab\/runs\/(\d+)\/logs$/))) return { runId: Number(hit[1]), logs: `${mark} の記録` };
    if ((hit = is("GET", /^\/project-lab\/runs\/(\d+)$/))) return box.runs.find((run) => run.id === Number(hit![1]));
    if ((hit = is("POST", /^\/project-lab\/runs\/(\d+)\/cancel$/))) { const run = box.runs.find((one) => one.id === Number(hit![1])); if (run) run.status = "CANCELED"; return run; }
    if ((hit = is("PUT", /^\/project-lab\/projects\/([^/]+)\/name$/))) { const p = project(hit[1]); if (!p) return undefined; p.name = String(body.name); return p; }
    if ((hit = is("POST", /^\/project-lab\/projects\/([^/]+)\/(file-)?runs$/))) {
      const run = { id: ++this.seq, projectId: hit[1], projectName: hit[1], profileId: String(body.profile_id ?? ""), profileType: "command", status: "RUNNING", command: ["python", "main.py"], environmentNames: [], timeoutSeconds: 600,
        result: "", exitCode: null, error: "", startedAt: "2026-12-28T06:00:00+00:00", finishedAt: null, elapsedMs: 10, previewUrl: null, previewReady: false, artifacts: [] };
      box.runs.unshift(run); return run;
    }
    if (is("POST", /^\/project-lab\/projects\/[^/]+\/preview-token$/)) return { token: `tok-${mark}`, expires_in: 600 };
    if (is("GET", /^\/project-lab\/preview\//)) return PNG;
    if (is("GET", /^\/project-lab\/projects\/[^/]+\/previews\//)) return { path: "main.py", previewText: `print("${mark}")`, structuredPreview: null };
    if (is("GET", /^\/project-lab\/projects\/[^/]+\/(artifacts\/|archive)/)) return PNG;
    if (is("GET", /^\/project-lab\/projects\/[^/]+\/team$/)) return { team: null };
    if (is("GET", /^\/project-lab\/projects\/[^/]+\/cast\/summary$/)) return { project_name: "", addons: { sonic: {}, media: {} }, people: 0, with_voice: 0, review: 0, errors: 0, working: 0,
      lines: { first_time: true, todo: { people: 0, rows: 0, seconds: 0, stale: 0, missing: 0, incomplete: 0, names: [] }, review_rows: 0, review_people: 0, running: null } };
    if ((hit = is("GET", /^\/project-lab\/projects\/([^/]+)\/export-plan$/))) return { projectId: hit[1], fileCount: 1, totalBytes: 10, excluded: [], excludedTruncated: false };
    if ((hit = is("GET", /^\/project-lab\/projects\/([^/]+)$/))) { const p = project(hit[1]); return p && { ...summary(p), path: `/CodeDEV/${p.id}`,
      manifest: { schemaVersion: 1, name: p.name, description: "", profiles: [{ id: "main", label: "動かす", type: "command", command: ["python", "main.py"], cwd: ".", environmentNames: [], secretRefs: [], artifacts: [] }] },
      artifacts: [{ path: "main.py", name: "main.py", kind: "code", mimeType: "text/x-python", size: 20, modifiedAt: "2026-12-28T06:00:00+00:00", previewText: `print("${mark}")`, structuredPreview: null, runnable: true }] }; }
    if ((hit = is("DELETE", /^\/project-lab\/projects\/([^/]+)$/))) { const id = hit[1]; const p = project(id); box.projects = box.projects.filter((one) => one.id !== id); return { ok: true, id, name: p?.name ?? id }; }
    // ---- opencode・jobs・terminals
    if (is("GET", /^\/opencode\/status$/)) return { feature: { enabled: box.code } };
    if (is("GET", /^\/opencode\/projects$/)) return { root: "/CodeDEV", projects: box.projects.map((p) => ({ name: p.id, path: `/CodeDEV/${p.id}`, git: true, model: p.model ?? "" })) };
    if (is("POST", /^\/opencode\/projects$/)) { const id = String(body.name); if (!project(id)) box.projects.unshift({ id, name: id }); return { name: id, path: `/CodeDEV/${id}`, created: true, git: true }; }
    if (is("GET", /^\/opencode\/projects\/[^/]+\/usb$/)) return { mode: "off", devices: [] };
    if (is("GET", /^\/opencode\/devices$/)) return { devices: [] };
    if (is("GET", /^\/opencode\/workspaces(\/progress)?$/)) return { workspaces: [], active: 0 };
    if (is("GET", /^\/opencode\/workflow$/)) return {};
    if (is("GET", /^\/jobs$/)) return query.get("kind") === "files.machine_copy" ? this.jobs : [];
    if (is("POST", /^\/jobs\/[^/]+\/cancel$/)) return { ok: true };
    if (is("GET", /^\/terminals$/)) return { tmux: true, sessions: box.terminals };
    if (is("POST", /^\/terminals$/)) { const id = `t${++this.seq}`; box.terminals.push({ id, name: `端末 ${id}`, created_at: 1_798_000_000, attached: false, persistent: true, program: "zsh", cwd: "/data", pid: 1, activity_at: 1_798_000_000, alive: true, workload: "idle", engine: "v1" }); return { id }; }
    if ((hit = is("DELETE", /^\/terminals\/([^/]+)$/))) { const id = hit[1]; box.terminals = box.terminals.filter((one) => one.id !== id); return { ok: true }; }
    // ---- chat
    if (is("GET", /^\/workflows\/model-choices$/)) return { base_url: `http://${mark}.invalid/v1`, groups: [{ id: "local", label: "ローカル", models: [{ id: "auto", name: "自動", hint: "おまかせ", external: false, chat: true, code: true, detail: "" },
      ...box.models.map((m) => ({ ...m, external: false, chat: true, code: true, detail: "" }))] }], default_model: "", secret: query.get("secret") === "true", machine: "この機械", auto: "" };
    if (is("GET", /^\/chat\/opencode\/permission-mode$/)) return { mode: "auto" };
    if (is("GET", /^\/chat\/auto-resume$/)) return { enabled: true };
    if (is("POST", /^\/chat\/route$/)) return { mode: "chat", reason: "", steps: [], max_iterations: 1, decided_by: "rule" };
    if (is("GET", /^\/chat\/conversations$/)) return query.get("archived") ? [] : box.chats.map(({ messages: _, ...row }) => row);
    if (is("POST", /^\/chat\/conversations$/)) { const id = (++this.seq).toString(16).padStart(16, "c"); box.chats.unshift({ id, title: "新しいチャット", updated_at: now(), messages: [] }); return { id }; }
    const chat = (id: string) => box.chats.find((one) => one.id === id);
    if ((hit = is("PATCH", /^\/chat\/conversations\/([^/]+)$/))) { const one = chat(hit[1]); if (one && body.title) one.title = String(body.title); return one ?? undefined; }
    if ((hit = is("DELETE", /^\/chat\/conversations\/([^/]+)$/))) { const id = hit[1]; box.chats = box.chats.filter((one) => one.id !== id); return { ok: true }; }
    if ((hit = is("GET", /^\/chat\/conversations\/([^/]+)\/messages$/))) { const one = chat(hit[1]); return one && { conversation: { id: one.id, title: one.title, updated_at: one.updated_at, confidential: false }, messages: one.messages }; }
    if (is("GET", /^\/chat\/conversations\/[^/]+\/queue$/)) return { items: [], generating_message_id: null, held: false };
    if (is("POST", /^\/chat\/conversations\/[^/]+\/attachments$/)) return { kind: "image", id: "0123456789abcdef.png", name: "絵.png" };
    if (is("GET", /^\/chat\/conversations\/[^/]+\/attachments\//)) return PNG;
    if ((hit = is("POST", /^\/chat\/conversations\/([^/]+)\/send$/))) {
      const one = chat(hit[1]); if (!one) return undefined;
      const id = `r${++this.seq}-${mark}`; const job = `job-${id}`;
      one.title = String(body.content).slice(0, 20); one.updated_at = now();
      one.messages.push(message(`q${id}`, "user", String(body.content)), message(id, "assistant", "", { status: "generating", job_id: job, meta: { mode: body.mode, ...(body.code_project ? { project_path: `/CodeDEV/${body.code_project}` } : {}) } }));
      const made = body.mode === "code" ? String(body.code_project || "chat-auto") : "";                // 名前が無ければ、サーバーが付ける
      if (made && !project(made)) box.projects.unshift({ id: made, name: made });
      if (made && body.model_explicit) project(made)!.model = String(body.code_model || body.model);
      return { assistant_message_id: id, user_message_id: `q${id}`, job_id: job, ...(made ? { code_project: made } : {}) };
    }
    if (is("GET", /^\/chat\/conversations\/[^/]+\/opencode\/changes$/)) return { files: [{ file: "main.py", additions: 1, deletions: 0, status: "modified", patch: `@@ -1 +1,2 @@\n+${mark}` }] };
    if (is("POST", /^\/chat\/conversations\/[^/]+\/opencode\/(permission|revert)$/)) return { ok: true };
    return undefined;
  }
}
