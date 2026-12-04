# hemopt

Home Assistant-tillägg som sänker elkostnaden för värme. Se [DOCS.md](DOCS.md) för
användning.

## Så räknar den

* **Husmodell** (`model.py`): energisignatur `el = k·(inne − ute) + m` och
  husets tidskonstant, anpassade robust (Huber) mot historiken. Signaturen
  räknas på elmätaren (minus hushållsel och varmvatten), fördröjningen i golv
  och element väljs ur datan.
* **Rum** (`rooms.py`): senaste veckans andel värmetid och temperatur mot
  börvärde avgör om ett rum följer sitt börvärde, alltid värmer (för lite
  värme) eller aldrig värmer (värms av grannrummen). Husets komfortband räknas
  på vad rummen faktiskt håller.
* **Tre nivåer** (`simulate.py`): ingen styrning, minsta energi och lägsta
  kostnad. Nivå 3 planeras med dynamisk programmering över 36 timmar i
  kvartssteg, inom rummens komfortband.
* **Bokföring** (`ledger.py`): varje dygn mäts den aktiva nivån och de andra
  simuleras, kalibrerade mot dygnets uppmätta förbrukning. Värmepumpens
  timräknare fördelas på kvartar efter elmätarens profil; stämmer de inte med
  elmätaren används elmätaren. Uppmätta dygn prissätts med det egna elavtalet.
  Förbättrad COP räknas bara in när kurvan bevisligen påverkar framledningen.
* **Styrning** (`control.py`): rummens börvärden och värmekurvans finjustering.
* **EXT** (`ext.py`): blockering av varmvatten eller värme via värmepumpens
  externa ingång. Blocken väljs så att det uppskjutna hamnar i en billigare
  kvart. Värmepauser simuleras med husmodellen och tas igen efteråt; går
  tillsatsen in halveras pauslängden. Styrningen planerar med det egna
  elavtalets priser.

## Utveckling

```bash
uv sync
uv run pytest
uv run ruff check . && uv run ruff format --check .
HEMOPT_DATA=./data HEMOPT_HA_URL=http://homeassistant.local:8123 HOMEASSISTANT_TOKEN=... uv run hemopt
```

Panelen nås då på <http://127.0.0.1:8099>.
