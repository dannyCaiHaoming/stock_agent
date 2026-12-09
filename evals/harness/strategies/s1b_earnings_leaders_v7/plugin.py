"""S1b earnings repricing inside leading sectors, with reaction-day volume confirmation.

Same rule as v6 (D0 close vs P close minus the sector ETF's same-window return must beat reaction_threshold, issuer's
sector among top_k by relative strength), plus: D0 volume must be at least vol_mult times the average volume of the
sigma_window sessions before D0. Initial stop: the D0 low clipped to [stop_lo_sigma, stop_hi_sigma] daily sigmas.
"""

from product.harness.api import Signal, StopClipOpen


def period_return(bars, n):
    if len(bars) < n + 1 or bars.close[-n - 1] <= 0:
        return None
    return float(bars.close[-1] / bars.close[-n - 1] - 1)


def leading_sectors(ctx):
    p = ctx.params
    rs_n = int(p["rs_window"])
    spy = period_return(ctx.etf_bars(p["benchmark"], rs_n + 1), rs_n)
    if spy is None:
        return set()
    ranked = []
    for s in sorted({ctx.sector_of(t) for t in ctx.universe()}):
        r = period_return(ctx.etf_bars(s, rs_n + 1), rs_n)
        if r is not None:
            ranked.append((r - spy, s))
    ranked.sort(reverse=True)
    return {item[1] for item in ranked[: int(p["top_k"])]}


def volume_ratio(stock, window):
    if len(stock) < window + 1:
        return None
    base = float(np_mean(stock.volume[-window - 1 : -1]))
    if base <= 0:
        return None
    return float(stock.volume[-1]) / base


def np_mean(values):
    return sum(float(v) for v in values) / len(values)


def candidates(ctx):
    p = ctx.params
    window = int(p["sigma_window"])
    tradable = set(ctx.universe())
    events = [(t, e) for t, e in ctx.earnings_today() if e.d0_offset == 0 and e.p_offset < 0 and t in tradable]
    if not events:
        return []
    leaders = leading_sectors(ctx)
    out = []
    for ticker, event in events:
        sec = ctx.sector_of(ticker)
        if sec not in leaders:
            continue
        span = -event.p_offset + 1
        stock = ctx.bars(ticker, max(span, window + 1))
        sector = ctx.etf_bars(sec, span)
        if len(stock) < span or len(sector) < span:
            continue
        p_close, d0_close = stock.close[-span], stock.close[-1]
        s_p, s_d0 = sector.close[0], sector.close[-1]
        if not (p_close > 0 and d0_close > 0 and s_p > 0 and s_d0 > 0):
            continue
        reaction = (d0_close / p_close - 1) - (s_d0 / s_p - 1)
        if reaction < p["reaction_threshold"]:
            continue
        ratio = volume_ratio(stock, window)
        if ratio is None or ratio < p["vol_mult"]:
            continue
        sigma = ctx.sigma(ticker, window)
        if sigma is None:
            continue
        stop = StopClipOpen(raw=float(stock.low[-1]), sigma=sigma, lo=p["stop_lo_sigma"], hi=p["stop_hi_sigma"])
        out.append(Signal(ticker=ticker, side="long", stop=stop, priority=float(reaction), tag="earnings_leaders"))
    return out
