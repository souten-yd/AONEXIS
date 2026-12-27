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

/** ?project=<名前>: そのプロジェクトを作業場所に選んで、新しいコードの会話を始める。空なら新規作成。無ければ null。 */
export const PROJECT_PARAM = "project";
export const readProject = (search: string): string | null => new URLSearchParams(search).get(PROJECT_PARAM);

/** 読んだあと URL から消す（再読み込みで二重に入れない）。履歴は積まず、ほかの引数・state は残す。 */
export function clearAskFromUrl(): void {
  const url = new URL(window.location.href);
  if (![ASK_PARAM, PROJECT_PARAM].some((name) => url.searchParams.has(name))) return;
  url.searchParams.delete(ASK_PARAM);
  url.searchParams.delete(PROJECT_PARAM);
  window.history.replaceState(window.history.state, "", `${url.pathname}${url.search}${url.hash}`);
}

/** 読み直したときに同じ会話が開くように、URL の会話の id を今の会話へ合わせる。手元では、URL に id があるときだけ。 */
export function keepConversationInUrl(id: string, here: boolean): void {
  const url = new URL(window.location.href);
  const now = url.searchParams.get("conversation");
  if (now === (id || null) || (here && now === null)) return;
  if (id) url.searchParams.set("conversation", id);
  else url.searchParams.delete("conversation");
  window.history.replaceState(window.history.state, "", `${url.pathname}${url.search}${url.hash}`);
}
