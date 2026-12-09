"""Frozen statistics of the gate: monthly active returns, Deflated Sharpe, Newey-West paired test.

Design: harness-core.md section 3.8. Every function returns None when the value cannot be computed; the gate treats
None as "undecidable", which fails.
"""

from __future__ import annotations

import math
from statistics import NormalDist
from typing import Sequence

EULER_GAMMA = 0.5772156649
_N = NormalDist()


def monthly_sr(active: Sequence[float]) -> float | None:
    """Monthly Sharpe of active returns: mean / sample sd (not annualised)."""
    x = [float(v) for v in active]
    if len(x) < 2:
        return None
    m = sum(x) / len(x)
    sd = math.sqrt(sum((v - m) ** 2 for v in x) / (len(x) - 1))
    return m / sd if sd > 0 else None


def sample_variance(values: Sequence[float]) -> float | None:
    x = [float(v) for v in values if v is not None]
    if len(x) < 2:
        return None
    m = sum(x) / len(x)
    return sum((v - m) ** 2 for v in x) / (len(x) - 1)


def expected_max_sr(n_trials: int, variance: float) -> float:
    """SR0 = sqrt(V) * ((1 - g) * Z^-1(1 - 1/N) + g * Z^-1(1 - 1/(N e))); 0 when N = 1."""
    if n_trials <= 1:
        return 0.0
    a = _N.inv_cdf(1 - 1 / n_trials)
    b = _N.inv_cdf(1 - 1 / (n_trials * math.e))
    return math.sqrt(variance) * ((1 - EULER_GAMMA) * a + EULER_GAMMA * b)


def deflated_sharpe(active: Sequence[float], n_trials: int, trial_srs: Sequence[float], *,
                    min_months: int = 60) -> dict:
    """{dsr, sr, sr0, variance, skew, kurtosis, T, N} or {dsr: None, reason} (undecidable)."""
    x = [float(v) for v in active]
    T = len(x)
    out = {"T": T, "N": int(n_trials)}
    if T < min_months:
        return {**out, "dsr": None, "reason": f"T={T} < {min_months}"}
    m = sum(x) / T
    sd = math.sqrt(sum((v - m) ** 2 for v in x) / (T - 1))
    if sd <= 0:
        return {**out, "dsr": None, "reason": "zero variance"}
    sr = m / sd
    pop_sd = math.sqrt(sum((v - m) ** 2 for v in x) / T)
    skew = sum((v - m) ** 3 for v in x) / T / pop_sd ** 3
    kurt = sum((v - m) ** 4 for v in x) / T / pop_sd ** 4      # Pearson (non-excess)
    var = sample_variance(trial_srs)
    var = max(var if var is not None else 0.0, 1.0 / T)
    sr0 = expected_max_sr(max(1, int(n_trials)), var)
    denom = 1 - skew * sr + (kurt - 1) / 4 * sr * sr
    if denom <= 0:
        return {**out, "dsr": None, "reason": "non-positive denominator", "sr": sr}
    z = (sr - sr0) * math.sqrt(T - 1) / math.sqrt(denom)
    return {**out, "dsr": _N.cdf(z), "sr": sr, "sr0": sr0, "variance": var, "skew": skew, "kurtosis": kurt}


# ---------------------------------------------------------------- Student t

def _betacf(a: float, b: float, x: float) -> float:
    qab, qap, qam = a + b, a + 1.0, a - 1.0
    c, d = 1.0, 1.0 - qab * x / qap
    d = 1.0 / (d if abs(d) > 1e-300 else 1e-300)
    h = d
    for m in range(1, 400):
        m2 = 2 * m
        aa = m * (b - m) * x / ((qam + m2) * (a + m2))
        d = 1.0 + aa * d
        d = 1.0 / (d if abs(d) > 1e-300 else 1e-300)
        c = 1.0 + aa / c if abs(c) > 1e-300 else 1e-300
        h *= d * c
        aa = -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2))
        d = 1.0 + aa * d
        d = 1.0 / (d if abs(d) > 1e-300 else 1e-300)
        c = 1.0 + aa / c if abs(c) > 1e-300 else 1e-300
        delta = d * c
        h *= delta
        if abs(delta - 1.0) < 1e-14:
            break
    return h


def _betainc(a: float, b: float, x: float) -> float:
    if x <= 0:
        return 0.0
    if x >= 1:
        return 1.0
    lbeta = math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b)
    front = math.exp(lbeta + a * math.log(x) + b * math.log(1 - x))
    if x < (a + 1) / (a + b + 2):
        return front * _betacf(a, b, x) / a
    return 1.0 - front * _betacf(b, a, 1 - x) / b


def t_sf(t: float, df: int) -> float:
    """P(T > t) for Student t with df degrees of freedom."""
    x = df / (df + t * t)
    tail = 0.5 * _betainc(df / 2.0, 0.5, x)
    return tail if t >= 0 else 1.0 - tail


def newey_west_test(monthly: Sequence[float], *, lags: int = 3, min_months: int = 36) -> dict:
    """One-sided test of mean > 0 on a monthly series: Newey-West SE (Bartlett), t with M-1 df.
    {mean, se, t, p, M} or {p: None, reason}."""
    d = [float(v) for v in monthly]
    M = len(d)
    if M < min_months:
        return {"M": M, "p": None, "reason": f"M={M} < {min_months}"}
    m = sum(d) / M
    e = [v - m for v in d]
    s = sum(v * v for v in e) / M
    for L in range(1, min(lags, M - 1) + 1):
        w = 1 - L / (lags + 1)
        s += 2 * w * sum(e[i] * e[i - L] for i in range(L, M)) / M
    if s <= 0:
        return {"M": M, "p": None, "reason": "non-positive long-run variance", "mean": m}
    se = math.sqrt(s / M)
    t = m / se
    return {"M": M, "mean": m, "se": se, "t": t, "p": t_sf(t, M - 1)}


def max_drawdown(values: Sequence[float]) -> float:
    peak, worst = -math.inf, 0.0
    for v in values:
        peak = max(peak, v)
        if peak > 0:
            worst = min(worst, v / peak - 1)
    return -worst
