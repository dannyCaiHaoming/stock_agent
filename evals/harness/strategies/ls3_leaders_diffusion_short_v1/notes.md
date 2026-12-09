# ls3_leaders_diffusion_short v1 (T0019, 3 combos, trials 44 -> 47)

## Hypothesis
T0015 long leg unchanged. Short a top_k leading sector ETF when it lags SPY over sigma_window and fewer than
diffusion_min (0.3/0.4/0.5) of its universe names rose (leadership diffusion failure). Close when it beats SPY again
or participation recovers. Falsifiers in spec.json.

## Result
`dev-eval` failed: `ERROR PLUGIN_ERROR:KeyError` — no gate results, no metrics. The 3 combos are already counted
in trials (47) and the directory is read-only, so this version cannot be fixed in place.

## Suspected cause (not confirmed; I cannot read the engine)
Plugin code only calls `ctx.sector_of` on universe stocks, so the KeyError is likely inside the engine when a sector
ETF (not SPY, which T0018 shipped fine) is the traded short symbol — e.g. a sector lookup for the max_per_sector
check — or a sector ETF in `etf_trades` that has no bars/mapping. Needs main-session help: the traceback from the
PLUGIN_ERROR, and whether sector ETFs as short trades are supported.

## Next
Do not change the mechanism. Once the cause is known, a v2 fixing the technical issue costs 3 more combos
(trials would be 50). If sector-ETF shorts are unsupported, fall back to shorting SPY only on a diffusion-failure
state aggregated over leading sectors.
