# hemopt

Home Assistant-tillägg som sänker elkostnaden för värme. Se [DOCS.md](DOCS.md) för
användning.

## Så räknar den

* **Husmodell** (`model.py`): energisignatur `el = k·(inne − ute) + m` och
  husets tidskonstant, anpassade robust (Huber) mot historiken.
* **Tre nivåer** (`simulate.py`): ingen styrning, minsta energi och lägsta
  kostnad. Nivå 3 planeras med dynamisk programmering över 36 timmar i
  kvartssteg, inom rummens komfortband.
* **Bokföring** (`ledger.py`): varje dygn mäts den aktiva nivån och de andra
  simuleras, kalibrerade mot dygnets uppmätta förbrukning. På dygn med styrning
  räknas nivå 1 upp med värmepumpens förbättrade COP, så att kurvsänkningens
  besparing syns.
* **Styrning** (`control.py`): rummens börvärden och värmekurvans finjustering.
* **EXT** (`ext.py`): blockering av varmvatten eller värme via värmepumpens
  externa ingång. Blocken väljs så att det uppskjutna hamnar i en billigare
  kvart.

## Utveckling

```bash
uv sync
uv run pytest
uv run ruff check . && uv run ruff format --check .
HEMOPT_DATA=./data HEMOPT_HA_URL=http://homeassistant.local:8123 HOMEASSISTANT_TOKEN=... uv run hemopt
```

Panelen nås då på <http://127.0.0.1:8099>.
