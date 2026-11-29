#!/usr/bin/env python3
"""Live AGC Battle Royale bettor for the 12 isolated baw wallets.

User authorized unattended bets when the written rules are met
(2026-11-28): last 15s, people>=30, occupied>=6, others' total>=25M,
snapshot E[multiple]>1, 10/30/50万 ladder. From 01:58 Asia/Shanghai
onward: at most one wallet per round, rotating in WALLETS order
(beibeiid → … → vip64 → beibeiid). Advance the pointer only after
a successful broadcast. If the current wallet cannot cover its
next tier, skip to the next one that can, still one bet that round.
Uses BINANCE_BAW_DIR per profile. Never prints or reads key material.
"""
from __future__ import annotations

import json
import socket
import os
import subprocess
import sys
import time
import threading
import traceback
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from pathlib import Path

from strategy import TIERS, next_tier, plan_round, lowest_room, snapshot_ev
from wallets import WALLETS

GAME = "0x31275eeAB698cfcD97171743BE1822aa1F7DFCD4"
AGC = "0x63dea5aCdbE1F27c968907D08610A5f0A0284bA6"
BAW = os.environ.get("BAW_BIN", os.path.expanduser("~/.local/bin/baw"))
PROFILES = os.environ.get("BINANCE_BAW_PROFILES", os.path.expanduser("~/.baw-profiles"))
RPCS = [
    "https://bsc.publicnode.com",
    "https://bsc-rpc.publicnode.com",
    "https://bsc-dataseed.binance.org",
]
SH = timezone(timedelta(hours=8))
DIR = Path(__file__).resolve().parent
STATE_PATH = DIR / "live_state.json"
TIER_PATH = DIR / "tier_state.json"
LOG_PATH = DIR / "live.log"
PID_PATH = DIR / "live_bet.pid"
OVERRIDE_PATH = DIR / "stake_override.json"
STOP_PATH = DIR / "STOP_BETTING"
BET_SEL = "00d0d4b8"

PROFILE_OF = {w["handle"]: f"wallet{w['index']}" for w in WALLETS}


def now_sh() -> str:
    return datetime.now(SH).strftime("%Y-%m-%d %H:%M:%S")


def log(msg: str) -> None:
    line = f"{now_sh()} {msg}"
    print(line, flush=True)
    with LOG_PATH.open("a") as f:
        f.write(line + "\n")


HEARTBEAT = {"t": time.time()}
STATE_LOCK = threading.Lock()


def poke():
    HEARTBEAT["t"] = time.time()


def _kill_curl_children():
    try:
        subprocess.run(
            ["pkill", "-9", "-P", str(os.getpid()), "curl"],
            capture_output=True,
            timeout=2,
        )
    except Exception:
        pass


def _watchdog():
    last_log = 0.0
    while True:
        time.sleep(1.5)
        lag = time.time() - HEARTBEAT["t"]
        if lag >= 7:
            if time.time() - last_log >= 7:
                log(f"watchdog: loop stalled {lag:.1f}s, killing hung curl")
                last_log = time.time()
            _kill_curl_children()


def _http_json(url, payload, timeout):
    # Isolated process group so a hung curl can be SIGKILLed by
    # subprocess timeout or by the watchdog thread.
    r = subprocess.run(
        [
            "curl", "-sS", "--http1.1",
            "--connect-timeout", "2",
            "--max-time", str(timeout),
            "-H", "Content-Type: application/json",
            "-H", "User-Agent: Mozilla/5.0",
            "--data-binary", "@-",
            url,
        ],
        input=payload,
        capture_output=True,
        timeout=timeout + 1,
        start_new_session=True,
    )
    if r.returncode != 0:
        err = (r.stderr or b"").decode()[-200:]
        raise RuntimeError(f"curl {r.returncode}: {err}")
    return json.loads(r.stdout.decode())


def _rpc_with_deadline(payload, timeout):
    last = None
    for url in RPCS:
        try:
            data = _http_json(url, payload, timeout)
            if isinstance(data, dict) and "error" in data and "result" not in data:
                last = data["error"]
                continue
            return data
        except Exception as e:
            last = str(e)
    raise RuntimeError(f"rpc failed: {last}")


def rpc(method, params, timeout=3):
    payload = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode()
    data = _rpc_with_deadline(payload, timeout)
    if "error" in data and "result" not in data:
        raise RuntimeError(f"rpc failed: {data['error']}")
    return data["result"]


def rpc_batch(calls, timeout=5):
    payload = json.dumps(calls).encode()
    data = _rpc_with_deadline(payload, timeout)
    if isinstance(data, dict) and "error" in data and "result" not in data:
        raise RuntimeError(f"batch rpc failed: {data['error']}")
    return {item["id"]: item for item in data}


def word(hexdata, i):
    h = hexdata[2:] if hexdata.startswith("0x") else hexdata
    return int(h[i * 64 : (i + 1) * 64], 16)


def enc_addr(selector, addr):
    return selector + addr[2:].lower().zfill(64)


def enc_allow(owner, spender):
    return "0xdd62ed3e" + owner[2:].lower().zfill(64) + spender[2:].lower().zfill(64)


def encode_bet(round_id: int, room: int, amount_agc: int) -> str:
    amount_wei = int(amount_agc) * 10**18
    return (
        "0x"
        + BET_SEL
        + hex(round_id)[2:].zfill(64)
        + hex(0x60)[2:].zfill(64)
        + hex(amount_wei)[2:].zfill(64)
        + hex(1)[2:].zfill(64)
        + hex(int(room))[2:].zfill(64)
    )


def load_json(path: Path, default):
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text())
    except Exception:
        return default


def save_json(path: Path, data) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n")
    tmp.replace(path)


def load_state():
    st = load_json(STATE_PATH, {})
    st.setdefault("next_tier", {w["handle"]: TIERS[0] for w in WALLETS})
    st.setdefault("bets", {})  # round_id str -> list of bet records
    st.setdefault("settled_rounds", [])
    st.setdefault("attempted_rounds", [])
    st.setdefault("rotate_index", 0)  # next wallet in WALLETS order
    # merge tier file if present
    tiers = load_json(TIER_PATH, {}).get("next_tier") or {}
    for k, v in tiers.items():
        if k in st["next_tier"] and v in TIERS:
            st["next_tier"][k] = v
    for w in WALLETS:
        st["next_tier"].setdefault(w["handle"], TIERS[0])
    return st


def persist(state) -> None:
    with STATE_LOCK:
        save_json(STATE_PATH, state)
        save_json(TIER_PATH, {"next_tier": state["next_tier"]})


def load_override():
    data = load_json(OVERRIDE_PATH, {})
    if not isinstance(data, dict):
        return None
    try:
        amt = int(data.get("amount") or 0)
        left = int(data.get("left") or 0)
    except (TypeError, ValueError):
        return None
    if amt > 0 and left > 0:
        return {"amount": amt, "left": left}
    return None


def save_override(ov) -> None:
    if not ov or int(ov.get("left") or 0) <= 0:
        if OVERRIDE_PATH.exists():
            OVERRIDE_PATH.unlink()
        return
    save_json(OVERRIDE_PATH, {"amount": int(ov["amount"]), "left": int(ov["left"])})


def current_round():
    cr = rpc("eth_call", [{"to": GAME, "data": "0x8a19c8bc"}, "latest"])
    return word(cr, 0), word(cr, 1), word(cr, 2)


def decode_round(hexdata):
    phase = word(hexdata, 0)
    killer = word(hexdata, 1)
    opens = word(hexdata, 2)
    closes = word(hexdata, 3)
    total = word(hexdata, 6) / 1e18
    totals = [word(hexdata, 10 + i) / 1e18 for i in range(8)]
    counts = [word(hexdata, 18 + i) for i in range(8)]
    return {
        "phase": phase,
        "killer": killer if phase >= 3 else 0,
        "opens": opens,
        "closes": closes,
        "total": total,
        "totals": totals,
        "counts": counts,
        "people": sum(counts),
        "occupied": sum(1 for c in counts if c > 0),
    }


def fetch_round(rid: int):
    data = "0xd4679e73" + hex(rid)[2:].zfill(64)
    return decode_round(rpc("eth_call", [{"to": GAME, "data": data}, "latest"]))


def fetch_balances():
    calls = []
    idx = 1
    mapping = []
    for w in WALLETS:
        addr = w["address"]
        calls.append({"jsonrpc": "2.0", "id": idx, "method": "eth_call", "params": [{"to": AGC, "data": enc_addr("0x70a08231", addr)}, "latest"]})
        mapping.append((idx, w["handle"], "agc"))
        idx += 1
        calls.append({"jsonrpc": "2.0", "id": idx, "method": "eth_call", "params": [{"to": GAME, "data": enc_addr("0x70a08231", addr)}, "latest"]})
        mapping.append((idx, w["handle"], "ingame"))
        idx += 1
        calls.append({"jsonrpc": "2.0", "id": idx, "method": "eth_call", "params": [{"to": AGC, "data": enc_allow(addr, GAME)}, "latest"]})
        mapping.append((idx, w["handle"], "allowance"))
        idx += 1
    by = rpc_batch(calls)
    out = {w["handle"]: {"address": w["address"], "agc": 0.0, "ingame": 0.0, "allowance": 0.0} for w in WALLETS}
    for i, handle, field in mapping:
        out[handle][field] = int(by[i]["result"], 16) / 1e18
    for h, v in out.items():
        v["spendable"] = v["agc"] + v["ingame"]
    return out


def run_baw(profile: str, args: list[str], timeout=25) -> dict:
    env = os.environ.copy()
    env["BINANCE_BAW_DIR"] = str(Path(PROFILES) / profile)
    p = subprocess.run(
        [BAW, *args],
        env=env,
        text=True,
        capture_output=True,
        timeout=timeout,
    )
    raw = (p.stdout or "").strip() or (p.stderr or "").strip()
    try:
        return json.loads(p.stdout or "{}")
    except Exception:
        return {"success": False, "error": {"message": raw[-800:]}, "returncode": p.returncode}


def place_bet(handle: str, address: str, round_id: int, room: int, amount: int) -> dict:
    profile = PROFILE_OF[handle]
    data = encode_bet(round_id, room, amount)
    rec = {
        "handle": handle,
        "address": address,
        "round": round_id,
        "room": room,
        "amount": amount,
        "txHash": None,
        "status": "failed",
        "error": None,
    }
    prev = run_baw(
        profile,
        [
            "contract-call",
            "preview",
            "--binanceChainId",
            "56",
            "--from",
            address,
            "--to",
            GAME,
            "--value",
            "0",
            "--inputData",
            data,
            "--json",
        ],
    )
    if not prev.get("success"):
        rec["error"] = prev.get("error") or prev
        rec["status"] = "preview_failed"
        return rec
    pdata = prev.get("data") or {}
    request_id = pdata.get("requestId")
    if not request_id:
        rec["error"] = {"message": "preview had no requestId", "preview": prev}
        rec["status"] = "preview_failed"
        return rec
    rec["requireConfirmation"] = pdata.get("requireConfirmation")
    exe = run_baw(profile, ["contract-call", "execute", "--requestId", request_id, "--json"])
    if not exe.get("success"):
        rec["error"] = exe.get("error") or exe
        rec["status"] = "execute_failed"
        return rec
    ed = exe.get("data") or {}
    rec["status"] = ed.get("status") or "unknown"
    rec["txHash"] = ed.get("txHash")
    rec["orderId"] = ed.get("orderId")
    return rec


def pick_one_wallet(state, bals, amount=None):
    """Return (index, handle, amount, spendable) for this round's single wallet."""
    n = len(WALLETS)
    start = int(state.get("rotate_index") or 0) % n
    for i in range(n):
        idx = (start + i) % n
        w = WALLETS[idx]
        h = w["handle"]
        amt = int(amount if amount is not None else state["next_tier"].get(h, TIERS[0]))
        info = bals.get(h) or {}
        spend = float(info.get("spendable") or 0)
        allow = float(info.get("allowance") or 0)
        ingame = float(info.get("ingame") or 0)
        if spend >= amt and (ingame + allow) >= amt:
            return idx, h, amt, spend
    w = WALLETS[start]
    h = w["handle"]
    amt = int(amount if amount is not None else state["next_tier"].get(h, TIERS[0]))
    spend = float((bals.get(h) or {}).get("spendable") or 0)
    return start, h, amt, spend


def try_enter(state, rid, remain, rd, bals) -> None:
    if str(rid) in state["attempted_rounds"] or rid in state["attempted_rounds"]:
        return
    ov = load_override()
    force_amt = int(ov["amount"]) if ov else None
    rot_idx, handle, amt, spend = pick_one_wallet(state, bals, amount=force_amt)
    wallet_next = [(handle, amt, spend)]
    plan = plan_round(
        remain_sec=remain,
        phase=rd["phase"],
        people=rd["people"],
        occupied=rd["occupied"],
        others_total=rd["total"],
        room_totals=rd["totals"],
        wallet_next_amounts=wallet_next,
    )
    planned = [a for a in plan["actions"] if a["action"] == "plan_bet"]
    # User-requested special stake: if gates pass but EV would skip, still
    # enter the lowest room. Do not spend a normal-ladder skip for this.
    if ov and not planned and plan.get("gates_ok"):
        room = lowest_room(rd["totals"])
        ev, _ = snapshot_ev(list(rd["totals"]), room, amt)
        planned = [{
            "handle": handle,
            "action": "plan_bet",
            "amount": amt,
            "room": room,
            "ev": ev,
        }]
        plan["enter"] = True
        plan["planned_wallets"] = 1
        log(f"stake override forcing {handle} room{room} {amt} ev={ev:.4f}")
    log(
        f"round {rid} remain={remain:.1f}s slot={handle} idx={rot_idx} "
        f"people={rd['people']} occ={rd['occupied']} "
        f"total={rd['total']:,.0f} rooms={[int(x) for x in rd['totals']]} "
        f"enter={plan['enter']} planned={plan['planned_wallets']} reasons={plan['reasons']}"
    )
    if not plan["enter"]:
        if remain < 4 and plan["gates_ok"] is False:
            pass
        # Mark attempted only once the window is closing or we decided to skip for EV/gates while in window
        if 0 < remain <= 15:
            # If gates failed or all EV skipped, do not retry this round
            if not plan["gates_ok"] or (plan["gates_ok"] and plan["planned_wallets"] == 0):
                state["attempted_rounds"].append(str(rid))
                persist(state)
        return

    state["attempted_rounds"].append(str(rid))
    persist(state)
    addr_of = {w["handle"]: w["address"] for w in WALLETS}
    log(f"ENTER round {rid}: " + ", ".join(f"{a['handle']} room{a['room']} {a['amount']}" for a in planned))
    results = []
    with ThreadPoolExecutor(max_workers=len(planned)) as ex:
        futs = {
            ex.submit(place_bet, a["handle"], addr_of[a["handle"]], rid, int(a["room"]), int(a["amount"])): a
            for a in planned
        }
        for fut in as_completed(futs):
            rec = fut.result()
            rec["ev"] = futs[fut].get("ev")
            results.append(rec)
            if rec.get("txHash"):
                log(f"  {rec['handle']} {rec['status']} room{rec['room']} {rec['amount']} tx={rec['txHash']}")
            else:
                log(f"  {rec['handle']} {rec['status']} room{rec.get('room')} err={rec.get('error')}")
    state["bets"][str(rid)] = results
    if any(rec.get("txHash") and rec.get("status") in ("BROADCASTED", "FINISHED", "success") for rec in results):
        state["rotate_index"] = (rot_idx + 1) % len(WALLETS)
        state["rotate_last"] = handle
        log(f"rotation advanced to idx={state['rotate_index']} next={WALLETS[state['rotate_index']]['handle']}")
        if ov:
            ov["left"] = int(ov["left"]) - 1
            save_override(ov)
            log(f"stake override consumed, left={ov['left']} amount={ov['amount']}")
    persist(state)


def settle_if_needed(state, rid: int) -> None:
    bets = state["bets"].get(str(rid))
    if not bets:
        return
    if str(rid) in state["settled_rounds"]:
        return
    rd = fetch_round(rid)
    if rd["phase"] < 3:
        return
    if rd["phase"] == 4:
        result = "refund"
        killer = 0
    else:
        killer = rd["killer"]
        result = None
    updates = {}
    for rec in bets:
        if rec.get("status") not in ("BROADCASTED", "FINISHED", "success"):
            continue
        room = rec.get("room")
        handle = rec["handle"]
        if result == "refund":
            outcome = "refund"
        elif killer and room == killer:
            outcome = "lose"
        elif killer:
            outcome = "win"
        else:
            continue
        rec["outcome"] = outcome
        rec["killer"] = killer
        prev = state["next_tier"].get(handle, TIERS[0])
        state["next_tier"][handle] = next_tier(prev, outcome)
        updates[handle] = f"{outcome} {prev}->{state['next_tier'][handle]}"
    state["settled_rounds"].append(str(rid))
    persist(state)
    log(f"SETTLED round {rid} phase={rd['phase']} killer={killer} {updates}")


def write_pid():
    PID_PATH.write_text(str(os.getpid()))


def main():
    if STOP_PATH.exists():
        log("STOP_BETTING present; refusing to start")
        return
    if PID_PATH.exists():
        try:
            old = int(PID_PATH.read_text().strip())
            os.kill(old, 0)
            log(f"already running pid={old}, exit")
            return
        except Exception:
            pass
    write_pid()
    socket.setdefaulttimeout(4)
    poke()
    threading.Thread(target=_watchdog, name="rpc-watchdog", daemon=True).start()
    log("live bettor started; waiting for qualifying rounds")
    state = load_state()

    def settle_worker():
        while True:
            time.sleep(8)
            try:
                # Reload from disk so this thread cannot block betting.
                snap = load_state()
                for old in list(snap.get("bets") or {}):
                    if str(old) not in (snap.get("settled_rounds") or []):
                        settle_if_needed(snap, int(old))
                        # copy tier results back if main is mid-round
                        with STATE_LOCK:
                            state["next_tier"] = snap["next_tier"]
                            state["settled_rounds"] = snap["settled_rounds"]
                            state["bets"][str(old)] = snap["bets"].get(str(old), state["bets"].get(str(old)))
            except Exception:
                log("settle thread: " + traceback.format_exc())

    threading.Thread(target=settle_worker, name="settle", daemon=True).start()
    last_rid = None
    last_wait_log = 0.0
    try:
        while True:
            try:
                poke()
                t0 = time.time()
                rid, opens, closes = current_round()
                took = time.time() - t0
                if took >= 1.5:
                    log(f"slow current_round {took:.1f}s")
                poke()
                remain = closes - time.time()
                if rid != last_rid:
                    log(f"watching round {rid} open={datetime.fromtimestamp(opens, SH)} close={datetime.fromtimestamp(closes, SH)} remain={remain:.0f}s")
                    last_rid = rid
                t0 = time.time()
                rd = fetch_round(rid)
                took = time.time() - t0
                if took >= 1.5:
                    log(f"slow fetch_round {took:.1f}s")
                poke()
                remain = rd["closes"] - time.time()
                if rd["phase"] == 0 and 4 <= remain <= 16:
                    bals = fetch_balances()
                    try_enter(state, rid, remain, rd, bals)
                    time.sleep(0.4)
                    continue
                if remain > 16:
                    sleep_for = min(max(remain - 15.3, 0.3), 3.0)
                    now = time.time()
                    if now - last_wait_log >= 20:
                        log(f"wait round {rid} remain={remain:.0f}s")
                        last_wait_log = now
                    time.sleep(sleep_for)
                    poke()
                    continue
                if remain < 4:
                    time.sleep(0.8)
                    poke()
                    continue
                time.sleep(0.5)
            except Exception:
                log("loop error: " + traceback.format_exc())
                time.sleep(2)
    finally:
        try:
            if PID_PATH.exists() and PID_PATH.read_text().strip() == str(os.getpid()):
                PID_PATH.unlink()
        except Exception:
            pass


if __name__ == "__main__":
    main()
