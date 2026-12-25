"""Tjek af prøven: python proeve/tjek.py. Hedder ikke test_*, så V4-bottens egne tests ikke tager den med."""
import pathlib

import numpy as np

import data
import regler

HER = pathlib.Path(__file__).parent
dag, c = data.laes(HER / "priser.csv")


def tjek_ingen_fremtid():
    """Målet på en dag må ikke ændre sig, når de senere dage fjernes."""
    for navn, (f, _) in regler.TAKTIKKER.items():
        hel = f(c, dag)
        for n in (400, 1111, 2500, c.shape[-1] - 1):
            assert np.allclose(f(c[..., :n], dag[:n]), hel[..., :n]), navn


def tjek_konto_i_haanden():
    p = np.array([[[100., 110., 121., 60.], [10., 10., 10., 10.]]])
    w = np.array([[[0.5, 0.5, 0., 0.], [0., 0., 0., 0.]]])
    s, koeb, gebyr, _ = regler.konto(p, w, 0, 3, 0.01)
    # køb 500: gebyr 5. 500 bliver til 605. salg: gebyr 6,05. Kursfaldet bagefter rammer ikke.
    assert np.allclose(s[0], [995, 1045, 1093.95, 1093.95]) and koeb[0] == 1 and np.isclose(gebyr[0], 11.05)
    s, *_ = regler.konto(p, w, 1, 3, 0.0, forsinket=1)     # en dag for sent: køb til 110, salg til 60
    assert np.isclose(s[0, -1], 500 + 500 * 60 / 110)


def tjek_udbrud_uafhaengigt():
    """Samme regel skrevet igen på den langsomme måde, én mønt ad gangen."""
    w = regler.udbrud(c, dag)
    for m in (0, 1):
        p, inde = c[0, m].tolist(), False
        for t in range(55, len(p)):
            if inde and p[t] < min(p[t - 20:t]):
                inde = False
            elif not inde and p[t] > max(p[t - 55:t]):
                inde = True
            assert (w[0, m, t] > 0) == inde, (m, t)


def tjek_ingen_gaeld():
    for navn, (f, _) in regler.TAKTIKKER.items():
        w = f(c, dag)
        assert w.min() >= 0 and w.sum(1).max() <= 1 + 1e-9, navn


if __name__ == "__main__":
    for n, f in list(globals().items()):
        if n.startswith("tjek_"):
            f()
            print("ok", n)
