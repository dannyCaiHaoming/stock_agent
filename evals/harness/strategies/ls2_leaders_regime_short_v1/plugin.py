"""Earnings leaders long leg (s1b v8, check_day fixed) plus a state-triggered index ETF short.

The ETF short is open only while two stress conditions hold together: breadth is broad (the share of universe names
with a negative return over sigma_window sessions is above breadth_min) and the benchmark's recent realised volatility
(last sigma_window sessions) exceeds its longer one (last rs_window sessions). Otherwise nothing is shorted.
"""

from product.harness.api import Exit, Signal, StopClipOpen


def period_return(bars, n):
    if len(bars) < n + 1 or bars.close[-n - 1] <= 0:
        return None
    return float(bars.close[-n - 1 + n] / bars.close[-n - 1] - 1)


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


def stress_state(ctx):
    """Return (stressed, breadth) for today."""
    p = ctx.params
    w = int(p["sigma_window"])
    names = ctx.universe()
    down = 0
    total = 0
    for t in names:
        b = ctx.bars(t, w + 1)
        if len(b) < w + 1 or b.close[0] <= 0:
            continue
        total += 1
        if b.close[-1] < b.close[0]:
            down += 1
    if total == 0:
        return False, 0.0
    breadth = down / total
    n_long = int(p["rs_window"])
    bench = ctx.etf_bars(p["benchmark"], n_long + 1)
    if len(bench) < n_long + 1 or bool((bench.close <= 0).any()):
        return False, breadth
    rets = bench.close[1:] / bench.close[:-1] - 1
    vol_short = float(rets[-w:].std())
    vol_long = float(rets.std())
    stressed = breadth > p["breadth_min"] and vol_short > vol_long
    return stressed, breadth


def candidates(ctx):
    p = ctx.params
    out = []
    held = {pos.ticker for pos in ctx.positions()}
    bench = p["benchmark"]
    if bench not in held:
        stressed, breadth = stress_state(ctx)
        if stressed:
            w = int(p["sigma_window"])
            etf = ctx.etf_bars(bench, w + 1)
            if len(etf) >= w + 1 and etf.close[-1] > 0:
                rets = etf.close[1:] / etf.close[:-1] - 1
                sigma = float(rets.std())
                if sigma > 0:
                    stop = StopClipOpen(raw=float(etf.high.max()), sigma=sigma, lo=p["stop_lo_sigma"], hi=p["stop_hi_sigma"])
                    out.append(Signal(ticker=bench, side="short", stop=stop, priority=float(breadth) + 1, tag="regime_short"))
    window = int(p["sigma_window"])
    tradable = set(ctx.universe())
    events = [(t, e) for t, e in ctx.earnings_today() if e.d0_offset == 0 and e.p_offset < 0 and t in tradable]
    if not events:
        return out
    leaders = leading_sectors(ctx)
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
    if pos.side == "short":
        stressed, breadth = stress_state(ctx)
        if not stressed:
            return Exit(reason="stress_over")
        return None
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
