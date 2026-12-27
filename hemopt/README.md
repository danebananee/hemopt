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
* **Datakvalitet** (`health.py`): värmepumpens gateway kan tappa kontakten och
  bara skicka nollor. De timmarna används inte, utetemperaturen tas då från
  väderprognosen och orimliga hopp i räknarna slängs.
* **Planering** (`simulate.py`): nivå 3 planeras med dynamisk programmering över
  36 timmar i kvartssteg, inom rummens komfortband.
* **Besparing** (`savings.py`): dygnets uppmätta el delas upp i vad varje åtgärd
  ändrade (temperatur, kurva, tidpunkt). Utan åtgärd blir besparingen noll.
  `meter_check` jämför oberoende mot dygnen före styrningen.
* **Bokföring** (`ledger.py`): samlar dygnets data och sparar resultatet.
  Värmepumpens timräknare fördelas på kvartar efter elmätarens profil; stämmer
  de inte med elmätaren används elmätaren.
* **Värmekurva** (`curve.py`): räknar ut hur mycket framledningen kan sänkas för
  det mest krävande rummet och flyttar kurvan dit i små steg.
* **Styrning** (`control.py`): rummens börvärden.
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

Panelen ligger i `ui/` och byggs med Grafanas gränssnittsbibliotek (`@grafana/ui`,
Apache 2.0). Den byggda versionen i `src/hemopt/static` ska checkas in, eftersom
tillägget byggs på en dator utan Node:

```bash
cd ui && npm ci --ignore-scripts && npm run check && npm run build
```
