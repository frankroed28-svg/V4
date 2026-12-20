"""V4 Kaskade-rebound. KUN PAPIRPENGE.

Læser offentlige data: likvidationer fra OKX, Bybit, Binance og Gate, og ordrebogen fra Kraken
(en børs med MiCA-licens). Der er ingen nøgler og ingen kode, der kan sende en ordre.
"""
import argparse
import asyncio
import gzip
import json
import random
import subprocess
import time
from collections import Counter
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import model as m

ROOT = Path(__file__).parent
DATA = ROOT / "data"
CFG = json.loads((ROOT / "config.json").read_text())
DK = ZoneInfo("Europe/Copenhagen")


def now_dk(t=None):
    return datetime.fromtimestamp(time.time() if t is None else t, DK)


# ---------- ordrebog ----------

class Book:
    """Krakens ordrebog (websocket v2) for ét par, de bedste `depth` niveauer."""

    def __init__(self, depth):
        self.depth = depth
        self.bids, self.asks = {}, {}
        self.t = 0.0

    def apply(self, row, snapshot, t):
        if snapshot:
            self.bids, self.asks = {}, {}
        for side, book in (("bids", self.bids), ("asks", self.asks)):
            for lv in row.get(side, []):
                p, q = float(lv["price"]), float(lv["qty"])
                if q == 0:
                    book.pop(p, None)
                else:
                    book[p] = q
        for book, rev in ((self.bids, True), (self.asks, False)):
            for p in sorted(book, reverse=rev)[self.depth:]:
                del book[p]
        self.t = t

    def ok(self, t, max_age=10):
        return self.bids and self.asks and t - self.t < max_age and self.bid < self.ask

    @property
    def bid(self):
        return max(self.bids)

    @property
    def ask(self):
        return min(self.asks)

    @property
    def mid(self):
        return (self.bid + self.ask) / 2

    def levels(self, side):
        return list((self.bids if side == "bids" else self.asks).items())

    def ofi(self):
        return m.ofi(sum(self.bids.values()), sum(self.asks.values()))


# ---------- konto ----------

class Account:
    def __init__(self, path=DATA / "state.json"):
        self.path = path
        if path.exists():
            self.s = json.loads(path.read_text())
        else:
            self.s = {"cash": float(CFG["start_usd"]), "open": {}, "closed": [], "signals": [],
                      "since": time.time(), "cascades": 0, "skips": {}, "liqs": {}, "halted": None}

    def save(self):
        self.path.parent.mkdir(exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.s, indent=1, ensure_ascii=False))
        tmp.replace(self.path)

    def equity(self, marks):
        """Kontanter plus åbne handler til nuværende købspris (bid). Uden pris: kostpris."""
        return self.s["cash"] + sum(p["qty"] * marks.get(c, p["entry"]) for c, p in self.s["open"].items())

    def skip(self, why):
        self.s["skips"][why] = self.s["skips"].get(why, 0) + 1

    def buy(self, coin, pos):
        self.s["cash"] -= pos["qty"] * pos["entry"] + pos["fee_in"]
        self.s["open"][coin] = pos
        self.save()

    def sell(self, coin, price, fee, reason, t):
        pos = self.s["open"].pop(coin)
        got = pos["qty"] * price - fee
        self.s["cash"] += got
        pnl = got - (pos["qty"] * pos["entry"] + pos["fee_in"])
        self.s["closed"].append({**pos, "exit": price, "fee_out": fee, "why": reason, "t_out": t, "pnl": pnl})
        self.save()
        return pnl


# ---------- rå data til genafspilning ----------

class RawLog:
    """Gemmer likvidationer og priser pr. sekund i data/raw/ÅÅÅÅ-MM-DD/TT.jsonl.gz."""

    def __init__(self, root=DATA / "raw"):
        self.root, self.buf = root, []

    def add(self, **row):
        self.buf.append(row)

    def flush(self):
        if not self.buf:
            return
        rows, self.buf = self.buf, []
        by_file = {}
        for r in rows:
            d = datetime.fromtimestamp(r["t"], DK)
            by_file.setdefault(self.root / d.strftime("%Y-%m-%d") / d.strftime("%H.jsonl.gz"), []).append(r)
        for path, part in by_file.items():
            path.parent.mkdir(parents=True, exist_ok=True)
            with gzip.open(path, "at") as f:
                f.write("".join(json.dumps(r, separators=(",", ":")) + "\n" for r in part))


# ---------- botten ----------

class Coin:
    def __init__(self, t):
        self.book = Book(CFG["book_depth"])
        self.hawkes = m.Hawkes(CFG["hawkes_alpha"], CFG["hawkes_beta"], t)
        self.watch = m.Watch()
        self.ofi = 0.0
        self.ofi_t = 0.0
        self.busy = False

    def smooth_ofi(self, t):
        w = min(1.0, (t - self.ofi_t) / CFG["ofi_smooth_sec"]) if self.ofi_t else 1.0
        self.ofi += w * (self.book.ofi() - self.ofi)
        self.ofi_t = t


class Bot:
    def __init__(self):
        t = time.time()
        self.acc = Account()
        self.c = {x: Coin(t) for x in CFG["assets"]}
        self.pair = {v: k for k, v in CFG["assets"].items()}
        self.feeds = {}
        self.seen = set()
        self.raw = RawLog()

    def log(self, *args):
        print(now_dk().strftime("%H:%M:%S"), *args, flush=True)

    # ---------- datakilder ----------
    def liq(self, source, coin, push):
        if coin in self.c:
            t = time.time()
            self.c[coin].hawkes.add(t, push)
            self.acc.s["liqs"][source] = self.acc.s["liqs"].get(source, 0) + 1
            self.raw.add(k="liq", t=round(t, 3), src=source, c=coin, push=push)

    def on_okx(self, d):
        for row in d.get("data", []):
            inst = row.get("instId", "")
            if not inst.endswith("-USDT-SWAP"):
                continue
            for x in row.get("details", []):
                key = (inst, x["ts"], x["bkPx"], x["sz"], x["side"])
                if key not in self.seen:
                    if len(self.seen) > 20000:
                        self.seen.clear()
                    self.seen.add(key)
                    self.liq("OKX", inst.split("-")[0], 1 if x["side"] == "buy" else -1)

    def on_bybit(self, d):
        if str(d.get("topic", "")).startswith("allLiquidation"):
            for x in d["data"]:  # S=Buy betyder, at en long blev likvideret
                self.liq("Bybit", x["s"].removesuffix("USDT"), -1 if x["S"] == "Buy" else 1)

    def on_binance(self, d):
        if d.get("e") == "forceOrder" and d["o"]["s"].endswith("USDT"):
            self.liq("Binance", d["o"]["s"].removesuffix("USDT"), 1 if d["o"]["S"] == "BUY" else -1)

    def on_gate(self, d):
        if d.get("event") == "update":
            for x in d["result"]:  # Gate oplyser ikke en sikker retning, så den tæller kun i tempoet
                self.liq("Gate", x["contract"].split("_")[0], 0)

    def on_kraken(self, d):
        if d.get("channel") != "book" or d.get("type") not in ("snapshot", "update"):
            return
        t = time.time()
        for row in d.get("data", []):
            coin = self.pair.get(row.get("symbol"))
            if coin:
                self.c[coin].book.apply(row, d["type"] == "snapshot", t)

    async def feed(self, name, url, sub, handler, ping=None):
        import websockets
        n = 0
        while True:
            try:
                async with websockets.connect(url, open_timeout=10, max_size=None) as ws:
                    if sub:
                        await ws.send(json.dumps(sub() if callable(sub) else sub))
                    self.feeds[name] = "forbundet"
                    idle = 0
                    while True:
                        try:
                            raw = await asyncio.wait_for(ws.recv(), 15)
                            idle = 0
                        except asyncio.TimeoutError:
                            idle += 1
                            if name == "Kraken" and idle > 2:
                                raise ConnectionError("ingen data")
                            if ping:
                                await ws.send(ping)
                            continue
                        if raw == "pong":
                            continue
                        d = json.loads(raw)
                        if d.get("event") == "error" or d.get("success") is False or d.get("error"):
                            raise ConnectionError(raw[:150])
                        handler(d)
            except Exception as e:  # en kilde må gerne dø uden at botten stopper
                self.feeds[name] = f"nede ({type(e).__name__})"
                self.log(name, "afbrudt:", repr(e)[:200])
                if name == "Kraken":
                    for c in self.c.values():
                        c.book.t = 0  # gammel bog må ikke bruges
            n += 1
            await asyncio.sleep(min(60, 3 * n))

    def feed_tasks(self):
        coins = list(CFG["assets"])
        return [
            self.feed("Kraken", "wss://ws.kraken.com/v2",
                      {"method": "subscribe", "params": {"channel": "book", "symbol": list(CFG["assets"].values()),
                                                         "depth": CFG["book_depth"]}},
                      self.on_kraken, '{"method":"ping"}'),
            self.feed("OKX", "wss://ws.okx.com:8443/ws/v5/public",
                      {"op": "subscribe", "args": [{"channel": "liquidation-orders", "instType": "SWAP"}]},
                      self.on_okx, "ping"),
            self.feed("Bybit", "wss://stream.bybit.com/v5/public/linear",
                      {"op": "subscribe", "args": [f"allLiquidation.{c}USDT" for c in coins]},
                      self.on_bybit, '{"op":"ping"}'),
            self.feed("Binance", "wss://fstream.binance.com/market/ws/!forceOrder@arr", None, self.on_binance),
            self.feed("Gate", "wss://fx-ws.gateio.ws/v4/ws/usdt",
                      lambda: {"time": int(time.time()), "channel": "futures.public_liquidates",
                               "event": "subscribe", "payload": [f"{c}_USDT" for c in coins]},
                      self.on_gate),
        ]

    # ---------- handel ----------
    def marks(self):
        t = time.time()
        return {k: c.book.bid for k, c in self.c.items() if c.book.ok(t)}

    def no_entry(self, t):
        """Grund til ikke at åbne en handel lige nu, eller None."""
        if (ROOT / "STOP").exists():
            return "STOP-fil"
        lo, hi = CFG["pause_hours"]
        if lo <= now_dk(t).hour < hi:
            return "aftenpause"
        return m.guard(self.acc.s, self.acc.equity(self.marks()), now_dk(t).strftime("%Y-%m-%d"), CFG)

    async def signal(self, coin):
        """Kaldes, når kaskaden er ovre, og prisen har vendt. Logger signalet og handler, hvis reglerne tillader."""
        c, t = self.c[coin], time.time()
        w, book = c.watch, c.book
        cost_rt = 2 * CFG["fee_taker"] + (book.ask - book.bid) / book.mid
        stop, target, why = m.plan_trade(book.ask, w.high, w.low, cost_rt, CFG)
        sig = {"t": t, "coin": coin, "price": book.mid, "high": w.high, "low": w.low, "drop": w.drop(),
               "ofi": round(c.ofi, 3), "stop": stop, "target": target, "cost_rt": cost_rt}
        why = why or (coin in self.acc.s["open"] and "har allerede en handel") or self.no_entry(t)
        self.acc.s["signals"].append(sig)
        self.log("SIGNAL", coin, f"fald {w.drop():.2%}, pris {book.mid:,.0f}, mål {target:,.0f}, stop {stop:,.0f}",
                 f"({why})" if why else "")
        w.reset()
        if why:
            sig["traded"] = why
            self.acc.skip(why)
            return
        await asyncio.sleep(random.uniform(CFG["latency_min_sec"], CFG["latency_max_sec"]))
        t = time.time()
        if not book.ok(t):
            sig["traded"] = "gammel pris"
            return self.acc.skip("gammel pris")
        stop_pct = (book.ask - stop) / book.ask
        usd = m.size_usd(self.acc.equity(self.marks()), self.acc.s["cash"], stop_pct, CFG)
        qty, price, fee = m.walk_buy(book.levels("asks"), usd, CFG["fee_taker"])
        if qty * price < 10:
            sig["traded"] = "for lille beløb"
            return self.acc.skip("for lille beløb")
        if price >= target or price <= stop:
            sig["traded"] = "prisen løb fra os"
            return self.acc.skip("prisen løb fra os")
        sig["traded"] = True
        self.acc.buy(coin, {"coin": coin, "t": t, "qty": qty, "entry": price, "fee_in": fee, "stop": stop,
                            "target": target, "peak": price, "drop": w.drop()})
        self.log("KØB", coin, f"{qty:.5f} à {price:,.2f} = ${qty * price:,.2f}, stop {stop:,.0f}, mål {target:,.0f}")

    async def close(self, coin, reason):
        c = self.c[coin]
        await asyncio.sleep(random.uniform(CFG["latency_min_sec"], CFG["latency_max_sec"]))
        if not c.book.ok(time.time()):
            return  # prøv igen næste sekund
        pos = self.acc.s["open"][coin]
        price, fee = m.walk_sell(c.book.levels("bids"), pos["qty"], CFG["fee_taker"])
        pnl = self.acc.sell(coin, price, fee, reason, time.time())
        self.log("SALG", coin, reason, f"à {price:,.2f}, resultat ${pnl:+.2f}")

    async def run_job(self, coin, coro):
        try:
            await coro
        except Exception as e:
            self.log("fejl", coin, repr(e)[:200])
        finally:
            self.c[coin].busy = False

    async def ticker(self):
        jobs = set()
        while True:
            t = time.time()
            for coin, c in self.c.items():
                lam, mu = c.hawkes.read(t)
                hot = lam >= m.cascade_threshold(mu, CFG)
                if not c.book.ok(t):
                    continue
                c.smooth_ofi(t)
                mid = c.book.mid
                c.watch.price(t, mid, CFG["lookback_sec"])
                self.raw.add(k="p", t=round(t, 1), c=coin, bid=c.book.bid, ask=c.book.ask, ofi=round(c.ofi, 3),
                             lam=round(lam, 4), net=round(c.hawkes.net, 4))
                for sig in self.acc.s["signals"]:
                    if sig["coin"] == coin and not sig.get("done"):
                        sig["done"] = m.follow_signal(sig, mid, t, CFG["horizons"])
                event = c.watch.step(t, hot, c.hawkes.net, CFG)
                if event:
                    if event == "kaskade":
                        self.acc.s["cascades"] += 1
                    self.log(coin, event, f"lambda {lam:.3f}, fald {c.watch.drop():.2%}")
                if c.busy:
                    continue
                job = None
                if coin in self.acc.s["open"]:
                    why = m.exit_reason(self.acc.s["open"][coin], c.book.bid, t, CFG)
                    if why:
                        job = self.close(coin, why)
                elif (c.watch.state == "klar" and c.ofi >= CFG["ofi_min"]
                      and mid >= c.watch.low * (1 + CFG["bounce_min"])):
                    job = self.signal(coin)
                if job:
                    c.busy = True
                    task = asyncio.create_task(self.run_job(coin, job))
                    jobs.add(task)
                    task.add_done_callback(jobs.discard)
            await asyncio.sleep(1 - time.time() % 1)

    # ---------- rapport ----------
    def report(self, running=True):
        self.acc.s.update(updated=time.time(), running=running, feeds=dict(self.feeds),
                          equity=self.acc.equity(self.marks()))
        self.acc.save()
        self.raw.flush()
        (DATA / "STATUS.md").write_text(status(self.acc.s, running))

    async def reporter(self, every, commit):
        await asyncio.sleep(60)
        while True:
            self.report()
            if commit:
                await asyncio.to_thread(push, self.log)
            await asyncio.sleep(every)

    async def run(self, seconds, commit):
        tasks = [asyncio.create_task(x) for x in self.feed_tasks() + [self.ticker(), self.reporter(300, commit)]]
        done, _ = await asyncio.wait(tasks, timeout=seconds, return_when=asyncio.FIRST_COMPLETED)
        for x in tasks:
            x.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self.report(running=False)
        if commit:
            push(self.log)
        for x in done:
            x.result()  # en løkke må aldrig stoppe af sig selv, så vis fejlen


def status(s, running=True):
    closed, signals = s["closed"], s["signals"]
    pnl = sum(x["pnl"] for x in closed)
    wins = sum(x["pnl"] > 0 for x in closed)
    equity = s.get("equity", s["cash"])

    def when(t):
        return now_dk(t).strftime("%d/%m %H:%M")

    out = ["# V4 Kaskade-rebound (papirpenge)", "",
           f"Opdateret {when(time.time())}. {'Kører.' if running else 'Session slut.'} Startet {when(s['since'])}.", ""]
    if s.get("halted"):
        out += [f"**Botten er stoppet: {s['halted']}.** Den åbner ingen nye handler, før det nulstilles.", ""]
    out += ["| | |", "|---|---|",
            f"| **Saldo** | **${equity:,.2f}** |",
            f"| Resultat (lukkede handler) | ${pnl:+,.2f} |",
            f"| Lukkede handler | {len(closed)} ({wins} vundet) |",
            f"| Åbne handler | {len(s['open'])} |",
            f"| Betalt i gebyr | ${sum(x['fee_in'] + x.get('fee_out', 0) for x in closed + list(s['open'].values())):,.2f} |",
            f"| Kaskader set | {s['cascades']} |",
            f"| Signaler | {len(signals)} |", ""]
    if len(closed) < 100:
        out += ["Under 100 handler: resultatet kan sagtens være held eller uheld.", ""]

    # Fase 0: virker idéen overhovedet? Gælder alle signaler, også dem der ikke blev handlet.
    out += ["## Fase 0: hvad skete der efter signalerne?", "",
            "Alle signaler tæller her, også dem botten lod være med at handle. "
            "Spørgsmålet er, om prisen stiger mere end omkostningerne (ca. "
            f"{2 * CFG['fee_taker']:.1%} for køb og salg).", "",
            "| Efter | Signaler | Gennemsnit | Steg |", "|---|---|---|---|"]
    for name, label in (("r15m", "15 min"), ("r1t", "1 time"), ("r4t", "4 timer")):
        v = [x[name] for x in signals if name in x]
        if v:
            out.append(f"| {label} | {len(v)} | {sum(v) / len(v):+.2%} | {sum(r > 0 for r in v) / len(v):.0%} |")
        else:
            out.append(f"| {label} | 0 | | |")
    oc = Counter(x["outcome"] for x in signals if "outcome" in x)
    if oc:
        out += ["", "Ville have ramt: " + ", ".join(f"{k} {v}" for k, v in oc.most_common()) + ".", ""]
    if s["open"]:
        out += ["", "## Åbne handler", "", "| Købt | Mønt | Pris | Stop | Mål |", "|---|---|---|---|---|"]
        out += [f"| {when(p['t'])} | {c} | {p['entry']:,.2f} | {p['stop']:,.0f} | {p['target']:,.0f} |"
                for c, p in s["open"].items()]
    if closed:
        out += ["", "## Seneste handler", "", "| Solgt | Mønt | Købt | Solgt | Hvorfor | Resultat |",
                "|---|---|---|---|---|---|"]
        out += [f"| {when(x['t_out'])} | {x['coin']} | {x['entry']:,.2f} | {x['exit']:,.2f} | {x['why']} | "
                f"${x['pnl']:+.2f} |" for x in reversed(closed[-20:])]
    if signals:
        out += ["", "## Seneste signaler", "", "| Tid | Mønt | Fald | Pris | Handlet |", "|---|---|---|---|---|"]
        out += [f"| {when(x['t'])} | {x['coin']} | {x['drop']:.2%} | {x['price']:,.0f} | "
                f"{'ja' if x.get('traded') is True else x.get('traded', '')} |" for x in reversed(signals[-15:])]
    out += ["", "## Datakilder", "", "| Kilde | Status | Likvidationer |", "|---|---|---|"]
    out += [f"| {k} | {v} | {s['liqs'].get(k, '')} |" for k, v in sorted(s.get("feeds", {}).items())]
    if s["skips"]:
        out += ["", "## Hvorfor den lod være", "", "| Grund | Gange |", "|---|---|"]
        out += [f"| {k} | {v} |" for k, v in Counter(s["skips"]).most_common()]
    return "\n".join(out) + "\n"


def push(log):
    def git(*a):
        return subprocess.run(["git", *a], cwd=ROOT, capture_output=True, text=True, timeout=120)
    try:
        git("add", DATA.name)
        git("commit", "-m", "V4: papir-status " + now_dk().strftime("%d/%m %H:%M"))
        for _ in range(3):
            git("pull", "--rebase", "origin", "main")
            r = git("push", "origin", "HEAD:main")
            if r.returncode == 0:
                return
        log("push fejlede", r.stderr[-200:])
    except subprocess.TimeoutExpired:
        log("push tog for lang tid")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--seconds", type=int, default=3600)
    ap.add_argument("--commit", action="store_true")
    args = ap.parse_args()
    asyncio.run(Bot().run(args.seconds, args.commit))
