/** 置き場所（コレクション）のシート: 作成、文書の一覧、取り込み（テキスト・URL・ファイル）、検索テスト・グラフ・設定（エキスパート）。
 *  pages/Knowledge.tsx から分けた（2026-12-26。中身は元のまま）。 */
import { useEffect, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../../api/client";
import { robotsDenied } from "../../api/webCollector";
import { RobotsDeniedNote } from "./web/RobotsDeniedNote";
import { useAuth, useToasts } from "../../stores";
import { BottomSheet, SegmentedTabs, Skeleton } from "../../components/ui";
import { FilePicker } from "../../components/FilePicker";
import { IconFolder, IconSearch, IconTrash } from "../../components/icons";
import { knowledgeApi, type QualityTier } from "../../api/knowledge";
import { ExpertHint, useExpert } from "../../components/ExpertSwitch";
import { JobProgress } from "./JobProgress";
import { UploadQueue } from "./UploadQueue";
import { QualityTierPicker, useQualityTiers } from "./QualityTierPicker";
import { ExclusiveOption } from "./ExclusiveOption";
import type { Defaults, RagConfig } from "./collections";

/** チャンク戦略・検索方式などの共通フォーム */
function ConfigForm({ cfg, defaults, onChange }: { cfg: RagConfig; defaults: Defaults; onChange: (patch: Partial<RagConfig>) => void }) {
  const input = "w-full rounded-xl border border-zinc-300 bg-white px-3 py-2 text-sm dark:border-zinc-700 dark:bg-zinc-900";
  // Model画面（Embed/Rerankerタブ）で管理しているモデルから選ぶ（手動入力なし）。
  // 現在値が管理モデルに無い場合は推奨（先頭=BGE-M3等のllama instance優先）を自動選択する。
  const { data: embedOptions } = useQuery({
    queryKey: ["embedding-endpoints"],
    queryFn: () => api<{ endpoints: { label: string; base_url: string; model: string }[] }>("/models/embedding-endpoints"),
    staleTime: 30_000,
  });
  const endpoints = embedOptions?.endpoints ?? [];
  const selectedManaged = endpoints.find(
    (ep) => ep.base_url === cfg.embed_base_url && ep.model === cfg.embed_model,
  );
  useEffect(() => {
    if (!selectedManaged && endpoints.length > 0) {
      onChange({ embed_base_url: endpoints[0].base_url, embed_model: endpoints[0].model });
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [embedOptions]);
  return (
    <div className="space-y-3">
      <L label="埋め込みモデル（Model画面で管理・推奨を自動選択）">
        {endpoints.length > 0 ? (
          <select
            value={selectedManaged ? `${selectedManaged.base_url}|${selectedManaged.model}` : ""}
            onChange={(e) => {
              const [base, model] = e.target.value.split("|");
              onChange({ embed_base_url: base, embed_model: model });
            }}
            className={input}
          >
            {endpoints.map((ep) => (
              <option key={`${ep.base_url}|${ep.model}`} value={`${ep.base_url}|${ep.model}`}>{ep.label}</option>
            ))}
          </select>
        ) : (
          <p className="rounded-xl border border-dashed border-amber-300 bg-amber-50 px-3 py-2 text-xs text-amber-700 dark:border-amber-800 dark:bg-amber-950/40 dark:text-amber-400">
            埋め込みモデルが未導入です。Model画面の「Embed / Reranker」タブから BGE-M3 を導入してください。
          </p>
        )}
      </L>
      <L label="チャンク戦略">
        <select value={cfg.strategy} onChange={(e) => onChange({ strategy: e.target.value })} className={input}>
          {defaults.strategies.map((s) => <option key={s.value} value={s.value}>{s.label}</option>)}
        </select>
      </L>
      <div className="grid grid-cols-2 gap-3">
        <L label={cfg.strategy === "parent_child" ? "子チャンク文字数" : "チャンク文字数"}>
          <input type="number" value={cfg.size} onChange={(e) => onChange({ size: Number(e.target.value) })} className={input} />
        </L>
        <L label="オーバーラップ">
          <input type="number" value={cfg.overlap} onChange={(e) => onChange({ overlap: Number(e.target.value) })} className={input} />
        </L>
      </div>
      {cfg.strategy === "parent_child" && (
        <div className="grid grid-cols-2 gap-3">
          <L label="親モード">
            <select value={cfg.parent_mode} onChange={(e) => onChange({ parent_mode: e.target.value })} className={input}>
              <option value="paragraph">段落</option>
              <option value="full_doc">文書全体</option>
            </select>
          </L>
          <L label="親チャンク文字数">
            <input type="number" value={cfg.parent_size} onChange={(e) => onChange({ parent_size: Number(e.target.value) })} className={input} disabled={cfg.parent_mode === "full_doc"} />
          </L>
        </div>
      )}
      <L label="検索方式">
        <select value={cfg.search_mode} onChange={(e) => onChange({ search_mode: e.target.value })} className={input}>
          <option value="hybrid">ハイブリッド（ベクトル+全文・推奨）</option>
          <option value="vector">ベクトルのみ</option>
          <option value="fulltext">全文（キーワード）のみ</option>
        </select>
      </L>
      {cfg.search_mode === "hybrid" && (
        <L label={`ハイブリッド重み（${cfg.hybrid_weight} = 全文↔ベクトル）`}>
          <input type="range" min={0} max={1} step={0.1} value={cfg.hybrid_weight} onChange={(e) => onChange({ hybrid_weight: Number(e.target.value) })} className="w-full" />
        </L>
      )}
    </div>
  );
}

export function CreateSheet({ onClose, onDone }: { onClose: () => void; onDone: () => void }) {
  const show = useToasts((s) => s.show);
  const { data: defaults } = useQuery({ queryKey: ["knowledge-defaults"], queryFn: () => api<Defaults>("/knowledge/defaults") });
  const [name, setName] = useState("");
  const [kind, setKind] = useState<"general" | "law" | "classification">("general");
  const [cfg, setCfg] = useState<RagConfig | null>(null);
  const eff = cfg ?? defaults?.config ?? null;
  const create = useMutation({
    mutationFn: () => api("/knowledge/collections", { method: "POST", json: { name: name.trim(), config: eff, kind } }),
    onSuccess: () => {
      show("作成しました");
      onDone();
      onClose();
    },
    onError: (e) => show(e instanceof Error ? e.message : "作成に失敗しました", "error"),
  });
  if (!defaults || !eff) return null;
  return (
    <BottomSheet title="コレクションを作成" onClose={onClose} wide>
      <div className="space-y-3">
        <L label="名前（英数・ハイフン・アンダースコア）">
          <input value={name} onChange={(e) => setName(e.target.value.replace(/[^A-Za-z0-9_-]/g, ""))} placeholder="my-docs" className="w-full rounded-xl border border-zinc-300 bg-white px-3 py-2 font-mono text-sm dark:border-zinc-700 dark:bg-zinc-900" />
        </L>
        <L label="種類">
          <select value={kind} onChange={(e) => setKind(e.target.value as typeof kind)} className="w-full rounded-xl border border-zinc-300 bg-white px-3 py-2 text-sm dark:border-zinc-700 dark:bg-zinc-900">
            <option value="general">資料（技術資料・論文・メモなど）</option>
            <option value="law">審査基準・法令（Patent の AI 支援が根拠として引用）</option>
            <option value="classification">分類辞書（IPC・FI など。1 行 1 コード「コード タブ 説明」）</option>
          </select>
        </L>
        <details className="rounded-xl border border-zinc-200 px-3 py-2 dark:border-zinc-800">
          <summary className="cursor-pointer text-sm text-zinc-600 dark:text-zinc-300">詳細設定（分割・検索の方式・埋め込みモデル）</summary>
          <div className="mt-3"><ConfigForm cfg={eff} defaults={defaults} onChange={(p) => setCfg({ ...eff, ...p })} /></div>
        </details>
        <button onClick={() => create.mutate()} disabled={!name.trim() || create.isPending} className="w-full rounded-xl bg-accent-600 py-2.5 text-sm font-medium text-white hover:bg-accent-700 disabled:opacity-40">
          {create.isPending ? "作成中..." : "作成"}
        </button>
      </div>
    </BottomSheet>
  );
}

interface Doc { id: number; source: string; added_at: number; chunk_count: number; strategy: string }

export function CollectionSheet({ name, onClose, initialTab = "docs" }: { name: string; onClose: () => void; initialTab?: "docs" | "add" }) {
  const qc = useQueryClient();
  const show = useToasts((s) => s.show);
  const can = useAuth((s) => s.can);
  const expert = useExpert();
  const [tab, setTab] = useState<"docs" | "add" | "search" | "graph" | "settings">(initialTab);
  const { data, isLoading } = useQuery({
    queryKey: ["knowledge", name],
    queryFn: () => api<{ collection: string; config: RagConfig; documents: Doc[] }>(`/knowledge/collections/${name}`),
  });
  const { data: defaults } = useQuery({ queryKey: ["knowledge-defaults"], queryFn: () => api<Defaults>("/knowledge/defaults") });
  const refresh = () => qc.invalidateQueries({ queryKey: ["knowledge", name] });
  const delDoc = useMutation({
    mutationFn: (id: number) => api(`/knowledge/collections/${name}/documents/${id}`, { method: "DELETE" }),
    onSuccess: () => { show("文書を削除しました"); refresh(); qc.invalidateQueries({ queryKey: ["knowledge"] }); },
  });

  // 普段使うのは文書と取り込み。検索テスト・グラフ・設定（分割・埋め込み）はエキスパートの中
  const tabs: [typeof tab, string][] = expert ? [["docs", "文書"], ["add", "取り込み"], ["search", "検索テスト"], ["graph", "グラフ"], ["settings", "設定"]] : [["docs", "文書"], ["add", "取り込み"]];

  return (
    <BottomSheet title={name} onClose={onClose} wide>
      <SegmentedTabs className="mb-3" tabs={tabs} value={tab} onChange={setTab} />
      {!expert && <ExpertHint className="mb-3" items={["検索テスト", "グラフ", "設定"]} />}

      {isLoading || !data ? (
        <Skeleton className="h-24" />
      ) : tab === "docs" ? (
        data.documents.length === 0 ? (
          <p className="py-6 text-center text-sm text-zinc-400">文書がありません。「取り込み」から追加してください。</p>
        ) : (
          <ul className="divide-y divide-zinc-100 dark:divide-zinc-800">
            {data.documents.map((d) => (
              <li key={d.id} className="flex items-center gap-3 py-2.5">
                <div className="min-w-0 flex-1">
                  <p className="truncate text-sm">{d.source}</p>
                  <p className="num text-xs text-zinc-400">{d.chunk_count} チャンク · {d.strategy} · {new Date(d.added_at * 1000).toLocaleString("ja-JP")}</p>
                </div>
                {can("workflows.edit") && (
                  <button onClick={() => delDoc.mutate(d.id)} aria-label="削除" className="rounded-lg p-2 text-zinc-400 hover:text-red-600"><IconTrash /></button>
                )}
              </li>
            ))}
          </ul>
        )
      ) : tab === "add" ? (
        <AddDocForm name={name} onDone={() => { refresh(); qc.invalidateQueries({ queryKey: ["knowledge"] }); }} />
      ) : tab === "search" ? (
        <SearchForm name={name} defaultMode={data.config.search_mode} />
      ) : tab === "graph" ? (
        <GraphTab name={name} />
      ) : defaults ? (
        <SettingsForm name={name} config={data.config} defaults={defaults} onDone={refresh} />
      ) : null}
    </BottomSheet>
  );
}

function AddDocForm({ name, onDone }: { name: string; onDone: () => void }) {
  const show = useToasts((s) => s.show);
  const [src, setSrc] = useState<"text" | "url" | "file">("text");
  const [text, setText] = useState("");
  const [url, setUrl] = useState("");
  const [path, setPath] = useState("");
  const [source, setSource] = useState("");
  const [pick, setPick] = useState(false);
  const input = "w-full rounded-xl border border-zinc-300 bg-white px-3 py-2 text-sm dark:border-zinc-700 dark:bg-zinc-900";
  const [jobId, setJobId] = useState<string | null>(null);
  const [quality, setQuality] = useState<QualityTier["name"] | "">("");
  const expert = useExpert();
  const [denied, setDenied] = useState<{ message: string; url: string } | null>(null);
  const [exclusive, setExclusive] = useState(false);       // エキスパート: GPU を専有して速く（既定は使わない）
  const add = useMutation({
    // PDF は文章・OCR・図表まで取り出す専用の取り込みへ（ページ・図・原本を残す）
    mutationFn: () => src === "file" && /\.(pdf|epub)$/i.test(path)
      ? knowledgeApi.addPdf(name, { path }, source, quality || undefined, exclusive)
      : api<{ job_id: string }>(`/knowledge/collections/${name}/ingest-jobs`, { method: "POST", json: { source, text: src === "text" ? text : "", url: src === "url" ? url : "", path: src === "file" ? path : "" } }),
    onMutate: () => setDenied(null),
    onSuccess: ({ job_id }) => setJobId(job_id),
    onError: (e) => {
      const d = robotsDenied(e);
      if (d && src === "url") setDenied({ message: d.message, url: url.trim() });
      else show(e instanceof Error ? e.message : "取り込み開始に失敗しました", "error");
    },
  });
  return (
    <div className="space-y-3">
      <SegmentedTabs tabs={[["text", "テキスト"], ["url", "URL"], ["file", "ファイル"]] as const} value={src} onChange={setSrc} />
      {src === "text" && <textarea value={text} onChange={(e) => setText(e.target.value)} rows={6} placeholder="取り込むテキスト" className={input} />}
      {src === "url" && <input value={url} onChange={(e) => setUrl(e.target.value)} placeholder="https://example.com/doc" className={`${input} font-mono text-xs`} />}
      {src === "file" && (
        <>
          <QualityTierPicker value={quality} onChange={setQuality} />
          <ExclusiveOption value={exclusive} onChange={setExclusive} />
          <UploadQueue
            accept=".pdf,.epub,.md,.markdown,.txt"
            hint="PDF・EPUB・テキスト（.md・.txt）。複数まとめて選べます"
            start={(up) => up.kind === "text"
              ? knowledgeApi.addText(name, { upload_id: up.upload_id, source: source.trim() || up.name })
              : knowledgeApi.addPdf(name, { upload_id: up.upload_id }, source, quality || undefined, exclusive)}
            onFinished={({ ok, failed }) => { if (ok > 0) { show(failed ? `${ok} 件を取り込みました（${failed} 件は失敗）` : `${ok} 件を取り込みました`); onDone(); } }}
          />
          {expert && (
            <div className="space-y-1.5 rounded-xl border border-zinc-200 p-3 dark:border-zinc-700">
              <p className="text-xs text-zinc-500">エキスパート: サーバー上のファイルをパスで入れる</p>
              <div className="flex gap-1.5">
                <input aria-label="サーバーのパス" value={path} onChange={(e) => setPath(e.target.value)} placeholder="/path/to/file.md" className={`${input} min-w-0 flex-1 font-mono text-xs`} />
                <button onClick={() => setPick(true)} aria-label="サーバーのファイルを選ぶ" className="shrink-0 rounded-xl border border-zinc-300 px-3 dark:border-zinc-700"><IconFolder /></button>
              </div>
            </div>
          )}
        </>
      )}
      {denied && src === "url" && <RobotsDeniedNote message={denied.message} url={denied.url} />}
      <input value={source} onChange={(e) => setSource(e.target.value)} placeholder="出典名（任意）" className={input} />
      {src !== "file" || (expert && path.trim()) ? <button onClick={() => add.mutate()} disabled={add.isPending || jobId !== null || (src === "text" ? !text.trim() : src === "url" ? !url.trim() : !path.trim())} className="w-full rounded-xl bg-accent-600 py-2.5 text-sm font-medium text-white hover:bg-accent-700 disabled:opacity-40">
        {jobId !== null ? "取り込み中...（サーバー側で継続）" : "取り込む"}
      </button> : null}
      {jobId && (
        <JobProgress
          jobId={jobId}
          onFinished={(job) => {
            setJobId(null);
            if (job.status === "succeeded") {
              const r = job.result as { added_chunks?: number; embedded?: boolean; pdf?: { embedded?: boolean } } | undefined;
              show((r?.embedded ?? r?.pdf?.embedded) === false
                ? `${r?.added_chunks ?? "?"} チャンクを取り込みました（埋め込みのサーバーに届かず、意味の検索はまだ使えません。「作り直し」で付けられます）`
                : `${r?.added_chunks ?? "?"} チャンクを取り込みました`);
              setText(""); setUrl(""); setPath("");
              onDone();
            } else {
              show(job.error || "取り込みに失敗しました", "error");
            }
          }}
        />
      )}
      {pick && <FilePicker mode="file" title="ファイルを選択" onSelect={(p) => { setPath(p); setPick(false); }} onClose={() => setPick(false)} />}
    </div>
  );
}

function GraphTab({ name }: { name: string }) {
  const show = useToasts((s) => s.show);
  const qc = useQueryClient();
  // 抽出LLMはModel設定の稼働API（選択中ランタイム優先）から選ぶ
  const { data: endpoints } = useQuery({
    queryKey: ["llm-endpoints"],
    queryFn: () => api<{ base_url: string; models: string[]; selected?: boolean }[]>("/workflows/llm-endpoints"),
    staleTime: 60_000,
  });
  const llmOptions = (endpoints ?? []).flatMap((ep) =>
    ep.models.map((m) => ({ base: ep.base_url, model: m, selected: !!ep.selected })),
  );
  const [choice, setChoice] = useState("");
  useEffect(() => {
    if (!choice && llmOptions.length > 0) {
      const preferred = llmOptions.find((o) => o.selected) ?? llmOptions[0];
      setChoice(`${preferred.base}|${preferred.model}`);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [endpoints]);
  const [llmBase, llmModel] = choice.split("|");
  const { data: stats } = useQuery({
    queryKey: ["knowledge-graph", name],
    queryFn: () => api<{ triples: number; entities: number; sample: { s: string; p: string; o: string }[] }>(`/knowledge/collections/${name}/graph`),
  });
  const [jobId, setJobId] = useState<string | null>(null);
  const build = useMutation({
    mutationFn: () => api<{ job_id: string }>(`/knowledge/collections/${name}/graph-jobs`, { method: "POST", json: { base_url: llmBase, model: llmModel } }),
    onSuccess: ({ job_id }) => setJobId(job_id),
    onError: (e) => show(e instanceof Error ? e.message : "構築開始に失敗", "error"),
  });
  const input = "w-full rounded-xl border border-zinc-300 bg-white px-3 py-2 text-sm dark:border-zinc-700 dark:bg-zinc-900";
  return (
    <div className="space-y-3">
      <p className="rounded-lg bg-zinc-50 px-3 py-2 text-xs text-zinc-500 dark:bg-zinc-800/60">
        GraphRAG: LLM で文書からエンティティと関係を抽出し知識グラフを構築します。検索時に「グラフ拡張」を選ぶと関連事実が文脈に加わります。
        <span className="mt-1 block text-[10px] text-zinc-400">
          ※ 抽出は文章生成タスクのためチャット用LLMを使います。埋め込み（BGE-M3）は設定タブ、リランカーは検索時に自動適用され、ここでは使いません。
        </span>
      </p>
      <L label="抽出に使う LLM（Model設定の稼働APIから選択・停止中は自動起動）">
        <select value={choice} onChange={(e) => setChoice(e.target.value)} className={input}>
          {llmOptions.length === 0 && <option value="">稼働中のLLMがありません</option>}
          {llmOptions.map((o) => (
            <option key={`${o.base}|${o.model}`} value={`${o.base}|${o.model}`}>{o.model} — {o.base}</option>
          ))}
        </select>
      </L>
      <button onClick={() => build.mutate()} disabled={build.isPending || jobId !== null || !choice} className="w-full rounded-xl bg-accent-600 py-2.5 text-sm font-medium text-white hover:bg-accent-700 disabled:opacity-40">
        {jobId !== null ? "構築中...（サーバー側で継続）" : "グラフを構築 / 再構築"}
      </button>
      {jobId && (
        <JobProgress
          jobId={jobId}
          onFinished={(job) => {
            setJobId(null);
            if (job.status === "succeeded") {
              const r = job.result as { triples?: number; entities?: number } | undefined;
              show(`グラフ構築: ${r?.triples ?? "?"} 事実 / ${r?.entities ?? "?"} エンティティ`);
              qc.invalidateQueries({ queryKey: ["knowledge-graph", name] });
            } else {
              show(job.error || "構築に失敗しました", "error");
            }
          }}
        />
      )}
      {stats && (
        <div className="rounded-xl border border-zinc-200 p-3 dark:border-zinc-700">
          <p className="num mb-2 text-xs text-zinc-500">{stats.triples} 事実 · {stats.entities} エンティティ</p>
          {stats.sample.length === 0 ? (
            <p className="text-xs text-zinc-400">まだグラフがありません。上のボタンで構築してください。</p>
          ) : (
            <ul className="max-h-56 space-y-1 overflow-y-auto">
              {stats.sample.map((t, i) => (
                <li key={i} className="text-xs text-zinc-600 dark:text-zinc-300">
                  <span className="font-medium">{t.s}</span> <span className="text-zinc-400">—{t.p}→</span> <span className="font-medium">{t.o}</span>
                </li>
              ))}
            </ul>
          )}
        </div>
      )}
    </div>
  );
}

function SearchForm({ name, defaultMode }: { name: string; defaultMode: string }) {
  const [q, setQ] = useState("");
  const [mode, setMode] = useState(defaultMode);
  const search = useMutation({
    mutationFn: () => api<{ matches: { score: number; text: string; context: string }[]; mode: string }>(`/knowledge/collections/${name}/search`, { method: "POST", json: { question: q, top_k: 5, mode } }),
  });
  const input = "rounded-xl border border-zinc-300 bg-white px-3 py-2 text-sm dark:border-zinc-700 dark:bg-zinc-900";
  return (
    <div className="space-y-3">
      <div className="flex gap-2">
        <input value={q} onChange={(e) => setQ(e.target.value)} onKeyDown={(e) => e.key === "Enter" && q.trim() && search.mutate()} placeholder="検索クエリ" className={`${input} min-w-0 flex-1`} />
        <select value={mode} onChange={(e) => setMode(e.target.value)} className={input}>
          <option value="hybrid">ハイブリッド</option>
          <option value="vector">ベクトル</option>
          <option value="fulltext">全文</option>
          <option value="graph">グラフ拡張</option>
        </select>
        <button onClick={() => search.mutate()} disabled={!q.trim() || search.isPending} className="shrink-0 rounded-xl bg-accent-600 px-3 text-white disabled:opacity-40"><IconSearch /></button>
      </div>
      {search.data && (
        <div className="space-y-2">
          {search.data.matches.length === 0 ? (
            <p className="text-sm text-zinc-400">一致なし</p>
          ) : (
            search.data.matches.map((m, i) => (
              <div key={i} className="rounded-xl border border-zinc-200 p-3 dark:border-zinc-700">
                <p className="mb-1 num text-xs text-accent-600 dark:text-accent-400">スコア {m.score}</p>
                <p className="whitespace-pre-wrap text-xs text-zinc-600 dark:text-zinc-300">{m.context.slice(0, 400)}{m.context.length > 400 ? "…" : ""}</p>
              </div>
            ))
          )}
        </div>
      )}
      {search.isError && <p className="text-xs text-red-500">{search.error instanceof Error ? search.error.message : "検索失敗"}</p>}
    </div>
  );
}

function SettingsForm({ name, config, defaults, onDone }: { name: string; config: RagConfig; defaults: Defaults; onDone: () => void }) {
  const show = useToasts((s) => s.show);
  const [cfg, setCfg] = useState<RagConfig>(config);
  const save = useMutation({
    mutationFn: () => api(`/knowledge/collections/${name}`, { method: "PATCH", json: { config: cfg } }),
    onSuccess: () => { show("設定を保存しました"); onDone(); },
    onError: (e) => show(e instanceof Error ? e.message : "保存に失敗しました", "error"),
  });
  return (
    <div className="space-y-3">
      <p className="rounded-lg bg-amber-50 px-3 py-2 text-xs text-amber-700 dark:bg-amber-950/40 dark:text-amber-400">
        戦略・埋め込みモデルの変更は、以後に取り込む文書に適用されます（既存チャンクは再取り込みで反映）。
      </p>
      <ConfigForm cfg={cfg} defaults={defaults} onChange={(p) => setCfg({ ...cfg, ...p })} />
      <QualityDefault />
      <button onClick={() => save.mutate()} disabled={save.isPending} className="w-full rounded-xl bg-accent-600 py-2.5 text-sm font-medium text-white hover:bg-accent-700 disabled:opacity-40">
        {save.isPending ? "保存中..." : "設定を保存"}
      </button>
    </div>
  );
}

/** PDF の取り込み品質の既定（全コレクション共通。取り込み・作り直しのときに選び直せる）。 */
function QualityDefault() {
  const show = useToasts((s) => s.show);
  const qc = useQueryClient();
  const { data } = useQualityTiers();
  const set = useMutation({
    mutationFn: (v: string) => knowledgeApi.setIngestQuality(v),
    onSuccess: () => { show("PDF の取り込み品質の既定を保存しました"); qc.invalidateQueries({ queryKey: ["knowledge-ingest-quality"] }); },
    onError: (e) => show(e instanceof Error ? e.message : "保存に失敗しました", "error"),
  });
  if (!data) return null;
  return (
    <div className="rounded-xl border border-zinc-200 p-3 dark:border-zinc-800" data-testid="quality-default">
      <QualityTierPicker legend="PDF の取り込み品質の既定（全コレクション共通）" value={data.default} onChange={(v) => set.mutate(v)} />
    </div>
  );
}

function L({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <label className="block">
      <span className="mb-1 block text-xs font-medium text-zinc-500">{label}</span>
      {children}
    </label>
  );
}
