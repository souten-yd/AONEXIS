"""横断検索の評価（2026-12-02）: 同じ問い 15 件を「手元だけ」「Noesis だけ」「横断」で引き、正解の文書が上位 5 件に届く割合を測る（検索だけの物差し。LLM・埋め込み・外への通信は使わない）。

隔離: 環境変数 CONTROL_DECK_CONFIG を試験用の設定（data_dir が一時）にして流す。Noesis は検証用（別のポート・一時の NOESIS_DATA）で、--target-url・--token-file で渡す。本番へは触れない。
コーパス（合成）: 特許 12 件・規格 6 件・ニュース 8 件。出どころの分け方で「手元だけにある」「Noesis だけにある」「両方にある」文書を作り、横断が足りない側を補うかを見る。
- 両方: 特許 P01〜P08・規格 S01〜S04（手元へ入れてから noesis_docs_sync で Noesis へ送る＝送る道の実測も兼ねる）
- 手元だけ: 特許 P09・P10・規格 S05（送った後に手元へ足した）
- Noesis だけ: 特許 P11・P12・規格 S06（別の PC から入った想定。Noesis へ直接）／ニュース N01〜N08（Noesis のニュース DB）
使い方: env CONTROL_DECK_CONFIG=<試験用 config> .venv/bin/python -m tests.federated_eval（backend で。app の外に置く: 入口の外から DB へ書く所を app の中に作らない試験のため） --target-url URL --token-file F --out result.json
"""
from __future__ import annotations

import argparse
import json
import statistics
from pathlib import Path

from app.knowledge import documents, federated, noesis_docs_sync as nds, noesis_migrate as nm, noesis_tools, store
from app.news import hub_link

K = 5
POLICY = {"v": 1, "protected": False, "sensitivity": "public", "ai_use": "allowed", "store_fulltext": True, "kind": "public_source", "shard": "patents", "decided_by": "intake"}

# (id, 番号, 題名, 出願人, 課題, 解決手段, 大分類, 場所)  場所: both / local / noesis
PATENTS = [
    ("P01", "US6285999B1", "リンク解析による文書順位付け方法", ["Stanford 大学"], "検索結果の順位が文書内の語の数だけで決まり、質の低いページが上位に来る", "他のページから張られたリンクの数と質を再帰的に集計して重要度を求める", "G", "both"),
    ("P02", "US7100001B2", "電池セパレータの熱収縮抑制膜", ["Acme 電池"], "リチウム電池のセパレータが高温で収縮して内部短絡を起こす", "セラミック粒子を含む耐熱層をセパレータの表面に塗布する", "H", "both"),
    ("P03", "US7200002B2", "ドローンの自動着陸装置", ["Skyline Robotics"], "強風のなかでドローンが着陸の位置を外して機体を損傷する", "下向きのカメラで標識を追跡し風の向きに合わせて降下の経路を補正する", "B", "both"),
    ("P04", "US7300003B1", "全固体電池用の硫化物電解質", ["Acme 電池", "北斗化学"], "全固体電池の電解質のイオン伝導度が低く急速充電ができない", "硫化物系の結晶に塩素を置換して伝導度を高める", "H", "both"),
    ("P05", "US7400004B2", "音声認識の雑音抑制", ["Tokyo Voice"], "工場の騒音のなかで音声認識の誤りが増える", "マイクのアレイで騒音の方向を推定して打ち消す", "G", "both"),
    ("P06", "US7500005B1", "3D プリンタの積層欠陥の検出", ["Layerline"], "積層造形で内部の空洞が出力後まで見つからない", "造形中に熱画像を撮って温度の異常な層を検出して停止する", "B", "both"),
    ("P07", "US7600006B2", "車載ライダーの干渉低減", ["Skyline Robotics", "Nova 自動車"], "複数の車のライダーが互いに干渉して距離の測定を誤る", "発光のパルスの間隔を車ごとに乱数で変える", "G", "both"),
    ("P08", "US7700007B1", "風力発電のブレードの氷結検知", ["北斗化学"], "寒冷地で風車の羽根に氷が付いて発電が落ち安全が損なわれる", "羽根の振動の周波数の変化から氷の質量を推定する", "F", "both"),
    ("P09", "US7800008B2", "太陽電池の汚れの自動洗浄", ["Helio 工業"], "砂漠の太陽電池パネルに砂が積もって発電量が落ちる", "静電気で砂を浮かせて羽根のないブラシで掃き出す", "H", "local"),
    ("P10", "US7900009B1", "ロボットアームの衝突回避", ["Skyline Robotics"], "人の近くで動くロボットアームが突然の接触で人を傷つける", "静電容量のセンサで接近を検知して速度を段階的に落とす", "B", "local"),
    ("P11", "US9100011B2", "水素タンクの漏れ検知", ["Nova 自動車"], "水素の燃料タンクの微小な漏れが無臭で気付きにくい", "タンクの外殻に水素に反応する薄膜を貼り色の変化で漏れを知らせる", "F", "noesis"),
    ("P12", "US9200012B1", "医療画像の圧縮と復元", ["Tokyo Voice", "青葉医療"], "医療画像を高い圧縮率で保存すると診断に要る細部が失われる", "病変の候補の領域だけを低い圧縮率で保ち周辺を強く圧縮する", "G", "noesis"),
]
# (id, 番号, 題名, 発行, 適用範囲, 場所)
STANDARDS = [
    ("S01", "AC 20-115D", "機上ソフトウェアの承認", "FAA", "航空機に搭載するソフトウェアの開発の保証に関する適用範囲を定め承認の手順を示す", "both"),
    ("S02", "AC 25.1309-1B", "大型機のシステムの安全性の評価", "FAA", "大型の輸送機のシステムの故障が安全に与える影響を評価する手法の適用範囲", "both"),
    ("S03", "FAA Order 8110.4C", "型式証明の手続", "FAA", "航空機の型式証明の申請と審査の流れの適用範囲を定める", "both"),
    ("S04", "MIL-STD-810H", "環境工学の試験方法", "DoD", "軍用装備品の温度・湿度・振動などの環境に対する耐性試験の適用範囲", "both"),
    ("S05", "AC 43.13-1B", "航空機の検査と修理の方法", "FAA", "航空機の機体の検査と修理に認められる標準的な方法の適用範囲", "local"),
    ("S06", "MIL-STD-461G", "電磁妨害の要求事項", "DoD", "電子機器が出す電磁妨害とその耐性の要求事項と測定の適用範囲", "noesis"),
]
# (id, 題名, 本文)
NEWS = [
    ("N01", "Acme 電池が全固体電池の量産計画を発表", "Acme 電池は硫化物系の全固体電池の量産を 2028 年に始めると発表した。急速充電の時間を大きく短縮できるという。"),
    ("N02", "北斗化学が新しいセパレータ材料を公開", "北斗化学はリチウム電池のセパレータ向けに耐熱性を高めた新材料を公開した。Acme 電池との共同開発の成果。"),
    ("N03", "Skyline Robotics がドローンの物流サービスを開始", "Skyline Robotics は自動着陸に対応したドローンによる配送サービスを東京で始めた。強風時の安全性が課題だった。"),
    ("N04", "FAA が機上ソフトウェアの承認の指針を改訂", "FAA は機上ソフトウェアの承認に関する指針を改訂し、モデルベースの開発の扱いを明確にした。"),
    ("N05", "車載ライダーの普及で電波の干渉が課題に", "Nova 自動車の新型車が車載ライダーを標準装備にし、複数の車の間の干渉への対策が注目されている。"),
    ("N06", "水素燃料の車が増え漏れの安全対策が議論に", "水素を燃料にする車の販売が増え、燃料タンクからの微小な漏れの検知方法をめぐって業界が議論している。"),
    ("N07", "医療画像の AI 診断に圧縮の影響を調べる研究", "青葉医療の研究チームは、画像の圧縮が AI による診断の精度に与える影響を調べた結果を発表した。"),
    ("N08", "寒冷地の風力発電で羽根の氷結が相次ぐ", "北海道の風力発電所で冬に羽根の氷結による停止が相次いだ。北斗化学が振動による検知の実証を進める。"),
]
# (種類, 問い, 正解の文書の id の一覧)  正解のどれかが上位に入れば当たり。再現率は正解のうち上位に入った割合
QUESTIONS = [
    ("課題", "検索結果が語の数だけで決まり質の低いページが上位に来る問題を解く特許", ["P01"]),
    ("課題", "砂漠の太陽電池に砂が積もって発電量が落ちる課題", ["P09"]),
    ("課題", "水素の燃料タンクの漏れが無臭で気付きにくい問題", ["P11"]),
    ("課題", "強風でドローンが着陸の位置を外して損傷する課題", ["P03"]),
    ("解決手段", "セラミック粒子の耐熱層をセパレータに塗って熱収縮を抑える方法", ["P02"]),
    ("解決手段", "静電容量のセンサで人の接近を検知してロボットアームの速度を落とす", ["P10"]),
    ("解決手段", "病変の候補の領域だけ低い圧縮率で保ち周辺を強く圧縮する", ["P12"]),
    ("出願人", "Acme 電池が出願した特許", ["P02", "P04"]),
    ("出願人", "青葉医療が出願人に入っている特許", ["P12"]),
    ("規格の番号", "AC 20-115D", ["S01"]),
    ("規格の番号", "MIL-STD-461G", ["S06"]),
    ("規格の適用範囲", "大型の輸送機のシステムの故障が安全に与える影響を評価する規格", ["S02"]),
    ("規格の適用範囲", "航空機の機体の検査と修理に認められる標準的な方法", ["S05"]),
    ("ニュースと特許", "全固体電池の量産と急速充電", ["N01", "P04"]),
    ("ニュースと特許", "車載ライダーの干渉への対策", ["N05", "P07"]),
]


def _chunks(text: str):
    return [store.NewChunk(text=t) for t in text.split("\n") if t.strip()]


def build_local() -> dict[str, str]:
    """手元（ControlDeck の一時の DB）へ特許・規格を入れる。戻りは 題名 → 文書の id。両方の文書を入れて送ったあと、手元だけの文書を足す（run が呼ぶ）。"""
    from app.knowledge import intake

    if store.find_collection("patent-sources") is None:
        intake.create_collection("patent-sources", policy_kind="public_source", shard="patents", kind="patent", description="評価用")
    if store.find_collection("standards") is None:
        store.create_collection("standards", shard="standards", kind="standard", sensitivity="public", description="評価用")
    return {}


def add_patent(row) -> None:
    pid, number, title, assignees, problem, solution, section, _where = row
    text = f"{title}\n【課題】{problem}\n【解決手段】{solution}\n出願人 {'・'.join(assignees)} 公報番号 {number}"
    meta = {"policy": POLICY, "category": "patent", "pub_number": number, "assignees": assignees, "problem": problem, "solution": solution, "section": section,
            "summary": f"{title}。{problem}。{solution}。", "title": title}
    store.add_document("patent-sources", _chunks(text), title=title, ext_id=number, source="gpatents", sha256=pid + "v1", body=text, sensitivity="public", meta=meta)


def add_standard(row) -> None:
    sid, number, title, publisher, scope, _where = row
    text = f"{number} {title}\n適用範囲: {scope}\n発行: {publisher}"
    lic = {"publisher": publisher.lower(), "instrument": "us_gov_public", "storage": "shared_server", "ai_use": "allowed"}
    meta = {"policy": {**POLICY, "shard": "standards", "kind": "standard"}, "license": lic, "license_input": {"instrument": "us_gov_public", "distribution": "A"},
            "category": "standard", "publisher": publisher, "doc_number": number, "title": title, "scope": scope, "summary": f"{number} {title}。{scope}。"}
    store.add_document("standards", _chunks(text), title=f"{number} {title}", ext_id=number, source="faa" if publisher == "FAA" else "assist", sha256=sid + "v1", body=text,
                       sensitivity="public", meta=meta)


def post_noesis_only(target: nm.Target) -> None:
    """Noesis だけにある文書（別の PC から入った想定）を、入口 intake へ直接送る。"""
    for pid, number, title, assignees, problem, solution, section, where in PATENTS:
        if where != "noesis":
            continue
        text = f"{title}\n【課題】{problem}\n【解決手段】{solution}\n出願人 {'・'.join(assignees)} 公報番号 {number}"
        fields = {"pub_number": number, "assignees": assignees, "problem": problem, "solution": solution, "section": section, "summary": f"{title}。{problem}。{solution}。"}
        target.call("POST", "/knowledge/documents", json_body={"shard": "patents_public", "ident": number, "kind": "patent", "title": title, "url": "", "source": "gpatents",
                                                               "abstract": nm.abstract_of(fields, "patents"), "meta": {"controldeck": {"doc": fields, "origin": "other-pc"}}, "body": text,
                                                               "chunks": [{"text": t} for t in text.split("\n")], "policy": None})
    for sid, number, title, publisher, scope, where in STANDARDS:
        if where != "noesis":
            continue
        text = f"{number} {title}\n適用範囲: {scope}\n発行: {publisher}"
        fields = {"doc_number": number, "publisher": publisher, "scope": scope, "summary": f"{number} {title}。{scope}。"}
        target.call("POST", "/knowledge/documents", json_body={"shard": "standards_public", "ident": "std:" + number.replace(" ", ""), "kind": "standard", "title": f"{number} {title}", "url": "", "source": "faa",
                                                               "abstract": nm.abstract_of({**fields, "title": title}, "standards"), "meta": {"controldeck": {"doc": fields, "origin": "other-pc"}}, "body": text,
                                                               "chunks": [{"text": t} for t in text.split("\n")],
                                                               "policy": {"ai_use": "allowed", "store_fulltext": True, "basis": "us_gov_public（評価用）", "decision": {"by": "eval"}}})


def _gid_of_title(title: str) -> str:
    t = str(title)
    for pid, number, ptitle, *_ in PATENTS:
        if ptitle in t or number in t:
            return pid
    for sid, number, stitle, *_ in STANDARDS:
        if number in t:
            return sid
    for nid, ntitle, _b in NEWS:
        if ntitle[:12] in t:
            return nid
    return ""


def rank_local(q: str) -> list[str]:
    ranked = documents.search_documents(q, consumer="local", mode="fulltext", limit=K * 3, expand=False)
    return [g for g in dict.fromkeys(_gid_of_title(d["title"]) for d in ranked) if g]


def rank_noesis(q: str) -> list[str]:
    rows = federated.fetch_noesis(q, limit=K * 3)
    return [g for g in dict.fromkeys(_gid_of_title(r["title"]) for r in rows) if g]


def score(ranked: list[str], gold: list[str]) -> dict:
    top = ranked[:K]
    got = [g for g in gold if g in top]
    first = min((top.index(g) + 1 for g in gold if g in top), default=0)
    return {"hit": 1.0 if got else 0.0, "recall": len(got) / len(gold), "mrr": 1.0 / first if first else 0.0}


def run(target: nm.Target) -> dict:
    build_local()
    for row in PATENTS:
        if row[7] == "both":
            add_patent(row)
    for row in STANDARDS:
        if row[5] == "both":
            add_standard(row)
    sync = {d: nds.sync_domain(d, target=nm.Target(target.url, target.token, nm.domain_of(d).target), embed_model="") for d in ("patents", "standards")}
    for row in PATENTS:
        if row[7] == "local":
            add_patent(row)
    for row in STANDARDS:
        if row[5] == "local":
            add_standard(row)
    post_noesis_only(target)
    # 検証用の Noesis を引く道を、設定なしで検証用の宛先へ向ける（本番の設定・鍵は使わない）
    real_hub = noesis_tools._hub  # noqa: SLF001
    noesis_tools._hub = lambda method, path, *, source=None, **kw: hub_link.call(method, path, url=target.url, token=target.token, headers=noesis_tools.HEADERS,  # noqa: SLF001
                                                                                timeout=8.0, **{k: v for k, v in kw.items() if k in ("json_body", "params", "raw")})
    real_hub_route = noesis_tools.hub_route.read_other_groups
    noesis_tools.hub_route.read_other_groups = lambda *a, **k: []
    federated.enabled = lambda: True
    try:
        rows = []
        for kind, q, gold in QUESTIONS:
            r = {"kind": kind, "q": q, "gold": gold}
            for name, fn in (("local", rank_local), ("noesis", rank_noesis)):
                ranked = fn(q)
                r[name] = {**score(ranked, gold), "top": ranked[:K]}
            rows.append(r)
    finally:
        noesis_tools._hub = real_hub  # noqa: SLF001
        noesis_tools.hub_route.read_other_groups = real_hub_route
    out = {"questions": len(rows), "k": K, "sync": {d: {"selected": s.get("selected"), "written": s.get("written"), "skipped": s.get("skipped"), "retract": s.get("retract")} for d, s in sync.items()},
           "by_kind": {}, "all": {}}
    def agg(sel):
        return {n: {m: round(statistics.fmean(r[n][m] for r in sel), 3) for m in ("hit", "recall", "mrr")} for n in ("local", "noesis")}
    out["all"] = agg(rows)
    for k in dict.fromkeys(r["kind"] for r in rows):
        out["by_kind"][k] = {**agg([r for r in rows if r["kind"] == k]), "n": sum(1 for r in rows if r["kind"] == k)}
    out["rows"] = rows
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--target-url", required=True)
    ap.add_argument("--token-file", required=True)
    ap.add_argument("--out", default="")
    a = ap.parse_args(argv)
    res = run(nm.Target(a.target_url, nm.read_token(a.token_file), "patents_public"))
    text = json.dumps(res, ensure_ascii=False, indent=1)
    if a.out:
        Path(a.out).write_text(text, encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
