# Kostnadsoptimering (hemopt)

hemopt sänker elkostnaden för värmen utan att du behöver frysa. Allt ställs in
i panelen i sidomenyn. Inget behöver skrivas i YAML.

## Kom igång

1. Installera och starta tillägget.
2. Öppna **Kostnadsoptimering** i sidomenyn och gå till **Inställningar**.
   hemopt föreslår elmätare, utetemperatur och termostater. Kontrollera och spara.
3. Under **Rum** väljer du önskad temperatur för varje rum och hur mycket det
   får variera.
4. Vänta ett par dygn. Sedan visar **Översikt** vad varje nivå hade kostat. Välj den
   som passar dig.

## Tre nivåer

| Nivå | Vad den gör |
| --- | --- |
| **1. Ingen styrning** | Termostaterna och värmekurvan står där du själv ställt dem. |
| **2. Spara energi** | Rummen hålls på den lägsta temperatur du godkänt, och värmekurvan sänks så långt det går. |
| **3. Spara pengar** | Värmer när elen är billig och pausar värmen när den är dyr. Kräver kvarts- eller timpris. Kan dra fler kWh men ska bli billigare. |

Den nivå du kör mäts. De andra räknas fram för samma dygn med ditt elavtal. När
du går tillbaka till nivå 1 återställs termostaterna och värmekurvan till där de
stod innan.

hemopt lär sig hur varje rum svarar. Ett rum som värmer hela tiden utan att nå
sin temperatur, eller som aldrig värmer men ändå är för varmt, räknas inte med
i besparingen: där gör ett ändrat börvärde ingen skillnad. Sådana rum visas som
ett tips.

## Så räknas besparingen

Utgångspunkten är det elmätaren visade. Därifrån räknas vad dygnet hade kostat
utan det hemopt gjorde:

* **Svalare rum**: hur mycket lägre huset hölls än med dina egna börvärden.
* **Värmekurvan**: ungefär 2,5 % mindre el till värme per grad lägre
  framledning. Hur mycket framledningen ändras mäts i ditt hus. En höjd kurva
  räknas som en kostnad.
* **Billigare timmar**: samma värme vid andra klockslag. Alltid noll med
  dygnspris.

Panelen visar också ett troligt intervall och en kontroll mot elmätaren: hur
mycket huset drar nu jämfört med före styrningen vid samma utetemperatur. Den
fångar allt i huset, även brasa och gäster.

## Värmekurvan

Sidan **Värmekurva** visar var kurvan ligger, vart den är på väg och vilket rum
som avgör. Ett rum som har termostaten öppen 40 % av tiden klarar sig med
lägre framledning; ett rum som värmer nästan hela tiden gör det inte. Kurvan
sänks tills det mest krävande rummet värmer ungefär 80 % av tiden.

Ett enstaka rum som värmer hela tiden men ändå är kallt har oftast för lite
flöde i sin slinga. Då höjs inte kurvan för hela huset, men den sänks inte
heller under utgångsläget. Stäng av **Påverkar värmekurvan** för rummet under
**Rum** om du vill bortse från det.

Ändrar du själv kurvan i värmepumpen blir det nya värdet utgångsläge.

## Vad som behövs

* En elmätare för hela huset, till exempel HomeWizard P1.
* Utetemperatur, från en givare eller en väderprognos.
* Termostater i Home Assistant (`climate`) som hemopt får styra.

Frivilligt men bra: värmepumpens egna energimätare (kWh). Utan dem uppskattas
värmen ur husets totala förbrukning.

## Extern ingång (EXT)

Har värmepumpen en extern ingång som Home Assistant kan styra, till exempel
via Husdatas EXT-kabel till H66, kan nivå 3 använda den:

* **Blockerar varmvatten**: varmvattnet värms inte under dyra timmar utan
  direkt efteråt. Högst tre timmar i sträck.
* **Blockerar värme**: värmen pausas under en dyr topp när huset har
  marginal och tas igen efteråt. Högst två timmar i sträck. Går tillsatsen
  (elpatronen) in efter en paus, halveras pauserna.

Ställ först in vad ingången gör i värmepumpen (IVT Rego 1000: servicemeny 8,
Extern ingång 1/2). Välj sedan samma under **Inställningar → Värmepump**.
Ingångarna släpps alltid på nivå 1 och när tillägget stoppas. Med dygnspris
används de inte, eftersom priset då är detsamma hela dygnet.

## Säkerhet

* Rummen hålls alltid inom det band du valt under **Rum**.
* Värmekurvan sänks högst ett halvt steg per dygn och hålls inom ±3 från
  utgångsläget. Den lämnas orörd om hemopt ser att den inte påverkar
  framledningen.
* Svarar värmepumpen inte, eller skickar den bara nollor, rörs varken kurvan
  eller pauserna. Panelen visar en varning.
* Tar värmepumpen inte emot en ändring av kurvan görs inget nytt försök på ett
  dygn.
* Välj kurvans lutning eller slutpunkt som reglage (IVT: CurveR). Rumsbörvärdet
  i värmepumpen påverkar bara framledningen om rumsgivarpåverkan är på.
* Allt hemopt skrivit till Home Assistant syns under **Vad hemopt har gjort**.

## Uppgradering från 0.x

Inställningar, rum och alla insamlade mätvärden tas över automatiskt. MQTT-
entiteterna (`sensor.hemopt_*`) finns inte längre. Ta bort dem från dina
dashboards om de används där.
