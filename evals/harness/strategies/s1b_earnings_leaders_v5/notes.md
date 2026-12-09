# s1b v5 (T0012) notes

- Hypothesis: 60-session cap truncates drifting winners; hold 120 at threshold 12% (single change vs T0011).
- Result: mean excess SPY -0.46% (was -0.85%), 4/6 years (2020 +6.5, 2021 -22.2, 2022 +12.3, 2023 +15.1, 2024 +9.4, 2025 -23.8). Mean R 0.68 (0.45), payoff 2.56, turnover 3-4.6x (was 4-7x), worst trade -2.41R, R<-2 3.3% -> D6 passes. D4, D5, D6, D9, D10 pass. D1, D2, D3 (0.18R, p 0.25), D7, D8 fail. Stress -1.50%.
- Falsifier hit: D3 selection gain fell 0.28R -> 0.18R (p 0.25), i.e. longer holds dilute the event edge toward sector beta. Mean R and turnover improved; exposure still only 40-54% in 2020-2022 (few events: 16-22 trades/yr, D9 passes).
- Attribution: SECTOR_CAPTURE_LOW 2021, 2022; STOP_WHIPSAW.
- Failure link: exposure/trade count (too few qualifying events, avg gross 40-55% in 3 years) and 2021/2025 rotation losses. 2025 -23.8% from GDX/gold-miner-led year the stock book misses (non-tradable theme).
- Next (one lever): exposure — risk_per_trade 0.01 -> larger, or max_per_sector/position weight; or max_gap_pct for gap tails. Prefer raising risk_per_trade modestly (0.015) since D6 now has slack (worst -2.4R).
- Request for main session: none.
