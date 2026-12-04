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
| **3. Spara pengar** | Värmer när elen är billig och pausar värmen när den är dyr. Kräver kvarts- eller timpris. Kan dra fler kWh men ska bli billigare. |

Den nivå du kör mäts. De andra räknas fram varje dygn med samma väder och samma
förbrukning, så jämförelsen blir rättvis. Nivå 3 räknas alltid med kvartspris,
så du ser om ett byte av elavtal lönar sig. När du går tillbaka till nivå 1
återställs termostaterna och värmekurvan till där de stod innan.

hemopt lär sig hur varje rum svarar. Ett rum som värmer hela tiden utan att nå
sin temperatur, eller som aldrig värmer men ändå är för varmt, räknas inte med
i besparingen: där gör ett ändrat börvärde ingen skillnad. Sådana rum visas som
ett tips.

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
* Värmekurvan sänks högst ett litet steg per dygn och aldrig mer än en gräns
  från utgångsläget (±3 grader som standard). Den höjs snabbare än den sänks:
  blir rummen kalla höjs den direkt. Den sänks aldrig när något rum redan är
  för kallt, och lämnas orörd om hemopt ser att den inte påverkar framledningen.
* Välj kurvans lutning eller slutpunkt som reglage (IVT: CurveR). Rumsbörvärdet
  i värmepumpen påverkar bara framledningen om rumsgivarpåverkan är på.
* Allt hemopt skrivit till Home Assistant syns under **Vad hemopt har gjort**.

## Uppgradering från 0.x

Inställningar, rum och alla insamlade mätvärden tas över automatiskt. MQTT-
entiteterna (`sensor.hemopt_*`) finns inte längre. Ta bort dem från dina
dashboards om de används där.
