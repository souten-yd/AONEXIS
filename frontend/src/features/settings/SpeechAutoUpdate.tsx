/** 音声モデル（TTS / ASR）の自動更新の入切と時刻（settings.manage）。新しい版の確認・手での更新は Models の TTS / ASR。 */
import { useEffect, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { getSpeechUpdates, saveSpeechAutoUpdate } from "../../api/speech";
import { useToasts } from "../../stores";
import { SettingsCard, settingsInputClass } from "./primitives";

export function SpeechAutoUpdate() {
  const show = useToasts((s) => s.show);
  const qc = useQueryClient();
  const { data } = useQuery({ queryKey: ["speech-updates"], queryFn: getSpeechUpdates, refetchInterval: 60_000 });
  const [time, setTime] = useState("");
  useEffect(() => { if (data && !time) setTime(data.auto.time); }, [data, time]);
  if (!data) return null;
  const save = async (patch: { enabled?: boolean; time?: string }) => {
    try {
      const next = await saveSpeechAutoUpdate(patch);
      qc.setQueryData(["speech-updates"], next);
      show(next.auto.enabled ? `毎日 ${next.auto.time} から、使われていないときに自動で更新します` : "自動更新を止めました");
    } catch (e) { show(e instanceof Error ? e.message : "保存できませんでした", "error"); }
  };
  return (
    <SettingsCard title="音声モデルの自動更新" testId="schedule-speech-update" description="この時刻を過ぎたら、使われていないときに更新します。評価に落ちた版は入れません。">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
        <label className="flex min-h-10 items-center gap-2 text-sm font-semibold">
          <input type="checkbox" className="h-5 w-5 accent-current" checked={data.auto.enabled}
            onChange={(e) => void save({ enabled: e.target.checked })} aria-label="音声モデルを自動で更新する" />
          自動で更新
        </label>
        <label className="flex items-center gap-1.5 text-xs text-zinc-500">
          時刻
          <input type="time" value={time} aria-label="自動更新の時刻" onChange={(e) => setTime(e.target.value)}
            onBlur={() => { if (time && time !== data.auto.time) void save({ time }); }} className={`${settingsInputClass} !w-auto`} />
        </label>
        <Link to="/models?tab=speech" className="ml-auto flex min-h-10 items-center text-xs text-accent-700 dark:text-accent-300">版の確認と更新 ›</Link>
      </div>
    </SettingsCard>
  );
}
