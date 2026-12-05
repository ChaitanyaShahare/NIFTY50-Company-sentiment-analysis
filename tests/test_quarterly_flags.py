"""Quarterly signals: comparable growth, flag rules, peer rank and storage. Invented blocks only."""
import sqlite3

import pytest

from src import config
from src.common.fiscal import Period
from src.quarterly import financials as fin
from src.quarterly import flags, store

Q1, Q2 = Period(2027, 1), Period(2027, 2)
PERIODS = [Q1, Q2]


def block(net, groups=None, rmc=None, amr=None, unc=4.0, topics=None, core_yoy=None, quotes=True):
    groups = groups or {"call": net, "release": net, "results": net}
    docs = []
    if quotes:
        docs = [{"doc_type": "earnings_call", "file": "FY2027Q2_earnings_call.pdf",
                 "parts": {"remarks": {"top_negative": ["Demand was softer than we expected."],
                                       "top_positive": ["Orders grew strongly."]},
                           "qa_management": {"top_negative": ["We are cautious on margins."]}}},
                {"doc_type": "press_release", "file": "FY2027Q2_press_release.pdf",
                 "parts": {"all": {"top_positive": ["Record quarterly revenue."], "top_negative": []}}}]
    b = {"tone": {"net_tone": net, "groups": groups, "release_minus_call": rmc, "answers_minus_remarks": amr,
                  "uncertainty_per_1k": unc},
         "documents": docs, "topics": topics or []}
    if core_yoy is not None:
        b["results"] = {"source": "xbrl", "files": {"this_quarter": "FY2027Q2_results_xbrl_consolidated.xml"},
                        "comparable": {"core_profit": {"label": "profit before tax", "yoy_pct": core_yoy}}}
    return b


def no_history(c, p, n):
    return []


def history_of(blocks):
    def h(c, p, n):
        prev = blocks.get((c, "FY2027Q1"))
        return [dict(prev, _period="FY2027Q1")] if p == Q2 and prev else []
    return h


def names(result, key):
    return sorted(f["flag"] for f in result[key]["flags"])


# ── Comparable growth ─────────────────────────────────────────────────────────

def test_core_profit_leaves_out_exceptional_items_and_other_income():
    col = {"profit_before_tax": 900.0, "exceptional_items": -200.0, "other_income": 100.0}
    label, v = fin._core_profit(col, "corporate")
    assert v == 1000.0 and "exceptional" in label
    assert fin._core_profit({"profit_before_tax": 50.0, "other_income": 10.0}, "insurer")[1] == 50.0
    assert fin._core_profit({"core_operating_profit": 70.0, "operating_profit": 99.0}, "bank")[1] == 70.0


def test_top_line_by_template():
    assert fin._top_line({"net_interest_income": 5.0, "revenue": 9.0}, "bank") == ("net interest income", 5.0)
    assert fin._top_line({"net_premium": 7.0}, "insurer")[1] == 7.0
    assert fin._top_line({"revenue": 10.0, "finance_costs": 4.0}, "nbfc") == ("net total income", 6.0)
    assert fin._top_line({"revenue": 10.0, "revenue_net_of_excise": 8.0}, "corporate")[1] == 8.0
    assert fin._top_line({"revenue": 10.0}, "corporate") == ("revenue", 10.0)


@pytest.mark.parametrize("cur, base, pct, note", [
    (110.0, 100.0, 10.0, None),
    (250.0, 100.0, None, "not meaningful"),          # beyond +100%: a low base
    (10.0, -5.0, None, "not meaningful"),            # base below zero
    (None, 100.0, None, "not available"),
])
def test_comparable_growth_guards(cur, base, pct, note):
    g = fin.comparable_growth(cur, base)
    assert g["pct"] == pct and (g["note"] or "").startswith(note or "")


def test_with_comparable_uses_same_basis_only():
    r = {"source": "xbrl", "basis": "consolidated",
         "comparatives_basis": {"same_quarter_last_year": "standalone", "previous_quarter": "consolidated"},
         "this_quarter": {"revenue": 110.0, "profit_before_tax": 22.0},
         "same_quarter_last_year": {"revenue": 100.0, "profit_before_tax": 20.0},
         "previous_quarter": {"revenue": 100.0, "profit_before_tax": 20.0}}
    c = fin.with_comparable(r, "corporate")["comparable"]
    assert c["top_line"]["yoy_pct"] is None and c["top_line"]["qoq_pct"] == 10.0
    assert c["core_profit"]["qoq_pct"] == 10.0


def test_bank_core_operating_profit_from_standalone():
    rec = {"primary_basis": "consolidated",
           "figures": {"consolidated": {"fields": {"interest_earned": 100.0, "interest_expended": 60.0,
                                                   "other_income": 90.0, "operating_profit": 50.0}},
                       "standalone": {"fields": {"operating_profit": 30.0, "other_income": 10.0,
                                                 "gross_npa_pct": 1.4}}}}
    col = fin._column(rec, bank=True)
    assert col["core_operating_profit"] == 20.0 and col["net_interest_income"] == 40.0
    assert col["gross_npa_pct"] == 1.4


# ── Flag rules ────────────────────────────────────────────────────────────────

def test_tone_drop_and_rise():
    blocks = {("A", "FY2027Q1"): block(0.70), ("A", "FY2027Q2"): block(0.40),
              ("B", "FY2027Q1"): block(0.30), ("B", "FY2027Q2"): block(0.60),
              ("C", "FY2027Q1"): block(0.50), ("C", "FY2027Q2"): block(0.45)}
    res = flags.compute(blocks, history_of(blocks), PERIODS)
    assert "tone_drop" in names(res, ("A", "FY2027Q2"))
    drop = next(f for f in res[("A", "FY2027Q2")]["flags"] if f["flag"] == "tone_drop")
    assert drop["value"] == -0.3 and drop["severity"] == "high"
    assert any(e["kind"] == "quote" and e["file"] for e in drop["evidence"])
    assert "tone_rise" in names(res, ("B", "FY2027Q2"))
    assert not {"tone_drop", "tone_rise"} & set(names(res, ("C", "FY2027Q2")))


def test_tone_change_uses_the_groups_both_quarters_have():
    # Q2 lost its (low-scoring) results filing: the combined tone jumps, the shared groups do not
    q1 = block(0.40, groups={"call": 0.55, "release": 0.60, "results": 0.0})
    q2 = block(0.58, groups={"call": 0.56, "release": 0.62})
    sc = flags.shared_tone_change(q2, q1)
    assert sc["groups"] == ["call", "release"] and abs(sc["change"]) < 0.05
    blocks = {("A", "FY2027Q1"): q1, ("A", "FY2027Q2"): q2}
    assert "tone_rise" not in names(flags.compute(blocks, history_of(blocks), PERIODS), ("A", "FY2027Q2"))


def test_gap_flags_compare_with_the_usual_gap():
    blocks = {(c, "FY2027Q2"): block(0.5, rmc=-0.2, amr=-0.15) for c in "ABCD"}
    blocks[("E", "FY2027Q2")] = block(0.5, rmc=0.25, amr=-0.70)
    res = flags.compute(blocks, no_history, [Q2])
    assert names(res, ("E", "FY2027Q2")) == ["qa_cooler", "release_brighter"]
    assert names(res, ("A", "FY2027Q2")) == []
    qa = next(f for f in res[("E", "FY2027Q2")]["flags"] if f["flag"] == "qa_cooler")
    assert [e["part"] for e in qa["evidence"] if e["kind"] == "quote"] == ["qa_management"]


def test_no_call_means_no_call_flags():
    blocks = {(c, "FY2027Q2"): block(0.5, rmc=-0.2, amr=-0.15) for c in "ABCD"}
    blocks[("E", "FY2027Q2")] = block(0.5, rmc=None, amr=None)
    res = flags.compute(blocks, no_history, [Q2])
    assert not {"qa_cooler", "release_brighter"} & set(names(res, ("E", "FY2027Q2")))


def test_uncertainty_spike_against_own_history():
    blocks = {("A", "FY2027Q1"): block(0.5, unc=3.0), ("A", "FY2027Q2"): block(0.5, unc=5.0)}
    assert "uncertainty_spike" in names(flags.compute(blocks, history_of(blocks), PERIODS), ("A", "FY2027Q2"))
    blocks[("A", "FY2027Q2")] = block(0.5, unc=4.0)
    assert "uncertainty_spike" not in names(flags.compute(blocks, history_of(blocks), PERIODS), ("A", "FY2027Q2"))
    # No earlier quarter: nothing to compare with
    assert names(flags.compute({("A", "FY2027Q2"): block(0.5, unc=9.0)}, no_history, [Q2]),
                 ("A", "FY2027Q2")) == []


def test_tone_vs_growth_both_ways():
    blocks = {("A", "FY2027Q2"): block(0.80, core_yoy=-20.0),    # upbeat while profit falls
              ("B", "FY2027Q2"): block(0.10, core_yoy=30.0),     # downbeat while profit grows
              ("C", "FY2027Q2"): block(0.50, core_yoy=5.0),
              ("D", "FY2027Q2"): block(0.60, core_yoy=None)}     # growth not meaningful: no flag
    res = flags.compute(blocks, no_history, [Q2])
    a = next(f for f in res[("A", "FY2027Q2")]["flags"] if f["flag"] == "tone_vs_growth")
    assert a["value"] == -20.0 and "fell 20.0%" in a["detail"]
    assert any(e["file"] == "FY2027Q2_results_xbrl_consolidated.xml" for e in a["evidence"])
    assert "tone_vs_growth" in names(res, ("B", "FY2027Q2"))
    assert "tone_vs_growth" not in names(res, ("C", "FY2027Q2")) + names(res, ("D", "FY2027Q2"))


def test_topic_turn_needs_a_fall_into_negative():
    before = [{"topic": "margins", "score": 2}, {"topic": "demand", "score": 1}, {"topic": "capex", "score": 2}]
    after = [{"topic": "margins", "score": -1, "reason": "Margins fell on input costs.", "quote": "Margins were hit.",
              "source": "call"},
             {"topic": "demand", "score": -1}, {"topic": "capex", "score": 0}]
    blocks = {("A", "FY2027Q1"): block(0.5, topics=before), ("A", "FY2027Q2"): block(0.5, topics=after)}
    res = flags.compute(blocks, history_of(blocks), PERIODS)
    turns = [f for f in res[("A", "FY2027Q2")]["flags"] if f["flag"] == "topic_turn"]
    # margins +2 → −1 and demand +1 → −1 turn negative; capex +2 → 0 falls as far but is not negative
    assert [f["detail"].split(":")[0] for f in turns] == ["margins", "demand"]
    assert any(e["kind"] == "reason" for e in turns[0]["evidence"])


# ── Peer rank ─────────────────────────────────────────────────────────────────

def test_peer_ranks_with_ties_and_small_groups():
    r = flags.peer_ranks({"A": 0.6, "B": 0.6, "C": 0.2, "D": 0.4})
    assert r["A"]["rank"] == r["B"]["rank"] == 1 and r["C"]["rank"] == 4 and r["C"]["percentile"] == 0.0
    assert r["A"]["percentile"] == pytest.approx(83.3) and r["D"]["median_tone"] == 0.5
    assert {v["percentile"] for v in flags.peer_ranks({"A": 0.5, "B": 0.5, "C": 0.5}).values()} == {50.0}
    assert flags.peer_ranks({"A": 0.1})["A"] == {"rank": 1, "of": 1, "percentile": 100.0, "median_tone": 0.1}
    assert flags.peer_ranks({}) == {}


def test_low_rank_only_with_a_big_enough_group():
    small = {(c, "FY2027Q2"): block(t) for c, t in zip("ABC", (0.6, 0.5, 0.1))}
    assert names(flags.compute(small, no_history, [Q2]), ("C", "FY2027Q2")) == []
    big = {(c, "FY2027Q2"): block(t) for c, t in zip("ABCDE", (0.6, 0.5, 0.55, 0.45, 0.1))}
    res = flags.compute(big, no_history, [Q2])
    assert names(res, ("E", "FY2027Q2")) == ["low_rank"]
    assert res[("E", "FY2027Q2")]["peer_rank"]["group"] == flags.PEER_GROUP


def test_peer_ranks_use_sector_peer_group_when_enough_peers():
    blocks = {
        ("AXISBANK", "FY2027Q2"): block(0.65),
        ("HDFCBANK", "FY2027Q2"): block(0.55),
        ("ICICIBANK", "FY2027Q2"): block(0.45),
        ("KOTAKBANK", "FY2027Q2"): block(0.10),
        ("TCS", "FY2027Q2"): block(0.75),
        ("INFY", "FY2027Q2"): block(0.50),
    }
    res = flags.compute(blocks, no_history, [Q2])
    assert res[("KOTAKBANK", "FY2027Q2")]["peer_rank"] == {
        "rank": 4, "of": 4, "percentile": 0.0, "median_tone": 0.5, "group": "banks",
    }
    assert "low_rank" in names(res, ("KOTAKBANK", "FY2027Q2"))
    # Fewer than 4 IT peers analysed -> falls back to overall group
    assert res[("TCS", "FY2027Q2")]["peer_rank"]["group"] == flags.PEER_GROUP
    assert res[("TCS", "FY2027Q2")]["peer_rank"]["of"] == 6


# ── Storage ───────────────────────────────────────────────────────────────────

@pytest.fixture
def records(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "QUARTERLY_RECORDS_DIR", tmp_path / "records")
    return tmp_path / "records"


def test_update_flags_saves_once_and_loads_into_db(records):
    for c, (a, b) in {"A": (0.7, 0.4), "B": (0.5, 0.5), "C": (0.5, 0.55), "D": (0.6, 0.6)}.items():
        store.save_quarterly_block(c, Q1, block(a))
        store.save_quarterly_block(c, Q2, block(b))
    changed = flags.update_flags(list("ABCD"), PERIODS)
    assert set(changed) == set("ABCD")
    saved = store.load_record("A", Q2)["quarterly"]
    assert [f["flag"] for f in saved["flags"]] == ["tone_drop", "low_rank"] and saved["peer_rank"]["rank"] == 4
    assert flags.update_flags(list("ABCD"), PERIODS) == {}            # second run: nothing changes
    conn = sqlite3.connect(":memory:")
    n = flags.load_into_db(conn, store.all_records())
    assert n == 2 and flags.load_into_db(conn, store.all_records()) == 2     # reloading does not duplicate
    row = conn.execute("SELECT company, period, flag, peer_rank, peer_group_size, evidence FROM quarterly_flags "
                       "WHERE flag='tone_drop'").fetchone()
    assert row[:5] == ("A", "FY2027Q2", "tone_drop", 4, 4) and "earnings_call" in row[5]


# ── FinBERT accuracy check ────────────────────────────────────────────────────

def test_phrase_families():
    from src.quarterly.finbert_check import family_of
    assert family_of("Gross NPA came down to 1.2% this quarter.") == "cost_or_risk_down"
    assert family_of("Cost of funds declined by 9 basis points.") == "cost_or_risk_down"
    assert family_of("Rural demand remained muted.") == "muted"
    assert family_of("We saw some softness in discretionary spend.") == "softness"
    assert family_of("Revenue grew 12% year on year.") == "random"


def test_pick_is_half_trouble_phrases_without_repeats():
    from src.quarterly.finbert_check import pick
    pool = [{"company": "A", "period": "FY2027Q2", "file": "f", "part": "all",
             "sentence": f"Sentence {i} about the business and its plans for the year."} for i in range(300)]
    pool += [{"company": "A", "period": "FY2027Q2", "file": "f", "part": "all",
              "sentence": f"Demand stayed muted in region {i} this quarter."} for i in range(60)]
    rows = pick(pool, 40)
    assert len(rows) == 40 and len({r["sentence"] for r in rows}) == 40
    assert sum(r["family"] == "muted" for r in rows) >= 20
    assert [r["id"] for r in rows] == list(range(1, 41))
    assert pick(pool, 40) == rows                                     # seeded: the same sample again


def test_score_against_reviewed_labels():
    from src.quarterly.finbert_check import score
    rows = [{"family": "muted", "finbert": "neutral", "label": "negative"},
            {"family": "muted", "finbert": "negative", "label": "negative"},
            {"family": "random", "finbert": "positive", "label": "positive"},
            {"family": "random", "finbert": "neutral", "label": "neutral"},
            {"family": "random", "finbert": "neutral", "label": ""}]        # not reviewed: left out
    rep = score(rows)
    assert rep["n"] == 4 and rep["accuracy_pct"] == 75.0
    assert rep["by_family"]["muted"]["accuracy_pct"] == 50.0 and rep["polar_accuracy_pct"] == pytest.approx(66.7)
    assert rep["confusion"]["negative->neutral"] == 1


# ── Phrase rules before FinBERT ───────────────────────────────────────────────

@pytest.mark.parametrize("sentence, label", [
    ("Gross NPA came down to 1.2% from 1.4% last quarter.", "positive"),
    ("Our consolidated net debt declined to Rs 80,000 crores.", "positive"),
    ("Finance costs at Rs 500 crore, down by 20% year on year.", "positive"),
    ("The order inflows in the segment moderated due to project deferrals.", "negative"),
    ("Margin moderation of 120 bps due to the investment phase.", "negative"),
    ("Freight rates remained elevated through the quarter.", "negative"),
    ("Non-retail deposit costs have been elevated.", "negative"),
    ("We have seen some softness in customer upgrades.", "negative"),
    ("In this segment the industry headwinds continue to play out.", "negative"),
])
def test_phrase_rules(sentence, label):
    from src.quarterly.sentiment import override_for
    assert override_for(sentence)[1] == label


@pytest.mark.parametrize("sentence", [
    "Higher volumes helped offset elevated input costs.",                       # mixed: left to FinBERT
    "EBITDA held up despite a seasonally softer quarter.",
    "NIM could look lower, opex would look lower, credit cost could look lower.",   # hypothetical
    "The board met twice during the quarter to review strategy.",              # no rule
])
def test_phrase_rules_leave_mixed_and_plain_sentences_to_finbert(sentence):
    from src.quarterly.sentiment import override_for
    assert override_for(sentence) is None


def test_classify_uses_rules_before_the_model():
    from src.quarterly.sentiment import classify
    calls = []

    def model(texts, batch_size=16):
        calls.append(list(texts))
        return [{"label": "Neutral", "score": 0.8} for _ in texts]

    out = classify(["Gross NPA came down to 1.2% this quarter.", "We will hold the call at 4 pm today."], model)
    assert out[0] == ("positive", 0.9, "cost_or_risk_down") and out[1] == ("neutral", 0.8, None)
    assert calls == [["We will hold the call at 4 pm today."]]               # only the unmatched sentence


# ── Accuracy plan, steps 1-4: reference set, non-opinion text, direction pairs, Gemini for unsure sentences ──

@pytest.mark.parametrize("sentence", [
    "So are you already seeing disbursements growth pick up over there?",
    "Thank you.",
    "Good afternoon to those who have joined in.",
    "The next question is from the line of an analyst at a brokerage.",
    "Statements in this release describing our objectives are forward-looking statements.",
])
def test_non_opinion_text_is_neutral(sentence):
    from src.quarterly.sentiment import override_for
    assert override_for(sentence) == ("non_opinion", "neutral")


def test_tag_questions_and_footers():
    from src.quarterly.sentiment import non_opinion, sentences
    assert not non_opinion("It still remains in the single digit there, right?")      # a statement, left to FinBERT
    text = ("We grew well this quarter overall. Page 8 of 22 Bajaj Finance Limited July 30, 2026 Look, as "
            "the risk costs are going down, we are accelerating momentum. Page 3 of 11 • TCS and a partner "
            "have opened a new centre in Mexico City.")
    out = sentences(text)
    assert out[1] == "Look, as the risk costs are going down, we are accelerating momentum."
    assert out[2].startswith("• TCS and a partner") and not any("Page" in s for s in out)


@pytest.mark.parametrize("sentence, label", [
    ("Revenue grew 12% year on year to a new high.", "positive"),
    ("We saw higher ECL provisioning in the quarter.", "negative"),
    ("Lower credit costs supported the quarter's profit.", "positive"),
    ("Loan growth moderated to 11% in the quarter.", "negative"),
    ("Upstream segment EBITDA was impacted by lower volumes and prices.", "negative"),
    ("So overall we expect EBITDA to be better in 4Q compared to 3Q.", "positive"),
    ("But the non-retail deposit costs have been elevated.", "negative"),     # an opening "But" is ignored
])
def test_direction_pairs(sentence, label):
    from src.quarterly.sentiment import direction_pair
    assert direction_pair(sentence) == label


@pytest.mark.parametrize("sentence", [
    "Revenue rose 8% and costs rose 11% in the quarter.",                   # the pairs disagree
    "So, the total premium growth is lower than the total sum assured growth.",   # a comparison
    "So both growth and profitability, we keep a very sharp eye on.",       # no measure moved
    "Margins did not decline this quarter.",                                 # negation
    "Revenue could grow faster if demand picks up.",                         # hedge
])
def test_direction_pairs_leave_unclear_sentences_to_finbert(sentence):
    from src.quarterly.sentiment import direction_pair
    assert direction_pair(sentence) is None


def _unsure_model(texts, batch_size=16):
    return [{"label": "Neutral", "score": 0.55} if "customers" in t else {"label": "Positive", "score": 0.95}
            for t in texts]


def test_classify_sends_unsure_sentences_to_gemini(monkeypatch):
    from src.quarterly import sentiment as sm
    prompts = []

    def fake_gemini(prompt, **kw):
        prompts.append(prompt)
        return '[{"id": 1, "label": "positive"}]'

    monkeypatch.setattr(sm, "gemini", fake_gemini)
    sents = ["We now expect 17 to 18 million customers to be added this year.",
             "The company delivered its best ever quarter on every count we track."]
    out = sm.classify(sents, _unsure_model, use_llm=True)
    assert out[0] == ("positive", sm.LLM_SCORE, "gemini") and out[1] == ("positive", 0.95, None)
    assert len(prompts) == 1 and "17 to 18 million" in prompts[0] and "best ever" not in prompts[0]
    assert sm.classify(sents, _unsure_model)[0] == ("neutral", 0.55, None)          # off by default
    s = sm.score_text(" ".join(sents), use_llm=True) if sm._finbert() else None
    assert s is None or "n_llm_labelled" in s


def test_classify_keeps_finbert_when_gemini_is_off(monkeypatch):
    from src.common.llm import LLMUnavailable
    from src.quarterly import sentiment as sm

    def off(prompt, **kw):
        raise LLMUnavailable("off")

    monkeypatch.setattr(sm, "gemini", off)
    out = sm.classify(["We now expect 17 to 18 million customers to be added this year."], _unsure_model, use_llm=True)
    assert out == [("neutral", 0.55, None)]


def test_reference_review_marks_disagreements_and_keeps_settled_labels():
    rows = [{"id": "1", "gemini": "positive", "gemini_b": "positive", "finbert": "positive", "label": ""},
            {"id": "2", "gemini": "positive", "gemini_b": "neutral", "finbert": "positive", "label": ""},
            {"id": "3", "gemini": "negative", "gemini_b": "negative", "finbert": "neutral", "label": "",
             "review": "yes"},
            {"id": "4", "gemini": "negative", "gemini_b": "", "finbert": "negative", "label": "negative",
             "review": "yes"}]
    from src.quarterly import finbert_check as fc
    out = fc.mark_review(rows)
    by = {r["id"]: r for r in out}
    assert by["1"]["review"] == "" and by["1"]["label"] == "positive"
    assert by["2"]["review"] == "yes" and by["2"]["label"] == "" and by["3"]["review"] == "yes"
    assert by["4"]["label"] == "negative"                                   # the reviewer's label is kept
    assert [r["id"] for r in out][:3] == ["2", "3", "4"]                    # rows to review first


def test_clip_call_preserves_beginning_middle_and_end():
    from src.quarterly.sentiment import _clip_call
    text = ("OPENING " * 50) + ("MIDDLE_QA " * 50) + ("CLOSING " * 50)
    clipped = _clip_call(text, 300)
    assert len(clipped) <= 320
    assert "OPENING" in clipped and "MIDDLE_QA" in clipped and "CLOSING" in clipped
