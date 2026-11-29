
import json, re, subprocess, sys, time, urllib.request
from pathlib import Path

DIR = Path(__file__).resolve().parent
STDOUT_LOG = "/tmp/live_bet_stdout.log"
GAME = "0x31275eeAB698cfcD97171743BE1822aa1F7DFCD4"
RPCS = [
    "https://bsc.publicnode.com",
    "https://bsc-rpc.publicnode.com",
    "https://bsc-dataseed.binance.org",
]
ORDER = [
    "beibeiid.ai","shifuid.ai","yichunlizh.ai","babaid.ai",
    "guguid.ai","mamaid.ai","jiujiuid.ai","longlongid.ai",
    "nanaid.ai","khmily.ai","dwx778.ai","vip64.ai",
]
HANDLED = set(json.loads(sys.argv[1]))

def rpc(method, params, timeout=10):
    payload = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode()
    last = None
    for url in RPCS:
        try:
            req = urllib.request.Request(url, data=payload, headers={"Content-Type": "application/json", "User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                data = json.loads(r.read().decode())
            if "error" in data:
                last = data["error"]
                continue
            return data["result"]
        except Exception as e:
            last = str(e)
    raise RuntimeError("rpc failed: %s" % last)

def word(hexdata, i):
    h = hexdata[2:] if hexdata.startswith("0x") else hexdata
    return int(h[i * 64 : (i + 1) * 64], 16)

def fetch_round(rid):
    raw = rpc("eth_call", [{"to": GAME, "data": "0xd4679e73" + hex(rid)[2:].zfill(64)}, "latest"])
    phase = word(raw, 0)
    killer = word(raw, 1) if phase >= 3 else 0
    return {
        "phase": phase,
        "killer": killer,
        "total": word(raw, 6) / 1e18,
        "totals": [word(raw, 10 + i) / 1e18 for i in range(8)],
        "killed_total": word(raw, 7) / 1e18,
        "burn": word(raw, 8) / 1e18,
        "survivor_pool": word(raw, 9) / 1e18,
    }

def tx_status(tx):
    rec = rpc("eth_getTransactionReceipt", [tx])
    return None if not rec else rec.get("status")

def find_process():
    p = subprocess.run(["pgrep", "-af", "python3 -u live_bet.py"], capture_output=True, text=True)
    for ln in (p.stdout or "").splitlines():
        if "pgrep" in ln or "python3 -c" in ln or "agc_watchdog_fire.py" in ln:
            continue
        if "live_bet.py" in ln:
            try:
                return True, int(ln.split()[0])
            except Exception:
                return True, None
    return False, None

def restart_process():
    with open(STDOUT_LOG, "a") as out:
        subprocess.Popen(
            ["python3", "-u", "live_bet.py"],
            cwd=str(DIR),
            stdout=out,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    time.sleep(1.2)
    return find_process()

def dedupe(lines):
    out, prev = [], None
    for ln in lines:
        if ln == prev:
            continue
        out.append(ln)
        prev = ln
    return out

def fmt_int(n):
    return f"{int(round(float(n))):,}"

def fmt_amt(n):
    return f"{float(n):,.2f}"

def rooms_zh(totals):
    return "、".join(f"{i+1}号 {fmt_int(t)}" for i, t in enumerate(totals))

def clean_reasons(s):
    s = s.strip()
    if s.startswith("[") and s.endswith("]"):
        s = s[1:-1]
    parts = []
    for p in re.findall(r"'([^']*)'|\"([^\"]*)\"", s):
        parts.append(p[0] or p[1])
    return "；".join(parts) if parts else s.strip("[]'\" ")

def payout_text(amount, chain, outcome):
    if outcome == "refund":
        return f"本局退本，预估退回 {fmt_int(amount)} AGC。"
    if outcome == "lose":
        return "所在房间被击杀，预估赔付 0 AGC。"
    if outcome != "win":
        return "结果无法识别，未计算预估赔付。"
    if not chain:
        return "链上收盘数据暂时没取到，无法计算预估赔付。"
    killer = chain["killer"]
    total = chain["total"]
    totals = chain["totals"]
    t_kill = totals[killer - 1] if killer and 1 <= killer <= 8 else None
    parts = []
    if killer:
        parts.append(f"杀手房间为 {killer}")
    parts.append(f"链上收盘总注 {fmt_int(total)} AGC")
    parts.append(f"各房注额为 {rooms_zh(totals)}")
    if chain.get("killed_total") or chain.get("burn") or chain.get("survivor_pool"):
        parts.append(
            f"被击房间 {fmt_int(chain['killed_total'])}，销毁 {fmt_int(chain['burn'])}，可分配 {fmt_int(chain['survivor_pool'])}"
        )
    if t_kill is not None and total - t_kill > 0:
        pay = amount * (1 + 0.95 * t_kill / (total - t_kill))
        parts.append(
            "按官方公式（存活房间保留本金，并分享被击房间的 95%，另 5% 销毁）"
            f"预估赔付约 {fmt_amt(pay)} AGC"
        )
    else:
        parts.append("公式分母无效，无法计算预估赔付")
    return "。".join(parts) + "。"

STOP_PATH = DIR / "STOP_BETTING"
running, pid = find_process()
restarted = False
restart_error = None
stopped_by_user = STOP_PATH.exists()
killed_against_stop = False
if stopped_by_user:
    if running and pid:
        try:
            import os, signal
            os.kill(pid, signal.SIGTERM)
            time.sleep(0.4)
            if find_process()[0]:
                os.kill(pid, signal.SIGKILL)
                time.sleep(0.2)
        except Exception:
            pass
        running, pid = find_process()
        if not running:
            killed_against_stop = True
    # User asked to stop betting: never auto-restart.
elif not running:
    running, pid = restart_process()
    restarted = bool(running)
    if not running:
        restart_error = "进程已停止，重启后仍未看到 python3 -u live_bet.py"

text = (DIR / "live.log").read_text(errors="replace") if (DIR / "live.log").exists() else ""
lines = dedupe([ln.rstrip() for ln in text.splitlines() if ln.strip()])

st = {}
sp = DIR / "live_state.json"
if sp.exists():
    try:
        st = json.loads(sp.read_text())
    except Exception:
        st = {}

watch_re = re.compile(
    r"^(?P<ts>\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}) watching round (?P<rid>\d+) open=(?P<open>.+?) close=(?P<close>.+?) remain=(?P<remain>\S+)$"
)
window_re = re.compile(
    r"^(?P<ts>\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}) round (?P<rid>\d+) remain=(?P<remain>\S+)s(?: slot=(?P<slot>\S+) idx=(?P<idx>\d+))? people=(?P<people>\d+) occ=(?P<occ>\d+) total=(?P<total>[0-9,]+) rooms=(?P<rooms>\[[^\]]+\]) enter=(?P<enter>True|False) planned=(?P<planned>\d+) reasons=(?P<reasons>.*)$"
)
enter_re = re.compile(r"^(?P<ts>\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}) ENTER round (?P<rid>\d+): (?P<body>.+)$")
tx_re = re.compile(r"^(?P<ts>\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})\s+(?P<handle>\S+) (?P<status>\S+) room(?P<room>\d+) (?P<amount>\d+) tx=(?P<tx>0x[0-9a-fA-F]+)$")
rot_re = re.compile(r"^(?P<ts>\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}) rotation advanced to idx=(?P<idx>\d+) next=(?P<next>\S+)$")
settle_re = re.compile(r"^(?P<ts>\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}) SETTLED round (?P<rid>\d+) phase=(?P<phase>\d+) killer=(?P<killer>\d+) (?P<body>.*)$")
start_re = re.compile(r"^(?P<ts>\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}) live bettor started")

watched = []
window_rounds = set()
skips = {}
entries = {}
txs = {}
settles = {}
rotates = []
starts = []
cur_enter_rid = None

for line in lines:
    m = start_re.match(line)
    if m:
        starts.append(m.group("ts"))
        continue
    m = watch_re.match(line)
    if m:
        watched.append({"rid": int(m.group("rid")), "ts": m.group("ts"), "close": m.group("close")})
        continue
    m = window_re.match(line)
    if m:
        rid = int(m.group("rid"))
        remain = float(m.group("remain"))
        reasons = m.group("reasons")
        waiting = "尚未到最后" in reasons and "等待" in reasons
        if remain <= 15:
            window_rounds.add(rid)
            if m.group("enter") == "False" and not waiting:
                skips[rid] = {
                    "key": "skip:%s" % rid,
                    "ts": m.group("ts"),
                    "round": rid,
                    "wallet": m.group("slot"),
                    "people": int(m.group("people")),
                    "occupied": int(m.group("occ")),
                    "total": m.group("total"),
                    "reasons": clean_reasons(reasons),
                }
        continue
    m = enter_re.match(line)
    if m:
        rid = int(m.group("rid"))
        cur_enter_rid = rid
        legs = []
        for part in m.group("body").split(", "):
            mm = re.match(r"(\S+) room(\d+) (\d+)", part)
            if mm:
                legs.append({"handle": mm.group(1), "room": int(mm.group(2)), "amount": int(mm.group(3))})
        entries[rid] = {"key": "entry:%s" % rid, "ts": m.group("ts"), "round": rid, "legs": legs}
        continue
    m = tx_re.match(line)
    if m:
        rid = cur_enter_rid
        rec = {
            "key": "tx:%s" % m.group("tx").lower(),
            "ts": m.group("ts"),
            "round": rid,
            "handle": m.group("handle"),
            "status": m.group("status"),
            "room": int(m.group("room")),
            "amount": int(m.group("amount")),
            "tx": m.group("tx"),
        }
        txs.setdefault(rid, []).append(rec)
        continue
    m = rot_re.match(line)
    if m:
        rotates.append({"ts": m.group("ts"), "idx": int(m.group("idx")), "next": m.group("next")})
        continue
    m = settle_re.match(line)
    if m:
        settles[int(m.group("rid"))] = {
            "key": "settle:%s" % m.group("rid"),
            "ts": m.group("ts"),
            "round": int(m.group("rid")),
            "phase": int(m.group("phase")),
            "killer": int(m.group("killer")),
            "body": m.group("body"),
        }
        continue

missed = {}
for a, b in zip(watched, watched[1:]):
    if a["rid"] != b["rid"] and a["rid"] not in window_rounds:
        missed[a["rid"]] = {
            "key": "missed:%s" % a["rid"],
            "ts": a["ts"],
            "round": a["rid"],
            "watch_ts": a["ts"],
            "next_round": b["rid"],
            "next_watch_ts": b["ts"],
            "close": a["close"],
        }

def parse_settle_body(body):
    out = []
    for m in re.finditer(r"'([^']+)': '(win|lose|refund) (\d+)->(\d+)'", body or ""):
        out.append({"handle": m.group(1), "outcome": m.group(2), "prev": int(m.group(3)), "next": int(m.group(4))})
    return out

def fresh(key):
    return bool(key) and key not in HANDLED

new_keys = []
for rid, ev in list(settles.items()):
    if fresh(ev["key"]):
        try:
            ev["chain"] = fetch_round(rid)
        except Exception as e:
            ev["chain_error"] = str(e)
        new_keys.append(ev["key"])
for rid, lst in txs.items():
    if not fresh("entry:%s" % rid):
        for rec in lst:
            if fresh(rec["key"]):
                # leftover tx for an already-reported entry; still mark handled later, do not display unless entry is new
                pass
        continue
    for rec in lst:
        try:
            rec["tx_receipt_status"] = tx_status(rec["tx"])
        except Exception as e:
            rec["tx_receipt_error"] = str(e)

paragraphs = []
if restarted:
    paragraphs.append("自动下注进程刚才停了，已经重新拉起（pid %s，Asia/Shanghai）。" % pid)
    if pid:
        new_keys.append("restart:%s" % pid)
    if starts:
        new_keys.append("restart:%s" % starts[-1])
elif restart_error:
    paragraphs.append("自动下注进程已停止，尝试重启失败。" + restart_error)

for ts in starts:
    key = "restart:%s" % ts
    if fresh(key) and not restarted:
        paragraphs.append("日志显示自动下注进程在 %s（Asia/Shanghai）重新启动。" % ts)
        new_keys.append(key)

rounds = sorted(set(list(entries) + list(settles) + list(skips) + list(missed)))
for rid in rounds:
    if not (fresh("entry:%s" % rid) or fresh("settle:%s" % rid) or fresh("skip:%s" % rid) or fresh("missed:%s" % rid)):
        continue
    bits = ["%s 局（Asia/Shanghai）：" % rid]
    entry = entries.get(rid)
    skip = skips.get(rid)
    miss = missed.get(rid)
    settle = settles.get(rid)
    if entry and fresh(entry["key"]):
        new_keys.append(entry["key"])
        legs = entry["legs"]
        if len(legs) == 1:
            l = legs[0]
            bits.append("轮到 %s，已进场，%s 号房间，下注 %s AGC。" % (l["handle"], l["room"], fmt_int(l["amount"])))
        else:
            bits.append("已进场：" + "；".join("%s %s号房间 %s AGC" % (l["handle"], l["room"], fmt_int(l["amount"])) for l in legs) + "。")
        for rec in txs.get(rid, []):
            new_keys.append(rec["key"])
            link = "https://bscscan.com/tx/%s" % rec["tx"]
            stt = rec.get("tx_receipt_status")
            if stt == "0x1":
                conf = "已上链确认（status 0x1）"
            elif stt == "0x0":
                conf = "链上收据显示失败（status 0x0）"
            elif rec.get("tx_receipt_error"):
                conf = "收据查询失败（%s）" % rec["tx_receipt_error"]
            else:
                conf = "链上收据尚未取到"
            who = rec.get("handle") or ""
            bits.append("%s 交易%s：%s" % (who, conf, link))
    elif skip and fresh(skip["key"]):
        new_keys.append(skip["key"])
        who = skip.get("wallet") or "未知钱包"
        bits.append("轮到 %s，最后 15 秒检查未进场，原因：%s。人数 %s，有人房间 %s，当时总注 %s AGC。未下注。" % (who, skip["reasons"], skip["people"], skip["occupied"], skip["total"]))
    elif miss and fresh(miss["key"]):
        new_keys.append(miss["key"])
        bits.append("日志里没有最后 15 秒的检查记录。进程在 %s 开始盯本局，直到 %s 才开始盯 %s 局，这局窗口被漏掉了，没有下注。" % (miss["watch_ts"], miss["next_watch_ts"], miss["next_round"]))
    if settle and fresh(settle["key"]):
        new_keys.append(settle["key"])
        results = parse_settle_body(settle["body"])
        chain = settle.get("chain")
        if settle.get("chain_error") and not chain:
            bits.append("已结算，killer=%s，phase=%s，但链上收盘数据暂时没取到（%s），无法计算预估赔付。" % (settle["killer"], settle["phase"], settle["chain_error"]))
        elif not results:
            bits.append("已结算，phase=%s，killer=%s。" % (settle["phase"], settle["killer"]))
        else:
            for r in results:
                leg = None
                if entry:
                    for l in entry["legs"]:
                        if l["handle"] == r["handle"]:
                            leg = l
                            break
                amount = leg["amount"] if leg else r["prev"]
                room = leg["room"] if leg else None
                outcome_zh = {"win": "获胜", "lose": "失败", "refund": "退本"}.get(r["outcome"], r["outcome"])
                room_txt = "（%s 号房间）" % room if room else ""
                bits.append(chr(10) + '结算：%s%s%s。%s下一档为 %s AGC。' % (r['handle'], room_txt, outcome_zh, payout_text(amount, chain, r['outcome']), fmt_int(r['next'])))
    if len(bits) > 1:
        paragraphs.append("".join(bits))

next_wallet = None
idx = st.get("rotate_index")
if rotates:
    next_wallet = rotates[-1]["next"]
    idx = rotates[-1]["idx"]
elif isinstance(idx, int) and 0 <= idx < len(ORDER):
    next_wallet = ORDER[idx]

current = watched[-1] if watched else None
if (paragraphs or restarted or restart_error) and running and current:
    close = str(current.get("close") or "").replace("+08:00", " Asia/Shanghai")
    nw = "下一局轮到 %s。" % next_wallet if next_wallet else ""
    paragraphs.append("进程仍在运行，正在盯 %s 局，收盘 %s。%s" % (current["rid"], close, nw))

uniq = []
for k in new_keys:
    if k and k not in HANDLED and k not in uniq:
        uniq.append(k)

last_line = lines[-1] if lines else None
last_ts = None
if last_line:
    mm = re.match(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})", last_line)
    if mm:
        last_ts = mm.group(1)

message = "\n\n".join(paragraphs) if paragraphs else ""
if not uniq and not restarted and not restart_error:
    message = ""

print(json.dumps({
    "ok": True,
    "running": running,
    "pid": pid,
    "restarted": restarted,
    "restart_error": restart_error,
    "stopped_by_user": stopped_by_user,
    "killed_against_stop": killed_against_stop,
    "message": message,
    "new_keys": uniq,
    "last_log_time": last_ts,
    "last_log_line": last_line,
}, ensure_ascii=False))

