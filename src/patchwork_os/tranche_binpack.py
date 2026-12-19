# SPDX-License-Identifier: Apache-2.0
"""Domain-agnostic capacity pool and N-tranche paired reduce/allocate planner.

Every amount is a :class:`decimal.Decimal`; nothing in this module touches a network, a
clock or a file.  All thresholds arrive as arguments (from ``config/decision_cmd.example.json``
through :mod:`patchwork_os.decision_cmd_engine`), so the module holds no policy constants.

Building blocks
---------------
* :func:`position_capacity` / :func:`capacity_table` - risk-capped *minimum-retain* capacity:
  how much of one position may be reduced in one plan.  One aggregate limit is computed from
  the opening inventory; the retain percentage and the minimum reducible amount can only
  ratchet tighter across reviews (``prior_retain_pct`` / ``prior_min_reducible``).
* :func:`apply_momentum_halving`, :func:`apply_group_share_cap`, and the protected-score
  reject rule inside :func:`rank_reduce_candidates` - the reference *documented* these rules
  but its inspected code did not implement them, so they are explicit, configurable rules
  here and every adjustment is recorded rather than silent.
* :func:`required_gross` / :func:`coverage` - pool feasibility for ``count`` tranches.
* :func:`verify_final_amounts` - the single post-adjustment check of realized per-asset reduce
  totals against the caps, group shares, the reserve share and self-funding.  Gross sizing and
  :func:`search_equal_weight_basket` (which returns its best basket even when ``feasible`` is false)
  are estimates; only a plan whose final amounts pass this check may be selectable.
* :func:`rank_reduce_candidates` + :func:`search_equal_weight_basket` - the reduce basket.
* :func:`split_cents` / :func:`leg_schedule` - cent-exact leg splitting.
* :func:`plan_paired_tranches` / :func:`validate_paired_plan` - the planner and its invariants.

On "bin-packing": the reference this skeleton generalizes did **not** use first-fit-decreasing.
Its packing is (1) an equal-weight feasibility search that picks the largest basket whose
smallest capacity still covers the gross target, plus (2) cent splitting with the remainder
assigned to the earliest tranches and min-leg-floor consolidation.  :func:`first_fit_decreasing`
is offered separately as an optional per-tranche packer for callers that need bounded bins.
"""
from __future__ import annotations

from decimal import ROUND_CEILING, ROUND_FLOOR, ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

PAIRED_ACTION = "PAIRED_REDUCE_THEN_ALLOCATE"
PAIRED_EXECUTION_ORDER = "reduce_first_confirm_proceeds_then_allocate_within_proceeds"
HOLD_ACTION = "HOLD"
REDUCE_ONLY_ACTION = "REDUCE_ONLY"
ALLOCATE_ONLY_ACTION = "ALLOCATE_ONLY"
BLOCKED_ACTION = "BLOCKED"
CENT = Decimal("0.01")


class TrancheError(ValueError):
    """Fail-closed refusal with a stable code."""

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code
        self.detail = detail


# ---------------------------------------------------------------------------
# Decimal helpers
# ---------------------------------------------------------------------------

def dec(value: Any, field: str = "value") -> Decimal:
    """Strict Decimal conversion: bools, NaN and infinities are refused."""
    if isinstance(value, bool) or value is None:
        raise TrancheError("NUMBER_INVALID", field)
    try:
        out = value if isinstance(value, Decimal) else Decimal(str(value))
    except (InvalidOperation, ValueError):
        raise TrancheError("NUMBER_INVALID", field) from None
    if not out.is_finite():
        raise TrancheError("NUMBER_INVALID", field)
    return out


def floor_places(value: Decimal, places: int) -> Decimal:
    return value.quantize(Decimal(1).scaleb(-places), rounding=ROUND_FLOOR)


def ceil_cent(value: Decimal) -> Decimal:
    return value.quantize(CENT, rounding=ROUND_CEILING)


def round_half_up(value: Decimal, places: int) -> Decimal:
    return value.quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP)


# ---------------------------------------------------------------------------
# Capacity pool
# ---------------------------------------------------------------------------

def retain_pct_from_fraction(max_reduce_fraction: Any, prior_retain_pct: Any = None) -> Decimal:
    """``retain = (1 - fraction) * 100``; a later review may only raise it (ratchet tighter)."""
    fraction = dec(max_reduce_fraction, "max_reduce_fraction")
    if not (Decimal(0) <= fraction <= Decimal(1)):
        raise TrancheError("FRACTION_INVALID", str(fraction))
    retain = (Decimal(1) - fraction) * 100
    if prior_retain_pct is not None:
        retain = max(retain, dec(prior_retain_pct, "prior_retain_pct"))
    return retain


def position_capacity(
    position: Mapping[str, Any],
    *,
    retain_pct: Decimal,
    residual_unit: Any,
    min_reducible: Any,
    qty_places: int = 9,
    amount_places: int = 6,
) -> Dict[str, Any]:
    """Reducible amount for one position under the minimum-retain cap.

    ``qty_cap = floor(qty * trim)``; ``residual_cap = min(available*price, qty*price, mark) - residual``;
    ``cap = floor(max(0, min(qty_cap*price, mark*trim, residual_cap)))``.  A non-``long`` side,
    ``qty_available > qty`` or a non-positive price yields ``cap = 0`` (never an error).
    """
    asset = str(position.get("asset", ""))
    side = str(position.get("side", "long"))
    qty = dec(position.get("qty", 0), f"{asset}.qty")
    avail = dec(position.get("qty_available", position.get("qty", 0)), f"{asset}.qty_available")
    price = dec(position.get("price", 0), f"{asset}.price")
    mark = dec(position.get("mark_value", qty * price), f"{asset}.mark_value")
    residual = dec(residual_unit, "residual_unit")
    floor_amount = dec(min_reducible, "min_reducible")
    trim = (Decimal(100) - retain_pct) / Decimal(100)
    reasons: List[str] = []
    if side != "long":
        reasons.append("SIDE_UNSUPPORTED")
    if avail > qty:
        reasons.append("AVAILABLE_EXCEEDS_QTY")
    if price <= 0:
        reasons.append("PRICE_NON_POSITIVE")
    if reasons:
        cap = Decimal(0)
        qty_cap = Decimal(0)
    else:
        qty_cap = floor_places(qty * trim, qty_places)
        residual_cap = min(avail * price, qty * price, mark) - residual
        cap = floor_places(max(Decimal(0), min(qty_cap * price, mark * trim, residual_cap)), amount_places)
    max_qty = Decimal(0) if price <= 0 else min(avail, qty_cap, floor_places(cap / price, qty_places))
    max_qty = max(max_qty, Decimal(0))
    return {
        "asset": asset,
        "cap": cap,
        "max_qty": max_qty,
        "min_retained_qty": qty - max_qty,
        "eligible": cap >= floor_amount and max_qty > 0,
        "reasons": reasons,
    }


def capacity_table(
    positions: Sequence[Mapping[str, Any]],
    *,
    max_reduce_fraction: Any,
    residual_unit: Any,
    min_reducible: Any,
    prior_retain_pct: Any = None,
    prior_min_reducible: Any = None,
    open_activity_assets: Iterable[str] = (),
) -> Dict[str, Any]:
    """Aggregate opening-inventory limits for a whole plan.

    Any open activity (fill or pending instruction) on a held asset makes the limits uncertain:
    the table is returned empty with ``status: uncertain`` instead of rebasing on a partial state.
    Duplicate asset rows all receive ``cap = 0``.
    """
    retain = retain_pct_from_fraction(max_reduce_fraction, prior_retain_pct)
    floor_amount = dec(min_reducible, "min_reducible")
    if prior_min_reducible is not None:
        floor_amount = max(floor_amount, dec(prior_min_reducible, "prior_min_reducible"))
    held = [str(p.get("asset", "")) for p in positions]
    busy = sorted(set(open_activity_assets) & set(held))
    if busy:
        return {"status": "uncertain", "blocked_by": busy, "retain_pct": retain, "min_reducible": floor_amount, "limits": {}}
    counts: Dict[str, int] = {}
    for asset in held:
        counts[asset] = counts.get(asset, 0) + 1
    limits: Dict[str, Dict[str, Any]] = {}
    for pos in positions:
        asset = str(pos.get("asset", ""))
        row = position_capacity(pos, retain_pct=retain, residual_unit=residual_unit, min_reducible=floor_amount)
        if counts[asset] > 1:
            row.update({"cap": Decimal(0), "max_qty": Decimal(0), "eligible": False,
                        "reasons": row["reasons"] + ["DUPLICATE_ASSET"]})
        limits[asset] = row
    return {"status": "ok", "blocked_by": [], "retain_pct": retain, "min_reducible": floor_amount, "limits": limits}


def apply_momentum_halving(
    caps: Mapping[str, Decimal],
    signals: Mapping[str, Mapping[str, Any]],
    *,
    session_change_pct_above: Any,
    require_unrealized_gain: bool,
    factor: Any,
) -> Tuple[Dict[str, Decimal], List[Dict[str, Any]]]:
    """Halve (``factor``) the cap of assets that moved up strongly this session while in gain.

    Configurable rule documented by the reference; every change is returned as an adjustment row.
    Missing signal data never shrinks the universe: the asset keeps its cap and is reported.
    """
    threshold = dec(session_change_pct_above, "session_change_pct_above")
    mult = dec(factor, "factor")
    out: Dict[str, Decimal] = {}
    notes: List[Dict[str, Any]] = []
    for asset in sorted(caps):
        cap = caps[asset]
        sig = signals.get(asset)
        if sig is None or sig.get("session_change_pct") is None:
            out[asset] = cap
            notes.append({"asset": asset, "rule": "MOMENTUM_DATA_MISSING", "applied": False})
            continue
        change = dec(sig["session_change_pct"], f"{asset}.session_change_pct")
        in_gain = bool(sig.get("unrealized_gain", False))
        if change > threshold and (in_gain or not require_unrealized_gain):
            out[asset] = floor_places(cap * mult, 2)
            notes.append({"asset": asset, "rule": "MOMENTUM_HALVED", "applied": True, "from": cap, "to": out[asset]})
        else:
            out[asset] = cap
    return out, notes


def apply_group_share_cap(
    amounts: Mapping[str, Decimal],
    groups: Mapping[str, str],
    *,
    max_group_share_pct: Any,
) -> Tuple[Dict[str, Decimal], List[Dict[str, Any]]]:
    """Scale down groups so that no group exceeds ``max_group_share_pct`` of the total.

    Fixed point: capped groups take exactly ``share * T'`` where ``T' = R / (1 - k*share)`` (``R`` the
    uncapped total, ``k`` the capped group count).  Members scale proportionally, floored to the cent.
    Infeasible when ``k * share >= 1`` (``GROUP_SHARE_INFEASIBLE``).
    """
    share = dec(max_group_share_pct, "max_group_share_pct") / Decimal(100)
    if not (Decimal(0) < share <= Decimal(1)):
        raise TrancheError("GROUP_SHARE_INVALID", str(share))
    totals: Dict[str, Decimal] = {}
    for asset, amount in amounts.items():
        key = groups.get(asset, f"__solo__{asset}")
        totals[key] = totals.get(key, Decimal(0)) + amount
    capped: set[str] = set()
    target_total = sum(totals.values(), Decimal(0))
    for _ in range(len(totals) + 1):
        uncapped = sum((v for k, v in totals.items() if k not in capped), Decimal(0))
        if len(capped) * share >= 1:
            raise TrancheError("GROUP_SHARE_INFEASIBLE", f"{len(capped)} groups at {share}")
        target_total = uncapped / (Decimal(1) - len(capped) * share) if capped else uncapped
        newly = {k for k, v in totals.items() if k not in capped and v > share * target_total}
        if not newly:
            break
        capped |= newly
    if capped and len(capped) == len(totals) and len(capped) * share < 1:
        raise TrancheError("GROUP_SHARE_INFEASIBLE", f"all {len(capped)} groups exceed {share}")
    out = dict(amounts)
    notes: List[Dict[str, Any]] = []
    for key in sorted(capped):
        limit = share * target_total
        ratio = limit / totals[key] if totals[key] else Decimal(0)
        members = sorted(a for a in amounts if groups.get(a, f"__solo__{a}") == key)
        for asset in members:
            out[asset] = floor_places(amounts[asset] * ratio, 2)
        notes.append({"group": key, "rule": "GROUP_SHARE_CAPPED", "from": totals[key],
                      "to": sum((out[a] for a in members), Decimal(0))})
    return out, notes


# ---------------------------------------------------------------------------
# Pool feasibility
# ---------------------------------------------------------------------------

def required_gross(risk_assets: Sequence[str], reserve_pct: Any, buffer_asset: Optional[str],
                   count: int, tick: Any) -> Decimal:
    """Gross reduce proceeds needed to fund ``count`` tranches of one ``tick`` per risk asset."""
    reserve = dec(reserve_pct, "reserve_pct") / Decimal(100)
    if not (Decimal(0) <= reserve <= Decimal(1)):
        raise TrancheError("RESERVE_PCT_INVALID", str(reserve_pct))
    if bool(risk_assets) != (reserve < 1):
        raise TrancheError("POOL_RESERVE_INCONSISTENT", "risk assets require reserve < 100 and vice versa")
    if int(count) < 1:
        raise TrancheError("TRANCHE_COUNT_INVALID", str(count))
    nominal = dec(tick, "tick") * int(count)
    gross = nominal * len(risk_assets) / (Decimal(1) - reserve) if risk_assets else nominal
    if reserve > 0 and buffer_asset:
        gross = max(gross, nominal / reserve)
    return ceil_cent(gross)


def coverage(caps: Mapping[str, Decimal], reduces: Sequence[str], gross: Decimal, *,
             allocation_mode: str = "equal_weight", per_slot_floor: Any = 0) -> Dict[str, Any]:
    if allocation_mode not in ("equal_weight", "capacity_weighted"):
        raise TrancheError("ALLOCATION_MODE_INVALID", str(allocation_mode))
    if len(set(reduces)) != len(reduces):
        raise TrancheError("DUPLICATE_SLOT")
    selected = [floor_places(dec(caps.get(a, 0), a), 2) for a in reduces]
    minimum = ceil_cent(dec(per_slot_floor, "per_slot_floor"))
    if minimum < 0:
        raise TrancheError("SLOT_FLOOR_INVALID")
    aggregate = sum(selected, Decimal(0))
    equal_weight = min(selected) * len(selected) if selected else Decimal(0)
    available = aggregate if allocation_mode == "capacity_weighted" else equal_weight
    fits = bool(selected) and min(selected) >= minimum and minimum * len(selected) <= gross <= available
    return {"aggregate": aggregate, "equal_weight": equal_weight, "gross": gross, "sufficient": fits,
            "allocation_mode": allocation_mode, "per_slot_floor": minimum}


def capacity_weighted_legs(total: Any, caps: Mapping[str, Any], *, per_slot_floor: Any) -> Dict[str, Decimal]:
    """Pin small shares to the floor, then apportion remaining cents by largest remainder."""
    amount = dec(total, "total")
    if amount != amount.quantize(CENT):
        raise TrancheError("SUBCENT_BUDGET")
    check = coverage(caps, list(caps), amount, allocation_mode="capacity_weighted", per_slot_floor=per_slot_floor)
    if not check["sufficient"]:
        raise TrancheError("CAPACITY_INSUFFICIENT")
    floor = int(check["per_slot_floor"] * 100)
    remaining = int(amount * 100)
    weights = {a: int(dec(v, a) * 100) for a, v in caps.items()}
    cents: Dict[str, int] = {}
    while weights:
        mass = sum(weights.values())
        pinned = [a for a, w in weights.items() if remaining * w < floor * mass]
        if not pinned:
            break
        for a in pinned:
            cents[a] = floor
            remaining -= floor
            del weights[a]
    shares = {a: divmod(remaining * w, mass) if mass else (0, 0) for a, w in weights.items()}
    cents.update({a: pair[0] for a, pair in shares.items()})
    extra = remaining - sum(pair[0] for pair in shares.values())
    for a in sorted(shares, key=lambda a: (-shares[a][1], a))[:extra]:
        cents[a] += 1
    return {a: CENT * cents[a] for a in caps}


def search_capacity_basket(ranked: Sequence[str], caps: Mapping[str, Decimal], targets: Iterable[Decimal],
                           *, basket_limit: int, per_slot_floor: Any, groups: Optional[Mapping[str, str]] = None,
                           max_group_share_pct: Any = None) -> Dict[str, Any]:
    """Find a funded basket, honoring group ceilings before apportioning cents.

    A group's incremental usable capacity decreases as slots fill it. Taking the
    largest such increments gives a fallback when the ranked prefix falls short.
    """
    floor = ceil_cent(dec(per_slot_floor, "per_slot_floor"))
    if floor <= 0 or basket_limit < 1:
        raise TrancheError("CAPACITY_LIMIT_INVALID")
    share = dec(max_group_share_pct, "max_group_share_pct") / 100 if groups else Decimal(1)
    if not 0 < share <= 1:
        raise TrancheError("GROUP_SHARE_INVALID")
    eligible = [a for a in ranked if caps.get(a, 0) >= floor]
    group = {a: (groups or {}).get(a, f"__solo__{a}") for a in eligible}
    for target in sorted(set(targets), reverse=True):
        limit = floor_places(target * share, 2)
        count = min(basket_limit, int(target // floor))
        room: Dict[str, Decimal] = {}
        slots: Dict[str, int] = {}
        increments: Dict[str, Decimal] = {}
        for a in sorted(eligible, key=lambda a: -caps[a]):
            key = group[a]
            if slots.get(key, 0) * floor + floor > limit:
                continue
            slots[key] = slots.get(key, 0) + 1
            remaining = room.get(key, limit)
            increments[a] = min(remaining, floor_places(caps[a], 2))
            room[key] = remaining - increments[a]
        ranked_fit = [a for a in eligible if a in increments][:count]
        largest = sorted(increments, key=lambda a: -increments[a])[:count]
        for chosen in (ranked_fit, largest):
            members: Dict[str, List[str]] = {}
            for a in chosen:
                members.setdefault(group[a], []).append(a)
            available = sum(min(limit, sum(floor_places(caps[a], 2) for a in items)) for items in members.values())
            if not chosen or available < target:
                continue
            # Freeze groups that hit the ceiling and redistribute their excess to the rest.
            pending = {a: caps[a] for a in chosen}
            legs: Dict[str, Decimal] = {}
            notes = []
            while pending:
                proposed = capacity_weighted_legs(target - sum(legs.values()), pending, per_slot_floor=floor)
                over = [k for k, items in members.items() if sum(proposed.get(a, 0) for a in items) > limit]
                if not over:
                    legs.update(proposed)
                    break
                for key in over:
                    subset = {a: pending.pop(a) for a in members[key]}
                    legs.update(capacity_weighted_legs(limit, subset, per_slot_floor=floor))
                    notes.append({"group": key, "rule": "GROUP_SHARE_CAPPED", "to": limit})
            return {"selected": chosen, "target": target, "feasible": True, "amounts": legs,
                    "group_share": notes,
                    "disclosed": [{"asset": a, "rule": "CAPACITY_LIMIT"} for a in ranked if a not in legs]}
    return {"selected": [], "target": None, "feasible": False, "amounts": {}, "group_share": [],
            "disclosed": [{"asset": a, "rule": "CAPACITY_INSUFFICIENT"} for a in ranked]}


# ---------------------------------------------------------------------------
# Final-amount verification (single source of truth for post-adjustment limits)
# ---------------------------------------------------------------------------

def tranche_totals(tranches: Sequence[Mapping[str, Any]], key: str) -> Dict[str, Decimal]:
    """Per-asset sum of ``key`` (``reduce_amounts`` / ``allocate_amounts``) across all tranches."""
    totals: Dict[str, Decimal] = {}
    for t in tranches:
        for asset, amount in (t.get(key) or {}).items():
            totals[str(asset)] = totals.get(str(asset), Decimal(0)) + dec(amount, f"{key}.{asset}")
    return totals


def verify_final_amounts(
    reduce_totals: Mapping[str, Any],
    allocate_totals: Mapping[str, Any],
    *,
    caps: Optional[Mapping[str, Any]] = None,
    groups: Optional[Mapping[str, str]] = None,
    max_group_share_pct: Any = None,
    reserve_assets: Iterable[str] = (),
    min_reserve_pct: Any = None,
    self_funded: bool = False,
) -> Dict[str, Any]:
    """Recheck every limit on the FINAL per-asset amounts (after splitting, consolidation and group scaling).

    Earlier stages size legs from gross targets; rounding, group-share scaling and basket fallbacks can
    all move the realized amounts.  This check is the one place that compares what a plan would actually
    move against the limits, so a plan is never recommended on a pre-adjustment estimate:

    * ``LEG_CAP_EXCEEDED``           a reduce total is above its ``caps`` entry (absent cap = 0);
    * ``GROUP_SHARE_EXCEEDED``       a group's share of the realized reduce total is above the cap;
    * ``RESERVE_SHARE_INSUFFICIENT`` the reserve assets keep less than ``min_reserve_pct`` of the
      realized reduce total (``ceil_cent`` of the requirement, so a cent short is a refusal);
    * ``SELF_FUNDING_INSUFFICIENT``  ``self_funded`` and allocation exceeds realized reduce proceeds.
    """
    red = {str(a): dec(v, f"reduce.{a}") for a, v in reduce_totals.items()}
    alloc = {str(a): dec(v, f"allocate.{a}") for a, v in allocate_totals.items()}
    violations: List[Dict[str, Any]] = []
    if caps is not None:
        for asset in sorted(red):
            cap = dec(caps.get(asset, 0), f"cap.{asset}")
            if red[asset] > cap:
                violations.append({"code": "LEG_CAP_EXCEEDED", "asset": asset, "amount": red[asset], "cap": cap})
    reduce_total = sum(red.values(), Decimal(0))
    allocate_total = sum(alloc.values(), Decimal(0))
    group_shares: Dict[str, Decimal] = {}
    if groups and max_group_share_pct is not None and reduce_total > 0:
        limit = dec(max_group_share_pct, "max_group_share_pct")
        sums: Dict[str, Decimal] = {}
        for asset, amount in red.items():
            key = groups.get(asset, f"__solo__{asset}")
            sums[key] = sums.get(key, Decimal(0)) + amount
        for key in sorted(sums):
            group_shares[key] = sums[key] * 100 / reduce_total
            if sums[key] * 100 > limit * reduce_total:
                violations.append({"code": "GROUP_SHARE_EXCEEDED", "group": key, "share_pct": round_half_up(group_shares[key], 4),
                                   "limit_pct": limit})
    reserve_list = sorted(set(reserve_assets))
    reserve_total = sum((alloc.get(a, Decimal(0)) for a in reserve_list), Decimal(0))
    reserve_share = (reserve_total * 100 / reduce_total) if reduce_total > 0 else None
    required_reserve = None
    if min_reserve_pct is not None:
        floor_pct = dec(min_reserve_pct, "min_reserve_pct")
        required_reserve = ceil_cent(reduce_total * floor_pct / 100)
        if floor_pct > 0 and (reduce_total <= 0 or reserve_total < required_reserve):
            violations.append({"code": "RESERVE_SHARE_INSUFFICIENT", "reserve_total": reserve_total,
                               "required": required_reserve, "reduce_total": reduce_total, "min_reserve_pct": floor_pct})
    if self_funded and allocate_total > reduce_total:
        violations.append({"code": "SELF_FUNDING_INSUFFICIENT", "allocate_total": allocate_total, "reduce_total": reduce_total})
    return {
        "ok": not violations,
        "violations": violations,
        "reduce_total": reduce_total,
        "allocate_total": allocate_total,
        "reserve_assets": reserve_list,
        "reserve_total": reserve_total,
        "reserve_share_pct": None if reserve_share is None else round_half_up(reserve_share, 4),
        "required_reserve": required_reserve,
        "group_share_pct": {k: round_half_up(v, 4) for k, v in group_shares.items()},
    }


# ---------------------------------------------------------------------------
# Reduce ranking and equal-weight basket search
# ---------------------------------------------------------------------------

def rank_reduce_candidates(
    positions: Sequence[Mapping[str, Any]],
    caps: Mapping[str, Decimal],
    *,
    allocate_assets: Iterable[str],
    buffer_assets: Iterable[str],
    candidates: Optional[Iterable[str]] = None,
    scores: Optional[Mapping[str, Optional[Decimal]]] = None,
    preference: Sequence[str] = (),
    min_reducible: Any = 0,
    tranche_minimum: Any = 0,
    protect_score_above: Any = None,
) -> Dict[str, Any]:
    """Rank by ``(-overvaluation, -overweight, preference_index, asset)`` and record every reject.

    ``overvaluation`` = explicit ``position.overvaluation`` or ``-score`` (0 when unscored);
    ``overweight`` = explicit ``position.overweight`` or ``share% - 100/|held|``.
    """
    scores = scores or {}
    allocate = set(allocate_assets)
    buffers = set(buffer_assets)
    held = {str(p["asset"]): p for p in positions}
    total = sum((dec(p.get("mark_value", 0)) for p in positions), Decimal(0))
    equal_share = Decimal(100) / len(held) if held else Decimal(0)
    floor_amount = dec(min_reducible, "min_reducible")
    minimum = dec(tranche_minimum, "tranche_minimum")
    protect = None if protect_score_above is None else dec(protect_score_above, "protect_score_above")
    pool = sorted(set(candidates) if candidates is not None else set(held))
    ranked: List[Tuple[Tuple[Any, ...], str]] = []
    rejects: List[Dict[str, str]] = []
    for asset in pool:
        pos = held.get(asset)
        score = scores.get(asset)
        cap = caps.get(asset, Decimal(0))
        if pos is None:
            rule = "NOT_HELD"
        elif asset in allocate or asset in buffers:
            rule = "ALLOCATE_OR_BUFFER"
        elif protect is not None and score is not None and score > protect:
            rule = "PROTECTED_HIGH_SCORE"
        elif cap <= 0:
            rule = "NO_REDUCIBLE_CAPACITY"
        elif cap < floor_amount:
            rule = "BELOW_MIN_REDUCIBLE"
        elif cap < minimum:
            rule = "TRANCHE_MINIMUM"
        else:
            rule = ""
        if rule:
            rejects.append({"asset": asset, "rule": rule})
            continue
        overvaluation = dec(pos["overvaluation"]) if pos.get("overvaluation") is not None else (-score if score is not None else Decimal(0))
        if pos.get("overweight") is not None:
            overweight = dec(pos["overweight"])
        else:
            share = dec(pos.get("mark_value", 0)) * 100 / total if total else Decimal(0)
            overweight = share - equal_share
        pref = preference.index(asset) if asset in preference else len(preference) + 10**6
        ranked.append(((-overvaluation, -overweight, pref, asset), asset))
    ranked.sort(key=lambda item: item[0])
    return {"ranked": [a for _, a in ranked], "rejects": rejects}


def search_equal_weight_basket(
    ranked: Sequence[str],
    caps: Mapping[str, Decimal],
    targets: Iterable[Decimal],
    *,
    basket_limit: int,
    disclose_limit: int = 5,
) -> Dict[str, Any]:
    """Largest basket (<= ``basket_limit``) whose equal-weight capacity covers the largest target.

    For each target (descending) and each size ``n`` (descending): ``fit = [c | cap[c]*n >= target]``;
    the first ``len(fit) >= n`` wins.  When nothing fits, the top ranked basket is returned with
    ``feasible: false`` so the shortfall stays visible.
    """
    selected = list(ranked[:basket_limit])
    for target in sorted(set(targets), reverse=True):
        for n in range(len(selected), 0, -1):
            fit = [c for c in ranked if caps.get(c, Decimal(0)) * n >= target]
            if len(fit) >= n:
                chosen = fit[:n]
                disclosed = [{"asset": a, "rule": "EQUAL_WEIGHT_LIMIT"} for a in ranked if a not in chosen][:disclose_limit]
                return {"selected": chosen, "target": target, "feasible": True, "disclosed": disclosed}
    disclosed = [{"asset": a, "rule": "TRIM_LIMIT"} for a in ranked if a not in selected][:disclose_limit]
    return {"selected": selected, "target": None, "feasible": False, "disclosed": disclosed}


# ---------------------------------------------------------------------------
# Cent splitting and leg schedules
# ---------------------------------------------------------------------------

def split_cents(total: Any, count: int) -> List[Decimal]:
    """Split ``total`` into ``count`` cent parts; the remainder goes to the earliest parts."""
    amount = dec(total, "total")
    if amount != amount.quantize(CENT):
        raise TrancheError("SUBCENT_BUDGET", str(amount))
    if int(count) < 1:
        raise TrancheError("TRANCHE_COUNT_INVALID", str(count))
    cents = int(amount * 100)
    base, rem = divmod(cents, int(count))
    return [Decimal(base + (1 if i < rem else 0)) / 100 for i in range(int(count))]


def _step_budgets(count: int) -> List[Decimal]:
    """Apportion 100 percent in four-place units without accumulating rounding error."""
    return [part * CENT for part in split_cents(Decimal(100) / CENT, count)]


def leg_schedule(total: Any, count: int, min_leg: Any, *, consolidate_to: str = "first") -> Dict[str, Any]:
    """Spread one leg; if any part would fall below ``min_leg`` the whole leg moves to one tranche."""
    parts = split_cents(total, count)
    floor_leg = dec(min_leg, "min_leg")
    if dec(total) > 0 and min(parts) < floor_leg:
        whole = [Decimal("0.00")] * int(count)
        whole[0 if consolidate_to == "first" else -1] = dec(total).quantize(CENT)
        return {"parts": whole, "consolidated": True, "consolidated_to": consolidate_to}
    return {"parts": parts, "consolidated": False, "consolidated_to": None}


def schedule_slots(start_minute: int, close_minute: int, count: int, *, interval_min: int,
                   cutoff_buffer_min: int, lead_min: int) -> List[str]:
    """``cutoff = close - buffer``; ``k = min(count, (cutoff - start) // interval)``; slots end at ``cutoff - lead``."""
    cutoff = close_minute - cutoff_buffer_min
    k = min(int(count), max(0, (cutoff - start_minute) // interval_min))
    if k < 1:
        return []
    first = cutoff - lead_min - (k - 1) * interval_min
    return [f"{(first + i * interval_min) // 60:02d}:{(first + i * interval_min) % 60:02d}" for i in range(k)]


def hhmm_to_minute(text: str) -> int:
    hh, _, mm = str(text).partition(":")
    if not (hh.isdigit() and mm.isdigit()) or int(hh) > 23 or int(mm) > 59:
        raise TrancheError("TIME_INVALID", str(text))
    return int(hh) * 60 + int(mm)


# ---------------------------------------------------------------------------
# Paired planner
# ---------------------------------------------------------------------------

def plan_paired_tranches(
    reduce_legs: Mapping[str, Any],
    allocate_legs: Mapping[str, Any],
    *,
    tranche_count: int,
    min_leg: Any,
    times: Optional[Sequence[str]] = None,
    action: str = PAIRED_ACTION,
    execution_order: str = PAIRED_EXECUTION_ORDER,
) -> Dict[str, Any]:
    """Build ``tranche_count`` paired tranches sharing identical reduce and allocate sets.

    Reduce legs that cannot meet ``min_leg`` per tranche consolidate into the first tranche (more
    proceeds early); allocate legs consolidate into the last tranche so cumulative allocation never
    outruns cumulative reduce proceeds.  The result is re-validated by :func:`validate_paired_plan`.
    """
    if not reduce_legs or not allocate_legs:
        raise TrancheError("PAIRED_TRANCHE_INCOMPLETE", "both reduce and allocate legs are required")
    overlap = sorted(set(reduce_legs) & set(allocate_legs))
    if overlap:
        raise TrancheError("REDUCE_ALLOCATE_OVERLAP", ",".join(overlap))
    count = int(tranche_count)
    if times is not None and len(times) != count:
        raise TrancheError("TRANCHE_TIMES_MISMATCH", f"{len(times)} != {count}")
    r_sched = {a: leg_schedule(v, count, min_leg, consolidate_to="first") for a, v in sorted(reduce_legs.items())}
    a_sched = {a: leg_schedule(v, count, min_leg, consolidate_to="last") for a, v in sorted(allocate_legs.items())}
    # Spend residual cents late so differently sized sets cannot overdraw early steps.
    for schedule in a_sched.values():
        if not schedule["consolidated"]:
            schedule["parts"].reverse()
    budgets = _step_budgets(count)
    tranches = []
    for i in range(count):
        tranches.append({
            "tranche": i + 1,
            "time": times[i] if times else None,
            "action": action,
            "reduce_assets": sorted(reduce_legs),
            "allocate_assets": sorted(allocate_legs),
            "assets": sorted(set(reduce_legs) | set(allocate_legs)),
            "execution_order": execution_order,
            "budget_pct": budgets[i],
            "reduce_amounts": {a: r_sched[a]["parts"][i] for a in sorted(r_sched)},
            "allocate_amounts": {a: a_sched[a]["parts"][i] for a in sorted(a_sched)},
        })
    plan = {
        "action": action,
        "execution_order": execution_order,
        "tranche_count": count,
        "target_reduces": sorted(reduce_legs),
        "target_allocates": sorted(allocate_legs),
        "consolidated_legs": sorted([a for a, s in r_sched.items() if s["consolidated"]] +
                                    [a for a, s in a_sched.items() if s["consolidated"]]),
        "tranches": tranches,
    }
    validate_paired_plan(plan, action=action, execution_order=execution_order)
    return plan


def validate_paired_plan(plan: Mapping[str, Any], *, action: str = PAIRED_ACTION,
                         execution_order: str = PAIRED_EXECUTION_ORDER) -> Dict[str, Any]:
    """Fail-closed invariant check for a paired plan (used on planner output and on submitted plans)."""
    targets_r = set(plan.get("target_reduces") or [])
    targets_a = set(plan.get("target_allocates") or [])
    if not targets_r or not targets_a:
        raise TrancheError("PAIRED_TARGETS_REQUIRED")
    if targets_r & targets_a:
        raise TrancheError("REDUCE_ALLOCATE_OVERLAP", ",".join(sorted(targets_r & targets_a)))
    tranches = plan.get("tranches") or []
    if not tranches:
        raise TrancheError("PAIRED_TRANCHE_REQUIRED")
    union_r: set[str] = set()
    union_a: set[str] = set()
    cum_r = Decimal(0)
    cum_a = Decimal(0)
    for t in tranches:
        r, a = set(t.get("reduce_assets") or []), set(t.get("allocate_assets") or [])
        if t.get("action") != action:
            raise TrancheError("PAIRED_TRANCHE_REQUIRED", str(t.get("tranche")))
        if not r or not a:
            raise TrancheError("PAIRED_TRANCHE_INCOMPLETE", str(t.get("tranche")))
        if r & a:
            raise TrancheError("REDUCE_ALLOCATE_OVERLAP", ",".join(sorted(r & a)))
        if t.get("execution_order") != execution_order:
            raise TrancheError("PAIRED_EXECUTION_ORDER_INVALID", str(t.get("tranche")))
        if set(t.get("assets") or []) != r | a:
            raise TrancheError("PAIRED_ASSETS_MISMATCH", str(t.get("tranche")))
        if not (r <= targets_r and a <= targets_a):
            raise TrancheError("PAIRED_ASSETS_OUT_OF_TARGETS", str(t.get("tranche")))
        union_r |= r
        union_a |= a
        cum_r += sum((dec(v) for v in (t.get("reduce_amounts") or {}).values()), Decimal(0))
        cum_a += sum((dec(v) for v in (t.get("allocate_amounts") or {}).values()), Decimal(0))
        if cum_a > cum_r:
            raise TrancheError("ALLOCATE_EXCEEDS_PROCEEDS", f"tranche {t.get('tranche')}: {cum_a} > {cum_r}")
    if union_r & union_a:
        raise TrancheError("REDUCE_ALLOCATE_OVERLAP", ",".join(sorted(union_r & union_a)))
    budgets = [dec(t.get("budget_pct"), "budget_pct") for t in tranches]
    if not all(0 <= value <= 100 for value in budgets) or sum(budgets) != 100:
        raise TrancheError("BUDGET_SUM_INVALID")
    limits = plan.get("constraints")
    final = None
    if limits is not None:
        if not isinstance(limits, Mapping):
            raise TrancheError("PLAN_CONSTRAINTS_INVALID")
        final = verify_final_amounts(
            tranche_totals(tranches, "reduce_amounts"), tranche_totals(tranches, "allocate_amounts"),
            caps=limits.get("leg_caps"), groups=limits.get("groups"),
            max_group_share_pct=limits.get("max_group_share_pct"),
            reserve_assets=limits.get("reserve_assets") or (), min_reserve_pct=limits.get("min_reserve_pct"),
            self_funded=True)
        if not final["ok"]:
            first = final["violations"][0]
            raise TrancheError(first["code"], ",".join(sorted({str(v.get("asset") or v.get("group") or v["code"])
                                                                for v in final["violations"]})))
    return {"ok": True, "tranches": len(tranches), "reduce_total": cum_r, "allocate_total": cum_a,
            "constraints_checked": final is not None}


def single_sided_tranches(legs: Mapping[str, Any], *, tranche_count: int, min_leg: Any, action: str,
                          times: Optional[Sequence[str]] = None) -> List[Dict[str, Any]]:
    """Tranches for one-sided options (reduce-only or allocate-only)."""
    count = int(tranche_count)
    sched = {a: leg_schedule(v, count, min_leg) for a, v in sorted(legs.items())}
    budgets = _step_budgets(count)
    key = "reduce_amounts" if action == REDUCE_ONLY_ACTION else "allocate_amounts"
    return [{"tranche": i + 1, "time": times[i] if times else None, "action": action,
             "assets": sorted(legs), "budget_pct": budgets[i],
             key: {a: sched[a]["parts"][i] for a in sorted(sched)}} for i in range(count)]


def hold_tranches(tranche_count: int, times: Optional[Sequence[str]] = None) -> List[Dict[str, Any]]:
    return [{"tranche": i + 1, "time": times[i] if times else None, "action": HOLD_ACTION,
             "assets": [], "budget_pct": Decimal(0)} for i in range(int(tranche_count))]


def blocked_tranches(tranche_count: int, times: Optional[Sequence[str]] = None) -> List[Dict[str, Any]]:
    """Effective tranches of a non-selectable option: zero budget and no amounts on either side."""
    return [{"tranche": i + 1, "time": times[i] if times else None, "action": BLOCKED_ACTION,
             "assets": [], "budget_pct": Decimal(0), "reduce_amounts": {}, "allocate_amounts": {}}
            for i in range(int(tranche_count))]


# ---------------------------------------------------------------------------
# Optional first-fit-decreasing packer
# ---------------------------------------------------------------------------

def first_fit_decreasing(items: Mapping[str, Any], bin_capacity: Any, *, max_bins: Optional[int] = None,
                         size_of: Callable[[Any], Decimal] = dec) -> List[Dict[str, Any]]:
    """Pack named sizes into bins of ``bin_capacity`` (largest first, ties by name)."""
    capacity = dec(bin_capacity, "bin_capacity")
    if capacity <= 0:
        raise TrancheError("BIN_CAPACITY_INVALID", str(capacity))
    order = sorted(((size_of(v), k) for k, v in items.items()), key=lambda t: (-t[0], t[1]))
    bins: List[Dict[str, Any]] = []
    for size, name in order:
        if size > capacity:
            raise TrancheError("ITEM_EXCEEDS_BIN", name)
        for b in bins:
            if b["used"] + size <= capacity:
                b["items"].append(name)
                b["used"] += size
                break
        else:
            if max_bins is not None and len(bins) >= max_bins:
                raise TrancheError("BIN_LIMIT_EXCEEDED", name)
            bins.append({"items": [name], "used": size})
    return [{"bin": i + 1, "items": b["items"], "used": b["used"], "free": capacity - b["used"]} for i, b in enumerate(bins)]


def mean(values: Sequence[Decimal]) -> Optional[Decimal]:
    return (sum(values, Decimal(0)) / len(values)) if values else None



def _jsonable(obj: Any) -> Any:
    if isinstance(obj, Decimal):
        return str(obj)
    if isinstance(obj, Mapping):
        return {str(k): _jsonable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple, set)):
        return [_jsonable(v) for v in obj]
    return obj


def main(argv: Optional[Sequence[str]] = None) -> int:
    """``pwos tranche-binpack``: verify a submitted paired plan or preview one leg schedule.

    ``validate-plan`` reads ``plan`` from input-json and checks every paired invariant with the
    action and execution order pinned by the decision CMD config.  ``split`` previews
    ``leg_schedule(total, count, min_leg)`` from ``--set total=... --set count=...``; ``min_leg``
    and the default ``count`` come from the config's ``tranches`` section.  Nothing is submitted.
    """
    import argparse
    import json
    import sys

    from .config_loader import ConfigRefusal, add_three_layer_cli_arguments, resolve_locked_config

    parser = argparse.ArgumentParser(prog="pwos tranche-binpack", description=main.__doc__.splitlines()[0])
    add_three_layer_cli_arguments(parser)
    parser.add_argument("command", choices=("validate-plan", "split"))
    args = parser.parse_args(argv)
    try:
        if not args.config_json:
            raise ConfigRefusal("CONFIG_REQUIRED", "--config-json")
        cfg = resolve_locked_config(args.config_json, args.input_json, args.manual_set,
                                    expected_kind="pwos-decision-cmd-config",
                                    allow_new_top_keys=("plan", "total", "count"))
        if args.command == "validate-plan":
            result = validate_paired_plan(cfg.get("plan") or {}, action=cfg["paired_tranche_action"],
                                          execution_order=cfg["paired_execution_order"])
        else:
            tranche_cfg = cfg["tranches"]
            count = int(cfg.get("count", tranche_cfg["count"]))
            result = leg_schedule(cfg.get("total", 0), count, tranche_cfg["min_leg"])
        print(json.dumps({"ok": True, "authority": cfg.get("authority"), "result": _jsonable(result)},
                         ensure_ascii=False, indent=2, sort_keys=True))
        return 0
    except (ConfigRefusal, TrancheError) as exc:
        print(json.dumps({"ok": False, "code": exc.code, "detail": getattr(exc, "detail", "")}), file=sys.stderr)
        return 2
