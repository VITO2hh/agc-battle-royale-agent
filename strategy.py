"""Paper-trading planner for AGC Battle Royale.

Rules (updated 2026-11-28):
- Each wallet independently: 100_000 -> 300_000 -> 500_000 AGC.
  Any win resets to 100_000. A loss steps up; after 500_000, stay at
  500_000 until a win, then back to 100_000. Never above 500_000.
  Refund does not change the tier. Martingale does not flip a negative
  long-run expectation; it only increases variance.
- Enter only if ALL of: phase is Open, unique-room address counts sum
  >= 30, at least 6 rooms occupied, others' total stake >= 25_000_000 AGC
  (the previous 50_000_000 gate is retired).
- If those hold, in the last 15 seconds consider the room with the
  lowest stake. Ties use the lowest room number (official default).
  Abort if remaining time is under 4 seconds.
- Snapshot EV filter: after placing planned amount A into chosen room i,
  compute E[multiple] on the updated room totals. Enter that wallet only
  if E[multiple] > 1. Near-even rooms (about -0.625% house edge) are
  skipped. This is a conditional snapshot expectation, not a locked-in
  long-run edge. The game burns 5% of the killed room, so the field's
  long-run expectation is about -0.625%.
- 12 wallets plan sequentially, larger next-tier first, against a local
  copy of room totals so later wallets see earlier planned fills. Each
  wallet must pass the EV filter on its own. Do not hedge across rooms
  in one wallet.

This module never signs, approves, or sends a transaction.
"""

from __future__ import annotations

TIERS = (100_000, 300_000, 500_000)
MAX_TIER = 500_000
MIN_PEOPLE = 30
MIN_OCCUPIED = 6
MIN_OTHERS_STAKE = 25_000_000
# Retired; kept only so callers can label the old gate in reports.
LEGACY_MIN_OTHERS_STAKE = 50_000_000
ENTRY_WINDOW_SEC = 15
# Operational abort so a bet is not aimed at a round already closing.
# Still inside the user's "last 15 seconds" window.
ABORT_IF_REMAIN_LT = 4
KILL_BURN = 0.05
SURVIVOR_SHARE = 1.0 - KILL_BURN
N_ROOMS = 8


def next_tier(current: int, last_result: str | None) -> int:
    """Return the next stake after last_result: 'win', 'lose', 'refund', or None."""
    if current not in TIERS:
        current = TIERS[0]
    if last_result in (None, "refund"):
        return current
    if last_result == "win":
        return TIERS[0]
    # lose
    if current == TIERS[0]:
        return TIERS[1]
    return MAX_TIER


def conditions(people: int, occupied: int, others_total: float) -> dict:
    c_people = people >= MIN_PEOPLE
    c_rooms = occupied >= MIN_OCCUPIED
    c_stake = others_total >= MIN_OTHERS_STAKE
    return {
        "people": people,
        "occupied": occupied,
        "others_total": others_total,
        "people_ok": c_people,
        "rooms_ok": c_rooms,
        "stake_ok": c_stake,
        "all_ok": c_people and c_rooms and c_stake,
        "min_others_stake": MIN_OTHERS_STAKE,
    }


def lowest_room(room_totals: list[float]) -> int:
    """Rooms are 1..8. Tie -> lowest room number."""
    if len(room_totals) != N_ROOMS:
        raise ValueError("room_totals must have 8 entries")
    min_val = min(room_totals)
    for i, v in enumerate(room_totals):
        if v == min_val:
            return i + 1
    raise RuntimeError("unreachable")


def ev_multiple(room_totals_after: list[float], room_i: int) -> float:
    """Expected payout multiple if we sit in room_i (1-based) after our fill.

    Killer is uniform over 8 rooms. If our room is killed the multiple is 0.
    If room j is killed, the multiple is 1 + 0.95 * T_j / (T - T_j), because
    survivors keep their stake and share 95% of the killed room (5% is burned).

        E[multiple] = (1/8) * sum_{j ≠ i} (1 + 0.95 * T_j / (T - T_j))

    room_totals_after must already include the planned stake A in room i.
    """
    if len(room_totals_after) != N_ROOMS:
        raise ValueError("room_totals_after must have 8 entries")
    if room_i < 1 or room_i > N_ROOMS:
        raise ValueError("room_i must be 1..8")
    i = room_i - 1
    total = float(sum(room_totals_after))
    acc = 0.0
    for j, t_j in enumerate(room_totals_after):
        if j == i:
            continue
        denom = total - t_j
        if denom <= 0:
            continue
        acc += 1.0 + SURVIVOR_SHARE * t_j / denom
    return acc / N_ROOMS


def snapshot_ev(room_totals: list[float], room_i: int, amount: float) -> tuple[float, list[float]]:
    """EV after placing `amount` into room_i (1-based). Returns (ev, totals after)."""
    after = list(room_totals)
    after[room_i - 1] = after[room_i - 1] + amount
    return ev_multiple(after, room_i), after


def plan_round(
    *,
    remain_sec: float,
    phase: int,
    people: int,
    occupied: int,
    others_total: float,
    room_totals: list[float],
    wallet_next_amounts: list[tuple[str, int, float]],
    # wallet_next_amounts: (handle, next_amount, spendable_agc)
) -> dict:
    """Return a dry-run plan. wallet_next_amounts is already computed."""
    cond = conditions(people, occupied, others_total)
    in_window = 0 < remain_sec <= ENTRY_WINDOW_SEC
    too_late = remain_sec < ABORT_IF_REMAIN_LT
    open_ok = phase == 0

    reason = []
    if not open_ok:
        reason.append("本局不在 Open 阶段，不进场")
    if not cond["all_ok"]:
        if not cond["people_ok"]:
            reason.append(f"人数 {people} < {MIN_PEOPLE}")
        if not cond["rooms_ok"]:
            reason.append(f"有人房间 {occupied} < {MIN_OCCUPIED}")
        if not cond["stake_ok"]:
            reason.append(f"别人总注 {others_total:,.0f} < {MIN_OTHERS_STAKE:,.0f}")
    if open_ok and cond["all_ok"] and remain_sec > ENTRY_WINDOW_SEC:
        reason.append(f"尚未到最后 {ENTRY_WINDOW_SEC} 秒（剩余 {remain_sec:.0f} 秒），等待")
    if open_ok and cond["all_ok"] and too_late:
        reason.append(f"剩余 {remain_sec:.1f} 秒过短，放弃本局以免 RoundClosed")
    if remain_sec <= 0:
        reason.append("本局已收盘")

    gates_ok = bool(open_ok and cond["all_ok"] and in_window and not too_late)

    local = list(room_totals)
    actions = []
    # Larger stakes pick first so a 50-wan wallet is not forced off the
    # true lowest room by earlier 10-wan fills of the same tick.
    ordered = sorted(wallet_next_amounts, key=lambda x: (-x[1], x[0]))
    ev_skips = 0
    for handle, amount, spendable in ordered:
        if not gates_ok:
            actions.append({
                "handle": handle,
                "action": "skip",
                "amount": amount,
                "room": None,
                "ev": None,
                "reason": "；".join(reason) or "不进场",
            })
            continue
        if spendable < amount:
            actions.append({
                "handle": handle,
                "action": "skip",
                "amount": amount,
                "room": None,
                "ev": None,
                "reason": f"可用余额 {spendable:,.2f} 不足下一档 {amount:,}",
            })
            continue
        room = lowest_room(local)
        ev, after = snapshot_ev(local, room, amount)
        if ev <= 1.0:
            ev_skips += 1
            actions.append({
                "handle": handle,
                "action": "skip",
                "amount": amount,
                "room": room,
                "ev": ev,
                "reason": (
                    f"最后 {ENTRY_WINDOW_SEC} 秒最低房为 {room}，"
                    f"但快照 E[倍数]={ev:.5f} ≤ 1，房间接近均衡，本钱包跳过"
                ),
            })
            continue
        local = after
        actions.append({
            "handle": handle,
            "action": "plan_bet",
            "amount": amount,
            "room": room,
            "ev": ev,
            "reason": (
                f"最后 {ENTRY_WINDOW_SEC} 秒，当时最低房为 {room}，"
                f"快照 E[倍数]={ev:.5f} > 1"
            ),
        })

    planned = sum(1 for a in actions if a["action"] == "plan_bet")
    if gates_ok and planned == 0 and ev_skips:
        reason.append("各钱包快照期望均未大于 1，房间接近均衡，跳过本局")

    return {
        "enter": planned > 0,
        "gates_ok": gates_ok,
        "planned_wallets": planned,
        "reasons": reason,
        "conditions": cond,
        "remain_sec": remain_sec,
        "in_window": in_window,
        "actions": actions,
        "room_totals_after_plan": local,
    }


def replay_closed_round(row: dict, amount: float = TIERS[0]) -> dict:
    """Score a settled closing snapshot. Does not invent wallet PnL."""
    totals = list(row["totals"])
    people = int(row["people"])
    occupied = int(row["occupied"])
    total = float(row["total"])
    cond = conditions(people, occupied, total)
    cond_legacy = total >= LEGACY_MIN_OTHERS_STAKE and cond["people_ok"] and cond["rooms_ok"]
    room = lowest_room(totals)
    ev, _after = snapshot_ev(totals, room, amount)
    killer = int(row.get("killer") or 0)
    return {
        "round": row.get("round"),
        "total": total,
        "people": people,
        "occupied": occupied,
        "min_room": room,
        "min_total": totals[room - 1],
        "killer": killer,
        "min_room_survived": killer != 0 and killer != room,
        "gates_25m": cond["all_ok"],
        "gates_50m": cond_legacy,
        "ev": ev,
        "ev_ok": ev > 1.0,
        "would_plan": bool(cond["all_ok"] and ev > 1.0),
    }
