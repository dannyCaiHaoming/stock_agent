"""S2a v2 sector leadership diffusion (identical signal logic to v1; only the risk budget in the spec changes).

Each day rank the sector ETFs by their return relative to SPY over rs_window sessions. In the top_k leading sectors,
buy members that close at a new high_window-session closing high on volume above vol_mult times their recent average
(capital is still flowing into the theme and reaching second-line members). Initial stop: the low of the last
low_window sessions, its distance from the fill open clipped to [stop_lo_sigma, stop_hi_sigma] daily sigmas.
"""

from product.harness.api import Signal, StopClipOpen


def period_return(bars, n):
    if len(bars) < n + 1 or bars.close[-n - 1] <= 0:
        return None
    return float(bars.close[-1] / bars.close[-n - 1] - 1)


def candidates(ctx):
    p = ctx.params
    rs_n = int(p["rs_window"])
    hi_n = int(p["high_window"])
    vol_n = int(p["vol_window"])
    low_n = vol_n
    sig_n = int(p["sigma_window"])
    spy = period_return(ctx.etf_bars(p["benchmark"], rs_n + 1), rs_n)
    if spy is None:
        return []
    universe = ctx.universe()
    held = {pos.ticker for pos in ctx.positions()}
    sectors = sorted({ctx.sector_of(t) for t in universe})
    ranked = []
    sector_ret = {}
    for s in sectors:
        r = period_return(ctx.etf_bars(s, rs_n + 1), rs_n)
        if r is None:
            continue
        sector_ret[s] = r
        ranked.append((r - spy, s))
    ranked.sort(reverse=True)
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
