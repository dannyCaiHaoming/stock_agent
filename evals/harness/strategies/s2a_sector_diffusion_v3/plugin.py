"""S2a v3 sector leadership diffusion: entry identical to v2; only the exit point changes.

Entry: in the top_k sectors by return relative to SPY over rs_window sessions, buy members closing at a new
high_window-session closing high on volume above vol_mult times the recent average. Initial stop as in v2.
Exit (new): the fixed 60-session cap is replaced by a long cap (spec) plus a mechanism exit: leave when the member's
sector has fallen out of the leading group (more than exit_k sectors rank ahead of it), i.e. the allocator flow that
justified the position has moved elsewhere. While the sector stays a leader, the position is held.
"""

from product.harness.api import Exit, Signal, StopClipOpen


def period_return(bars, n):
    if len(bars) < n + 1 or bars.close[-n - 1] <= 0:
        return None
    return float(bars.close[-1] / bars.close[-n - 1] - 1)


def sector_table(ctx):
    p = ctx.params
    rs_n = int(p["rs_window"])
    spy = period_return(ctx.etf_bars(p["benchmark"], rs_n + 1), rs_n)
    if spy is None:
        return None, {}
    sectors = sorted({ctx.sector_of(t) for t in ctx.universe()})
    rel = {}
    for s in sectors:
        r = period_return(ctx.etf_bars(s, rs_n + 1), rs_n)
        if r is not None:
            rel[s] = r
    return spy, rel


def candidates(ctx):
    p = ctx.params
    rs_n = int(p["rs_window"])
    hi_n = int(p["high_window"])
    vol_n = int(p["vol_window"])
    low_n = vol_n
    sig_n = vol_n
    spy, sector_ret = sector_table(ctx)
    if spy is None:
        return []
    universe = ctx.universe()
    held = {pos.ticker for pos in ctx.positions()}
    ranked = sorted(((r - spy, s) for s, r in sector_ret.items()), reverse=True)
    leaders = [item[1] for item in ranked[: int(p["top_k"])]]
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
        r = period_return(b, rs_n)
        if r is None:
            continue
        sigma = ctx.sigma(t, sig_n)
        if sigma is None:
            continue
        raw = float(min(b.low[-low_n:]))
        stop = StopClipOpen(raw=raw, sigma=sigma, lo=p["stop_lo_sigma"], hi=p["stop_hi_sigma"])
        out.append(Signal(ticker=t, side="long", stop=stop, priority=float(r - sector_ret[s]), tag="sector_diffusion"))
    return out


def manage(ctx, pos):
    spy, sector_ret = sector_table(ctx)
    s = ctx.sector_of(pos.ticker)
    if spy is None or s not in sector_ret:
        return None
    ahead = sum(1 for other in sector_ret.values() if other > sector_ret[s])
    if ahead >= int(ctx.params["exit_k"]):
        return Exit(reason="sector_left_leaders")
    return None
