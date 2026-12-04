"""Värmepumpens externa ingångar (EXT), t.ex. via Husdatas EXT-kabel till H66.

En ingång som är aktiv blockerar något i värmepumpen. Vad den blockerar
ställs in i värmepumpen (IVT Rego 1000: servicemeny 8, Extern ingång 1/2);
samma funktion väljs i hemopt. Två funktioner används, båda bara på nivå 3:

* **Varmvatten**: varmvattnet värms inte under dygnets dyraste kvartar. Det
  som annars hade värmts då värms direkt efteråt. Tanken räcker några timmar,
  så ett block är högst tre timmar.
* **Värme**: kompressorn står still under en dyr topp och värmer ikapp
  efteråt, när huset har marginal. Högst två timmar i sträck. Går
  tillsatsen in efter en paus halveras pauslängden; efter två veckor utan
  tillsats förlängs den igen.

Att ändra ingången skriver inte till värmepumpens flashminne, så den tål
täta byten.
"""

from __future__ import annotations

import numpy as np

DHW_MAX_RUN = 12  # kvartar, 3 h
HEAT_MAX_RUN = 8  # kvartar, 2 h
MIN_GAP = 4  # kvartar fritt mellan två block
DHW_LOSS = 1.02  # lite extra förlust när tanken värms senare


def block_mask(price: np.ndarray, share: float = 0.25, max_run: int = DHW_MAX_RUN) -> np.ndarray:
    """Kvartar att blockera. Varje block väljs så att värmningen som skjuts
    upp hamnar i kvarten direkt efter blocket, och det ska vara billigare där:
    vinsten för ett block är summan av (pris i blocket − pris efter blocket).
    Bästa blocken väljs girigt, högst ``max_run`` kvartar långa, med minst
    ``MIN_GAP`` fria kvartar emellan och högst ``share`` av dygnet totalt.
    Block som tjänar mindre än 10 % av medianpriset per kvart tas inte."""
    n = len(price)
    mask = np.zeros(n, dtype=bool)
    if n < 2:
        return mask
    taken = np.zeros(n, dtype=bool)  # blockerat eller för nära ett block
    budget = int(share * n)
    floor = 0.10 * float(np.median(price))
    csum = np.concatenate([[0.0], np.cumsum(price)])
    while budget > 0:
        best, best_i, best_len = 0.0, -1, 0
        for i in range(n - 1):
            for length in range(1, min(max_run, budget, n - 1 - i) + 1):
                j = i + length  # första fria kvarten efter blocket
                if taken[i:j].any() or mask[j]:
                    break
                gain = csum[j] - csum[i] - length * price[j] * DHW_LOSS
                if gain / length >= floor and gain > best:
                    best, best_i, best_len = gain, i, length
        if best_i < 0:
            break
        j = best_i + best_len
        mask[best_i:j] = True
        taken[max(0, best_i - MIN_GAP) : min(n, j + MIN_GAP)] = True
        taken[j] = True  # värmningen som skjutits upp sker här
        budget -= best_len
    return mask


def shift_dhw(dhw: np.ndarray, mask: np.ndarray) -> np.ndarray:
    """Flytta varmvattnets el från blockerade kvartar till första fria kvart
    efter blocket (eller sista fria före, om dygnet tar slut)."""
    out = np.where(mask, 0.0, dhw).astype(float)
    n = len(dhw)
    i = 0
    while i < n:
        if not mask[i]:
            i += 1
            continue
        j = i
        while j < n and mask[j]:
            j += 1
        moved = float(dhw[i:j].sum()) * DHW_LOSS
        if j < n:
            out[j] += moved
        elif i > 0:
            out[i - 1] += moved
        else:
            out[i:j] = dhw[i:j]
        i = j
    return out


HEAT_SHARE = 16 / 96  # högst fyra timmar värmeblock per dygn
HEAT_START = 0.1  # ett block får börja så här nära under nedre komfortgränsen
HEAT_DIP = 0.3  # så mycket under nedre komfortgränsen huset får sjunka under ett block
DT = 0.25


def heat_block_mask(price: np.ndarray, max_run: int | None = None) -> np.ndarray:
    """Kvartar då värmen pausas: dyra toppar där det lönar sig att värma
    ikapp efteråt. Högst ``max_run`` kvartar i sträck (två timmar om inget
    annat sägs) och fyra timmar per dygn."""
    run = HEAT_MAX_RUN if max_run is None else max_run
    if run < 2:
        return np.zeros(len(price), dtype=bool)
    return block_mask(price, share=HEAT_SHARE, max_run=run)


def heat_block_allowed(blocking: bool, t_in: float, lo: float) -> bool:
    """Ett block börjar bara när huset håller (nästan) nedre komfortgränsen
    och avbryts om huset sjunker mer än ``HEAT_DIP`` under den."""
    return t_in >= lo - (HEAT_DIP if blocking else HEAT_START)


def run_with_heat_blocks(
    model, t_out: np.ndarray, power: np.ndarray, t0: float, mask: np.ndarray, max_kw: float, lo: float
) -> tuple[np.ndarray, np.ndarray]:
    """Kör en värmeplan med värmen pausad under blocken. Efter ett block
    värmer pumpen ikapp planens temperatur så fort den orkar. Huset är
    svalare en stund och tappar då lite mindre värme."""
    cap = model.tau_h * model.k
    n = len(power)
    plan_t = np.empty(n + 1)
    plan_t[0] = t0
    for i in range(n):
        plan_t[i + 1] = plan_t[i] + DT * (power[i] - model.k * (plan_t[i] - t_out[i]) - model.m) / cap
    out, temps = np.empty(n), np.empty(n + 1)
    temps[0] = t = t0
    blocking = False
    for i in range(n):
        if mask[i] and heat_block_allowed(blocking, t, lo):
            p, blocking = 0.0, True
        else:
            blocking = False
            p = float(np.clip(power[i] + (plan_t[i] - t) * cap, 0.0, max_kw))
        out[i] = p
        t = t + DT * (p - model.k * (t - t_out[i]) - model.m) / cap
        temps[i + 1] = t
    return out, temps
