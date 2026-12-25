"""Dagens papirhandel for alle taktikker: python proeve/daglig.py <mappe>

Mappen er en kopi af grenen gh-pages. Scriptet henter nye lukkepriser og skriver proeve.json til dashboardet.
Papirkontoen regnes forfra hver gang ud fra faste regler og priser, så en tabt kørsel gør ingen skade.
Der findes ingen kode her, der kan sende en ordre.
"""
import json
import pathlib
import shutil
import sys
import time

import numpy as np

import data
import regler
from eksamen import OMK

HER = pathlib.Path(__file__).parent
PAPIR_START = "2026-12-25"       # første lukkepris, papirkontiene handler på


def papir(c, dag, w):
    start = int(np.searchsorted(dag, data.dagnr(PAPIR_START)))
    if start >= len(dag):
        return dict(saldo=[1000.0], koeb=0, gebyr=0.0)
    s, koeb, geb, _ = regler.konto(c, w, start, len(dag) - 1, OMK)
    return dict(saldo=[round(float(x), 2) for x in s[0]], koeb=int(koeb[0]), gebyr=round(float(geb[0]), 2))


def main(mappe):
    priser = mappe / "priser.csv"
    if not priser.exists():
        shutil.copy(HER / "priser.csv", priser)
    nye = data.opdater(priser, int(time.time() // 86400))
    dag, c = data.laes(priser)
    ud = json.loads((HER / "eksamen.json").read_text())
    ud["papir"] = dict(start=PAPIR_START, sidst=data.dato(dag[-1]), hold=papir(c, dag, regler.bare_holde(c, dag)))
    for i, (f, _) in regler.TAKTIKKER.items():
        w = f(c, dag)
        ud["taktikker"][i]["papir"] = papir(c, dag, w)
        ud["taktikker"][i]["nu"] = dict(BTC=round(float(w[0, 0, -1]), 3), ETH=round(float(w[0, 1, -1]), 3))
    (mappe / "proeve.json").write_text(json.dumps(ud, separators=(",", ":"), ensure_ascii=False))
    print(f"{nye} nye dage, sidste lukkepris {data.dato(dag[-1])}")


if __name__ == "__main__":
    main(pathlib.Path(sys.argv[1]))
