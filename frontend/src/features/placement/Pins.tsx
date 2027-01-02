/** 「自分で決めた物」（docs/design-one-computer.md の 3.2）。既定から変えてある指定が 1 行ずつ並ぶ。ここで出来るのは「おまかせに戻す」だけで、
 *  値を変えるのは「くわしく」の今の部品（同じ値を変える所を 2 つ作らない）。戻す口が無い行（reset が null）は、その設定の場所へ送る。 */
import { Link } from "react-router-dom";
import { usePins, useResetPin, type PlacementPin } from "../../api/placement";
import { Skeleton } from "../../components/ui";
import { useToasts } from "../../stores";
import { settingsCardClass, settingsHintClass } from "../settings/primitives";

const small = "inline-flex min-h-11 shrink-0 items-center justify-center whitespace-nowrap rounded-xl border border-zinc-300 px-3.5 text-sm font-medium hover:border-zinc-400 disabled:opacity-40 dark:border-zinc-700 dark:hover:border-zinc-500";

function PinRow({ pin }: { pin: PlacementPin }) {
  const show = useToasts((s) => s.show);
  const reset = useResetPin();
  return (
    <li className="flex flex-wrap items-center justify-between gap-x-4 gap-y-2 px-4 py-3 md:px-5" data-pin={pin.id}>
      <div className="min-w-0 flex-1 basis-56">
        <p className="break-words text-sm font-semibold">{pin.title}</p>
        <p className={`mt-0.5 break-words ${settingsHintClass}`}>{pin.text}</p>
        {reset.isError && <p role="alert" className="mt-1 text-xs text-red-700 dark:text-red-300">戻せませんでした。前の指定のままです。{reset.error instanceof Error && reset.error.message}</p>}
      </div>
      {pin.reset
        ? <button type="button" className={small} disabled={reset.isPending} aria-label={`${pin.title} を、おまかせに戻す`}
          onClick={() => reset.mutate(pin, { onSuccess: () => show(`「${pin.title}」を、おまかせに戻しました`) })}>{reset.isPending ? "戻しています…" : "おまかせに戻す"}</button>
        : <Link to={pin.where} className={small} aria-label={`${pin.title} を、設定で決め直す`}>設定で決め直す</Link>}
    </li>
  );
}

export function Pins() {
  const { data, isError, refetch } = usePins();
  return (
    <section className={`${settingsCardClass} !p-0`} data-testid="pins" aria-labelledby="pins-title">
      <header className="px-4 pb-3 pt-4 md:px-5">
        <h3 id="pins-title" className="text-sm font-semibold">自分で決めた物{data && data.length > 0 && <span className="num ml-2 text-xs font-normal text-zinc-500 dark:text-zinc-400">{data.length} 件</span>}</h3>
        <p className={`mt-1 ${settingsHintClass}`}>前に自分で決めた指定です。指定のある仕事は、そのとおりに動きます。戻すと、おまかせになります。</p>
      </header>
      {isError ? <p role="alert" className="px-4 pb-4 text-sm md:px-5">読み込めませんでした。<button type="button" className="min-h-11 px-2 underline" onClick={() => void refetch()}>もう一度読む</button></p>
        : !data ? <div className="px-4 pb-4 md:px-5"><Skeleton className="h-16 rounded-xl" /></div>
          : data.length === 0 ? <p className="border-t border-zinc-100 px-4 py-4 text-sm text-zinc-600 dark:border-zinc-800 dark:text-zinc-300 md:px-5" data-pins-empty>自分で決めた物はありません。全部、おまかせで動いています。</p>
            : <ul className="divide-y divide-zinc-100 border-t border-zinc-100 dark:divide-zinc-800 dark:border-zinc-800">{data.map((pin) => <PinRow key={pin.id} pin={pin} />)}</ul>}
    </section>
  );
}
