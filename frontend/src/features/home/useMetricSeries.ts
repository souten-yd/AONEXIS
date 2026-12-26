/** CPU・RAM のグラフの元: 履歴の種（/system/metrics/history）＋メトリクスの WebSocket の点。
 *  新しい取得は増やさない（種は開いた時に 1 本・途切れた時だけ読み直す）。期間を 60 に区切って平均する（wave）。 */
import { useEffect, useMemo, useRef, useState } from "react";
import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { api } from "../../api/client";
import { METRICS_GAP_MS, useAuth, useMetrics } from "../../stores";
import { readHistoryMinutes } from "../../lib/homeHistory";

interface Sample { timestamp: string; cpu_percent: number | null; memory_percent: number | null }
interface HistoryResponse { resolution: "raw" | "minute" | "hour"; samples: Sample[] }

/** 線の点の数。期間をこの数に区切り、区切りごとの平均を 1 点にする。 */
export const SPARK_POINTS = 60;

/** 線グラフの元。xs は横の位置（0 = 期間の始め、100 = いま）。step は、前の値が届いてから左へ進んだ量。 */
export interface Wave { xs: number[]; cpu: (number | null)[]; ram: (number | null)[]; step: number }
export interface WavePoint { t: number; cpu: number | null; ram: number | null }

/** 点を時刻で区切って平均する。区切りは時計に合わせて固定する（t ÷ 幅 の切り捨て）。
 *  2026-12-26 利用者「ホームのリソース波形がおかしい」。以前は届いた点を頭から数えて 60 等分していたので、
 *  値が 1 つ届くたびに全部の区切りがずれ、同じ山が伸び縮みし（高さ 46→32→59）、4 分ごとに線全体が縮んで跳んだ。
 *  終わった区切りの平均は二度と変わらず、位置は時刻だけで決まる。 */
export function wave(points: WavePoint[], windowMs: number, columns = SPARK_POINTS): Wave {
  const out: Wave = { xs: [], cpu: [], ram: [], step: 0 };
  const now = points[points.length - 1]?.t;
  if (now == null) return out;
  const width = windowMs / columns;
  const mean = (part: WavePoint[], key: "cpu" | "ram") => {
    const v = part.map((p) => p[key]).filter((x): x is number => x != null && Number.isFinite(x));
    return v.length ? v.reduce((s, x) => s + x, 0) / v.length : null;
  };
  for (let i = 0; i < points.length;) {
    const slot = Math.floor(points[i].t / width);
    let j = i + 1;
    while (j < points.length && Math.floor(points[j].t / width) === slot) j++;
    const part = points.slice(i, j);
    // 終わった区切りは真ん中の時刻に、いま溜めている区切りは右の端に置く
    const x = j < points.length ? 100 - ((now - (slot + 0.5) * width) / windowMs) * 100 : 100;
    if (x < 0) { out.xs.length = 0; out.cpu.length = 0; out.ram.length = 0; }      // 左の端の外は、いちばん近い 1 点だけ残す（線が端まで届く）
    out.xs.push(x);
    out.cpu.push(mean(part, "cpu"));
    out.ram.push(mean(part, "ram"));
    i = j;
  }
  const before = points[points.length - 2]?.t;
  // 途切れたあと（閉じていて戻ったとき）は、空いた分を流さずその場で描く
  out.step = before == null || now - before > METRICS_GAP_MS ? 0 : ((now - before) / windowMs) * 100;
  return out;
}

export function useMetricSeries(): Wave & { lastTs: string } {
  const can = useAuth((s) => s.can);
  const history = useMetrics((s) => s.history);
  const gapEpoch = useMetrics((s) => s.gapEpoch);
  const [minutes] = useState(readHistoryMinutes);
  const { data: seeded, isFetching, refetch } = useQuery({
    queryKey: ["metrics-history", minutes, gapEpoch],
    placeholderData: keepPreviousData,
    queryFn: () => api<HistoryResponse>(`/system/metrics/history?minutes=${minutes}`),
    enabled: can("system.view"),
    staleTime: Infinity,
    refetchOnWindowFocus: false,
  });
  const firstLive = history[0]?.timestamp ?? "";
  const lastSeed = seeded?.samples[seeded.samples.length - 1]?.timestamp ?? "";
  // 種と手元の点の間が空いたら読み直す。長い期間では、線の 1 点の幅より短い空きは見えない
  const hole = Math.max(METRICS_GAP_MS, (minutes * 60_000) / SPARK_POINTS);
  const refetchedAt = useRef(0);
  useEffect(() => {
    if (!lastSeed || !firstLive || isFetching) return;
    if (Date.parse(firstLive) - Date.parse(lastSeed) <= hole) return;
    if (Date.now() - refetchedAt.current < 30_000) return;
    refetchedAt.current = Date.now();
    void refetch();
  }, [lastSeed, firstLive, hole, isFetching, refetch]);
  const lastTs = history[history.length - 1]?.timestamp ?? "";
  return useMemo(() => {
    const live = history.map((h) => ({ t: Date.parse(h.timestamp), cpu: h.cpu.percent, ram: h.memory.percent }));
    const seed = (seeded?.samples ?? [])
      .map((s) => ({ t: Date.parse(s.timestamp), cpu: s.cpu_percent, ram: s.memory_percent }))
      .filter((s) => !live.length || s.t < live[0].t);
    return { ...wave([...seed, ...live], minutes * 60_000), lastTs };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [seeded, history, lastTs, minutes]);
}
