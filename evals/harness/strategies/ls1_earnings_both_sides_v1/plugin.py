"""Long/short earnings repricing. Long leg = s1b v8 (large positive reaction in a leading sector). Short leg = the mirror:
a large negative reaction versus the sector ETF inside a lagging sector, on a shortable name. manage() exits either leg
once, after check_day sessions, the issuer has done better (short) or worse (long) than its sector ETF since the fill.
"""

from product.harness.api import Exit, Signal, StopClipOpen


def period_return(bars, n):
    if len(bars) < n + 1 or bars.close[-n - 1] <= 0:
        return None
    return float(bars.close[-1] / bars.close[-n - 1] - 1)


def ranked_sectors(ctx):
    p = ctx.params
    rs_n = int(p["rs_window"])
    spy = period_return(ctx.etf_bars(p["benchmark"], rs_n + 1), rs_n)
    if spy is None:
        return []
    ranked = []
    for s in sorted({ctx.sector_of(t) for t in ctx.universe()}):
        r = period_return(ctx.etf_bars(s, rs_n + 1), rs_n)
        if r is not None:
            ranked.append((r - spy, s))
    ranked.sort(reverse=True)
    return [item[1] for item in ranked]


def candidates(ctx):
    p = ctx.params
    window = int(p["sigma_window"])
    tradable = set(ctx.universe())
    events = [(t, e) for t, e in ctx.earnings_today() if e.d0_offset == 0 and e.p_offset < 0 and t in tradable]
    if not events:
        return []
    order = ranked_sectors(ctx)
    k = int(p["top_k"])
    leaders = set(order[:k])
    laggards = set(order[-k:]) if order else set()
    shortable = set(ctx.shortable())
    out = []
    for ticker, event in events:
        sec = ctx.sector_of(ticker)
        in_lead = sec in leaders
        in_lag = sec in laggards and ticker in shortable
        if not (in_lead or in_lag):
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
        sigma = ctx.sigma(ticker, window)
        if sigma is None:
            continue
        if in_lead and reaction >= p["reaction_threshold"]:
            stop = StopClipOpen(raw=float(stock.low[-1]), sigma=sigma, lo=p["stop_lo_sigma"], hi=p["stop_hi_sigma"])
            out.append(Signal(ticker=ticker, side="long", stop=stop, priority=float(reaction), tag="earnings_long"))
        elif in_lag and reaction <= -p["short_threshold"]:
            stop = StopClipOpen(raw=float(stock.high[-1]), sigma=sigma, lo=p["stop_lo_sigma"], hi=p["stop_hi_sigma"])
            out.append(Signal(ticker=ticker, side="short", stop=stop, priority=float(-reaction), tag="earnings_short"))
    return out


def manage(ctx, pos):
    if pos.sessions_held < int(ctx.params["check_day"]) or pos.fill_price <= 0:
        return None
    n = pos.sessions_held + 2
    sector = ctx.etf_bars(ctx.sector_of(pos.ticker), n)
    stock = ctx.bars(pos.ticker, 1)
    if len(sector) < n or len(stock) < 1:
        return None
    if pos.entry_day not in sector.dates:
        return None
    base = sector.open[sector.dates.index(pos.entry_day)]
    if base <= 0 or sector.close[-1] <= 0:
        return None
    excess = (stock.close[-1] / pos.fill_price - 1) - (sector.close[-1] / base - 1)
    if pos.side == "short":
        excess = -excess
    if excess < 0:
        return Exit(reason="rel_strength_lost")
    return None
