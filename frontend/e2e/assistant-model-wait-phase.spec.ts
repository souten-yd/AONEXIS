// 目的: 会話の始まりの段（モデルを起動中・順番待ち（何を待っているか）・読み込み中（プリフィル））が、段ごとに
//       別の文言で出て、320px でも横にあふれないこと。
// 根拠: 2026-11-29 利用者「モデルをロードしていなくて会話を始めると『プリフィル中』と表示されるが、実際はモデルの
//       ロード中だったり、状態がおかしい」。一律で「プリフィル中」と出していた。
import { expect, test } from "@playwright/test";
import { establishSession, hasSession } from "./support/session";

const phases = [
  { phase: "loading", detail: "モデルを起動中", expect: "モデルを起動中" },
  { phase: "queued", detail: "順番待ち（maya-glm-m の起動の終わりを待っています）", expect: "maya-glm-m の起動の終わりを待っています" },
  { phase: "queued", detail: "メモリーの空きを待っています（空き 約 11 GiB・必要 15.5 GiB）", expect: "メモリーの空きを待っています（空き 約 11 GiB" },
  { phase: "loading", detail: "推論 PC を起こしています（約 40 秒）", expect: "推論 PC を起こしています" },
  { phase: "waiting", detail: "推論 PC の応答を待っています", expect: "推論 PC の応答を待っています" },
  { phase: "prefill", detail: "読み込み中（プリフィル）", expect: "読み込み中（プリフィル）" },
  // 2026-12-28 Mac の予行: メモリー不足のとき「再試行待ち」としか出ず、理由が分からなかった
  { phase: "retry", detail: "メモリーが足りません（空き 11.0 GiB・必要 15.5 GiB）。ほかのアプリを閉じるか、動いているモデルを止めてください（再試行を待っています）", expect: "メモリーが足りません（空き 11.0 GiB・必要 15.5 GiB）" },
];

for (const width of [320, 1280]) {
  for (const item of phases) {
    test(`start of a chat shows ${item.phase} (${item.expect}) as its own stage (${width}px)`, async ({ page, context }) => {
      test.skip(!hasSession(), "E2E credentials required");
      await page.setViewportSize({ width, height: 800 });
      await establishSession(page, context);
      const id = `w${width}${phases.indexOf(item)}`;
      await page.route(new RegExp(`/api/v1/chat/conversations/${id}/messages$`), (route) => route.fulfill({ json: {
        conversation: { id, title: "段" },
        messages: [{ id: "u", role: "user", content: "こんにちは", thinking: "", status: "completed", job_id: null, model: "", error: "", meta: {}, created_at: "2026-11-29T00:00:00Z" },
          { id: "a", role: "assistant", content: "", thinking: "", status: "generating", job_id: "j", model: "", error: "", meta: {}, created_at: "2026-11-29T00:00:01Z" }],
      } }));
      await page.route(new RegExp(`/api/v1/chat/conversations/${id}/queue$`), (route) => route.fulfill({ json: { items: [], generating_message_id: "a", held: false } }));
      await page.routeWebSocket(/\/chat\/messages\/a\/stream/, (ws) => {
        ws.send(JSON.stringify({ type: "stats", phase: item.phase, detail: item.detail, tok_per_sec: 0, gen_tokens: 0 }));
      });
      await page.evaluate((cid) => localStorage.setItem("cd-chat-conversation", cid), id);
      await page.goto("/assistant");
      const badge = page.locator(`[data-gen-phase="${item.phase}"]`);
      await expect(badge).toContainText(item.expect);
      if (item.phase !== "prefill") await expect(badge).not.toContainText("プリフィル");
      expect(await page.evaluate(() => document.documentElement.scrollWidth - innerWidth)).toBeLessThanOrEqual(0);
      await page.screenshot({ path: `test-results/model-wait-${item.phase}-${width}.png` });
    });
  }

  // 目的: 返事を作った機械とモデルが、応答にある事実で出る。別の機械が答えたのに、見出しがこの機械のモデルのままにならない。
  // 評価: 「自動」の会話で、推論 PC が答えたという知らせを流し、発言の下と見出しを見る。開き直した会話でも、保存した記録から同じに出る。
  // 対象: file:frontend/src/features/workflows/AssistantChat.tsx, file:frontend/src/features/workflows/ChatMessage.tsx。根拠: 2026-12-28 の評価。
  test(`a reply names the machine and model that answered (${width}px)`, async ({ page, context }) => {
    test.skip(!hasSession(), "E2E credentials required");
    await page.setViewportSize({ width, height: 800 });
    await establishSession(page, context);
    const id = `an${width}`, far = { machine: "推論 PC", model: "pc-main", away: true, auto: true };
    const row = (mid: string, status: string, content: string, meta: Record<string, unknown>) => ({ id: mid, role: "assistant", content, thinking: "", status, job_id: status === "generating" ? "j" : null,
      model: "", error: "", meta, created_at: "2026-12-28T00:00:01Z" });
    await page.route(new RegExp(`/api/v1/chat/conversations/${id}/messages$`), (route) => route.fulfill({ json: { conversation: { id, title: "機械" }, messages: [
      row("a0", "completed", "この機械の返事", { answered: { machine: "この機械", model: "mac-main", away: false, auto: true } }), row("a1", "completed", "前の返事", { answered: far }),
      row("a", "generating", "", {})] } }));
    await page.route(new RegExp(`/api/v1/chat/conversations/${id}/queue$`), (route) => route.fulfill({ json: { items: [], generating_message_id: "a", held: false } }));
    await page.route(/\/api\/v1\/workflows\/llm-endpoints$/, (route) => route.fulfill({ json: [{ base_url: "http://127.0.0.1:8765/v1", managed: true, selected: true, selected_runtime: "llama.cpp",
      models: ["auto", "mac-main"], model_labels: {}, auto_resolves_to: { alias: "mac-main", name: "mac-main", runtime: "llama.cpp", loaded: true } }] }));
    await page.routeWebSocket(/\/chat\/messages\/a\/stream/, (ws) => {
      ws.send(JSON.stringify({ type: "answered", ...far, model: "pc-second" }));
      ws.send(JSON.stringify({ type: "delta", content: "いまの返事" }));
    });
    await page.evaluate((cid) => localStorage.setItem("cd-chat-conversation", cid), id);
    await page.goto("/assistant");
    await expect(page.locator("[data-answered]")).toHaveText(["推論 PC · pc-main", "推論 PC · pc-second"]);
    await expect(page.locator("[data-model-pill]")).toHaveAttribute("title", /^auto（推論 PC · pc-second）/);
    expect(await page.evaluate(() => document.documentElement.scrollWidth - innerWidth)).toBeLessThanOrEqual(0);
    await page.screenshot({ path: `test-results/answered-${width}.png` });
  });
}
