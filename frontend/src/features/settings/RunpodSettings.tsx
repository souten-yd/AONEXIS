/** RunPod（外部の GPU）の設定: API キー・1 日の上限・使わない Pod の自動停止・冷えた起動の待ち。
 *  鍵は暗号化して保存し、画面には出さない（「設定済み」だけ）。Settings →「外部の GPU（RunPod）」と Nexarch のシートの両方で使う（鍵は「API キー」の一覧にも出る。置き場は同じ）。 */
import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useToasts } from "../../stores";
import { useExpert } from "../../components/ExpertSwitch";
import { fetchRunpod, runpodKey, runpodOverviewKey, saveRunpodSettings, syncRunpod, verifyRunpod } from "../../api/runpod";
import { nodesKey } from "../../api/inferenceNodes";
import { SettingRow, SettingRows, SettingsCard, settingsHintClass, settingsInputClass } from "./primitives";

const btn = "min-h-10 whitespace-nowrap rounded-xl px-3.5 text-xs font-medium disabled:opacity-40";

export function RunpodSettingsCard({ bare = false }: { bare?: boolean }) {
  const qc = useQueryClient();
  const show = useToasts((s) => s.show);
  const expert = useExpert();
  const { data } = useQuery({ queryKey: runpodKey, queryFn: fetchRunpod });
  const [key, setKey] = useState("");
  const [limit, setLimit] = useState<string | null>(null);
  const [idle, setIdle] = useState<string | null>(null);
  const [wait, setWait] = useState<string | null>(null);
  const [maxPods, setMaxPods] = useState<string | null>(null);
  const [delH, setDelH] = useState<string | null>(null);
  const refresh = () => {
    qc.invalidateQueries({ queryKey: runpodKey });
    qc.invalidateQueries({ queryKey: runpodOverviewKey });
    qc.invalidateQueries({ queryKey: nodesKey });
  };
  const fail = (e: unknown) => show(e instanceof Error ? e.message : "操作できませんでした", "error");
  const save = useMutation({
    mutationFn: () => saveRunpodSettings({
      ...(key ? { api_key: key } : {}),
      ...(limit !== null ? { daily_limit_usd: limit.trim() === "" ? null : Number(limit) } : {}),
      ...(idle !== null ? { idle_stop_min: Number(idle) } : {}),
      ...(wait !== null ? { cold_start_wait_s: Number(wait) } : {}),
      ...(maxPods !== null ? { max_pods: Number(maxPods) } : {}),
      ...(delH !== null ? { delete_stopped_after_h: Number(delH) } : {}),
    }),
    onSuccess: async (saved) => {
      setKey(""); setLimit(null); setIdle(null); setWait(null); setMaxPods(null); setDelH(null);
      show("RunPod の設定を保存しました");
      if (saved.key_set) { try { await syncRunpod(); } catch { /* 鍵が違うときは「接続を確かめる」で理由が出る */ } }
      refresh();
    },
    onError: fail,
  });
  const verify = useMutation({
    mutationFn: verifyRunpod,
    onSuccess: async (r) => {
      show(`接続できました（残高 ${r.balance_usd ?? "-"} ドル）`);
      try { await syncRunpod(); } catch { /* 同期は次の見張りでも行う */ }
      refresh();
    },
    onError: fail,
  });
  const clear = useMutation({ mutationFn: () => saveRunpodSettings({ clear_key: true }), onSuccess: () => { show("API キーを消しました"); refresh(); }, onError: fail });
  if (!data) return null;
  const body = (
    <>
      <SettingRows>
        <SettingRow label="API キー" htmlFor="runpod-key" hint={data.key_set ? "設定済み（値は表示しません）。変えるときだけ入力します" : "RunPod の Settings → API Keys で作ります（Restricted なら Pods・Serverless Endpoints・Templates・Network Volumes・Billing に加えて Catalog（Read）も要ります。足りないと GPU の一覧が 403 になります）。入れるのはこの 1 回だけです。この PC に暗号化して保存します"}>
          <input id="runpod-key" type="password" autoComplete="off" className={settingsInputClass} value={key} onChange={(e) => setKey(e.target.value)} placeholder={data.key_set ? "設定済み" : "rpa_…"} />
        </SettingRow>
        <SettingRow label="1 日の上限（ドル）" htmlFor="runpod-limit" hint="未設定の間は RunPod を使えません（起動も推論も）。上限に達すると新しい要求を断り、AONEXIS が起動した Pod を止めます">
          <input id="runpod-limit" inputMode="decimal" className={settingsInputClass} value={limit ?? (data.daily_limit_usd ?? "")} onChange={(e) => setLimit(e.target.value)} placeholder="例 5" />
        </SettingRow>
        <SettingRow label="使わない Pod の自動停止（分）" htmlFor="runpod-idle" hint="AONEXIS が起動した Pod だけ。起動または最後の操作からこの時間で止めます">
          <input id="runpod-idle" inputMode="numeric" className={settingsInputClass} value={idle ?? data.idle_stop_min} onChange={(e) => setIdle(e.target.value)} />
        </SettingRow>
        {expert && (
          <SettingRow label="同時に動かす Pod の数" htmlFor="runpod-maxpods" hint="AONEXIS の Pod の上限（既定 1。作成・起動はこの数を超えると断られます）">
            <input id="runpod-maxpods" inputMode="numeric" className={settingsInputClass} value={maxPods ?? (data.max_pods ?? 1)} onChange={(e) => setMaxPods(e.target.value)} />
          </SettingRow>
        )}
        {expert && (
          <SettingRow label="止まったままの Pod を削除（時間）" htmlFor="runpod-delh" hint="AONEXIS の Pod だけ。止まって（ディスクの課金が続く）この時間たったら削除します。0 で削除しない（既定 24）">
            <input id="runpod-delh" inputMode="numeric" className={settingsInputClass} value={delH ?? (data.delete_stopped_after_h ?? 24)} onChange={(e) => setDelH(e.target.value)} />
          </SettingRow>
        )}
        {expert && (
          <SettingRow label="冷えた起動の待ち（秒）" htmlFor="runpod-wait" hint="worker が起きるまで要求を待たせる上限（既定 300）">
            <input id="runpod-wait" inputMode="numeric" className={settingsInputClass} value={wait ?? data.cold_start_wait_s} onChange={(e) => setWait(e.target.value)} />
          </SettingRow>
        )}
      </SettingRows>
      {data.blocked && data.block_reason && <p className="mt-2 text-xs text-amber-700 dark:text-amber-300" data-runpod-block>{data.block_reason}</p>}
      <div className="mt-3 flex flex-wrap gap-2">
        <button type="button" className={`${btn} bg-accent-600 text-white`} disabled={save.isPending || (!key && limit === null && idle === null && wait === null && maxPods === null && delH === null)} onClick={() => save.mutate()}>保存</button>
        <button type="button" className={`${btn} bg-zinc-100 dark:bg-zinc-800`} disabled={!data.key_set || verify.isPending} onClick={() => verify.mutate()}>接続を確かめる</button>
        {data.key_set && <button type="button" className={`${btn} bg-zinc-100 text-red-600 dark:bg-zinc-800`} onClick={() => clear.mutate()}>キーを消す</button>}
      </div>
      <p className={`mt-2 ${settingsHintClass}`}>RunPod には公開の重みのモデルだけを置きます。守る資料・秘密の仕事・閉じたチームは、RunPod へは送られません。</p>
    </>
  );
  if (bare) return <div data-testid="runpod-settings">{body}</div>;
  return (
    <SettingsCard title="RunPod（外部の GPU）" testId="runpod-settings"
      description="RunPod の Serverless endpoint を、手元のモデルと同じ並びで使えます（「RunPod」の印だけ違います）。起動・停止と今日の使用額は Nexarch の RunPod のタイルで。API キーは「API キー」の一覧からも入れられます（同じ鍵）。">
      {body}
    </SettingsCard>
  );
}
