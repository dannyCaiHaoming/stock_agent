# s1b_earnings_leaders v1 (T0008, round 5)

Hypothesis: S1a's earnings-reaction edge is stronger when the issuer's sector is leading SPY (funded bid).
Change vs S1a (T0002): sector top_k filter (grid 3/5/7), risk 0.003->0.01 (T0005 lesson), stop floor 1->2 sigma (D6 fix).
Three changes at once (filter, sizing, stop), but sizing and stop were already attributed in earlier trials; the filter is the new mechanism.
Registered 3 combos (trials 17 -> 20).

Result (dev-eval summary): mean excess SPY -5.32%, 1/6 years beaten, mean R 0.25, payoff 2.04, R<-2 3.8%, D3 gain 0.22R (p 0.037),
D4 hold control fails (hold 15.3%/yr), D7/D8 fail. Passes D5, D6, D9, D10. Flags: SECTOR_CAPTURE_LOW(2024), STOP_WHIPSAW.
Exposure now 65-92% so LOW_EXPOSURE is gone. D6 fixed (3.8%).

Attribution: stock selection gain is real (p 0.037, best so far) but per-trade R 0.25 with turnover 9-10x and costs ~2%/yr cannot beat a
buy-and-hold SPY (+15%/yr hold control); 2023 (-31%) is the killer: AI/semis rally the strategy did not own.
Not tested: concentrating (max_positions 5) or longer holds for winners. Filter effect vs S1a: mean R fell 0.34->0.25 but the paired gain rose 0.19->0.22R;
stock-level alpha sits in the same place, the benchmark is just hard.

Next action point: holding/exit (winners' tail: avg_win_R ~2 vs S1a 3.6, the filter+2sigma stop cut off the big winners) or position count. Suggest relaxing hard_stop_R to 3 with 2-sigma floor? that interacts with D6; needs a mechanism rationale. Not done this round.
No new data/tool requests.
