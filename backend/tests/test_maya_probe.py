"""maya_probe の Hy4-Flash の行（hy4_entry）: tools/hy4/download.json を catalog の形へ正しく写す。

目的: Models の Maya 登録画面に Hy4 の 4 サイズ（XS・S・M・L）を出し、n-gram テーブル（全サイズで
同じ 1 ファイル）と mmproj（画像）の在り処を Maya 本体（maya.py の hy4_entry・write_config_hy4）と
同じに保つこと。対応する登録の流れは test_maya_register.py の Hy4 の行で確かめる。

根拠: 2026-11-22 の依頼「Maya の設定に hy4 の対応を追加して」。Hy4 は mm3 と違い、trunk と n-gram
テーブルが別々（00001 と 00002 のシャード）で、テーブルが XS のフォルダ 1 か所にだけ在る
（S・M・L の setup が --models-dir から hard-link する）。この写し方が違うと、ファイルが在っても
「足りない」と出たり、登録が通っても setup がテーブルを見つけられない。
Maya 本体（v1.1.73、GitHub の mw00/project-maya）の maya.py の hy4_entry・hy4_model_step と
tools/hy4/download.json で確かめた見方。
"""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

from app.models_mgmt import maya_probe


def _engine(tmp_path: Path) -> SimpleNamespace:
    """Maya 本体（maya.py）の代わり: manifest の在処と名前の写像（HY4_QUANTS）だけを持つ。"""
    manifest = tmp_path / "tools" / "hy4" / "download.json"
    manifest.parent.mkdir(parents=True, exist_ok=True)
    manifest.write_text(json.dumps({
        "repo": "peasantsmith/Hy4-Flash-Maya-GGUF", "revision": "9d73294d",
        "license": "Tencent Hy License (LICENSE.hy4-flash)",
        "vision": {"Maya-XS/mmproj-Hy4-Flash-Maya-XS.gguf": [784524096, "vsha"]},
        "ngram": {"Maya-XS/Hy4-Flash-Maya-XS-IQ2_XXS-00002-of-00002.gguf": [63360616160, "nsha"]},
        "quants": {
            "Hy4-Flash-Maya-XS": {
                "memory_gb": 52, "for_gb": [56, 64],
                "files": {"Maya-XS/Hy4-Flash-Maya-XS-IQ2_XXS-00001-of-00002.gguf": [44786173984, "tsha"]}},
            "Hy4-Flash-Maya-S": {
                "memory_gb": 64, "for_gb": [68, 80],
                "files": {"Maya-S/Hy4-Flash-Maya-S-IQ2_S-00001-of-00002.gguf": [52970756096, "ssha"]}},
            "Hy4-Flash-Maya-M": {"memory_gb": 76, "files": {}},
        }}), encoding="utf-8")
    return SimpleNamespace(ROOT=tmp_path, HY4_MANIFEST=manifest,
                           HY4_QUANTS={"maya-xs": "Hy4-Flash-Maya-XS", "maya-s": "Hy4-Flash-Maya-S",
                                       "maya-m": "Hy4-Flash-Maya-M"})


def test_hy4_list_row_reads_the_manifest_sizes_and_memory(tmp_path):
    maya = _engine(tmp_path)
    row = maya_probe.hy4_entry(maya, "maya-xs", "Maya-XS", "hy4-flash-maya-xs", None)
    assert row["family"] == "hy4" and row["setup_id"] == "hy4-flash-maya-xs"
    assert row["tier"] == "Maya-XS" and row["quant"] == "maya-xs" and row["subfolder"] == "Maya-XS"
    # 大きさは trunk + n-gram 表（Maya-XS 44.8 GB + 63.4 GB）、メモリは manifest の memory_gb
    assert row["size_gb"] == 108.1 and row["memory_gb"] == 52
    assert row["ngram_gb"] == 63.4                    # 全サイズで同じ 1 ファイル（画面の説明にも出す）
    assert row["published"] is True and row["repo"] == "peasantsmith/Hy4-Flash-Maya-GGUF"
    assert row["revision"] == "9d73294d"
    # 自分で取得するときのコマンド: XS はフォルダ指定だけでテーブル・mmproj まで付いてくる
    assert '--include "Maya-XS/*"' in row["hf"] and "<フォルダ>" in row["hf"]
    # files の無いサイズ（未公開）は published=False: 選べる一覧に出ない
    assert maya_probe.hy4_entry(maya, "maya-m", "Maya-M", "hy4-flash-maya-m", None)["published"] is False


def test_hy4_xs_files_cover_trunk_ngram_and_mmproj_in_one_folder(tmp_path):
    maya = _engine(tmp_path)
    folder = tmp_path / "LLM"
    folder.mkdir()
    row = maya_probe.hy4_entry(maya, "maya-xs", "Maya-XS", "hy4-flash-maya-xs", folder)
    assert row["model_dir"] == str(folder / "Maya-XS") and row["models_dir"] == str(folder)
    files = {(f["name"], f["what"]): f for f in row["files"]}
    assert set(files) == {("Hy4-Flash-Maya-XS-IQ2_XXS-00001-of-00002.gguf", "model"),
                           ("Hy4-Flash-Maya-XS-IQ2_XXS-00002-of-00002.gguf", "tables"),
                           ("mmproj-Hy4-Flash-Maya-XS.gguf", "vision")}
    assert all(f["path"].startswith(str(folder / "Maya-XS")) for f in row["files"])
    assert files[("Hy4-Flash-Maya-XS-IQ2_XXS-00002-of-00002.gguf", "tables")]["required"] is True
    # 画像の部品は任意: 無くても登録できる（--no-vision で文字だけ）
    assert files[("mmproj-Hy4-Flash-Maya-XS.gguf", "vision")]["required"] is False
    assert not row["files"][0]["present"]            # 大きさで中身を確かめる（何も置いていない）


def test_hy4_bigger_sizes_keep_the_shared_ngram_and_mmproj_in_the_xs_folder(tmp_path):
    maya = _engine(tmp_path)
    folder = tmp_path / "LLM"
    folder.mkdir()
    row = maya_probe.hy4_entry(maya, "maya-s", "Maya-S", "hy4-flash-maya-s", folder)
    assert row["model_dir"] == str(folder / "Maya-S")
    # n-gram 表と mmproj は XS のフォルダに在る（S のフォルダではない）: そこから setup が hard-link する
    paths = {(f["name"], f["what"]): f["path"] for f in row["files"]}
    assert paths[("Hy4-Flash-Maya-S-IQ2_S-00001-of-00002.gguf", "model")] == str(folder / "Maya-S" / "Hy4-Flash-Maya-S-IQ2_S-00001-of-00002.gguf")
    assert paths[("Hy4-Flash-Maya-XS-IQ2_XXS-00002-of-00002.gguf", "tables")] == str(folder / "Maya-XS" / "Hy4-Flash-Maya-XS-IQ2_XXS-00002-of-00002.gguf")
    assert paths[("mmproj-Hy4-Flash-Maya-XS.gguf", "vision")] == str(folder / "Maya-XS" / "mmproj-Hy4-Flash-Maya-XS.gguf")
    # 自分で取得するときのコマンド: S のフォルダに加えて、テーブルを XS から取る
    assert '--include "Maya-S/*"' in row["hf"]
    assert '--include "Maya-XS/Hy4-Flash-Maya-XS-IQ2_XXS-00002-of-00002.gguf"' in row["hf"]


def test_glm_derisked_files_are_at_the_repo_root(tmp_path):
    """Maya-M-Derisked は repo の直下にファイルがある（Maya 本体の "folder": ""）。取得の道へ手元のフォルダ名を付けない。

    根拠: 2026-11-29 利用者の画面「Maya ダウンロード GLM-5.3-Flash · Maya-M-Derisked は失敗しました ダウンロード失敗 (404)」。
    空の folder を「無い」と読んで Maya-M-Derisked/…gguf を取りに行っていた。上流の repo
    （peasantsmith/GLM-5.3-Flash-Maya-M-Derisked-IQ2_S-GGUF）には Maya-M-Derisked/ という階層が無い（2026-11-29 に一覧で確認）。
    """
    names = [f"GLM-5.3-Flash-Maya-M-Derisked-IQ2_S-{i:05d}-of-00003.gguf" for i in (1, 2, 3)]
    maya = SimpleNamespace(glm_downloads=lambda: {
        "Maya-M-Derisked": {"repo": "peasantsmith/GLM-5.3-Flash-Maya-M-Derisked-IQ2_S-GGUF", "revision": "main",
                            "folder": "", "file": "GLM-5.3-Flash-Maya-M-Derisked-IQ2_S-{i:05d}-of-{n:05d}.gguf",
                            "shards": 3, "download_gb": 116.0, "bytes": {n: 10 for n in names}},
        "Maya-M": {"repo": "peasantsmith/GLM-5.3-Flash-Maya-GGUF", "revision": "main", "folder": "Maya-M",
                   "file": "GLM-5.3-Flash-Maya-M-IQ2_S-{i:05d}-of-{n:05d}.gguf", "shards": 3, "download_gb": 116.0}})
    row = maya_probe.glm_entry(maya, "Maya-M-Derisked", "Maya-M-Derisked", "glm-maya-m-derisked", tmp_path / "models")
    local = tmp_path / "models" / "Maya-M-Derisked"
    assert row["model_dir"] == str(local)                 # 手元のフォルダ名は区別のため残す
    assert row["repo_root"] == str(local), "repo の根はモデルのフォルダ。ここからの相対が repo の中の道になる"
    rels = [Path(f["path"]).relative_to(row["repo_root"]).as_posix() for f in row["files"]]
    assert rels == names, "repo の直下のファイル名そのもの（Maya-M-Derisked/ を付けない）"
    assert 'Maya-M-Derisked/*' not in row["hf"]
    # 通常の Maya-M は従来どおり repo の中の Maya-M/ から
    plain = maya_probe.glm_entry(maya, "Maya-M", "Maya-M", "glm-maya-m", tmp_path / "models")
    assert plain["repo_root"] == str(tmp_path / "models")
    assert Path(plain["files"][0]["path"]).relative_to(plain["repo_root"]).parts[0] == "Maya-M"


# ---- Maya v1.1.94 の新しい系列（qwen・ik2〔Inkling 2 Mini / Small〕・ling）。2026-12-05（#966 の調査）。
# 目的: Models の Maya 登録画面に出る系列を、決め打ちでなく Maya 自身の manifest から読む。根拠: v1.1.94 の
# maya_quants.QUANTS には ling だけが載り、qwen・ik2 は setup の --model（id）で指す系列で、系列を 4 つ決め打ちした
# 旧 probe には出なかった。以下の形は本番の Maya（v1.1.94）の tools/{qwen,ik2,ling}/download.json から写した。

def _new_engine(tmp_path: Path) -> SimpleNamespace:
    def put(rel: str, data: dict) -> None:
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data), encoding="utf-8")

    put("tools/qwen/download.json", {
        "name": "CYBER-FROST-3.8-PS", "repo": "peasantsmith/CYBER-FROST-3.8-PS-GUFF", "revision": "32867bb9",
        "license": "Qwen Community License 1.0", "memory_gb": 84,
        "files": {"CYBER-FROST-3.8-PS-GUFF-Q5_K_M.gguf": [112534603328, "qsha"]},
        "vision": {"repo": "unsloth/Qwen3.8-Flash-Next-GGUF", "files": {"mmproj-F16.gguf": [904004000, "vsha"]}}})
    put("tools/qwen/download_unsloth.json", {
        "name": "Qwen3.8-Flash-Next-UD-IQ2_XS", "repo": "unsloth/Qwen3.8-Flash-Next-GGUF", "revision": "d9620119",
        "folder": "UD-IQ2_XS", "license": "Qwen Community License 1.0", "memory_gb": 47,
        "files": {"UD-1.gguf": [10946618, "a"], "UD-2.gguf": [47021008288, "b"], "UD-3.gguf": [28800138432, "c"],
                  "mtp.gguf": [4137429120, "d"]},
        "ngram": "UD-3.gguf", "mtp": "mtp.gguf",
        "sources": {"UD-3.gguf": {"repo": "peasantsmith/CYBER-FROST-3.8-PS-GUFF", "revision": "b8069f8e",
                                   "folder": "Qwen3.8-Flash-Next-ngram"},
                    "mtp.gguf": {"repo": "unsloth/Qwen3.8-Flash-Next-GGUF", "revision": "d9620119", "folder": ""}}})
    put("tools/ik2/download.json", {
        "name": "Inkling-2-Mini-Maya-L-NVFP4", "quant": "maya-l", "repo": "peasantsmith/Inkling-2-Mini-Maya-GGUF",
        "revision": "f5bef914", "folder": "Maya-L", "license": "Apache 2.0",
        "files": {"Inkling-2-Mini-Maya-L-NVFP4.gguf": [17629759680, "msha"]}, "gguf": "Inkling-2-Mini-Maya-L-NVFP4.gguf",
        "vision": {"folder": "vision", "files": {"mmproj-Inkling-2-Mini-BF16.gguf": [641805760, "vsha"]}},
        "drafter": {"folder": "drafter", "files": {"dspark-Inkling-2-Mini-Q8_0.gguf": [402278560, "dsha"]},
                    "default": "dspark-Inkling-2-Mini-Q8_0.gguf"},
        "small": {
            "name": "Inkling-2-Small-IQ2_XXS-mix", "quant": "iq2_xxs-mix", "repo": "peasantsmith/Inkling-2-Small-GGUF",
            "revision": "929dc580", "folder": "", "license": "Apache 2.0",
            "files": {"Inkling-2-Small-IQ2_XXS-mix-00001-of-00002.gguf": [47e9, "s1"],
                      "Inkling-2-Small-IQ2_XXS-mix-00002-of-00002.gguf": [7e9, "s2"]},
            "vision": {"folder": "", "files": {"mmproj-Inkling-2-Small-F16.gguf": [658222560, "v2"]}},
            "drafter": {"folder": "", "files": {"Inkling-2-Small-MTP-BF16.gguf": [3423427936, "d2"]},
                        "default": "Inkling-2-Small-MTP-BF16.gguf"},
            "sizes": {"iq1_s-mix": {"name": "Inkling-2-Small-IQ1_S-mix", "repo": "peasantsmith/Inkling-2-Small-GGUF",
                                     "revision": "a2df5495", "folder": "", "license": "Apache 2.0",
                                     "files": {"Inkling-2-Small-IQ1_S-mix-00001-of-00001.gguf": [44e9, "q1"]}}}}})
    put("tools/ling/download.json", {
        "name": "Ling-3.2-air", "repo": "peasantsmith/Ling-3.2-air-Maya-GGUF", "revision": "eb1c0421", "license": "MIT",
        "vision": {"folder": "vision", "files": {"Ling-3.2-air-mmproj-BF16.gguf": [869332480, "lv"]}},
        "quants": {"Ling-3.2-air-Maya-S": {"files": {"Ling-3.2-air-Maya-S-IQ2_XXS.gguf": [36912008640, "ls"]}},
                   "Ling-3.2-air-Maya-M": {"files": {}}}})
    Q = SimpleNamespace(MODEL_DEFAULTS={"qwen": ({"temperature": 1.0, "top_p": 0.95, "top_k": 20}, "xhigh"),
                                        "ik2-mini": ({"temperature": 1.0, "top_p": 1.0}, "high"),
                                        "ik2": ({"temperature": 1.0, "top_p": 1.0}, "high"),
                                        "ling": ({"temperature": 1.0, "top_p": 0.95, "top_k": 20}, "high")},
                        ik2_fit_size=lambda key: {"maya-l": "mini", "iq2_xxs-mix": "small"}.get(key, "small-iq1s"))
    fit = SimpleNamespace(size=lambda k: {"mini": {"min_total": 24.0}, "small": {"min_total": 150.0},
                                          "small-iq1s": {"min_total": 130.0}}[k])
    ling_fit = SimpleNamespace(quant_spec=lambda name: {"memory_gb": 38.4})
    return SimpleNamespace(ROOT=tmp_path, Q=Q, IK2F=fit, LINGF=ling_fit,
                           LING_QUANTS={"maya-s": "Ling-3.2-air-Maya-S", "maya-m": "Ling-3.2-air-Maya-M"})


def test_extra_quants_come_from_the_manifests_not_a_fixed_list(tmp_path):
    maya = _new_engine(tmp_path)
    rows = {(f, k): (tier, sid) for f, k, tier, sid in maya_probe.extra_quants(maya)}
    assert rows[("ik2", "maya-l")] == ("Mini · Maya-L", "inkling-2-mini-maya-l")
    assert rows[("ik2", "iq2_xxs-mix")] == ("Small · IQ2_XXS-mix", "inkling-2-small-iq2_xxs-mix")
    assert rows[("ik2", "iq1_s-mix")][1] == "inkling-2-small-iq1_s-mix"          # "sizes" の行も拾う
    assert rows[("qwen", "ud-iq2_xs")][1] == "qwen-ud-iq2_xs"
    (tmp_path / "tools" / "ik2" / "download.json").unlink()                       # manifest が無ければその系列だけ消える
    assert {f for f, *_ in maya_probe.extra_quants(maya)} == {"qwen"}


def test_ik2_small_reads_memory_thinking_and_remote_paths(tmp_path):
    maya = _new_engine(tmp_path)
    folder = tmp_path / "LLM"
    folder.mkdir()
    row = maya_probe.ik2_entry(maya, "iq2_xxs-mix", "Small · IQ2_XXS-mix", "inkling-2-small-iq2_xxs-mix", folder)
    assert row["memory_gb"] == 150 and row["size_gb"] == 54.0 and row["published"] is True
    assert row["model_dir"] == str(folder / "Inkling-2-Small")           # 親のフォルダを選ぶと Maya 既定の名前の下
    assert row["thinking"] == {"levels": ["none", "low", "medium", "high", "max"], "default": "high",
                               "sampling": {"temperature": 1.0, "top_p": 1.0}}
    by = {f["name"]: f for f in row["files"]}
    assert by["Inkling-2-Small-IQ2_XXS-mix-00001-of-00002.gguf"]["required"] is True
    assert by["mmproj-Inkling-2-Small-F16.gguf"]["required"] is False       # 画像・ドラフトは任意（取得にも含めない）
    assert by["Inkling-2-Small-MTP-BF16.gguf"]["what"] == "draft"
    # 選んだフォルダ自身が Maya 既定の名前ならそこを使う
    own = folder / "Inkling-2-Small"
    assert maya_probe.ik2_entry(maya, "iq2_xxs-mix", "t", "i", own)["model_dir"] == str(own)
    # Mini は repo の中の Maya-L/ にあるが、手元は直下に並べる（remote が repo の道）
    mini = maya_probe.ik2_entry(maya, "maya-l", "Mini · Maya-L", "inkling-2-mini-maya-l", folder)
    assert mini["memory_gb"] == 24 and mini["files"][0]["remote"] == "Maya-L/Inkling-2-Mini-Maya-L-NVFP4.gguf"
    assert mini["files"][0]["path"] == str(folder / "Inkling-2-Mini" / "Inkling-2-Mini-Maya-L-NVFP4.gguf")


def test_qwen_unsloth_spans_repos_and_is_not_downloadable_here(tmp_path):
    maya = _new_engine(tmp_path)
    folder = tmp_path / "LLM"
    folder.mkdir()
    ud = maya_probe.qwen_entry(maya, "ud-iq2_xs", "unsloth UD-IQ2_XS", "qwen-ud-iq2_xs", folder)
    assert ud["multi_repo"] == ["peasantsmith/CYBER-FROST-3.8-PS-GUFF", "unsloth/Qwen3.8-Flash-Next-GGUF"]
    by = {f["name"]: f for f in ud["files"]}
    assert by["UD-1.gguf"]["remote"] == "UD-IQ2_XS/UD-1.gguf"
    assert by["UD-3.gguf"]["remote"] == "Qwen3.8-Flash-Next-ngram/UD-3.gguf" and by["UD-3.gguf"]["what"] == "tables"
    assert ud["memory_gb"] == 47 and ud["thinking"]["levels"] == ["low", "medium", "xhigh"]
    q5 = maya_probe.qwen_entry(maya, "q5_k_m", "CYBER-FROST Q5_K_M", "cyber-frost-3.8-ps-q5_k_m", None)
    assert "multi_repo" not in q5 and q5["memory_gb"] == 84 and q5["size_gb"] == 112.5


def test_ling_lists_only_sizes_with_files_and_takes_memory_from_maya(tmp_path):
    maya = _new_engine(tmp_path)
    s = maya_probe.ling_entry(maya, "maya-s", "Maya-S", "ling-3.2-air-maya-s", tmp_path)
    assert s["published"] is True and s["memory_gb"] == 38 and s["thinking"]["levels"] == ["none", "high"]
    assert maya_probe.ling_entry(maya, "maya-m", "Maya-M", "ling-3.2-air-maya-m", None)["published"] is False


def test_every_family_has_a_maker_and_the_new_ones_get_notes(tmp_path):
    assert {"glm", "deepseek", "minimax", "hy4", "qwen", "ik2", "ling", "qwen4moe", "nemochonk"} == set(maya_probe.MAKERS)
    maya = _new_engine(tmp_path)
    row = maya_probe.ik2_entry(maya, "maya-l", "Mini · Maya-L", "inkling-2-mini-maya-l", None)
    notes = maya_probe.notes("ik2", row)
    assert any("なし・low・medium・high・max（既定 high）" in n for n in notes)
    assert any("Apache 2.0" in n for n in notes)


# ---- Maya v1.2.0〜 の qwen4moe（Qwen4-35B-A3B）。2026-12-12。
# 目的: 新しい系列が unknown_families に落ちず、FITQ（Maya の推奨）が先頭に来て、別 repo にまたがる行が
# multi_repo になること。根拠: Maya の docs/QWEN4.md と tools/qwen4/download.json（値は本番の写し・
# sha256 は短縮）。FITQ は 1 repo、GSQ-RCO・UD は本体と n-gram 表が別 repo（peasantsmith/Qwen4-35B-A3B-Maya-GGUF）。

def _qwen4_engine(tmp_path: Path) -> SimpleNamespace:
    path = tmp_path / "tools" / "qwen4" / "download.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({
        "name": "Qwen4-35B-A3B", "repo": "unsloth/Qwen4-35B-A3B-GGUF", "revision": "85a51187", "license": "Apache 2.0",
        "side": {"repo": "peasantsmith/Qwen4-35B-A3B-Maya-GGUF"},
        "quants": {
            "UD-IQ4_XS": {"key": "ud-iq4_xs", "folder": "UD-IQ4_XS", "memory_gb": 20.9,
                          "files": {"Qwen4-35B-A3B-UD-IQ4_XS-00001-of-00002.gguf": [20516282464, "a"],
                                    "Qwen4-35B-A3B-UD-IQ4_XS-00002-of-00002.gguf": [11520258240, "b"]},
                          "ngram": "Qwen4-35B-A3B-UD-IQ4_XS-00002-of-00002.gguf"},
            "GSQ-RCO-IQ2_S": {"key": "gsq-rco-iq2_s", "repo": "ISTA-DASLab/Qwen4-35B-A3B-GSQ-RCO-GGUF",
                              "revision": "59927ab1", "folder": "", "memory_gb": 13.4,
                              "files": {"Qwen4-35B-A3B-GSQ-RCO-IQ2_S-00001-of-00002.gguf": [13386391840, "c"]}}},
        "fitq": {"repo": "peasantsmith/Qwen4-35B-A3B-FITQ", "revision": "8f084fb1", "quants": {
            "FITQ-4.0bpw": {"key": "fitq-4.0bpw", "folder": "Qwen4-35B-A3B-FITQ-4.0bpw", "memory_gb": 19.2,
                            "files": {"model.fitq": [30174578560, "d"], "config.json": [3831, "e"]},
                            "ngram": "model.fitq"}}}}), encoding="utf-8")
    return SimpleNamespace(ROOT=tmp_path)


def test_qwen4moe_rows_are_known_and_fitq_is_recommended_single_repo(tmp_path):
    maya = _qwen4_engine(tmp_path)
    quants = maya_probe.qwen4moe_quants(maya)
    assert [q[3] for q in quants] == ["qwen4-fitq-4.0bpw", "qwen4-ud-iq4_xs", "qwen4-gsq-rco-iq2_s"]
    assert maya_probe.MAKERS["qwen4moe"] is maya_probe.qwen4moe_entry          # unknown_families に落ちない
    fitq = maya_probe.qwen4moe_entry(maya, *quants[0][1:], None)
    assert fitq["recommended"] is True and "multi_repo" not in fitq
    assert fitq["repo"] == "peasantsmith/Qwen4-35B-A3B-FITQ" and fitq["published"] is True
    assert fitq["size_gb"] == 30.2 and fitq["memory_gb"] == 19


def test_qwen4moe_gguf_rows_span_repos_and_the_catalog_says_so(tmp_path):
    maya = _qwen4_engine(tmp_path)
    rows = {q[3]: maya_probe.qwen4moe_entry(maya, *q[1:], None) for q in maya_probe.qwen4moe_quants(maya)}
    assert rows["qwen4-ud-iq4_xs"]["multi_repo"] == ["peasantsmith/Qwen4-35B-A3B-Maya-GGUF", "unsloth/Qwen4-35B-A3B-GGUF"]
    assert rows["qwen4-gsq-rco-iq2_s"]["multi_repo"][0] == "ISTA-DASLab/Qwen4-35B-A3B-GSQ-RCO-GGUF"
    # 目録（runtime_catalog）では、複数 repo の行は押す前に取得できないと分かる
    from app.models_mgmt import runtime_catalog as rc
    reason = rc._maya_reason(rows["qwen4-ud-iq4_xs"])
    assert "複数の repo" in reason and rc._maya_reason(rows["qwen4-fitq-4.0bpw"]) == ""


def test_qwen4moe_without_manifest_adds_nothing(tmp_path):
    assert maya_probe.qwen4moe_quants(SimpleNamespace(ROOT=tmp_path)) == []        # Maya 1.1.x にはこの manifest が無い


# ---- Maya v1.2.23〜 の Mistral 5 Nano（NemoChonk-Nano-95B-A7B-Preview・maya-nemochonk）。2026-12-19。
# 目的: この系列が unknown_families に落ちず（Models の Maya の目録に Mistral が出る）、3 サイズの大きさ・メモリ・
# 取得先（1 つの repo の <Maya-S|M|L>/）が Maya 本体の manifest と同じになること。ファイルを持たないサイズは未公開。
# 根拠: 2026-12-19 利用者「最近出た mistral なども」。Maya v1.2.29 の tools/nemochonk/download.json（値は上流の写し・sha256 は短縮）
# と maya.py の nemochonk_entry（memory_gb = ファイルの合計 ÷ 1024³、download_gb = ÷ 1e9）。本番の 1.2.24 の probe では
# unknown_families に ["nemochonk"] が残っていた。
# 対象: file:backend/app/models_mgmt/maya_probe.py

def _nemochonk_engine(tmp_path: Path, *, with_files: bool = True) -> SimpleNamespace:
    manifest = tmp_path / "tools" / "nemochonk" / "download.json"
    manifest.parent.mkdir(parents=True, exist_ok=True)
    quants = {
        "NemoChonk-Nano-95B-A7B-Preview-Maya-S": {"folder": "Maya-S", "files": {
            "NemoChonk-Nano-95B-A7B-Preview-Maya-S-IQ2_M.gguf": [38628042176, "s"]}},
        "NemoChonk-Nano-95B-A7B-Preview-Maya-M": {"folder": "Maya-M", "files": {
            "NemoChonk-Nano-95B-A7B-Preview-Maya-M-IQ3_S-00001-of-00002.gguf": [44439694368, "m1"],
            "NemoChonk-Nano-95B-A7B-Preview-Maya-M-IQ3_S-00002-of-00002.gguf": [1486456320, "m2"]}},
        "NemoChonk-Nano-95B-A7B-Preview-Maya-L": {"folder": "Maya-L", "files": {
            "NemoChonk-Nano-95B-A7B-Preview-Maya-L-MXFP4-00001-of-00002.gguf": [44087605248, "l1"],
            "NemoChonk-Nano-95B-A7B-Preview-Maya-L-MXFP4-00002-of-00002.gguf": [15873604288, "l2"]}},
    }
    if not with_files:
        quants["NemoChonk-Nano-95B-A7B-Preview-Maya-S"]["files"] = {}
        quants["NemoChonk-Nano-95B-A7B-Preview-Maya-M"]["files"] = {}
    manifest.write_text(json.dumps({
        "repo": "peasantsmith/NemoChonk-Nano-95B-A7B-Preview-Maya-GGUF", "revision": "f8440a01",
        "license": "Mistral 5 Ecosystem Open-Weight License", "quants": quants}), encoding="utf-8")
    return SimpleNamespace(ROOT=tmp_path, Q=SimpleNamespace(MODEL_DEFAULTS={
        "nemochonk": ({"temperature": 1.0, "top_p": 1.0, "min_p": 0.005}, "high")}))


def test_nemochonk_rows_are_known_and_read_sizes_and_memory_like_maya(tmp_path):
    maya = _nemochonk_engine(tmp_path)
    assert maya_probe.MAKERS["nemochonk"] is maya_probe.nemochonk_entry      # unknown_families に落ちない
    assert maya_probe.FAMILY_LABEL["nemochonk"] == "Mistral 5 Nano"
    rows = {s: maya_probe.nemochonk_entry(maya, k, t, s, None) for k, t, s in (
        ("maya-s", "Maya-S", "nemochonk-maya-s"), ("maya-m", "Maya-M", "nemochonk-maya-m"),
        ("maya-l", "Maya-L", "nemochonk-maya-l"))}
    assert [rows[s]["size_gb"] for s in ("nemochonk-maya-s", "nemochonk-maya-m", "nemochonk-maya-l")] == [38.6, 45.9, 60.0]
    assert [rows[s]["memory_gb"] for s in ("nemochonk-maya-s", "nemochonk-maya-m", "nemochonk-maya-l")] == [36, 43, 56]
    assert all(r["published"] and r["repo"].endswith("NemoChonk-Nano-95B-A7B-Preview-Maya-GGUF") for r in rows.values())
    assert rows["nemochonk-maya-m"]["subfolder"] == "Maya-M" and '--include "Maya-M/' in rows["nemochonk-maya-m"]["hf"]
    assert rows["nemochonk-maya-l"]["thinking"]["levels"] == ["low", "high", "max"]
    assert rows["nemochonk-maya-l"]["thinking"]["default"] == "high"
    assert any("maya-nemochonk" in n for n in maya_probe.notes("nemochonk", rows["nemochonk-maya-l"]))


def test_nemochonk_sizes_without_files_are_not_published(tmp_path):
    """本番の Maya 1.2.24 は Maya-L の分だけ manifest にある。ファイルの無いサイズは「まだ公開されていません」。"""
    maya = _nemochonk_engine(tmp_path, with_files=False)
    assert maya_probe.nemochonk_entry(maya, "maya-s", "Maya-S", "nemochonk-maya-s", None)["published"] is False
    assert maya_probe.nemochonk_entry(maya, "maya-l", "Maya-L", "nemochonk-maya-l", None)["published"] is True
