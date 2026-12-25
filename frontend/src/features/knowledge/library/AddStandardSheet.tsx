/** 規格の登録（資料 › 規格 の ＋）。登録する前に、本文を保存できるか・AI に使えるかを利用条件から判定して見せる
 *  （判定は backend/app/knowledge/standards_license.py。ここは呼ぶだけ）。判定の理由（規約の条項）は「理由」に隠し、必要なときだけ開く。
 *  2026-12-02: 「規格」タブをやめ、一覧と詳細は「資料」の規格の分類へまとめた。登録の流れと判定の呼び出しはそのまま。 */
import { useEffect, useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { knowledgeApi, AI_USE_LABEL, STORAGE_LABEL, type StandardInput } from "../../../api/knowledge";
import { BottomSheet, Skeleton, primaryButtonClass, secondaryButtonClass } from "../../../components/ui";
import { FilePicker } from "../../../components/FilePicker";
import { useExpert } from "../../../components/ExpertSwitch";
import { useToasts } from "../../../stores";

const input = "w-full rounded-xl border border-zinc-300 bg-white px-3 py-2 text-sm dark:border-zinc-700 dark:bg-zinc-900";
const INSTRUMENT_LABEL: Record<string, string> = {
  purchase: "購入した（JSA・ISO・IEC などのストア）",
  free_view: "無料の閲覧サービスで見た（JISC など）",
  open_publication: "自由に配布されている（ITU-T・RFC など）",
  organisation_contract: "会社・組織の契約で使っている",
  written_permission: "発行元から書面で許可を得た",
  public_law: "法令・告示・通達（技術基準の解釈など）",
  user_authored: "自分で書いたメモ（本文の転記なし）",
};

const EMPTY: StandardInput = {
  designation: "", title: "", edition: "", instrument: "purchase", text: "", pdf_path: "", pdf_upload_id: "", permission_ref: "",
  reviewer: "", reviewed_on: "", granted_storage: null, granted_ai_use: null,
};

export function AddStandardSheet({ onClose, initialDesignation = "" }: { onClose: () => void; /** 「入れる」の口が判定した番号 */ initialDesignation?: string }) {
  const qc = useQueryClient();
  const { data: standards } = useQuery({ queryKey: ["standards"], queryFn: knowledgeApi.standards, staleTime: 60_000 });
  const instruments = standards ? Object.keys(standards.instruments) : null;
  const show = useToasts((s) => s.show);
  const [form, setForm] = useState<StandardInput>({ ...EMPTY, designation: initialDesignation });
  const [picking, setPicking] = useState(false);
  const [why, setWhy] = useState(false);
  const expert = useExpert();
  const fileInput = useRef<HTMLInputElement>(null);
  const [sending, setSending] = useState<number | null>(null);       // 端末の PDF の送信の進み（0〜1）
  const [pdfName, setPdfName] = useState("");
  const sendPdf = async (file: File) => {
    setSending(0);
    try {
      const up = await knowledgeApi.upload(file, setSending);
      if (up.kind !== "pdf") throw new Error("PDF を選んでください");
      set({ pdf_upload_id: up.upload_id, pdf_path: "" });
      setPdfName(up.name);
    } catch (e) {
      show(e instanceof Error ? e.message : String(e), "error");
    } finally {
      setSending(null);
    }
  };
  const contract = form.instrument === "organisation_contract" || form.instrument === "written_permission";
  const set = (patch: Partial<StandardInput>) => setForm((f) => ({ ...f, ...patch }));
  const decision = useMutation({ mutationFn: () => knowledgeApi.decide(form) });
  useEffect(() => {
    if (form.designation.trim().length < 3) return;
    const t = setTimeout(() => decision.mutate(), 400);
    return () => clearTimeout(t);
  }, [form.designation, form.instrument, form.permission_ref, form.reviewer, form.reviewed_on, form.granted_storage, form.granted_ai_use]); // eslint-disable-line react-hooks/exhaustive-deps
  const canStore = decision.data?.storage === "shared_server";
  const add = useMutation({
    mutationFn: () => knowledgeApi.addStandard(form),
    onSuccess: () => {
      show("登録を始めました");
      // 登録は Job。少し待ってから一覧と件数を読み直す（長い PDF はもっとかかるので、もう一度だけ読み直す）
      const refresh = () => { for (const key of ["standards", "knowledge-library", "knowledge-search-overview"]) qc.invalidateQueries({ queryKey: [key] }); };
      setTimeout(refresh, 1500); setTimeout(refresh, 6000);
      onClose();
    },
    onError: (e) => show(e instanceof Error ? e.message : String(e), "error"),
  });
  return (
    <BottomSheet title="規格を登録" onClose={onClose}>
      <form className="space-y-3" onSubmit={(e) => { e.preventDefault(); add.mutate(); }}>
        <input className={input} placeholder="規格番号（例: JIS C 61000-4-2:2012）" value={form.designation} onChange={(e) => set({ designation: e.target.value })} required />
        <input className={input} placeholder="題名" value={form.title} onChange={(e) => set({ title: e.target.value })} />
        <label className="block text-xs text-zinc-500">どうやって手に入れましたか
          {!instruments ? <Skeleton className="mt-1 h-10" /> : <select className={`${input} mt-1`} value={form.instrument} onChange={(e) => set({ instrument: e.target.value })}>
            {instruments.map((k) => <option key={k} value={k}>{INSTRUMENT_LABEL[k] ?? k}</option>)}
          </select>}
        </label>
        {contract && (
          <div className="grid gap-2 rounded-xl bg-zinc-50 p-3 dark:bg-zinc-800/50 sm:grid-cols-2">
            <input className={input} placeholder="契約・許可の番号" value={form.permission_ref} onChange={(e) => set({ permission_ref: e.target.value })} />
            <input className={input} placeholder="確認した人" value={form.reviewer} onChange={(e) => set({ reviewer: e.target.value })} />
            <input className={input} type="date" value={form.reviewed_on} onChange={(e) => set({ reviewed_on: e.target.value })} />
            <select className={input} value={form.granted_ai_use ?? ""} onChange={(e) => set({ granted_ai_use: e.target.value || null, granted_storage: e.target.value ? "shared_server" : null })}>
              <option value="">契約で認められた AI の使い方</option>
              <option value="local_only">ローカルの AI だけ</option>
              <option value="allowed">クラウドの AI も可</option>
              <option value="prohibited">AI には使わない</option>
            </select>
          </div>
        )}
        {decision.data && (
          <div className="rounded-xl border border-zinc-200 p-3 text-sm dark:border-zinc-800">
            <p>{STORAGE_LABEL[decision.data.storage] ?? decision.data.storage} · {AI_USE_LABEL[decision.data.ai_use] ?? decision.data.ai_use}</p>
            <button type="button" className="mt-1 text-xs text-zinc-500 hover:underline" onClick={() => setWhy(!why)}>{why ? "理由を閉じる" : "理由"}</button>
            {why && <ul className="mt-1 list-disc space-y-1 pl-5 text-xs text-zinc-600 dark:text-zinc-400">{decision.data.reasons.map((r, i) => <li key={i}>{r}</li>)}</ul>}
          </div>
        )}
        {canStore && (
          <>
            <textarea className={`${input} min-h-28`} placeholder="本文（貼り付け）" value={form.text} onChange={(e) => set({ text: e.target.value })} />
            <input ref={fileInput} type="file" accept=".pdf" hidden aria-label="端末の PDF" onChange={(e) => { const f = e.target.files?.[0]; e.target.value = ""; if (f) sendPdf(f); }} />
            <button type="button" disabled={sending !== null} className={`${secondaryButtonClass} w-full`} onClick={() => fileInput.current?.click()}>
              {sending !== null ? `送信中 ${Math.round(sending * 100)}%` : form.pdf_upload_id ? `PDF: ${pdfName}（選び直す）` : "PDF を選ぶ（この端末から）"}
            </button>
            {expert && (
              <button type="button" className={`${secondaryButtonClass} w-full`} onClick={() => setPicking(true)}>
                {form.pdf_path ? `サーバーの PDF: ${form.pdf_path.split("/").pop()}` : "エキスパート: サーバーの PDF をパスで選ぶ"}
              </button>
            )}
          </>
        )}
        <button className={`${primaryButtonClass} w-full`} disabled={!form.designation.trim() || add.isPending || sending !== null}>登録</button>
      </form>
      {picking && <FilePicker mode="file" title="規格の PDF" onSelect={(p) => { set({ pdf_path: p, pdf_upload_id: "" }); setPdfName(""); setPicking(false); }} onClose={() => setPicking(false)} />}
    </BottomSheet>
  );
}
