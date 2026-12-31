/** Splash（Apple シリコンの Mac）のモデル登録と個別設定。
 *
 *  Splash で取得済みのモデルを backend が見つけるので、選んで「登録」を押すだけ。細かい値は登録した後の個別設定で変える。
 */
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { api } from "../../api/client";
import { Skeleton } from "../../components/ui";
import { useAuth, useToasts } from "../../stores";
import { gbText } from "../settings/NodeCache";
import { ProcessModelSheet, useProcessState, type ProcessInstance, type ProcessState } from "./ProcessModelSheet";
import { invalidateRuntimeQueries } from "./runtimeSettingValues";

interface SplashInstance extends ProcessInstance { model: string; lora: string; ctx_size: number }
/** 手元で見つかったモデル。alias と port は、そのまま登録できる空きの値。 */
interface FoundModel {
  model: string; name: string; quantization: string; size_bytes: number; vision: boolean; lora: string; registered: string; alias: string; port: number;
}
interface SplashState extends ProcessState<SplashInstance> { found: { models: FoundModel[]; loras: string[] } }

export function SplashRegisterPanel({ onDone }: { onDone: () => void }) {
  const qc = useQueryClient();
  const show = useToasts((s) => s.show);
  const can = useAuth((s) => s.can);
  const { data: state, error } = useProcessState<SplashState>("splash");
  const register = useMutation({
    mutationFn: ({ alias, model, lora, port }: FoundModel) => api("/models/splash/instances", { method: "POST", json: { alias, model, lora, port } }),
    onSuccess: async () => {
      await Promise.all(invalidateRuntimeQueries(qc, "splash"));
      show("登録しました。ロードで起動できます");
      onDone();
    },
    onError: (e) => show(e instanceof Error ? e.message : "登録できませんでした", "error"),
  });
  if (error && !state) return <p className="text-xs text-red-600">手元のモデルを読めませんでした。閉じて開き直してください</p>;
  if (!state) return <Skeleton className="h-24" />;
  const found = state.found.models;
  if (!found.length) return <div className="space-y-1 rounded-xl border border-zinc-200 p-3 text-xs text-zinc-600 dark:border-zinc-700 dark:text-zinc-300" data-splash-empty>
    {state.runtime.installed ? <p>Splash で取得済みのモデルが見つかりません。Splash で 1 度動かしたモデルが、ここに並びます。</p>
      : <p>Splash の本体が見つかりません。導入先の runtimes フォルダに splash-（版の番号）の名前で置いてから、開き直してください。</p>}
  </div>;
  return <div className="space-y-2" data-splash-found>
    <p className="text-xs text-zinc-500 dark:text-zinc-400">この Mac にあるモデルです。取得し直さずに登録できます。</p>
    <ul className="space-y-2">
      {found.map((item) => <li key={item.model} className="flex flex-wrap items-center justify-between gap-x-3 gap-y-2 rounded-xl border border-zinc-200 p-3 dark:border-zinc-700">
        <div className="min-w-0 flex-1 basis-40">
          <p className="break-words text-sm font-semibold">{item.name}</p>
          <p className="break-words text-xs text-zinc-500">{[item.quantization, item.size_bytes ? gbText(item.size_bytes) : "", item.lora && `LoRA ${item.lora}`]
            .filter(Boolean).join(" · ")}</p>
        </div>
        {item.registered
          ? <span className="shrink-0 text-xs text-zinc-500">登録済み</span>
          : can("workflows.edit") && <button type="button" className="min-h-11 shrink-0 rounded-xl bg-accent-600 px-4 text-sm font-medium text-white hover:bg-accent-700 disabled:opacity-40" disabled={register.isPending} aria-label={`${item.name} を登録`}
            onClick={() => register.mutate(item)}>{register.isPending && register.variables?.model === item.model ? "登録中…" : "登録"}</button>}
      </li>)}
    </ul>
    <p className="text-[11px] text-zinc-500">使うメモリーや LoRA は、登録した後にモデルの一覧の「個別設定」で変えられます。</p>
  </div>;
}

export function SplashDetailSheet({ alias, onClose }: { alias: string; onClose: () => void }) {
  return <ProcessModelSheet<SplashInstance> runtime="splash" alias={alias} label={(version) => `Splash ${version}`}
    rows={(item) => [["モデル", item.model], ...(item.ctx_size ? [["文脈の上限", `${Math.round(item.ctx_size / 1024)}k`] as [string, string]] : [])]}
    onClose={onClose} />;
}
