"""Unit tests for fscars.validation.outcome."""

from __future__ import annotations

import pytest

from fscars.validation.outcome import (
    PROVENANCE_RANKS,
    VALID_OUTCOMES,
    OutcomeMarker,
    outcome_stats,
)


def _fire(eid: str, scar: str, **extra) -> dict:
    return {"event_id": eid, "scar_id": scar, **extra}


def test_classify_one_returns_none_without_classifier():
    marker = OutcomeMarker()
    assert marker.classify_one(_fire("e1", "scar_x")) is None


def test_register_and_classify_one():
    marker = OutcomeMarker()
    marker.register("scar_x", lambda f: ("error_prevented", "r"))
    assert marker.classify_one(_fire("e1", "scar_x")) == ("error_prevented", "r")


def test_invalid_outcome_raises():
    marker = OutcomeMarker()
    marker.register("scar_x", lambda f: ("invalid_outcome", "r"))
    with pytest.raises(ValueError):
        marker.classify_one(_fire("e1", "scar_x"))


def test_classify_many_skips_human_marked():
    marker = OutcomeMarker()
    marker.register("scar_x", lambda f: ("error_prevented", "r"))
    fires = [
        _fire("e1", "scar_x"),
        _fire("e2", "scar_x", outcome="false_positive", reviewed_by_human=True),
    ]
    decisions = marker.classify_many(fires)
    assert decisions[0] == ("error_prevented", "r")
    assert decisions[1] is None


def test_classify_many_can_force_through_human_marks():
    marker = OutcomeMarker()
    marker.register("scar_x", lambda f: ("error_prevented", "r"))
    fires = [_fire("e1", "scar_x", outcome="false_positive", reviewed_by_human=True)]
    decisions = marker.classify_many(fires, skip_marked=False)
    assert decisions[0] == ("error_prevented", "r")


def test_apply_mutates_fires():
    marker = OutcomeMarker()
    fires = [_fire("e1", "scar_x")]
    decisions = [("error_prevented", "r")]
    n = marker.apply(fires, decisions, timestamp="t", marker="batch")
    assert n == 1
    assert fires[0]["outcome"] == "error_prevented"
    assert fires[0]["outcome_marked_by"] == "batch"
    assert fires[0]["outcome_reason"] == "r"
    assert fires[0]["outcome_marked_at"] == "t"


def test_apply_skips_none_decisions():
    marker = OutcomeMarker()
    fires = [_fire("e1", "scar_x")]
    n = marker.apply(fires, [None], timestamp="t")
    assert n == 0
    assert "outcome" not in fires[0]


def test_apply_length_mismatch_raises():
    marker = OutcomeMarker()
    with pytest.raises(ValueError):
        marker.apply([_fire("e1", "scar_x")], [], timestamp="t")


def test_mark_manually_sets_human_flag():
    marker = OutcomeMarker()
    fires = [_fire("e1", "scar_x"), _fire("e2", "scar_x")]
    ok = marker.mark_manually(fires, "e2", "error_prevented", timestamp="t")
    assert ok is True
    assert fires[1]["outcome"] == "error_prevented"
    assert fires[1]["reviewed_by_human"] is True
    assert fires[1]["outcome_marked_by"] == "manual"


def test_mark_manually_not_found():
    marker = OutcomeMarker()
    fires = [_fire("e1", "scar_x")]
    assert marker.mark_manually(fires, "missing", "error_prevented") is False


def test_mark_manually_rejects_invalid_outcome():
    marker = OutcomeMarker()
    fires = [_fire("e1", "scar_x")]
    with pytest.raises(ValueError):
        marker.mark_manually(fires, "e1", "bogus")


def test_outcome_stats_aggregation():
    fires = [
        _fire("e1", "scar_x", outcome="error_prevented"),
        _fire("e2", "scar_x", outcome="false_positive"),
        _fire("e3", "scar_x"),  # no outcome → unknown
        _fire("e4", "scar_y", outcome="error_prevented"),
    ]
    stats = outcome_stats(fires)
    assert stats["scar_x"]["error_prevented"] == 1
    assert stats["scar_x"]["false_positive"] == 1
    assert stats["scar_x"]["unknown"] == 1
    assert stats["scar_x"]["total"] == 3
    assert stats["scar_y"]["error_prevented"] == 1


def test_valid_outcomes_contains_required_set():
    assert "error_prevented" in VALID_OUTCOMES
    assert "false_positive" in VALID_OUTCOMES
    assert "unknown" in VALID_OUTCOMES


# --- provenance precedence -------------------------------------------------
#
# Regression: a batch run used to reduce a specialized marker's labels to
# whatever the batch classifier returned, because the skip rule only looked at
# `reviewed_by_human`. The batch classifier legitimately returns "unknown" for
# fires it cannot judge, so the labels were deleted rather than disputed.


def _specialized_marker() -> OutcomeMarker:
    """A batch marker that returns unknown — the shape that caused the loss."""
    marker = OutcomeMarker(specialized_markers=frozenset({"reconstruct_scar_x"}))
    marker.register("scar_x", lambda f: ("unknown", "cannot judge"))
    return marker


def test_batch_does_not_overwrite_specialized_outcome():
    marker = _specialized_marker()
    fires = [
        _fire("e1", "scar_x", outcome="error_prevented",
              outcome_marked_by="reconstruct_scar_x"),
    ]
    assert marker.classify_many(fires) == [None]


def test_specialized_outcome_survives_two_batch_runs():
    marker = _specialized_marker()
    fires = [
        _fire("e1", "scar_x", outcome="error_despite_fire",
              outcome_marked_by="reconstruct_scar_x"),
    ]
    for _ in range(2):
        marker.apply(fires, marker.classify_many(fires), timestamp="t")
    assert fires[0]["outcome"] == "error_despite_fire"
    assert fires[0]["outcome_marked_by"] == "reconstruct_scar_x"


def test_explicit_provenance_protects_without_registration():
    """A row stamped by apply(provenance=...) needs no registry entry."""
    writer = OutcomeMarker()
    fires = [_fire("e1", "scar_x")]
    writer.apply(fires, [("error_prevented", "r")], timestamp="t",
                 marker="reconstruct_scar_x", provenance="specialized")
    assert fires[0]["outcome_provenance"] == "specialized"

    unaware = OutcomeMarker()  # no specialized_markers configured
    unaware.register("scar_x", lambda f: ("unknown", "cannot judge"))
    assert unaware.classify_many(fires) == [None]


def test_manual_beats_specialized_beats_auto():
    marker = OutcomeMarker(specialized_markers=frozenset({"spec"}))
    auto = _fire("a", "s", outcome="error_prevented", outcome_marked_by="auto_classify_rules")
    spec = _fire("b", "s", outcome="error_prevented", outcome_marked_by="spec")
    manual = _fire("c", "s", outcome="error_prevented", outcome_marked_by="manual",
                   reviewed_by_human=True)

    assert marker.may_overwrite(auto, "specialized") is True
    assert marker.may_overwrite(spec, "auto") is False
    assert marker.may_overwrite(spec, "manual") is True
    assert marker.may_overwrite(manual, "specialized") is False
    assert marker.may_overwrite(manual, "auto") is False


def test_unknown_outcome_protects_nothing():
    marker = OutcomeMarker(specialized_markers=frozenset({"spec"}))
    for fire in (
        _fire("a", "s", outcome="unknown", outcome_marked_by="spec"),
        _fire("b", "s", outcome_marked_by="spec"),
    ):
        assert marker.may_overwrite(fire, "auto") is True


def test_same_provenance_may_rerun():
    marker = OutcomeMarker(specialized_markers=frozenset({"spec"}))
    spec = _fire("a", "s", outcome="error_prevented", outcome_marked_by="spec")
    assert marker.may_overwrite(spec, "specialized") is True


def test_provenance_of_falls_back_for_legacy_rows():
    marker = OutcomeMarker(specialized_markers=frozenset({"spec"}))
    assert marker.provenance_of(_fire("a", "s", outcome_marked_by="spec")) == "specialized"
    assert marker.provenance_of(_fire("b", "s", outcome_marked_by="whatever")) == "auto"
    assert marker.provenance_of(_fire("c", "s", reviewed_by_human=True)) == "manual"
    assert marker.provenance_of(_fire("d", "s")) == "none"


def test_unregistered_specialized_marker_is_not_protected():
    """Characterization, not regression: this also passes against v0.8.0.

    It pins the opt-in boundary — an undeclared producer stays overwritable —
    so the limit is explicit rather than assumed. `unprotected_overwrites`
    exists to surface exactly these rows.
    """
    marker = OutcomeMarker()  # forgot to register the marker name
    marker.register("scar_x", lambda f: ("unknown", "cannot judge"))
    fires = [_fire("e1", "scar_x", outcome="error_prevented",
                   outcome_marked_by="reconstruct_scar_x")]
    assert marker.classify_many(fires) == [("unknown", "cannot judge")]


def test_skip_marked_false_still_forces_through_specialized():
    """Characterization, not regression: also passes against v0.8.0."""
    marker = _specialized_marker()
    fires = [_fire("e1", "scar_x", outcome="error_prevented",
                   outcome_marked_by="reconstruct_scar_x")]
    assert marker.classify_many(fires, skip_marked=False) == [("unknown", "cannot judge")]


def test_invalid_provenance_raises():
    marker = OutcomeMarker()
    with pytest.raises(ValueError):
        marker.may_overwrite(_fire("e1", "s", outcome="error_prevented"), "bogus")
    with pytest.raises(ValueError):
        marker.apply([_fire("e1", "s")], [("error_prevented", "r")],
                     timestamp="t", provenance="bogus")


def test_provenance_ranks_are_totally_ordered():
    assert (PROVENANCE_RANKS["manual"] > PROVENANCE_RANKS["specialized"]
            > PROVENANCE_RANKS["auto"] > PROVENANCE_RANKS["none"])


# --- findings from the cold audit of this change ---------------------------


def test_apply_refuses_to_overwrite_higher_rank():
    """P0: the documented specialized path must not delete a human label."""
    marker = OutcomeMarker(specialized_markers=frozenset({"reconstruct_scar_x"}))
    fires = [_fire("e1", "scar_x")]
    marker.mark_manually(fires, "e1", "false_positive", timestamp="t0")

    written = marker.apply(fires, [("error_prevented", "reconstructed")],
                           marker="reconstruct_scar_x",
                           provenance="specialized", timestamp="t1")

    assert written == 0
    assert fires[0]["outcome"] == "false_positive"
    assert fires[0]["outcome_provenance"] == "manual"


def test_apply_force_bypasses_precedence():
    marker = OutcomeMarker()
    fires = [_fire("e1", "scar_x")]
    marker.mark_manually(fires, "e1", "false_positive", timestamp="t0")

    written = marker.apply(fires, [("error_prevented", "rebuild")],
                           marker="rebuild", provenance="specialized",
                           timestamp="t1", force=True)

    assert written == 1
    assert fires[0]["outcome"] == "error_prevented"


def test_apply_rejects_none_provenance():
    marker = OutcomeMarker()
    with pytest.raises(ValueError):
        marker.apply([_fire("e1", "s")], [("error_prevented", "r")],
                     timestamp="t", provenance="none")


def test_provenance_is_revised_upward_only():
    """P1: a stamped "auto" must not strip a human row's protection."""
    marker = OutcomeMarker()
    fire = _fire("e1", "scar_x", outcome="false_positive",
                 reviewed_by_human=True, outcome_marked_by="auto_classify_rules",
                 outcome_provenance="auto")

    assert marker.provenance_of(fire) == "manual"
    assert marker.may_overwrite(fire, "auto") is False


def test_unrecognized_provenance_fails_closed():
    """P1: an unknown rank must not be sunk to auto and deleted."""
    marker = OutcomeMarker()
    marker.register("scar_x", lambda f: ("unknown", "cannot judge"))
    for value in ("specialised", "curated", "SPECIALIZED", " specialized"):
        fire = _fire("e1", "scar_x", outcome="error_prevented",
                     outcome_marked_by="whoever", outcome_provenance=value)
        assert marker.may_overwrite(fire, "auto") is False, value
        assert marker.classify_many([fire]) == [None], value


def test_mark_manually_stamps_provenance():
    marker = OutcomeMarker()
    fires = [_fire("e1", "scar_x")]
    marker.mark_manually(fires, "e1", "error_prevented", timestamp="t")
    assert fires[0]["outcome_provenance"] == "manual"


def test_unprotected_overwrites_reports_the_incident_shape():
    """The opt-in gap must be observable, since its failure is silent."""
    marker = OutcomeMarker()  # producer not declared
    at_risk = _fire("e1", "scar_x", outcome="error_prevented",
                    outcome_marked_by="reconstruct_scar_x")
    safe_batch = _fire("e2", "scar_x", outcome="error_prevented",
                       outcome_marked_by="auto_classify_rules")
    safe_unknown = _fire("e3", "scar_x", outcome="unknown",
                         outcome_marked_by="reconstruct_scar_x")
    safe_human = _fire("e4", "scar_x", outcome="error_prevented",
                       outcome_marked_by="manual", reviewed_by_human=True)

    found = marker.unprotected_overwrites(
        [at_risk, safe_batch, safe_unknown, safe_human])
    assert [f["event_id"] for f in found] == ["e1"]

    declared = OutcomeMarker(specialized_markers=frozenset({"reconstruct_scar_x"}))
    assert declared.unprotected_overwrites([at_risk]) == []


# --- findings from the round-2 cold audit ----------------------------------


def test_rebuild_path_needs_force_end_to_end():
    """P1-A: classify_many(skip_marked=False) alone no longer rebuilds.

    apply() re-checks precedence, so the documented rebuild is the pair
    skip_marked=False + force=True. Pinned end to end because the round-1
    test stopped at classify_many and let this regression through.
    """
    marker = OutcomeMarker(specialized_markers=frozenset({"spec"}))
    marker.register("scar_x", lambda f: ("error_despite_fire", "rebuilt"))

    def population():
        return [
            _fire("m", "scar_x", outcome="error_prevented",
                  outcome_marked_by="manual", reviewed_by_human=True),
            _fire("s", "scar_x", outcome="false_positive", outcome_marked_by="spec"),
            _fire("u", "scar_x"),
        ]

    fires = population()
    assert marker.apply(fires, marker.classify_many(fires, skip_marked=False)) == 1

    fires = population()
    written = marker.apply(fires, marker.classify_many(fires, skip_marked=False),
                           force=True)
    assert written == 3
    assert {f["outcome"] for f in fires} == {"error_despite_fire"}


def test_non_manual_write_drops_the_human_flag():
    """P1-C: a machine label must not keep wearing reviewed_by_human."""
    marker = OutcomeMarker()
    fires = [_fire("e1", "scar_x")]
    marker.mark_manually(fires, "e1", "false_positive", timestamp="t0")

    marker.apply(fires, [("error_prevented", "rebuild")], timestamp="t1",
                 provenance="auto", force=True)

    assert "reviewed_by_human" not in fires[0]
    assert marker.provenance_of(fires[0]) == "auto"
    assert marker.may_overwrite(fires[0], "auto") is True


def test_manual_write_keeps_the_human_flag():
    marker = OutcomeMarker()
    fires = [_fire("e1", "scar_x")]
    marker.mark_manually(fires, "e1", "false_positive", timestamp="t0")
    marker.apply(fires, [("error_prevented", "second look")], timestamp="t1",
                 marker="manual", provenance="manual")
    assert fires[0]["reviewed_by_human"] is True


def test_marked_by_manual_alone_ranks_manual():
    """P2-1: the one behaviour change the CHANGELOG claims, pinned."""
    marker = OutcomeMarker()
    fire = _fire("e1", "scar_x", outcome="error_prevented",
                 outcome_marked_by="manual")  # no reviewed_by_human
    assert marker.provenance_of(fire) == "manual"
    assert marker.may_overwrite(fire, "auto") is False


def test_unprotected_overwrites_sees_rows_without_a_producer():
    """P1-E: an orphan label is at risk and must not be reported as safe."""
    marker = OutcomeMarker()
    orphan = _fire("e9", "scar_x", outcome="error_prevented")
    assert marker.may_overwrite(orphan, "auto") is True
    assert marker.unprotected_overwrites([orphan]) == [orphan]


def test_unprotected_overwrites_honours_a_custom_batch_marker():
    """P2-2: the guard must not flag the batch's own rows."""
    marker = OutcomeMarker()
    own = _fire("e1", "scar_x", outcome="error_prevented",
                outcome_marked_by="monthly_batch")
    assert marker.unprotected_overwrites([own]) == [own]
    assert marker.unprotected_overwrites([own], batch_marker="monthly_batch") == []


def test_non_string_provenance_field_fails_closed():
    """P2-3: a JSON list in the field must not raise, and must not open."""
    marker = OutcomeMarker()
    fire = _fire("e1", "scar_x", outcome="error_prevented",
                 outcome_marked_by="spec", outcome_provenance=[])
    assert marker.provenance_of(fire) == "auto"
    fire["reviewed_by_human"] = True
    assert marker.provenance_of(fire) == "manual"


def test_same_rank_producers_do_not_protect_each_other():
    """P1-D: rank decides, not identity. Documented, not accidental."""
    marker = OutcomeMarker(specialized_markers=frozenset({"rec_a", "rec_b"}))
    fire = _fire("e1", "scar_x", outcome="error_prevented", outcome_marked_by="rec_a")
    assert marker.may_overwrite(fire, "specialized") is True
    assert marker.unprotected_overwrites([fire]) == []
