"""Taktikkerne og papirkontoen. Ingen netværk.

Alle regler ser kun på dagens lukkepris og dagene før. Arrays har formen (forløb, mønt, dag),
så den samme kode kan regne på de rigtige priser og på tusindvis af blandede forløb.
Mønt 0 er BTC, mønt 1 er ETH. Et mål på 0,5 betyder halvdelen af kontoen.
"""
import numpy as np


def snit(c, n):
    s = np.cumsum(c, -1)
    ud = np.full(c.shape, np.nan)
    ud[..., n - 1] = s[..., n - 1] / n
    ud[..., n:] = (s[..., n:] - s[..., :-n]) / n
    return ud


def uro(c, n):
    """Årligt udsving, målt på de seneste n dage."""
    r = np.zeros(c.shape)
    r[..., 1:] = np.diff(np.log(c), axis=-1)
    return np.sqrt(np.maximum(snit(r * r, n) - snit(r, n) ** 2, 1e-12) * 365)


def rsi2(c):
    d = np.zeros(c.shape)
    d[..., 1:] = np.diff(c, axis=-1)
    op, ned = np.maximum(d, 0), np.maximum(-d, 0)
    a, b = np.zeros(c.shape), np.zeros(c.shape)
    for t in range(1, c.shape[-1]):
        a[..., t] = (a[..., t - 1] + op[..., t]) / 2
        b[..., t] = (b[..., t - 1] + ned[..., t]) / 2
    return 100 * a / np.maximum(a + b, 1e-12)


def hold_indtil(ind, ud):
    """1 fra købssignal til salgssignal, ellers 0."""
    w = np.zeros(ind.shape)
    for t in range(1, ind.shape[-1]):
        w[..., t] = np.where(w[..., t - 1] > 0, ~ud[..., t], ind[..., t])
    return w


def trin(maal, spring=0.10):
    """Følg målet, men handl først, når det er rykket mindst 10 point (eller skal helt ud)."""
    w = np.zeros(maal.shape)
    for t in range(1, maal.shape[-1]):
        m, f = maal[..., t], w[..., t - 1]
        w[..., t] = np.where((np.abs(m - f) >= spring) | ((m == 0) & (f > 0)), m, f)
    return w


def langsom_trend(c, dag, n=200):
    return 0.5 * (c > snit(c, n))


def udbrud(c, dag, top=55, bund=20):
    ind, ud = np.zeros(c.shape, bool), np.zeros(c.shape, bool)
    for t in range(top, c.shape[-1]):
        ind[..., t] = c[..., t] > c[..., t - top:t].max(-1)
        ud[..., t] = c[..., t] < c[..., t - bund:t].min(-1)
    return 0.5 * hold_indtil(ind, ud)


def staerkeste(c, dag, n=90):
    w = np.zeros(c.shape)
    for t in range(n, c.shape[-1]):
        if dag[t] % 7 != 3:                       # kun søndag aften
            w[..., t] = w[..., t - 1]
            continue
        r = c[..., t] / c[..., t - n] - 1
        b = r.argmax(-1)
        for m in (0, 1):
            w[:, m, t] = (b == m) & (r[:, m] > 0)
    return w


def mindre_i_uro(c, dag, n=30, maal=0.40):
    return 0.5 * trin(np.nan_to_num(np.minimum(1, maal / uro(c, n))))


def afstemning(c, dag, skala=1.0):
    return 0.5 * sum((c > snit(c, round(n * skala))) * 1.0 for n in (20, 50, 100, 200)) / 4


def dyk_i_optrend(c, dag, graense=10, n=200):
    return 0.5 * hold_indtil((rsi2(c) < graense) & (c > snit(c, n)), c > snit(c, 5))


def trend_med_bremse(c, dag, n=200, maal=0.40):
    return 0.5 * trin(np.nan_to_num(np.minimum(1, maal / uro(c, 30))) * (c > snit(c, n)))


def bare_holde(c, dag):
    return np.full(c.shape, 0.5)


# id: (regel, naboindstillinger). Standardindstillingen er valgt på forhånd og ikke tilpasset resultatet.
TAKTIKKER = {
    "trend": (langsom_trend, [dict(n=150), dict(n=175), dict(n=225), dict(n=250)]),
    "udbrud": (udbrud, [dict(top=40, bund=15), dict(top=40, bund=20), dict(top=70, bund=20), dict(top=70, bund=25)]),
    "staerk": (staerkeste, [dict(n=60), dict(n=75), dict(n=105), dict(n=120)]),
    "uro": (mindre_i_uro, [dict(n=20), dict(n=45), dict(maal=0.30), dict(maal=0.50)]),
    "stemme": (afstemning, [dict(skala=0.75), dict(skala=0.9), dict(skala=1.1), dict(skala=1.25)]),
    "dyk": (dyk_i_optrend, [dict(graense=5), dict(graense=15), dict(n=150), dict(n=250)]),
    "bremse": (trend_med_bremse, [dict(n=150), dict(n=250), dict(maal=0.30), dict(maal=0.50)]),
}


def konto(c, w, start, slut, omk, forsinket=0, usd=1000.0):
    """Papirkonto fra lukkeprisen på dag `start` til `slut` (begge med).

    Der handles kun, når målet ændrer sig, og hver ordre betaler `omk`. Returnerer saldo pr. dag,
    antal køb, betalte omkostninger og beholdningen til sidst.
    """
    F = c.shape[0]
    kont, moent = np.full(F, float(usd)), np.zeros((F, 2))
    koeb, gebyr, saldo = np.zeros(F, int), np.zeros(F), []
    for t in range(start, slut + 1):
        if t > start:
            moent *= c[..., t] / c[..., t - 1]
        s = t - forsinket
        ny = w[..., s]
        aendret = ny > 0 if t == start else ny != w[..., s - 1]
        if aendret.any():
            alt = kont + moent.sum(-1)
            for salg in (True, False):            # sælg først, så der er kontanter til købet
                for m in (0, 1):
                    d = np.where(aendret[:, m], ny[:, m] * alt - moent[:, m], 0.0)
                    d = np.minimum(d, 0) if salg else np.clip(d, 0, np.maximum(kont, 0) / (1 + omk))
                    moent[:, m] += d
                    kont -= d + np.abs(d) * omk
                    gebyr += np.abs(d) * omk
                    if not salg:
                        koeb += d > 1e-9
        saldo.append(kont + moent.sum(-1))
    return np.stack(saldo, -1), koeb, gebyr, moent
