"""見本データの生成と投入。すべて架空（番号は 2099 年・DEMO-STD）。外部から取得せず、本物のデータを読まない。"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import random
from pathlib import Path
from datetime import datetime, timedelta, timezone

from app import config as cfg
from app.devdata import guard

logger = logging.getLogger(__name__)

SEED = 20261129
MARKER = "devdata-seeded.json"
FICTION = "（架空の見本データ。実在の公報・案件・規格とは無関係です）"

PUBLIC_COLLECTION = "patent-sources"      # 公式 API・フィードから取った公報だけを入れる公開の集合（本物と同じ名前・区分）
IDEA_COLLECTION = "demo-own-ideas"        # 守る側（非公開）。自分のアイデアの見本
NOTES_COLLECTION = "demo-notes"           # 一般の資料

_TOPICS = [
    ("電力変換装置", "スイッチング素子の発熱を抑える", "配線のインダクタンスを小さくした積層バスバー"),
    ("無線給電システム", "送電コイルの位置ずれで効率が落ちる", "受電側の磁束を検出して送電周波数を追従させる制御部"),
    ("蓄電池の劣化診断方法", "劣化の判定に長い時間がかかる", "短い電流パルスの応答から内部抵抗の変化を推定する演算部"),
    ("ノイズ低減回路", "共通モードのノイズが機器の外へ漏れる", "差動の信号線に逆位相の補償電流を流す補償回路"),
    ("冷却ファンの制御装置", "温度の揺らぎで回転数が振動する", "温度の変化率を見て回転数の変化量を制限する制限部"),
    ("画像検査装置", "微細な傷を見逃す", "斜めから照らした 2 枚の画像の差分を取る比較部"),
    ("音声認識の前処理方法", "雑音の下で語頭が欠ける", "発話の始まりを予測して先読みの区間を持つ検出部"),
    ("ロボットの把持機構", "柔らかい物をつぶす", "接触圧の分布に応じて指の剛性を変える可変剛性部"),
]
_COMPANIES = ["架空精機株式会社", "ダミー電子工業株式会社", "見本システムズ株式会社", "サンプル技研株式会社", "テスト・ラボ株式会社"]


def _digest(*parts: str) -> str:
    return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()


def public_gazettes(count: int = 24) -> list[dict]:
    """公開の特許公報の書誌（架空）。同じ種から同じ並び・同じ文面。"""
    rng = random.Random(SEED)
    out = []
    for i in range(count):
        name, problem, solution = _TOPICS[i % len(_TOPICS)]
        variant = i // len(_TOPICS) + 1
        number = f"特開2099-{100001 + i * 37:06d}"
        company = rng.choice(_COMPANIES)
        filed = datetime(2097, 1, 1) + timedelta(days=rng.randrange(0, 700))
        title = f"{name}（第{variant}形態）" if variant > 1 else name
        abstract = (f"【課題】{problem}。【解決手段】{solution}を備える。"
                    f"{company}が 2099 年に公開したとする架空の公報。{FICTION}")
        claim = f"【請求項1】{name}であって、{solution}と、を備えることを特徴とする{name}。"
        body = "\n".join([f"【公報番号】{number}", f"【発明の名称】{title}", f"【出願人】{company}",
                          f"【出願日】{filed:%Y-%m-%d}", f"【要約】{abstract}", claim,
                          f"【0001】本発明は{name}に関する。{FICTION}",
                          f"【0002】従来は、{problem}という問題があった。",
                          f"【0003】本発明では、{solution}を設けることで、この問題を解決する。"])
        out.append({"number": number, "title": title, "applicant": company, "filed": f"{filed:%Y-%m-%d}",
                    "abstract": abstract, "body": body})
    return out


FICTIONAL_CASES = [
    {"title": "架空の発明 A: 折り紙式の自己展開ソーラーパネル", "stage": "prior_art",
     "data": {"field": "架空の技術分野: 折り畳み可能な太陽電池", "problem": "架空の課題: 運搬時の体積が大きい",
              "solution": "架空の解決手段: 折り線に沿って自己展開する形状記憶フィルム", "effect": "架空の効果: 収納体積が 1/8 になる",
              "embodiment": "実施例（架空）: 展開に 3 秒かかる試作品", "notes": "この案件は開発用の架空のものです。"},
     "claims": "【請求項1】折り線を有する基板と、前記折り線に沿って展開する形状記憶部と、を備える展開型太陽電池。\n"
               "【請求項2】前記形状記憶部は温度で展開角度が決まる、請求項1に記載の展開型太陽電池。",
     "events": [("priority", "2026-03-01", "架空の優先日"), ("note", "2026-04-10", "架空: 発明提案書を作成")],
     "refs": [(0, "X", "請求項1の基板と形状記憶部に近い（架空）"), (3, "A", "技術水準（架空）")]},
    {"title": "架空の発明 B: 雨滴で発電する窓ガラス", "stage": "drafting",
     "data": {"field": "架空の技術分野: 建材一体型の発電", "problem": "架空の課題: 曇りの日に発電量が落ちる",
              "solution": "架空の解決手段: 雨滴の衝突で電荷を生む透明な電極層", "effect": "架空の効果: 雨天でも発電する",
              "claims_draft": "【請求項1】透明基板と電極層とを備える発電窓。", "notes": "開発用の架空の案件。"},
     "claims": "【請求項1】透明基板と、前記透明基板上の電極層と、雨滴の接触で生じた電荷を取り出す取出部と、を備える発電窓。",
     "events": [("priority", "2025-12-01", "架空の優先日"), ("filing", "2026-05-20", "架空の出願日")],
     "refs": [(1, "Y", "電極層の構成（架空）"), (5, "A", "背景技術（架空）")]},
    {"title": "架空の発明 C: 眠気に応じて香りを変える枕", "stage": "office_action",
     "data": {"field": "架空の技術分野: 睡眠支援", "problem": "架空の課題: 寝つきが悪い", "solution": "架空の解決手段: 呼吸数で香りの量を調整",
              "effect": "架空の効果: 入眠までの時間が短くなる", "notes": "開発用の架空の案件。"},
     "claims": "【請求項1】呼吸数を検出する検出部と、前記呼吸数に応じて香りの量を変える放出部と、を備える枕。",
     "events": [("filing", "2025-06-01", "架空の出願日"), ("exam_request", "2025-09-01", "架空の審査請求日"),
                ("oa_dispatch", "2026-10-20", "架空の拒絶理由通知")],
     "refs": [(2, "X", "拒絶理由で引かれた文献（架空）"), (4, "Y", "組合せの文献（架空）")]},
    {"title": "架空の発明 D: 計算の途中で自分を説明する表計算", "stage": "disclosure",
     "data": {"field": "架空の技術分野: ソフトウェア", "problem": "架空の課題: 数式の根拠が分からない",
              "solution": "架空の解決手段: セルごとに根拠の文章を自動生成", "notes": "開発用の架空の案件。ヒアリング前。"},
     "claims": "", "events": [], "refs": []},
]

IDEA_DOCS = [
    ("架空のアイデアメモ 1: 折り畳み太陽電池の展開機構", "これは開発用の架空のアイデアです。折り線に沿って自己展開する形状記憶フィルムの検討メモ。"
     "展開温度は 40 度とする、など。" + FICTION),
    ("架空のアイデアメモ 2: 雨滴発電の電極の形", "これは開発用の架空のアイデアです。電極をくし形にすると雨滴 1 個あたりの電荷が増える、という仮説。" + FICTION),
    ("架空のアイデアメモ 3: 枕の香りの量の制御", "これは開発用の架空のアイデアです。呼吸が 12 回/分を下回ったら放出を止める。" + FICTION),
]

STANDARDS = [
    # 組織の契約で本文の保存・ローカル LLM が許された設定（架空の契約番号）。旧版→新版の順に登録し、旧版が「旧版」になる
    {"designation": "DEMO-STD 0001:2020", "title": "架空の電磁両立性の試験方法", "edition": "2020", "instrument": "organisation_contract",
     "contract": True, "text": "1 適用範囲\n旧版の架空の規格です。新版の登録で旧版になります。\n\n2 試験の方法\n温度は 20 度とする（架空）。\n"},
    {"designation": "DEMO-STD 0001:2026", "title": "架空の電磁両立性の試験方法", "edition": "2026", "instrument": "organisation_contract",
     "contract": True, "text": (
         "1 適用範囲\nこの文書は開発用の架空の規格です。実在の規格ではありません。\n\n"
         "2 引用規格\n架空の引用はありません。\n\n"
         "3 試験の方法\n3.1 試験の環境\n温度は 23 度、湿度は 50 % とする（架空）。\n3.2 試験の手順\n供試品に架空の試験信号を 10 秒間加える。\n\n"
         "4 判定\n試験中に動作が止まらないこと（架空）。\n")},
    # 公的な通達に当たる架空の文書: 本文を保存してよい判定
    {"designation": "DEMO-STD 0004:2026", "title": "架空の公開の通達", "edition": "2026", "instrument": "public_law",
     "text": "1 趣旨\n公的な通達に当たる架空の文書。本文を保存してよい判定になる。\n\n2 内容\n架空の内容。\n"},
    # 発行団体の規約が調べられていない・経路が未記録のもの: 判定は「閉じる」側（題名だけを残し、AI には使わない）
    {"designation": "DEMO-STD 0002:2026", "title": "架空の機械安全の一般原則", "edition": "2026", "instrument": "free_view",
     "text": "1 適用範囲\n無料で閲覧した経路の架空の規格。本文は保存されない。\n"},
    {"designation": "DEMO-STD 0003:2026", "title": "架空の電池の安全性", "edition": "2026", "instrument": "unknown",
     "text": "1 適用範囲\n入手経路が未記録の架空の規格。本文は保存されず、題名だけが残る。\n"},
    {"designation": "DEMO-STD 0005:2026", "title": "架空の表示記号", "edition": "2026", "instrument": "purchase",
     "text": "1 適用範囲\n購入した架空の規格。購入だけでは本文を保存できない判定になる。\n"},
]

NOTES = [
    ("見本: 会議メモ 2099-01", "開発用の架空の会議メモ。次の四半期の企画の優先順位を話した（架空）。"),
    ("見本: 技術調査メモ", "開発用の架空の技術調査。冷却ファンの制御は温度の変化率を見ると安定する（架空）。"),
    ("見本: 企画の骨子", "開発用の架空の企画。顧客の課題を 3 つに絞って検証する（架空）。"),
    ("見本: 用語集", "開発用の架空の用語集。バスバー、インダクタンス、共通モードなど（架空）。"),
    ("見本: 実験ノート", "開発用の架空の実験ノート。条件 A では差が出なかった（架空）。"),
]

NEWS = [
    ("release", "見本リリース", "ControlDeck 見本版 9.9.9 を公開（架空）", "https://news.example.invalid/demo/release-1", "開発用の架空の記事です。"),
    ("news", "見本ニュース", "架空の省エネ電源が展示会で話題に", "https://news.example.invalid/demo/news-1", "開発用の架空の記事です。電力変換の話題。"),
    ("news", "見本ニュース", "架空の電池メーカーが劣化診断の新手法を発表", "https://news.example.invalid/demo/news-2", "開発用の架空の記事です。蓄電池の話題。"),
    ("model", "見本モデル", "架空の小型言語モデルが公開される", "https://news.example.invalid/demo/model-1", "開発用の架空の記事です。"),
    ("forum", "見本フォーラム", "特許の拒絶理由への対応のコツ（架空のスレッド）", "https://news.example.invalid/demo/forum-1", "開発用の架空の記事です。"),
    ("news", "見本ニュース", "架空の規格 DEMO-STD 0001 が改訂される", "https://news.example.invalid/demo/news-3", "開発用の架空の記事です。規格の話題。"),
    ("news", "見本ニュース（Noesis 連携の模擬）", "Noesis から取り込んだ体の架空の記事", "https://news.example.invalid/demo/hub-1", "開発用の架空の記事です。連携の模擬。"),
    ("event", "見本イベント", "架空の展示会 2099 の開催案内", "https://news.example.invalid/demo/event-1", "開発用の架空の記事です。"),
]


def _chunks(text: str):
    from app.knowledge import ingest

    return ingest.paragraph_chunks(text)


def _write_doc(collection: str, title: str, text: str, ext_id: str, *, sensitivity: str | None = None,
               ai_use: str = "allowed", source: str = "devdata") -> dict:
    from app.knowledge import intake

    return intake.intake(collection, _chunks(text), source=source, title=title, ext_id=ext_id, body=text,
                         sensitivity=sensitivity, ai_use=ai_use, sha256=_digest(ext_id, text))


def _ensure_collection(name: str, **kwargs) -> None:
    from app.knowledge import store

    if store.find_collection(name) is None:
        store.create_collection(name, **kwargs)


def seed_knowledge() -> dict:
    _ensure_collection(PUBLIC_COLLECTION, shard="patents", kind="patent", sensitivity="public",
                       description="公開の特許公報（見本・架空）")
    _ensure_collection(IDEA_COLLECTION, shard="patents", kind="patent", sensitivity="confidential",
                       description="自分のアイデアのメモ（見本・架空）")
    _ensure_collection(NOTES_COLLECTION, shard="general", kind="general", sensitivity="confidential", description="一般の資料（見本・架空）")
    doc_ids = []
    for g in public_gazettes():
        result = _write_doc(PUBLIC_COLLECTION, f"{g['number']} {g['title']}", g["body"], f"demo:{g['number']}",
                            sensitivity="public", source=g["number"])
        doc_ids.append(result["doc_id"])
    for i, (title, text) in enumerate(IDEA_DOCS):
        _write_doc(IDEA_COLLECTION, title, text, f"demo:idea-{i + 1}", ai_use="local_only")
    for i, (title, text) in enumerate(NOTES):
        _write_doc(NOTES_COLLECTION, title, text, f"demo:note-{i + 1}")
    return {"public_gazettes": len(doc_ids), "idea_docs": len(IDEA_DOCS), "notes": len(NOTES), "gazette_doc_ids": doc_ids}


def seed_patent_cases(gazette_doc_ids: list[int]) -> int:
    from app.patents import store as pstore

    for spec in FICTIONAL_CASES:
        case = pstore.create_case(spec["title"], spec["data"])
        cid = case["id"]
        pstore.update_case(cid, stage=spec["stage"])
        if spec["claims"]:
            pstore.save_claims(cid, spec["claims"], "見本の初版")
        for kind, date, note in spec["events"]:
            pstore.add_event(cid, kind, date, note)
        for idx, category, relevance in spec["refs"]:
            if idx < len(gazette_doc_ids):
                pstore.add_ref(cid, doc_ref=f"patents:{gazette_doc_ids[idx]}", category=category, relevance=relevance)
    return len(FICTIONAL_CASES)


async def _seed_standards() -> list[dict]:
    from app.knowledge import standards

    out = []
    for s in STANDARDS:
        contract = bool(s.get("contract"))
        out.append(await standards.register(
            designation=s["designation"], title=s["title"], edition=s["edition"], status="current",
            instrument=s["instrument"], text=s["text"],
            permission_ref="DEMO-CONTRACT-0001（架空の契約）" if contract else "",
            reviewer="devdata" if contract else "", reviewed_on="2026-11-29" if contract else "",
            granted_storage="shared_server" if contract else None, granted_ai_use="local_only" if contract else None,
            note="開発用の架空の規格"))
    return out


def seed_standards() -> int:
    """規格は本物と同じ入口（standards.register → intake）で登録する。埋め込みは使えなくても全文検索で登録される。"""
    return len(asyncio.run(_seed_standards()))


def seed_news() -> int:
    from app.news import store as nstore
    from app.news.db import NewsItem, session as news_session
    from sqlalchemy import select

    base = datetime(2026, 11, 28, 9, 0, tzinfo=timezone.utc)
    items = [{"kind": kind, "source": source, "source_key": f"demo:{kind}", "title": title, "url": url, "summary": summary,
              "published_at": base - timedelta(hours=3 * i)} for i, (kind, source, title, url, summary) in enumerate(NEWS)]
    with news_session() as db:
        nstore.upsert_items(db, items)
        hub = db.execute(select(NewsItem).where(NewsItem.url == "https://news.example.invalid/demo/hub-1")).scalar_one_or_none()
        if hub is not None:
            hub.hub_id = 990001      # Noesis 連携の模擬（hub_id 付きの記事）
            db.commit()
    return len(items)


def _conv_id(key: str) -> str:
    return _digest("conversation", key)[:16]


def seed_conversations(user_id: int) -> int:
    """アシスタントの会話の見本。ふつうの会話と、守る資料を読んで鍵（秘密）になった会話。user_id の持ち物として入れる。"""
    from app.database import SessionLocal
    from app.knowledge import protection
    from app.knowledge import access_gate
    from app.models import ChatMessage, Conversation

    now = datetime(2026, 11, 28, 12, 0, tzinfo=timezone.utc)
    specs = [
        ("plain", "見本: 冷却ファンの制御の相談", False,
         [("user", "冷却ファンの回転数が振動します。どうすればよいですか（架空の相談）"),
          ("assistant", "温度の変化率を見て、回転数の変化量を制限する方法があります（見本の回答）。")]),
        ("locked", "見本: 規格を読んだ会話（鍵）", True,
         [("user", "DEMO-STD 0001 の試験の手順を教えてください（架空）"),
          ("assistant", "DEMO-STD 0001:2026 の 3.2 では、供試品に架空の試験信号を 10 秒間加えます（見本の回答）。")]),
    ]
    created = 0
    with SessionLocal() as db:
        for key, title, locked, messages in specs:
            cid = _conv_id(f"{user_id}:{key}")
            if db.get(Conversation, cid) is not None:
                continue
            db.add(Conversation(id=cid, title=title, owner_user_id=user_id, created_at=now, updated_at=now,
                                confidential_at=now if locked else None))
            db.flush()
            for n, (role, content) in enumerate(messages):
                meta = {"auto_confidential": access_gate.AUTO_LOCK_NOTICE} if locked and role == "assistant" else {}
                db.add(ChatMessage(id=_conv_id(f"{cid}:{n}"), conversation_id=cid, role=role, content=content,
                                   status="completed", model="demo-model" if role == "assistant" else "",
                                   meta_json=json.dumps(meta, ensure_ascii=False),
                                   created_at=now + timedelta(seconds=n), updated_at=now + timedelta(seconds=n)))
            created += 1
        db.commit()
    return created


def _is_empty() -> bool:
    from app.knowledge import store

    try:
        if store.list_collections():
            return False
        from app.patents import store as pstore

        return not pstore.list_cases()
    except Exception:   # noqa: BLE001 - 読めないなら空とは見なさない（入れない）
        logger.exception("見本データの空判定に失敗しました")
        return False


def seed_all(*, force: bool = False) -> dict:
    """見本データを今の data_dir へ入れる。本番の data なら ProductionDataError。空でなければ何もしない（force で無視）。"""
    target = guard.assert_not_production()
    marker = target / MARKER
    if not force and (marker.exists() or not _is_empty()):
        return {"seeded": False, "reason": "データが空ではありません"}
    knowledge = seed_knowledge()
    cases = seed_patent_cases(knowledge.pop("gazette_doc_ids"))
    standards = seed_standards()
    news = seed_news()
    summary = {"seeded": True, "cases": cases, "standards": standards, "news": news, **knowledge}
    marker.write_text(json.dumps({"seed": SEED, **summary}, ensure_ascii=False), encoding="utf-8")
    return summary


def auto_seed() -> dict | None:
    """起動時の自動投入。検証用インスタンス（CONTROL_DECK_ISOLATED=1）で、データが空のときだけ。本番では何もしない。"""
    if not cfg.isolated() or os.environ.get("CONTROL_DECK_NO_DEVDATA") == "1":
        return None
    if guard.is_production_data():
        logger.warning("本番の data を指しているため、見本データは入れません")
        return None
    try:
        if os.environ.get("CONTROL_DECK_SEED_TEST_LEDGER") == "1":     # deck.sh e2e が test-ledger の spec のときだけ付ける
            seed_test_ledger()
    except Exception:   # noqa: BLE001
        logger.exception("見本の試験の台帳の投入に失敗しました")
    try:
        result = seed_all()
    except Exception:   # noqa: BLE001 - 見本が入らなくても起動は止めない
        logger.exception("見本データの投入に失敗しました")
        return None
    if result.get("seeded"):
        logger.info("開発用の見本データを入れました: %s", result)
    return result


def seed_test_ledger() -> dict:
    """検証用インスタンスの診断・ホームを確かめるための、架空の試験の台帳（新しい失敗・期限切れの隔離・放置・揺れ）。

    設定 `testharness_store` が明示されているときだけ（既定の置き場＝本物の台帳へは書かない）。空のときだけ 1 回。"""
    from app.config import REPO_ROOT, get_config

    configured = str(get_config().testharness_store or "").strip()
    if not configured:
        return {"seeded": False, "reason": "testharness_store が未設定（本物の台帳を守る）"}
    root = Path(configured).expanduser()
    if (root / "results.sqlite3").exists():
        return {"seeded": False, "reason": "台帳がすでにあります"}
    import sys
    import time as _time

    tool = str(REPO_ROOT / "tools" / "testharness")
    if tool not in sys.path:
        sys.path.append(tool)
    from testharness import ledger, readers
    from testharness.store import Store

    store, now, day = Store(root), _time.time(), 86400
    conn = ledger.connect(store)
    run_id = "demo-run-1"
    cases = [readers.CaseResult("tests.test_demo::test_new_break", "failed", 0.2, "見本: この変更で新しく落ちた", readers.fingerprint("demo new")),
             readers.CaseResult("tests.test_demo::test_old_quarantine", "failed", 0.1, "見本: 期限切れの隔離", readers.fingerprint("demo quarantine")),
             readers.CaseResult("tests.test_demo::test_stalled", "failed", 0.1, "見本: 3 日動かない失敗", readers.fingerprint("demo stalled")),
             readers.CaseResult("tests.test_demo::test_flaky", "failed", 0.1, "見本: 揺れる試験", readers.fingerprint("demo flaky")),
             readers.CaseResult("tests.test_demo::test_ok", "passed", 0.1)]
    ledger.start_run(conn, run_id, "backend", repo="ControlDeck", commit="0" * 40, branch="demo/feature", actor="demo", command="pytest", started=now - 600, kind="run", full=True)
    ledger.finish_run(conn, run_id, outcome="failed", exit_code=1, duration=60, cases=cases, cordon="pgroup")
    conn.execute("UPDATE cases SET triage=? WHERE run_id=? AND case_id LIKE ?", ("new_here", run_id, "%test_new_break"))
    conn.execute("UPDATE cases SET triage=? WHERE run_id=? AND (case_id LIKE ? OR case_id LIKE ?)", ("pre_existing", run_id, "%quarantine", "%stalled"))
    conn.execute("UPDATE cases SET outcome='flaky', triage='flaky' WHERE run_id=? AND case_id LIKE ?", (run_id, "%test_flaky"))
    conn.commit()
    ledger.keep_failure_artifacts(conn, store, run_id, tail=["見本のログ 1 行目", "FAILED tests/test_demo.py::test_new_break"], results=[], cases=cases, roots=[root], force=True)
    from testharness import triage

    triage.record_failures(conn, run_id, now=now)
    conn.execute("UPDATE failures SET status='quarantined', quarantine_until=?, quarantine_reason='見本', moved_at=? WHERE message LIKE '%期限切れ%'", (now - day, now - 8 * day))
    conn.execute("UPDATE failures SET moved_at=? WHERE message LIKE '%3 日動かない%'", (now - 5 * day,))
    conn.commit()
    conn.close()
    return {"seeded": True, "store": str(root)}
