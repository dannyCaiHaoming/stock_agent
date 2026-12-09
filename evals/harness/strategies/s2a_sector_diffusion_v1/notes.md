# Round 1 notes (T0003 s2a, T0004 s2b)

trials 2 -> 7 (s2a grid top_k {2,3,4} = 3; s2b grid compress_ratio {0.5,0.7} = 2). The dev-eval output shows one result per spec (the report does not say which grid cell it is; main session please confirm which cell is shown).

## s2a sector_leadership_diffusion (T0003)
Change: trigger replaced by new-60d-high on volume>=1.5x inside the top_k sectors leading SPY over 60 sessions; stop lo 1->2 sigma.
Gates: D1 fail (mean excess -9.22%, beats SPY 1/6: only 2022 +21.8%; 2020 -14.6, 2021 -20.2, 2023 -21.6, 2024 -9.5, 2025 -11.3), D2 fail, D3 fail (gain 0.24R, p 0.049, but the gate still fails), D4 fail, D5 pass, D6 pass (R<-2 3.4%), D7 fail, D8 fail, D9 pass (264), D10 pass.
Attribution: LOW_EXPOSURE 2020/22/23/25 (avg gross 24-41%).
Learned: widening the stop to 2 sigma fixed the tail (13.5% -> 3.4%) and win rate (35% -> 46%) and gave the first stock-selection gain with p < 0.05; the signal has some edge but average gross exposure of 24-41% against a 15% buy-and-hold year means the strategy cannot beat SPY at this sizing. Payoff fell to 1.90 as 2 sigma stops cut winners' R multiples.

## s2b volatility_compression_expansion (T0004)
Gates: D1 fail (-13.2%, 1/6 years), D6 fail (7.9%), D3 fail (gain -0.06R, p 0.63): no edge over random entries. COST_DRAG, STOP_WHIPSAW. Falsifier 1 triggered: compression-then-volume breakout carries no information beyond market beta in this pool. Do not pursue further.

## Next round (one action point: sizing/exposure on s2a)
Raise risk_per_trade and max_positions (e.g. 0.003->0.006, 8->12, with max_position_weight unchanged) on s2a so average gross reaches 60-90%, keeping the signal and stops fixed. If the main session would allow it, a diagnostic of what the grid cell results (top_k 2/3/4) look like per cell would help.
