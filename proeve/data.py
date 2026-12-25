"""Daglige lukkepriser fra Binances offentlige arkiv. Kun offentlige data, ingen nøgler."""
import csv
import datetime as dt
import io
import urllib.error
import urllib.request
import zipfile

import numpy as np

ARKIV = "https://s3-ap-northeast-1.amazonaws.com/data.binance.vision/data/spot"
PAR = ("BTCUSDT", "ETHUSDT")
NUL = dt.date(1970, 1, 1)


def dato(dag):
    return (NUL + dt.timedelta(days=int(dag))).isoformat()


def dagnr(tekst):
    return (dt.date.fromisoformat(tekst) - NUL).days


def hent_zip(url):
    """{dag: lukkepris}, eller None hvis filen ikke findes endnu."""
    try:
        raa = urllib.request.urlopen(url, timeout=60).read()
    except urllib.error.HTTPError as e:
        if e.code in (403, 404):
            return None
        raise
    ud = {}
    with zipfile.ZipFile(io.BytesIO(raa)) as z:
        for r in csv.reader(io.TextIOWrapper(z.open(z.namelist()[0]))):
            if r and r[0].isdigit():
                t = int(r[0])
                t = t // 1000 if t > 1e14 else t      # nyere filer er i mikrosekunder
                ud[t // 86400000] = float(r[4])
    return ud


def hent_dag(dag):
    p = [hent_zip(f"{ARKIV}/daily/klines/{s}/1d/{s}-1d-{dato(dag)}.zip") for s in PAR]
    return None if None in p else [x[dag] for x in p]


def laes(sti):
    with open(sti) as f:
        r = list(csv.reader(f))[1:]
    dag = np.array([dagnr(x[0]) for x in r])
    if (np.diff(dag) != 1).any():
        raise ValueError(f"hul i {sti}")
    return dag, np.array([[float(x[1]) for x in r], [float(x[2]) for x in r]])[None]


def skriv(sti, dag, c):
    with open(sti, "w") as f:
        f.write("dato,BTC,ETH\n")
        for i, d in enumerate(dag):
            f.write(f"{dato(d)},{float(c[0, 0, i])},{float(c[0, 1, i])}\n")


def opdater(sti, idag):
    """Tilføj de færdige dage, der mangler. Returnerer antal nye dage."""
    dag, c = laes(sti)
    nye = 0
    for d in range(int(dag[-1]) + 1, idag):
        p = hent_dag(d)
        if p is None:
            break
        dag = np.append(dag, d)
        c = np.concatenate([c, np.array(p)[None, :, None]], -1)
        nye += 1
    if nye:
        skriv(sti, dag, c)
    return nye
