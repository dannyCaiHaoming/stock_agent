# s2a_sector_diffusion v4 (T0007, parent/attribution T0005)

## Hypothesis
Only change entry timing: sector must be in top_k by 60-session RS vs SPY both now and persist_lag (20/40) sessions ago. Exits, stops, sizing equal v2.

## Result (dev pool, grid 3,4 x 20,40 = 4 combos; trials 13 -> 17)
- Mean excess vs SPY -12.39%, beats SPY 1/6 years (v2: -3.77%, 2/6).
- 241 trades, mean R 0.10 (v2 0.275), same-day selection gain 0.05R, p 0.397 (v2 0.19R, p 0.075).
- Gates: D5, D6, D9, D10 pass; D1, D2, D3, D4, D7, D8 fail. Attribution: COST_DRAG.
- Per-year excess: 2020 -10.6, 2021 -8.2, 2022 +15.6, 2023 -31.2, 2024 -30.9, 2025 -9.0 (%).

## Learned
Leadership age is not a positive selector; it is worse than current rank. Waiting for persistence selects sectors after their move (2023-24 SMH/AI: negative returns), weakening exactly the years where the theme ran. Falsifier 1 fired: the persistence filter lowered mean R and selection gain.
The entry-timing/sector-filter axis looks exhausted for this mechanism. The leader-then-member timing in v2 appears to be roughly as good as it gets, and the shortfall vs SPY is mostly that stock-level breakout entries capture only a small share of theme returns (capture 0.03-0.4) while paying ~2% annual costs at turnover 7-10.

## Next (round 5 suggestion)
Change one lever away from sector filters: candidate selection inside the leader sector, e.g. require earnings-repricing evidence (`earnings_repricing` x sector condition) for the member instead of volume breakout, or trade fewer, larger positions (max_positions) to cut cost drag. Do not retry persistence/hold-length variants.

## Requests for main session
None.
