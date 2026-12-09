"""S2a v4 sector leadership diffusion with persistence at entry (exit geometry identical to v2).

A sector counts as leading only if it ranked in the top_k by relative strength versus SPY both now and persist_lag
sessions ago (same rs_window, window ending persist_lag sessions earlier). Fresh entrants to the top ranks are
excluded: allocator flow needs time to reach second-line members, and a one-off rank jump is often a noise spike.
Member entry and stop logic are unchanged from v2.
"""

from product.harness.api import Signal, StopClipOpen


def window_return(closes, end, n):
    """Return over n sessions of the closes ending `end` sessions before the last bar (end=0 means latest)."""
    last = len(closes) - 1 - end
    first = last - n
    if first < 0 or closes[first] <= 0:
        return None
    return float(closes[last] / closes[first] - 1)


def leaders_at(ctx, sectors, spy_closes, rs_n, end, k):
    spy = window_return(spy_closes, end, rs_n)
    if spy is None:
        return [], {}
    ranked = []
    rets = {}
    for s in sectors:
        r = window_return(ctx.etf_bars(s, rs_n + end + 1).close, end, rs_n)
        if r is None:
            continue
        rets[s] = r
        ranked.append((r - spy, s))
    ranked.sort(reverse=True)
    return [item[1] for item in ranked[:k]], rets


def candidates(ctx):
    p = ctx.params
    rs_n = int(p["rs_window"])
    hi_n = int(p["high_window"])
    vol_n = int(p["vol_window"])
    low_n = vol_n
    sig_n = int(p["sigma_window"])
    lag = int(p["persist_lag"])
    k = int(p["top_k"])
    universe = ctx.universe()
    held = {pos.ticker for pos in ctx.positions()}
    sectors = sorted({ctx.sector_of(t) for t in universe})
    spy_closes = ctx.etf_bars(p["benchmark"], rs_n + lag + 1).close
    now, sector_ret = leaders_at(ctx, sectors, spy_closes, rs_n, 0, k)
    before = leaders_at(ctx, sectors, spy_closes, rs_n, lag, k)[0]
    leaders = [s for s in now if s in before]
    out = []
    for t in universe:
        s = ctx.sector_of(t)
        if s not in leaders or t in held:
            continue
        n = max(hi_n, rs_n, vol_n, low_n, sig_n) + 1
        b = ctx.bars(t, n)
        if len(b) < n:
            continue
        c = b.close
        if not (c[-1] > max(c[-hi_n - 1:-1])):
            continue
        avg_vol = sum(b.volume[-vol_n - 1:-1]) / vol_n
        if avg_vol <= 0 or b.volume[-1] < p["vol_mult"] * avg_vol:
            continue
        r = window_return(c, 0, rs_n)
        if r is None:
            continue
        sigma = ctx.sigma(t, sig_n)
        if sigma is None:
            continue
        raw = float(min(b.low[-low_n:]))
        stop = StopClipOpen(raw=raw, sigma=sigma, lo=p["stop_lo_sigma"], hi=p["stop_hi_sigma"])
        out.append(Signal(ticker=t, side="long", stop=stop, priority=float(r - sector_ret[s]), tag="sector_persistent"))
    return out
