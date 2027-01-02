/** API クライアント。CSRF ヘッダー付与と 401 ハンドリングを一元化する。
 *  ここの api()・wsUrl()・uploadFile() は、いつも手元（この画面を出している AONEXIS）へ行く。
 *  Files・Project Lab・AI アシスタント・端末は、ほかの機械でも動くので、api/machine.ts の useMachine() を使う。 */

export class ApiError extends Error {
  status: number;
  detail: unknown;
  constructor(status: number, message: string, detail?: unknown) {
    super(message);
    this.status = status;
    this.detail = detail;
  }
}

let onUnauthorized: (() => void) | null = null;
export function setUnauthorizedHandler(fn: () => void) {
  onUnauthorized = fn;
}

export type ApiOptions = RequestInit & { json?: unknown };

/** 通信そのものが届かなかった（サーバーの返事ではない）。ブラウザの文（Load failed など）のまま出さない。 */
export class UnreachableError extends Error {
  constructor() {
    super("AONEXIS に届きませんでした。電波や VPN（Tailscale など）のつながりを確かめて、もう一度試してください");
  }
}

/** 最後に返事が届いた時刻。届かなかったら 0（次に送る前に、つながっているかを確かめる）。 */
let lastReply = Date.now();
const QUIET_MS = 60_000;          // これより長く返事が無ければ、スマホの通信（VPN）が切れているかもしれない
const REACH_MS = 12_000;          // つながり直すのを待つ長さ
let reaching: Promise<void> | null = null;

/** しばらく通信していなかった後に、書き込む要求を送る前の確かめ。つながり直すまで待つ。
 *  書き込む要求そのものは送り直さない: 届いたのに返事だけが切れたとき、2 回実行してしまう。 */
function reach(): Promise<void> {
  reaching ??= (async () => {
    const until = performance.now() + REACH_MS;
    for (;;) {
      const stop = new AbortController();
      const timer = setTimeout(() => stop.abort(), 3000);      // 切れた回線では、返事も失敗も来ないことがある
      try {
        await fetch("/api/v1/health", { cache: "no-store", credentials: "same-origin", signal: stop.signal });
        lastReply = Date.now();
        return;
      } catch {
        if (performance.now() >= until) throw new UnreachableError();
      } finally {
        clearTimeout(timer);
      }
      await new Promise((resolve) => setTimeout(resolve, 500));
    }
  })().finally(() => { reaching = null; });
  return reaching;
}

/** 呼び手がやめたら失敗する（やめなければ、いつまでも終わらない）。 */
function whenAborted(signal?: AbortSignal | null): Promise<never> {
  return new Promise((_resolve, reject) => {
    const stop = () => reject(new DOMException("中断しました", "AbortError"));
    if (signal?.aborted) stop();
    else signal?.addEventListener("abort", stop, { once: true });
  });
}

/** 「聞いてから」の断り（code = needs_ask。起こす前・家の外へ送る前に、サーバーが何もせずに返す）を受けた時の係。
 *  係（features/placement/asks.ts）は、頼んだ人に 1 押しで答えてもらい、同じ頼みを resend で送り直す。頼んだ所から見ると、返事が遅いだけ。
 *  送り直しは 1 回だけ（もう一度 needs_ask が返ったら、ふつうの断りとして上げる）。サーバーは何もせずに断っているので、2 回実行にはならない。 */
export type Resend<T> = (headers?: Record<string, string>, signal?: AbortSignal) => Promise<T>;
export type AskHandler = <T>(detail: unknown, error: ApiError, resend: Resend<T>, signal?: AbortSignal | null) => Promise<T>;
let onAsk: AskHandler | null = null;
export function setAskHandler(fn: AskHandler | null) {
  onAsk = fn;
}
/** needs_ask の断りか（HTTP の detail・OpenAI の形の error・貸し借りの data のどれでも）。 */
export function isAskDetail(detail: unknown): boolean {
  const one = detail as { code?: unknown; error?: { code?: unknown } } | null | undefined;
  return !!one && typeof one === "object" && (one.code === "needs_ask" || one.error?.code === "needs_ask");
}
/** どちらかがやめたら、やめる。 */
function eitherSignal(a?: AbortSignal | null, b?: AbortSignal | null): AbortSignal | undefined {
  if (!a || !b) return a ?? b ?? undefined;
  const both = new AbortController();
  const stop = () => both.abort();
  if (a.aborted || b.aborted) stop();
  else { a.addEventListener("abort", stop, { once: true }); b.addEventListener("abort", stop, { once: true }); }
  return both.signal;
}

export const api = <T = unknown>(path: string, options: ApiOptions = {}): Promise<T> => requestJson<T>("/api/v1", path, options);

/** api() の本体。base は宛先（手元は /api/v1、ほかの機械は /api/v1/at/<機械>）。画面からは api() か useMachine().api() を使う。 */
export async function requestJson<T = unknown>(base: string, path: string, options: ApiOptions = {}, asked = false): Promise<T> {
  const { json, ...init } = options;
  const headers: Record<string, string> = {
    "X-Requested-With": "ControlDeck",
    ...(init.headers as Record<string, string>),
  };
  if (json !== undefined) {
    headers["Content-Type"] = "application/json";
    init.body = JSON.stringify(json);
  }
  const writes = !["GET", "HEAD"].includes((init.method ?? "GET").toUpperCase());
  if (!writes) headers["X-Placement-Wake"] ??= "no";      // 読むだけの頼みでは、休んでいる機械を起こさない・聞かない（サーバーの placement/prefs.py の見出し）
  if (writes && !init.keepalive && Date.now() - lastReply > QUIET_MS) {
    await Promise.race([reach(), whenAborted(init.signal)]);     // 待つ間に呼び手がやめたら、つながっても送らない
  }
  let res: Response;
  try {
    res = await fetch(`${base}${path}`, {
      credentials: "same-origin",
      ...init,
      headers,
    });
  } catch (error) {
    if (init.signal?.aborted || (error instanceof DOMException && error.name === "AbortError")) throw error;     // 呼び手がやめた
    lastReply = 0;
    throw new UnreachableError();
  }
  lastReply = Date.now();
  if (!res.ok) {
    let detail = res.status === 401 ? "認証が必要です" : `エラー (${res.status})`;
    let responseDetail: unknown;
    try {
      const body = await res.json();
      responseDetail = body.detail;
      if (typeof body.detail === "string") detail = body.detail;
      else if (Array.isArray(body.detail)) {
        const issues = body.detail.flatMap((issue: unknown) => {
          if (!issue || typeof issue !== "object") return [];
          const item = issue as { loc?: unknown; msg?: unknown };
          if (typeof item.msg !== "string") return [];
          const location = Array.isArray(item.loc)
            ? item.loc.filter((part) => part !== "body").map(String).join(".")
            : "";
          return [location ? `${location}: ${item.msg}` : item.msg];
        });
        if (issues.length > 0) detail = issues.join(" / ");
      } else if (body.detail && typeof body.detail === "object") {
        const structured = body.detail as { blocking?: unknown; warnings?: unknown; message?: unknown };
        if (typeof structured.message === "string") detail = structured.message;
        if (Array.isArray(structured.blocking) && structured.blocking.every((item) => typeof item === "string")) {
          detail = `公開できません: ${structured.blocking.join(" / ")}`;
        }
      }
    } catch {
      /* JSON でないレスポンス */
    }
    // ログイン系以外の 401 はセッション失効としてグローバル処理する
    // （ほかの機械から返った 401 は code が付く。手元のログインは切れていない）
    if (res.status === 401 && !path.startsWith("/auth/login") && !(responseDetail as { code?: unknown } | undefined)?.code) {
      onUnauthorized?.();
    }
    const error = new ApiError(res.status, detail, responseDetail);
    if (onAsk && !asked && isAskDetail(responseDetail)) {
      return onAsk<T>(responseDetail, error, (more, signal) => requestJson<T>(base, path,
        { ...options, headers: { ...(options.headers as Record<string, string>), ...more }, signal: eitherSignal(options.signal, signal) }, true), options.signal);
    }
    throw error;
  }
  if (res.status === 204) return undefined as T;
  return (await res.json()) as T;
}

/** 進み具合の取れるアップロード（fetch では送信の進捗が取れない）。 */
export function uploadWithProgress(url: string, form: FormData, onProgress: (ratio: number) => void): Promise<{ ok: boolean; status: number; body: unknown }> {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("POST", url);
    xhr.withCredentials = true;
    xhr.setRequestHeader("X-Requested-With", "ControlDeck");
    xhr.upload.onprogress = (event) => {
      if (event.lengthComputable && event.total > 0) onProgress(event.loaded / event.total);
    };
    xhr.upload.onload = () => onProgress(1);
    xhr.onload = () => {
      let body: unknown = null;
      try {
        body = JSON.parse(xhr.responseText);
      } catch {
        body = null;
      }
      resolve({ ok: xhr.status >= 200 && xhr.status < 300, status: xhr.status, body });
    };
    xhr.timeout = 10 * 60_000;
    xhr.onerror = () => reject(new Error("アップロードに失敗しました（接続が切れました）"));
    xhr.onabort = () => reject(new Error("アップロードを中断しました"));
    xhr.ontimeout = () => reject(new Error("アップロードが時間切れになりました"));
    xhr.send(form);
  });
}

/** 1 つのファイルを multipart で送る（進み具合つき）。失敗はそのまま日本語の理由の Error にする（サーバーの detail を優先、無ければ状態から）。 */
export async function uploadFile<T>(path: string, file: File, onProgress: (ratio: number) => void, fields: Record<string, string> = {}): Promise<T> {
  const form = new FormData();
  for (const [k, v] of Object.entries(fields)) form.append(k, v);
  form.append("file", file, file.name);
  const res = await uploadWithProgress(`/api/v1${path}`, form, onProgress);
  if (res.ok) return res.body as T;
  const detail = (res.body as { detail?: unknown } | null)?.detail;
  if (typeof detail === "string") throw new Error(detail);
  if (res.status === 401) { onUnauthorized?.(); throw new Error("認証が必要です。ログインし直してください"); }
  if (res.status === 413) throw new Error("ファイルが大きすぎます（サーバーまたは中継の上限を超えました）");
  throw new Error(`アップロードに失敗しました（エラー ${res.status}）`);
}

export function wsUrl(path: string, base = "/api/v1"): string {
  const proto = location.protocol === "https:" ? "wss:" : "ws:";
  return `${proto}//${location.host}${base}${path}`;
}
