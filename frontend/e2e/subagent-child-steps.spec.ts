// 目的: 子エージェント（Task・reviewer）の動きが、Task の行の下に入れ子で出ること。普段は最新 3 行と「ほか N 件」・
//       子の文章 2 行・todo の件数。押すと全部開く。320px でも横にあふれず、押せる所は 44px 以上。
// 根拠: 2026-12-20 利用者「なんで AI アシスタントのレビュー状況が出ないの？ 出せるんであれば出して」。
import { expect, test } from "@playwright/test";
import { establishSession, hasSession } from "./support/session";

const user = { id: "u", role: "user", content: "作って", thinking: "", status: "completed", job_id: null, model: "", error: "", meta: {}, created_at: "2026-11-23T00:00:00Z" };

async function open(page, context, id: string, assistant: Record<string, unknown>, generating: boolean) {
  await establishSession(page, context);
  await page.route(new RegExp(`/api/v1/chat/conversations/${id}/messages$`), (route) => route.fulfill({ json: {
    conversation: { id, title: "状態" },
    messages: [user, { id: "a", role: "assistant", thinking: "", model: "", error: "", created_at: "2026-11-23T00:00:01Z", job_id: generating ? "j" : null,
      status: generating ? "generating" : "completed", ...assistant }],
  } }));
  await page.route(new RegExp(`/api/v1/chat/conversations/${id}/queue$`), (route) => route.fulfill({ json: { items: [], generating_message_id: generating ? "a" : null, held: false } }));
  await page.routeWebSocket(/\/chat\/messages\/a\/stream/, () => undefined);
  await page.evaluate((cid) => localStorage.setItem("cd-chat-conversation", cid), id);
  await page.goto("/assistant");
}


for (const width of [320, 1280]) {
  test(`subagent steps nested under the Task row open and close (${width}px)`, async ({ page, context }) => {
    test.skip(!hasSession(), "E2E credentials required");
    await page.setViewportSize({ width, height: 800 });
    const now = Date.now() / 1000;
    const steps = Array.from({ length: 8 }, (_, i) => ({ id: `s${i}`, name: i % 2 ? "grep" : "read", title: i % 2 ? "needle-" + i : `/src/very/long/path/to/module-${i}.ts`,
      status: i === 7 ? "running" : "completed", started_at: now - 40 + i, ...(i === 7 ? {} : { ended_at: now - 39 + i }) }));
    const tools = [{ id: "t1", name: "subagent", status: "running", input: { subagent_type: "reviewer", description: "差分を確認" }, output: "",
      started_at: now - 60, last_active_at: now - 1, model: "controldeck/local",
      child: { steps, steps_dropped: 4, thinking: false,
        text: "差分を読みました。1 件目の指摘は認証の入力の確認が足りないことです。2 件目はテストの名前が実際の中身と合っていないことです。3 件目は不要な変換です。".repeat(3),
        todos: [{ content: "差分を読む", status: "completed" }, { content: "指摘をまとめる", status: "in_progress" }] } }];
    await open(page, context, `c${width}`, { content: "", meta: { mode: "code", tools, timeline: tools.map((t) => ({ k: "u", id: t.id })) } }, true);
    const child = page.locator("[data-subagent-child]");
    await expect(child.locator("[data-child-step]")).toHaveCount(3);                   // 最新の 3 行
    await expect(child.locator("[data-child-step='running']")).toHaveCount(1);
    const more = child.locator("[data-child-more]");
    await expect(more).toContainText("ほか 9 件");                                      // 5 件 + 捨てた 4 件
    expect((await more.boundingBox())!.height).toBeGreaterThanOrEqual(44);
    const text = child.locator("[data-child-text]");
    expect((await text.boundingBox())!.height).toBeGreaterThanOrEqual(44);
    const collapsed = (await text.locator("span").boundingBox())!.height;
    expect(await page.evaluate(() => document.documentElement.scrollWidth - innerWidth)).toBeLessThanOrEqual(0);
    await page.screenshot({ path: `test-results/subagent-child-closed-${width}.png` });
    await more.click();
    await expect(child.locator("[data-child-step]")).toHaveCount(8);
    await expect(more).toContainText("最新だけにたたむ");
    await text.click();
    expect((await text.locator("span").boundingBox())!.height).toBeGreaterThan(collapsed);
    await expect(child.locator("[data-child-todos] summary")).toContainText("todo 1/2 完了");
    await child.locator("[data-child-todos] summary").click();
    await expect(child.locator("[data-child-todos]")).toContainText("指摘をまとめる");
    expect(await page.evaluate(() => document.documentElement.scrollWidth - innerWidth)).toBeLessThanOrEqual(0);
    await page.screenshot({ path: `test-results/subagent-child-open-${width}.png` });
    await more.click();
    await expect(child.locator("[data-child-step]")).toHaveCount(3);
  });
}
