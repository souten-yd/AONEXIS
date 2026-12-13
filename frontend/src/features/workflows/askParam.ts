/** URL の ?ask=<問い> を読む（Noesis の「たずねる」などから AI アシスタントを開くとき）。
 *  問いは新しい会話の入力欄に入れて置くだけで、自動では送らない（利用者が確かめて送る）。文字列としてだけ扱い、HTML としては解釈しない。 */
export const ASK_PARAM = "ask";
export const ASK_MAX_CHARS = 2000;

/** 制御文字（改行・タブ以外）を除き、前後の空白を落とし、上限で切る。空なら空文字。 */
export function sanitizeAsk(raw: string | null | undefined): string {
  if (!raw) return "";
  // eslint-disable-next-line no-control-regex
  return Array.from(raw.replace(/\r\n?/g, "\n").replace(/[\u0000-\u0008\u000B\u000C\u000E-\u001F\u007F]/g, "").trim()).slice(0, ASK_MAX_CHARS).join("");
}

export function readAsk(search: string): string {
  return sanitizeAsk(new URLSearchParams(search).get(ASK_PARAM));
}

/** 読んだあと URL から ask を消す（再読み込みで二重に入れない）。履歴は積まず、ほかの引数・state は残す。 */
export function clearAskFromUrl(): void {
  const url = new URL(window.location.href);
  if (!url.searchParams.has(ASK_PARAM)) return;
  url.searchParams.delete(ASK_PARAM);
  window.history.replaceState(window.history.state, "", `${url.pathname}${url.search}${url.hash}`);
}
