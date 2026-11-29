#!/usr/bin/env python3
"""Read-only paper planner for the 12-wallet AGC Battle Royale rules.

Queries BSC via eth_call only. Prints a plan. Does not sign, approve,
or send any transaction. Refuses to do so even if asked via flags.
"""

from __future__ import annotations

import argparse
import json
import time
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

from strategy import (
    MAX_TIER,
    MIN_OTHERS_STAKE,
    TIERS,
    conditions,
    lowest_room,
    plan_round,
    replay_closed_round,
    snapshot_ev,
)
from wallets import WALLETS

GAME = "0x31275eeAB698cfcD97171743BE1822aa1F7DFCD4"
AGC = "0x63dea5aCdbE1F27c968907D08610A5f0A0284bA6"
RPCS = [
    "https://bsc-dataseed.binance.org",
    "https://bsc-dataseed1.binance.org",
    "https://bsc-rpc.publicnode.com",
]
SH = timezone(timedelta(hours=8))
STATE_PATH = Path(__file__).resolve().parent / "tier_state.json"
DEFAULT_REPLAY = Path(__file__).resolve().parent / "arena-rounds.json"


def rpc(method, params):
    payload = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode()
    last = None
    for url in RPCS:
        try:
            req = urllib.request.Request(url, data=payload, headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=15) as r:
                data = json.loads(r.read().decode())
            if "error" in data:
                last = data["error"]
                continue
            return data["result"]
        except Exception as e:
            last = str(e)
    raise RuntimeError(f"all rpcs failed: {last}")


def eth_call(to, data):
    return rpc("eth_call", [{"to": to, "data": data}, "latest"])


def word(hexdata, i):
    h = hexdata[2:] if hexdata.startswith("0x") else hexdata
    return int(h[i * 64:(i + 1) * 64], 16)


def enc_addr(selector, addr):
    return selector + addr[2:].lower().zfill(64)


def enc_allow(owner, spender):
    return "0xdd62ed3e" + owner[2:].lower().zfill(64) + spender[2:].lower().zfill(64)


def fmt(ts):
    return datetime.fromtimestamp(ts, SH).strftime("%Y-%m-%d %H:%M:%S")


def load_tiers():
    if not STATE_PATH.exists():
        return {w["handle"]: TIERS[0] for w in WALLETS}
    data = json.loads(STATE_PATH.read_text())
    out = {w["handle"]: TIERS[0] for w in WALLETS}
    for k, v in data.get("next_tier", {}).items():
        if k in out and v in TIERS:
            out[k] = v
    return out


def snapshot():
    now = int(time.time())
    cr = eth_call(GAME, "0x8a19c8bc")
    rid, opens, closes = word(cr, 0), word(cr, 1), word(cr, 2)
    rd = eth_call(GAME, "0xd4679e73" + hex(rid)[2:].zfill(64))
    phase = word(rd, 0)
    totals = [word(rd, 10 + i) / 1e18 for i in range(8)]
    counts = [word(rd, 18 + i) for i in range(8)]
    people = sum(counts)
    occupied = sum(1 for c in counts if c > 0)
    total = word(rd, 6) / 1e18
    wallets = []
    for w in WALLETS:
        addr = w["address"]
        agc = int(eth_call(AGC, enc_addr("0x70a08231", addr)), 16) / 1e18
        ingame = int(eth_call(GAME, enc_addr("0x70a08231", addr)), 16) / 1e18
        staked = int(eth_call(GAME, enc_addr("0xaf500ba3", addr)), 16) / 1e18
        allow = int(eth_call(AGC, enc_allow(addr, GAME)), 16) / 1e18
        bnb = int(rpc("eth_getBalance", [addr, "latest"]), 16) / 1e18
        wallets.append({
            **w,
            "agc": agc,
            "ingame": ingame,
            "staked": staked,
            "allowance": allow,
            "bnb": bnb,
            "spendable": agc + ingame,
        })
    return {
        "queried_at_shanghai": fmt(now),
        "queried_at_unix": now,
        "round_id": rid,
        "phase": phase,
        "opens": fmt(opens),
        "closes": fmt(closes),
        "remain": closes - now,
        "total": total,
        "people": people,
        "occupied": occupied,
        "room_totals": totals,
        "room_counts": counts,
        "wallets": wallets,
    }


def replay(path: Path) -> dict:
    data = json.loads(path.read_text())
    rows = [r for r in data.get("rows", []) if int(r.get("phase") or 0) == 3]
    scored = [replay_closed_round(r) for r in rows]
    scored.sort(key=lambda x: x["round"] or 0)
    n = len(scored)
    n_25 = sum(1 for s in scored if s["gates_25m"])
    n_50 = sum(1 for s in scored if s["gates_50m"])
    newly = [s for s in scored if s["gates_25m"] and not s["gates_50m"]]
    plan_25 = [s for s in scored if s["would_plan"]]
    ev_fail_25 = [s for s in scored if s["gates_25m"] and not s["ev_ok"]]
    evs_100k = [s["ev"] for s in scored if s["gates_25m"]]
    return {
        "source": str(path),
        "queried_at_shanghai": data.get("queried_at_shanghai"),
        "n_settled": n,
        "n_gates_25m": n_25,
        "n_gates_50m": n_50,
        "n_25m_not_50m": len(newly),
        "rounds_25m_not_50m": [s["round"] for s in newly],
        "n_would_plan_25m_and_ev": len(plan_25),
        "rounds_would_plan": [s["round"] for s in plan_25],
        "n_25m_but_ev_le_1": len(ev_fail_25),
        "rounds_25m_but_ev_le_1": [s["round"] for s in ev_fail_25],
        "mean_ev_among_25m": (sum(evs_100k) / len(evs_100k)) if evs_100k else None,
        "caveat": (
            "Closing totals, not a last-15s live book. Snapshot E[multiple] > 1 "
            "is a conditional expectation at that instant, not a locked long-run edge. "
            "min_room_survived is the settled killer vs the closing lowest room; "
            "it is not this set of 12 wallets' realized PnL."
        ),
        "rows": scored,
    }


def main():
    parser = argparse.ArgumentParser(description="Read-only AGC arena paper planner")
    parser.add_argument("--send", action="store_true", help="unsupported; the script will refuse")
    parser.add_argument(
        "--replay",
        nargs="?",
        const=str(DEFAULT_REPLAY),
        default=None,
        help="score settled rounds from a local JSON file (default: arena-rounds.json); no RPC",
    )
    args = parser.parse_args()
    if args.send:
        raise SystemExit("Refusing to send: this planner is read-only and never signs or broadcasts.")

    if args.replay:
        out = replay(Path(args.replay))
        print(json.dumps(out, ensure_ascii=False, indent=2))
        print("\n--- replay summary ---", file=__import__("sys").stderr)
        print(
            f"settled={out['n_settled']}  25m={out['n_gates_25m']}  "
            f"50m={out['n_gates_50m']}  25m_not_50m={out['n_25m_not_50m']}  "
            f"25m+EV>1={out['n_would_plan_25m_and_ev']}",
            file=__import__("sys").stderr,
        )
        print("would plan:", out["rounds_would_plan"], file=__import__("sys").stderr)
        print(out["caveat"], file=__import__("sys").stderr)
        return

    snap = snapshot()
    tiers = load_tiers()
    cond = conditions(snap["people"], snap["occupied"], snap["total"])
    amounts = [
        (w["handle"], tiers[w["handle"]], w["spendable"])
        for w in snap["wallets"]
    ]
    plan = plan_round(
        remain_sec=snap["remain"],
        phase=snap["phase"],
        people=snap["people"],
        occupied=snap["occupied"],
        others_total=snap["total"],
        room_totals=snap["room_totals"],
        wallet_next_amounts=amounts,
    )
    lowest = lowest_room(snap["room_totals"]) if len(snap["room_totals"]) == 8 else None
    ev_now = None
    if lowest is not None:
        ev_now, _ = snapshot_ev(snap["room_totals"], lowest, TIERS[0])
    out = {
        "snapshot": snap,
        "plan": plan,
        "next_tiers": tiers,
        "game": GAME,
        "agc": AGC,
        "min_others_stake": MIN_OTHERS_STAKE,
        "lowest_room": lowest,
        "snapshot_ev_100k_into_lowest": ev_now,
    }
    print(json.dumps(out, ensure_ascii=False, indent=2))
    print("\n--- plan summary ---", file=__import__("sys").stderr)
    print(
        f"As of {snap['queried_at_shanghai']} Asia/Shanghai  "
        f"round {snap['round_id']}  remain {snap['remain']}s",
        file=__import__("sys").stderr,
    )
    print(
        f"people={snap['people']} occupied={snap['occupied']} "
        f"others_total={snap['total']:,.0f} (gate {MIN_OTHERS_STAKE:,.0f})  "
        f"gates_ok={plan['gates_ok']} enter={plan['enter']} "
        f"planned={plan['planned_wallets']}",
        file=__import__("sys").stderr,
    )
    if ev_now is not None:
        print(
            f"lowest room now: {lowest}  snapshot E[multiple] if +{TIERS[0]:,}: {ev_now:.5f}",
            file=__import__("sys").stderr,
        )
    if plan["reasons"]:
        print("reasons:", " | ".join(plan["reasons"]), file=__import__("sys").stderr)


if __name__ == "__main__":
    main()
