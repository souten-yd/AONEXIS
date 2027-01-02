// 目的: 選んだモデルの機械（推論 PC）が使えないとき、この機械が代わりに答えたことが返事のそばに 1 行で出ること。起きるのを待つ間は
//       「この機械で今すぐ答える」を押せて、押すと待っている依頼がこの機械へ移ること。設定 › まかせ方 › くわしく › 仕事の配り方で「選んだ機械が使えないとき」を選べること。
// 評価: 待ちの知らせ（waking つき）と、代わりに答えた知らせ（note つき）を流した実画面を、320・390・1280px の明と暗で見る。横にはみ出さない。
//       押した依頼の中身（機械の id）と、設定の保存の中身（unavailable）を見る。
// 対象: file:frontend/src/features/workflows/AssistantChat.tsx, file:frontend/src/features/workflows/ChatMessage.tsx,
//       file:frontend/src/features/settings/WorkPlacementSettings.tsx, route:/settings/placement
// 根拠: 2027-01-01 利用者「推論 PC が落ちていても AI アシスタントが使えるようにして」。約束は docs/distributed-work.md
import { expect, test } from "@playwright/test";
import { establishSession, hasSession } from "./support/session";
import { presetExpert } from "./support/expert";

const NOTE = "推論 PC が使えないので、この機械の mac-main で答えました";
const fits = (page: import("@playwright/test").Page) => page.evaluate(() => document.documentElement.scrollWidth - innerWidth);

for (const width of [320, 390, 1280]) {
  for (const colorScheme of ["light", "dark"] as const) {
    test(`waiting for a machine offers to answer here, and a stand-in reply says so (${width}px ${colorScheme})`, async ({ page, context }) => {
      test.skip(!hasSession(), "E2E credentials required");
      await page.setViewportSize({ width, height: 800 });
      await page.emulateMedia({ colorScheme });
      await establishSession(page, context);
      const id = `any${width}${colorScheme}`;
      const row = (mid: string, status: string, content: string, meta: Record<string, unknown>) => ({ id: mid, role: "assistant", content, thinking: "", status, job_id: status === "generating" ? "j" : null,
        model: "", error: "", meta, created_at: "2027-01-01T00:00:01Z" });
      await page.route(new RegExp(`/api/v1/chat/conversations/${id}/messages$`), (route) => route.fulfill({ json: { conversation: { id, title: "代わり" }, messages: [
        { ...row("u", "completed", "こんにちは", {}), role: "user" },
        row("a0", "completed", "前の返事", { answered: { machine: "この機械", model: "mac-main", away: false, auto: false, note: NOTE } }),
        row("a", "generating", "", {})] } }));
      await page.route(new RegExp(`/api/v1/chat/conversations/${id}/queue$`), (route) => route.fulfill({ json: { items: [], generating_message_id: "a", held: false } }));
      const pressed: unknown[] = [];
      let socket: { send: (text: string) => void } | null = null;
      await page.route(/\/api\/v1\/chat\/answer-here$/, (route) => {
        pressed.push(route.request().postDataJSON());
        socket?.send(JSON.stringify({ type: "answered", machine: "この機械", model: "mac-main", away: false, auto: false, note: "推論 PC を待たずに、この機械の mac-main で答えました" }));
        socket?.send(JSON.stringify({ type: "stats", phase: "generating", detail: "", tok_per_sec: 20, gen_tokens: 3 }));
        socket?.send(JSON.stringify({ type: "delta", content: "いまの返事" }));
        return route.fulfill({ json: { released: 1 } });
      });
      await page.routeWebSocket(/\/chat\/messages\/a\/stream/, (ws) => {
        socket = ws;
        ws.send(JSON.stringify({ type: "stats", phase: "loading", detail: "推論 PC を起こしています（あと約 40 秒）", tok_per_sec: 0, gen_tokens: 0, waking: "pc" }));
      });
      await page.evaluate((cid) => localStorage.setItem("cd-chat-conversation", cid), id);
      await page.goto("/assistant");
      await expect(page.locator("[data-stand-in]")).toHaveText([NOTE]);
      const button = page.locator("[data-answer-here]");
      await expect(button).toHaveText("この機械で今すぐ答える");
      await expect(page.locator('[data-gen-phase="loading"]')).toContainText("推論 PC を起こしています");
      expect(await fits(page)).toBeLessThanOrEqual(0);
      const box = (await button.boundingBox())!;
      expect(box.x).toBeGreaterThanOrEqual(0);
      expect(box.x + box.width).toBeLessThanOrEqual(width);
      await page.screenshot({ path: `test-results/anywhere-waiting-${width}-${colorScheme}.png` });
      await button.click();
      await expect.poll(() => pressed).toEqual([{ node: "pc", message: "a" }]);      // 押した返事の待ちだけを抜く
      await expect(page.locator("[data-stand-in]")).toHaveText([NOTE, "推論 PC を待たずに、この機械の mac-main で答えました"]);
      await expect(button).toHaveCount(0);      // 待ちが終われば消える
      expect(await fits(page)).toBeLessThanOrEqual(0);
      await page.screenshot({ path: `test-results/anywhere-answered-${width}-${colorScheme}.png` });
    });

    test(`work placement lets you choose what happens when the chosen machine is unavailable (${width}px ${colorScheme})`, async ({ page, context }) => {
      test.skip(!hasSession(), "E2E credentials required");
      await page.setViewportSize({ width, height: 900 });
      await page.emulateMedia({ colorScheme });
      await establishSession(page, context);
      await presetExpert(page, true);
      const machines = [{ id: "local", name: "司令塔", here: true, os: "mac", arch: "arm64", awake: true, wakeable: false, wake_s: null, cores: 10, load: 1, memory_free_gb: 18, memory_total_gb: 32,
        slots: { total: 2, busy: 0 }, tools: {}, allows: { work: true, teams: true, addons: [] }, hand: true, permission: "approved", reason: "" }];
      const kind = { kind: "llm", modes: ["auto", "fixed"], label: "会話・コード・調査などの AI", spreads: ["auto", "one"], setting: { mode: "auto", machines: [] as string[], spread: "auto", unavailable: "here" } as Record<string, unknown>,
        now: { machines: ["local"], why: "この機械で動いています" }, choices: [{ machine: "local", ok: true, reason: "" }] };
      const puts: Record<string, unknown>[] = [];
      await page.route("**/api/v1/placement", (r) => r.fulfill({ json: { machines, kinds: [kind] } }));
      await page.route("**/api/v1/placement/*", (r) => { if (r.request().method() !== "PUT") return r.fallback(); kind.setting = r.request().postDataJSON(); puts.push(kind.setting); return r.fulfill({ json: { machines, kinds: [kind] } }); });
      await page.route("**/api/v1/models/usage-placement**", (r) => r.fulfill({ json: { usages: [], nodes: [], ledger: [], conditions: [], lasts: ["auto", "local", "wait", "refuse"] } }));
      await page.goto("/settings/placement");
      const llm = page.locator('[data-placement-kind="llm"]');
      await llm.getByRole("button", { name: /動かし方/ }).click();
      await expect(llm.getByRole("button", { name: /動かし方/ })).toContainText("この機械で答える");
      const group = llm.getByRole("group", { name: "選んだ機械が使えないとき" });
      await expect(group.getByRole("button", { name: "この機械で答える" })).toHaveAttribute("aria-pressed", "true");
      await expect(llm.locator("[data-placement-unavailable]")).toContainText("そのことを返事に書きます");
      expect(await fits(page)).toBeLessThanOrEqual(0);
      await llm.locator("[data-placement-unavailable]").scrollIntoViewIfNeeded();
      await page.screenshot({ path: `test-results/anywhere-setting-${width}-${colorScheme}.png` });
      await llm.getByRole("checkbox", { name: "外からの API の名指しも、この機械で答える" }).click();
      await expect.poll(() => puts.at(-1)?.unavailable).toBe("here_api");
      await group.getByRole("button", { name: "断る" }).click();
      await expect.poll(() => puts.at(-1)?.unavailable).toBe("refuse");
      await expect(llm.locator("[data-placement-unavailable]")).toContainText("理由を出して止まります");
      await expect(llm.getByRole("checkbox", { name: "外からの API の名指しも、この機械で答える" })).toHaveCount(0);
      expect(await fits(page)).toBeLessThanOrEqual(0);
    });
  }
}
