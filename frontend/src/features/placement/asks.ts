/** 「聞いてから」の問いの台（docs/design-one-computer.md の 3 節。サーバーは backend/app/placement/asks.py）。
 *
 *  サーバーは、起こす前・家の外の AI へ送る前に聞く決まりなら、何もせずに needs_ask を返す。ここは、その頼みを止めたまま問いを出し、
 *  答え（POST /placement/asks/{id}）の後に、同じ頼みをもう一度送る。頼んだ所（会話・開発・調査・チーム・試験のどれでも）から見ると、
 *  返事が遅いだけで、問いと答えの部品は AskDock の 1 つ。
 *  - 起こす → 「はい」: 起きるのを待って進む（待つ間は「待たずに、いまある力で」へ替えられる）。「いいえ」: 起こさずに送り直す。
 *  - 送る → 「はい」: その 1 回を送る。「いいえ」: 送らずに、やめたと伝える。
 *  通信の形が違って止められない頼み（流れの途中で断られた物）は、GET /placement/asks の一覧から同じ部品に出し、答えた後の頼み直しは人がする。 */
import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { create } from "zustand";
import { ApiError, api, isAskDetail, setAskHandler, type Resend } from "../../api/client";
import { usePrefs } from "../../api/placement";
import { shellClient } from "../../api/queryClient";
import { useAuth, useToasts } from "../../stores";

/** answerable が false の問いは、この人には答えられない（管理者だけが答えられる物）。who は、だれに頼むか（サーバーの言葉。無ければ「設定を管理できる人」）。 */
export interface Ask { id: string; what: "wake" | "outside"; target: string; name: string; text: string; turn?: string; at?: number; until?: number; answerable?: boolean; who?: string;
  /** 聞く訳（ask = 聞いてからの設定 / kept = この機械は自動で起こさない / games・unsure = ゲームをする機械）と、起きるまでの見込み（実績が無ければ null）。 */
  code?: string; wake_s?: number | null }
/** asking = 答えを待っている / sending = 答えを送っている / waiting = 起きるのを待っている（skip で、待たずに進める）。held は、止めている頼みがある。 */
export interface AskRow { ask: Ask; phase: "asking" | "sending" | "waiting"; held: boolean; answer: (yes: boolean) => void; skip?: () => void;
  /** 答えられない問い: だれに頼むかの 1 文（ボタンは「閉じる」だけ。answer は、閉じる）。 */ blocked?: string }

/** 答えられない時に、だれに頼むか（1 文）。 */
export const askElse = (ask: Ask) => `${ask.what === "wake" ? `${ask.name} を起こしてよいか` : "家の外の AI へ送ってよいか"}は、${ask.who || "設定を管理できる人"}が決めます。その人に頼んでください。`;
const forbidden = (error: unknown) => error instanceof ApiError && error.status === 403;

/** 「起こさずに」で送り直す時の印。サーバーがこの印を読んで、起こさずに、いま使える所で動かす（読まない間は、もう一度 needs_ask が返り、進めていないと伝える）。 */
export const NO_WAKE_HEADER = { "X-Placement-Wake": "no" };
export const asksKey = ["placement", "asks"] as const;

export const useAskStore = create<{ rows: AskRow[]; put: (row: AskRow) => void; drop: (id: string) => void }>((set) => ({
  rows: [],
  put: (row) => set((s) => ({ rows: s.rows.some((one) => one.ask.id === row.ask.id) ? s.rows.map((one) => (one.ask.id === row.ask.id ? row : one)) : [...s.rows, row] })),
  drop: (id) => set((s) => ({ rows: s.rows.filter((one) => one.ask.id !== id) })),
}));

/** 断りの中の問い（無ければ null）。 */
export function askOf(detail: unknown): Ask | null {
  if (!isAskDetail(detail)) return null;
  const one = detail as { ask?: unknown; error?: { ask?: unknown }; data?: { ask?: unknown } };
  const ask = (one.ask ?? one.error?.ask ?? one.data?.ask) as Partial<Ask> | undefined;
  return ask && typeof ask.id === "string" && (ask.what === "wake" || ask.what === "outside")
    ? { id: ask.id, what: ask.what, target: String(ask.target ?? ""), name: String(ask.name ?? ask.target ?? ""), text: String(ask.text ?? ""), turn: ask.turn, at: ask.at, until: ask.until,
      answerable: ask.answerable !== false, who: typeof ask.who === "string" ? ask.who : undefined, code: typeof ask.code === "string" ? ask.code : undefined,
      wake_s: typeof ask.wake_s === "number" ? ask.wake_s : null } : null;
}

/** 同じ問いを待っている頼み（同時に 2 つの頼みが同じ問いを受けることがある。答えは 1 回だけ送る）。 */
const pending = new Map<string, Promise<boolean>>();

/** 問いを出して、答えを送り終えるまで待つ。true = はい。 */
function answered(ask: Ask): Promise<boolean> {
  const before = pending.get(ask.id);
  if (before) return before;
  const { put, drop } = useAskStore.getState();
  const made = new Promise<boolean>((resolve, reject) => {
    const done = (keep = false) => { pending.delete(ask.id); if (!keep) drop(ask.id); };
    // 答えられない問い（はじめから分かっている・答えたら断られた）: だれに頼むかを出し、閉じたら、進めていないと伝える
    const block = (said = askElse(ask)) => put({ ask, phase: "asking", held: true, blocked: said, answer: () => { done(); reject(new ApiError(403, `${said.replace(/。?$/, "。")}この頼みは進めていません。`, { code: "needs_ask", declined: true, ask })); } });
    const answer = (yes: boolean) => {
      put({ ask, phase: "sending", held: true, answer: () => undefined });
      send(ask, yes).then(() => { done(yes && ask.what === "wake"); resolve(yes); }, (error) => { if (forbidden(error)) block((error as ApiError).message || undefined); else { done(); reject(error); } });      // 403 と 409 の訳は、サーバーの文のまま
    };
    if (ask.answerable === false) block(); else put({ ask, phase: "asking", held: true, answer });
  });
  pending.set(ask.id, made);
  return made;
}

/** 答えを送る。期限が切れた問い（404）への「はい」は、送り直しに任せる（まだ聞く決まりなら、もう一度断りが返る）。「いいえ」は、消えていればそれでよい。 */
async function send(ask: Ask, yes: boolean): Promise<void> {
  try {
    await api(`/placement/asks/${encodeURIComponent(ask.id)}`, { method: "POST", json: { yes } });
  } catch (error) {
    if (!(error instanceof ApiError && error.status === 404)) throw error;
  }
  void shellClient.invalidateQueries({ queryKey: asksKey });
}

const declined = (ask: Ask, status: number) => new ApiError(status,
  ask.what === "wake" ? `${ask.name} を起こさなかったので、この頼みは進めていません。` : "家の外の AI へは送らずに、やめました。", { code: "needs_ask", declined: true, ask });

/** 起こさずに送り直す。サーバーがまだ聞いてくる（起こさない道が無い）なら、その問いを消して、進めていないと伝える。 */
async function withoutWaking<T>(ask: Ask, resend: Resend<T>): Promise<T> {
  try {
    return await resend(NO_WAKE_HEADER);
  } catch (error) {
    const again = error instanceof ApiError ? askOf(error.detail) : null;
    if (!again) throw error;
    void api(`/placement/asks/${encodeURIComponent(again.id)}`, { method: "POST", json: { yes: false } }).catch(() => undefined);
    throw declined(ask, (error as ApiError).status);
  }
}

const hold = async <T,>(detail: unknown, error: ApiError, resend: Resend<T>, signal?: AbortSignal | null): Promise<T> => {
  const ask = askOf(detail);
  if (!ask) throw error;
  const { put, drop } = useAskStore.getState();
  // 頼んだ所がやめたら（画面を離れた・止めるを押した）、問いも下げる
  const left = new Promise<never>((_resolve, reject) => signal?.addEventListener("abort", () => { drop(ask.id); reject(new DOMException("中断しました", "AbortError")); }, { once: true }));
  left.catch(() => undefined);      // 答えた後にやめても、落ちない
  const yes = await Promise.race([answered(ask), left]);
  if (!yes) {
    if (ask.what === "outside") throw declined(ask, error.status);
    return withoutWaking(ask, resend);
  }
  if (ask.what === "outside") return resend();
  // 起こしている間: 起きるのを待つ頼みを送り直し、「待たずに、いまある力で」を押せば、それをやめて起こさずに送り直す
  const stop = new AbortController();
  put({ ask, phase: "waiting", held: true, answer: () => undefined, skip: () => stop.abort() });
  try {
    return await resend(undefined, stop.signal);
  } catch (failed) {
    if (stop.signal.aborted && !signal?.aborted) return await withoutWaking(ask, resend);
    throw failed;
  } finally {
    drop(ask.id);
  }
};
setAskHandler(hold);

/** いま出す問い。止めている頼みの問いを先に、その後に、一覧にだけある問い（流れの途中で断られた頼み。答えた後の頼み直しは人がする）。
 *  コマンド・チーム・Add-on の頼みは、失敗の文だけが返るので、問いはこの一覧から拾う。「聞いてから」を選んでいる間は短い間隔で、
 *  ほかの間も（上限を超えた機械・ゲームをする機械は、選ぶ前でも聞くことがある）ゆっくり聞く。 */
export function useAskRows(): AskRow[] {
  const can = useAuth((s) => s.can);
  const show = useToasts((s) => s.show);
  const held = useAskStore((s) => s.rows);
  const prefs = usePrefs(can("workflows.run")).data;
  const asks = !!prefs && ((prefs.chosen.wake && prefs.wake === "ask") || (prefs.chosen.outside && prefs.outside === "ask"));
  const { data } = useQuery({ queryKey: asksKey, queryFn: async () => (await api<{ asks: Ask[] }>("/placement/asks")).asks, enabled: can("workflows.run"), refetchInterval: asks ? 8_000 : 30_000, retry: false, staleTime: 2_000 });
  const [closed, setClosed] = useState<string[]>([]);      // 答えられない問いを、この画面で閉じた物
  const listed = (data ?? []).filter((ask) => !held.some((row) => row.ask.id === ask.id) && !closed.includes(ask.id)).map((ask): AskRow => ask.answerable === false ? {
    ask, phase: "asking", held: false, blocked: askElse(ask), answer: () => setClosed((ids) => [...ids, ask.id]),
  } : {
    ask, phase: "asking", held: false,
    answer: (yes) => void send(ask, yes).then(
      () => { if (yes) show(ask.what === "wake" ? `${ask.name} を起こしています。起きたら、もう一度頼んでください` : "もう一度頼むと、家の外の AI へ送ります"); },
      (error) => { if (forbidden(error)) setClosed((ids) => [...ids, ask.id]); show(error instanceof Error && error.message ? error.message : forbidden(error) ? askElse(ask) : "答えを送れませんでした", "error"); }),
  });
  return [...held, ...listed];
}
