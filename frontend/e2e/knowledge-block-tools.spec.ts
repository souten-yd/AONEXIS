import { expect, test, type Page } from "@playwright/test";
import fs from "node:fs";
import path from "node:path";
import { establishSession, hasSession } from "./support/session";
import { mockSearch } from "./support/searchMock";
import { stubDocumentSidecars } from "./support/knowledgeDocs";

/** 図表 1 つ単位の読み直し（読み取りハーネス）: 軽量な原本の見比べの下の「図表の読み直し」から、
 *  読み直す → 今の読みと並べて表示 → 採る／戻す。「崩れている」の印。
 *
 *  目的（利用者 2026-12-02「図が崩れていた場合個別に再変換できるようにして」「普段は目立たせず・390px でも押せる大きさ」）:
 *  - 普段は閉じた「図表の読み直し」だけ（エキスパートでなければ）。開くとこのページの表・グラフが並ぶ。
 *  - 「読み直す」で Job が走り、終わると今の読みと新しい読みが並び、「この読みを採る」で採れる。
 *  - 操作のボタンは 390px でも 44px 以上。横にはみ出さない。
 *  応答は page.route で差し替える（検証用インスタンスには文書が無い）。写真は環境変数 BLOCK_PHOTO_DIR があれば撮る。 */

const ONE_PX_WEBP = Buffer.from("UklGRiIAAABXRUJQVlA4IBYAAAAwAQCdASoBAAEADsD+JaQAA3AAAAAA", "base64");
const CSS = ".dx-pg{position:relative;container-type:inline-size;border:1px solid #ccc;width:100%}";

function detail() {
  return {
    ref: "standards:1", title: "MIL-STD-704F", collection: "規格", collection_kind: "standard", source: "704f.pdf", url: "",
    sensitivity: "public", basis: "source", ai_use: "allowed", text: "本文", text_truncated: false, chunk_count: 1,
    meta: {}, identifiers: [], references: [], annotations: [], analysis_kinds: {}, related: [],
    assets: [{ sha256: "b".repeat(64), role: "original", ord: 0, mime: "application/pdf", bytes: 1, url: "/x.pdf", meta: {} }],
  };
}

async function stub(page: Page, opts: { vlmOk?: boolean } = {}) {
  const state = { current: "v0", reextracted: false, adopted: false, methods: [] as string[] };
  const calls: string[] = [];
  await mockSearch(page, [{ ref: "standards:1", title: "MIL-STD-704F", exact: true, protected: false, excerpt: "704F" }]);
  await page.route("**/api/v1/knowledge/assets/**", (route) => route.fulfill({ body: ONE_PX_WEBP, contentType: "image/webp" }));
  await page.route("**/api/v1/jobs/**", (route) => route.fulfill({ json: { id: "j1", kind: "knowledge.block_reextract", title: "x", status: "succeeded", progress: {}, error: "" } }));
  await page.route("**/api/v1/knowledge/documents/**", async (route) => {
    const url = new URL(route.request().url());
    const method = route.request().method();
    calls.push(`${method} ${url.pathname}`);
    const p = url.pathname;
    if (p.endsWith("/original.webp")) return route.fulfill({ body: ONE_PX_WEBP, contentType: "image/webp" });
    if (p.endsWith("/rebuilt")) return route.fulfill({ json: { page: 1, mode: "layout", css: CSS, html: `<div class="dx"><div class="dx-pg" style="aspect-ratio:595/842"></div></div>` } });
    if (p.endsWith("/layout")) return route.fulfill({ json: { layout: { engine: "light", page_count: 1, pages: [{ n: 1, w: 595, h: 842, method: "text", tables: 1, figures: 1 }], vlm_ok: opts.vlmOk ?? true } } });
    if (p.endsWith("/tables")) return route.fulfill({ json: { tables: [{ id: "t1", page: 1, bbox: [0, 0, 1, 1], rows: [["a", "b"]] }] } });
    if (p.endsWith("/graphs")) return route.fulfill({ json: { graphs: [{ id: "g1_1", page: 1, title: "FIGURE 4", method: "raster", score: 0.99, unconfirmed: false, warnings: [], curves: [] }] } });
    if (p.endsWith("/reextract")) { state.reextracted = true; state.methods.push(JSON.parse(route.request().postData() ?? "{}").method); return route.fulfill({ status: 201, json: { job_id: "j1" } }); }
    if (p.endsWith("/adopt")) { state.current = "v1"; state.adopted = true; return route.fulfill({ json: summary() }); }
    if (p.endsWith("/revert")) { state.current = "v0"; return route.fulfill({ json: summary() }); }
    if (p.endsWith("/flag")) return route.fulfill({ json: { ...summary(), flagged: ["raster"] } });
    if (p.endsWith("/versions")) return route.fulfill({ json: summary() });
    if (p.endsWith("/preview")) {
      const candidate = url.searchParams.get("version");
      return route.fulfill({ json: { ...summary(), page: 1, classification: { kind: "graph_with_table", reason: "グラフの中に数値の表がある" }, not_table: false,
        shown: { curves: [{ name: "Overvoltage Limit", markdown: "| 時間 | 電圧 | 確認 |\n|---|---|---|\n| 0.05 | 180 | 文字層で確認 |" }], method: state.current === "v1" ? "vector" : "raster" },
        original_rows: null,
        candidate: candidate ? { curves: [{ name: "Overvoltage Limit", markdown: "| 時間 | 電圧 | 確認 |\n|---|---|---|\n| 0.05 | 180.2 | 測定 |" }], method: "vector" } : null } });
    }
    if (p.endsWith("/map") || p.endsWith("/links") || p.endsWith("/essences")) {
      return route.fulfill({ json: p.endsWith("/map") ? { nodes: [], edges: [], hops: 1, truncated: false, limits: { nodes: 61, edges: 60 }, kinds: {}, relations: {} } : p.endsWith("/links") ? { links: [] } : { essences: [], kinds: {} } });
    }
    return route.fulfill({ json: detail() });
  });
  await stubDocumentSidecars(page);
  function summary() {
    return { block_id: "g1_1", kind: "graph", current: state.current, flagged: [], methods: { chosen: "raster", reason: "raster が最高点", methods: { raster: { score: 0.99, seconds: 0.1, reason: "画素の追跡" }, vector: { score: null, seconds: 0, reason: "使えない" } } },
      versions: [{ id: "v0", method: "raster", at: 1, score: 0.99 }, ...(state.reextracted ? [{ id: "v1", method: "vector", at: 2, score: 0.97 }] : [])] };
  }
  return { state, calls };
}

async function open(page: Page) {
  await page.goto("/knowledge");
  await page.getByPlaceholder(/言葉・公報番号・規格番号で探す/).fill("704F");
  await page.getByRole("button", { name: "探す", exact: true }).last().click();
  await page.getByRole("button", { name: "MIL-STD-704F" }).first().click();
  const sheet = page.getByRole("dialog");
  await expect(sheet.getByRole("heading", { name: "MIL-STD-704F" })).toBeVisible();
  // 2026-12-04: 軽量な原本は「読む」の読み方「原本」の中
  await sheet.getByTestId("doc-read-original").click();
  return sheet;
}

for (const width of [1280, 390]) {
  test(`文書: 図表を読み直して、今の読みと並べ、採る（${width}px）`, async ({ page, context }) => {
    test.skip(!hasSession(), "ログイン情報がありません");
    await page.setViewportSize({ width, height: width === 390 ? 800 : 900 });
    await establishSession(page, context);
    const { state, calls } = await stub(page);
    const sheet = await open(page);
    const tools = sheet.getByTestId("block-tools");
    await expect(tools).toBeVisible();
    const tool = tools.getByTestId("block-tool-g1_1");
    if (!(await tool.isVisible())) await tools.getByText(/図表の読み直し/).click();     // エキスパートでは最初から開いている。普段は閉じていて、開くと行が出る
    await expect(tool).toBeVisible();
    await expect(tool.getByText("今の読み")).not.toBeVisible();                       // 読み直すまで比べる中身は出ない
    const photo = process.env.BLOCK_PHOTO_DIR;
    if (photo) { fs.mkdirSync(photo, { recursive: true }); await page.screenshot({ path: path.join(photo, `block-tools-closed-${width}.png`) }); }
    const reread = tool.getByRole("button", { name: "読み直す" });
    const box = await reread.boundingBox();
    expect(box?.height ?? 0).toBeGreaterThanOrEqual(44);                            // 390px でも押せる大きさ
    await reread.click();
    await expect(tool.getByText("読み直し（v1）")).toBeVisible();                   // 今の読みと並ぶ
    await expect(tool.getByText("今の読み")).toBeVisible();
    expect(state.reextracted).toBeTruthy();
    if (photo) await page.screenshot({ path: path.join(photo, `block-tools-compare-${width}.png`) });
    await tool.getByRole("button", { name: "この読みを採る" }).click();
    await expect.poll(() => state.adopted).toBeTruthy();
    expect(calls.some((c) => c.startsWith("POST") && c.endsWith("/adopt"))).toBeTruthy();
    await tool.getByRole("button", { name: "崩れている", exact: true }).click();
    await expect.poll(() => calls.some((c) => c.endsWith("/flag"))).toBeTruthy();
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
    expect(overflow).toBeLessThanOrEqual(0);
  });
}


test("文書: 👁️（VLM）でページ全体と図表を読み、分類つきで今の読みと並べる／VLM に渡せない資料では押せない", async ({ page, context }) => {
  test.skip(!hasSession(), "ログイン情報がありません");
  await page.setViewportSize({ width: 390, height: 800 });
  await establishSession(page, context);
  const { state } = await stub(page, { vlmOk: true });
  const sheet = await open(page);
  const tools = sheet.getByTestId("block-tools");
  if (!(await tools.getByTestId("block-tool-pg1").isVisible())) await tools.getByText(/図表の読み直し/).click();
  const whole = tools.getByTestId("block-tool-pg1");
  await expect(whole).toBeVisible();
  const eye = whole.getByRole("button", { name: "ページ全体を VLM で読む" });
  expect((await eye.boundingBox())?.height ?? 0).toBeGreaterThanOrEqual(44);
  await eye.click();
  await expect(whole.getByText("読み直し（v1）")).toBeVisible();
  await expect(page.getByText("ページ全体を読み直しました。今の読みと並べています")).toHaveCount(1);       // 1 回の操作で知らせは 1 回だけ
  expect(state.methods).toContain("vlm_full");                                         // 👁️ は method=vlm_full で呼ぶ
  await tools.getByTestId("block-tool-g1_1").getByRole("button", { name: "グラフを VLM で読む" }).click();
  await expect.poll(() => state.methods.length).toBe(2);
  await expect(page.getByText("グラフ g1_1を読み直しました。今の読みと並べています")).toHaveCount(1);      // 2 回目は別の文。知らせは同時に 1 つなので、前の文と入れ替わる
  await expect(page.getByText(/を読み直しました。今の読みと並べています/)).toHaveCount(1);
  const photo = process.env.BLOCK_PHOTO_DIR;
  if (photo) { fs.mkdirSync(photo, { recursive: true }); await page.screenshot({ path: path.join(photo, "eye-button-390.png") }); }
});

test("文書: VLM に渡せない資料では 👁️ を押せない", async ({ page, context }) => {
  test.skip(!hasSession(), "ログイン情報がありません");
  await establishSession(page, context);
  await stub(page, { vlmOk: false });
  const sheet = await open(page);
  const tools = sheet.getByTestId("block-tools");
  if (!(await tools.getByTestId("block-tool-pg1").isVisible())) await tools.getByText(/図表の読み直し/).click();
  await expect(tools.getByTestId("block-tool-pg1").getByRole("button", { name: "ページ全体を VLM で読む" })).toBeDisabled();
});
