# Ändringar

## 2.0.0

* **Ny besparingsmodell.** Besparingen räknas orsak för orsak (svalare rum,
  värmekurvan, billigare timmar) utifrån elmätaren, med ett troligt intervall
  och en oberoende kontroll mot förbrukningen före styrningen. Den kan bli
  negativ. Historiken räknas om vid första starten.
* **Ny optimering av värmekurvan.** Kurvan läggs så lågt som det mest krävande
  rummet tål. Ett enstaka rum med för lite flöde höjer inte längre kurvan för
  hela huset, och du kan välja vilka rum som ska påverka den.
* **Skydd mot trasiga mätvärden.** När värmepumpens gateway bara skickar nollor
  rörs varken kurva eller pauser, och timmarna räknas inte. Räknare som
  nollställs förstör inte längre statistiken.
* **Ny panel** byggd med Grafanas öppna gränssnittsbibliotek, med egen sida för
  värmekurvan, temperaturgraf per rum samt ljust och mörkt läge.
