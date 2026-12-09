# ls2_leaders_regime_short v1 (T0018, MVP3 round 2; parent T0015, attribution T0017)

## Hypothesis
Long leg = T0015 (check_day fixed 30, the value the dev-pool table picked every year). Short leg = SPY short open only while
breadth (share of universe names down over 20 sessions > breadth_min) AND volatility expansion (20d vol > 60d vol) hold;
exited when either clears. Mechanism: serial forced de-leveraging in stress states. Grid: breadth_min {0.6, 0.7, 0.8} (trials 41 -> 44).
Dropped the single-name earnings short (T0017 shorts: mean R -0.55, win 22.5%).

## Result (selected params; table: 2020 idx2 (0.8), 2021-2025 idx1 (0.7), 2026 idx0)
- Gates: pass D1 D4 D5 D6 D7 D8 D9 D10; fail D2 (DSR 0.107, need 0.90) and D3 (p 0.030, need <= 0.025).
- Annual excess vs SPY: 2020 +17.44, 2021 -18.58, 2022 +12.37, 2023 +11.58, 2024 +40.31, 2025 -1.05; mean +10.34%, beats 4/6.
- Net exposure: avg_net by year 0.51, 0.57, 0.43, 0.75, 0.78, 0.68 (avg_short 0.2%-4.8%); max drawdown 25.6% (T0015 24.3%).
- ETF short: ~31 trades, approx mean R -0.12 (derived: 186 trades 0.619R vs 155 stock trades 0.766R). Open ~2% of exposure on average, 4.8% in 2022.

## Attribution
Result is essentially T0015 with a near-inactive overlay: monthly SR 0.126 vs 0.124, IR 0.436 vs 0.430. The short did not
help or hurt materially; it is open too rarely (and likely too late, after the drop) to change D2/D3. Remaining failure is
the same as T0015: D2 needs monthly active SR ~0.4, the long leg gives 0.12; 2021 and 2025 laggard years (SECTOR_CAPTURE_LOW),
year concentration in 2024 (65%). No claim made about the short in isolation.

## Next
Lever with real effect on D2/D3 would be sizing/exposure of the long book in 2021/2025, or a second independent event stream
that is not a mirrored earnings short. Candidate: sector-leadership-diffusion failure (short the sector ETF when leaders stop
making new highs) as the state trigger instead of breadth/vol, since breadth+vol triggered too rarely. Single lever: the
state trigger only; long leg unchanged.

## For main session
Per-combination dev results for breadth_min would show whether the 0.6 combo (more often open) changes anything; not requested.
