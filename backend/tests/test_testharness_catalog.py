"""試験の目録（tools/testharness の catalog・catalogtool。`./deck.sh tests catalog|dupes|orphans|coverage`）の読み方・照合・重複・未記入。

目的: 試験の「目的・評価・対象」を docstring・JS のコメント・横の *.test.toml から読み、対象の実在の照合・機能ごとの試験の数・重複の候補・
未記入の一覧が、リポジトリ固有の設定（testharness.toml の [catalog]）だけで出る（ControlDeck 以外の見本でも動く）。
評価: 小さな見本のリポジトリで、(1) ラベルの続きの行まで読める (2) 実在しない feature・file の対象だけが orphans に出る (3) 宣言・推定の対応が数えられ
試験の無い機能が出る (4) 同じ対象で目的が近い組だけが重複の候補になる (5) 目的が無いものが未記入、ラベル無しの先頭の段落は「形式外」で数える
(6) ControlDeck の testharness.toml に [catalog] がある。
対象: feature:diagnostics, file:tools/testharness/**, file:testharness.toml
根拠: 2026-12-01 利用者「テストの目的と評価項目と対象を示して、あとで参照して重複なく統廃合を管理できるようにしたい」（T3）。
"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools" / "testharness"))

from testharness import catalog, catalogtool, cli, config  # noqa: E402

IDS = {"ids": {"feature": ["alpha", "beta", "gamma"], "route": ["r1"]},
       "inferred": {"feature:beta": ["tests/test_c.py"], "feature:gamma": ["tests/test_c.py"]}}


def _repo(tmp_path: Path) -> Path:
    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "test_a.py").write_text(
        '"""目的: 認証の期限切れで\n  セッションが失効することを守る\n評価: 期限後の要求が 401 になる\n対象: feature:alpha, feature:gone, route:r1, file:src/missing.py\n根拠: 2026-12-01\n"""\n'
        "def test_one():\n    pass\n")
    (tests / "test_b.py").write_text(
        '"""目的: 認証の期限切れでセッションが失効することを守る\n評価: 期限後の要求が 401 になる\n対象: feature:alpha\n"""\ndef test_two():\n    pass\n')
    (tests / "test_c.py").write_text('"""全く別の話。従来の書き方の先頭の段落。\n\n二つ目の段落。\n"""\ndef test_three():\n    pass\n')
    (tests / "test_d.py").write_text("def test_none():\n    pass\n")
    (tests / "page.spec.ts").write_text("/** 目的: 画面を守る\n * 対象: feature:beta\n */\ntest(`opens`, async () => {});\n")
    (tests / "page.test.toml").write_text('purpose = "横の説明が先"\ntargets = ["feature:beta"]\n')
    (tmp_path / "ids.py").write_text("import json\nprint(json.dumps(%r))\n" % IDS)
    (tmp_path / "testharness.toml").write_text(
        '[harness]\nrepo = "r"\n[suite.s]\ncommand = ["true"]\n[catalog]\ntests = ["tests/test_*.py", "tests/*.spec.ts"]\n'
        'ids_command = ["{python}", "ids.py"]\nsimilar = 0.5\n')
    return tmp_path


def test_reader_follows_a_label_into_its_continuation_lines(tmp_path):
    root = _repo(tmp_path)
    entry = catalog.read_catalog(root / "tests" / "test_a.py")[0]
    assert entry.purpose == "認証の期限切れで セッションが失効することを守る"
    assert entry.targets == ["feature:alpha", "feature:gone", "route:r1", "file:src/missing.py"]


def test_scan_reads_sidecar_first_and_counts_unfilled_and_informal(tmp_path):
    cfg = config.load(_repo(tmp_path) / "testharness.toml")
    files = {f.path: f for f in catalogtool.collect(cfg)}
    assert files["tests/page.spec.ts"].purpose == "横の説明が先" and files["tests/page.spec.ts"].tests == ["opens"]
    assert files["tests/test_c.py"].implicit and files["tests/test_c.py"].purpose.startswith("全く別の話")
    assert not files["tests/test_d.py"].filled
    s = catalogtool.summary(list(files.values()), {}, cfg.root)
    assert (s["files"], s["unfilled"], s["informal"]) == (5, 1, 1)


def test_orphans_report_only_targets_that_no_longer_exist(tmp_path):
    cfg = config.load(_repo(tmp_path) / "testharness.toml")
    files = catalogtool.collect(cfg)
    ids = catalogtool.load_ids(cfg, files)
    bad = {(p, t) for p, t, _ in catalogtool.orphans(cfg.root, files, ids)}
    assert bad == {("tests/test_a.py", "feature:gone"), ("tests/test_a.py", "file:src/missing.py")}
    assert catalogtool.orphans(cfg.root, files, {}) == [("tests/test_a.py", "file:src/missing.py", "ファイルが無い")]   # 一覧の無い kind は照合しない
    files[0].targets = ["対象の後に続いた説明の文" * 40]       # Linux の名前の上限（255 バイト）を超えても、落ちずに「無い」と数える
    assert catalogtool.orphans(cfg.root, files[:1], {}) == [(files[0].path, files[0].targets[0], "ファイルが無い")]


def test_coverage_counts_declared_and_inferred_and_finds_features_without_tests(tmp_path):
    cfg = config.load(_repo(tmp_path) / "testharness.toml")
    files = catalogtool.collect(cfg)
    rows = {r["id"]: r for r in catalogtool.coverage(files, catalogtool.load_ids(cfg, files))}
    assert len(rows["alpha"]["declared"]) == 2 and len(rows["beta"]["declared"]) == 1 and rows["beta"]["inferred"] == ["tests/test_c.py"]
    assert not rows["gamma"]["declared"] and rows["gamma"]["inferred"] == ["tests/test_c.py"]


def test_dupes_pairs_files_with_the_same_target_and_a_close_purpose_only(tmp_path):
    cfg = config.load(_repo(tmp_path) / "testharness.toml")
    files = catalogtool.collect(cfg)
    catalogtool.load_ids(cfg, files)
    pairs = catalogtool.dupes(files, 0.5)
    assert [(p["a"], p["b"]) for p in pairs] == [("tests/test_a.py", "tests/test_b.py")]
    assert "同じ対象" in " ".join(pairs[0]["reasons"]) and pairs[0]["score"] > 1.0


def test_cli_commands_run_from_the_toml_alone(tmp_path, capsys):
    toml = str(_repo(tmp_path) / "testharness.toml")
    assert cli.main(["--config", toml, "orphans", "--json"]) == 0
    assert {r["target"] for r in json.loads(capsys.readouterr().out)} == {"feature:gone", "file:src/missing.py"}
    assert cli.main(["--config", toml, "orphans", "--strict"]) == 1
    capsys.readouterr()
    assert cli.main(["--config", toml, "coverage", "--missing", "--json"]) == 0
    assert cli.main(["--config", toml, "catalog", "--unfilled"]) == 0
    out = capsys.readouterr().out
    assert "tests/test_d.py" in out and "tests/test_a.py" not in out.split("未記入 1")[-1]


def test_controldeck_toml_declares_the_catalog():
    cfg = config.load(ROOT / "testharness.toml")
    assert "backend/tests/test_*.py" in cfg.catalog.tests and cfg.catalog.ids_command


def test_diagnostics_shows_catalog_counts_only_as_numbers(admin_client):
    """目的: 診断の欄に目録の数（未記入・対象の消えた試験）が出る。要対応（ホーム）には出さない。"""
    data = admin_client.get("/api/v1/diagnostics/test-catalog").json()
    assert data["available"] is True and data["files"] > 100 and {"unfilled", "orphans"} <= set(data)
    notices = admin_client.get("/api/v1/home-notices").json()
    assert not any("目録" in str(n) or "catalog" in str(n) for n in notices.get("items", notices if isinstance(notices, list) else []))


def test_js_reader_reads_only_the_leading_line_comments(tmp_path):
    """目的: JS/TS の `//` は先頭のかたまりだけを目録に読む（試験の中のコメントが最後のラベルの続きにつながり、対象の照合が誤った・2026-12-02）。
    評価: 先頭の `// 目的:` は読み、試験の本文の中の `// 注意` は目的・対象に入らない。"""
    import sys

    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools" / "testharness"))
    from testharness import catalog

    spec = tmp_path / "x.spec.ts"
    spec.write_text("// 目的: 先頭の目的\n// 対象: feature:x\n\nimport { test } from 'p';\ntest('a', () => {\n  // 注意: 本文のコメント\n});\n", encoding="utf-8")
    [entry] = [e for e in catalog.read_js(spec) if e]
    text = repr(entry)
    assert "先頭の目的" in text and "本文のコメント" not in text
