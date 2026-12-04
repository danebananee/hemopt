"""Värmepumpens externa ingångar (EXT), t.ex. via Husdatas EXT-kabel till H66.

En ingång som är aktiv blockerar något i värmepumpen. Vad den blockerar
ställs in i värmepumpen (IVT Rego 1000: servicemeny 8, Extern ingång 1/2);
samma funktion väljs i hemopt. Två funktioner används, båda bara på nivå 3:

* **Varmvatten**: varmvattnet värms inte under dygnets dyraste kvartar. Det
  som annars hade värmts då värms direkt efteråt. Tanken räcker några timmar,
  så ett block är högst tre timmar.
* **Värme**: kompressorn står still under en dyr topp när planen ändå inte
  vill värma och huset har marginal. Högst två timmar i sträck.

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


def heat_block_ok(
    planned_kw: float, max_kw: float, price_now: float, day_prices: np.ndarray, t_in: float, lo: float
) -> bool:
    """Blockera värmen nu? Planen vill nästan inte värma, priset hör till
    dygnets dyraste kvartar och huset har minst 0,2 grader marginal."""
    if not len(day_prices):
        return False
    return (
        planned_kw < 0.15 * max_kw and price_now >= float(np.quantile(day_prices, 0.75)) and t_in >= lo + 0.2
    )
