/** 画面（route）を開いたときに読む。
 *
 *  - 読み終えている画面は、待ちの表示を挟まずその場で描く（React.lazy は読み終えていても 1 度は待ちの表示を通る）。
 *  - 入った後の手の空いた時間に、よく使う順で 1 つずつ先に読んでおく（preloadPages）。画面の行き来で待たせない。
 *  - 再デプロイの後、開きっぱなしの古い画面は消えた chunk を読みに行って "Importing a module script failed" で落ちる。
 *    1 度だけ自動で読み直して戻る。 */
import { lazy, Suspense, useState, type ComponentType, type ReactNode } from "react";
import { LoadingView } from "../components/Loader";

type Module<P> = { default: ComponentType<P> };
export type LazyPage<P extends object> = ((props: P) => ReactNode) & { preload: () => Promise<unknown> };

const RELOAD_KEY = "cd-chunk-reload";

async function loadOrReload<P>(load: () => Promise<Module<P>>): Promise<Module<P>> {
  try {
    return await load();
  } catch (error) {
    const last = Number(sessionStorage.getItem(RELOAD_KEY) || 0);
    if (Date.now() - last > 10_000) {
      sessionStorage.setItem(RELOAD_KEY, String(Date.now()));
      location.reload();
      await new Promise(() => {});   // 読み直しが終わるまでエラーの画面を出さない
    }
    throw error;
  }
}

export function lazyPage<P extends object = object>(load: () => Promise<Module<P>>, fallback: ReactNode = <LoadingView />): LazyPage<P> {
  let ready: ComponentType<P> | null = null;
  const keep = (m: Module<P>) => { ready = m.default; return m; };
  const Lazy = lazy(() => loadOrReload(load).then(keep)) as unknown as ComponentType<P>;
  function Page(props: P) {
    // 開いたときに決めて、開いている間は変えない（途中で差し替えると画面の状態が消える）
    const [Ready] = useState(() => ready);
    return Ready ? <Ready {...props} /> : <Suspense fallback={fallback}><Lazy {...props} /></Suspense>;
  }
  // 先読みの失敗は黙っておく（開いたときにもう 1 度読み、だめなら上の読み直しへ）
  return Object.assign(Page, { preload: () => (ready ? Promise.resolve() : load().then(keep, () => undefined)) });
}

/** 手の空いた時間に 1 つずつ先に読む。通信を節約する設定の端末では読まない。戻り値で止められる。 */
export function preloadPages(pages: { preload: () => Promise<unknown> }[], delayMs = 1500): () => void {
  const saving = (navigator as Navigator & { connection?: { saveData?: boolean } }).connection?.saveData;
  if (saving) return () => {};
  let stopped = false;
  const idle = () => new Promise<void>((done) => (window.requestIdleCallback ? window.requestIdleCallback(() => done(), { timeout: 3000 }) : window.setTimeout(done, 200)));
  const timer = window.setTimeout(async () => {
    for (const page of pages) {
      await idle();
      if (stopped) return;
      await page.preload();
    }
  }, delayMs);
  return () => { stopped = true; window.clearTimeout(timer); };
}
