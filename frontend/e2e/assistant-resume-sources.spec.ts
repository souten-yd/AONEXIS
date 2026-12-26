/** 目的: 回答の途中で通信が切れても、つなぎ直した後に出典の印と一覧が出る。
 * 根拠: 2026-12-26 の不具合。iPhone が眠っている間に 1 度だけ流れた引用元を落としていた。
 * 評価: 最初の接続は引用元の前に切れ、2 本目の snapshot だけに引用元がある。読み直さずに [R1] が押せる印になり、題名が読める。
 * 対象: file:frontend/src/features/workflows/AssistantChat.tsx
 */
import { expect, test } from "@playwright/test";
import { establishSession, hasSession } from "./support/session";

const cid = "ace0000000000223";
const mid = "ace0000000000224";
const r1 = { reference_id: "R1", title: "架空の天気の資料", source: "Web", url: "https://example.invalid/a" };
const r4 = { reference_id: "R4", title: "架空の週間の資料", source: "Web", url: "https://example.invalid/b" };
const text = "あすは晴れです。[R1][R4]";

test("sources missed while the phone slept appear after the stream reconnects", async ({ page, context }) => {
  test.skip(!hasSession(), "E2E credentials required");
  await page.setViewportSize({ width: 390, height: 820 });
  await establishSession(page, context);
  await page.addInitScript((id) => localStorage.setItem("cd-chat-conversation", id), cid);
  let reads = 0;
  await page.route(`**/api/v1/chat/conversations/${cid}/messages`, (route) => {
    reads += 1;
    return route.fulfill({ json: { conversation: { id: cid, title: "天気" }, messages: [
      { id: mid, role: "assistant", content: "", status: "generating", thinking: "", model: "", error: "", job_id: "fixture-job", created_at: "2026-12-26T00:00:00Z", meta: { mode: "web" } },
    ] } });
  });
  await page.route(`**/api/v1/chat/conversations/${cid}/queue`, (route) => route.fulfill({ json: { items: [], generating_message_id: null, held: false } }));
  let connections = 0;
  await page.routeWebSocket(`**/chat/messages/${mid}/stream`, (ws) => {
    connections += 1;
    if (connections === 1) {
      ws.send(JSON.stringify({ type: "delta", content: "あすは" }));
      setTimeout(() => ws.close(), 100);
      return;
    }
    ws.send(JSON.stringify({ type: "snapshot", content: text, thinking: "", timeline: [], changes: [], research_progress: [], sources: [r1, r4] }));
    ws.send(JSON.stringify({ type: "done", status: "succeeded", reply_completed: true, knowledge_sources: [], conversation_id: cid }));
    setTimeout(() => ws.close(), 100);
  });
  await page.goto("/assistant");
  const mark = page.getByRole("button", { name: /^出典 .*R1/ });
  await expect(mark).toHaveCount(1);
  await expect(page.getByText("[R1][R4]")).toHaveCount(0);
  await expect(page.getByText("参照文献（2 件）")).toBeVisible();
  expect(connections).toBe(2);
  expect(reads).toBe(1);
  await mark.click();
  await expect(page.getByText(r1.title).filter({ visible: true }).first()).toBeVisible();
});
