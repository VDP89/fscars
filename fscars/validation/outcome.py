"""Retroactive outcome marker for hook fires.

Once a hook has fired, its *outcome* is not yet known. Some fires actually
prevented an error; others were noise. This module lets an operator (or a
batch heuristic) annotate each fire with one of five outcomes so coverage
and precision metrics can be computed downstream:

* ``error_prevented`` — fire caught a real error.
* ``false_positive`` — fire was noise; no error existed.
* ``error_repeated`` — hook did not fire and the error happened anyway
  (used when retroactively pairing fires with missed opportunities).
* ``error_despite_fire`` — hook fired but the error still slipped through.
* ``unknown`` — not yet classified.

The :class:`OutcomeMarker` is a registry of per-scar classifiers. Each
classifier is any callable that takes a fire dict and returns
``(outcome, reason)``. fscars does not ship domain heuristics — callers
register their own.

Outcomes are written by more than one producer: a human marking one fire by
hand, a specialized marker that reconstructs a specific scar's outcome from
richer evidence, and the batch classifier registered here. When two producers
disagree about the same fire, **provenance decides**::

    manual  >  specialized  >  auto  >  none

Without that rule a batch run silently reduces a specialized marker's work to
``unknown``, because the batch classifier legitimately returns ``unknown`` for
fires it cannot judge. The loss is invisible: the row still exists, the count
still moves, and only a diff against a pre-run backup shows the deletion. A
production deployment lost three months of labels to exactly this before the
backups revealed it — see ``docs/advanced_validation.md``.

The rule is enforced on both paths that can destroy a label: :meth:`
OutcomeMarker.classify_many` skips what it may not overwrite, and
:meth:`OutcomeMarker.apply` refuses the write itself. Protection of a
*pre-existing* row is opt-in — declare the producer in
``specialized_markers`` — so :meth:`OutcomeMarker.unprotected_overwrites`
reports what a run would still delete.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

VALID_OUTCOMES: tuple[str, ...] = (
    "unknown",
    "error_prevented",
    "false_positive",
    "error_repeated",
    "error_despite_fire",
)

OutcomeDecision = tuple[str, str]  # (outcome, reason)
OutcomeClassifier = Callable[[dict[str, Any]], OutcomeDecision]

#: Who wrote an outcome, ranked. A producer may only overwrite an outcome
#: written by a strictly lower rank — or one it wrote itself.
PROVENANCE_RANKS: dict[str, int] = {
    "manual": 40,
    "specialized": 30,
    "auto": 20,
    "none": 0,
}


@dataclass
class OutcomeMarker:
    """Registry of per-scar fire classifiers.

    Attributes:
        classifiers: ``scar_id → callable(fire) → (outcome, reason)``.
        scar_id_field, event_id_field: Field names on the fire dict.
        valid_outcomes: Allowed outcome strings. Callers may extend this
            tuple if their domain needs more granularity.
        specialized_markers: ``outcome_marked_by`` values that rank as
            ``"specialized"``. Register a marker here **before** it writes to
            production, or its labels rank as ``"auto"`` and the next batch
            run overwrites them. Fires written through :meth:`apply` with
            ``provenance="specialized"`` carry the rank on the row itself and
            are protected without registration.
    """

    classifiers: dict[str, OutcomeClassifier] = field(default_factory=dict)
    scar_id_field: str = "scar_id"
    event_id_field: str = "event_id"
    valid_outcomes: tuple[str, ...] = VALID_OUTCOMES
    specialized_markers: frozenset[str] = frozenset()

    def register(self, scar_id: str, classifier: OutcomeClassifier) -> None:
        self.classifiers[scar_id] = classifier

    def provenance_of(self, fire: dict[str, Any]) -> str:
        """Rank name of whoever wrote this fire's current outcome.

        Reads every available signal — the explicit ``outcome_provenance``
        field, the human review flag, and :attr:`specialized_markers` for rows
        written before that field existed — and returns the **highest** rank
        any of them supports. Provenance is revised upward only.

        An ``outcome_provenance`` value this version does not recognise fails
        closed: it ranks as ``"manual"`` rather than being sunk to ``"auto"``,
        so an unknown producer's label is never silently overwritten.
        """
        candidates = ["none"]

        explicit = fire.get("outcome_provenance")
        if not isinstance(explicit, str):
            explicit = None  # a non-string field is not a rank; fail closed below
        elif explicit in PROVENANCE_RANKS:
            candidates.append(explicit)
        elif explicit:
            # Fail closed. An unrecognised value is a rank this version does
            # not know — a newer fscars, a British spelling, a hand-edited
            # row. Sinking it to "auto" would let the batch delete it, which
            # is the exact failure this module exists to prevent.
            candidates.append("manual")

        if fire.get("reviewed_by_human") or fire.get("outcome_marked_by") == "manual":
            candidates.append("manual")

        marked_by = fire.get("outcome_marked_by")
        if marked_by in self.specialized_markers:
            candidates.append("specialized")
        elif marked_by:
            candidates.append("auto")

        # The highest evidence wins, never the first one found: provenance may
        # only ever be revised upward. Returning the first match let a stamped
        # `outcome_provenance="auto"` mask a `reviewed_by_human` row and strip
        # its protection permanently.
        return max(candidates, key=PROVENANCE_RANKS.__getitem__)

    def may_overwrite(self, fire: dict[str, Any], provenance: str) -> bool:
        """True if a write of rank ``provenance`` may replace this outcome.

        An absent or ``unknown`` outcome protects nothing. A producer may
        always rewrite its own rank (a legitimate re-run). Otherwise the
        incoming rank must be strictly higher.
        """
        if provenance not in PROVENANCE_RANKS:
            raise ValueError(
                f"unknown provenance {provenance!r}; "
                f"allowed: {sorted(PROVENANCE_RANKS)}"
            )
        outcome = fire.get("outcome")
        if not outcome or outcome == "unknown":
            return True
        current = self.provenance_of(fire)
        if provenance == current:
            return True
        return PROVENANCE_RANKS[provenance] > PROVENANCE_RANKS[current]

    def classify_one(self, fire: dict[str, Any]) -> OutcomeDecision | None:
        clf = self.classifiers.get(fire.get(self.scar_id_field, ""))
        if clf is None:
            return None
        outcome, reason = clf(fire)
        if outcome not in self.valid_outcomes:
            raise ValueError(
                f"classifier returned invalid outcome {outcome!r}; "
                f"allowed: {self.valid_outcomes}"
            )
        return outcome, reason

    def unprotected_overwrites(
        self,
        fires: Iterable[dict[str, Any]],
        *,
        batch_marker: str = "auto_classify_rules",
    ) -> list[dict[str, Any]]:
        """Fires a batch pass would overwrite despite another producer's label.

        This is the signature of the incident this module exists to prevent: a
        non-``unknown`` outcome, written by some ``outcome_marked_by`` other
        than this batch's, that nothing currently protects — because the
        producer was never declared in :attr:`specialized_markers` and the row
        carries no ``outcome_provenance``.

        Protection is opt-in, so an operator who upgrades without declaring
        their marker keeps losing labels exactly as before. Call this before a
        batch run and assert it is empty, or log what it returns; a silent
        deletion is the failure mode, so silence is not evidence of safety.
        """
        at_risk = []
        for fire in fires:
            outcome = fire.get("outcome")
            if not outcome or outcome == "unknown":
                continue
            if fire.get("outcome_marked_by") == batch_marker:
                continue  # this batch's own row; re-running over it is legitimate
            if self.may_overwrite(fire, "auto"):
                at_risk.append(fire)
        return at_risk

    def classify_many(
        self,
        fires: Iterable[dict[str, Any]],
        *,
        skip_marked: bool = True,
    ) -> list[OutcomeDecision | None]:
        """Classify each fire.

        With ``skip_marked=True`` (the default) a fire is skipped when this
        batch run — rank ``"auto"`` — is not allowed to overwrite the outcome
        already on it. That protects human marks *and* specialized ones. With
        ``skip_marked=False`` every fire is classified and precedence is not
        consulted; use it only to deliberately rebuild a population.
        """
        out: list[OutcomeDecision | None] = []
        for fire in fires:
            if skip_marked and not self.may_overwrite(fire, "auto"):
                out.append(None)
                continue
            out.append(self.classify_one(fire))
        return out

    def apply(
        self,
        fires: list[dict[str, Any]],
        decisions: list[OutcomeDecision | None],
        *,
        marker: str = "auto_classify_rules",
        timestamp: str | None = None,
        provenance: str = "auto",
        force: bool = False,
    ) -> int:
        """Mutate ``fires`` with outcome metadata. Returns rows updated.

        ``provenance`` stamps each written row with its rank, so a later run
        can tell who wrote it without consulting a registry. Pass
        ``provenance="specialized"`` from a marker that reconstructs outcomes
        from richer evidence than the batch classifier has.

        **Precedence is enforced here, not only at classify time.** A row whose
        current outcome outranks ``provenance`` is skipped and not counted, so
        a specialized marker cannot delete a human label by writing over it.
        Pass ``force=True`` to bypass the check for a deliberate rebuild —
        that is the only path that can lower a row's rank.
        """
        if provenance not in PROVENANCE_RANKS:
            raise ValueError(
                f"unknown provenance {provenance!r}; "
                f"allowed: {sorted(PROVENANCE_RANKS)}"
            )
        if provenance == "none":
            raise ValueError(
                "'none' is a read sentinel for an unwritten outcome, "
                "not a producer; pass a real provenance to write"
            )
        if timestamp is None:
            timestamp = datetime.now(timezone.utc).isoformat()
        if len(fires) != len(decisions):
            raise ValueError(
                f"fires and decisions length mismatch: "
                f"{len(fires)} vs {len(decisions)}"
            )
        n = 0
        for fire, dec in zip(fires, decisions, strict=False):
            if dec is None:
                continue
            if not force and not self.may_overwrite(fire, provenance):
                continue
            outcome, reason = dec
            fire["outcome"] = outcome
            fire["outcome_marked_at"] = timestamp
            if provenance != "manual":
                # Do not leave a machine label wearing the human flag: it would
                # read as manual forever, freeze the row at the top rank, and
                # make `force` unable to lower it — the claim this docstring
                # makes. Drop the flag when a non-manual producer writes.
                fire.pop("reviewed_by_human", None)
            fire["outcome_marked_by"] = marker
            fire["outcome_provenance"] = provenance
            fire["outcome_reason"] = reason
            n += 1
        return n

    def mark_manually(
        self,
        fires: list[dict[str, Any]],
        event_id: str,
        outcome: str,
        *,
        timestamp: str | None = None,
    ) -> bool:
        """Set ``outcome`` on the matching fire. Returns True if found.

        Manual marks set both ``reviewed_by_human=True`` and
        ``outcome_provenance="manual"`` — the top rank — so subsequent batch
        passes skip them. Marking ``"unknown"`` by hand is allowed but
        protects nothing: an ``unknown`` outcome is always overwritable.
        """
        if outcome not in self.valid_outcomes:
            raise ValueError(
                f"outcome must be one of {self.valid_outcomes}, got {outcome!r}"
            )
        if timestamp is None:
            timestamp = datetime.now(timezone.utc).isoformat()
        for fire in fires:
            if fire.get(self.event_id_field) == event_id:
                fire["outcome"] = outcome
                fire["outcome_marked_at"] = timestamp
                fire["outcome_marked_by"] = "manual"
                fire["outcome_provenance"] = "manual"
                fire["reviewed_by_human"] = True
                return True
        return False


def outcome_stats(
    fires: list[dict[str, Any]],
    *,
    scar_id_field: str = "scar_id",
) -> dict[str, dict[str, int]]:
    """Aggregate ``{scar_id: {outcome: count, ..., "total": N}}``. Fires
    without an explicit ``outcome`` field count as ``"unknown"``.
    """
    out: dict[str, dict[str, int]] = {}
    for fire in fires:
        scar = fire.get(scar_id_field, "?")
        outcome = fire.get("outcome") or "unknown"
        bucket = out.setdefault(scar, Counter())
        bucket[outcome] += 1
        bucket["total"] += 1
    return {scar: dict(counter) for scar, counter in out.items()}


__all__ = [
    "PROVENANCE_RANKS",
    "VALID_OUTCOMES",
    "OutcomeClassifier",
    "OutcomeDecision",
    "OutcomeMarker",
    "outcome_stats",
]
