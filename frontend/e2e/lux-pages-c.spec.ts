// 目的: PC 版の刷新（Lux・docs/design-lux-desktop.md）で作り直した画面（Login・Assistant・Patent・Project Lab・App Studio・Nexarch・
//   ルートマップ・資料→知識→アイデア）の型が守られていること。
//   - 幅 1360px〜 だけ新しい並びになり、1280px では前の並びのまま（新しい部品が出ない）。
//   - 右を空にしない: 作業の机は脇に文脈の列、空の姿は「次の一手」と「できること」。
//   - 守りの印を減らさない: 秘密の会話は脇の列にも出る。守る資料の出典に印が付く。
//   - Assistant の「試せること」は入力欄に書き出しを入れるだけで、送らない。
//   - 横にはみ出さない。
// 根拠: 2026-12-26 利用者「PC 版の画面を特別に大刷新して、大画面を活かした構成にし、ラグジュアリーに楽しく、使いやすい UI/UX に」。
//   Nexarch は API を全部差し替える（本物の tmux・CLI に触らない。差し替えの外へ出た通信は止めて 0 件を確かめる）。
//   Assistant の中身のある会話も差し替え（モデルへ送らない）。ほかは検証用インスタンスの空の姿。
//   画面写真: SHOTS_DIR を指定すると、そこへ撮る（コミットしない）。
// 対象: file:frontend/src/pages/Login.tsx, file:frontend/src/features/workflows/AssistantDesk.tsx, file:frontend/src/pages/Patents.tsx,
//   file:frontend/src/pages/ProjectLab.tsx, file:frontend/src/pages/Applications.tsx, file:frontend/src/pages/Commander.tsx,
//   file:frontend/src/pages/RouteMap.tsx, file:frontend/src/pages/KnowledgeFlow.tsx
import { expect, test, type Locator, type Page } from "@playwright/test";
import { establishSession, hasSession } from "./support/session";

const SHOTS = process.env.SHOTS_DIR;
const shot = async (page: Page, name: string) => { if (SHOTS) await page.screenshot({ path: `${SHOTS}/${name}.jpg`, type: "jpeg", quality: 84 }); };
const noOverflow = (page: Page) => page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth);
const box = async (target: Locator) => { const b = await target.boundingBox(); if (!b) throw new Error("見えていません"); return { l: b.x, t: b.y, r: b.x + b.width, b: b.y + b.height }; };
const wide = async (page: Page, w = 1440, h = 900) => { await page.setViewportSize({ width: w, height: h }); await page.addInitScript(() => { try { localStorage.removeItem("cd-chat-conversation"); } catch { /* 無くてよい */ } }); };

test("Login: 1440 は広間と舞台の 2 列・入力で文字盤が回る。1280 は前のまま", async ({ browser }) => {
  const context = await browser.newContext({ baseURL: process.env.CONTROL_DECK_E2E_URL ?? "http://127.0.0.1:8765", viewport: { width: 1440, height: 900 } });
  const page = await context.newPage();
  await page.goto("/login");
  const hall = page.getByTestId("login-hall");
  await expect(hall.getByRole("heading", { level: 2 })).toBeVisible();
  const [h, f] = [await box(hall), await box(page.getByRole("button", { name: "ログイン", exact: true }))];
  expect(f.l, "欄は広間の右").toBeGreaterThanOrEqual(h.r);
  const turn = () => hall.locator(".lg-dial").evaluate((el) => (el as HTMLElement).style.getPropertyValue("--turn"));
  const before = await turn();
  await page.getByLabel("パスワード").fill("abcdef");
  expect(await turn(), "入力した字数だけ回る").not.toBe(before);
  await page.getByLabel("パスワード").fill("");
  expect(await noOverflow(page)).toBe(true);
  await shot(page, "login-1440");
  await page.setViewportSize({ width: 1280, height: 800 });
  await expect(hall).toHaveCount(0);
  await expect(page.getByLabel("ユーザー名")).toBeVisible();
  await context.close();
});

test("Assistant: 新しい会話はあいさつ・試せること・続きから、脇に文脈の列。試せることは送らない。1280 は前のまま", async ({ page, context }) => {
  test.skip(!hasSession(), "E2E credentials required");
  await establishSession(page, context);
  await wide(page);
  const posts: string[] = [];
  page.on("request", (r) => { if (r.method() === "POST" && /\/api\/v1\/chat\//.test(r.url())) posts.push(r.url()); });
  await page.goto("/assistant");
  const shell = page.locator("[data-assistant-shell]");
  const welcome = page.getByTestId("assistant-welcome");
  await expect(welcome.getByRole("heading", { level: 2 })).toBeVisible();
  await expect(welcome.getByRole("region", { name: "試せること" }).getByRole("button").first()).toBeVisible();
  await expect(welcome.getByRole("region", { name: "続きから" })).toBeVisible();
  const side = shell.locator("[data-assistant-context]");
  await expect(side).toBeVisible();
  await expect(side.getByText("この機械のモデルで答えます")).toBeVisible();
  const [m, s] = [await box(shell.locator("[data-assistant-main]")), await box(side)];
  expect(s.l, "文脈の列は会話の右").toBeGreaterThanOrEqual(m.r - 1);
  // 試せること: 入力欄に書き出しが入るだけ。送らない
  await welcome.locator("[data-starter=think]").click();
  const composer = shell.locator("[data-assistant-composer] textarea");
  await expect(composer).toHaveValue(/論点を整理/);
  await expect(composer).toBeFocused();
  await expect(shell.locator("[data-assistant-empty]")).toBeVisible();
  expect(posts, "押しただけでは送らない").toEqual([]);
  expect(await noOverflow(page)).toBe(true);
  await shot(page, "assistant-new-1440");
  await composer.fill("");
  await page.setViewportSize({ width: 1280, height: 800 });
  await expect(side).toBeHidden();
  await expect(welcome).toBeHidden();
  await expect(shell.locator("[data-assistant-empty]")).toBeVisible();
});

test("Assistant: 中身のある秘密の会話は、脇の列に秘密の印と出典（守る資料に印）が出る", async ({ page, context }) => {
  test.skip(!hasSession(), "E2E credentials required");
  await establishSession(page, context);
  await page.setViewportSize({ width: 1920, height: 1080 });
  const cid = "ace00000000c0001";
  await page.addInitScript((id) => localStorage.setItem("cd-chat-conversation", id), cid);
  const base = { status: "completed", thinking: "", job_id: null, error: "", created_at: "2026-12-15T00:00:00Z" };
  const web = { reference_id: "R1", title: "合成 Web の出典", source: "Web", url: "https://example.invalid/a" };
  const open = { reference_id: "D1", kind: "document", source: "Knowledge", title: "合成の公開資料", excerpt: "抜粋", url: "" };
  const guarded = { reference_id: "D2", kind: "document", source: "Knowledge", title: "合成の守る資料", excerpt: "目次", url: "", protected_doc: true };
  await page.route(`**/api/v1/chat/conversations/${cid}/messages`, (route) => route.fulfill({ json: { conversation: { id: cid, title: "Lux の机の見本", confidential: true }, messages: [
    { ...base, role: "user", id: "ace00000000c0011", content: "静かに冷やす方法は。", meta: {} },
    { ...base, role: "assistant", id: "ace00000000c0012", content: "先読みとヒステリシスを組み合わせます。[R1][D1][D2]", meta: { sources: [web], knowledge_sources: [open, guarded] } },
  ] } }));
  await page.goto("/assistant");
  const side = page.locator("[data-assistant-context]");
  await expect(side.getByText("秘密の会話", { exact: true })).toBeVisible();
  const sources = side.locator("[data-assistant-context-sources]");
  await expect(sources.getByText("合成 Web の出典")).toBeVisible();
  await expect(sources.getByRole("link", { name: /合成 Web の出典/ })).toHaveAttribute("rel", /noreferrer/);
  await expect(sources.locator("li[data-guarded]")).toHaveCount(1);
  await expect(sources.getByText(/守る資料 1 件/)).toBeVisible();
  // 上の行の鍵の印も減っていない
  await expect(page.locator("[data-secret-lock=locked]")).toBeVisible();
  expect(await noOverflow(page)).toBe(true);
  await shot(page, "assistant-full-1920");
});

test("Patent: 1440 の案件は盤（空なら次の一手とできること）、公報は右を空にしない。1280 は前のまま", async ({ page, context }) => {
  test.skip(!hasSession(), "E2E credentials required");
  await establishSession(page, context);
  await wide(page);
  await page.goto("/patents");
  const root = page.getByTestId("patents-page");
  await expect(root).toHaveAttribute("data-layout", "board");
  const empty = page.getByTestId("patent-empty");
  const cases = page.getByTestId("patent-cases");
  await expect(empty.or(cases).first()).toBeVisible();
  if (await empty.isVisible()) await expect(empty.getByRole("button").first()).toBeVisible();
  else { const [c, s] = [await box(cases), await box(page.getByTestId("patent-side"))]; expect(s.l, "脇の列は案件の右").toBeGreaterThanOrEqual(c.r - 1); }
  expect(await noOverflow(page)).toBe(true);
  await shot(page, "patents-board-1440");
  await page.getByRole("button", { name: "公報", exact: true }).click();
  await expect(root).toHaveAttribute("data-layout", "split");
  await expect(page.locator(".lx-split-detail")).not.toBeEmpty();
  await shot(page, "patents-docs-1440");
  await page.setViewportSize({ width: 1280, height: 800 });
  await expect(root).toHaveCount(0);
});

test("Project Lab と App Studio: 1440 の空の姿は次の一手とできること。1280 は前のまま", async ({ page, context }) => {
  test.skip(!hasSession(), "E2E credentials required");
  await establishSession(page, context);
  await wide(page);
  await page.route(/\/api\/v1\/project-lab\/projects$/, (r) => r.fulfill({ json: [] }));      // 前の試験が残した物に左右されない
  await page.goto("/project-lab");
  const lab = page.getByTestId("lab-overview");
  await expect(lab).toBeVisible();
  await expect(lab.getByRole("link", { name: /AI アシスタントで作る/ })).toBeVisible();
  expect(await noOverflow(page)).toBe(true);
  await shot(page, "project-lab-empty-1440");
  await page.setViewportSize({ width: 1280, height: 800 });
  await expect(lab).toHaveCount(0);
  await expect(page.getByTestId("lab-side")).toHaveCount(0);

  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto("/applications");
  const studio = page.getByTestId("studio-desk");
  await expect(studio).toBeVisible();
  if ((await studio.getAttribute("data-empty")) !== null) {
    await expect(page.getByTestId("studio-overview")).toBeVisible();
    await expect(page.getByTestId("studio-overview").getByRole("link", { name: /Workflows を開く/ }).or(page.getByTestId("studio-overview").getByRole("button", { name: /Workflows を開く/ })).first()).toBeVisible();
  } else await expect(page.getByTestId("studio-export")).toHaveCount(1);
  expect(await noOverflow(page)).toBe(true);
  await shot(page, "app-studio-1440");
  await page.setViewportSize({ width: 1280, height: 800 });
  await expect(studio).toHaveCount(0);
});

test("ルートマップと資料→知識→アイデア: 1440 は横に並ぶ", async ({ page, context }) => {
  test.skip(!hasSession(), "E2E credentials required");
  await establishSession(page, context);
  await wide(page);
  await page.goto("/route-map");
  await expect(page.getByTestId("route-summary")).toBeVisible();
  const [areas, hubs] = [await box(page.getByTestId("route-areas")), await box(page.getByTestId("route-hubs"))];
  expect(hubs.l, "よく通る所は分野の右").toBeGreaterThanOrEqual(areas.r - 1);
  expect(await noOverflow(page)).toBe(true);
  await shot(page, "route-map-1440");
  await page.setViewportSize({ width: 1280, height: 800 });
  const [a2, h2] = [await box(page.getByTestId("route-areas")), await box(page.getByTestId("route-hubs"))];
  expect(h2.t, "1280 では分野の下").toBeGreaterThanOrEqual(a2.b - 1);

  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto("/knowledge/flow");
  await expect(page.getByTestId("flow-desk")).toBeVisible();
  const cols = [await box(page.getByTestId("flow-col-source")), await box(page.getByTestId("flow-col-knowledge")), await box(page.getByTestId("flow-col-idea"))];
  expect(cols[1].l).toBeGreaterThanOrEqual(cols[0].r - 1); expect(cols[2].l).toBeGreaterThanOrEqual(cols[1].r - 1);
  expect(Math.abs(cols[0].t - cols[2].t), "3 列の上端がそろう").toBeLessThanOrEqual(2);
  expect(await noOverflow(page)).toBe(true);
  await shot(page, "knowledge-flow-1440");
});

test("Nexarch: 1440 の空の姿は次の一手、脇に「コンソールの今」。1280 は前のまま（API は全部差し替え）", async ({ page, context }) => {
  test.skip(!hasSession(), "E2E credentials required");
  await establishSession(page, context);
  await wide(page);
  const leaks: string[] = [];
  // 差し替えの外の commander／端末／RunPod の通信は止めて数える（本物の tmux・CLI に触らない）
  await page.route(/\/api\/v1\/(commander|terminals|terminal|runpod)/, (route) => { leaks.push(`${route.request().method()} ${new URL(route.request().url()).pathname}`); return route.abort(); });
  await page.routeWebSocket(/\/api\/v1\/(commander|terminals|terminal)/, (ws) => { leaks.push(`WS ${new URL(ws.url()).pathname}`); ws.close(); });
  await page.route(/\/api\/v1\/runpod/, (route) => route.fulfill({ json: { configured: false, pods: [], enabled: false } }));
  await page.route(/\/api\/v1\/commander\//, (route) => {
    const path = new URL(route.request().url()).pathname.replace("/api/v1/commander/", "");
    if (route.request().method() !== "GET") { leaks.push(`${route.request().method()} ${path}`); return route.abort(); }
    if (path === "clis") return route.fulfill({ json: { clis: [{ id: "claude", name: "Claude Code", executable: "claude", installed: true, multi_account: true }] } });
    if (path === "consoles") return route.fulfill({ json: { consoles: [] } });
    if (path === "teams") return route.fulfill({ json: { teams: [] } });
    if (path === "teams/attention") return route.fulfill({ json: { count: 0, items: [] } });
    if (path === "settings") return route.fulfill({ json: { resume_message: "続けてください", default_resume_message: "続けてください", auto_restore: true } });
    if (path.startsWith("accounts/")) return route.fulfill({ json: { accounts: [] } });
    return route.fulfill({ json: {} });
  });
  await page.goto("/commander");
  const empty = page.getByTestId("nexarch-empty");
  await expect(empty).toBeVisible();
  await expect(empty.getByRole("button", { name: /コンソールを開く/ })).toBeVisible();
  await expect(page.getByTestId("nexarch-side")).toBeVisible();
  expect(await noOverflow(page)).toBe(true);
  await shot(page, "nexarch-empty-1440");
  await page.setViewportSize({ width: 1280, height: 800 });
  await expect(empty).toBeHidden();
  await expect(page.getByTestId("nexarch-side")).toBeHidden();
  expect(leaks, "差し替えの外へ出た通信").toEqual([]);
});
