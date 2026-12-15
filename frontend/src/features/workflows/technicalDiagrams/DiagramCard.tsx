import { useEffect, useRef, useState, type ReactNode } from "react";
import { writeClipboard } from "../../../lib/clipboard";
import type { DiagramKind } from "./syntax";

const action = "inline-flex min-h-11 items-center rounded-lg px-2 text-xs font-medium text-accent-700 hover:bg-zinc-100 focus-visible:outline focus-visible:outline-2 dark:text-accent-300 dark:hover:bg-zinc-800";
const sheet = "rounded-lg border border-zinc-200 bg-white p-2 dark:border-zinc-700";
const diagramName: Record<DiagramKind, string> = {
  mermaid: "構成図", wavedrom: "タイミング図", figure: "図解", chart: "グラフ",
};

export function DiagramCard({ kind, source, fallback }: {
  kind: DiagramKind; source: string; fallback: ReactNode;
}) {
  const [url, setUrl] = useState("");
  const [failed, setFailed] = useState(false);
  const [copyState, setCopy] = useState("");
  const [canScroll, setCanScroll] = useState(false);
  const dialog = useRef<HTMLDialogElement>(null);
  const anchor = useRef<HTMLElement>(null);
  const open = useRef<HTMLButtonElement>(null);
  const preview = useRef<HTMLDivElement>(null);
  const name = diagramName[kind];
  const zoomWidth = kind === "chart" || kind === "figure" ? " [&>img]:min-w-[640px]" : "";
  useEffect(() => {
    let closed = false, pending = false, objectUrl = "";
    setUrl(""); setFailed(false); setCopy("");
    const render = () => {
      if (pending || closed) return;
      pending = true;
      void import("./render").then(({ renderDiagram }) => renderDiagram(kind, source)).then(svg => {
        if (closed) return;
        objectUrl = URL.createObjectURL(new Blob([svg], { type: "image/svg+xml;charset=utf-8" }));
        setUrl(objectUrl);
      }).catch(() => { if (!closed) setFailed(true); });
    };
    const observer = "IntersectionObserver" in window ? new IntersectionObserver(entries => {
      if (entries.some(entry => entry.isIntersecting)) { render(); observer?.disconnect(); }
    }, { rootMargin: "180px" }) : null;
    if (observer && anchor.current) observer.observe(anchor.current);
    else render();
    return () => {
      closed = true;
      observer?.disconnect();
      if (objectUrl) URL.revokeObjectURL(objectUrl);
    };
  }, [kind, source]);
  useEffect(() => {
    setCanScroll(false);
    const pane = preview.current;
    if (!url || kind !== "mermaid" || !pane) return;
    const measure = () => setCanScroll(pane.scrollWidth > pane.clientWidth + 1);
    const image = pane.querySelector("img");
    image?.addEventListener("load", measure);
    window.addEventListener("resize", measure);
    const resize = typeof ResizeObserver === "function" ? new ResizeObserver(measure) : null;
    resize?.observe(pane);
    if (image) resize?.observe(image);
    measure();
    return () => {
      resize?.disconnect();
      image?.removeEventListener("load", measure);
      window.removeEventListener("resize", measure);
    };
  }, [url, kind]);
  if (failed) return <div data-diagram-fallback aria-label="図の原文">
    <p className="text-xs text-zinc-500 dark:text-zinc-400">図として表示できないため、原文を表示しています。</p>
    {fallback}
  </div>;
  const picture = <img className="block h-auto max-w-full" src={url} alt={name} onError={() => setFailed(true)} />;
  return (
    <figure ref={anchor} data-technical-diagram={kind} aria-label={name}
      className="my-2 min-w-0 max-w-full overflow-hidden rounded-xl border border-zinc-200 bg-zinc-50 dark:border-zinc-700 dark:bg-zinc-900">
      <figcaption className="flex flex-wrap items-center gap-x-1 px-2.5 text-xs">
        <span className="mr-auto py-2 font-semibold">{name}</span>
        {url && <>
          <button type="button" className={action} ref={open} onClick={() => dialog.current?.showModal()}>拡大</button>
          <a className={action} href={url} download={`assistant-${kind}.svg`}>SVG保存</a>
        </>}
        <button type="button" className={action} onClick={async () => setCopy(await writeClipboard(source) ? "コピーしました" : "コピーできませんでした")}>原文をコピー</button>
        {copyState && <span role="status" className="w-full px-2">{copyState}</span>}
      </figcaption>
      {url ? <>
        {canScroll && <p className="px-3 pb-1 text-xs text-zinc-500 dark:text-zinc-400">横にスクロールして図の続きを表示</p>}
        <div ref={preview} data-diagram-preview tabIndex={canScroll ? 0 : undefined}
          aria-label={canScroll ? "横にスクロールできる構成図" : undefined}
          className={`${sheet} mx-2 min-w-0${kind === "mermaid" ? " overflow-x-auto [&>img]:max-w-none" : ""}`}>{picture}</div>
      </>
        : <p className="px-3 pb-2 text-xs text-zinc-500 dark:text-zinc-400">図を準備しています</p>}
      <details className="min-w-0 px-2 pb-1">
        <summary className="min-h-11 cursor-pointer py-3 text-xs text-zinc-600 dark:text-zinc-300">原文を表示</summary>
        {fallback}
      </details>
      {url && <dialog ref={dialog} aria-label={`${name}の拡大`} onClose={() => open.current?.focus()}
        className="m-auto max-h-[92dvh] w-[min(94vw,1100px)] max-w-none overflow-auto rounded-xl border border-zinc-300 bg-white p-3 text-zinc-950 backdrop:bg-black/60 dark:border-zinc-700 dark:bg-zinc-900 dark:text-zinc-100">
        <div className="flex items-center justify-between px-1">
          <strong>{name}</strong>
          <button type="button" className={action} autoFocus onClick={() => dialog.current?.close()}>閉じる</button>
        </div>
        <div className={`${sheet} max-h-[78dvh] overflow-auto [&>img]:max-w-none${zoomWidth}`} tabIndex={0} data-diagram-zoom>{picture}</div>
      </dialog>}
    </figure>
  );
}
