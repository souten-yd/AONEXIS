import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../../api/client";
import { ConfirmDialog, Skeleton } from "../../components/ui";
import { ExpertHint, useExpert } from "../../components/ExpertSwitch";
import { useToasts } from "../../stores";
import { AddSkill } from "./AddSkill";
import { SkillScanReport, VerdictBadge } from "./SkillScanReport";
import { SkillGrants, grantsSummary, type Grants } from "./SkillGrants";
import { AssetInfo, CaptureNote, SkillAssets } from "./SkillAssets";

/** OpenCode に読ませる手順書。「何を作るか」ではなく「作る前に何を決めるか」を持たせる。 */
interface Skill {
  id: string;
  name: string;
  summary: string;
  source: string;
  requires: string;
  license: string;
  repository: string;
  available_version: string;
  installed_version: string;
  installed: boolean;
  enabled: boolean;
  update_available: boolean;
  execution?: { state: string; message: string };
  effective?: boolean;
  scan?: { verdict?: string };
  custom?: boolean;
  origin_path?: string;
  installed_ref?: string;
  candidate?: { ref: string; version: string } | null;
  previous?: { version: string; ref: string } | null;
  grants?: Grants;
  egress_candidates?: string[];
  assets?: AssetInfo[];
}
interface UpdateResult { id: string; state: string; message: string }

type Action = "install" | "update" | "enable" | "disable" | "remove";

const btn =
  "rounded-lg px-3 py-1.5 text-xs font-medium transition disabled:cursor-not-allowed";

export function RecommendedSkills() {
  const qc = useQueryClient();
  const show = useToasts((s) => s.show);
  const [removing, setRemoving] = useState<Skill | null>(null);
  const [report, setReport] = useState<{ id: string; auto: boolean } | null>(null);
  const [adding, setAdding] = useState(false);
  const [grantsOpen, setGrantsOpen] = useState<string | null>(null);
  const [killing, setKilling] = useState(false);
  const expert = useExpert();
  const kill = useQuery({ queryKey: ["skills-watch"], queryFn: () => api<{ kill_switch: { on: boolean } }>("/skills/watch") });
  const killSwitch = useMutation({
    mutationFn: (on: boolean) => api("/skills/kill-switch", { method: "POST", json: { on, confirm: on } }),
    onSuccess: (_r, on) => {
      void qc.invalidateQueries({ queryKey: ["skills-watch"] });
      show(on ? "外から入れたスキルを全部止めました（次の実行から渡しません）" : "外から入れたスキルを使えるように戻しました");
    },
    onError: (error: Error) => show(error.message, "error"),
  });
  const killed = !!kill.data?.kill_switch.on;

  const { data, isLoading } = useQuery({
    queryKey: ["skills"],
    queryFn: () => api<{ items: Skill[] }>("/skills"),
  });

  const act = useMutation({
    mutationFn: ({ id, action }: { id: string; action: Action }) =>
      api<Skill>(`/skills/${id}`, { method: "POST", json: { action } }),
    onSuccess: (result, { action }) => {
      void qc.invalidateQueries({ queryKey: ["skills"] });
      const label: Record<Action, string> = {
        install: "導入しました",
        update: "更新しました",
        enable: "有効にしました",
        disable: "無効にしました",
        remove: "削除しました",
      };
      show(`${result.name}を${label[action]}`);
    },
    onError: (error: Error) => show(error.message, "error"),
  });

  const checkUpdates = useMutation({
    mutationFn: () => api<{ items: UpdateResult[] }>("/skills/check-updates", { method: "POST" }),
    onSuccess: ({ items }) => {
      void qc.invalidateQueries({ queryKey: ["skills"] });
      const found = items.filter((i) => i.state === "update").length;
      const failed = items.filter((i) => i.state === "error");
      show(items.length === 0 ? "確かめる対象（導入済みの外のスキル）がありません"
        : found ? `新しい版が ${found} 件あります`
        : failed.length ? `確かめられませんでした: ${failed[0].message}` : "すべて最新です", failed.length > 0 && !found ? "error" : undefined);
    },
    onError: (error: Error) => show(error.message, "error"),
  });
  const rollback = useMutation({
    mutationFn: (id: string) => api<Skill>(`/skills/${id}/rollback`, { method: "POST" }),
    onSuccess: (result) => { void qc.invalidateQueries({ queryKey: ["skills"] }); show(`${result.name}を前の版へ戻しました`); },
    onError: (error: Error) => show(error.message, "error"),
  });

  const busy = act.isPending || rollback.isPending;
  const skills = data?.items ?? [];

  return (
    <section className="rounded-2xl border border-zinc-200 bg-white p-4 dark:border-zinc-800 dark:bg-zinc-900 md:p-5">
      <div className="mb-1 flex flex-wrap items-center justify-between gap-2">
        <h2 className="text-sm font-semibold text-zinc-500">スキル</h2>
        <div className="flex flex-wrap gap-1.5">
          <button data-skill-add-open onClick={() => setAdding((v) => !v)} aria-expanded={adding}
            className={`${btn} min-h-9 bg-accent-600 text-white hover:bg-accent-700`}>
            追加
          </button>
          <button data-skill-check-updates onClick={() => checkUpdates.mutate()} disabled={checkUpdates.isPending}
            className={`${btn} min-h-9 bg-zinc-100 text-zinc-700 hover:bg-zinc-200 disabled:opacity-40 dark:bg-zinc-800 dark:text-zinc-200`}>
            {checkUpdates.isPending ? "確かめています…" : "更新を確かめる"}
          </button>
        </div>
      </div>
      <p className="mb-3 text-xs text-zinc-400">
        OpenCode に読ませる制作手順。有効にしたものだけが、AONEXIS から開いた
        セッションで使われます。反映には OpenCode の起動し直しが要ります。
        外から足したものは、検査して許可するまで使われません。
        箱の Claude・Codex・OpenCode へは、許可した範囲の担い手にだけ渡ります。
      </p>
      <div data-skill-kill className={`mb-3 flex flex-wrap items-center justify-between gap-2 rounded-xl border p-2 text-xs ${killed ? "border-red-300 bg-red-50 dark:border-red-900 dark:bg-red-950/30" : "border-zinc-200 dark:border-zinc-800"}`}>
        <p className="min-w-[12rem] flex-1">
          {killed ? "外から入れたスキルは全部止めています（同梱のスキルは使えます）。" : "おかしな動きがあるときは、外から入れたスキルを全部止められます（同梱のスキルは残ります）。"}
        </p>
        {killed
          ? <button data-skill-kill-off onClick={() => killSwitch.mutate(false)} disabled={killSwitch.isPending}
              className={`${btn} min-h-9 bg-zinc-100 text-zinc-700 hover:bg-zinc-200 dark:bg-zinc-800 dark:text-zinc-200`}>止めるのをやめる</button>
          : <button data-skill-kill-on onClick={() => setKilling(true)}
              className={`${btn} min-h-9 bg-red-600 text-white hover:bg-red-700`}>外のスキルを全部止める</button>}
      </div>
      {killing && (
        <ConfirmDialog
          title="外から入れたスキルを全部止めますか？"
          message="次の実行から、同梱以外のスキルを全ての担い手へ渡しません。動いている実行は止まりません（OpenCode の中断などで止めてください）。いつでも戻せます。"
          confirmLabel="全部止める"
          onConfirm={() => { setKilling(false); killSwitch.mutate(true); }}
          onClose={() => setKilling(false)}
        />
      )}
      {adding && <AddSkill onClose={() => setAdding(false)} onAdded={(id) => { setAdding(false); setReport({ id, auto: true }); }} />}

      {isLoading && <Skeleton className="h-24 w-full" />}

      <div className="space-y-2">
        {skills.map((skill) => (
          <div
            key={skill.id}
            data-skill-id={skill.id}
            className="rounded-xl border border-zinc-200 p-3 dark:border-zinc-800"
          >
            <div className="flex flex-wrap items-start justify-between gap-2">
              <div className="min-w-[12rem] flex-1">
                <div className="flex flex-wrap items-center gap-2">
                  <span className="text-sm font-medium">{skill.name}</span>
                  {skill.installed && !skill.enabled && (
                    <span className="rounded-full bg-zinc-100 px-2 py-0.5 text-[10px] text-zinc-500 dark:bg-zinc-800">
                      無効
                    </span>
                  )}
                  {skill.installed && skill.enabled && (
                    <span className="rounded-full bg-emerald-100 px-2 py-0.5 text-[10px] text-emerald-700 dark:bg-emerald-950/50 dark:text-emerald-300">
                      有効
                    </span>
                  )}
                  {skill.custom && (
                    <span className="rounded-full bg-violet-100 px-2 py-0.5 text-[10px] text-violet-700 dark:bg-violet-950/50 dark:text-violet-300">
                      追加
                    </span>
                  )}
                  {skill.update_available && (
                    <span className="rounded-full bg-amber-100 px-2 py-0.5 text-[10px] text-amber-700 dark:bg-amber-950/50 dark:text-amber-300">
                      更新あり
                    </span>
                  )}
                  {skill.installed && skill.scan?.verdict && <VerdictBadge verdict={skill.scan.verdict} />}
                  {skill.source === "git" && (
                    <span className="rounded-full bg-sky-100 px-2 py-0.5 text-[10px] text-sky-700 dark:bg-sky-950/50 dark:text-sky-300">
                      外部
                    </span>
                  )}
                </div>
                <p className="mt-1 text-xs text-zinc-500">{skill.summary}</p>
                {skill.requires && (
                  <p className="mt-1 text-[11px] text-amber-700 dark:text-amber-400">
                    使うには別途必要: {skill.requires}
                  </p>
                )}
                {skill.execution && skill.requires && (
                  <p className={`mt-1 text-[11px] ${skill.execution.state === "ready"
                    ? "text-emerald-700 dark:text-emerald-400" : "text-amber-700 dark:text-amber-400"}`}
                    role="status">
                    実行先: {skill.execution.message}
                    {skill.installed && skill.enabled && !skill.effective && " 現在はOpenCodeへ読み込ませません。"}
                  </p>
                )}
                {skill.installed && (
                  <p data-skill-grants-summary className="mt-1 text-[11px] text-zinc-500">渡す先: {grantsSummary(skill.grants)}</p>
                )}
                <p className="mt-1 text-[10px] text-zinc-400">
                  {skill.installed
                    ? `導入済み ${skill.installed_version}`
                    : `未導入 ${skill.available_version}`}
                  {skill.candidate && ` → 新しい版 ${skill.candidate.version}`}
                  {skill.license && ` · ${skill.license}`}
                  {skill.repository && ` · ${skill.repository.replace("https://github.com/", "")}`}
                  {skill.origin_path && ` · ${skill.origin_path}`}
                  {expert && skill.installed_ref && ` · commit ${skill.installed_ref.slice(0, 12)}`}
                </p>
              </div>

              <div className="flex min-w-0 flex-wrap gap-1.5">
                {!skill.installed && skill.source !== "bundled" && (
                  <button
                    data-skill-inspect
                    onClick={() => setReport({ id: skill.id, auto: true })}
                    disabled={busy}
                    className={`${btn} bg-accent-600 text-white hover:bg-accent-700 disabled:opacity-40`}
                  >
                    検査して導入
                  </button>
                )}
                {!skill.installed && skill.source === "bundled" && (
                  <button
                    onClick={() => act.mutate({ id: skill.id, action: "install" })}
                    disabled={busy}
                    className={`${btn} bg-accent-600 text-white hover:bg-accent-700 disabled:opacity-40`}
                  >
                    導入
                  </button>
                )}
                {skill.candidate && (
                  <button
                    data-skill-update-inspect
                    onClick={() => setReport({ id: skill.id, auto: true })}
                    disabled={busy}
                    className={`${btn} bg-accent-600 text-white hover:bg-accent-700 disabled:opacity-40`}
                  >
                    更新を検査
                  </button>
                )}
                {skill.update_available && !skill.candidate && !skill.custom && (
                  <button
                    onClick={() => act.mutate({ id: skill.id, action: "update" })}
                    disabled={busy}
                    className={`${btn} bg-accent-600 text-white hover:bg-accent-700 disabled:opacity-40`}
                  >
                    更新
                  </button>
                )}
                {skill.installed && skill.enabled && (
                  <button
                    onClick={() => act.mutate({ id: skill.id, action: "disable" })}
                    disabled={busy}
                    className={`${btn} bg-zinc-100 text-zinc-700 hover:bg-zinc-200 disabled:opacity-40 dark:bg-zinc-800 dark:text-zinc-200`}
                  >
                    無効化
                  </button>
                )}
                {skill.installed && !skill.enabled && (
                  <button
                    onClick={() => act.mutate({ id: skill.id, action: "enable" })}
                    disabled={busy}
                    className={`${btn} bg-accent-600 text-white hover:bg-accent-700 disabled:opacity-40`}
                  >
                    有効化
                  </button>
                )}
                {skill.installed && (
                  <button
                    data-skill-grants-open
                    onClick={() => setGrantsOpen(grantsOpen === skill.id ? null : skill.id)}
                    aria-expanded={grantsOpen === skill.id}
                    className={`${btn} bg-zinc-100 text-zinc-700 hover:bg-zinc-200 dark:bg-zinc-800 dark:text-zinc-200`}
                  >
                    渡す範囲
                  </button>
                )}
                <button
                  data-skill-report-open
                  onClick={() => setReport(report?.id === skill.id ? null : { id: skill.id, auto: false })}
                  className={`${btn} bg-zinc-100 text-zinc-700 hover:bg-zinc-200 dark:bg-zinc-800 dark:text-zinc-200`}
                >
                  検査結果
                </button>
                {expert && skill.previous && (
                  <button
                    data-skill-rollback
                    onClick={() => rollback.mutate(skill.id)}
                    disabled={busy}
                    className={`${btn} bg-zinc-100 text-zinc-700 hover:bg-zinc-200 disabled:opacity-40 dark:bg-zinc-800 dark:text-zinc-200`}
                  >
                    前の版へ戻す（{skill.previous.version}）
                  </button>
                )}
                {(skill.installed || skill.custom) && (
                  <button
                    onClick={() => setRemoving(skill)}
                    disabled={busy}
                    className={`${btn} text-red-600 hover:bg-red-50 disabled:opacity-40 dark:hover:bg-red-950/40`}
                  >
                    削除
                  </button>
                )}
              </div>
            </div>
            {grantsOpen === skill.id && skill.installed && (
              <SkillGrants id={skill.id} grants={skill.grants} failed={skill.scan?.verdict === "不合格"} candidates={skill.egress_candidates} />
            )}
            {skill.installed && skill.assets?.map((a) => <SkillAssets key={a.name} skillId={skill.id} asset={a} />)}
            {skill.installed && skill.id === "papercraft" && <CaptureNote skillId={skill.id} />}
            {report?.id === skill.id && (
              <SkillScanReport skill={skill} autoStart={report.auto} onClose={() => setReport(null)} />
            )}
          </div>
        ))}
      </div>

      <ExpertHint className="mt-3" items={["前の版へ戻す", "ライブラリの足し引き", "commit の表示"]} />

      {removing && (
        <ConfirmDialog
          title="スキルを削除しますか？"
          message="Control Deckが導入した手順書だけを削除します。使わなくなっただけなら、無効化すればファイルは残ります。"
          confirmLabel="削除する"
          onConfirm={() => {
            const target = removing;
            setRemoving(null);
            act.mutate({ id: target.id, action: "remove" });
          }}
          onClose={() => setRemoving(null)}
        />
      )}
    </section>
  );
}
