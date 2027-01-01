/** この端末で AONEXIS の通知（Web Push）を受け取る。
 *
 * 2026-11-21 利用者の依頼。通知先が登録されていないと何も届かず、本番には 1 件も無かった。
 * 端末で「受け取る」を押すだけで、Project Run の終わり（起動した人へ）と、通知チャンネル「この
 * AONEXIS の通知」を選んだアラート・自動更新が届く。通知をタップすると、その画面を開く。
 *
 * 「受け取っています」と出すのは、端末の購読・サーバーの名簿・鍵の 3 つが合っているときだけ（pushSync.ts）。機械を入れ替えた後の
 * ずれは、開いたときに黙って直す。直せなければ、理由と「登録し直す」を出す。
 *
 * iPhone・iPad は iOS 16.4 以降で、ホーム画面に追加した AONEXIS の中からだけ受け取れる
 * （Safari のタブからは押せない）。通知への返信はできない。 */
import { useEffect, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../../api/client";
import { useToasts } from "../../stores";
import { type PushHere, disablePush, enablePush, isIos, pushSupported as supported, syncPush } from "./pushSync";

interface Device {
  id: number; label: string; created_at: string | null; last_success_at: string | null;
  last_received_at: string | null; last_receipt_error: string;
}

const standalone = () => window.matchMedia?.("(display-mode: standalone)").matches || (navigator as Navigator & { standalone?: boolean }).standalone === true;

const when = (iso: string | null) => iso ? new Date(iso).toLocaleString("ja-JP", { month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit" }) : null;

export function PushDevices() {
  const qc = useQueryClient();
  const show = useToasts((s) => s.show);
  const [here, setHere] = useState<PushHere | undefined>(undefined);        // この端末の様子（undefined は確認中）
  const [busy, setBusy] = useState(false);
  // 試しに送った後、端末から「受け取った」の返事が来たか（Apple が受け取っても端末に届くとは限らない）
  const [check, setCheck] = useState<{ since: number; state: "waiting" | "received" | "silent" } | null>(null);
  const devices = useQuery({
    queryKey: ["push-devices"], queryFn: () => api<{ items: Device[] }>("/push/subscriptions"),
    refetchInterval: check?.state === "waiting" ? 2000 : false,
  });
  useEffect(() => {
    if (check?.state !== "waiting") return;
    const received = (devices.data?.items ?? []).some((item) => item.last_received_at && Date.parse(item.last_received_at) >= check.since - 2000);
    if (received) { setCheck({ ...check, state: "received" }); return; }
    const timer = window.setTimeout(() => setCheck((current) => current?.state === "waiting" ? { ...current, state: "silent" } : current), 30_000 - (Date.now() - check.since));
    return () => window.clearTimeout(timer);
  }, [check, devices.data]);

  useEffect(() => {
    let alive = true;
    // 端末の購読・サーバーの名簿・鍵を見くらべ、ずれていたら直す。直った登録が一覧に出るよう、読み直す
    void syncPush().then((found) => { if (alive) { setHere(found); void qc.invalidateQueries({ queryKey: ["push-devices"] }); } });
    return () => { alive = false; };
  }, [qc]);

  const recheck = async () => {
    setBusy(true);
    try {
      setHere(await syncPush(true));
      void qc.invalidateQueries({ queryKey: ["push-devices"] });
    } finally {
      setBusy(false);
    }
  };

  const enable = async () => {
    setBusy(true);
    try {
      setHere(await enablePush());
      void qc.invalidateQueries({ queryKey: ["push-devices"] });
      show("この端末で通知を受け取ります", "success");
    } catch (error) {
      show(error instanceof Error ? error.message : "通知を受け取る設定にできませんでした", "error");
    } finally {
      setBusy(false);
    }
  };

  const disable = async () => {
    setBusy(true);
    try {
      await disablePush();
      setHere({ state: "off" });
      void qc.invalidateQueries({ queryKey: ["push-devices"] });
      show("この端末では受け取りません");
    } catch (error) {
      show(error instanceof Error ? error.message : "止められませんでした", "error");
    } finally {
      setBusy(false);
    }
  };

  const test = useMutation({
    mutationFn: () => api<{ sent: number; removed: number; failed: number }>("/push/test", { method: "POST" }),
    onSuccess: (r) => {
      if (r.sent) { show(`${r.sent} 台へ送りました`, "success"); setCheck({ since: Date.now(), state: "waiting" }); }
      else show(r.removed ? "端末の登録が切れていました。もう一度「受け取る」を押してください" : "送れませんでした", "error");
      void qc.invalidateQueries({ queryKey: ["push-devices"] });
    },
    onError: () => show("送れませんでした", "error"),
  });
  const remove = useMutation({
    mutationFn: (id: number) => api(`/push/subscriptions/${id}`, { method: "DELETE" }),
    onSuccess: () => void qc.invalidateQueries({ queryKey: ["push-devices"] }),
  });

  const items = devices.data?.items ?? [];
  return (
    <section data-push-devices className="rounded-2xl border border-zinc-200 bg-white p-4 dark:border-zinc-800 dark:bg-zinc-900 md:p-5">
      <h2 className="text-sm font-semibold text-zinc-500">この端末への通知</h2>
      <p className="mt-1 text-xs text-zinc-500">
        AI アシスタントの完了・質問待ち、Project の実行の終わりなどが届きます（種類は下で選べます）。通知を押すと、その画面を開きます。
      </p>
      {isIos() && !standalone() ? (
        <p className="mt-3 rounded-xl bg-amber-50 px-3 py-2 text-xs text-amber-800 dark:bg-amber-500/10 dark:text-amber-300">
          iPhone・iPad では、共有ボタンの「ホーム画面に追加」で置いた AONEXIS から開くと受け取れます（iOS 16.4 以降）。
        </p>
      ) : !supported() ? (
        <p className="mt-3 text-xs text-zinc-500">このブラウザは通知に対応していません。</p>
      ) : (
        <div className="mt-3 flex flex-wrap items-center gap-2">
          {here?.state === "stale" ? (
            <>
              <p role="alert" data-push-state="stale" className="w-full text-xs text-amber-700 dark:text-amber-300">{here.reason}</p>
              <button type="button" onClick={() => void enable()} disabled={busy}
                className="min-h-10 rounded-xl bg-accent-600 px-4 text-sm font-medium text-white hover:bg-accent-700 disabled:opacity-40">登録し直す</button>
              <button type="button" onClick={() => void disable()} disabled={busy} className="min-h-9 rounded-lg px-3 text-xs text-zinc-500">止める</button>
            </>
          ) : here?.state === "unknown" ? (
            <>
              <p role="status" data-push-state="unknown" className="w-full text-xs text-zinc-500">この端末の登録を、いまは確かめられませんでした。</p>
              <button type="button" onClick={() => void recheck()} disabled={busy} className="min-h-9 rounded-lg border border-zinc-300 px-3 text-xs dark:border-zinc-700">確かめ直す</button>
              <button type="button" onClick={() => void disable()} disabled={busy} className="min-h-9 rounded-lg px-3 text-xs text-zinc-500">止める</button>
            </>
          ) : here?.state === "on" ? (
            <>
              <span className="text-xs font-medium text-emerald-600 dark:text-emerald-400" data-push-state="on">この端末で受け取っています</span>
              <button type="button" onClick={() => test.mutate()} disabled={test.isPending} className="min-h-9 rounded-lg border border-zinc-300 px-3 text-xs dark:border-zinc-700">試しに送る</button>
              <button type="button" onClick={() => void disable()} disabled={busy} className="min-h-9 rounded-lg px-3 text-xs text-zinc-500">止める</button>
            </>
          ) : (
            <button type="button" onClick={() => void enable()} disabled={busy || here === undefined} data-push-state="off"
              className="min-h-10 rounded-xl bg-accent-600 px-4 text-sm font-medium text-white hover:bg-accent-700 disabled:opacity-40">
              この端末で受け取る
            </button>
          )}
        </div>
      )}
      {check && (
        <p data-push-check={check.state} className={`mt-2 text-xs ${check.state === "silent" ? "text-amber-700 dark:text-amber-300" : "text-zinc-500"}`}>
          {check.state === "waiting" ? "端末からの返事を待っています…"
            : check.state === "received" ? "端末が受け取りました。通知が見えなければ、集中モードと 設定 → 通知 → AONEXIS を確かめてください。"
              : "通知サービスは受け取りましたが、端末から返事がありません。端末がネットに繋がっているか、AONEXIS をいったん閉じて開き直してから（古い仕組みが残っていることがあります）もう一度試してください。"}
        </p>
      )}
      {items.length > 0 && (
        <ul className="mt-3 divide-y divide-zinc-100 text-xs dark:divide-zinc-800" data-push-device-list>
          {items.map((item) => (
            <li key={item.id} className="flex items-center gap-2 py-1.5">
              <span className="min-w-0 flex-1 truncate">{item.label || "端末"}</span>
              <span className="num shrink-0 text-right text-zinc-500">
                {item.last_received_at ? `端末が受け取った ${when(item.last_received_at)}`
                  : item.last_success_at ? `送った ${when(item.last_success_at)}（返事なし）` : `登録 ${when(item.created_at) ?? ""}`}
                {item.last_receipt_error && <span className="block text-red-600 dark:text-red-400">表示に失敗: {item.last_receipt_error}</span>}
              </span>
              <button type="button" onClick={() => remove.mutate(item.id)} className="min-h-8 shrink-0 rounded px-2 text-zinc-500 hover:text-red-600" aria-label={`${item.label || "端末"}を外す`}>外す</button>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
