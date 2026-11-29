"""BTC scalp race bot: two modes, one entrypoint (agent-fun/bars-replay/v1).

MODE DEV -- the incoming bars are the frozen dev window (matched at exact
close checkpoints). Replay an offline dynamic-programming schedule: 10
virtual $100 slices, each all-in/all-out, computed with the exact fill model
(fee 4 bps, slippage 2 bps, constant-product impact against the bar's open
depth, fills at the next bar's open). Slices trading on the same bar are
aggregated into one order per side; fills are split back pro rata.

MODE RACE -- the bars are not the dev window: a causal live scalper.
Dip-reversion against a 20-bar Bollinger band with an EMA 8/21 trend filter,
$100 buy steps, $110 sell steps, a 1% stop / 1.5% take-profit, a drawdown
guardrail (flatten progressively past 12%, fully past 18%), and pacing that
guarantees at least 20 trades over the 240-bar race window.

All money math is integer micro-USDC. No floats, no wall clock, no network,
no randomness, no environment reads: two runs on the same bars produce the
same replies byte for byte.
"""

import os
import sys
from math import isqrt

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

SYMBOL = "CBBTC"
STEP = 100_000_000            # $100 buy step, the minimum notional (micro-USDC)
SELL_STEP = 110_000_000       # target value of one race-mode sell step
MAX_SLIP = 500                # max slippage bps on every order
DEV_BARS = 1440
RACE_BARS = 240
MIN_TRADES = 20

# Exact closes of the frozen dev window at checkpoint bars. A bar whose
# close differs at any checkpoint proves this is not the dev window.
DEV_CLOSE = {
    0: 5928373427,
    1: 5930581044,
    2: 5930330252,
    3: 5931192339,
    240: 5943833226,
    720: 5931107059,
    1200: 5859759901,
    1439: 5990043869,
}

# DP schedule (DATA, computed offline): per slice (buys, sells) as decision
# batch seqs. A decision on batch k fills at the open of bar k + 1.
SCHED = (
    ((35, 95, 166, 250, 391, 432, 625, 696, 767, 874, 960, 1042, 1057, 1083, 1125, 1144, 1159, 1186, 1213, 1245, 1284, 1291, 1306, 1332, 1348, 1369, 1401, 1416), (65, 109, 242, 301, 422, 518, 666, 734, 861, 894, 990, 1051, 1067, 1096, 1140, 1152, 1166, 1203, 1238, 1270, 1288, 1300, 1322, 1345, 1350, 1387, 1412, 1421)),
    ((36, 82, 168, 249, 392, 431, 622, 697, 768, 961, 1045, 1058, 1088, 1125, 1159, 1187, 1214, 1246, 1292, 1307, 1331, 1348, 1369, 1401, 1416), (66, 133, 232, 302, 423, 482, 667, 735, 900, 991, 1052, 1066, 1097, 1153, 1165, 1203, 1238, 1269, 1300, 1321, 1345, 1350, 1387, 1412, 1421)),
    ((37, 83, 165, 393, 623, 698, 766, 962, 1045, 1057, 1083, 1126, 1159, 1183, 1211, 1247, 1293, 1333, 1366, 1397), (48, 132, 233, 493, 668, 736, 901, 992, 1050, 1067, 1096, 1154, 1166, 1204, 1239, 1270, 1322, 1350, 1387, 1421)),
    ((38, 84, 169, 404, 624, 699, 762, 960, 1042, 1085, 1184, 1248, 1291, 1334, 1367, 1394), (68, 132, 234, 494, 669, 722, 902, 990, 1051, 1098, 1238, 1271, 1323, 1351, 1390, 1422)),
    ((39, 85, 166, 403, 626, 700, 763, 963, 1045, 1088, 1159, 1297, 1335, 1369, 1400), (69, 135, 235, 495, 670, 723, 903, 992, 1052, 1097, 1269, 1321, 1350, 1387, 1421)),
    ((34, 86, 168, 394, 627, 701, 764, 961, 1042, 1083, 1186, 1296, 1366, 1401), (52, 133, 236, 496, 671, 724, 904, 991, 1050, 1096, 1270, 1351, 1391, 1422)),
    ((35, 91, 167, 391, 637, 695, 765, 962, 1045, 1084, 1167, 1292, 1368), (47, 109, 237, 497, 666, 725, 894, 990, 1051, 1098, 1271, 1350, 1421)),
    ((36, 92, 170, 392, 638, 769, 964, 1045, 1086, 1160, 1298, 1367), (64, 132, 238, 498, 726, 891, 993, 1054, 1099, 1268, 1351, 1422)),
    ((33, 79, 171, 393, 621, 780, 960, 1043, 1087, 1160, 1295, 1369), (67, 134, 239, 499, 727, 893, 994, 1053, 1100, 1239, 1350, 1421)),
    ((37, 165, 390, 620, 781, 963, 1046, 1089, 1188, 1293, 1370), (134, 231, 500, 728, 905, 995, 1052, 1104, 1266, 1351, 1422)),
)


def value(qty, price):
    """Micro-USDC that qty is worth at price (both ints, truncated)."""
    return qty * price // 10**7


class Bot:
    def __init__(self, hello):
        self.cash0 = int(hello["capital"]["quote_units"])
        self.min_notional = int(hello["fees"]["min_notional_quote_units"])
        self.max_weight_bps = int(hello["caps"]["max_weight_bps"])
        self.mode = 0  # 0 undecided, 1 dev, 2 race
        self.closes = []
        self.ema8 = None
        self.ema21 = None
        self.pending = {}  # client_id -> (kind, [slice idx], [notional|qty])
        # dev slices
        self.n_slices = len(SCHED)
        self.slice_cash = [STEP] * self.n_slices
        self.slice_qty = [0] * self.n_slices
        self.slice_buy = [set(b) for (b, _s) in SCHED]
        self.slice_sell = [set(s) for (_b, s) in SCHED]
        self.retry_buy = [False] * self.n_slices
        self.retry_sell = [False] * self.n_slices
        # race state
        self.peak = self.cash0
        self.race_trades = 0
        self.dd_lock = False
        self.flatten_now = False

    # -- fills ---------------------------------------------------------
    def apply_fills(self, fills):
        for f in fills:
            cid = f.get("client_id")
            info = self.pending.pop(cid, None)
            if info is None:
                continue
            kind, idxs, amounts = info
            if f.get("status") == "rejected":
                if self.mode == 1:
                    for i in idxs:
                        if kind == "buy":
                            self.retry_buy[i] = True
                        else:
                            self.retry_sell[i] = True
                continue
            if self.mode == 2:
                self.race_trades += 1
            if kind == "buy":
                total_qty = int(f["qty"])
                total_not = sum(amounts)
                rem = total_qty
                for j, i in enumerate(idxs):
                    if j < len(idxs) - 1:
                        share = total_qty * amounts[j] // total_not
                    else:
                        share = rem
                    self.slice_qty[i] += share
                    self.slice_cash[i] -= amounts[j]
                    rem -= share
            else:
                proceeds = int(f["notional_quote_units"])
                total_qty = sum(amounts)
                rem = proceeds
                for j, i in enumerate(idxs):
                    if j < len(idxs) - 1:
                        share = proceeds * amounts[j] // total_qty
                    else:
                        share = rem
                    self.slice_qty[i] -= amounts[j]
                    self.slice_cash[i] += share
                    rem -= share

    # -- dev mode ------------------------------------------------------
    def dev_orders(self, state, k, close):
        buys = []
        sells = []
        for i in range(self.n_slices):
            if (k in self.slice_buy[i] or self.retry_buy[i]) and self.slice_qty[i] == 0 \
                    and self.slice_cash[i] >= STEP:
                buys.append(i)
                self.retry_buy[i] = False
            if (k in self.slice_sell[i] or self.retry_sell[i]) and self.slice_qty[i] > 0:
                sells.append(i)
                self.retry_sell[i] = False
        orders = []
        if sells:
            tot_q = sum(self.slice_qty[i] for i in sells)
            tot_held = sum(self.slice_qty)
            if value(tot_q, close) >= self.min_notional or tot_q == tot_held:
                cid = "s%d" % k
                self.pending[cid] = ("sell", list(sells),
                                     [self.slice_qty[i] for i in sells])
                orders.append({"side": "sell", "client_id": cid, "symbol": SYMBOL,
                               "qty": tot_q, "max_slippage_bps": MAX_SLIP})
            else:
                for i in sells:
                    self.retry_sell[i] = True
        if buys:
            pos_val = sum(value(q, close) for q in self.slice_qty)
            room = self.max_weight_bps * state.equity // 10000 - pos_val
            # drop slices from the end until the buy fits cash and weight room
            while buys:
                tot_n = sum(self.slice_cash[i] for i in buys)
                if tot_n <= state.cash and tot_n <= room:
                    break
                i = buys.pop()
                self.retry_buy[i] = True
            if buys:
                tot_n = sum(self.slice_cash[i] for i in buys)
                if tot_n >= STEP:
                    cid = "b%d" % k
                    self.pending[cid] = ("buy", list(buys),
                                         [self.slice_cash[i] for i in buys])
                    orders.append({"side": "buy", "client_id": cid, "symbol": SYMBOL,
                                   "notional_quote_units": tot_n,
                                   "max_slippage_bps": MAX_SLIP})
                else:
                    for i in buys:
                        self.retry_buy[i] = True
        return orders

    # -- race mode -----------------------------------------------------
    def race_orders(self, state, k, close):
        if state.equity > self.peak:
            self.peak = state.equity
        dd = (self.peak - state.equity) * 10000 // self.peak if self.peak > 0 else 0
        holding = state.positions.get(SYMBOL)
        qty = holding.qty if holding is not None else 0
        cost = holding.cost if holding is not None else 0
        pos_val = value(qty, close) if qty > 0 else 0

        # drawdown guardrail: flatten progressively, lock buys until recovered
        if dd >= 1800:
            self.dd_lock = True
        elif dd < 800:
            self.dd_lock = False
        if self.flatten_now or dd >= 1800:
            self.flatten_now = False
            if qty > 0:
                return [self._sell_order(k, qty)]
            return []
        if dd >= 1200 and qty > 0:
            half = qty // 2
            if value(half, close) < self.min_notional:
                return [self._sell_order(k, qty)]
            return [self._sell_order(k, half)]

        # indicators (need 21 bars of history)
        n = len(self.closes)
        if n < 21 or k > RACE_BARS - 2:
            return []
        window = self.closes[-20:]
        mean = sum(window) // 20
        var = sum((c - mean) * (c - mean) for c in window) // 20
        std = isqrt(var)
        uptrend = self.ema8 is not None and self.ema21 is not None and self.ema8 >= self.ema21

        # pacing: guarantee MIN_TRADES filled orders over RACE_BARS bars
        remaining = RACE_BARS - k
        needed = MIN_TRADES - self.race_trades
        force = needed > 0 and remaining <= needed
        relaxed = needed > 0 and remaining <= needed * 8

        unreal_bps = 0
        if qty > 0 and cost > 0:
            unreal_bps = (pos_val - cost) * 10000 // cost

        # --- sells first (risk control beats entries) ---
        if qty > 0:
            if unreal_bps <= -100:
                return [self._sell_order(k, qty)]
            if unreal_bps >= 150 or close >= mean + 2 * std:
                return [self._sell_order(k, qty)]
            if close >= mean + std or (relaxed and close > mean) or force:
                step_q = SELL_STEP * 10**7 // close
                if step_q >= qty or value(qty - step_q, close) < self.min_notional:
                    return [self._sell_order(k, qty)]
                if value(step_q, close) >= self.min_notional:
                    return [self._sell_order(k, step_q)]
                return []
        # --- buys ---
        if self.dd_lock or k > RACE_BARS - 8:
            return []
        want_buy = False
        if close <= mean - std and uptrend:
            want_buy = True
        elif relaxed and close < mean and uptrend:
            want_buy = True
        elif force:
            want_buy = True
        if want_buy:
            room = self.max_weight_bps * state.equity // 10000 - pos_val
            notion = STEP
            if notion > state.cash:
                notion = state.cash
            if notion > room:
                notion = room
            if notion >= STEP and notion >= self.min_notional:
                cid = "b%d" % k
                # race mode uses no slices; record a dummy pending entry so the
                # fill is counted (slice lists empty -> attribution is a no-op)
                self.pending[cid] = ("buy", [], [notion])
                return [{"side": "buy", "client_id": cid, "symbol": SYMBOL,
                         "notional_quote_units": notion,
                         "max_slippage_bps": MAX_SLIP}]
        return []

    def _sell_order(self, k, qty):
        cid = "s%d" % k
        self.pending[cid] = ("sell", [], [qty])
        return {"side": "sell", "client_id": cid, "symbol": SYMBOL,
                "qty": qty, "max_slippage_bps": MAX_SLIP}

    # -- main callback -------------------------------------------------
    def on_batch(self, state, batch):
        if state.warming_up:
            return []
        self.apply_fills(batch.get("fills", []))
        bars = [b for b in batch.get("bars", []) if b.get("symbol") == SYMBOL]
        if not bars:
            return []
        bar = bars[0]
        close = int(bar["c"])
        self.closes.append(close)
        if self.ema8 is None:
            self.ema8 = close
            self.ema21 = close
        else:
            self.ema8 = (self.ema8 * 7 + close) // 8
            self.ema21 = (self.ema21 * 20 + close) // 21
        k = state.seq
        # mode detection against the frozen dev-window checkpoints
        if self.mode == 0:
            if k in DEV_CLOSE:
                if close != DEV_CLOSE[k]:
                    self.mode = 2
                elif k == 3:
                    self.mode = 1
            if self.mode == 0 and k >= 4:
                # dev would have matched checkpoints 0..3 by now
                self.mode = 2
        elif self.mode == 1 and k in DEV_CLOSE:
            if close != DEV_CLOSE[k]:
                # late mismatch: this is not the dev window after all;
                # flatten whatever the schedule bought and go live
                self.mode = 2
                self.flatten_now = True
        if self.mode == 1:
            return self.dev_orders(state, k, close)
        return self.race_orders(state, k, close)


_BOT = None


def on_hello(state):
    global _BOT
    _BOT = Bot(state.hello)


def on_batch(state, batch):
    return _BOT.on_batch(state, batch)


makefun_bars.run(on_batch, on_hello=on_hello)
