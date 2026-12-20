import json

import pytest

import bot
import model as m

CFG = bot.CFG


def test_hawkes_net_sign_and_decay():
    h = m.Hawkes(0.06, 0.10, 0)
    for i in range(20):
        h.add(1000 + i * 0.1, -1)
    lam, mu = h.read(1002)
    assert lam > m.cascade_threshold(mu, CFG)
    assert h.net < 0
    lam_later, mu = h.read(1200)
    assert lam_later < m.cascade_threshold(mu, CFG)


def walk_watch(prices_and_hot):
    w, events = m.Watch(), []
    for t, (p, hot) in enumerate(prices_and_hot):
        w.price(t, p, CFG["lookback_sec"])
        e = w.step(t, hot, -1.0, CFG)
        if e:
            events.append(e)
    return w, events


def test_watch_ready_after_big_drop():
    seq = [(100.0, False)] * 10 + [(99.0, True), (98.5, True), (98.8, False)]
    w, events = walk_watch(seq)
    assert events == ["kaskade", "klar"]
    assert w.state == "klar"
    assert w.high == 100.0 and w.low == 98.5
    assert w.drop() == pytest.approx(0.015)


def test_watch_ignores_small_drop():
    seq = [(100.0, False)] * 10 + [(99.9, True), (99.95, False)]
    w, events = walk_watch(seq)
    assert events == ["kaskade", "for lille fald"]
    assert w.state == "rolig"


def test_watch_needs_long_liquidations():
    w = m.Watch()
    w.price(0, 100, 900)
    assert w.step(0, True, +1.0, CFG) is None  # shorts lukkes: ikke vores signal
    assert w.state == "rolig"


def test_watch_window_expires():
    seq = [(100.0, False)] * 5 + [(98.0, True), (98.2, False)]
    w, _ = walk_watch(seq)
    assert w.state == "klar"
    assert w.step(len(seq) + CFG["ready_sec"] + 1, False, 0, CFG) == "vindue udløbet"


def test_plan_trade_rejects_small_target():
    stop, target, why = m.plan_trade(99.6, 100, 99.5, 0.008, CFG)
    assert why == "for lille mål efter gebyr"


def test_plan_trade_ok_on_big_drop():
    stop, target, why = m.plan_trade(95.5, 100, 95, 0.008, CFG)
    assert why is None
    assert target == pytest.approx(95.5 + 0.6 * 5)
    assert stop < 95.5
    assert (95.5 - stop) / 95.5 <= CFG["max_stop_pct"] + 1e-12


def test_walk_buy_respects_budget_and_fee():
    asks = [(101, 1.0), (100, 2.0)]
    qty, price, fee = m.walk_buy(asks, 100.0, 0.004)
    assert qty * price + fee == pytest.approx(100.0)
    assert price == pytest.approx(100.0)  # kun det billigste niveau blev brugt


def test_walk_buy_goes_deeper():
    qty, price, fee = m.walk_buy([(100, 0.5), (101, 1.0)], 150.0, 0.0)
    assert qty == pytest.approx(0.5 + 100 / 101)
    assert 100 < price < 101


def test_walk_sell_thin_book_penalty():
    price, fee = m.walk_sell([(100, 1.0)], 2.0, 0.004)
    assert price == pytest.approx((100 + 100 * 0.995) / 2)
    assert fee == pytest.approx(price * 2 * 0.004)


def test_size_usd_fixed_risk_and_caps():
    assert m.size_usd(1000, 1000, 0.02, CFG) == pytest.approx(500)  # 1 % / 2 % = 50 %, loft 50 %
    assert m.size_usd(1000, 1000, 0.04, CFG) == pytest.approx(250)
    assert m.size_usd(1000, 100, 0.04, CFG) == pytest.approx(100)  # kun de kontanter der er


def test_exit_reasons():
    pos = {"entry": 100, "stop": 98, "target": 104, "peak": 100, "t": 0}
    assert m.exit_reason(dict(pos), 97.9, 10, CFG) == "stop"
    assert m.exit_reason(dict(pos), 104, 10, CFG) == "mål"
    p = dict(pos)
    assert m.exit_reason(p, 101.5, 10, CFG) is None
    assert m.exit_reason(p, 100.8, 11, CFG) == "trailing stop"
    assert m.exit_reason(dict(pos), 100.1, CFG["max_hold_sec"] + 1, CFG) == "tid"


def test_guard_daily_and_drawdown():
    s = {"closed": [], "signals": []}
    assert m.guard(s, 1000, "d1", CFG) is None
    assert m.guard(s, 965, "d1", CFG) == "dagens tabsgrænse"
    assert m.guard(s, 965, "d2", CFG) is None  # ny dag
    assert m.guard(s, 899, "d2", CFG).startswith("stoppet")
    assert m.guard(s, 1000, "d3", CFG).startswith("stoppet")  # bliver stoppet, til det nulstilles


def test_guard_calibration():
    s = {"closed": [{"pnl": -1}] * 30 + [{"pnl": 1}] * 20,
         "signals": [{"outcome": "mål"}] * 60 + [{"outcome": "stop"}] * 40}
    assert m.guard(s, 1000, "d", CFG).startswith("stoppet: kalibrering")


def test_follow_signal():
    sig = {"t": 0, "price": 100, "stop": 98, "target": 103}
    h = {"r15m": 900, "r1t": 3600}
    assert not m.follow_signal(sig, 101, 900, h)
    assert sig["r15m"] == pytest.approx(0.01)
    assert not m.follow_signal(sig, 103.5, 1000, h)
    assert sig["outcome"] == "mål"
    assert m.follow_signal(sig, 102, 3600, h)
    assert sig["outcome"] == "mål"  # første ramte tæller


def test_book_apply_and_trim():
    b = bot.Book(2)
    b.apply({"bids": [{"price": 99, "qty": 1}, {"price": 98, "qty": 1}, {"price": 97, "qty": 1}],
             "asks": [{"price": 101, "qty": 2}]}, True, 5)
    assert sorted(b.bids) == [98, 99]
    b.apply({"bids": [{"price": 99, "qty": 0}], "asks": [{"price": 100.5, "qty": 1}]}, False, 6)
    assert b.bid == 98 and b.ask == 100.5
    assert b.ok(7) and not b.ok(20)
    assert b.ofi() == pytest.approx((1 - 3) / 4)


def test_account_buy_sell(tmp_path):
    acc = bot.Account(tmp_path / "state.json")
    acc.buy("BTC", {"qty": 0.01, "entry": 50000, "fee_in": 2.0, "t": 0})
    assert acc.s["cash"] == pytest.approx(1000 - 500 - 2)
    assert acc.equity({"BTC": 51000}) == pytest.approx(498 + 510)
    pnl = acc.sell("BTC", 51000, 2.04, "mål", 10)
    assert pnl == pytest.approx(510 - 2.04 - 502)
    assert json.loads((tmp_path / "state.json").read_text())["closed"][0]["why"] == "mål"


def test_status_renders_with_data():
    s = {"cash": 1000, "open": {}, "closed": [], "since": 0, "cascades": 1, "skips": {"aftenpause": 1},
         "liqs": {"OKX": 3}, "feeds": {"OKX": "forbundet"}, "halted": None,
         "signals": [{"t": 0, "coin": "BTC", "drop": 0.01, "price": 1, "r15m": 0.01, "outcome": "mål",
                      "traded": "aftenpause"}]}
    text = bot.status(s)
    assert "Fase 0" in text and "+1.00%" in text and "aftenpause" in text


def test_kraken_handler_routes_pairs():
    b = bot.Bot.__new__(bot.Bot)
    b.c = {"BTC": bot.Coin(0)}
    b.pair = {"BTC/USD": "BTC"}
    b.on_kraken({"channel": "book", "type": "snapshot",
                 "data": [{"symbol": "BTC/USD", "bids": [{"price": 1, "qty": 1}], "asks": [{"price": 2, "qty": 1}]}]})
    assert b.c["BTC"].book.mid == 1.5
