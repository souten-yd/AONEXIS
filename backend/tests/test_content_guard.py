"""クラウド行きの要求の本文を、守るデータの指紋と照らして断る最後の関所（models_mgmt/content_guard.py）。

目的:
- 呼び出し側の機密の印（ヘッダ）が無くても、本文が守るデータ（patents の分野の非公開文書・standards・ai_use が local_only/prohibited・
  案件の請求項やヒアリング）の写しなら、cloud: への要求が 403 で止まる。公開の文書・無関係な文章は止まらない。
- 判定は「同じ文書の指紋が近くに K 個以上かたまって一致」。散らばった決まり文句の一致・各文書に共通の定型文では止まらない。
- 守るデータが変わったら指紋が作り直される。止めたときの監査に本文を残さない。

根拠: 2026-11-29 利用者「難しい守備方法じゃなくて効率的に効果的な防御方法を」「道は関所に集める」。印に頼る守りは、
印を付け忘れた道（新しい呼び出し・外部の API 利用）から漏れるため、ゲートウェイの出口で本文そのものを見る。
N・W・K・SPAN・DF_MAX の値は合成データでの誤検知・検知の測定で決めた（docs/ の報告・content_guard.py の冒頭）。
"""
from __future__ import annotations

import random

import httpx
import pytest

from app.knowledge import store as kstore
from app.models_mgmt import cloud, content_guard as cg, gateway

BODY = {"model": "cloud:openrouter/anthropic/claude-x"}


def _japanese(seed: int, chars: int) -> str:
    """互いに無関係な日本語風の文章（漢字を一様に選ぶ。決まり文句を含まない）。"""
    r = random.Random(seed)
    return "".join(chr(0x4E00 + r.randrange(2500)) if r.random() > 0.15 else "のをにがは" [r.randrange(5)] for _ in range(chars))


def _request(*texts: str) -> dict:
    return dict(BODY, messages=[{"role": "user", "content": t} for t in texts])


SECRET = _japanese(1, 600)


def test_fingerprint_survives_width_whitespace_and_punctuation_changes():
    index = cg.build_index([("standards:1", SECRET)])
    copied = SECRET[100:260].replace("の", "の ").replace("、", "")
    assert index.match(copied)[0] >= cg.K
    assert index.match(_japanese(2, 600))[0] == 0


def test_short_excerpt_below_the_window_is_not_a_match():
    """連続 N 文字に満たない抜き書き（語・短い句）は止めない。検索語や用語は日常に出る。"""
    index = cg.build_index([("case:1", SECRET)])
    assert index.match(SECRET[50:50 + cg.N - 1])[0] == 0


def test_scattered_phrase_matches_do_not_block():
    """別々の場所の短い一致を寄せ集めても、かたまっていなければ止めない（同じ分野の語彙・定型）。"""
    index = cg.build_index([("case:1", SECRET)])
    pieces = [SECRET[i:i + cg.N + 4] for i in (0, 150, 300, 450)]
    filler = _japanese(3, 400)
    assert index.match(filler.join([""] + pieces + [""]))[0] == 0


def test_boilerplate_in_many_documents_is_not_indexed():
    """DF_MAX 以上の文書に出る指紋は定型文として持たない（請求項の決まり文句での誤検知を避ける）。"""
    boiler = _japanese(9, 200)
    docs = [(f"standards:{i}", boiler + _japanese(100 + i, 300)) for i in range(cg.DF_MAX + 1)]
    index = cg.build_index(docs)
    assert index.match(boiler)[0] == 0
    assert index.match(docs[0][1][200:])[0] >= cg.K     # 文書ごとに固有の部分は残る


def test_request_text_reads_parts_and_tool_call_arguments():
    payload = {"messages": [{"role": "user", "content": [{"type": "text", "text": "A"}]},
                            {"role": "assistant", "tool_calls": [{"function": {"arguments": "B"}}]}]}
    assert {"A", "B"} <= set(cg.request_text(payload).split("\n"))


# ---- 守るデータの集め方（実際の知識ストア・案件）----

@pytest.fixture
def knowledge(monkeypatch):
    import shutil

    from app.config import data_dir

    for sub in ("knowledge", "rag"):
        shutil.rmtree(data_dir() / sub, ignore_errors=True)
    kstore._schema_ready.clear()
    cg.reset()
    yield
    cg.reset()


def _add(shard: str, name: str, text: str, **kw):
    kstore.create_collection(name, shard=shard, sensitivity=kw.pop("collection_sensitivity", "confidential"))
    kstore.add_document(name, [kstore.NewChunk(text)], body=text, title=name, **kw)


def test_collect_takes_only_protected_documents(knowledge):
    _add("patents", "idea-secret", _japanese(11, 400), sensitivity="confidential")
    _add("patents", "patent-sources", _japanese(12, 400), sensitivity="public")
    _add("standards", "std", _japanese(13, 400))
    _add("general", "local-only", _japanese(14, 400), ai_use="local_only")
    _add("general", "plain", _japanese(15, 400))
    refs = {ref.split(":")[0] for ref, _ in cg._knowledge_items()}
    texts = [t for _, t in cg._knowledge_items()]
    assert sorted(refs) == ["general", "patents", "standards"]
    assert len(texts) == 3                                       # patent-sources（公開）と plain は入らない
    assert _japanese(12, 400) not in texts and _japanese(15, 400) not in texts


def test_collect_takes_patent_cases(knowledge):
    from app.patents import store as pstore

    case = pstore.create_case("案件", {"problem": _japanese(21, 300), "solution": _japanese(22, 300)})
    pstore.save_claims(case["id"], _japanese(23, 300))
    text = dict(cg._case_items())[f"case:{case['id']}"]
    assert _japanese(21, 300) in text and _japanese(22, 300) in text and _japanese(23, 300) in text


def test_index_rebuilds_when_protected_data_changes(knowledge):
    import asyncio
    import time

    _add("standards", "std", _japanese(31, 500))
    index = asyncio.run(cg.ensure_ready())
    assert cg.inspect(_request(_japanese(32, 500)), index)[0] == 0
    _add("standards", "std2", _japanese(32, 500))        # 守るデータが増えた
    asyncio.run(cg.ensure_ready())                       # 変化を見て裏で作り直す
    deadline = time.time() + 10
    while cg._building.is_set() and time.time() < deadline:
        time.sleep(0.05)
    assert cg.inspect(_request(_japanese(32, 500)), cg._index)[0] >= cg.K


def test_public_fingerprints_keep_only_what_the_index_subtracts(knowledge):
    """公開側は守る側に出る指紋だけ持つ（全部溜めると本体のメモリが 2〜3 GB に膨らむ。2026-12-20 Mac）。結果は全部持つときと同じ。"""
    import numpy as np

    shared, own = _japanese(71, 400), _japanese(72, 400)
    _add("general", "papers", shared + _japanese(73, 400), sensitivity="public")
    items = [("patents:1", shared + own)]
    everything = np.unique(cg.fingerprint(shared + _japanese(73, 400)))
    kept = cg.public_fingerprints(cg.fingerprint(shared + own))
    assert 0 < len(kept) < len(everything)
    full, lean = cg.build_index(items, everything), cg.build_index(items, cg.public_fingerprints)
    assert len(full.hashes) and np.array_equal(full.hashes, lean.hashes)
    assert not len(cg.public_fingerprints(np.empty(0, dtype=np.uint64)))


def test_the_first_index_is_built_only_once(knowledge, monkeypatch):
    """起動時の裏の作成と最初の要求が重なっても、作るのは 1 回（2 回作るとメモリも待ち時間も倍になる）。"""
    import threading
    import time

    real, calls = cg.rebuild, []
    monkeypatch.setattr(cg, "rebuild", lambda: (calls.append(1), time.sleep(0.2), real())[-1])
    cg.reset()
    got = []
    threads = [threading.Thread(target=lambda: got.append(cg._build_first())) for _ in range(4)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert len(calls) == 1 and len(got) == 4 and all(index is got[0] for index in got)


# ---- ゲートウェイ（印なし・cloud:）----

@pytest.fixture
def cloud_store(monkeypatch, tmp_path):
    monkeypatch.setattr(cloud, "data_dir", lambda: tmp_path)
    cloud.save_provider("openrouter", {"api_key": "sk-or-v1-" + "x" * 20})
    cloud.save_provider("openrouter", {"enabled": True, "models": ["anthropic/claude-x"]})
    cloud.save_egress({"assistant": True, "opencode": True, "api": True})
    sent: list = []

    class Transport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request):
            sent.append(request)
            return httpx.Response(200, json={"choices": [{"message": {"content": "hi"}}], "usage": {}})

    real = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda *a, **k: real(*a, **dict(k, transport=Transport())))
    return sent


def _post(client, payload):
    headers = {"Authorization": f"Bearer {gateway.get_api_key(create=True)}", gateway.CLIENT_HEADER: "assistant"}
    return client.post("/api/v1/llm/v1/chat/completions", headers=headers, json=payload)


def test_gateway_blocks_a_copy_without_any_confidential_mark(knowledge, cloud_store, client, caplog):
    secret = _japanese(41, 500)
    _add("standards", "std", secret)
    with caplog.at_level("WARNING", logger="control_deck.audit"):
        blocked = _post(client, _request("次の文章を要約して", secret[120:300]))
    assert blocked.status_code == 403 and "守るデータ" in blocked.json()["detail"]
    assert cloud_store == []
    assert "protected_content_blocked" in caplog.text and secret[120:140] not in caplog.text
    ok = _post(client, _request("次の文章を要約して", _japanese(42, 500)))
    assert ok.status_code == 200 and len(cloud_store) == 1


def test_gateway_does_not_block_public_patent_documents(knowledge, cloud_store, client):
    public = _japanese(51, 500)
    _add("patents", "patent-sources", public, sensitivity="public")
    assert _post(client, _request(public[100:400])).status_code == 200


def test_gateway_refuses_cloud_when_the_index_cannot_be_built(knowledge, cloud_store, client, monkeypatch, caplog):
    """守るデータとの照合ができない（索引を作れない）ときは、クラウドへ通さない（fail-closed）。
    根拠: 利用者「新しいアイデアと規格は絶対に外に出してはいけない」（2026-11-29）。Claude のレビューで fail-open から変えた。"""
    from app.models_mgmt import content_guard

    def broken():
        raise RuntimeError("DB が壊れている")

    monkeypatch.setattr(content_guard, "_index", None)
    monkeypatch.setattr(content_guard, "rebuild", broken)
    with caplog.at_level("WARNING", logger="control_deck.audit"):
        r = _post(client, _request("こんにちは"))
    assert r.status_code == 503 and "照合" in r.json()["detail"]
    assert cloud_store == []
    assert "protected_content_unchecked" in caplog.text


def test_public_text_inside_protected_data_is_not_blocked(knowledge, cloud_store, client):
    """守るデータの中に公開の文書と同じ文章（論文・公報の引用、公開の論文を取り込んだ PDF）があっても、その公開の文章を
    送る要求は断らない。守るデータにしか無い文章は今までどおり断る。
    根拠: 2026-11-29 本番の写しで、公開の論文 30 件を誤って断った（案件・PDF が論文の文章を含んでいた）。Claude が見つけて
    公開の指紋の差し引きを足した。"""
    from app.models_mgmt import content_guard

    public = _japanese(61, 400)
    own = _japanese(62, 400)
    _add("general", "papers", public, sensitivity="public")
    _add("patents", "ideas", public + own)        # 公開の文章を引用した自分のアイデア
    content_guard.rebuild()                       # 起動時に裏で作り始めた索引と競らないよう、ここで作り直す
    assert _post(client, _request(public[50:250])).status_code == 200      # 公開の部分は通る
    assert _post(client, _request(own[50:250])).status_code == 403         # 自分のアイデアの部分は断る


def test_regular_digit_runs_are_not_fingerprints_but_irregular_numbers_are():
    """年・連番・繰り返しの並びの窓は持たない（公開の文でも同じ）。不規則な値の数字だけの塊は持つ（取りこぼしの縛り）。"""
    assert len(cg.fingerprint("2021 22 23 24 25 26 27 28 29 30 31 32 33 34 35")) == 0
    assert len(cg.fingerprint(" ".join(str(i) for i in range(1, 40)))) == 0
    assert len(cg.fingerprint("0" * 60)) == 0
    r = random.Random(3)
    irregular = " ".join(str(r.randint(100, 999)) for _ in range(40))
    assert len(cg.fingerprint(irregular)) > 0


# ---- 守る対象の規則: 公開の米国政府の規格は外す（is_secret_doc と同じ）。購入した規格などは今までどおり ----

def test_public_us_gov_standard_is_not_protected_but_purchased_standards_and_books_are(knowledge):
    """判定シート（入口の方針）が public・AI 利用可と決めた公開の米国政府の規格（FAA・DoD 配布区分 A）は守る対象から外す。
    購入した規格（ISO など）・列だけ public の規格・local_only の本・非公開の特許は守る。
    根拠: 2026-12-18 調査の守りの誤検知。公開の規格の一般句で止まっていた。is_secret_doc は元から除いていた（食い違いの解消）。"""
    import asyncio

    from app.knowledge import standards

    asyncio.run(standards.register(designation="AC 20-115D", title="Airborne Software", instrument="us_gov_public",
                                   text=_japanese(71, 400)))
    assert cg._knowledge_items() == []                                       # 公開の米国政府の規格だけが入っている → 守る資料は無い
    iso = {"sensitivity": "confidential", "ai_use": "prohibited", "meta": {}}
    assert cg._protected(iso, "standards")                                   # 購入した規格（本文を持たない・持つ場合も）
    assert cg._protected({"sensitivity": "public", "ai_use": "allowed", "meta": {}}, "standards")   # 列だけ public にしても方針が無ければ守る
    assert cg._protected({"sensitivity": "confidential", "ai_use": "local_only", "meta": {}}, "general")   # local_only の本
    assert cg._protected({"sensitivity": "confidential", "ai_use": "allowed", "meta": {}}, "patents")      # 非公開の特許
    from app.knowledge import protection

    for shard, doc in (("standards", iso), ("general", {"sensitivity": "confidential", "ai_use": "local_only", "meta": {}})):
        assert cg._protected(doc, shard) == protection.is_protected_doc({**doc, "shard": shard})


def test_gateway_redacts_a_short_hit_and_still_blocks_a_long_copy(knowledge, cloud_store, client, caplog):
    """連続一致が MIN_RUN 字に満たない当たり（短い一般句の集まり）は、断らず当たった範囲を ［伏せ］ にして送る。伏せた後にもう一度判定し、
    伏せた数を応答の見出しと監査（本文なし）に残す。40 字以上の連続一致（写し）は今までどおり 403。
    根拠: 2026-12-18 調査の守りの誤検知。守りを弱めず（短い断片も外へ出さず）止まる件数を減らす。"""
    secret = _japanese(81, 600)
    _add("standards", "std", secret)
    short = secret[200:226]                                    # 26 字: 3 指紋のかたまりにはなるが連続一致は 40 字未満
    before = _japanese(82, 120)
    with caplog.at_level("INFO", logger="control_deck.audit"):
        ok = _post(client, _request("次を要約して", before + short + _japanese(83, 120)))
    assert ok.status_code == 200 and len(cloud_store) == 1
    sent = cloud_store[0].content.decode()
    assert cg.REDACT_MARK in sent, "mark"
    assert short not in sent, "short"
    assert before[:90] in sent, "before"
    assert ok.headers["x-control-deck-redacted"].startswith("spans=1;chars=")
    assert "protected_content_redacted" in caplog.text and short not in caplog.text
    assert cg.redaction_summary()["spans"] >= 1
    blocked = _post(client, _request(secret[120:300]))
    assert blocked.status_code == 403 and len(cloud_store) == 1


def test_verification_text_with_a_short_overlap_is_redacted_but_a_case_copy_or_long_copy_is_refused():
    """検証の段は引用先の公開の本文を長く送る。それが守る本（買った本・規格）の定義文と 40〜59 字だけ重なっても断らず、その範囲を伏せて送る。
    止めるもの: 自分の案件（case:）は 40 字から・守る本・規格も 60 字以上の連続一致は断る。何も当たらない本文は素通し。
    根拠: 2026-12-18 評価（質 AB）。公開の企業 FAQ（46 字）と論文（40 字）が守る本と重なり、検証の段が 502 → LLM なしの判定に落ちた。"""
    secret = _japanese(91, 600)
    index = cg.build_index([("standards:1", secret), ("case:1", _japanese(92, 600))], builtin=False)
    case_text = _japanese(92, 600)
    public = _japanese(93, 300)
    for n, expect_refused_for_book in ((48, False), (80, True)):
        book = public[:100] + secret[100:100 + n] + public[100:200]
        a = index.assess(book)
        assert bool(a.stop[0]) is expect_refused_for_book, n
        if not expect_refused_for_book:
            assert a.ranges, "伏せる範囲がある"
            new, spans, _chars = cg.redact_text(book, index)
            assert spans and secret[100:100 + n] not in new
            assert index.match(new)[0] == 0, "伏せた後にもう一度判定して当たらない"
    # 自分の案件は 48 字の連続一致でも断る
    assert index.assess(public[:100] + case_text[100:148] + public[100:200]).stop[0]
    # 公開の文だけ（検証の段の通常の要求）は素通し
    assert index.assess(public + _japanese(94, 4000)) == cg.Assessment()


def test_gateway_sends_public_text_with_a_48_char_overlap_redacted(knowledge, cloud_store, client):
    """検証の段の型: 公開の本文が守る資料と 48 字だけ重なる要求は 200 で、重なった範囲だけ伏せて送る（以前は 403 → 502）。"""
    secret = _japanese(95, 600)
    _add("standards", "std", secret)
    overlap = secret[200:248]
    ok = _post(client, _request("この出典で検証して", _japanese(96, 150) + overlap + _japanese(97, 150)))
    assert ok.status_code == 200 and len(cloud_store) == 1
    assert overlap not in cloud_store[0].content.decode() and cg.REDACT_MARK in cloud_store[0].content.decode()
