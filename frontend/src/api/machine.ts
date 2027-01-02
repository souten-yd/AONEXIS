/** どの機械（AONEXIS）の物を開いているか（docs/one-desk.md）。
 *
 * 機械は URL の `?on=<機械の id>` で決まり、無ければ手元。Files・Project Lab・AI アシスタント・端末は、
 * `useMachine()` で受け取った機械の api()・url()・ws() だけを使う。宛先を決めるのはここ 1 か所。
 *
 * 宛先は、要求のたびに URL から読むのでなく、受け取った機械に固定する。送信や分割アップロードの途中で画面を別の機械へ
 * 切り替えても、残りの要求が切り替えた先へ行かない。 */
import { createContext, useContext } from "react";
import { ApiError, requestJson, uploadWithProgress, wsUrl, type ApiOptions } from "./client";
import { shellClient } from "./queryClient";

export interface Machine {
  /** 空は手元。 */
  readonly id: string;
  readonly here: boolean;
  api<T = unknown>(path: string, options?: ApiOptions): Promise<T>;
  /** `<img>`・ダウンロード・下見の枠に渡す URL。相手が返した `/api/v1/…` の URL も、そのまま渡せる。 */
  url(path: string): string;
  ws(path: string): string;
  /** WebSocket が閉じたとき。相手につなげなくなったのなら、機械の様子を読み直す。
   *  つなぎ直しても同じ断りになるなら、その理由の文を返す（空なら、つなぎ直してよい）。 */
  closed(event: { code: number; reason: string }): string;
  upload(path: string, form: FormData, onProgress: (ratio: number) => void): ReturnType<typeof uploadWithProgress>;
  /** localStorage の鍵。手元は今までと同じ名前。 */
  key(name: string): string;
  /** 同じ機械のまま、別の画面へ移る道。 */
  link(to: string): string;
}

const ROOT = "/api/v1";
/** 相手の機械で動く道（それ以外は、いつも手元）。 */
const DESK = ["files", "project-lab", "chat", "opencode", "jobs", "terminals", "gitrepos", "git-repos"];
/** 会話を始めるのに要る、読むだけの道（相手のモデルの一覧）。 */
const DESK_READ = ["workflows/model-choices"];
/** 借りた Add-on の画面で、相手の機械にあるファイルを選ぶ口（相手の Add-on に渡す許可を、相手で作る）。 */
const DESK_GRANT = /^addons\/[a-z][a-z0-9-]{0,63}\/file-grants$/;
const ID = /^[a-z0-9][a-z0-9_-]{0,30}$/;

export const validMachine = (id: string) => ID.test(id);

/** 答えの中の「よその住所」（出典・公開した先・PR）。別の画面で開いてよいのは http(s) だけ。`javascript:`・`//…`・道だけの物は空。
 *  相手の機械が返した住所は、これか viewUrl() を通してから使う（`/api/v1/…` は machine.url()）。 */
export const webUrl = (raw: unknown): string => (typeof raw === "string" && /^https?:\/\/[^\s/\\]/i.test(raw) ? raw : "");
/** 答えの中の、動かしている Web アプリの下見。手元が鍵で中継する `/project-view/…` だけ（docs/one-desk.md）。ほかは空。 */
export const viewUrl = (raw: unknown): string => (typeof raw === "string" && /^\/project-view\/[rw]\/[\w-][\w.-]*\/[\w-]+\/$/.test(raw) ? raw : "");

/** 道の中の `..` で別の口や別の機械へ出ないように、解いた形で調べる。
 *  道には、相手が返した id（会話・仕事・ごみ箱の行など）を埋めるので、ブラウザが区切りや `..` に読み替える字も断る:
 *  `\` は `/` として読まれ、タブと改行は捨てられる（`x\..\..` や `.<タブ>.` が、手元の別の口への頼みに化ける）。 */
function onDesk(path: string): boolean {
  const clean = path.split(/[?#]/, 1)[0].replace(/^\/+/, "");
  // eslint-disable-next-line no-control-regex
  if (/[\\\u0000-\u001f\u007f]/.test(clean)) return false;
  if (clean.split("/").some((part) => /^(\.|%2e){1,2}$/i.test(part))) return false;
  return DESK.includes(clean.split("/", 1)[0]) || DESK_READ.includes(clean) || DESK_GRANT.test(clean);
}

/** `/files/…`・`/api/v1/files/…`・すでに宛先の付いた URL の、どれでも `/files/…` にそろえる。 */
function strip(path: string, base: string): string {
  if (path.startsWith(`${base}/`)) return path.slice(base.length);
  return path.startsWith(`${ROOT}/`) ? path.slice(ROOT.length) : path;
}

const HOME: Machine = {
  id: "", here: true,
  api: (path, options) => requestJson(ROOT, path, options),
  url: (path) => (path.startsWith(`${ROOT}/`) ? path : `${ROOT}${path}`),
  ws: (path) => wsUrl(path),
  closed: () => "",
  upload: (path, form, onProgress) => uploadWithProgress(`${ROOT}${path}`, form, onProgress),
  key: (name) => name,
  link: (to) => to,
};
export const HERE = HOME;

/** 相手の様子が変わったことを示す失敗。機械の一覧を読み直して、画面の案内を出す。 */
const STATE_CODES = new Set(["machine_asleep", "machine_unreachable", "machine_missing", "desk_version", "desk_not_allowed", "desk_shell_not_allowed", "lend_not_allowed"]);
export const machineProblem = (error: unknown): string => {
  const code = error instanceof ApiError ? (error.detail as { code?: unknown } | undefined)?.code : undefined;
  return typeof code === "string" && STATE_CODES.has(code) ? code : "";
};

/** つなぎ直しても変わらない、WebSocket の断り（番号は 4503 か 4403、理由は reason）。寝ている・届かないは、ここに無い。 */
const REFUSED: Record<string, string> = {
  desk_not_allowed: "この機械を使う許可がありません",
  desk_shell_not_allowed: "この機械の端末を使う許可がありません",
  lend_not_allowed: "この機械を使う許可がありません",
  desk_version: "この機械とは AONEXIS の版が違います",
  desk_not_offered: "この操作は、ほかの機械では使えません",
  desk_protected: "鍵の付いた会話は、ほかの機械からは開けません",
  machine_missing: "この機械は登録されていません",
};

/** 相手の機械へ 1 回で送れる大きさ（8 MiB。添付は multipart の見出しの分だけ小さく見る）。 */
export const AWAY_MAX_BYTES = 8 * 1024 * 1024 - 64 * 1024;

export const MACHINES_KEY = ["at"];
export const refreshMachines = () => shellClient.invalidateQueries({ queryKey: MACHINES_KEY });

function remote(id: string): Machine {
  const base = `${ROOT}/at/${id}`;
  const path = (raw: string) => {
    const to = strip(raw, base);
    if (!onDesk(to)) throw new ApiError(404, "この操作は、ほかの機械では使えません", { code: "desk_not_offered" });
    return to;
  };
  return {
    id, here: false,
    api: async (raw, options) => {
      try {
        return await requestJson(base, path(raw), options);
      } catch (error) {
        if (machineProblem(error)) void refreshMachines();
        throw error;
      }
    },
    url: (raw) => `${base}${path(raw)}`,
    ws: (raw) => wsUrl(path(raw), base),
    closed: ({ code, reason }) => {
      if (code !== 4503 && code !== 4403) return "";
      void refreshMachines();
      return REFUSED[reason] ?? "";
    },
    upload: async (raw, form, onProgress) => uploadWithProgress(`${base}${path(raw)}`, form, onProgress),
    key: (name) => `${name}@${id}`,
    link: (to) => {
      const [rest, hash = ""] = to.split("#", 2);
      const [pathname, query = ""] = rest.split("?", 2);
      const params = new URLSearchParams(query);
      params.set("on", id);
      return `${pathname}?${params}${hash && `#${hash}`}`;
    },
  };
}

const machines = new Map<string, Machine>([["", HOME]]);

/** 機械の宛先。同じ id なら、いつも同じ物を返す。 */
export function machineOf(id: string): Machine {
  let machine = machines.get(id);
  if (!machine) {
    if (!validMachine(id)) throw new Error("機械の id が正しくありません");
    machines.set(id, machine = remote(id));
  }
  return machine;
}

export const MachineContext = createContext<Machine>(HOME);

/** 今の画面の機械。`<MachineScope>` の外では、いつも手元。 */
export const useMachine = (): Machine => useContext(MachineContext);
