/** Verify data-only figures and charts in the actual Assistant reply UI.
 * File: frontend/src/features/workflows/technicalDiagrams/{figure,chart,render}.ts
 * All values and content are explicitly synthetic, not measurements. */
import { expect, test } from "@playwright/test";
import { establishSession, hasSession } from "./support/session";
import { presetExpert } from "./support/expert";

const convId = "9abc1234abcd1234";
const fence = (name: string, body: string) => ["```" + name, body, "```", "", ""].join("\n");

for (const [width, theme, jp] of [[390, "dark", true], [1280, "light", false]] as const) {
  test(`mixed offline data diagrams (${width} ${theme})`, async ({ page, context }) => {
    test.skip(!hasSession(), "E2E credentials required");
    await page.setViewportSize({ width, height: 850 });
    await establishSession(page, context);
    await presetExpert(page, width > 390);
    await page.addInitScript(({ theme, convId }) => {
      localStorage.setItem("cd-theme", theme);
      localStorage.setItem("cd-chat-conversation", convId);
    }, { theme, convId });
    const figureText = jp ? "仮の回路配置" : "Illustrative circuit layout";
    const chartText = jp ? "仮の電圧グラフ" : "Illustrative voltage plot";
    const chart = { type: "line", title: chartText, x: { label: jp ? "時間" : "Time", unit: "s" },
      y: { label: jp ? "電圧" : "Voltage", unit: "V" },
      series: [{ name: jp ? "例示系列" : "Sample series", points: [[0, 1], [0.1, 2], [0.2, 1.5]] }] };
    const figure = { title: figureText, width: 320, height: 180, elements: [
      { type: "rect", x: 20, y: 36, width: 116, height: 46, fill: "blue" },
      { type: "arrow", x1: 140, y1: 58, x2: 240, y2: 58 },
      { type: "text", x: 26, y: 115, text: figureText, size: "large" },
    ] };
    const pieces = [
      fence("mermaid", 'flowchart LR\nA["入力"] --> B["処理"]'),
      fence("wavedrom", '{"signal":[{"name":"PWM","wave":"01.0"}]}'),
      fence("figure", " ".repeat(4400) + JSON.stringify(figure)), // New cap is independent of legacy 4 KiB.
      fence("chart", " ".repeat(8700) + JSON.stringify(chart)),
    ];
    const tail = fence("figure", JSON.stringify({ ...figure, title: "Over budget fixture" }));
    const mixed = pieces.join("") + tail;
    let pos = 0;
    const timeline = pieces.map(piece => ({ k: "x", from: pos, to: (pos += piece.length) }));
    const invalid = fence("figure", '{"elements":[{"type":"text","x":5,"y":20,"text":"private fixture", "unexpected":true}]}');
    const canceled = fence("chart", JSON.stringify({ ...chart, title: "Canceled fixture" }));
    const user = fence("chart", JSON.stringify({ ...chart, title: "User fixture" }));
    const invalidChart = fence("chart", JSON.stringify({ ...chart, series: [{ name: "Invalid number fixture", points: [[0, "NaN"]] }] }));
    const base = { role: "assistant", thinking: "", status: "completed", job_id: null,
      error: "", created_at: "2026-12-15T00:00:00Z", model: "test" };
    const outside: string[] = [];
    const origin = new URL(page.url()).origin;
    await page.route("**/*", route => {
      const url = new URL(route.request().url());
      if (url.origin === origin || url.protocol === "blob:") return route.fallback();
      outside.push(url.href); return route.abort();
    });
    await page.route(`**/api/v1/chat/conversations/${convId}/messages`, route => route.fulfill({
      json: { conversation: { id: convId, title: "図の試験" }, messages: [
        { ...base, id: "aaa1234abcd1234", content: mixed, meta: { mode: "code", timeline } },
        { ...base, id: "aab1234abcd1234", content: fence("chart", JSON.stringify(chart)), meta: { mode: "chat", confidential: true } },
        { ...base, id: "aac1234abcd1234", content: invalid, meta: { mode: "chat", confidential: true } },
        { ...base, id: "aad1234abcd1234", content: invalidChart, meta: { mode: "chat" } },
        { ...base, id: "aae1234abcd1234", content: canceled, status: "canceled", meta: { mode: "code" } },
        { ...base, id: "aaf1234abcd1234", content: user, role: "user", meta: {} },
      ] },
    }));
    await page.goto("/assistant");
    const segments = page.locator("[data-code-text]");
    for (const [kind, label, title] of [["figure", "図解", figureText], ["chart", "グラフ", chartText]] as const) {
      const card = segments.locator(`[data-technical-diagram="${kind}"]`);
      await card.scrollIntoViewIfNeeded();
      await expect(card.getByRole("img", { name: label })).toBeVisible();
      await card.getByRole("button", { name: "拡大" }).click();
      const modal = page.getByRole("dialog", { name: `${label}の拡大` });
      await expect(modal).toBeVisible();
      const pane = modal.locator("[data-diagram-zoom]");
      expect(await pane.evaluate(el => el.scrollWidth)).toBeGreaterThanOrEqual(640);
      await modal.getByRole("button", { name: "閉じる" }).click();
      const link = card.getByRole("link", { name: "SVG保存" });
      await expect(link).toHaveAttribute("download", `assistant-${kind}.svg`);
      const raw = await link.evaluate(async el => (await fetch((el as HTMLAnchorElement).href)).text());
      const attributes = await page.evaluate(svg => {
        const doc = new DOMParser().parseFromString(svg, "image/svg+xml");
        return { title: doc.querySelector("title")?.textContent, links: doc.querySelectorAll("[href], script, foreignObject, image").length,
          sizedText: doc.querySelector("text[font-size='28']")?.textContent,
          drawing: doc.querySelectorAll("path,polyline,line,rect").length };
      }, raw);
      expect(attributes.title).toBe(title);
      expect(attributes.links).toBe(0);
      expect(attributes.drawing).toBeGreaterThan(0);
      if (kind === "figure") expect(attributes.sizedText).toBe(figureText);
      const downloaded = page.waitForEvent("download");
      await link.click();
      expect((await downloaded).suggestedFilename()).toBe(`assistant-${kind}.svg`);
    }
    await expect(segments.locator("[data-technical-diagram]")).toHaveCount(4);
    // 図は見える所に来てから描く。狭い画面では下の返事まで送らないと、描けない図が原文へ替わらない
    await expect(async () => {
      for (const card of await page.locator("[data-technical-diagram]").all()) await card.scrollIntoViewIfNeeded({ timeout: 500 }).catch(() => undefined);
      await expect(page.locator("[data-diagram-fallback]")).toHaveCount(2, { timeout: 500 });
    }).toPass({ timeout: 10_000 });
    await expect(page.locator("pre").filter({ hasText: "Over budget fixture" })).toBeVisible();
    await expect(page.locator("pre").filter({ hasText: "Canceled fixture" })).toBeVisible();
    await expect(page.locator("[data-technical-diagram]")).toHaveCount(5);
    expect(outside).toEqual([]);
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
    await page.reload();
    await expect(segments.locator("[data-technical-diagram]")).toHaveCount(4);
  });
}
