"""Pure proposal policy. It cannot spend a ledger entry or authorize a route."""
from dataclasses import dataclass
from enum import Enum, IntEnum


class Support(IntEnum):
    NONE = 0
    PARTIAL = 1
    DIRECT = 2


@dataclass(frozen=True)
class Facet:
    id: str
    weight: int
    essential: bool = False


@dataclass(frozen=True)
class Evidence:
    facet_id: str
    origin_id: str
    support: Support
    conflict: bool = False


@dataclass(frozen=True)
class Gate:
    automatic_enabled: bool = False
    scope_authorized: bool = False
    cancelled: bool = False
    deadline_reached: bool = False
    extra_rounds_used: int = 0
    extra_calls_used: int = 0
    exploration_calls_left: int = 0
    fresh_candidate: bool = False


class Stop(str, Enum):
    CANCELLED = "cancelled"
    DEADLINE = "deadline"
    SATISFIED = "satisfied"
    AUTOMATIC_DISABLED = "automatic_disabled"
    NOT_AUTHORIZED = "not_authorized"
    BUDGET = "budget"
    NO_NEW_CANDIDATE = "no_new_candidate"
    PROPOSE = "propose"


@dataclass(frozen=True)
class Decision:
    earned: int
    possible: int
    gaps: tuple[str, ...]
    essential_gaps: tuple[str, ...]
    conflicts: tuple[str, ...]
    reason: Stop
    max_ledger_calls: int = 0

    @property
    def displayed_percent(self) -> int:
        return 100 * self.earned // self.possible


def evaluate(facets: tuple[Facet, ...], evidence: tuple[Evidence, ...], gate: Gate) -> Decision:
    """Ids/lineage/support are already verified by a trusted caller, not a model."""
    if not 1 <= len(facets) <= 32 or len(evidence) > 1024:
        raise ValueError("Coverage input outside bounds")
    known = set()
    for facet in facets:
        if (not isinstance(facet.id, str) or not 1 <= len(facet.id) <= 128
                or facet.id in known or type(facet.weight) is not int or not 1 <= facet.weight <= 8
                or type(facet.essential) is not bool):
            raise ValueError("Invalid facet")
        known.add(facet.id)
    unique: dict[tuple[str, str], Support] = {}
    contests: set[str] = set()
    for item in evidence:
        if (item.facet_id not in known or not isinstance(item.origin_id, str)
                or not 1 <= len(item.origin_id) <= 128 or not isinstance(item.support, Support)
                or type(item.conflict) is not bool):
            raise ValueError("Invalid evidence")
        key = item.facet_id, item.origin_id
        unique[key] = max(unique.get(key, Support.NONE), item.support)
        if item.conflict:
            contests.add(item.facet_id)

    strongest = {id_: Support.NONE for id_ in known}
    for (id_, _), level in unique.items():
        strongest[id_] = max(strongest[id_], level)
    possible = sum(2 * facet.weight for facet in facets)
    earned = sum(facet.weight * strongest[facet.id] for facet in facets if facet.id not in contests)
    gaps = tuple(f.id for f in facets if strongest[f.id] != Support.DIRECT or f.id in contests)
    essential = tuple(f.id for f in facets if f.essential and f.id in gaps)
    conflicts = tuple(f.id for f in facets if f.id in contests)
    for value in (gate.extra_rounds_used, gate.extra_calls_used, gate.exploration_calls_left):
        if type(value) is not int or value < 0:
            raise ValueError("Invalid budget")
    if gate.cancelled:
        reason = Stop.CANCELLED
    elif gate.deadline_reached:
        reason = Stop.DEADLINE
    elif 5 * earned >= 4 * possible and not essential and not conflicts:
        reason = Stop.SATISFIED
    elif gate.automatic_enabled is not True:
        reason = Stop.AUTOMATIC_DISABLED
    elif gate.scope_authorized is not True:
        reason = Stop.NOT_AUTHORIZED
    elif gate.extra_rounds_used >= 1 or gate.extra_calls_used >= 3 or not gate.exploration_calls_left:
        reason = Stop.BUDGET
    elif gate.fresh_candidate is not True:
        reason = Stop.NO_NEW_CANDIDATE
    else:
        reason = Stop.PROPOSE
    maximum = min(3 - gate.extra_calls_used, gate.exploration_calls_left) if reason is Stop.PROPOSE else 0
    return Decision(earned, possible, gaps, essential, conflicts, reason, maximum)
