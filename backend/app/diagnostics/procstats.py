"""/proc と /sys の読み取りと差分の計算（負荷の記録の材料）。

どれも root（既定 /proc）を差し替えられる純粋な関数で、偽の /proc でテストできる。取れない環境
（PSI が無い・権限が無い）では None を返す。コマンドラインは読まない（--token などの秘密が入りうる）。
"""
from __future__ import annotations

import os
import re
import shutil
from pathlib import Path

from app.platforms import host

PAGE = 4096
SECTOR = 512
_CLK = os.sysconf("SC_CLK_TCK") if hasattr(os, "sysconf") else 100


def _read(path: str | Path) -> str | None:
    try:
        return Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None


# ---- CPU（/proc/stat） ---------------------------------------------------
def read_cpu_times(root: str = "/proc") -> dict[str, tuple[float, float, float]] | None:
    """{"cpu": (total, busy, iowait), "cpu0": ...}（単位は jiffies）。"""
    text = _read(f"{root}/stat")
    if text is None:
        return None
    out: dict[str, tuple[float, float, float]] = {}
    for line in text.splitlines():
        if not line.startswith("cpu"):
            continue
        parts = line.split()
        try:
            values = [float(v) for v in parts[1:9]]
        except ValueError:
            continue
        values += [0.0] * (8 - len(values))
        user, nice, system, idle, iowait, irq, softirq, steal = values
        total = user + nice + system + idle + iowait + irq + softirq + steal
        out[parts[0]] = (total, total - idle - iowait, iowait)
    return out or None


def cpu_delta(prev: dict | None, cur: dict | None) -> dict[str, float] | None:
    """全体の使用率・iowait%・コアごとの最大使用率（%）。"""
    if not prev or not cur or "cpu" not in prev or "cpu" not in cur:
        return None
    total = cur["cpu"][0] - prev["cpu"][0]
    if total <= 0:
        return None
    result = {"busy": 100.0 * (cur["cpu"][1] - prev["cpu"][1]) / total,
              "iowait": 100.0 * (cur["cpu"][2] - prev["cpu"][2]) / total}
    core_max = 0.0
    for name, now in cur.items():
        before = prev.get(name)
        if name == "cpu" or before is None:
            continue
        dt = now[0] - before[0]
        if dt > 0:
            core_max = max(core_max, 100.0 * (now[1] - before[1]) / dt)
    result["core_max"] = core_max
    return result


# ---- PSI（/proc/pressure/*） ---------------------------------------------
def read_pressure(root: str = "/proc") -> dict[str, float] | None:
    """{"cpu_some": avg10, "io_some", "io_full", "mem_some", "mem_full"}（% ）。PSI が無ければ None。"""
    out: dict[str, float] = {}
    for resource, short in (("cpu", "cpu"), ("io", "io"), ("memory", "mem")):
        text = _read(f"{root}/pressure/{resource}")
        if text is None:
            continue
        for line in text.splitlines():
            m = re.match(r"(some|full)\s+avg10=([0-9.]+)", line)
            if m:
                out[f"{short}_{m.group(1)}"] = float(m.group(2))
    return out or None


# ---- メモリ（/proc/vmstat） ----------------------------------------------
def read_vmstat(root: str = "/proc") -> dict[str, int] | None:
    text = _read(f"{root}/vmstat")
    if text is None:
        return None
    want = {"pswpin", "pswpout", "pgmajfault"}
    out: dict[str, int] = {}
    for line in text.splitlines():
        key, _, value = line.partition(" ")
        if key in want:
            try:
                out[key] = int(value)
            except ValueError:
                continue
    return out or None


def vmstat_rates(prev: dict | None, cur: dict | None, dt: float) -> dict[str, float] | None:
    """swap in/out（byte/秒）・major page fault（回/秒）。カウンタが戻った（再起動）ときは None。"""
    if not prev or not cur or dt <= 0:
        return None
    try:
        delta = {k: cur[k] - prev[k] for k in ("pswpin", "pswpout", "pgmajfault")}
    except KeyError:
        return None
    if any(v < 0 for v in delta.values()):
        return None
    return {"swap_in_bps": delta["pswpin"] * PAGE / dt, "swap_out_bps": delta["pswpout"] * PAGE / dt,
            "major_faults_ps": delta["pgmajfault"] / dt}


# ---- ディスク（/proc/diskstats） -----------------------------------------
_WHOLE_DISK = re.compile(r"^(nvme\d+n\d+|sd[a-z]+|vd[a-z]+|xvd[a-z]+|mmcblk\d+)$")


def read_diskstats(root: str = "/proc") -> dict[str, tuple[int, ...]] | None:
    """物理ディスク全体だけ（パーティション・loop・dm は除く）。
    値: (読み完了, 読みセクタ, 読み時間ms, 書き完了, 書きセクタ, 書き時間ms, io_ticks ms)。"""
    text = _read(f"{root}/diskstats")
    if text is None:
        return None
    out: dict[str, tuple[int, ...]] = {}
    for line in text.splitlines():
        f = line.split()
        if len(f) < 14 or not _WHOLE_DISK.match(f[2]):
            continue
        try:
            out[f[2]] = (int(f[3]), int(f[5]), int(f[6]), int(f[7]), int(f[9]), int(f[10]), int(f[12]))
        except ValueError:
            continue
    return out or None


def disk_rates(prev: dict | None, cur: dict | None, dt: float) -> dict[str, dict[str, float]]:
    """デバイスごと: 読み書きの速さ(byte/秒)・IOPS・busy %（io_ticks）・平均待ち時間(ms)。"""
    out: dict[str, dict[str, float]] = {}
    if not prev or not cur or dt <= 0:
        return out
    for name, now in cur.items():
        before = prev.get(name)
        if before is None:
            continue
        d = [a - b for a, b in zip(now, before)]
        if any(v < 0 for v in d):
            continue
        reads, rsec, rms, writes, wsec, wms, ticks = d
        ios = reads + writes
        out[name] = {"rd_bps": rsec * SECTOR / dt, "wr_bps": wsec * SECTOR / dt,
                     "r_iops": reads / dt, "w_iops": writes / dt,
                     "busy_pct": min(100.0, ticks / (dt * 10.0)),
                     # 1 つも io が無かった間は待ち時間を出さない（0 で平均を薄めない）
                     **({"await_ms": (rms + wms) / ios} if ios else {})}
    return out


def mount_free(paths: list[str]) -> dict[str, dict[str, float]]:
    """マウントの空き。同じデバイスは 1 度だけ（/ と /data1tb が同じなら重複させない）。"""
    out: dict[str, dict[str, float]] = {}
    seen: set[int] = set()
    for path in paths:
        try:
            dev = os.stat(path).st_dev
            if dev in seen:
                continue
            usage = shutil.disk_usage(path)
        except OSError:
            continue
        seen.add(dev)
        name = path.strip("/").replace("/", "_") or "root"
        out[name] = {"free_gb": usage.free / 2**30, "used_pct": 100.0 * usage.used / usage.total if usage.total else 0.0}
    return out


# ---- プロセスの組分け ----------------------------------------------------
GROUPS = ("controldeck", "llm", "opencode", "noesis", "browser", "addon", "other")
GROUP_LABELS = {"controldeck": "AONEXIS 本体", "llm": "LLM ランタイム", "opencode": "OpenCode",
                "noesis": "Noesis", "browser": "ブラウザ", "addon": "Add-on", "other": "その他"}
_BROWSER = re.compile(r"chrom|firefox|brave|msedge|headless_shell|playwright|webkit", re.I)
_LLM = re.compile(r"strata|llama|maya|radiance|vllm", re.I)


def classify(unit: str, name: str) -> str:
    """systemd の unit とプロセス名から組を決める。unit が無いプロセスは名前だけで決める。"""
    both = f"{unit} {name}"
    if _LLM.search(both):
        return "llm"
    if re.search(r"opencode", both, re.I):
        return "opencode"
    if re.search(r"noesis|newshub|news-hub", both, re.I):      # newshub は改名（2026-12-01）前のプロセス名
        return "noesis"
    if _BROWSER.search(both):
        return "browser"
    if unit.startswith("cdapp-"):
        return "addon"
    if unit.startswith("control-deck-web"):
        return "controldeck"
    return "other"


def unit_of(pid: int, root: str = "/proc") -> str:
    text = _read(f"{root}/{pid}/cgroup")
    if text is None:
        return ""
    path = text.strip().rsplit(":", 1)[-1]
    parts = [p for p in path.split("/") if p.endswith((".service", ".scope"))]
    return parts[-1] if parts else ""


def _key_of(unit: str, name: str) -> str:
    """内訳の単位（サービス名。unit が無ければプロセス名）。指標の名前に使うので記号を落とす。"""
    base = unit.removesuffix(".service").removesuffix(".scope") if unit else name
    if unit.endswith(".scope") and name:
        base = name  # app-gnome-...scope のような使い捨ての名前より、プロセス名のほうが読める
    return re.sub(r"[^A-Za-z0-9_@-]", "_", base)[:48] or "unknown"


class ProcessSampler:
    """プロセスごとの CPU・RSS・読み書きの差分を、組ごと・サービスごとに足し合わせる。

    /proc/<pid>/stat・io・cgroup だけを読む（コマンドラインは読まない）。io は他のユーザーのプロセスは
    読めない（None＝読み書きの欄だけ欠ける）。
    """

    def __init__(self, root: str = "/proc") -> None:
        self.root = root
        self._prev: dict[tuple[int, int], tuple[float, int | None, int | None]] = {}
        self._unit_cache: dict[tuple[int, int], tuple[str, str]] = {}
        self._prev_time: float | None = None
        self._llm_units: set[str] | None = None

    def _scan(self) -> dict[tuple[int, int], dict]:
        table = host.process_table() if self.root == "/proc" else None
        if table is not None:
            return table
        procs: dict[tuple[int, int], dict] = {}
        try:
            names = os.listdir(self.root)
        except OSError:
            return procs
        for entry in names:
            if not entry.isdigit():
                continue
            text = _read(f"{self.root}/{entry}/stat")
            if not text:
                continue
            # 名前は括弧の中（空白や括弧を含みうる）。最後の ")" の後ろが固定の欄
            end = text.rfind(")")
            if end < 0:
                continue
            comm = text[text.find("(") + 1:end]
            f = text[end + 2:].split()
            try:
                ticks = float(f[11]) + float(f[12])      # utime + stime
                start = int(f[19])
                rss = int(f[21]) * PAGE
            except (IndexError, ValueError):
                continue
            key = (int(entry), start)
            rd = wr = None
            io = _read(f"{self.root}/{entry}/io")
            if io:
                for line in io.splitlines():
                    if line.startswith("read_bytes:"):
                        rd = int(line.split()[1])
                    elif line.startswith("write_bytes:"):
                        wr = int(line.split()[1])
            procs[key] = {"comm": comm, "ticks": ticks, "rss": rss, "rd": rd, "wr": wr}
        return procs

    def sample(self, now: float) -> dict | None:
        """{"groups": {組: {cpu, rss, rd_bps, wr_bps}}, "services": {key: {…, "group"}}, "llm_units": set}。
        最初の 1 回（差分の元が無い）は None。"""
        procs = self._scan()
        prev, prev_time = self._prev, self._prev_time
        self._prev = {k: (p["ticks"], p["rd"], p["wr"]) for k, p in procs.items()}
        self._prev_time = now
        self._unit_cache = {k: v for k, v in self._unit_cache.items() if k in procs}
        if prev_time is None or now <= prev_time:
            return None
        dt = now - prev_time
        groups: dict[str, dict[str, float]] = {}
        services: dict[str, dict] = {}
        llm_units: set[str] = set()
        for key, p in procs.items():
            cached = self._unit_cache.get(key)
            if cached is None:
                cached = self._unit_cache[key] = (p["unit"] if "unit" in p else unit_of(key[0], self.root), p["comm"])
            unit, comm = cached
            group = classify(unit, comm)
            svc_key = _key_of(unit, comm)
            if group == "llm" and unit:
                llm_units.add(unit)
            before = prev.get(key)
            cpu = rd = wr = 0.0
            if before is not None:
                cpu = max(0.0, (p["ticks"] - before[0]) / _CLK / dt * 100.0)
                if p["rd"] is not None and before[1] is not None:
                    rd = max(0, p["rd"] - before[1]) / dt
                if p["wr"] is not None and before[2] is not None:
                    wr = max(0, p["wr"] - before[2]) / dt
            for bucket, name in ((groups, group), (services, svc_key)):
                row = bucket.setdefault(name, {"cpu": 0.0, "rss": 0.0, "rd_bps": 0.0, "wr_bps": 0.0})
                row["cpu"] += cpu
                row["rss"] += p["rss"]
                row["rd_bps"] += rd
                row["wr_bps"] += wr
                if bucket is services:
                    row["group"] = group
        return {"groups": groups, "services": services, "llm_units": llm_units}
