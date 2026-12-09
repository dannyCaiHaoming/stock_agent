"""S1a earnings follow, strategy v2 rule (evals/replay/strategy-v2.md sections 1, 3, 4), unchanged.

On the first session that reacts to an Item 2.02 8-K (D0), when the close-to-close move from P to D0 beats the
sector ETF by at least the reaction threshold, buy at the next open. The initial stop is the D0 low, its distance
from the fill open clipped to [stop_lo_sigma, stop_hi_sigma] daily sigmas (sigma: population stdev of the daily
returns up to D0). Exits (hybrid stop, 2R hard stop, holding cap) are in the spec, not here.
"""

from product.harness.api import Signal, StopClipOpen


def candidates(ctx):
    p = ctx.params
    window = int(p["sigma_window"])
    tradable = set(ctx.universe())
    out = []
    for ticker, event in ctx.earnings_today():
        if event.d0_offset != 0 or event.p_offset >= 0 or ticker not in tradable:
            continue
        span = -event.p_offset + 1
        stock = ctx.bars(ticker, max(span, window + 1))
        sector = ctx.etf_bars(ctx.sector_of(ticker), span)
        if len(stock) < span or len(sector) < span:
            continue
        p_close, d0_close = stock.close[-span], stock.close[-1]
        s_p, s_d0 = sector.close[0], sector.close[-1]
        if not (p_close > 0 and d0_close > 0 and s_p > 0 and s_d0 > 0):
            continue
        reaction = (d0_close / p_close - 1) - (s_d0 / s_p - 1)
        if reaction < p["reaction_threshold"]:
            continue
        sigma = ctx.sigma(ticker, window)
        if sigma is None:
            continue
        stop = StopClipOpen(raw=float(stock.low[-1]), sigma=sigma, lo=p["stop_lo_sigma"], hi=p["stop_hi_sigma"])
        out.append(Signal(ticker=ticker, side="long", stop=stop, priority=float(reaction), tag="earnings_follow"))
    return out
