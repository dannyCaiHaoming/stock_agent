# s1b v2 (T0009) — round 6

Hypothesis: widen hard_stop_R 2 -> 3 (only change vs T0008) so the post-earnings retest is not sold.

Results (3 combos registered, trials 20 -> 23):
- Annual excess vs SPY: 2020 -3.59%, 2021 -3.73%, 2022 +17.95%, 2023 -24.49%, 2024 +0.74%, 2025 -13.96%; mean -4.51% (v1 -5.32%), beating 2/6 (v1 1/6).
- Mean R 0.28 (v1 0.25), beyond -2R 1.5% (v1 3.8%), worst -3.42R, payoff 2.06.
- D3 stock-selection gain 0.15R, p 0.118 (v1 0.22R, p 0.037) — worse. D4 hold control (+15.3%/yr) still not beaten.
- Gates: D5, D6, D9, D10 pass; D1, D2, D3, D4, D7, D8 fail.
- Attribution: SECTOR_CAPTURE_LOW (2021, 2024), STOP_WHIPSAW persists.

Learned: wider backstop slightly improves payoff and tails (D6 passes with margin) and annual excess, but selection gain weakened, so the improvement is from holding through noise, not better selection. The strategy still earns ~+11%/yr vs hold +15% with 65-90% exposure and ~2% annual cost: it fails to capture the big theme/semis years (2023, 2025). 2023 (-24%) and 2025 (-14%) are the main drags: the reaction filter picks few names in the winning mega-cap/semis theme.

Next single action point: exposure/selection universe — e.g. relax reaction_threshold 0.05 -> 0.03 for more entries in leading sectors, or hold winners longer (max_hold 60 -> 120) since avg winners are 2.4R and the stop is no longer the limit. Not requested from main session: nothing.
