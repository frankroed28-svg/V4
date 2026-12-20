"""Matematikken og reglerne bag V4. Ingen netværk og ingen filer, så alt kan testes.

Idéen: når longs bliver tvangslukket i en kaskade, presses prisen ned. Når kaskaden er ovre,
og købere igen dominerer ordrebogen, køber vi spot og sælger, når prisen er kommet noget tilbage.
"""
import math
from collections import deque


# ---------- signal: likvidationer (genbrugt fra V3) ----------

class Hawkes:
    """lambda(t) = mu + sum(alpha * exp(-beta * (t - t_i))). mu læres af den sidste time."""

    MEMORY = 3600

    def __init__(self, alpha, beta, t0):
        self.alpha, self.beta, self.t0 = alpha, beta, t0
        self.excite = 0.0
        self.net = 0.0  # + = shorts lukkes (pris op), - = longs lukkes (pris ned)
        self.last = t0
        self.events = deque()

    def _decay(self, t):
        k = math.exp(-self.beta * max(0.0, t - self.last))
        self.excite *= k
        self.net *= k
        self.last = max(t, self.last)

    def add(self, t, push):
        self._decay(t)
        self.excite += self.alpha
        self.net += self.alpha * push
        self.events.append(t)

    def mu(self, t):
        while self.events and self.events[0] < t - self.MEMORY:
            self.events.popleft()
        span = min(self.MEMORY, max(600.0, t - self.t0))
        return max(0.002, len(self.events) / span * (1 - self.alpha / self.beta))

    def read(self, t):
        self._decay(t)
        mu = self.mu(t)
        return mu + self.excite, mu


def cascade_threshold(mu, cfg):
    return max(mu * cfg["cascade_multiple"], mu + cfg["cascade_min_rise"])


def ofi(bid_qty, ask_qty):
    total = bid_qty + ask_qty
    return (bid_qty - ask_qty) / total if total > 0 else 0.0


# ---------- signal: kaskade -> rebound ----------

class Watch:
    """Følger én mønt gennem en kaskade af long-likvidationer.

    Tilstande: "rolig" -> "kaskade" (longs tvangslukkes) -> "klar" (kaskaden er ovre og prisen faldt nok)
    -> tilbage til "rolig", når der købes, eller når vinduet udløber.
    """

    def __init__(self):
        self.state = "rolig"
        self.high = None      # højeste pris de sidste minutter før kaskaden
        self.low = None       # laveste pris under kaskaden
        self.started = 0.0
        self.ready_until = 0.0
        self.recent = deque()  # (t, pris) de sidste lookback sekunder

    def price(self, t, p, lookback):
        self.recent.append((t, p))
        while self.recent and self.recent[0][0] < t - lookback:
            self.recent.popleft()
        if self.state in ("kaskade", "klar") and (self.low is None or p < self.low):
            self.low = p

    def step(self, t, hot, net, cfg):
        """Opdaterer tilstanden. Returnerer en tekst, når noget nyt sker (til log), ellers None."""
        if self.state == "rolig":
            if hot and net < 0 and self.recent:
                self.state, self.started = "kaskade", t
                self.high = max(p for _, p in self.recent)
                self.low = self.recent[-1][1]
                return "kaskade"
        elif self.state == "kaskade":
            if t - self.started > cfg["cascade_max_sec"]:
                self.state = "rolig"
                return "for lang kaskade"
            if not hot:
                if self.drop() >= cfg["min_drop"]:
                    self.state, self.ready_until = "klar", t + cfg["ready_sec"]
                    return "klar"
                self.state = "rolig"
                return "for lille fald"
        elif self.state == "klar":
            if hot and net < 0:
                self.state = "kaskade"  # ny bølge, vent igen
                return "ny bølge"
            if t > self.ready_until:
                self.state = "rolig"
                return "vindue udløbet"
        return None

    def drop(self):
        return (self.high - self.low) / self.high if self.high and self.low else 0.0

    def reset(self):
        self.state = "rolig"


def plan_trade(entry, high, low, cost_rt, cfg):
    """Stop og mål for en handel. Returnerer (stop, mål, grund). grund er None, hvis handlen er i orden."""
    stop = low * (1 - cfg["stop_buffer"])
    stop_pct = (entry - stop) / entry
    stop_pct = min(max(stop_pct, cfg["min_stop_pct"]), cfg["max_stop_pct"])
    stop = entry * (1 - stop_pct)
    target = entry + cfg["retrace"] * (high - low)
    gain = (target - entry) / entry
    why = None
    if gain < cfg["min_target_cost_mult"] * cost_rt:
        why = "for lille mål efter gebyr"
    elif gain < cfg["min_reward_risk"] * stop_pct:
        why = "for lidt gevinst i forhold til risiko"
    return stop, target, why


# ---------- ordrebog og papirhandel ----------

def walk_buy(asks, usd, fee):
    """Køb nedefra i bogen for højst usd inkl. gebyr. Returnerer (antal, snitpris, gebyr)."""
    qty = paid = 0.0
    for price, size in sorted(asks):
        room = (usd - paid * (1 + fee)) / (price * (1 + fee))
        n = min(size, room)
        if n <= 1e-12:
            break
        qty += n
        paid += n * price
    return (qty, paid / qty, paid * fee) if qty > 0 else (0.0, 0.0, 0.0)


def walk_sell(bids, qty, fee):
    """Sælg qty ovenfra i bogen. Det, bogen ikke kan tage, sælges til dårligste pris minus 0,5 %.

    Returnerer (snitpris, gebyr)."""
    left, got = qty, 0.0
    last = None
    for price, size in sorted(bids, reverse=True):
        n = min(size, left)
        got += n * price
        left -= n
        last = price
        if left <= 1e-12:
            break
    if left > 1e-12:
        got += left * (last or 0) * 0.995
    return got / qty, got * fee


def size_usd(equity, cash, stop_pct, cfg):
    """Fast risiko: tab ved stop er højst risk_per_trade af saldoen (plus gebyr)."""
    usd = equity * cfg["risk_per_trade"] / stop_pct
    return max(0.0, min(usd, equity * cfg["max_position"], cash))


def exit_reason(pos, bid, t, cfg):
    """Opdaterer toppen og returnerer grunden til at sælge, eller None."""
    pos["peak"] = max(pos["peak"], bid)
    if bid <= pos["stop"]:
        return "stop"
    if bid >= pos["target"]:
        return "mål"
    if pos["peak"] >= pos["entry"] * (1 + cfg["trail_start"]) and bid <= pos["peak"] * (1 - cfg["trail_pct"]):
        return "trailing stop"
    if t - pos["t"] > cfg["max_hold_sec"]:
        return "tid"
    return None


# ---------- risiko for hele kontoen ----------

def guard(s, equity, day, cfg):
    """Returnerer en grund til ikke at åbne nye handler, ellers None. Opdaterer top og dagsstart."""
    s["peak"] = max(s.get("peak", equity), equity)
    if s.get("day") != day:
        s["day"], s["day_start"] = day, equity
    if s.get("halted"):
        return "stoppet: " + s["halted"]
    if equity <= s["peak"] * (1 - cfg["max_drawdown"]):
        s["halted"] = f"{cfg['max_drawdown']:.0%} fra toppen"
        return "stoppet: " + s["halted"]
    if equity <= s["day_start"] * (1 - cfg["daily_loss"]):
        return "dagens tabsgrænse"
    cal = calibration(s, cfg)
    if cal and cal["gap"] > cfg["calibration_gap"]:
        s["halted"] = (f"kalibrering: vandt {cal['actual']:.0%} af de seneste {cal['n']}, "
                       f"signalerne ventede {cal['expected']:.0%}")
        return "stoppet: " + s["halted"]
    return None


def calibration(s, cfg):
    """Sammenligner vinderprocenten for de seneste handler med signalernes egen ramme-procent.

    Signalernes ramme-procent er, hvor ofte et signal (handlet eller ej) nåede målet før stoppet."""
    n = cfg["calibration_trades"]
    trades = s["closed"][-n:]
    sig = [x for x in s["signals"] if x.get("outcome") in ("mål", "stop")]
    if len(trades) < n or len(sig) < 30:
        return None
    expected = sum(x["outcome"] == "mål" for x in sig) / len(sig)
    actual = sum(x["pnl"] > 0 for x in trades) / len(trades)
    return {"n": n, "expected": expected, "actual": actual, "gap": expected - actual}


def follow_signal(sig, price, t, horizons):
    """Udfylder et signals fremtidige afkast og om det ville have ramt mål eller stop først."""
    for name, sec in horizons.items():
        if name not in sig and t >= sig["t"] + sec:
            sig[name] = price / sig["price"] - 1
    if "outcome" not in sig:
        if price <= sig["stop"]:
            sig["outcome"] = "stop"
        elif price >= sig["target"]:
            sig["outcome"] = "mål"
        elif t >= sig["t"] + max(horizons.values()):
            sig["outcome"] = "tid"
    return all(k in sig for k in horizons) and "outcome" in sig
