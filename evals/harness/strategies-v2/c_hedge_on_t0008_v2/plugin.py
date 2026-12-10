"""S1b earnings repricing inside leading sectors, with a wide trailing stop on asymmetric winners.

Entry is unchanged from a_earnings_leaders v1: D0 close vs P close minus the sector ETF's same-window return must beat
reaction_threshold, and the issuer's sector ETF must be among the top_k sectors by return relative to SPY over
rs_window sessions. Initial stop: the D0 low, distance from the fill open clipped to [stop_lo_sigma, stop_hi_sigma]
daily sigmas.

manage: once a position has closed at least 2R above its fill, the stop trails the best close
by trail_giveback_R. Below the trigger nothing changes.
"""

from product.harness_v2.api import Signal, StopClipOpen, TightenStop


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
        sigma = ctx.sigma(ticker, window)
        if sigma is None:
            continue
        stop = StopClipOpen(raw=float(stock.low[-1]), sigma=sigma, lo=p["stop_lo_sigma"], hi=p["stop_hi_sigma"])
        out.append(Signal(ticker=ticker, side="long", stop=stop, priority=float(reaction), tag="earnings_leaders"))
    return out


def manage(ctx, pos):
    p = ctx.params
    if pos.side != "long" or pos.risk_per_share <= 0:
        return None
    if pos.mfe_close_R < 2:
        return None
    level = pos.fill_price + (pos.mfe_close_R - p["trail_giveback_R"]) * pos.risk_per_share
    close_now = pos.fill_price + pos.unrealized_R * pos.risk_per_share
    if level <= pos.stop or level >= close_now:
        return None
    return TightenStop(float(level))


def hedge(ctx):
    p = ctx.params
    ms = ctx.market_state()
    if ms is None:
        return {}
    term = ms.vix_term is not None and ms.vix_term > 1.0
    credit = ms.credit_chg20 is not None and ms.credit_chg20 < 0
    weak_stock = ms.stock_above50 is not None and ms.stock_above50 < 0.5
    weak_sector = ms.sector_above50 is not None and ms.sector_above50 < 0.5
    breadth = weak_stock or weak_sector
    dims = int(term) + int(credit) + int(breadth)
    if dims >= p["hedge_min_dims"]:
        return {p["hedge_etf"]: -p["hedge_weight"]}
    return {}
