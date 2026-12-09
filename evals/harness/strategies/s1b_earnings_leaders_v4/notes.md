# Round 7 (T0010 = s1b v3, T0011 = s1b v4) — trials 23 -> 27

Path chosen and why: stay on s1b (the only line with D3 p < 0.1) but attack the shared failure the main session saw —
per-trade edge too small for 7-13x turnover — with two *one-change* mutations of T0009 that each move edge/turnover
via a mechanism claim, not via more filters: (v3) hold longer so post-earnings drift is not cut at 60 sessions;
(v4) demand a larger surprise because revision size scales with surprise.

## T0010 s1b v3 (max_hold 60 -> 120; top_k grid 3,5)
- Excess vs SPY: 2020 -7.75, 2021 -16.07, 2022 +15.53, 2023 -8.80, 2024 -5.89, 2025 -9.81; mean -5.46%, 1/6 years. 2x cost -6.89%.
- Mean R 0.53 (v2 0.28), payoff 3.14, R<-2 3.6%, turnover 5-7x (v2 9-10x), 169 trades, D3 0.31R p 0.096.
- Gates: D5, D6, D9, D10 pass; D1, D2, D3, D4, D7, D8 fail. Attribution SECTOR_CAPTURE_LOW (2024).
- Learned: longer hold doubles mean R and cuts turnover ~40%, but dollar return per year stays below SPY: gross exposure 56-90% and few trades
  (22-34/yr) mean capital is idle. The edge per trade is now real (0.5R) but not enough trades / too little exposure.

## T0011 s1b v4 (reaction_threshold grid 8%, 12%; top_k 5; hold 60)
- Excess vs SPY: 2020 +7.05, 2021 -25.30, 2022 +8.08, 2023 +3.22, 2024 -6.26, 2025 +8.10; mean -0.85%, 4/6 years (first variant to pass the year count).
  2x cost -2.41%. Beats hold control on D4 (hold +15.3%).
- Mean R 0.45, median -0.35, win rate 46%, payoff 1.99; D3 0.28R p 0.071; turnover 4-7x; exposure only 32-70% (2020-2022 about 33%).
- Gates: D4, D5, D9, D10 pass; D1 (mean excess still negative), D2, D3, D6 (worst -7.06R, R<-2 2.3% but worst-loss check fails; large reactions gap through stops), D7, D8 fail.
- Attribution: SECTOR_CAPTURE_LOW (2021, 2022, 2024).
- Learned: higher threshold raises edge and cuts turnover/cost; the weak year 2021 (-25%) coincides with 33% exposure: it is under-invested, not wrong. Dev-eval shows only one grid member's table; I do not know which threshold it is.

## Next single action point
Combine the two verified effects, but as ONE new lever: raise the hold to 120 on the v4 threshold line (8% vs 12% whichever is better; main session please tell me which member the dev table shows, or give per-member results), and
address exposure: risk_per_trade 0.01 -> 0.015 with exposure ceiling so low-exposure years (33%) deploy more capital. The worst-loss D6 failure (-7R gap) needs a gap guard: entry_mechanism.max_gap_pct (skip entries gapping above x%) or a smaller risk_per_trade on large-gap names.
Requests for main session: per-grid-member breakdown in dev-eval output.
