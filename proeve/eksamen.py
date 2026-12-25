"""Den strenge prøve. Køres én gang pr. sæt taktikker: python proeve/eksamen.py

Kravene stod her, før resultatet blev set. En taktik består kun, hvis den klarer dem alle.
Øveperioden er 1/5 2018 - 31/12 2023, eksamen er 1/1 2024 og frem.
"""
import json
import pathlib

import numpy as np

import data
import regler

HER = pathlib.Path(__file__).parent
OMK = 0.005              # pr. ordre: 0,40 % gebyr hos Kraken + 0,10 % til spread og dårligere pris
OEVE, EKSAMEN = "2018-05-01", "2024-01-01"
BLANDINGER = 4000
MIN_KOEB = 30


def main():
    dag, c = data.laes(HER / "priser.csv")
    a, b, z = (int(np.searchsorted(dag, data.dagnr(x))) for x in (OEVE, EKSAMEN, data.dato(dag[-1])))
    perioder = {"oeve": (a, b - 1), "eksamen": (b - 1, z), "alt": (a, z)}
    p_krav = 0.05 / len(regler.TAKTIKKER)         # jo flere idéer vi prøver, jo højere bliver kravet

    def koer(f, per, omk=OMK, forsinket=0, **k):
        s, koeb, geb, _ = regler.konto(c, f(c, dag, **k), *perioder[per], omk, forsinket)
        s = s[0]
        top = np.maximum.accumulate(s)
        return dict(afkast=s[-1] / 1000 - 1, fald=float((1 - s / top).max()), koeb=int(koeb[0]), gebyr=float(geb[0])), s

    hold = {p: koer(regler.bare_holde, p)[0] for p in perioder}
    hold_kurve = koer(regler.bare_holde, "alt")[1]
    skel = sorted({b - 1, z} | {int(np.searchsorted(dag, data.dagnr(f"{y}-12-31"))) for y in range(2024, int(data.dato(dag[-1])[:4]))})

    def pr_aar(f):
        """Afkast for hvert år i eksamen, hver gang med en frisk konto."""
        w = f(c, dag)
        return {data.dato(dag[t])[:4]: float(regler.konto(c, w, s, t, OMK)[0][0, -1] / 1000 - 1) for s, t in zip(skel, skel[1:])}

    # Samme dage i tilfældig rækkefølge (BTC og ETH blandes ens). Virker reglen lige så godt her, var det held.
    rng = np.random.default_rng(2026)
    r = np.diff(np.log(c[0]), axis=-1)
    slag = {i: [] for i in regler.TAKTIKKER}
    for _ in range(BLANDINGER // 500):
        orden = np.stack([rng.permutation(r.shape[-1]) for _ in range(500)])
        bl = np.exp(np.concatenate([np.zeros((500, 2, 1)), np.cumsum(r[:, orden].transpose(1, 0, 2), -1)], -1)) * c[:, :, :1]
        h = np.log(regler.konto(bl, regler.bare_holde(bl, dag), a, z, OMK)[0][:, -1])
        for i, (f, _n) in regler.TAKTIKKER.items():
            slag[i].append(np.log(regler.konto(bl, f(bl, dag), a, z, OMK)[0][:, -1]) - h)

    ud = {}
    for i, (f, naboer) in regler.TAKTIKKER.items():
        res = {p: koer(f, p)[0] for p in perioder}
        kurve = koer(f, "alt")[1]
        haard = {p: koer(f, p, OMK * 2, 1)[0]["afkast"] for p in ("oeve", "eksamen")}
        nabo = [min(koer(f, p, **k)[0]["afkast"] for p in ("oeve", "eksamen")) for k in naboer]
        egen = np.log(kurve[-1] / hold_kurve[-1])
        p = float((1 + (np.concatenate(slag[i]) >= egen).sum()) / (1 + BLANDINGER))
        krav = [
            ("oeve_plus", res["oeve"]["afkast"] > 0, res["oeve"]["afkast"]),
            ("oeve_hold", res["oeve"]["afkast"] > hold["oeve"]["afkast"], res["oeve"]["afkast"] - hold["oeve"]["afkast"]),
            ("eks_plus", res["eksamen"]["afkast"] > 0, res["eksamen"]["afkast"]),
            ("eks_hold", res["eksamen"]["afkast"] > hold["eksamen"]["afkast"], res["eksamen"]["afkast"] - hold["eksamen"]["afkast"]),
            ("dobbelt", min(haard.values()) > 0, min(haard.values())),
            ("nabo", min(nabo) > 0, min(nabo)),
            ("held", p <= p_krav, p),
            ("antal", res["alt"]["koeb"] >= MIN_KOEB, res["alt"]["koeb"]),
        ]
        ud[i] = dict(res=res, aar=pr_aar(f), krav=[dict(id=k, ok=bool(o), v=float(v)) for k, o, v in krav],
                     bestaaet=all(o for _, o, _ in krav), kurve=[round(float(x), 1) for x in kurve[::7]])
        print(f"{i:8}", "BESTÅET" if ud[i]["bestaaet"] else "dumpet ",
              " ".join(f"{k}{'+' if o else '-'}{v:.3g}" for k, o, v in krav),
              "fald", round(res["eksamen"]["fald"], 2), "hele", round(res["alt"]["afkast"], 2))
    print("hold", hold)
    json.dump(dict(fra=OEVE, eksamen=EKSAMEN, til=data.dato(dag[-1]), omk=OMK, blandinger=BLANDINGER, p_krav=p_krav,
                   min_koeb=MIN_KOEB, hold=dict(res=hold, aar=pr_aar(regler.bare_holde), kurve=[round(float(x), 1) for x in hold_kurve[::7]]), taktikker=ud),
              open(HER / "eksamen.json", "w"), indent=1)


if __name__ == "__main__":
    main()
