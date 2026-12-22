"""Maya の量子化の一覧と、指定フォルダにファイルがそろっているかを調べる（読むだけ）。

ControlDeck 本体からは import しない。Maya の venv の Python で次のように実行する:

    <engine>/.venv/bin/python -I maya_probe.py <engine> [<folder>]

Maya 自身の一覧（tools/maya_quants.py、maya.py の glm_downloads、tools/ds4・mm3 の
download_gguf.json）をそのまま使い、ファイル名・大きさの食い違いを作らない。何もダウンロード
しないし、書き込まない。結果は JSON 1 行で標準出力へ出す。

フォルダの決まり（`hf download <repo> --local-dir <folder>` で取った形のまま）:
- GLM-5.3-Flash: <folder>/<量子化のフォルダ>/*.gguf（例 Maya-S24/）。量子化のフォルダそのものでもよい
- DeepSeek 1214: Unsloth は DeepSeek-V4.1-Flash-1214-GGUF/{UD-*,Engram-Q6_K,dspark,vision}。
  Maya-XS は DeepSeek-V4.1-Flash-1214-Maya-GGUF。
- DeepSeek 1017: <folder> は DeepSeek-V4.1-Flash-1017-Maya-GGUF（Maya の n-gram 表をそこから
  共有するため、この名前が要る）。<folder>/Maya-XS/ と <folder>/dspark/
- MiniMax-M3.1-Flash: <folder>/Maya-XS/ など
- Qwen-3.8-Flash-Next・Inkling 2・Ling-3.2-air: <folder>/<Maya の既定のフォルダ名>/（GGUF が直下。
  CYBER-FROST-3.8-PS・Qwen3.8-Flash-Next-UD-IQ2_XS・Inkling-2-Mini・Inkling-2-Small・Ling-3.2-air）。
  行は maya_quants.QUANTS（ling）と各 manifest（qwen・ik2）から作り、知らない系列は unknown_families へ残す
- Hy4-Flash: <folder>/Maya-XS/（trunk・n-gram 表・mmproj、repo の XS フォルダと同じ形）。
  S・M・L の n-gram 表（全サイズで同じ 1 ファイル）と mmproj は XS のフォルダに在り、
  S・M・L の setup が --models-dir から hard-link する
"""
from __future__ import annotations

import contextlib
import io
import json
import sys
from pathlib import Path

FAMILY_LABEL = {"glm": "GLM-5.3-Flash", "deepseek": "DeepSeek-V4.1-Flash", "minimax": "MiniMax-M3.1-Flash",
                "hy4": "Hy4-Flash", "qwen": "Qwen-3.8-Flash-Next", "ik2": "Inkling 2", "ling": "Ling-3.2-air",
                "qwen4moe": "Qwen4-35B-A3B", "nemochonk": "Mistral 5 Nano"}

# 新しい系列（qwen・ik2・ling）の思考の段階。Maya 本体 v1.1.94 の見方:
#   qwen: maya.py の QWEN の注記「thinking always on, reasoning effort low / medium / xhigh」
#   ik2:  docs/SETTINGS.md「none / low / medium / high / max」（thinkingmachines の template が名前で受ける）
#   ling: serve/frontend.py の thinking_levels（Hy4 と同じ none / high の 2 段）
THINKING_LEVELS = {"qwen": ["low", "medium", "xhigh"], "ik2": ["none", "low", "medium", "high", "max"],
                   "ling": ["none", "high"],
                   # Mistral 5 Nano（maya-nemochonk）: maya.py の nemochonk_about「reasoning efforts low / high / max」（v1.2.24）
                   "nemochonk": ["low", "high", "max"]}


def _quiet(fn, *args):
    """Maya's helpers print and call sys.exit on a damaged manifest: keep both out of the JSON."""
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        try:
            return fn(*args)
        except SystemExit:
            return None


def _size_ok(path: Path, size: int | None) -> bool:
    try:
        return path.is_file() and (size is None or path.stat().st_size == int(size))
    except OSError:
        return False


def _files(base: Path, rows: dict, *, required: bool = True, what: str = "", sha: dict | None = None) -> list[dict]:
    sha = sha or {}
    return [{"path": str(base / name), "name": name, "size": size, "present": _size_ok(base / name, size),
             "required": required, "what": what, "sha256": sha.get(name) or sha.get(Path(name).name) or ""}
            for name, size in rows.items()]


def _hf(repo: str, revision: str, includes: list[str], local_dir: str) -> str:
    rev = f" --revision {revision}" if revision and revision != "main" else ""
    inc = "".join(f' --include "{item}"' for item in includes)
    return f"hf download {repo}{rev}{inc} --local-dir {local_dir}"


def glm_entry(maya, key: str, tier: str, setup_id: str, folder: Path | None) -> dict:
    m = maya.glm_downloads().get(key) or {}
    shards = int(m.get("shards") or 0)
    names = [m["file"].format(i=i, n=shards) for i in range(1, shards + 1)] if m.get("file") else []
    sizes = m.get("bytes") or {}
    # repo の中のフォルダ。Maya 本体は Derisked だけ "folder": ""（ファイルが repo の直下）と宣言する。
    # 以前は空を「無い」と読み、手元のフォルダ名（key）を repo の中の道へ付けて、存在しない
    # Maya-M-Derisked/…gguf を取りに行き 404 になった（2026-11-29 利用者）。手元のフォルダ名は key のまま。
    remote_sub = str(m["folder"]) if "folder" in m and m["folder"] is not None else key
    sub = remote_sub or key
    row = {"family": "glm", "setup_id": setup_id, "tier": tier, "quant": key,
           "size_gb": round(float(m.get("download_gb") or 0), 1), "memory_gb": round(float(m.get("download_gb") or 0)),
           "repo": m.get("repo", ""), "folder_name": "", "subfolder": sub}
    row["revision"] = str(m.get("revision") or "main")
    includes = [f"{remote_sub}/*"] if remote_sub else ["*.gguf"]
    row["hf"] = _hf(row["repo"], str(m.get("revision") or ""), includes, "<フォルダ>")
    if folder is not None:
        d = folder if folder.name == sub else folder / sub
        row["model_dir"] = str(d)
        # ダウンロードの --local-dir（リポジトリの中の相対パスがこの下にそのまま並ぶ）。
        # repo の直下にファイルがあるとき（remote_sub が空）は、モデルのフォルダそのものが repo の根。
        row["repo_root"] = str(d if not remote_sub else d.parent)
        sha = m.get("sha256") if isinstance(m.get("sha256"), dict) else {}
        row["files"] = _files(d, {n: sizes.get(n) for n in names}, what="model", sha=sha)
        vision = m.get("vision") or {}
        if vision:
            vd = d / vision.get("folder", "vision")
            row["files"] += _files(vd, {vision[k]: None for k in ("mmproj", "vocab") if vision.get(k)},
                                   required=False, what="vision")
        row["hf"] = _hf(row["repo"], str(m.get("revision") or ""), includes, row["repo_root"])
    return row


def ds4_1214_entry(maya, key: str, tier: str, setup_id: str, folder: Path | None) -> dict:
    """1214 の UD は本体以外を Maya の別 revision から取得。Unsloth の表は使わない。"""
    manifest = json.loads(maya.DS4_1214_MANIFEST.read_text(encoding="utf-8"))
    sub = maya.DS4_QUANTS[key]
    ud = key.startswith("1214-gguf-")
    source = manifest["unsloth"] if ud else manifest
    quant = source["quants"][sub]
    side = source["side"] if ud else manifest
    name = source["repo"].split("/")[-1]
    files = []

    def add(origin: dict, section: dict, what: str) -> None:
        for remote, (size, digest) in section["files"].items():
            if what == "model" and ud and remote == quant["table"]:
                continue
            local = Path(remote)
            if what == "tables":
                local = Path("Engram-Q6_K") / local.name
            if local.is_absolute() or ".." in local.parts or not origin["revision"] or not digest:
                raise ValueError("Invalid DeepSeek 1214 manifest")
            files.append({"name": local.name, "remote": remote, "size": size, "sha256": digest,
                          "repo": origin["repo"], "revision": origin["revision"], "what": what,
                          "required": what in ("model", "tables"), "download": True})
            if folder is not None:
                files[-1].update(path=str(folder / local), present=_size_ok(folder / local, size))

    add(source, quant, "model")
    if ud:
        add(side, side["tables"], "tables")
    add(side, side["drafter"] if ud else quant["drafter"], "drafter")
    add(side, side["vision"], "vision")
    row = {"family": "deepseek", "setup_id": setup_id, "tier": tier, "quant": sub,
           "revision": source["revision"], "repo": source["repo"], "folder_name": name, "subfolder": sub,
           "size_gb": round(sum(f["size"] for f in files) / 1e9, 1), "memory_gb": quant["memory_gb"],
           "published": True, "hf": ""}
    if folder is not None:
        row.update(model_dir=str(folder / sub), models_dir=str(folder.parent), repo_root=str(folder), files=files)
        if folder.name != name:
            row["folder_error"] = f"DeepSeek 1214 はフォルダ名を {name} にしてください"
    return row


def ds4_entry(maya, key: str, tier: str, setup_id: str, folder: Path | None) -> dict:
    if key.startswith("1214-"):
        return ds4_1214_entry(maya, key, tier, setup_id, folder)
    m = _quiet(maya.ds4_gguf_model, key) or {}
    man = json.loads(maya.DS4_GGUF_MANIFEST.read_text(encoding="utf-8"))
    my = man.get("maya") or {}
    sub = maya.DS4_QUANTS[key]
    repo_folder = f"{maya.DS4}-Maya-GGUF"
    own = _quiet(maya.ds4_quant_drafter, key)
    eg = (man.get("abliterated") or {}).get("engram") or {}
    table_names = [Path(n).name for n in (eg.get("from") or {}).get(sub, [])]
    tier_files = maya.ds4_tier_files(my, sub)
    tables = {Path(k).name: v[0] for k, v in tier_files.items() if Path(k).name in table_names}
    includes = [f"{sub}/*"] + ([f"dspark/{Path(own['json']).stem}*"] if own else [])
    size = sum((m.get("files") or {}).values()) + sum(tables.values()) + sum((own or {}).get("files", {}).values())
    raw = ((my.get("quants") or {}).get(sub) or {})
    sha = {Path(k).name: v[1] for k, v in (raw.get("files") or {}).items() if isinstance(v, list) and len(v) > 1}
    sha.update({Path(k).name: v[1] for k, v in tier_files.items() if isinstance(v, list) and len(v) > 1})
    sha.update({Path(k).name: v[1] for k, v in ((raw.get("drafter") or {}).get("files") or {}).items()
                if isinstance(v, list) and len(v) > 1})
    row = {"family": "deepseek", "setup_id": setup_id, "tier": tier, "quant": sub, "revision": my.get("revision", ""),
           "size_gb": round(size / 1e9, 1) if size else 0.0,
           "memory_gb": round(float(_quiet(maya.ds4_memory_gb, key) or 0)),
           "published": bool(m), "repo": my.get("repo", ""), "folder_name": repo_folder, "subfolder": sub,
           "hf": _hf(my.get("repo", ""), my.get("revision", ""), includes, f"<フォルダ>/{repo_folder}")}
    if folder is not None:
        d = folder / sub
        row["model_dir"] = str(d)
        row["models_dir"] = str(folder.parent)
        row["repo_root"] = str(folder)
        row["files"] = _files(d, dict(m.get("files") or {}), what="model", sha=sha)
        row["files"] += _files(d, tables, what="tables", sha=sha)
        if own:
            row["files"] += _files(folder / "dspark", dict(own["files"]), required=False, what="drafter", sha=sha)
        row["hf"] = _hf(my.get("repo", ""), my.get("revision", ""), includes, str(folder))
        if folder.name != repo_folder:
            row["folder_error"] = f"DeepSeek はフォルダ名を {repo_folder} にしてください（Maya の n-gram 表をそこから読みます）"
    return row


def mm3_entry(maya, key: str, tier: str, setup_id: str, folder: Path | None) -> dict:
    man = json.loads((maya.ROOT / "tools" / "mm3" / "download_gguf.json").read_text(encoding="utf-8"))
    name = maya.MM3_QUANTS[key]
    q = (man.get("quants") or {}).get(name) or {}
    files = {k: v[0] for k, v in (q.get("files") or {}).items()}
    sha = {Path(k).name: v[1] for k, v in (q.get("files") or {}).items() if isinstance(v, list) and len(v) > 1}
    sub = Path(next(iter(files))).parent.name if files else tier
    row = {"family": "minimax", "setup_id": setup_id, "tier": tier, "quant": name,
           "size_gb": round(sum(files.values()) / 1e9, 1), "memory_gb": int(q.get("memory_gb") or 0),
           "published": bool(files), "repo": man.get("repo", ""), "folder_name": "", "subfolder": sub,
           "revision": man.get("revision", ""),
           "hf": _hf(man.get("repo", ""), man.get("revision", ""), [f"{sub}/*"], "<フォルダ>")}
    if folder is not None:
        d = folder / sub
        row["model_dir"] = str(d)
        row["models_dir"] = str(folder.parent)
        row["repo_root"] = str(folder)
        row["files"] = _files(d, {Path(k).name: v for k, v in files.items()}, what="model", sha=sha)
        row["hf"] = _hf(man.get("repo", ""), man.get("revision", ""), [f"{sub}/*"], str(folder))
    return row


def hy4_entry(maya, key: str, tier: str, setup_id: str, folder: Path | None) -> dict:
    """Hy4-Flash（Tencent、エンジン maya-hy4）: tools/hy4/download.json（maya.HY4_MANIFEST）から読む。
    Maya 本体 maya.py の hy4_entry と同じ見方: 各サイズ 2 シャード（00001 = モデル本体、00002 = n-gram
    表）。n-gram 表は全サイズで同じ 1 ファイルで XS のフォルダに在る。S・M・L の setup はそれを
    本体の hy4_places（--models-dir 直下の正式名フォルダ Hy4-Flash-Maya-* か、登録済み Hy4 の
    config の model_dir）から hard-link する — hf download が作る <folder>/Maya-XS を拾うには、XS を
    先に登録しておく（その config の model_dir が XS のフォルダ）が最短。mmproj（画像、全サイズ共通）も
    XS のフォルダに在り、本体はモデル自身のフォルダの mmproj を 1 個見つけて使う: S・M・L では手で置く。
    Tencent 自身の Q4_K_M（others）は QUANTS に載らないので出さない。"""
    man = json.loads(maya.HY4_MANIFEST.read_text(encoding="utf-8"))
    q = (man.get("quants") or {}).get(maya.HY4_QUANTS.get(key, key)) or {}
    trunk = {k: v for k, v in (q.get("files") or {}).items()}
    ngram = next(iter((man.get("ngram") or {}).items()), ("", [0, ""]))
    mmproj = next(iter((man.get("vision") or {}).items()), ("", [0, ""]))
    sub = Path(next(iter(trunk), "")).parent.name or tier
    includes = [f"{sub}/*"] + [ngram[0]] * bool(ngram[0] and sub != Path(ngram[0]).parent.name)
    values = list(trunk.values()) + ([ngram[1]] if ngram[0] else [])
    row = {"family": "hy4", "setup_id": setup_id, "tier": tier, "quant": key,
           "size_gb": round(sum(v[0] for v in values) / 1e9, 1), "memory_gb": int(q.get("memory_gb") or 0),
           "ngram_gb": round(ngram[1][0] / 1e9, 1) if ngram[0] else 0.0,
           "published": bool(trunk and ngram[0] and man.get("revision")
                             and all(isinstance(v, list) and len(v) == 2 and v[0] and v[1] for v in values)),
           "repo": man.get("repo", ""), "folder_name": "", "subfolder": sub, "revision": man.get("revision", ""),
           "hf": _hf(man.get("repo", ""), man.get("revision", ""), includes, "<フォルダ>")}
    if folder is not None:
        row["model_dir"] = str(folder / sub)
        row["models_dir"] = str(folder)
        row["repo_root"] = str(folder)
        row["files"] = _files(folder / sub, {Path(k).name: v[0] for k, v in trunk.items()},
                              what="model", sha={Path(k).name: v[1] for k, v in trunk.items()})
        if ngram[0]:      # 全サイズで同じ 1 ファイル（XS のフォルダに置く）
            row["files"] += _files(folder / Path(ngram[0]).parent, {Path(ngram[0]).name: ngram[1][0]},
                                   what="tables", sha={Path(ngram[0]).name: ngram[1][1]})
        if mmproj[0]:     # 画像の部品（全サイズ共通、XS のフォルダ。無ければテキストだけで登録）
            row["files"] += _files(folder / Path(mmproj[0]).parent, {Path(mmproj[0]).name: mmproj[1][0]},
                                   required=False, what="vision", sha={Path(mmproj[0]).name: mmproj[1][1]})
        row["hf"] = _hf(man.get("repo", ""), man.get("revision", ""), includes, str(folder))
    return row


def _read(maya, *parts: str) -> dict:
    return json.loads((Path(maya.ROOT).joinpath(*parts)).read_text(encoding="utf-8"))


def _flat_row(maya, family: str, key: str, tier: str, setup_id: str, folder: Path | None, *, sub: str, man: dict,
              files: dict, memory_gb: float, model_key: str, ngram: str = "", extra: list[tuple] | None = None) -> dict:
    """モデルのファイルが 1 つのフォルダの直下に並ぶ系列（qwen・ik2・ling）の行。

    Maya 本体の setup はこの系列の --model-dir を「GGUF の入ったフォルダ」として読む（hy4・glm のような
    <量子化>/ の入れ子ではない）。画面で選ぶのは GLM と同じく親のフォルダで、その下の `sub`（Maya の
    既定のフォルダ名）を使う。選んだフォルダ自身が `sub` という名前ならそこを使う。
    files: {repo の中の道: [大きさ, sha256]}。道はフォルダ付きでもよく、手元ではファイル名だけで並べる
    （repo の道は "remote" に残す。取得はその道で行う）。extra: 任意の部品 [(what, repo の道, [大きさ, sha], required)]。"""
    sha = {Path(k).name: v[1] for k, v in files.items() if isinstance(v, list) and len(v) > 1}
    revision = str(man.get("revision") or "")
    repo = str(man.get("repo") or "")
    values = list(files.values())
    row = {"family": family, "setup_id": setup_id, "tier": tier, "quant": key,
           "size_gb": round(sum(v[0] for v in values) / 1e9, 1), "memory_gb": int(round(memory_gb)),
           "published": bool(files and revision and repo and all(isinstance(v, list) and len(v) == 2 and v[0] and v[1]
                                                                    for v in values)),
           "repo": repo, "folder_name": "", "subfolder": sub, "revision": revision, "license": str(man.get("license") or "")}
    includes = list(files)
    row["hf"] = _hf(repo, revision, includes, "<フォルダ>/" + sub)
    defaults = getattr(getattr(maya, "Q", None), "MODEL_DEFAULTS", {}).get(model_key)
    row["thinking"] = {"levels": THINKING_LEVELS.get(family, []),
                       "default": defaults[1] if defaults else "",
                       "sampling": dict(defaults[0]) if defaults else {}}
    if folder is not None:
        d = folder if folder.name == sub else folder / sub
        row["model_dir"] = str(d)
        row["models_dir"] = str(folder if d != folder else folder.parent)
        row["repo_root"] = str(d)
        row["files"] = [{**f, "remote": rel} for rel, f in zip(
            files, _files(d, {Path(k).name: v[0] for k, v in files.items()}, what="model", sha=sha))]
        if ngram:
            for f in row["files"]:
                if f["name"] == ngram:
                    f["what"] = "tables"
        for what, rel, meta, required in extra or []:
            row["files"] += [{**f, "remote": rel} for f in _files(
                d, {Path(rel).name: meta[0]}, required=required, what=what, sha={Path(rel).name: meta[1]})]
        row["hf"] = _hf(repo, revision, includes, str(d))
    return row


def qwen_entry(maya, key: str, tier: str, setup_id: str, folder: Path | None) -> dict:
    """Qwen-3.8-Flash-Next（エンジン maya の Qwen 経路）: tools/qwen/download.json（CYBER-FROST の Q5_K_M）と
    download_unsloth.json（unsloth の UD-IQ2_XS）から読む。UD は n-gram 表（3 つ目のシャード）と MTP の頭が
    別の repo にあるので、取得は目録のファイルを別の repo から取る形ではできない（multi_repo）。"""
    unsloth = key == "ud-iq2_xs"
    man = _read(maya, "tools", "qwen", "download_unsloth.json" if unsloth else "download.json")
    sources = man.get("sources") or {}
    files = {(f"{man['folder']}/{k}" if man.get("folder") and k not in sources else k): v
             for k, v in (man.get("files") or {}).items()}
    row = _flat_row(maya, "qwen", key, tier, setup_id, folder, sub=str(man.get("name") or ""), man=man, files=files,
                    memory_gb=float(man.get("memory_gb") or 0), model_key="qwen", ngram=str(man.get("ngram") or ""),
                    extra=[] if unsloth else [("vision", Path(next(iter((man.get("vision") or {}).get("files") or {}),
                                                                 "mmproj-F16.gguf")).name,
                                               next(iter(((man.get("vision") or {}).get("files") or {}).values()),
                                                    [0, ""]), False)])
    if unsloth:
        row["multi_repo"] = sorted({str(v.get("repo")) for v in sources.values() if v.get("repo")})
    if row.get("files"):
        # 別の repo から来るファイルの取得先は、その repo の中の道（folder 付き）で残す
        for f in row["files"]:
            if f["name"] in sources:
                f["remote"] = "/".join(x for x in (str(sources[f["name"]].get("folder") or ""), f["name"]) if x)
                f["source_repo"] = str(sources[f["name"]].get("repo") or "")
    return row


def ik2_entry(maya, key: str, tier: str, setup_id: str, folder: Path | None) -> dict:
    """Inkling 2（エンジン maya-ik2）: tools/ik2/download.json の Mini（先頭の 1 組）と small（本体・"sizes"）から読む。
    unsloth の UD-Q4_K_XL（"earlier"）は以前の setup の物で、今は出さない。メモリは Maya の ik2_fit の
    必要量（RAM と VRAM の合計の下限）。"""
    full = _read(maya, "tools", "ik2", "download.json")
    small = full.get("small") or {}
    if key == full.get("quant"):
        man, sub, model_key = full, "Inkling-2-Mini", "ik2-mini"
    else:
        man, sub, model_key = (small if key == small.get("quant") else (small.get("sizes") or {}).get(key) or {}),             "Inkling-2-Small", "ik2"
    vision = (small if sub.endswith("Small") else full).get("vision") or {}
    draft = (small if sub.endswith("Small") else full).get("drafter") or {}
    folder_in_repo = str(man.get("folder") or "")
    files = {(f"{folder_in_repo}/{k}" if folder_in_repo else k): v for k, v in (man.get("files") or {}).items()}
    fit = getattr(maya, "IK2F", None)
    fit_key = maya.Q.ik2_fit_size(key) if getattr(maya, "Q", None) and hasattr(maya.Q, "ik2_fit_size") else "mini"
    memory = float(fit.size(fit_key).get("min_total") or 0) if fit is not None else 0.0
    extra = []
    for what, sec, pick in (("vision", vision, next(iter((vision.get("files") or {}).items()), None)),
                            ("draft", draft, next(((n, v) for n, v in (draft.get("files") or {}).items()
                                                   if n == draft.get("default")), None))):
        if pick:   # 画像の部品・ドラフター: 任意（無ければ文字だけ・ドラフトなしで使える）。別の revision なのでこの取得では取らない
            extra.append((what, "/".join(x for x in (str(sec.get("folder") or ""), pick[0]) if x), pick[1], False))
    return _flat_row(maya, "ik2", key, tier, setup_id, folder, sub=sub, man=man, files=files, memory_gb=memory,
                     model_key=model_key, extra=extra)


def ling_entry(maya, key: str, tier: str, setup_id: str, folder: Path | None) -> dict:
    """Ling-3.2-air（エンジン maya-ling）: tools/ling/download.json の quants から読む。ファイルを載せていない
    サイズは published=False（選べない）。メモリは Maya の ling_fit（ファイルから）。"""
    man = _read(maya, "tools", "ling", "download.json")
    name = (getattr(maya, "LING_QUANTS", {}) or {}).get(key, "")
    q = (man.get("quants") or {}).get(name) or {}
    files = {k: v for k, v in (q.get("files") or {}).items()}
    fit = getattr(maya, "LINGF", None)
    memory = float(q.get("memory_gb") or 0)
    if not memory and fit is not None and files:
        memory = float(fit.quant_spec(name).get("memory_gb") or 0)
    vis = man.get("vision") or {}
    vfile = next(iter((vis.get("files") or {}).items()), None)
    return _flat_row(maya, "ling", key, tier, setup_id, folder, sub=str(man.get("name") or "Ling-3.2-air"), man=man,
                     files=files, memory_gb=memory, model_key="ling",
                     extra=[("vision", "/".join(x for x in (str(vis.get("folder") or ""), vfile[0]) if x), vfile[1], False)]
                     if vfile else [])


def qwen4moe_entry(maya, key: str, tier: str, setup_id: str, folder: Path | None) -> dict:
    """Qwen4-35B-A3B（エンジン maya-qwen4moe・Maya v1.2.0〜）: tools/qwen4/download.json から読む（2026-12-12）。

    - FITQ-4.0bpw（peasantsmith/Qwen4-35B-A3B-FITQ）: model.fitq 1 つに n-gram 表と MTP を内包。必要な
      ファイルは 1 repo だけなのでこの画面から取れる。Maya の推奨（recommended）。
    - GSQ-RCO（ISTA-DASLab）・UD（unsloth）: 本体の repo と、n-gram 表（Maya の peasantsmith/Qwen4-35B-A3B-Maya-GGUF の
      engram/）が別の repo にある → multi_repo（この取得では取れない。画面は押す前に理由を出す）。
    memory_gb は Maya の値（n-gram 表を除く、エンジンが置く分）。"""
    man = _read(maya, "tools", "qwen4", "download.json")
    want = key.casefold()
    fitq = next((q for n, q in ((man.get("fitq") or {}).get("quants") or {}).items() if n.casefold() == want), None)
    own = fitq if fitq is not None else next(
        (q for n, q in (man.get("quants") or {}).items() if n.casefold() == want), None)
    if own is None:
        raise ValueError(f"manifest に {key} がありません")
    group = man.get("fitq") or {} if fitq is not None else {}
    repo = str(group.get("repo") or own.get("repo") or man.get("repo") or "")
    revision = str(group.get("revision") or own.get("revision") or man.get("revision") or "")
    prefix = str(own.get("folder") or "")
    files = {(f"{prefix}/{k}" if prefix else k): v for k, v in (own.get("files") or {}).items()}
    sub = prefix or f"Qwen4-35B-A3B-{key.upper()}"
    row = _flat_row(maya, "qwen4moe", key, tier, setup_id, folder, sub=sub,
                    man={"revision": revision, "repo": repo, "license": man.get("license") or group.get("license") or ""},
                    files=files, memory_gb=float(own.get("memory_gb") or 0), model_key="qwen4moe",
                    ngram=str(own.get("ngram") or ""))
    if fitq is not None:
        row["recommended"] = True
    else:
        side = str((man.get("side") or {}).get("repo") or "")
        row["multi_repo"] = sorted({r for r in (repo, side) if r})
    return row


def nemochonk_entry(maya, key: str, tier: str, setup_id: str, folder: Path | None) -> dict:
    """Mistral 5 Nano（NemoChonk-Nano-95B-A7B-Preview・エンジン maya-nemochonk・Maya v1.2.23〜）: tools/nemochonk/download.json から読む。

    Maya-L（MXFP4＋BF16 の無劣化・60.0GB）・Maya-M（IQ3_S・45.9GB）・Maya-S（IQ2_M・38.6GB）。1 つの repo
    （peasantsmith/NemoChonk-Nano-95B-A7B-Preview-Maya-GGUF）に入っていて、ファイルは <Maya-S|M|L>/ の下。
    memory_gb は Maya 本体の nemochonk_entry と同じ（ファイルの合計 ÷ 1024³）。画像の部品（mmproj・3.34GB）は別の
    commit なので行に入れない（登録は --no-vision）。Maya の拒否抑制（ablate）は本体の設定の任意の切り替えで、この行は変えない。"""
    man = _read(maya, "tools", "nemochonk", "download.json")
    table = next((n for n in (man.get("quants") or {}) if n.casefold().endswith("-" + key.casefold())), None)
    own = (man.get("quants") or {}).get(table or "")
    if own is None:
        raise ValueError(f"manifest に {key} がありません")
    prefix = str(own.get("folder") or "")
    files = {(f"{prefix}/{k}" if prefix else k): v for k, v in (own.get("files") or {}).items()}
    memory = sum(v[0] for v in files.values() if isinstance(v, list) and v) / 1024 ** 3
    return _flat_row(maya, "nemochonk", key, tier, setup_id, folder, sub=prefix or tier,
                     man={"revision": man.get("revision"), "repo": man.get("repo"), "license": man.get("license") or ""},
                     files=files, memory_gb=memory, model_key="nemochonk")


# 目録に追加で出す行（maya_quants.QUANTS に無い系列・量子化）を、Maya 自身の manifest から数える。
# qwen・ik2 は Maya 本体の目録（QUANTS）に載らず、setup の id（--model）で指す系列。
def qwen4moe_quants(maya) -> list[tuple]:
    """Qwen4-35B-A3B の行（FITQ を先頭に、ISTA の GSQ-RCO 4 種、unsloth の UD-IQ4_XS・UD-Q4_K_XL）。
    Maya 本体の QUANTS に同じ setup id があれば main が重複を落とす。setup id は Maya の docs/QWEN4.md の表の綴り。"""
    try:
        man = _read(maya, "tools", "qwen4", "download.json")
    except (OSError, ValueError):
        return []
    rows = []
    for name in ((man.get("fitq") or {}).get("quants") or {}):
        rows.append(("qwen4moe", name.lower(), name, f"qwen4-{name.lower()}"))
    for name in (man.get("quants") or {}):
        if name.startswith("GSQ-RCO-") or name in ("UD-IQ4_XS", "UD-Q4_K_XL"):
            rows.append(("qwen4moe", name.lower(), name, f"qwen4-{name.lower()}"))
    return rows


def extra_quants(maya) -> list[tuple]:
    rows: list[tuple] = []
    for key, tier, sid in (("q5_k_m", "CYBER-FROST Q5_K_M", "cyber-frost-3.8-ps-q5_k_m"),
                           ("ud-iq2_xs", "unsloth UD-IQ2_XS", "qwen-ud-iq2_xs")):
        try:
            _read(maya, "tools", "qwen", "download_unsloth.json" if key == "ud-iq2_xs" else "download.json")
        except (OSError, ValueError):
            continue
        rows.append(("qwen", key, tier, sid))
    rows += qwen4moe_quants(maya)
    try:
        full = _read(maya, "tools", "ik2", "download.json")
    except (OSError, ValueError):
        return rows
    if full.get("quant"):
        rows.append(("ik2", full["quant"], f"Mini · {full.get('folder') or full['quant']}", f"inkling-2-mini-{full['quant']}"))
    small = full.get("small") or {}
    for key in [k for k in (small.get("quant"), *(small.get("sizes") or {})) if k]:
        man = small if key == small.get("quant") else small["sizes"][key]
        rows.append(("ik2", key, "Small · " + str(man.get("name") or key).removeprefix("Inkling-2-Small-"),
                     f"inkling-2-small-{key}"))
    return rows


def notes(family: str, row: dict) -> list[str]:
    """画面に出す系列ごとの違い（日本語）。値は Maya の manifest・MODEL_DEFAULTS から来た物だけ。"""
    out = []
    think = row.get("thinking") or {}
    if think.get("levels"):
        names = {"none": "なし", "low": "low", "medium": "medium", "high": "high", "max": "max", "xhigh": "xhigh"}
        out.append("思考の段階: " + "・".join(names.get(x, x) for x in think["levels"])
                   + (f"（既定 {think['default']}）" if think.get("default") else ""))
    sampling = think.get("sampling") or {}
    if sampling:
        out.append("サンプリング: " + "・".join(f"{k} {v}" for k, v in sampling.items()))
    if row.get("license"):
        out.append(f"ライセンス: {row['license']}")
    if family == "qwen":
        out.append("思考は常に有効（段階で深さだけ変わる）。エンジンは maya の Qwen 経路")
    elif family == "ik2":
        out.append("エンジン maya-ik2（NVIDIA か AMD RDNA 3 以降・Linux）。メモリは RAM と VRAM の合計の下限")
    elif family == "ling":
        out.append("エンジン maya-ling。置けないエキスパートは CPU が計算する")
    elif family == "nemochonk":
        out.append("エンジン maya-nemochonk（NVIDIA は Volta 以降・AMD・Intel Arc）。文脈は最大 1M・MTP の下書きは内蔵。"
                   "拒否の抑制（ablate）は Maya の設定で任意に入れる（既定は切）")
    if row.get("multi_repo"):
        out.append("ファイルが複数の repo にあるため、この画面から取得できません: " + "、".join(row["multi_repo"]))
    return out


def blockers(family: str) -> list[str]:
    """Things the setup would have to download (and so must not run without the owner's go-ahead)."""
    out = []
    if family == "deepseek":
        try:
            import tokenizers  # noqa: F401
        except ImportError:
            out.append("Maya の Python に tokenizers がありません（DeepSeek の pack に要ります）。"
                       "設定 → 機能と拡張 → Project Maya（R9700）の「更新」で入れてください")
    return out


MAKERS = {"glm": glm_entry, "deepseek": ds4_entry, "minimax": mm3_entry, "hy4": hy4_entry,
          "qwen": qwen_entry, "ik2": ik2_entry, "ling": ling_entry, "qwen4moe": qwen4moe_entry,
          "nemochonk": nemochonk_entry}


def ablate_probe(maya, key: str, candidate: str | None = None) -> dict:
    """Read Maya's own direction catalogue/checker, without setup or any network I/O."""
    directions = getattr(maya, "ABLATE_DIRECTIONS", {})
    if key not in directions:
        return {}
    model, repo = directions[key]
    name = model + "-refusal-direction.gguf"
    hub_name = getattr(maya, "ABLATE_HUB_NAMES", {}).get(key, name)
    if candidate is not None:
        why = maya.ablate_direction_check(Path(candidate), model)
        if why:
            return {"error": why}
        import gguf_reader as GR
        md = GR.GGUFFile(Path(candidate)).metadata
        return {"model": model, "fitted_on": md.get("maya.ablate.fitted_on")}
    return {"model": model, "repo": repo, "name": name, "hub_name": hub_name,
            "pin": maya.ablate_pin(key, hub_name)}


def main(argv: list[str]) -> int:
    engine = Path(argv[1]).resolve()
    direction_mode = len(argv) > 3 and argv[2] == "--ablate-direction"
    folder = Path(argv[2]).resolve() if not direction_mode and len(argv) > 2 and argv[2] not in ("", "-") else None
    sys.path.insert(0, str(engine))
    with contextlib.redirect_stdout(io.StringIO()):
        import maya  # type: ignore[import-not-found]
        from tools import maya_quants as Q  # type: ignore[import-not-found]
    if direction_mode:
        print(json.dumps(ablate_probe(maya, argv[3], argv[4] if len(argv) > 4 else None)))
        return 0
    rows = []
    unknown: list[str] = []
    build = {"maya": (engine / "build-hip" / "maya").is_file(),
             "maya-ds4": (engine / "build-hip" / "maya-ds4").is_file()}
    seen: set[str] = set()
    ud_order = {key: i for i, key in enumerate(getattr(maya, "DS4_1214_UD_LISTED", ()))}
    ud = sorted(getattr(Q, "DS4_1214_UD_QUANTS", ()), key=lambda q: ud_order.get(q[1], len(ud_order)))
    for family, key, tier, setup_id in [*Q.QUANTS, *ud, *extra_quants(maya)]:
        if setup_id in seen:
            continue                     # 本体の QUANTS と extra_quants の両方に出る行は 1 度だけ
        seen.add(setup_id)
        maker = MAKERS.get(family)
        if maker is None:
            if family not in unknown:   # 知らない系列は黙って落とさず、JSON に名前を残す（診断）
                unknown.append(family)
            continue
        try:
            row = maker(maya, key, tier, setup_id, folder)
        except Exception as exc:  # noqa: BLE001 - one damaged entry must not hide the others
            row = {"family": family, "setup_id": setup_id, "tier": tier, "quant": key, "error": str(exc)[:200]}
        row["model"] = FAMILY_LABEL.get(family, family)
        if family == "deepseek":
            row["model"] += "-1214" if key.startswith("1214-") else "-1017"
        row["blockers"] = blockers(family)
        if family in THINKING_LEVELS:
            row["notes"] = notes(family, row)
        if row.get("recommended"):       # Maya の推奨は同じ系列の先頭へ（画面の量子化の並びで最初に来る）
            at = next((i for i, r in enumerate(rows) if r.get("family") == family), len(rows))
            rows.insert(at, row)
        else:
            rows.append(row)
    print(json.dumps({"version": (engine / "VERSION").read_text(encoding="utf-8").strip()
                      if (engine / "VERSION").is_file() else "", "build": build, "quants": rows,
                      "unknown_families": unknown}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
