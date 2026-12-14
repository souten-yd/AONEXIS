// Tests browser events with Japanese pre-edit and commit; not the physical iOS keyboard.
import { expect, test } from "@playwright/test";

const id = "9abc1234abcd1234";

for (const confidential of [false, true]) {
  test(`composition Enter never submits the ${confidential ? "locked" : "open"} composer`, async ({ page }) => {
    const submitted: string[] = [];
    let finishReply!: () => void;
    const pendingReply = new Promise<void>((resolve) => { finishReply = resolve; });
    await page.routeWebSocket("**/api/**", (socket) => socket.close());
    await page.addInitScript((id) => localStorage.setItem("cd-chat-conversation", id), id);
    await page.route("**/api/v1/**", (route) => {
      const { pathname } = new URL(route.request().url());
      if (pathname.endsWith("/chat/route")) return route.fulfill({ json: { mode: "chat" } });
      if (pathname.endsWith("/meta")) return route.fulfill({ json: { app_name: "IME fixture", features: {} } });
      if (pathname.includes("addons") && pathname.endsWith("/effective")) return route.fulfill({ json: { addons: [], contributions: { navigation: [], quick_actions: [] } } });
      if (pathname.endsWith("/auth/me")) return route.fulfill({ json: {
        id: 2, username: "ime-fixture", role: "viewer", permissions: ["workflows.run"],
        totp_enabled: true, totp_required: false,
      } });
      if (pathname.endsWith(`/chat/conversations/${id}/messages`)) return route.fulfill({ json: {
        conversation: { id, title: "IME", confidential }, messages: [],
      } });
      if (pathname.endsWith(`/chat/conversations/${id}/send`)) {
        submitted.push(route.request().postDataJSON().content);
        return pendingReply.then(() => route.fulfill({ json: { assistant_message_id: "response" } }));
      }
      return route.fulfill({ status: 404, json: { detail: "Not in fixture" } });
    });
    await page.goto("/assistant");
    const composer = page.locator("[data-assistant-input]");
    await expect(page.locator("[data-secret-lock]")).toHaveAttribute("data-secret-lock", confidential ? "locked" : "open");
    await composer.fill("下書き ");
    await composer.focus();
    const key = (phase: "preedit" | "commit" | "normal") => composer.evaluate((el, phase) => {
      const composition = (type: string, data: string) => el.dispatchEvent(new CompositionEvent(type, { bubbles: true, data }));
      const input = (value: string, composing: boolean) => {
        Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, "value")!.set!.call(el, value);
        el.dispatchEvent(new InputEvent("input", { bubbles: true, inputType: composing ? "insertCompositionText" : "insertText", isComposing: composing }));
      };
      if (phase === "preedit") {
        composition("compositionstart", "");
        input("下書き にほんご", true);
      } else if (phase === "commit") {
        input("下書き 日本語", false);
        composition("compositionend", "日本語");
      }
      const event = new KeyboardEvent("keydown", { key: "Enter", bubbles: true, cancelable: true, isComposing: false });
      if (phase === "commit") Object.defineProperty(event, "keyCode", { value: 229 });
      el.dispatchEvent(event);
      return event.defaultPrevented;
    }, phase);

    expect(await key("preedit")).toBe(false);
    await expect(composer).toHaveValue("下書き にほんご");
    await expect(composer).toBeFocused();
    expect(await key("commit")).toBe(false);
    await expect(composer).toHaveValue("下書き 日本語");
    expect(submitted).toEqual([]);
    expect(await key("normal")).toBe(true);
    await expect.poll(() => submitted).toEqual(["下書き 日本語"]);
    // The pending response must not reset focus or turn a second conversion into a queued send.
    await composer.blur();
    await composer.focus();
    expect(await key("preedit")).toBe(false);
    expect(await key("commit")).toBe(false);
    finishReply();
    await expect(composer).toHaveValue("下書き 日本語");
    await expect(composer).toBeFocused();
    expect(submitted).toEqual(["下書き 日本語"]);
  });
}
