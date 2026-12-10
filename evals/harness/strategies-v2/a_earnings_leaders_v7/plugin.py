"""Earnings repricing for stocks already leading their own sector, with a wide trailing stop on asymmetric winners.

Entry: D0 close vs P close minus the sector ETF's same-window return must beat reaction_threshold, and the issuer must
have beaten its own sector ETF over stock_rs_window sessions ending at P (replaces the sector top_k gate).
Initial stop: the D0 low, distance from the fill open clipped to [stop_lo_sigma, stop_hi_sigma] daily sigmas.

manage: once a position has closed at least 2R above its fill, the stop trails the best close
by trail_giveback_R. Below the trigger nothing changes.
"""

from product.harness_v2.api import Signal, StopClipOpen, TightenStop


def candidates(ctx):
    p = ctx.params
    window = int(p["sigma_window"])
    rs_n = int(p["stock_rs_window"])
    tradable = set(ctx.universe())
    events = [(t, e) for t, e in ctx.earnings_today() if e.d0_offset == 0 and e.p_offset < 0 and t in tradable]
    out = []
    for ticker, event in events:
        sec = ctx.sector_of(ticker)
        span = -event.p_offset + 1
        need = max(span + rs_n, window + 1)
        stock = ctx.bars(ticker, need)
        sector = ctx.etf_bars(sec, span + rs_n)
        if len(stock) < need or len(sector) < span + rs_n:
            continue
        p_close, d0_close = stock.close[-span], stock.close[-1]
        s_p, s_d0 = sector.close[-span], sector.close[-1]
        h0, e0 = stock.close[-span - rs_n], sector.close[-span - rs_n]
        if not (p_close > 0 and d0_close > 0 and s_p > 0 and s_d0 > 0 and h0 > 0 and e0 > 0):
            continue
        lead = (p_close / h0 - 1) - (s_p / e0 - 1)
        if lead <= 0:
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
