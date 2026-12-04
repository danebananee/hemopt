# Kostnadsoptimering (hemopt)

hemopt sänker elkostnaden för värmen utan att du behöver frysa. Allt ställs in
i panelen i sidomenyn. Inget behöver skrivas i YAML.

## Kom igång

1. Installera och starta tillägget.
2. Öppna **Kostnadsoptimering** i sidomenyn och gå till **Inställningar**.
   Guiden hittar elmätaren, utetemperaturen och termostaterna själv. Du bekräftar.
3. Under **Rum** väljer du önskad temperatur för varje rum och hur mycket det
   får variera.
4. Vänta ett par dygn. Sedan visar **Hem** vad varje nivå hade kostat. Välj den
   som passar dig.

## Tre nivåer

| Nivå | Vad den gör |
| --- | --- |
| **1. Ingen styrning** | Termostaterna står där du själv ställt dem. |
| **2. Spara energi** | Rummen hålls på den lägsta temperatur du godkänt, och värmekurvan sänks så långt det går. |
| **3. Spara pengar** | Värmer när elen är billig och låter huset svalna lite när den är dyr. Kräver kvarts- eller timpris. Kan dra fler kWh men ska bli billigare. |

Den nivå du kör mäts. De andra räknas fram varje dygn med samma väder och samma
förbrukning, så jämförelsen blir rättvis. När du går tillbaka till nivå 1 återställs
termostaterna och värmekurvan till där de stod innan.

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
* **Blockerar värme**: kompressorn pausas under en dyr topp när huset har
  marginal. Högst två timmar i sträck.

Ställ först in vad ingången gör i värmepumpen (IVT Rego 1000: servicemeny 8,
Extern ingång 1/2). Välj sedan samma under **Inställningar → Värmepump**.
Ingångarna släpps alltid på nivå 1 och när tillägget stoppas.

## Säkerhet

* Rummen hålls alltid inom det band du valt under **Rum**.
* Värmekurvan ändras högst en gång per dygn, i små steg och inom ±3 grader från
  utgångsläget.
* Allt hemopt skrivit till Home Assistant syns under **Vad hemopt har gjort**.

## Uppgradering från 0.x

Inställningar, rum och alla insamlade mätvärden tas över automatiskt. MQTT-
entiteterna (`sensor.hemopt_*`) finns inte längre. Ta bort dem från dina
dashboards om de används där.
