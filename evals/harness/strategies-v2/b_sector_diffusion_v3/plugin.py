"""B 线 v3：入场同 v2（板块 rs60 刚进入前 top_k → 个股相对板块 ETF 比率新高 + 成交额扩张）；
离场口径与入场一致：板块掉出 rs60 前 top_k 即离场。"""

from product.harness_v2.api import Exit, Signal, StopLevel
import numpy as np


def leading_sectors(ctx, k, lag=0):
    """返回 lag 个交易日前收盘时 rs60 排名前 k 的 SPDR 集合；任何缺值返回 None（未知，不触发）。"""
    ms = ctx.market_state(lag=int(lag))
    if ms is None:
        return None
    vals = []
    for etf in ms.sectors:
        th = ms.themes.get(etf)
        if th is None or th.rs60 is None:
            return None
        vals.append((th.rs60, etf))
    if len(vals) == 0:
        return None
    vals.sort(reverse=True)
    return tuple(row[1] for row in vals[: int(k)])


def fresh_leaders(ctx, k, lag):
    """今天在前 k、lag 个交易日前不在前 k 的板块；任一端未知则返回空。"""
    now = leading_sectors(ctx, k)
    before = leading_sectors(ctx, k, lag)
    if not now or before is None:
        return ()
    return tuple(s for s in now if s not in before)


def candidates(ctx):
    p = ctx.params
    lead = fresh_leaders(ctx, p["top_k"], p["fresh_lag"])
    if not lead:
        return []
    n = int(p["ratio_days"])
    long_n = int(p["dv_long"])
    short_n = int(p["dv_short"])
    etf_cache = {}
    out = []
    for t in ctx.universe():
        sec = ctx.sector_of(t)
        if sec not in lead:
            continue
        need = max(long_n, n + 1)
        b = ctx.bars(t, need)
        if len(b) < need:
            continue
        if sec not in etf_cache:
            etf_cache[sec] = ctx.etf_bars(sec, need)
        e = etf_cache[sec]
        if len(e) < n + 1 or e.dates[-n - 1:] != b.dates[-n - 1:]:
            continue
        c = b.close[-n - 1:]
        ec = e.close[-n - 1:]
        if not (np.all(np.isfinite(c)) and np.all(np.isfinite(ec))) or np.any(ec <= 0):
            continue
        ratio = c / ec
        if not ratio[-1] >= np.max(ratio[:-1]):
            continue
        dv = b.dollar_volume
        long_avg = float(np.mean(dv[-long_n:]))
        short_avg = float(np.mean(dv[-short_n:]))
        if not (long_avg > 0 and np.isfinite(long_avg) and np.isfinite(short_avg)):
            continue
        dvr = short_avg / long_avg
        if dvr <= p["dv_min"]:
            continue
        s = ctx.sigma(t, int(p["sigma_days"]))
        if s is None:
            continue
        px = float(b.close[-1])
        stop = px * (1.0 - p["stop_sigmas"] * s)
        out.append(Signal(ticker=t, side="long", stop=StopLevel(stop), priority=dvr, tag=sec))
    return out


def manage(ctx, pos):
    """板块不再位于 rs60 前 top_k 名（与入场同一排名口径，资金离开板块、扩散结束）则离场；缺值不动作。"""
    p = ctx.params
    try:
        sec = ctx.sector_of(pos.ticker)
    except Exception:
        return None
    lead = leading_sectors(ctx, p["top_k"])
    if lead is None:
        return None
    if sec not in lead:
        return Exit("sector_left_leaders")
    return None
