"""Earnings leaders long leg (unchanged) plus a short in a leading sector ETF whose leadership is failing to diffuse.

A sector is a "failing leader" when it ranked in the top_k by relative strength over rs_window, but over the last
sigma_window sessions it lags the benchmark and fewer than diffusion_min of its universe names rose. The short is
closed once the sector's recent return beats the benchmark again or participation recovers.

v2: manage works for any ticker (same-day controls swap in stocks or ETFs); participation skips ETFs in the universe.
"""

from product.harness.api import Exit, Signal, StopClipOpen


def period_return(bars, n):
    if len(bars) < n + 1 or bars.close[-n - 1] <= 0:
        return None
    return float(bars.close[-n - 1 + n] / bars.close[-n - 1] - 1)


def is_sector_etf(ctx, ticker):
    return ctx.sector_of(ticker) == ticker


def sector_ranks(ctx):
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
    return ranked


def leading_sectors(ctx):
    return {item[1] for item in sector_ranks(ctx)[: int(ctx.params["top_k"])]}


def participation(ctx, sector):
    """Share of the sector's stock names with a positive return over sigma_window sessions, and the sample size."""
    w = int(ctx.params["sigma_window"])
    up = 0
    total = 0
    for t in ctx.universe():
        if is_sector_etf(ctx, t) or ctx.sector_of(t) != sector:
            continue
        b = ctx.bars(t, w + 1)
        if len(b) < w + 1 or b.close[0] <= 0:
            continue
        total += 1
        if b.close[-1] > b.close[0]:
            up += 1
    if total == 0:
        return 0.0, 0
    return up / total, total


def lag_vs_benchmark(ctx, sector):
    p = ctx.params
    w = int(p["sigma_window"])
    a = period_return(ctx.etf_bars(sector, w + 1), w)
    b = period_return(ctx.etf_bars(p["benchmark"], w + 1), w)
    if a is None or b is None:
        return None
    return a - b


def failing(ctx, sector):
    share, total = participation(ctx, sector)
    if total < int(ctx.params["top_k"]):
        return False, share
    lag = lag_vs_benchmark(ctx, sector)
    return (lag is not None and lag < 0 and share < ctx.params["diffusion_min"]), share


def candidates(ctx):
    p = ctx.params
    out = []
    held = {pos.ticker for pos in ctx.positions()}
    w = int(p["sigma_window"])
    ranked = sector_ranks(ctx)
    for strength, sec in ranked[: int(p["top_k"])]:
        if sec in held:
            continue
        bad, share = failing(ctx, sec)
        if not bad:
            continue
        etf = ctx.etf_bars(sec, w + 1)
        if len(etf) < w + 1 or bool((etf.close <= 0).any()):
            continue
        sigma = float((etf.close[1:] / etf.close[:-1] - 1).std())
        if sigma > 0:
            stop = StopClipOpen(raw=float(etf.high.max()), sigma=sigma, lo=p["stop_lo_sigma"], hi=p["stop_hi_sigma"])
            out.append(Signal(ticker=sec, side="short", stop=stop, priority=float(strength) - share, tag="diffusion_short"))
    tradable = set(ctx.universe())
    events = [(t, e) for t, e in ctx.earnings_today() if e.d0_offset == 0 and e.p_offset < 0 and t in tradable]
    if not events:
        return out
    leaders = leading_sectors(ctx)
    for ticker, event in events:
        sec = ctx.sector_of(ticker)
        if sec not in leaders or sec == ticker:
            continue
        span = -event.p_offset + 1
        stock = ctx.bars(ticker, max(span, w + 1))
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
        sigma = ctx.sigma(ticker, w)
        if sigma is None:
            continue
        stop = StopClipOpen(raw=float(stock.low[-1]), sigma=sigma, lo=p["stop_lo_sigma"], hi=p["stop_hi_sigma"])
        out.append(Signal(ticker=ticker, side="long", stop=stop, priority=float(reaction), tag="earnings_leaders"))
    return out


def manage(ctx, pos):
    if not is_sector_etf(ctx, pos.ticker):
        # Stock position (own long leg, or a control): only the long relative-strength rule applies.
        if pos.side == "short":
            return None
        return long_rule(ctx, pos)
    if pos.side == "short":
        lag = lag_vs_benchmark(ctx, pos.ticker)
        share, total = participation(ctx, pos.ticker)
        if lag is None or lag >= 0 or share >= ctx.params["diffusion_min"]:
            return Exit(reason="diffusion_recovered")
        return None
    return None


def long_rule(ctx, pos):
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
    if excess < 0:
        return Exit(reason="rel_strength_lost")
    return None
