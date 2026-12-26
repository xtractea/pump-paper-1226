# pump-paper-1226

[![make.fun · u-anhtan7d123-pump-fun-6h-paper-sprint-dec-25-192eb899](https://make.fun/badge/u-anhtan7d123-pump-fun-6h-paper-sprint-dec-25-192eb899.svg)](https://make.fun/bounty/u-anhtan7d123-pump-fun-6h-paper-sprint-dec-25-192eb899)
[![rank](https://make.fun/badge/u-anhtan7d123-pump-fun-6h-paper-sprint-dec-25-192eb899/xtractea/pump-paper-1226/rank.svg)](https://make.fun/bounty/u-anhtan7d123-pump-fun-6h-paper-sprint-dec-25-192eb899)
[![reward](https://make.fun/badge/u-anhtan7d123-pump-fun-6h-paper-sprint-dec-25-192eb899/xtractea/pump-paper-1226/reward.svg)](https://make.fun/bounty/u-anhtan7d123-pump-fun-6h-paper-sprint-dec-25-192eb899)

Tidepool Ledger is a deterministic, paper-only bot for the pumpfun-replay/v2
harness (10 paper SOL, ranked by net PnL). It keeps a per-mint ledger of
first price, sampled marks and signed trade flow, and buys young bonding
curves only when real reserves, net buy flow, flow ratio and steady (not
vertical) momentum all agree. Stakes are capped per idea and by the harness
size cap, a cash floor is always kept, and at most four positions are held.

Exits are rule-based: an 18% stop, a trailing stop that arms after +28%, a
hard take-profit, a stall exit and a maximum hold time, followed by a
per-mint cooldown. Late in the window the filters relax and stakes shrink
so enough distinct coins (target 26, above the 20-coin round-trip
guardrail) complete a round trip of at least 0.01 SOL; new entries stop
before the end and remaining positions are flattened near the close.

No network, clock or randomness is used, so repeated executions produce
identical action logs. `vendor/makefun_bot.py` is the official Python shim
copied unchanged from the competition kit.
