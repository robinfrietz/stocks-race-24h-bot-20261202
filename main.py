"""Stocks Race 24h bot: volatility-adjusted cross-sectional momentum, low turnover.

Strategy (agent-fun/bars-replay/v1, 1-minute bars, long only):
  - Score every asset by risk-adjusted momentum: trailing return divided by the
    mean absolute 1-minute move over the same window, summed over a short
    (120-bar) and a long (480-bar) horizon. Dividing by realised volatility
    keeps a vertical spike in one name from outranking steady trends.
  - Hold the top 2 assets at 45% of equity each (cap is 50%), built in
    10 tranches spaced 8 bars apart so entry timing and price impact are
    spread out. Reviews run every 480 bars; a held asset is rotated out only
    when it ranks last of the four, its own score has turned negative, its
    minimum hold has passed, and the replacement is actually enterable.
  - New entries are skipped while an asset is overextended (60-bar return
    above 300 bps, or price more than 75 bps above its 240-bar mean); it
    can enter at a later review once cooled, and the incumbent is kept
    meanwhile instead of selling into cash.
  - Each position carries a 300 bps trailing stop from its peak close since
    entry (minimum hold 120 bars). A stopped asset may re-enter only at a
    later review and only if it ranks in the top 2 again.
  - Between reviews, weights are drift-corrected back to target every
    30 bars when the gap is at least $1.50, which keeps turnover small and
    deliberate instead of chasing every minute bar.

Deterministic: integer arithmetic only, no clock, no randomness, no network.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

BPS = 10_000

# --- strategy parameters -----------------------------------------------------
HORIZONS = (120, 480)        # bars per momentum horizon
MIN_HISTORY = 120            # closes needed before the first review
REVIEW_EVERY = 480           # bars between ranking reviews
TOP_N = 2                    # assets held
TARGET_WEIGHT_BPS = 4500     # 45% of equity per asset (cap: 5000)
TRANCHES = 10                # buys per entry
TRANCHE_GAP = 8              # bars between tranches
MIN_HOLD = 120               # bars before a position may be exited
TRAIL_STOP_BPS = 300         # trailing stop from peak close since entry
SPIKE_BPS = 300              # 60-bar return above this blocks new entries
EXT_BPS = 75                 # price above its 240-bar mean by more blocks entry
EXT_LOOKBACK = 240           # bars in the extension mean
DRIFT_EVERY = 30             # bars between weight drift corrections
DRIFT_MIN = 1_250_000        # $1.25 in quote units (6 decimals)
MAX_SLIPPAGE_BPS = 1000      # wide enough to fill, tight enough to refuse gaps
LAST_REVIEW_OFFSET = 1300    # no new reviews this close to the window end
END_GUARD_OFFSET = 1438      # windows hold 1440 bars; leave the last 2 alone

# --- mutable strategy state --------------------------------------------------
hist = {}          # symbol -> list of closes (ints), oldest first
peak = {}          # symbol -> peak close since entry
entry_seq = {}     # symbol -> seq when the current position was first seen
pending = []       # [due_seq, symbol, tranches_left]
desired = []       # symbols the latest review wants to hold
blocked = set()    # stopped symbols waiting for a later review
last_review = -10**9


def score(symbol):
    """Volatility-adjusted momentum score (scaled int), higher is better."""
    closes = hist.get(symbol, [])
    if len(closes) < 31:
        return None
    now = closes[-1]
    total = 0
    for lb in HORIZONS:
        n = min(lb, len(closes) - 1)
        if n < 30:
            continue
        then = closes[-1 - n]
        if then <= 0:
            continue
        ret_bps = (now - then) * BPS // then
        move_sum = 0
        for i in range(len(closes) - n, len(closes)):
            prev = closes[i - 1]
            if prev > 0:
                move_sum += abs(closes[i] - prev) * BPS // prev
        mean_abs = move_sum // n
        total += ret_bps * 1000 // max(mean_abs, 1)
    return total


def ret_bps(symbol, lb):
    closes = hist.get(symbol, [])
    if len(closes) < 2:
        return 0
    n = min(lb, len(closes) - 1)
    then = closes[-1 - n]
    if then <= 0:
        return 0
    return (closes[-1] - then) * BPS // then


def extension_ok(symbol):
    """False when price sits more than EXT_BPS above its EXT_LOOKBACK mean."""
    closes = hist.get(symbol, [])
    if len(closes) < 60:
        return True
    window = closes[-EXT_LOOKBACK:]
    mean = sum(window) // len(window)
    if mean <= 0:
        return True
    return closes[-1] * BPS <= mean * (BPS + EXT_BPS)


def on_batch(state, batch):
    global last_review
    seq = state.seq
    warmup = state.warmup_bars

    # Record closes and maintain per-position peaks.
    for bar in batch["bars"]:
        hist.setdefault(bar["symbol"], []).append(int(bar["c"]))
    for symbol in sorted(state.positions):
        close = state.close(symbol)
        if close is None:
            continue
        if symbol not in entry_seq:
            entry_seq[symbol] = seq
            peak[symbol] = close
        elif close > peak.get(symbol, 0):
            peak[symbol] = close
    for symbol in list(entry_seq):
        if symbol not in state.positions:
            del entry_seq[symbol]
            peak.pop(symbol, None)

    if state.warming_up:
        return []
    if seq >= warmup + END_GUARD_OFFSET:
        return []

    min_notional = int(state.hello["fees"]["min_notional_quote_units"])
    orders = []
    spent = 0  # buys this reply; sells never fund buys of the same reply
    sold_now = set()

    def sell_all(symbol):
        held = state.positions.get(symbol)
        if held is None or held.qty <= 0:
            return False
        orders.append({
            "side": "sell",
            "symbol": symbol,
            "qty": held.qty,
            "max_slippage_bps": MAX_SLIPPAGE_BPS,
        })
        sold_now.add(symbol)
        return True

    def cancel_pending(symbol):
        pending[:] = [p for p in pending if p[1] != symbol]

    # 1) Trailing stops.
    for symbol in sorted(state.positions):
        close = state.close(symbol)
        if close is None or symbol not in entry_seq:
            continue
        if seq - entry_seq[symbol] < MIN_HOLD:
            continue
        if peak.get(symbol, 0) > 0 and close * BPS <= peak[symbol] * (BPS - TRAIL_STOP_BPS):
            if sell_all(symbol):
                blocked.add(symbol)
                cancel_pending(symbol)

    # 2) Ranking review.
    if (
        seq >= MIN_HISTORY
        and seq - last_review >= REVIEW_EVERY
        and seq <= warmup + LAST_REVIEW_OFFSET
    ):
        scored = []
        for symbol in sorted(state.symbols):
            s = score(symbol)
            if s is not None:
                scored.append((symbol, s))
        if scored:
            last_review = seq
            blocked.clear()
            scored.sort(key=lambda item: (-item[1], item[0]))
            score_of = dict(scored)
            rank_of = {symbol: i for i, (symbol, _) in enumerate(scored)}
            desired[:] = [symbol for symbol, _ in scored[:TOP_N]]
            # Hysteresis: rotate an incumbent out only when it ranks last
            # with a negative score and its replacement can be entered now.
            # Anything else keeps the incumbent instead of churning on
            # every ranking wobble.
            for symbol in sorted(state.positions):
                if symbol in desired:
                    continue
                newcomers = [d for d in desired if d not in state.positions]
                if not newcomers:
                    continue
                rotate = (
                    rank_of.get(symbol, 0) == len(scored) - 1
                    and score_of.get(symbol, 0) < 0
                    and extension_ok(newcomers[0])
                )
                if not rotate:
                    desired.remove(newcomers[-1])
                    desired.append(symbol)
            # Rotate out held assets that left the desired set for good.
            for symbol in sorted(state.positions):
                if symbol in desired or symbol in sold_now:
                    continue
                if seq - entry_seq.get(symbol, seq) < MIN_HOLD:
                    continue
                if sell_all(symbol):
                    cancel_pending(symbol)
            # Schedule tranche entries for desired assets not yet held.
            for symbol in desired:
                if symbol in state.positions or symbol in sold_now:
                    continue
                if any(p[1] == symbol for p in pending):
                    continue
                if ret_bps(symbol, 60) > SPIKE_BPS or not extension_ok(symbol):
                    continue
                pending.append([seq, symbol, TRANCHES])

    # 3) Execute due entry tranches.
    still_pending = []
    for due, symbol, left in pending:
        if due > seq or symbol in sold_now or symbol in blocked:
            if symbol not in sold_now and symbol not in blocked:
                still_pending.append([due, symbol, left])
            continue
        if symbol not in desired:
            continue
        close = state.close(symbol)
        if close is None:
            still_pending.append([seq + 1, symbol, left])
            continue
        target = TARGET_WEIGHT_BPS * state.equity // BPS
        held = state.positions.get(symbol)
        current = state.value(symbol, held.qty) if held else 0
        remaining = target - current
        if remaining < min_notional:
            continue  # at target already; drop the rest of the tranches
        amount = remaining // left
        room = state.weight_room(symbol)
        amount = min(amount, room, state.cash - spent)
        if amount < min_notional:
            # Cash is tied up (a sell from this reply lands next bar): retry.
            still_pending.append([seq + 1, symbol, left])
            continue
        orders.append({
            "side": "buy",
            "symbol": symbol,
            "notional_quote_units": amount,
            "max_slippage_bps": MAX_SLIPPAGE_BPS,
        })
        spent += amount
        if left > 1:
            still_pending.append([seq + TRANCHE_GAP, symbol, left - 1])
    pending[:] = still_pending

    # 4) Drift correction back to target weights.
    if seq >= MIN_HISTORY and seq % DRIFT_EVERY == 0:
        target = TARGET_WEIGHT_BPS * state.equity // BPS
        for symbol in sorted(desired):
            if symbol in sold_now or symbol in blocked:
                continue
            held = state.positions.get(symbol)
            if held is None or held.qty <= 0:
                continue
            if any(p[1] == symbol for p in pending):
                continue  # still building the position in tranches
            current = state.value(symbol, held.qty)
            diff = target - current
            if diff >= DRIFT_MIN:
                amount = min(diff, state.weight_room(symbol), state.cash - spent)
                if amount >= min_notional:
                    orders.append({
                        "side": "buy",
                        "symbol": symbol,
                        "notional_quote_units": amount,
                        "max_slippage_bps": MAX_SLIPPAGE_BPS,
                    })
                    spent += amount
            elif diff <= -DRIFT_MIN and current > 0:
                qty = held.qty * (-diff) // current
                if 0 < qty < held.qty and state.value(symbol, qty) >= min_notional:
                    orders.append({
                        "side": "sell",
                        "symbol": symbol,
                        "qty": qty,
                        "max_slippage_bps": MAX_SLIPPAGE_BPS,
                    })

    return orders[:16]


makefun_bars.run(on_batch)
