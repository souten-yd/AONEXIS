/** Settings › 更新と管理 ›「開ける名前」: 自分のドメイン（https の中継）で開く人が、その名前を足す。番地・Tailscale・家の中の名前には要らない。
 *  知らない名前で開いた人には、理由とこの場所が出る（backend/app/security/hosts.py）。 */
import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { type KnownHosts, addHost, fetchHosts, forgetHost, hostsKey } from "../../api/hosts";
import { useToasts } from "../../stores";
import { SettingRow, SettingRows, SettingsCard, settingsHintClass, settingsInputClass } from "./primitives";

const btn = "min-h-11 whitespace-nowrap rounded-xl bg-zinc-100 px-4 text-sm font-medium text-zinc-700 hover:bg-zinc-200 disabled:opacity-40 dark:bg-zinc-800 dark:text-zinc-200 dark:hover:bg-zinc-700";

export function KnownHostsSettings() {
  const qc = useQueryClient();
  const show = useToasts((s) => s.show);
  const [name, setName] = useState("");
  const { data, isError } = useQuery({ queryKey: hostsKey, queryFn: fetchHosts });
  const done = (next: KnownHosts) => qc.setQueryData(hostsKey, next);
  const fail = (e: unknown) => show(e instanceof Error ? e.message : "変えられませんでした", "error");
  const add = useMutation({ mutationFn: addHost, onSuccess: (next) => { done(next); setName(""); show("この名前で開けるようにしました"); }, onError: fail });
  const drop = useMutation({ mutationFn: forgetHost, onSuccess: done, onError: fail });
  const busy = add.isPending || drop.isPending;
  return (
    <SettingsCard title="開ける名前" testId="known-hosts" id="known-hosts"
      description="自分のドメイン（https の中継）で AONEXIS を開くときに、その名前を足します。IP の番地・Tailscale の名前・家の中の名前（.local など）では、いつでも開けます。">
      {isError && <p className={settingsHintClass}>一覧を読み込めませんでした。</p>}
      {data && <SettingRows>
        {data.public && <SettingRow label={data.public} hint="config.yaml の server.public_url"><span className={settingsHintClass}>いつも開ける</span></SettingRow>}
        {data.names.map((n) => <SettingRow key={n} label={n}>
          <button type="button" className={btn} disabled={busy} onClick={() => drop.mutate(n)} aria-label={`${n} を消す`}>消す</button>
        </SettingRow>)}
        {data.refused.map((n) => <SettingRow key={n} label={n} hint="最近、この名前で開こうとして断られました。自分の名前のときだけ足してください">
          <button type="button" className={btn} disabled={busy} onClick={() => add.mutate(n)} aria-label={`${n} を足す`}>足す</button>
        </SettingRow>)}
      </SettingRows>}
      <form className="mt-3 flex gap-2" onSubmit={(e) => { e.preventDefault(); if (name.trim()) add.mutate(name); }}>
        <input className={`${settingsInputClass} min-w-0 flex-1`} value={name} onChange={(e) => setName(e.target.value)} placeholder="aonexis.example.com"
          aria-label="足す名前" autoCapitalize="none" autoCorrect="off" spellCheck={false} />
        <button type="submit" className={btn} disabled={busy || !name.trim()}>足す</button>
      </form>
    </SettingsCard>
  );
}
