# s2a_sector_diffusion v2 (T0005, grid top_k {2,3,4}; trials 7 -> 10)

## Hypothesis / change
T0003 failure link: position sizing & exposure (LOW_EXPOSURE, avg gross 24-41%). Only change: risk_per_trade 0.003 -> 0.01. Signal, stops, grid unchanged.

## Result (dev pool)
- Gates: D5, D6, D9, D10 pass; D1, D2, D3, D4, D7, D8 fail. No attribution flags (exposure now 61-86%).
- Excess vs SPY: 2020 -6.34, 2021 +0.82, 2022 +22.13, 2023 -22.12, 2024 -13.07, 2025 -4.02 (mean -3.77%, 2/6 years; T0003 was -9.22%, 1/6).
- 258 trades, mean R 0.28 (was 0.39), payoff 1.87, R<-2 3.9% (worst -3.02, gap through stop), same-day selection gain 0.19R p 0.075 (was 0.24R p 0.049 - weaker).
- Max drawdown 24%; in-year drawdowns 10-24% vs buy&hold SPY.

## Learned
- Exposure was a real drag: mean excess improved ~5.5 pts, but sizing cannot fix the signal. Per-trade edge (~0.28R, 43% win) is too small and its selection edge over random same-day entries is not significant at D3's 0.025.
- Misses are the big-trend years (2020 TAN/QQQ, 2023 SMH, 2024): sector leaders by 60d relative strength are entered late (new 60d high on volume) and held in 24-hour-flat style 60-session max; capture of leader theme 0.05-0.3.
- Beat SPY only in 2022 (cash-like/defensive). Strategy behaves as low-beta momentum with beta<1 in bull years: at ~75% gross and stops it lags the index.

## Next (one action point)
Holding / exit: stop at 60 sessions and hard 2R stop cut winners (best R 12 only). Try a hold-period change (e.g. max_hold_sessions 60 -> 120) with trailing structure via manage, or alternatively selection (priority). Recommend holding period, since mean R is driven by right tail.
No evaluation or data changes requested.
