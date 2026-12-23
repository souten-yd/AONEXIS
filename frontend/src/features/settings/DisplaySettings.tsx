/** 画面表示（この PC に繋いだ画面のデスクトップ）の入・切と、いまの RAM・VRAM。
 *
 * 2026-11-30 利用者「RAM の占有を解放するため、ディスプレイ表示の有効化／無効化を選択できるように」。
 * 判断と操作はサーバー（backend/app/display_power/service.py）。root が要るので、一度だけの設定が済むまでは押せない。
 * AONEXIS・SSH・Tailscale・ランタイムは止まらない。ここからいつでも戻せる。 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../../api/client";
import { useToasts } from "../../stores";

interface DisplayStatus {
  /** デスクトップを終える仕組みが無い OS（Mac）。画面だけを消す・点ける */
  screen_only?: boolean;
  unit: string | null;
  on: boolean;
  ram: { total_mb: number; available_mb: number };
  display_ram: { mb: number | null; processes: number };
  vram: { card: string; used_mb: number; total_mb: number; boot_display: boolean }[];
  helper_ready: boolean;
  setup_message: string;
  linger: boolean;
  can_turn_off: boolean;
  can_turn_on: boolean;
  off_blocked_reason: string;
}
interface DisplayResult { state: "ok" | "skipped" | "needs_setup" | "blocked" | "error"; message: string; status: DisplayStatus }

const gb = (mb: number) => (mb / 1024).toFixed(1) + " GB";

export function DisplaySettings() {
  const qc = useQueryClient();
  const show = useToasts((s) => s.show);
  const { data } = useQuery({ queryKey: ["display-settings"], queryFn: () => api<DisplayStatus>("/settings/display"), refetchInterval: 15000 });
  const save = useMutation({
    mutationFn: (enabled: boolean) => api<DisplayResult>("/settings/display", { method: "PUT", json: { enabled } }),
    onSuccess: (r) => {
      qc.setQueryData(["display-settings"], r.status);
      if (r.state === "ok" || r.state === "skipped") show(r.status.on ? "画面表示を入にしました" : "画面表示を切りました");
      else show(r.message || "画面表示を切り替えられませんでした", "error");
    },
    onError: (e) => show(e instanceof Error ? e.message : "切り替えに失敗しました", "error"),
  });
  const on = data?.on ?? true;
  const canSwitch = data ? (on ? data.can_turn_off : data.can_turn_on) : false;
  return (
    <section className="mb-4 rounded-2xl border border-zinc-200 bg-white p-4 dark:border-zinc-800 dark:bg-zinc-900 md:p-5" data-display-settings>
      <div className="flex items-start justify-between gap-3">
        <div className="min-w-0">
          <h2 className="text-sm font-semibold">{data?.screen_only ? "画面表示" : "画面表示（RAM の解放）"}</h2>
          <p className="mt-1 text-xs leading-relaxed text-zinc-500">
            {data?.screen_only ? "切ると、この Mac の画面を消します。アプリは止まらず、使うメモリも変わりません。キーボードやマウスに触れると点きます。" : <>
            切ると、この PC に繋いだ画面のデスクトップ（gdm・gnome-shell など）を終えて RAM を戻します。
            AONEXIS・SSH・Tailscale・コンテナ・LLM ランタイムは止まりません。入にすると画面が戻ります（再起動でも戻ります）。
            切ると、画面で開いていたアプリは閉じます。</>}
          </p>
        </div>
        <button type="button" role="switch" aria-checked={on} aria-label="画面表示を入にする"
          disabled={!data || !canSwitch || save.isPending} onClick={() => save.mutate(!on)}
          className="grid min-h-11 min-w-14 shrink-0 place-items-center disabled:opacity-40">
          <span className={"relative h-7 w-12 rounded-full transition-colors " + (on ? "bg-accent-600" : "bg-zinc-300 dark:bg-zinc-700")}>
            <span className={"absolute top-0.5 h-6 w-6 rounded-full bg-white shadow transition-[left] " + (on ? "left-[22px]" : "left-0.5")} />
          </span>
        </button>
      </div>
      {data && !data.screen_only && (
        <dl className="mt-3 grid grid-cols-1 gap-x-4 gap-y-1 text-xs sm:grid-cols-2" data-display-usage>
          <div className="flex justify-between gap-2"><dt className="text-zinc-500">表示まわりが使っている RAM（概算）</dt>
            <dd className="font-mono">{on && data.display_ram.mb != null ? `約 ${data.display_ram.mb} MB` : "なし"}</dd></div>
          <div className="flex justify-between gap-2"><dt className="text-zinc-500">空き RAM</dt>
            <dd className="font-mono">{gb(data.ram.available_mb)} / {gb(data.ram.total_mb)}</dd></div>
          {data.vram.map((v) => (
            <div key={v.card} className="flex justify-between gap-2">
              <dt className="text-zinc-500">VRAM {v.card}{v.boot_display ? "（画面を出す GPU）" : ""}</dt>
              <dd className="font-mono">{gb(v.used_mb)} / {gb(v.total_mb)}</dd>
            </div>
          ))}
        </dl>
      )}
      {data && !data.helper_ready && (
        <p role="alert" data-display-setup
          className="mt-3 rounded-xl border border-amber-300 bg-amber-50 px-3 py-2 text-xs leading-relaxed text-amber-800 dark:border-amber-800 dark:bg-amber-950/40 dark:text-amber-300">
          一度だけの設定が要ります。この PC のターミナルで <code className="break-all font-mono">sudo ./deck.sh service</code> を 1 回実行してください
          （画面の入・切 2 つの命令だけをパスワードなしで許す設定が入ります）。それまでこのスイッチは押せません。
        </p>
      )}
      {data && data.helper_ready && on && data.off_blocked_reason && (
        <p role="alert" data-display-blocked
          className="mt-3 rounded-xl border border-amber-300 bg-amber-50 px-3 py-2 text-xs leading-relaxed text-amber-800 dark:border-amber-800 dark:bg-amber-950/40 dark:text-amber-300">
          {data.off_blocked_reason}
        </p>
      )}
    </section>
  );
}
