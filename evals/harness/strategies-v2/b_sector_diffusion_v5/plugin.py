"""B 线 v5：入场与 v4/v2 逐字相同；manage 改为只在 MFE≥2R 后启用宽幅追踪止损（参照 A 线 T0006/T0008），不再按板块排名离场。"""

from product.harness_v2.api import Signal, StopLevel, TightenStop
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
    long_n = n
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
    """不对称赢家保护：收盘 MFE 达 trail_trigger_R 之后，止损追踪最佳收盘下方 trail_giveback_R；之前与亏损仓位不动作。"""
    p = ctx.params
    if pos.side != "long" or pos.risk_per_share <= 0:
        return None
    if pos.mfe_close_R < p["trail_trigger_R"]:
        return None
    level = pos.fill_price + (pos.mfe_close_R - p["trail_giveback_R"]) * pos.risk_per_share
    close_now = pos.fill_price + pos.unrealized_R * pos.risk_per_share
    if level <= pos.stop or level >= close_now:
        return None
    return TightenStop(float(level))
