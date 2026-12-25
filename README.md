# V4 Kaskade-rebound

**Kun papirpenge.** Ingen nøgler og ingen kode, der kan sende en ordre. Starter med $1.000.

Se resultatet i [data/STATUS.md](data/STATUS.md). Det opdateres cirka hvert 5. minut.

## Idéen

Når mange long-positioner bliver tvangslukket på én gang (en likvidationskaskade), presses prisen ned.
V4 køber BTC eller ETH spot, når kaskaden er ovre, og køberne er tilbage i ordrebogen, og sælger igen,
når prisen er kommet noget tilbage, eller efter højst 4 timer.

Bygger på V3 (likvidationer, Hawkes-proces, ordrebog), men handler på en almindelig børs med EU-licens
i stedet for Polymarket. Se planen og erfaringerne fra V1-V3 i projektets filer.

## Sådan virker den

1. Lytter på likvidationer i BTC og ETH fra OKX, Bybit, Binance og Gate (kun offentlige data).
2. En Hawkes-proces måler, om likvidationerne accelererer: `λ(t) = μ + Σ α·e^(−β(t − tᵢ))`.
3. **Kaskade:** λ er over grænsen, og det er mest longs, der lukkes. Botten husker den højeste pris
   de sidste 15 minutter før og den laveste under kaskaden.
4. **Klar:** kaskaden er ovre, og prisen faldt mindst 0,4 %. Botten venter op til 10 minutter.
5. **Signal:** Krakens ordrebog viser flere købere end sælgere (OFI ≥ 0,25), og prisen er vendt mindst 0,1 % op fra bunden.
6. **Handel** kun hvis målet (60 % af faldet tilbage) er mindst 3 gange omkostningerne og mindst lige så stort som risikoen.
7. **Salg** ved stop (lige under bunden, 0,6-2 % væk), mål, trailing stop (0,6 % under toppen, når den har været 1,2 % oppe) eller efter 4 timer.

Alle tal står i [config.json](config.json).

## Ærlig papirhandel

- Køb og salg sker efter en tilfældig forsinkelse på 1-3 sekunder, til de priser, der faktisk lå i Krakens ordrebog.
- Kraken-gebyr som taker: 0,40 % hver vej (laveste trin for små kunder). Tjek, om det stadig passer.
- Store ordrer går dybere i bogen og får dårligere pris.

## Fase 0: virker idéen?

Hvert signal logges, også dem botten ikke handler (fx i aftenpausen eller fordi målet er for lille).
For hvert signal måles prisen 15 minutter, 1 time og 4 timer efter, og om mål eller stop ville være ramt først.
Det står øverst i STATUS.md. Stiger prisen i snit ikke mere end omkostningerne, virker idéen ikke, og vi stopper.

Alle likvidationer og priser pr. sekund gemmes i `data/raw/`, så dagene kan genafspilles med andre indstillinger.

## Risiko

- Højst 1 % af saldoen i risiko pr. handel, højst 50 % af saldoen i én handel, én handel pr. mønt.
- -3 % på en dag: ingen nye handler resten af dagen.
- -10 % fra toppen: botten stopper helt.
- Efter 50 handler: vinder den mere end 8 point sjældnere end signalerne gør, stopper den.
- Ingen handel kl. 18-24 dansk tid (V3 tabte hver aften).
- Drejebog: højst én regelændring om dagen, kun med belæg fra 30+ handler, og tabsgrænserne røres aldrig.

## Start og stop

- **Start:** ret filen `START` og commit, eller Actions, "V4 kaskade-rebound", *Run workflow*.
- **Pause nye handler:** opret en fil `STOP` i roden. Åbne handler bliver stadig solgt efter reglerne.
- **Stop helt:** Actions, annullér kørslen af "V4 kaskade-rebound".
- **Efter et nødstop:** sæt `"halted": null` i `data/state.json`, mens botten er stoppet.
- **Nulstil:** slet `data/state.json`, mens botten er stoppet.

## Filer

- `model.py`: signal, stop/mål, papirhandel i ordrebogen og risikoregler. Ingen netværk, alt kan testes.
- `bot.py`: datakilder, løkken, konto og STATUS.md.
- `test_bot.py`: tests. Køres før hver kørsel.

## Prøven

Siden "Prøven" på dashboardet er adskilt fra V4-botten. Den tester langsomme taktikker på BTC og ETH, kun på papir.

- `proeve/regler.py`: taktikkerne og papirkontoen. `proeve/eksamen.py`: de otte krav og selve prøven, resultatet ligger i `eksamen.json`.
- `proeve/daglig.py`: fører papirkontiene frem hver dag via "Prøven (daglig papirhandel)" og skriver `proeve.json` på grenen `gh-pages`.
- `python proeve/tjek.py` tjekker koden. Ændres en regel, efter at eksamen er set, er eksamen brugt, og kun nye papirhandler tæller.
- Dashboardets kode ligger i `index.html` på grenen `gh-pages`.
