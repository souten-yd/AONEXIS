import { useEffect, useRef, useState } from "react";
import type { ReplyImage } from "./chatState";

const sourceName = { capture: "画面の記録", web: "Web 画像", mediaforge: "MediaForge の生成画像" };
const action = "inline-flex min-h-11 items-center rounded-lg bg-white px-4 text-sm font-medium text-zinc-900";

export function ReplyImages({ images }: { images?: ReplyImage[] }) {
  const [selected, setSelected] = useState<ReplyImage | null>(null);
  const [unavailable, setUnavailable] = useState<Set<string>>(new Set());
  const dialog = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const node = dialog.current;
    if (selected && node && !node.open) node.showModal();
  }, [selected]);

  if (!images?.length) return null;
  return (
    <section aria-label="返答の画像" className="my-2 min-w-0">
      <ul className="flex flex-wrap gap-2">
        {images.map((item, index) => {
          const name = `${sourceName[item.source]} ${index + 1}`;
          return <li key={item.url} className="max-w-full">
            {unavailable.has(item.url) ? <p className="text-sm text-zinc-500">{name}を表示できません</p> :
              <button type="button" onClick={() => setSelected(item)} aria-label={`${name}を拡大`}>
                <img src={item.url} alt={name} loading="lazy" className="max-h-40 max-w-full rounded-lg object-contain"
                  onError={() => setUnavailable((previous) => new Set(previous).add(item.url))} />
              </button>}
            {item.referenceId && <p className="text-xs text-zinc-600 dark:text-zinc-400">出典 [{item.referenceId}]</p>}
          </li>;
        })}
      </ul>
      {selected && <dialog ref={dialog} onClose={() => setSelected(null)} aria-label={sourceName[selected.source]}
        className="m-auto max-h-[96dvh] w-fit max-w-[96vw] rounded-xl bg-zinc-900 p-3 text-white backdrop:bg-black/75">
        <img src={selected.url} alt={sourceName[selected.source]} className="max-h-[78dvh] max-w-full object-contain" />
        <div className="mt-2 flex flex-wrap justify-end gap-2">
          <a className={action} href={selected.url} download="assistant-image.png">保存</a>
          <button className={action} type="button" onClick={() => dialog.current?.close()}>閉じる</button>
        </div>
      </dialog>}
    </section>
  );
}
