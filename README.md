# AGC Battle Royale Agent / AGC 大逃杀自动下注 Agent

A Binance Agentic Wallet agent that plays [AGC Battle Royale](https://agcc.fun/arena.html) on BNB Chain. It watches each round on-chain, and only bets when the user's hard rules are met: enough players and rooms, a large enough pot, a snapshot expected multiple above 1, and entry in the last 15 seconds into the smallest-stake room. Twelve Agent IDs rotate, one wallet per round, with a 100k → 300k → 500k AGC stake ladder.

这是一个基于币安 Agentic Wallet Agent ID、在 BNB Chain 上参与 [AGC 大逃杀](https://agcc.fun/arena.html) 的自动下注 Agent。它实时读取链上局数据，只有在人数、开房数、别人总注都达到门槛，并且快照预期倍数大于 1 时，才在最后 15 秒进入当时注额最小的房间。12 个 Agent ID 轮流上场，每局只下一个钱包，注额按 10 万 → 30 万 → 50 万爬档。

This repository contains **no private keys, mnemonics, session tokens, or baw profiles**. Wallet addresses and Agent IDs below are public.

本仓库不含私钥、助记词、会话令牌或 baw 配置档案。文中的钱包地址和 Agent ID 都是公开信息。

## Agent ID integration / Agent ID 如何接入

Each of the 12 Binance Agentic Wallet identities (for example `yichunlizh.ai`, `beibeiid.ai`) maps to its own BNB Chain address in `wallets.py`, and to an isolated official `baw` CLI profile (`wallet1` … `wallet12`).

The agent never reads key material. When a round qualifies, `live_bet.py` calls the official CLI:

1. `baw contract-call preview` against the game contract, using `BINANCE_BAW_DIR` for that Agent ID.
2. After the user-authorized unattended mode is on, `baw contract-call execute --requestId …` broadcasts the stake.
3. The rotate pointer advances only after a successful broadcast, so the next qualifying round uses the next Agent ID.

Keys stay inside Agentic Wallet. Every fill is a normal on-chain transaction that can be checked on BscScan.

12 个币安 Agentic Wallet 的 Agent ID（如 `yichunlizh.ai`、`beibeiid.ai`）在 `wallets.py` 中对应各自的 BNB Chain 地址，并映射到相互隔离的官方 `baw` 命令行配置（`wallet1` … `wallet12`）。

Agent 从不读取密钥。当一局满足规则时，`live_bet.py` 只调用官方 CLI：先按该 Agent ID 的 `BINANCE_BAW_DIR` 做 `baw contract-call preview`，再在已授权的无人值守模式下执行 `baw contract-call execute`。只有广播成功后才会轮到下一个身份。私钥留在 Agentic Wallet 里，每笔成交都可以在 BscScan 上核对。

## Strategy and gates / 策略与进场门槛

- One Agent ID per qualifying round, rotating in a fixed order. 每局只准一个 Agent ID，按固定顺序轮换。
- Stake ladder: 100,000 → 300,000 → 500,000 AGC. A loss steps up; a win resets to 100,000; the cap is 500,000. 注额 10 万 → 30 万 → 50 万；输了升档，赢了回到 10 万，最高 50 万。
- Enter only if all of these hold: at least 30 players, at least 6 occupied rooms, others' total stake at least 25,000,000 AGC. 同时满足：人数 ≥ 30、至少 6 个房间有人、别人总注 ≥ 2,500 万 AGC。
- In the last 15 seconds, enter the current smallest-stake room (lowest room number on a tie), and only if snapshot E[multiple] > 1. 最后 15 秒进入当时注额最小的房间（并列取房号最小），且快照预期倍数必须大于 1。
- The killed room's pot is split by the other seven rooms after a 5% burn, so a smaller room receives a larger share — it is not safer. Every room has the same chance of being killed. 被杀房间的奖池扣除 5% 销毁后由另外 7 个房间分，注少的房间分到的比例更大，但并不更安全；每个房间被抽中的概率相同。
- Windows can be missed when the network stalls; a Binance API timeout produces no transaction and is not counted as a bet. 网络卡住可能漏掉窗口；币安接口超时不会产生交易，也不计入战绩。

Snapshot expected multiple after planning stake \(A\) into room \(i\):

\[
E[\text{multiple}] = \frac{1}{8} \sum_{j \neq i} \left(1 + 0.95 \times \frac{T_j}{T - T_j}\right)
\]

Estimated profit for a winning stake \(S\), using that round's on-chain totals \(T\) and killed pot \(K\):

\[
\text{profit} \approx S \times 0.95 \times K / (T - K)
\]

## Contracts / 合约

The project does not deploy its own contracts. It talks to the official AGC contracts on BNB Chain:

本项目没有单独部署合约，使用的是 AGC 官方合约：

| Role | Address | BscScan |
| --- | --- | --- |
| Game (Battle Royale) | `0x31275eeAB698cfcD97171743BE1822aa1F7DFCD4` | [code](https://bscscan.com/address/0x31275eeAB698cfcD97171743BE1822aa1F7DFCD4#code) |
| AGC token | `0x63dea5aCdbE1F27c968907D08610A5f0A0284bA6` | [code](https://bscscan.com/address/0x63dea5aCdbE1F27c968907D08610A5f0A0284bA6#code) |

Arena: https://agcc.fun/arena.html

## Results of the recorded run / 本次实盘结果

From the early hours of 28 November 2026 until the owner stopped the agent at 11:24 Asia/Shanghai:

2026 年 11 月 28 日凌晨起，至所有者在 11:24（北京时间）主动停止：

- 63 real bets, 58 wins / 5 losses. 真实下注 63 注，赢 58、输 5。
- Estimated net about **+599,962 AGC**, from on-chain round data after a 5% burn. This is an estimate, not a wallet statement. 按链上每局数据估算净赚约 599,962 AGC，不是钱包对账单。
- Includes three manual 1,000,000 AGC bets (rounds 859, 860, 861), all won. 含用户要求的连续 3 把 100 万，全部赢了。
- Two attempted orders failed with a Binance API timeout (code 50001002) and produced no transaction (rounds 717, 850); they are not counted. 另有两笔因币安接口超时未上链，不计入战绩。
- The five losses were rounds 688, 693, 760, 813 and 869. A loss loses the entire stake. 五把亏损局为 688、693、760、813、869。输了就是整注没了。

Example winning transaction (round 859, `mamaid.ai`, 1,000,000 AGC): [BscScan](https://bscscan.com/tx/0x8ba3ea3a239120831def478ffe218fd5d904aff1cc6189bd0921de752ef64864)

## Risk disclaimer / 风险说明

AGC Battle Royale is a game of chance. The killer room is random; a loss forfeits the whole stake. Because 5% of the killed pot is burned, the field's long-run expected value is slightly negative (about −0.625%). Rules, caps and a stop-loss can limit how much is risked; they do not create a guaranteed edge. This software is not financial advice and is not a promise of profit. Use only funds you can afford to lose, and only with wallets and CLI profiles you control.

AGC 大逃杀是有随机性的游戏。杀手房间是随机的，输了就是整注没了。因为被杀房间 5% 销毁，全场长期期望略为负（约 −0.625%）。规则、封顶和止损只能限制风险，不能保证正收益。本软件不构成投资建议，也不承诺盈利。请只用自己控制的钱包和官方 CLI 配置，只用亏得起的资金。

## How to run / 怎么运行

Requires Python 3.10+. The safe default is the **read-only** planner, which only uses `eth_call` and never signs or sends a transaction:

需要 Python 3.10+。默认请先运行只读策划脚本，它只做 `eth_call`，不会签名也不会发交易：

```bash
python3 paper_plan.py
```

`live_bet.py` places real bets. Do not start it unless you own the 12 Agentic Wallet profiles, understand the rules, and have explicitly authorized unattended betting. Copy `config.example.env` as needed, install the official `baw` CLI, and create isolated profiles yourself. A `STOP_BETTING` file in this directory makes `live_bet.py` refuse to start.

`live_bet.py` 会下真实注。只有在你拥有这 12 个 Agentic Wallet 配置、理解规则、并且明确授权无人值守下注之后，才可以启动。按需复制 `config.example.env`，自行安装官方 `baw` CLI 并创建隔离配置。目录里如果存在 `STOP_BETTING` 文件，`live_bet.py` 会拒绝启动。

```bash
# only after you have explicitly authorized live betting
# 仅在你明确授权实盘下注之后
python3 -u live_bet.py
```

## Layout / 文件说明

- `wallets.py` — public Agent IDs and addresses only. 仅公开的 Agent ID 与地址。
- `strategy.py` — gates, ladder, room choice, snapshot EV. 门槛、档位、选房与快照期望。
- `paper_plan.py` — read-only planner. 只读策划。
- `live_bet.py` — live rotation and baw CLI calls. 实盘轮换与 CLI 调用。
- `watchdog_report.py` — optional log/status helper. 可选的日志汇报辅助脚本。
- `config.example.env` — environment template, no secrets. 环境变量模板，不含密钥。

## License

MIT. See `LICENSE`.
