/** Settings › AI を動かす場所 ›「モデルの共有」: この機械のモデルのフォルダを、家の LAN と Tailscale の中だけに読み取り専用で公開する（2026-12-19）。
 *  普段は入・切・今の状態と URL・フォルダごとの公開／非公開。公開するフォルダの追加・除外・接続元・ポート番号はエキスパートで開く。
 *  公開は認証なし（接続元で絞る）。新しく置いたフォルダは何もしなくても公開される。 */
import { useEffect, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Skeleton } from "../../components/ui";
import { useExpert } from "../../components/ExpertSwitch";
import { useToasts } from "../../stores";
import {
  type ModelShareState, type ModelShareUpdate, fetchModelShare, modelShareKey, setModelShareFolder, updateModelShare,
} from "../../api/modelShare";
import { ExpertBadge, SettingRow, SettingRows, SettingsCard, SwitchRow, settingsHintClass, settingsInputClass } from "./primitives";

const btn = "min-h-10 whitespace-nowrap rounded-xl px-3.5 text-xs font-medium disabled:opacity-40";

function size(n: number): string {
  if (n >= 1e12) return `${(n / 1e12).toFixed(1)} TB`;
  if (n >= 1e9) return `${(n / 1e9).toFixed(1)} GB`;
  if (n >= 1e6) return `${(n / 1e6).toFixed(0)} MB`;
  return `${Math.max(1, Math.round(n / 1e3))} KB`;
}
const lines = (text: string) => text.split("\n").map((s) => s.trim()).filter(Boolean);

export function ModelShareSettings() {
  const qc = useQueryClient();
  const show = useToasts((s) => s.show);
  const expert = useExpert();
  const { data, isError } = useQuery({ queryKey: modelShareKey, queryFn: fetchModelShare, refetchInterval: 15000 });
  const put = (next: ModelShareState) => qc.setQueryData(modelShareKey, next);
  const fail = (e: unknown) => show(e instanceof Error ? e.message : "操作できませんでした", "error");
  const update = useMutation({ mutationFn: (b: ModelShareUpdate) => updateModelShare(b), onSuccess: put, onError: fail });
  const folder = useMutation({
    mutationFn: (b: { root: string; name: string; public: boolean }) => setModelShareFolder(b), onSuccess: put, onError: fail,
  });
  const [newRoot, setNewRoot] = useState("");
  const [exclude, setExclude] = useState("");
  const [peers, setPeers] = useState("");
  const [port, setPort] = useState("");
  useEffect(() => {
    if (!data) return;
    setExclude(data.settings.exclude.join("\n"));
    setPeers(data.settings.allowed_peers.join("\n"));
    setPort(String(data.settings.port));
  }, [data?.settings.exclude.join("\n"), data?.settings.allowed_peers.join("\n"), data?.settings.port]); // eslint-disable-line react-hooks/exhaustive-deps
  if (isError) return <p className="text-sm text-zinc-500">モデルの共有の設定を読み込めませんでした。</p>;
  if (!data) return <Skeleton className="h-48 rounded-2xl" />;
  const { settings, status } = data;
  const save = (b: ModelShareUpdate, msg: string) => update.mutate(b, { onSuccess: () => show(msg) });
  return (
    <div className="space-y-4" data-testid="model-share">
      <SettingsCard title="モデルの共有"
        description="この機械のモデルのフォルダを、家の LAN と Tailscale の中だけに、読み取り専用で公開します。ゲーム用 PC などがここからモデルを借ります。認証はなく、許した接続元だけが読めます。">
        <SettingRows>
          <SwitchRow label="他の機械へ公開する" checked={status.active} disabled={update.isPending}
            hint={status.unit_installed ? undefined : "起動の設定が未導入です。この機械で ./deck.sh model-share install を実行してください"}
            onChange={(v) => update.mutate({ enabled: v }, { onSuccess: () => show(v ? "公開を始めました" : "公開をやめました") })}
            ariaLabel="モデルの共有" data-testid="model-share-switch" />
          <SettingRow label="今の状態">
            <span className={`rounded-full px-2.5 py-1 text-xs ${status.active ? "bg-emerald-500/15 text-emerald-700 dark:text-emerald-300" : "bg-zinc-100 text-zinc-600 dark:bg-zinc-800 dark:text-zinc-300"}`}
              data-testid="model-share-state">{status.active ? "公開中" : "止まっています"}</span>
          </SettingRow>
          {status.active && (
            <SettingRow label="受け取りの URL" hint="curl -O <URL>/files/<フォルダ>/<ファイル>。一覧は <URL>/models.json">
              <ul className="min-w-0 max-w-full space-y-1" data-testid="model-share-urls">
                {status.urls.length === 0 && <li className={settingsHintClass}>この機械の住所を取れませんでした（ポート {settings.port}）</li>}
                {status.urls.map((u) => <li key={u}><code className="break-all text-xs">{u}</code></li>)}
              </ul>
            </SettingRow>
          )}
        </SettingRows>
      </SettingsCard>

      {data.roots.map((r) => (
        <SettingsCard key={r.path} title={<span className="break-all">{r.name}</span>} description={<span className="break-all">{r.path}</span>} testId={`model-share-root-${r.name}`}>
          {!r.valid && <p className="text-xs text-red-600 dark:text-red-400">この場所は使えません: {r.reason}</p>}
          {r.valid && r.models.length === 0 && <p className={settingsHintClass}>公開できるモデルのフォルダはまだありません。</p>}
          <SettingRows>
            {r.models.map((m) => (
              <SwitchRow key={m.name} label={<span className="break-all">{m.name}</span>} hint={`${size(m.size)}・${m.file_count} ファイル`}
                checked={m.public} disabled={folder.isPending} ariaLabel={`${m.name} を公開`} data-testid={`model-share-folder-${m.name}`}
                onChange={(v) => folder.mutate({ root: r.name, name: m.name, public: v })} />
            ))}
          </SettingRows>
          {expert && (
            <div className="mt-3">
              <button type="button" className={`${btn} border border-zinc-300 dark:border-zinc-700`}
                onClick={() => save({ roots: settings.roots.filter((p) => p !== r.setting) }, "この場所を外しました")}>この場所を外す</button>
            </div>
          )}
        </SettingsCard>
      ))}
      <p className={settingsHintClass}>新しく置いたフォルダは、何もしなくても公開されます（止めたいときは上の切り替えで非公開にします）。ログ・一時ファイル・venv・隠しファイルは常に公開しません。</p>

      {expert && (
        <SettingsCard title="公開の詳細" badge={<ExpertBadge />} testId="model-share-expert">
          <SettingRows>
            <SettingRow label="フォルダを足す" htmlFor="ms-root" hint="存在するモデルの置き場だけ。/・ホーム・秘密や設定の場所・リンクは受けません">
              <div className="flex w-full min-w-0 gap-2 sm:w-80">
                <input id="ms-root" className={settingsInputClass} value={newRoot} onChange={(e) => setNewRoot(e.target.value)} placeholder="/data3tb/LLM" />
                <button type="button" className={`${btn} bg-accent-600 text-white`} disabled={!newRoot.trim() || update.isPending}
                  onClick={() => save({ roots: [...settings.roots, newRoot.trim()] }, "フォルダを足しました")}>足す</button>
              </div>
            </SettingRow>
            <SettingRow label="除外（glob・1 行に 1 つ）" htmlFor="ms-exclude" hint="例: *.bak。ログ・venv・隠しファイルは最初から除かれます">
              <div className="w-full min-w-0 sm:w-80">
                <textarea id="ms-exclude" rows={3} className={settingsInputClass} value={exclude} onChange={(e) => setExclude(e.target.value)} />
                <button type="button" className={`${btn} mt-2 border border-zinc-300 dark:border-zinc-700`} disabled={update.isPending}
                  onClick={() => save({ exclude: lines(exclude) }, "除外を保存しました")}>保存</button>
              </div>
            </SettingRow>
            <SettingRow label="接続元（CIDR・1 行に 1 つ）" htmlFor="ms-peers" hint="外れた機械は、応答せずに切ります。既定はこの機械と Tailscale だけ。家の LAN の機械へ見せるなら 192.168.1.0/24 のように足します">
              <div className="w-full min-w-0 sm:w-80">
                <textarea id="ms-peers" rows={4} className={settingsInputClass} value={peers} onChange={(e) => setPeers(e.target.value)} />
                <button type="button" className={`${btn} mt-2 border border-zinc-300 dark:border-zinc-700`} disabled={update.isPending}
                  onClick={() => save({ allowed_peers: lines(peers) }, "接続元を保存しました")}>保存</button>
              </div>
            </SettingRow>
            <SettingRow label="ポート番号" htmlFor="ms-port" hint="変えると、公開中なら再起動します">
              <div className="flex gap-2">
                <input id="ms-port" inputMode="numeric" className={`${settingsInputClass} w-28`} value={port} onChange={(e) => setPort(e.target.value.replace(/\D/g, ""))} />
                <button type="button" className={`${btn} border border-zinc-300 dark:border-zinc-700`} disabled={update.isPending || !port || Number(port) === settings.port}
                  onClick={() => save({ port: Number(port) }, "ポート番号を変えました")}>変える</button>
              </div>
            </SettingRow>
          </SettingRows>
        </SettingsCard>
      )}
    </div>
  );
}
