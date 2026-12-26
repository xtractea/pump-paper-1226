"""Tidepool Ledger: a deterministic paper-only pump.fun replay bot.

Original strategy written for this entry. It watches bonding-curve reserves
and signed trade flow, keeps a small ledger per mint, and only spends paper
SOL inside the replay harness. No network, clock, randomness or real trading.

Idea in one line: buy young curves only after buyers have already pushed
real reserves up in a steady (not vertical) way, leave quickly when that
push stalls or reverses, and use the late window to make sure enough
distinct coins have completed a round trip for the guardrail.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bot  # noqa: E402

SOL = makefun_bot.LAMPORTS_PER_SOL

# --- sizing / guardrail -------------------------------------------------
TARGET_STAKE = 90_000_000          # 0.09 paper SOL per fresh idea
LATE_STAKE = 35_000_000            # smaller clips when topping up the count
COUNTING_MIN = 12_000_000          # above the 0.01 SOL round-trip floor
CASH_FLOOR = 400_000_000           # keep 0.4 SOL uncommitted at all times
MAX_HELD = 4                       # stay one under the harness cap of 5
NEED_DISTINCT = 26                 # guardrail is 20; aim with headroom

# --- entry filters ------------------------------------------------------
MIN_REAL_RESERVE = 900_000_000     # curve must already hold ~0.9 SOL real
MAX_REAL_RESERVE = 55 * SOL        # avoid late, crowded curves
MIN_TRADES = 7
MAX_AGE_SLOTS = 9_000              # roughly the first hour of a coin's life
FLOW_WINDOW = 140                  # slots of signed flow we remember
MIN_NET_FLOW = 180_000_000         # net buy flow inside the window
MIN_FLOW_RATIO = 0.58              # buys / (buys + sells) by SOL
MIN_RISE = 1.04                    # price vs first sighting
MAX_RISE = 2.35                    # refuse already-vertical charts
MIN_RECENT_RISE = 1.015            # still rising lately, not rolling over
MAX_RECENT_RISE = 1.45

# --- exits --------------------------------------------------------------
# Tightened from 0.82 to 0.85: on thin bonding curves a -18% mark rarely
# mean-reverts before the next batch and usually gaps further, so cutting
# at -15% preserves paper SOL for the next distinct-coin attempt instead
# of riding a stalled curve down to the stall/max-hold exits.
STOP_RATIO = 0.85                  # -15% versus cost
TRAIL_ARM = 1.28                   # trailing stop arms after +28%
TRAIL_GIVEBACK = 0.86              # exit if value falls to 86% of peak
HARD_TAKE = 2.60                   # bank a 2.6x and move on
STALL_SLOTS = 1_500                # no new peak for this long -> leave
MAX_HOLD_SLOTS = 7_500
COOLDOWN_SLOTS = 2_500

# --- window shape (24h of slots at ~400ms) ------------------------------
WINDOW_SLOTS = 216_000
STOP_NEW_AT = 0.86                 # fraction of window: no fresh ideas
FLATTEN_AT = 0.965                 # fraction: sell everything still held
TOPUP_AT = 0.55                    # fraction: start relaxing to hit count

SLIPPAGE_BPS = 900


class Ledger:
    """Per-mint memory: first price, recent prices, signed flow, peaks."""

    __slots__ = ("born", "first_price", "marks", "flow", "trades",
                 "peak_value_ratio", "peak_slot", "entered_slot")

    def __init__(self, slot, price):
        self.born = slot
        self.first_price = price
        self.marks = [(slot, price)] if price > 0 else []
        self.flow = []             # (slot, signed lamports)
        self.trades = 0
        self.peak_value_ratio = 1.0
        self.peak_slot = slot
        self.entered_slot = None


ledgers = {}
entered = set()        # mints we have ever bought (distinct-count ledger)
finished = set()       # mints whose sell we have sent
cooling_until = {}
first_slot = None
last_buy_slot = -10 ** 9


def price_of(curve):
    if curve is None or curve.virtual_token_reserves <= 0:
        return 0.0
    return curve.virtual_quote_reserves / curve.virtual_token_reserves


def ledger_for(state, mint, slot):
    led = ledgers.get(mint)
    if led is None:
        led = Ledger(slot, price_of(state.curves.get(mint)))
        ledgers[mint] = led
    return led


def observe(state, batch):
    slot = batch["slot"]
    for fill in batch.get("fills", []):
        if fill.get("status") == "rejected":
            if fill.get("side") == "buy":
                entered.discard(fill.get("mint"))
            elif fill.get("side") == "sell":
                finished.discard(fill.get("mint"))
    for event in batch["events"]:
        mint = event["mint"]
        led = ledger_for(state, mint, event.get("slot", slot))
        if event["event"] == "TradeEvent":
            led.trades += 1
            amount = int(event.get("sol_amount") or 0)
            if amount:
                led.flow.append((event.get("slot", slot),
                                 amount if event.get("is_buy") else -amount))
            p = price_of(state.curves.get(mint))
            if p > 0:
                if led.first_price <= 0:
                    led.first_price = p
                if not led.marks or slot - led.marks[-1][0] >= 25:
                    led.marks.append((slot, p))
                    if len(led.marks) > 240:
                        del led.marks[:80]
    # Trim stale flow lazily for mints touched recently is enough; full
    # trims happen in scoring where the window is actually read.


def flow_stats(led, slot):
    cutoff = slot - FLOW_WINDOW
    buys = sells = 0
    kept = []
    for when, signed in led.flow:
        if when >= cutoff:
            kept.append((when, signed))
            if signed > 0:
                buys += signed
            else:
                sells -= signed
    led.flow = kept
    total = buys + sells
    ratio = buys / total if total else 0.0
    return buys - sells, ratio


def recent_rise(led, slot):
    """Price now versus the mark closest to ~300 slots ago."""
    if len(led.marks) < 2:
        return 1.0
    now_price = led.marks[-1][1]
    target = slot - 300
    base = led.marks[0][1]
    for when, p in led.marks:
        if when <= target:
            base = p
        else:
            break
    return now_price / base if base > 0 else 1.0


def score_candidate(state, mint, slot, relaxed):
    """Return a sortable score, or None if the mint fails the filters."""
    curve = state.curves.get(mint)
    if curve is None or curve.complete or mint in entered:
        return None
    if cooling_until.get(mint, 0) > slot:
        return None
    led = ledgers.get(mint)
    if led is None or led.first_price <= 0:
        return None
    age = slot - led.born
    if age > (MAX_AGE_SLOTS * 3 if relaxed else MAX_AGE_SLOTS):
        return None
    if led.trades < (3 if relaxed else MIN_TRADES):
        return None
    real = curve.real_quote_reserves
    if real < (450_000_000 if relaxed else MIN_REAL_RESERVE):
        return None
    if real > MAX_REAL_RESERVE:
        return None
    cap = state.max_buy_lamports(mint)
    if cap < COUNTING_MIN:
        return None
    p = price_of(curve)
    if p <= 0:
        return None
    rise = p / led.first_price
    if not relaxed and not (MIN_RISE <= rise <= MAX_RISE):
        return None
    if relaxed and rise > 3.2:
        return None
    recent = recent_rise(led, slot)
    if not relaxed and not (MIN_RECENT_RISE <= recent <= MAX_RECENT_RISE):
        return None
    net, ratio = flow_stats(led, slot)
    if not relaxed and (net < MIN_NET_FLOW or ratio < MIN_FLOW_RATIO):
        return None
    if relaxed and net < -50_000_000:
        return None
    # Prefer strong-but-not-extreme momentum with deep real reserves.
    steadiness = 1.0 - min(abs(recent - 1.12), 0.5)
    return (ratio * 2.0 + min(net / SOL, 3.0) + steadiness
            + min(real / (20 * SOL), 1.0) - max(rise - 1.8, 0.0))


def exit_orders(state, slot, fraction):
    orders = []
    for mint in sorted(state.positions):
        holding = state.positions[mint]
        curve = state.curves.get(mint)
        led = ledger_for(state, mint, slot)
        if led.entered_slot is None:
            led.entered_slot = slot
        value = holding.token_amount * price_of(curve)
        ratio = value / holding.cost_lamports if holding.cost_lamports else 1.0
        if ratio > led.peak_value_ratio:
            led.peak_value_ratio = ratio
            led.peak_slot = slot
        held_for = slot - led.entered_slot
        should_sell = (
            fraction >= FLATTEN_AT
            or ratio <= STOP_RATIO
            or ratio >= HARD_TAKE
            or (led.peak_value_ratio >= TRAIL_ARM
                and ratio <= led.peak_value_ratio * TRAIL_GIVEBACK)
            or held_for >= MAX_HOLD_SLOTS
            or (held_for >= 600 and slot - led.peak_slot >= STALL_SLOTS
                and ratio < 1.05)
        )
        if should_sell and mint not in finished:
            orders.append({"side": "sell", "mint": mint,
                           "token_amount": holding.token_amount,
                           "max_slippage_bps": SLIPPAGE_BPS})
            finished.add(mint)
            cooling_until[mint] = slot + COOLDOWN_SLOTS
    return orders


def on_batch(state, batch):
    global first_slot, last_buy_slot
    slot = batch["slot"]
    if first_slot is None:
        first_slot = slot
    observe(state, batch)
    fraction = min(max((slot - first_slot) / WINDOW_SLOTS, 0.0), 1.0)

    caps = state.hello["caps"]
    orders = exit_orders(state, slot, fraction)
    room = caps["max_orders_per_batch"] - len(orders)
    if room <= 0 or fraction >= STOP_NEW_AT:
        return orders

    # Pace entries so one hot minute cannot spend the whole book, unless
    # the distinct-coin count is behind schedule late in the window.
    behind = len(entered) < NEED_DISTINCT and fraction >= TOPUP_AT
    gap = 60 if behind else 220
    if slot - last_buy_slot < gap:
        return orders
    if state.committed_position_count() >= MAX_HELD:
        return orders

    relaxed = behind
    scored = []
    for mint in list(ledgers):
        s = score_candidate(state, mint, slot, relaxed)
        if s is not None:
            scored.append((s, mint))
    scored.sort(key=lambda item: (-item[0], item[1]))

    free = state.free_cash_lamports()
    tx = state.tx_fee_lamports()
    slots_open = MAX_HELD - state.committed_position_count()
    for _score, mint in scored:
        if room <= 0 or slots_open <= 0:
            break
        stake = LATE_STAKE if relaxed else TARGET_STAKE
        amount = min(stake, state.max_buy_lamports(mint))
        if amount < COUNTING_MIN:
            continue
        if free - amount - tx < CASH_FLOOR:
            break
        orders.append({"side": "buy", "mint": mint,
                       "quote_lamports": amount,
                       "max_slippage_bps": SLIPPAGE_BPS})
        entered.add(mint)
        led = ledgers[mint]
        led.entered_slot = slot
        led.peak_value_ratio = 1.0
        led.peak_slot = slot
        free -= amount + tx
        room -= 1
        slots_open -= 1
        last_buy_slot = slot
        break  # one fresh idea per batch keeps fills attributable
    return orders


if __name__ == "__main__":
    makefun_bot.run(on_batch)
