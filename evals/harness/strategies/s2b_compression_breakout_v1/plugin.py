"""S2b volatility compression then volume expansion.

A stock whose recent daily volatility is well below its own longer-run volatility has had supply and demand in
balance (sellers exhausted, no news). A close above the prior range high on volume well above normal means new
information or a large buyer has absorbed the remaining supply. Buy at the next open; stop at the range low,
clipped to [stop_lo_sigma, stop_hi_sigma] daily sigmas.
"""

from product.harness.api import Signal, StopClipOpen


def candidates(ctx):
    p = ctx.params
    short_n = int(p["short_window"])
    long_n = int(p["long_window"])
    held = {pos.ticker for pos in ctx.positions()}
    out = []
    for t in ctx.universe():
        if t in held:
            continue
        n = long_n + 1
        b = ctx.bars(t, n)
        if len(b) < n:
            continue
        c = b.close
        if not all(c > 0):
            continue
        r = c[1:] / c[:-1] - 1
        long_sd = float(r.std())
        short_sd = float(r[-short_n:].std())
        if long_sd <= 0 or short_sd > p["compress_ratio"] * long_sd:
            continue
        prior = r[-short_n - 1:-1]
        if c[-1] <= max(c[-short_n - 1:-1]):
            continue
        avg_vol = sum(b.volume[-short_n - 1:-1]) / short_n
        if avg_vol <= 0 or b.volume[-1] < p["vol_mult"] * avg_vol:
            continue
        sigma = ctx.sigma(t, short_n)
        if sigma is None or len(prior) == 0:
            continue
        raw = float(min(b.low[-short_n:]))
        stop = StopClipOpen(raw=raw, sigma=sigma, lo=p["stop_lo_sigma"], hi=p["stop_hi_sigma"])
        out.append(Signal(ticker=t, side="long", stop=stop, priority=float(b.volume[-1] / avg_vol), tag="compression"))
    return out
