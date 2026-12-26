/** 診断の「スキル」欄: 動いている間の守り（検知・全部止めるスイッチ・再検査）。読むだけ＋既読・再検査（GET /diagnostics/skills）。
 *  未読の検知は常に出す。再検査の記録・スキルごとの状態はエキスパート。 */
import { useEffect, useRef } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../../api/client";
import { useExpert } from "../../components/ExpertSwitch";
import { useToasts } from "../../stores";

interface Signal { key: string; kind: string; skill_id: string; skill_name: string; label: string; level: string; count: number; last_at: number; details: Record<string, number> }
interface SkillState { id: string; name: string; source: string; enabled: boolean; integrity: string; disabled_reason: string; egress: string[] }
interface Summary {
  kill_switch: { on: boolean }; open: Signal[]; acked: number; skills: SkillState[]; rules_version: string;
  rescan: { at?: string; checked?: number; worse?: string[] }; rescan_needed: boolean;
}
const when = (ts: number) => new Date(ts * 1000).toLocaleString("ja-JP", { month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit" });
const TONE: Record<string, string> = { error: "text-red-600 dark:text-red-400", warning: "text-amber-700 dark:text-amber-400", attention: "text-zinc-600 dark:text-zinc-300" };

export function SkillWatch() {
  const expert = useExpert();
  const qc = useQueryClient();
  const show = useToasts((s) => s.show);
  const { data } = useQuery({ queryKey: ["diagnostics-skills"], queryFn: () => api<Summary>("/diagnostics/skills"), staleTime: 15_000 });
  const refresh = () => { void qc.invalidateQueries({ queryKey: ["diagnostics-skills"] }); void qc.invalidateQueries({ queryKey: ["home-summary"] }); };
  const ack = useMutation({ mutationFn: (key: string | null) => api("/skills/watch/ack", { method: "POST", json: { key } }), onSuccess: refresh });
  const rescan = useMutation({
    mutationFn: () => api<{ checked: number; worse: unknown[] }>("/skills/watch/rescan", { method: "POST" }),
    onSuccess: (r) => { show(r.worse.length ? `${r.worse.length} 件の判定が悪くなりました` : `${r.checked} 件を検査し直しました。悪くなったものはありません`); refresh(); },
    onError: (error: Error) => show(error.message, "error"),
  });
  // ホームの「開く」（/diagnostics#skills）から来たら、この欄まで動く。上の欄は後から届いて伸びるので、自分で動かすまで合わせ直す
  const box = useRef<HTMLElement>(null);
  useEffect(() => {
    const el = box.current;
    if (!el?.parentElement || window.location.hash !== "#skills") return;
    const grow = new ResizeObserver(() => el.scrollIntoView({ block: "start" }));
    const hands = ["wheel", "touchstart", "pointerdown", "keydown"] as const;
    const stop = () => { grow.disconnect(); hands.forEach((n) => window.removeEventListener(n, stop)); };
    grow.observe(el.parentElement);
    hands.forEach((n) => window.addEventListener(n, stop, { passive: true }));
    return stop;
  }, []);
  return (
    <section ref={box} id="skills" data-testid="skill-watch" className="min-w-0 scroll-mt-4 overflow-hidden rounded-2xl border border-zinc-200 bg-white p-4 dark:border-zinc-800 dark:bg-zinc-900">
      <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
        <h2 className="text-sm font-semibold">スキル（動いている間の守り）</h2>
        {data && data.open.length > 1 && (
          <button type="button" data-skill-ack-all onClick={() => ack.mutate(null)} disabled={ack.isPending}
            className="min-h-9 rounded-lg bg-zinc-100 px-3 text-xs hover:bg-zinc-200 disabled:opacity-40 dark:bg-zinc-800">
            すべて既読にする（{data.open.length} 件）
          </button>
        )}
        <button type="button" data-skill-rescan onClick={() => rescan.mutate()} disabled={rescan.isPending}
          className="min-h-9 rounded-lg bg-zinc-100 px-3 text-xs hover:bg-zinc-200 disabled:opacity-40 dark:bg-zinc-800">
          {rescan.isPending ? "検査しています…" : "導入済みを検査し直す"}
        </button>
      </div>
      {!data ? <p className="text-xs text-zinc-500">読み込み中</p> : (
        <div className="space-y-3 text-xs">
          {data.kill_switch.on && <p data-testid="skill-kill-on" className="rounded-lg bg-red-50 p-2 text-red-700 dark:bg-red-950/30 dark:text-red-300">外から入れたスキルは全部止めています（設定 → スキルで戻せます）</p>}
          {data.open.length === 0
            ? <p data-testid="skill-watch-clean"><span className="rounded-full bg-emerald-50 px-2 py-0.5 text-emerald-700 dark:bg-emerald-500/10 dark:text-emerald-400">要対応なし</span>{data.acked > 0 && ` 既読 ${data.acked} 件`}</p>
            : (
              <ul className="space-y-1" data-testid="skill-signals">
                {data.open.map((s) => (
                  <li key={s.key} className="rounded-xl border border-zinc-200 p-2 dark:border-zinc-700" data-testid="skill-signal">
                    <p className={`font-medium ${TONE[s.level] ?? ""}`}>{s.skill_name}: {s.label}</p>
                    <p className="break-all text-zinc-500">{Object.entries(s.details).map(([d, n]) => `${d}（${n}）`).join("・")} ・ {s.count} 回 ・ 最後 {when(s.last_at)}</p>
                    <button type="button" data-skill-ack onClick={() => ack.mutate(s.key)} className="mt-1 min-h-9 rounded-lg bg-zinc-100 px-3 hover:bg-zinc-200 dark:bg-zinc-800">既読にする</button>
                  </li>
                ))}
              </ul>
            )}
          {expert && (
            <div data-testid="skill-watch-expert" className="space-y-1 text-[11px] text-zinc-500">
              <p>検査の決まりの版 {data.rules_version}{data.rescan_needed ? "（再検査がまだです）" : ""} ・ 前回の再検査 {data.rescan.at ?? "なし"}（{data.rescan.checked ?? 0} 件）</p>
              <ul>
                {data.skills.map((k) => (
                  <li key={k.id} className="break-all">{k.name}: {k.enabled ? "有効" : "無効"}・中身 {k.integrity}{k.disabled_reason ? `・無効の理由 ${k.disabled_reason}` : ""}{k.egress.length ? `・外へ ${k.egress.join(" ")}` : ""}</li>
                ))}
              </ul>
            </div>
          )}
        </div>
      )}
    </section>
  );
}
