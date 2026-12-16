from app.diagnostics.research_quality import build_snapshot, compare_metrics


def snap(**updates):
    return build_snapshot(**dict(
        dict(locked=False, all_inputs_public=True, profile=2, stop="round_limit",
             metrics={"primary_reach": (2, 4)},
             counters={"citation_calls": 0, "citation_rounds": 2},
             limits={"citation_rounds": 2}), **updates))


def test_fail_closed():
    for values in ({"locked": True}, {"locked": None}, {"all_inputs_public": None},
                   {"all_inputs_public": False}, {"all_inputs_public": 1}):
        assert snap(**values) is None


def test_measured_zero_distinct_from_unknown_and_empty_denominator():
    row = snap(metrics={"primary_reach": (0, 4), "claim_support": (0, 0)})
    assert row["metrics"]["primary_reach"]["percent"] == 0
    assert row["metrics"]["claim_support"] == {"passed": 0, "eligible": 0, "percent": None}
    assert row["observed"]["citation_calls"] == 0
    assert row["observed"]["search_calls"] is None
    assert row["limits"]["citation_rounds"] == 2
    assert row["stop"] == "round_limit"


def test_invalid_and_sensitive_inputs_are_not_copied():
    import json
    secret = "PRIVATE_CANARY https://secret.invalid /home/private/case"
    row = snap(stop=secret, profile=secret,
               metrics={"primary_reach": (5, 4), "primary_support": (True, 4), secret: [1, 1]},
               counters={secret: 8, "citation_calls": secret})
    assert secret not in json.dumps(row)
    assert row["profile"] is None
    assert row["stop"] == "unknown"
    assert row["metrics"]["primary_reach"]["eligible"] is None
    assert row["metrics"]["primary_support"]["eligible"] is None


def test_same_fixture_denominator_gain_only():
    a = snap()
    b = snap(metrics={"primary_reach": (3, 4), "claim_support": (1, 1)})
    assert compare_metrics(a, b, same_frozen_items=True)["primary_reach"]["change_pp"] == 25
    assert compare_metrics(a, b, same_frozen_items=True)["claim_support"]["change_pp"] is None
    c = snap(metrics={"primary_reach": (3, 5)})
    assert compare_metrics(a, c, same_frozen_items=True)["primary_reach"]["change_pp"] is None
    assert compare_metrics(a, b, same_frozen_items=False)["primary_reach"]["change_pp"] is None
