"""問いの中心の事柄が、検索語から落ちないこと。

目的: 観点の検索語が対象の名前と一般の語だけになり、問いと関係の薄い資料を集めるのを防ぐ。
根拠: 介護の人手不足の問いで、検索語が「介護施設 対策 効果 統計」「介護 施策 継続困難 理由」になり、転倒の予防・サービス提供の拒否の資料で 2 つの章が埋まった（2026-12-25 の実物）。
対象: app/workflows/research_outline.py の topic_of・with_topic・complete_outline。
評価: 抜けた検索語には足し、ほかに中身のある検索語・もう書いてある検索語・中心の事柄が取れない問いは変えない。
"""
from app.workflows import research_outline as ro

QUESTION = "介護施設の人手不足に効いた取り組みは何か。効果の数字と続かなかった理由"


def test_a_query_that_lost_the_topic_gets_it_back():
    """目的・根拠: 上の実物の計画をそのまま使う。対象: complete_outline。評価: 中身の無い 2 つだけが変わる。"""
    rows = {"施策ごとの効果": "介護施設 対策 効果 統計", "継続失敗の理由": "介護 施策 継続困難 理由", "ICT活用": "介護 ICT 導入 効果",
            "外国人材活用": "介護 外国人労働者 導入 成功", "採用": "介護施設 人手不足 採用"}
    out = ro.complete_outline(QUESTION, {"aspects": [{"name": n, "query": q} for n, q in rows.items()], "ja": ["介護施設 人手不足 取り組み 効果"]})
    assert [a.query for a in out.aspects][:5] == ["介護施設 人手不足 対策 効果 統計", "介護 人手不足 施策 継続困難 理由", "介護 ICT 導入 効果", "介護 外国人労働者 導入 成功", "介護施設 人手不足 採用"]


def test_the_topic_is_read_from_the_head_of_the_question():
    """目的: 中心の事柄の取り方。根拠: 「種類」「費用」のような一般の語を足しても、検索は良くならない。対象: topic_of・with_topic。評価: 一般の語と英字の名前の問いでは空、「の」が続けば最後の語。"""
    assert ro.topic_of("帯状疱疹ワクチンの種類ごとの効果と費用の違い") == ro.topic_of("Rust と Go のどちらを選ぶか") == ([], "")
    heads, topic = ro.topic_of("地方の路線バスの運転手不足を減らした自治体の例")
    assert (heads, topic) == (["地方", "路線バス"], "運転手不足")
    assert ro.with_topic("路線バス 対策 効果", heads, topic) == "路線バス 運転手不足 対策 効果"
    assert ro.with_topic("路線バス 運転手 待遇", heads, topic) == "路線バス 運転手 待遇"      # もう一部が書いてある
    assert ro.with_topic("bus driver shortage", heads, topic) == "bus driver shortage"


def test_what_differs_by_country_is_searched_in_the_language_of_the_question():
    """目的: 費用・始める時期・会社の実例のように国で変わる観点を、問いの言語で探す。
    根拠: 近視の問いで費用がドルとユーロの研究の値ばかりになり、中小企業の生成 AI の問いで日本の会社の実例が 1 つも集まらなかった（2026-12-25 の実物の計画をそのまま使う）。
    対象: at_home・complete_outline。評価: 研究の問いでは効果の観点の英語を残し、費用と時期だけを替える。研究でない問いでは、英語は半分まで。英字の名前の物（Pgvector）と日本語の検索語は変えない。"""
    rows = [{"name": "点眼薬の効果", "query": "atropine eye drops myopia control efficacy"}, {"name": "各手法の費用", "query": "myopia control methods cost comparison"}, {"name": "開始時期の目安", "query": "optimal timing myopia control"}]
    study = ro.complete_outline("研究で確かめられた、子どもの近視が進むのを抑える方法と、それぞれの効果・費用・始める時期", {"aspects": rows, "ja": ["子ども 近視 進行抑制 方法 効果 費用"], "en": ["myopia control children"], "phrases": ["myopia control"]})
    assert [a.query for a in study.aspects][:3] == ["atropine eye drops myopia control efficacy", "子ども 近視 進行抑制 費用 相場", "子ども 近視 進行抑制 開始時期"]
    names = {"導入失敗の理由": "failure reasons", "成功企業の施策": "success case studies", "データ整備の状況": "data preparation issues", "人材・教育の課題": "skill gap", "コストと投資対効果": "ROI challenges", "セキュリティとリスク": "security risks"}
    work = ro.complete_outline("中小企業で生成AIの導入がうまくいかない理由は何か。うまくいった会社は何をしたか",
                               {"aspects": [{"name": n, "query": f"SME generative AI {q}"} for n, q in names.items()], "ja": ["中小企業 生成AI 導入 失敗理由 成功事例"], "phrases": ["generative AI"], "kinds": ["general"]})
    asked = [a.query for a in work.aspects]
    assert asked[0].startswith("中小企業 生成AI") and "失敗" in asked[0] and asked[1].startswith("中小企業 生成AI") and "成功企業" in asked[1] and sum(ro.is_japanese(q) for q in asked) >= 3
    named = ro.complete_outline("Postgres の Pgvector はどこまで使えるか。費用も", {"aspects": [{"name": "費用", "query": "Pgvector cost"}], "ja": ["Pgvector 費用 比較"], "phrases": ["Pgvector"]})
    assert named.aspects[0].query == "Pgvector cost" and ro.at_home([("費用", "近視 費用")], "近視 費用", half=True) == [("費用", "近視 費用")]


def test_a_query_keeps_whom_the_question_is_about():
    """目的: 問いが限っている相手を、検索語から落とさない。
    根拠: 子どもの近視の問いで「近視治療 費用 相場」と探し、大人の手術（ICL・レーザー）の費用が混ざった（2026-12-25 の実物）。
    対象: with_who・complete_outline。評価: 言い換え（小児）があれば足さない。英語の検索語と、限定の無い問いは変えない。"""
    question = "子どもの近視が進むのを抑える方法と費用"
    assert ro.with_who("近視治療 費用 相場", question) == "子ども 近視治療 費用 相場"
    assert [ro.with_who(q, question) for q in ("小児 近視 費用", "myopia control cost")] == ["小児 近視 費用", "myopia control cost"]
    assert ro.with_who("近視治療 費用", "近視の治療の費用") == "近視治療 費用"
    out = ro.complete_outline(question, {"aspects": [{"name": "費用", "query": "近視治療 費用 相場"}], "ja": ["子ども 近視 進行抑制"]})
    assert out.aspects[0].query == "子ども 近視治療 費用 相場"


def test_queries_for_software_used_everywhere_stay_in_english_and_words_are_not_cut_in_half():
    """目的: 世界で使われるソフトの問いの英語の検索語を、日本語に替えない。替えるときは、語を途中で切らない。
    根拠: pgvector の問いで「pgvector vs vector database cost comparison」が「PostgreSQL pgvector ベクトルデータベース 規模ご 費用 相場」に替わった（2026-12-25 の実物）。
    対象: complete_outline・at_home。評価: 小文字の名前でも、問いと英語の句の両方にあれば替えない。「〇〇ごと」は「〇〇」になる。"""
    plan = {"aspects": [{"name": "規模ごとの費用", "query": "pgvector vs vector database cost comparison"}], "ja": ["pgvector 比較"], "phrases": ["pgvector"]}
    assert ro.complete_outline("pgvector と専用のデータベースのどちらを使うか。規模ごとの費用", plan).aspects[0].query == "pgvector vs vector database cost comparison"
    assert ro.at_home([("規模ごとの費用", "cost by size")], "蓄電池 導入", half=False) == [("規模ごとの費用", "蓄電池 規模 費用 相場")]


def test_a_stand_in_name_is_replaced_by_what_is_searched():
    """目的: 章の名前だけで、何の話かが分かる。
    根拠: スマートフォンと衛星の問いで「通信事業者 A社」「B社」「C社」（検索語は Apple・Starlink・AST SpaceMobile）がそのまま章の名前になり、違いが読み取れなかった（2026-12-25 の伏せた採点）。
    対象: complete_outline。評価: 仮の名前は検索語に替わり、別々の観点のまま残る。会社の名前の一部（「NTT社」「B2B」）は変えない。"""
    rows = {"通信事業者 A社": "Apple Satellite Connectivity", "通信事業者 B社": "Starlink Smartphone Connectivity", "〇〇社の料金": "AST SpaceMobile price", "NTT社の計画": "NTT 衛星 計画"}
    out = ro.complete_outline("スマートフォンと衛星の直接通信は、会社ごとにどう違うか", {"aspects": [{"name": n, "query": q} for n, q in rows.items()], "ja": ["スマートフォン 衛星 直接通信"]})
    names = [a.name for a in out.aspects][:4]
    assert names[0].startswith("通信事業者（Apple") and names[1].startswith("通信事業者（Starlink") and not any("A社" in n or "B社" in n or "〇" in n for n in names) and names[3] == "NTT社の計画"
    assert out.aspects[1].query.endswith("Starlink Smartphone Connectivity") and "（" not in out.aspects[1].query
    assert ro._named("通信事業者 C社", "AST SpaceMobile Smartphone Service Japan coverage").endswith("（AST SpaceMobile Smartphone）")      # 語の途中で切らない
    assert all(len(n) <= ro.NAME_CHARS and n.count("（") == n.count("）") for n in names)


def test_a_question_about_now_is_searched_with_the_year():
    """目的: 「いま」を聞く問いで、始まる前の古い記事ばかりを集めない。
    根拠: 「日本でいま何ができるか」の問いで、2025 年の予告の記事から、もう始まっているサービスを「これから開始」と結論に書いた（2026-12-25 の伏せた採点）。
    対象: complete_outline。評価: いま・現在を聞く問いだけ、日本語の 1 本目に年が付く。年がもう書いてあれば足さず、「今後」「今回」は数えない。"""
    first = lambda question, ja="衛星 直接通信 日本": ro.complete_outline(question, {"ja": [ja]}, year=2026).ja[0]
    assert first("衛星の直接通信は、日本でいま何ができるか") == "衛星 直接通信 日本 2026年" and first("衛星の直接通信の現状", "衛星 2025年 現状") == "衛星 2025年 現状"
    assert first("衛星の直接通信は今後どうなるか") == first("衛星の直接通信の費用") == "衛星 直接通信 日本"


def test_what_the_question_asks_is_searched_again_in_its_own_words():
    """目的: 問いが聞いている事を英語でしか引いていなければ、2 周目に問いの言葉で引き直す。
    根拠: 「在宅勤務に向かない仕事は」を英語 1 本でしか引かず、仕事の名前が 1 つも出なかった。「実際に使われている所」の章も空だった（2026-12-26 の伏せた採点の実物の計画）。
    対象: answers_asked・in_own_words。評価: 聞かれている事の英語の観点だけが選ばれる。日本語で引いた観点・使った検索語・英語の問いでは何も出さない。"""
    question = "在宅勤務で生産性は上がるか下がるか。週に何日がよいか、向かない仕事は"
    names = {"生産性の向上要因": "在宅勤務 生産性 向上", "生産性の低下要因": "在宅勤務 生産性 低下", "最適な出社日数": "リモートワーク 最適 出社日数",
             "向かない仕事": "remote work unsuitable job types", "心理的影響": "remote work psychological impact"}
    out = ro.Outline(question, [ro.Aspect(n, q) for n, q in names.items()], ["在宅勤務 生産性 影響"], ["remote work productivity"],
                     asked=["生産性が上がるか下がるか", "最適な週の出社日数", "向かない仕事の種類"])
    assert ro.answers_asked(list(names), out.asked) == {0, 1, 2, 3}
    [(query, aspect)] = ro.in_own_words(out, list(names.values()))
    assert aspect == 3 and "在宅勤務" in query and "向かない仕事" in query and ro.is_japanese(query)
    assert ro.in_own_words(out, [query]) == []
    assert ro.in_own_words(ro.Outline("Which jobs do not suit remote work", out.aspects, out.ja, out.en, asked=["unsuitable jobs"]), []) == []
