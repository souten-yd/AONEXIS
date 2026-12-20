/** Settings › 計算の場所 ›「用途ごとの割り当て」（2026-12-21）。
 *  モデルは推論 PC でも別の機械（ゲーム PC など）でも使える。そのうえで、作業（用途）ごとに「どの機械で動かすか」を選ぶ。
 *  自動＝今の動き（この PC を優先し、だめならノード）／この PC／機械を優先（だめならこの PC）／機械だけ（使えなければ待つ・断る）。
 *  ふだんは主な用途だけ。ワークフロー・そのほか・Add-on ごとの指定はエキスパート。守る資料・鍵の会話は手元の機械だけ（外部の機械では断る）。 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../../api/client";
import { Skeleton } from "../../components/ui";
import { useExpert } from "../../components/ExpertSwitch";
import { useToasts } from "../../stores";
import { ExpertBadge, SettingRow, SettingRows, SettingsCard, settingsHintClass, settingsSelectClass } from "./primitives";

type Mode = "auto" | "local" | "prefer" | "only";
interface Placement { mode: Mode; node: string; model: string }
interface UsageRow { id: string; label: string; description: string; expert: boolean; group: string; placement: Placement }
interface NodeChoice { id: string; name: string; kind: string; hand: boolean; status: string; models: string[] }
interface Listing { usages: UsageRow[]; nodes: NodeChoice[] }

const label = (n: NodeChoice) => `${n.name}${n.kind === "mac" ? "（Mac）" : ""}`;
const KEY = ["models", "usage-placement"];

export function UsagePlacementSettings() {
  const qc = useQueryClient();
  const show = useToasts((s) => s.show);
  const expert = useExpert();
  const { data, isError } = useQuery({ queryKey: KEY, queryFn: () => api<Listing>("/models/usage-placement") });
  const save = useMutation({
    mutationFn: ({ id, p }: { id: string; p: Placement }) => api(`/models/usage-placement/${encodeURIComponent(id)}`, { method: "PUT", json: p }),
    onSuccess: () => { qc.invalidateQueries({ queryKey: KEY }); show("割り当てを保存しました"); },
    onError: (e) => show(e instanceof Error ? e.message : "保存できませんでした", "error"),
  });
  if (isError) return <p className="text-sm text-zinc-500">用途ごとの割り当てを読み込めませんでした。</p>;
  if (!data) return <Skeleton className="h-48 rounded-2xl" />;
  const rows = data.usages.filter((u) => expert || !u.expert || u.placement.mode !== "auto");
  const nodeOf = (id: string) => data.nodes.find((n) => n.id === id);
  const change = (u: UsageRow, value: string) => {
    const [mode, node = ""] = value.split(":") as [Mode, string?];
    const first = nodeOf(node)?.models[0] ?? "";
    save.mutate({ id: u.id, p: { mode, node, model: mode === "prefer" || mode === "only" ? first : "" } });
  };
  return (
    <SettingsCard title="用途ごとの割り当て" testId="usage-placement"
      description="モデルは、この PC でも別の機械（ゲーム PC など）でも使えます。作業の種類ごとに、どの機械で動かすかを選びます。「自動」は今までどおり（この PC を優先し、だめなら別の機械）です。">
      {data.nodes.length === 0 && <p className={`mb-3 ${settingsHintClass}`}>別の機械がまだ登録されていません。登録すると、ここで選べます（設定 › 計算の場所 › 別の機械）。</p>}
      <SettingRows>
        {rows.map((u) => {
          const p = u.placement;
          const value = p.mode === "prefer" || p.mode === "only" ? `${p.mode}:${p.node}` : p.mode;
          const node = nodeOf(p.node);
          const pickable = value.includes(":") && !!node && !node.models.includes(p.model) && p.model !== "";
          return (
            <SettingRow key={u.id} label={<>{u.label}{u.expert && <> <ExpertBadge /></>}</>} hint={u.description} htmlFor={`up-${u.id}`}>
              <select id={`up-${u.id}`} aria-label={`${u.label}の場所`} className={settingsSelectClass} value={value} disabled={save.isPending}
                onChange={(e) => change(u, e.target.value)}>
                <option value="auto">自動（この PC を優先）</option>
                <option value="local">この PC だけ</option>
                {data.nodes.map((n) => <option key={`p${n.id}`} value={`prefer:${n.id}`}>{label(n)} を優先（だめならこの PC）</option>)}
                {data.nodes.map((n) => <option key={`o${n.id}`} value={`only:${n.id}`}>{label(n)} だけ</option>)}
              </select>
              {node && (
                <select aria-label={`${u.label}のモデル`} className={settingsSelectClass} value={pickable ? "" : p.model} disabled={save.isPending}
                  onChange={(e) => save.mutate({ id: u.id, p: { ...p, model: e.target.value } })}>
                  <option value="">依頼のモデルのまま</option>
                  {node.models.map((m) => <option key={m} value={m}>{m}</option>)}
                </select>
              )}
              {node && !node.hand && <span className={settingsHintClass}>外部の機械（守る資料・鍵の会話では使いません）</span>}
            </SettingRow>
          );
        })}
      </SettingRows>
      <p className={`mt-3 ${settingsHintClass}`}>
        「だけ」にした機械が使えないとき（ゲーム中・眠っている・モデルが無い）は、この PC へ落とさず、理由つきで「あとで再試行」を返します。「優先」は使えなければこの PC へ回ります。
        モデル単位で全部を別の機械へ回したいときは Models のモデルの個別設定「この PC では動かさない」です。
      </p>
    </SettingsCard>
  );
}
