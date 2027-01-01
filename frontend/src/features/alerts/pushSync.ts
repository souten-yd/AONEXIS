/** この端末の Web Push の購読と、サーバーの名簿・鍵のずれを見つけて直す。
 *
 * 機械を入れ替える（控えが表になる・表に戻す）と、サーバーの名簿と鍵は前の表の物に替わる。端末は前の鍵で購読したままなので、
 * 端末の購読だけを見て「受け取っています」と出すと、1 通も届かないのに気づけない（2027-01-01）。
 * 「受け取っている」と言うのは、端末に購読があり、サーバーの名簿にあり、購読の鍵がいまの公開鍵と同じときだけ。
 * ずれていたら、通知の許可が済んでいる端末は黙って登録し直す（鍵が違えば購読を作り直す）。人が止めた・外した端末は戻さない。
 * 起動のときに 1 回（AppLayout）と、通知の設定を開いたときに呼ぶ。端末に購読が無ければ、サーバーへは何も聞かない
 * （「受け取りたい」印があるのに購読が無い = 作り直しの途中で途切れた端末だけは、公開鍵を聞いて作り直す）。
 * 確かめの通信が失敗したときは、ずれているとは言わない（分からない = unknown。起動のときは何も知らせない）。
 * endpoint は、知っていればその端末へ通知を送れる資格情報。本文でだけ送り、URL・ログ・画面に出さない。 */
import { api } from "../../api/client";

export type PushHere =
  /** unknown は、サーバーに聞けなかった（つながらない・一時の失敗）。ずれているかは分からないので、騒がない。 */
  | { state: "unsupported" | "off" | "on" | "unknown" }
  /** 購読はあるのに、サーバーの登録とずれていて、自動では直せなかった。reason を出し、「登録し直す」を押してもらう。 */
  | { state: "stale"; reason: string };

/** 人がこの端末で「止める」を押した印。購読の取り消しに失敗して端末に残っていても、勝手に登録し直さない。 */
const STOPPED_KEY = "control-deck:push-stopped";
/** この端末で受け取りたい印。購読を作り直す（取り消して作る）前に必ず付ける。取り消した後で作れなかった・閉じられたとき、
 *  端末には購読が残らないので、この印だけが「直す物がある」と教える。人が「止める」を押したら消す。 */
const WANTED_KEY = "control-deck:push-wanted";
/** 起動のときの知らせを、もう出した印。同じずれを、開くたびに赤く言わない（端末の設定で通知を切った人には、ずっと続く）。受け取れる形に戻ったら消す。 */
const TOLD_KEY = "control-deck:push-told";
const FRESH_MS = 30_000;

export const pushSupported = () => typeof window !== "undefined" && "serviceWorker" in navigator && "PushManager" in window && "Notification" in window;
export const isIos = () => /iPhone|iPad|iPod/.test(navigator.userAgent) || (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);

export function deviceLabel(): string {
  const ua = navigator.userAgent;
  const os = /iPhone/.test(ua) ? "iPhone" : /iPad/.test(ua) || isIos() ? "iPad" : /Android/.test(ua) ? "Android"
    : /Mac OS X/.test(ua) ? "Mac" : /Windows/.test(ua) ? "Windows" : /Linux/.test(ua) ? "Linux" : "端末";
  const browser = /Edg\//.test(ua) ? "Edge" : /Firefox\//.test(ua) ? "Firefox" : /Chrome\//.test(ua) ? "Chrome" : /Safari\//.test(ua) ? "Safari" : "";
  return browser ? `${os}・${browser}` : os;
}

function keyBytes(base64url: string): Uint8Array {
  const padded = (base64url + "=".repeat((4 - (base64url.length % 4)) % 4)).replace(/-/g, "+").replace(/_/g, "/");
  return Uint8Array.from(atob(padded), (c) => c.charCodeAt(0));
}

/** 購読を作ったときの鍵が、いまの公開鍵と同じか。ブラウザが鍵を返さなければ null（分からない。名簿にあるかだけで決める）。 */
function sameKey(sub: PushSubscription, publicKey: string): boolean | null {
  const held = sub.options?.applicationServerKey;
  if (!held) return null;
  const mine = new Uint8Array(held), theirs = keyBytes(publicKey);
  return mine.length === theirs.length && mine.every((byte, index) => byte === theirs[index]);
}

const stoppedHere = () => { try { return localStorage.getItem(STOPPED_KEY) === "1"; } catch { return false; } };
const wantedHere = () => { try { return localStorage.getItem(WANTED_KEY) === "1"; } catch { return false; } };
const put = (key: string, on: boolean) => { try { if (on) localStorage.setItem(key, "1"); else localStorage.removeItem(key); } catch { /* 覚えられなくても、サーバーの印がある */ } };
/** 止めた印と、受け取りたい印は、どちらか片方だけ。 */
const markStopped = (on: boolean) => { put(STOPPED_KEY, on); if (on) put(WANTED_KEY, false); };
const markWanted = () => put(WANTED_KEY, true);

/** Service Worker の登録。まだ無い（開発中・登録の前）なら、待たずに null。 */
async function registration(): Promise<ServiceWorkerRegistration | null> {
  if (!pushSupported()) return null;
  return (await navigator.serviceWorker.getRegistration()) ?? null;
}

async function register(sub: PushSubscription): Promise<void> {
  await api("/push/subscriptions", { method: "POST", json: { endpoint: sub.endpoint, keys: sub.toJSON().keys, label: deviceLabel() } });
}

/** いまの公開鍵の購読にする。前の鍵の購読が残っていたら、取り消して作り直す（前の登録は、止めたとは覚えさせずに片づける）。 */
async function subscribeWith(reg: ServiceWorkerRegistration, publicKey: string, held: PushSubscription | null): Promise<PushSubscription> {
  if (held && sameKey(held, publicKey) !== false) return held;
  if (held) {
    const old = held.endpoint;
    markWanted();                                           // 取り消した後で途切れても、次に開いたときに作り直せるように
    await held.unsubscribe();
    await api("/push/subscriptions", { method: "DELETE", json: { endpoint: old, stopped: false } }).catch(() => undefined);
  }
  return reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: keyBytes(publicKey) as BufferSource });
}

async function look(repair: boolean): Promise<PushHere> {
  if (!pushSupported()) return { state: "unsupported" };
  const reg = await registration();
  const sub = await reg?.pushManager.getSubscription();
  if (!reg) return { state: "off" };
  if (!sub) {
    if (!wantedHere() || stoppedHere()) return { state: "off" };      // 購読が無い端末は、サーバーへ聞かない
    // 受け取りたい印だけが残っている: 購読を作り直す途中で途切れた（取り消した後に、作れなかった・閉じられた）
    if (Notification.permission !== "granted") return { state: "stale", reason: "通知の許可が外れています。端末の設定で AONEXIS の通知を許可してから、「登録し直す」を押してください。" };
    if (!repair) return { state: "stale", reason: "この端末の登録が途中で途切れています。" };
    let key: string;
    try {
      key = (await api<{ public_key: string }>("/push/public-key")).public_key;
    } catch {
      return { state: "unknown" };
    }
    try {
      await register(await subscribeWith(reg, key, null));
      return { state: "on" };
    } catch (error) {
      const why = error instanceof Error && error.message ? `（${error.message.slice(0, 120)}）` : "";
      return { state: "stale", reason: `この端末の登録が途中で途切れていて、自動では直せませんでした${why}。「登録し直す」を押してください。` };
    }
  }
  let seen: { registered: boolean; stopped: boolean; public_key: string };
  try {
    seen = await api<{ registered: boolean; stopped: boolean; public_key: string }>("/push/subscriptions/check", { method: "POST", json: { endpoint: sub.endpoint } });
  } catch {
    return { state: "unknown" };                             // 聞けなかっただけ。ずれているとは言わない
  }
  const same = sameKey(sub, seen.public_key);
  if (seen.registered && same !== false) { if (!stoppedHere()) markWanted(); return { state: "on" }; }
  if (seen.stopped || stoppedHere()) { put(WANTED_KEY, false); return { state: "off" }; }      // 人が止めた・外した。後で購読が消えても、戻さない
  if (Notification.permission !== "granted") return { state: "stale", reason: "通知の許可が外れています。端末の設定で AONEXIS の通知を許可してから、「登録し直す」を押してください。" };
  if (!repair) return { state: "stale", reason: "この端末の登録が、サーバーの登録とずれています。" };
  try {
    markWanted();
    await register(await subscribeWith(reg, seen.public_key, sub));
    return { state: "on" };
  } catch (error) {
    const why = error instanceof Error && error.message ? `（${error.message.slice(0, 120)}）` : "";
    return { state: "stale", reason: `この端末の登録がサーバーとずれていて、自動では直せませんでした${why}。「登録し直す」を押してください。` };
  }
}

let last: { at: number; result: Promise<PushHere> } | null = null;

/** ずれを見て、直せるなら直す。続けて呼ばれても、30 秒は同じ答えを使い回す（起動のときと、設定を開いたときで 2 度聞かない）。 */
export function syncPush(fresh = false): Promise<PushHere> {
  if (!fresh && last && Date.now() - last.at < FRESH_MS) return last.result;
  const result = look(true).catch((): PushHere => ({ state: "unknown" }));
  last = { at: Date.now(), result };
  void result.then((found) => { if (found.state === "unknown" && last?.result === result) last = null; });      // 分からなかった答えは使い回さない（次に開いたときに聞き直す）
  return result;
}

/** 起動のときに、ずれを知らせるか。1 つのずれに 1 回だけ。設定 › 通知 には、直るまで理由とボタンが出ている。 */
export function tellDrift(found: PushHere): boolean {
  if (found.state === "on" || found.state === "off") put(TOLD_KEY, false);
  if (found.state !== "stale") return false;
  try { if (localStorage.getItem(TOLD_KEY) === "1") return false; } catch { /* 覚えられなければ、知らせる */ }
  put(TOLD_KEY, true);
  return true;
}

/** 人が「受け取る」「登録し直す」を押した。許可は、押した操作の中で、最初の await より前に求める（WebKit は、許可が未定のときだけ操作の直後かを確かめる）。 */
export async function enablePush(): Promise<PushHere> {
  const permission = await Notification.requestPermission();
  if (permission !== "granted") throw new Error("通知が許可されていません。端末の設定で AONEXIS の通知を許可してください");
  const { public_key } = await api<{ public_key: string }>("/push/public-key");
  const reg = await navigator.serviceWorker.ready;
  await register(await subscribeWith(reg, public_key, await reg.pushManager.getSubscription()));
  markStopped(false);
  markWanted();
  last = { at: Date.now(), result: Promise.resolve({ state: "on" }) };
  return { state: "on" };
}

/** 人が「止める」を押した。先に印を付けるので、途中で失敗しても、次に開いたときに勝手に戻らない。 */
export async function disablePush(): Promise<void> {
  markStopped(true);
  const sub = await (await registration())?.pushManager.getSubscription();
  if (sub) {
    await api("/push/subscriptions", { method: "DELETE", json: { endpoint: sub.endpoint } });
    await sub.unsubscribe();
  }
  last = { at: Date.now(), result: Promise.resolve({ state: "off" }) };
}

/** 試験用: 使い回している答えを捨てる。 */
export function forgetPushSync(): void { last = null; }
