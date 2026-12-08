"""stock-data MCP server: read-only US equity data and deterministic calculations.

Run with: python -m product.mcp.server  (stdio transport)
Environment: STOCK_AGENT_DATA_DIR (default <repo>/.local/data), STOCK_AGENT_CACHE_DIR (default <repo>/.local/cache),
SEC_USER_AGENT ("app contact@email").
"""

from __future__ import annotations

from datetime import UTC, datetime
import functools
import inspect

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp_types import ToolAnnotations

from product.mcp import (calc_tools, congress_tools, context_state_tools, context_tools, data_tools, decision_ledger,
                         decision_log, decision_tools, ownership_tools, plan_ledger, reference_tools, settings)

server = MCPServer(
    name="stock-data",
    instructions=(
        "Read-only US equity research data and deterministic financial calculations. "
        "Every result carries provenance (source_id, as_of, retrieved_at). Use calculation tools for "
        "all arithmetic. `as_of` limits data to what was published by that date. No trading capability."
    ),
)

def explain_errors(fn):
    """Surface the real failure reason to the model (the SDK masks non-ToolError exceptions)."""
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except ToolError:
            raise
        except Exception as exc:  # noqa: BLE001 - every failure must be explained to the caller
            raise ToolError(f"{type(exc).__name__}: {exc}") from exc
    return wrapper


def point_in_time(fn):
    """Replay mode: default as_of to the replay date and refuse anything later."""
    signature = inspect.signature(fn)

    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        replay = settings.replay_as_of()
        if replay:
            bound = signature.bind_partial(*args, **kwargs)
            requested = bound.arguments.get("as_of")
            if not requested:
                bound.arguments["as_of"] = replay
            elif str(requested)[:10] > replay:
                raise ToolError(f"REPLAY_AS_OF_EXCEEDED: this is a replay as of {replay}; later data is not allowed")
            return fn(*bound.args, **bound.kwargs)
        return fn(*args, **kwargs)
    return wrapper


def current_only(fn):
    """Replay mode: refuse tools that only return today's data (it would leak the future)."""
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        replay = settings.replay_as_of()
        if replay:
            raise ToolError(f"NOT_POINT_IN_TIME: replay as of {replay}; this tool only returns current data. "
                            "Record it as a data gap (SOURCE_UNSUPPORTED) and continue.")
        return fn(*args, **kwargs)
    return wrapper


READ_ONLY = ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=True)
LOCAL_WRITE = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False)


@server.tool(annotations=READ_ONLY)
@explain_errors
def ping() -> dict[str, str]:
    """Health check: confirms the stock-data server is reachable."""
    return {"status": "ok", "server": "stock-data", "time": datetime.now(UTC).isoformat()}


@server.tool(annotations=READ_ONLY)
@explain_errors
@point_in_time
def get_price_history(ticker: str, start: str | None = None, end: str | None = None,
                      interval: str = "1d", as_of: str | None = None) -> dict:
    """Daily/weekly/monthly OHLCV, adjusted close, dividends and splits (Yahoo).
    Defaults to the last 365 days. Dates are YYYY-MM-DD. Max 800 rows; use 1wk/1mo for long ranges."""
    return data_tools.get_price_history(ticker, start=start, end=end, interval=interval, as_of=as_of)


@server.tool(annotations=READ_ONLY)
@explain_errors
@current_only
def get_analyst_snapshot(ticker: str) -> dict:
    """Current company profile, key statistics, analyst consensus (targets, ratings), EPS/revenue
    estimates with 7-90 day estimate trend and revisions, and next earnings date (Yahoo, current-only)."""
    return data_tools.get_analyst_snapshot(ticker)


@server.tool(annotations=READ_ONLY)
@explain_errors
@point_in_time
def get_financial_statements(ticker: str, period: str = "annual", limit: int = 5,
                             as_of: str | None = None) -> dict:
    """Standardized income statement, cash flow and balance sheet lines from SEC XBRL (as reported).
    period: annual | quarterly (quarterly derives discrete quarters from YTD filings and has a TTM block
    with eps_diluted_approx). Includes derived ebitda and free_cash_flow, lease liabilities, preferred stock
    and noncontrolling interest. Cells are strings in USD unless noted; null means not reported (not zero)."""
    return data_tools.get_financial_statements(ticker, period=period, limit=limit, as_of=as_of)


@server.tool(annotations=READ_ONLY)
@explain_errors
@point_in_time
def get_sec_concept(ticker: str, tag: str, taxonomy: str = "us-gaap", limit: int = 12,
                    as_of: str | None = None) -> dict:
    """All periods of one XBRL concept (e.g. tag='OperatingLeaseLiability'), latest version per period,
    with accession and publication time. Use for lines missing from get_financial_statements."""
    return data_tools.get_sec_concept(ticker, tag, taxonomy=taxonomy, limit=limit, as_of=as_of)


@server.tool(annotations=READ_ONLY)
@explain_errors
@point_in_time
def list_filings(ticker: str, forms: list[str] | None = None, limit: int = 20,
                 as_of: str | None = None) -> dict:
    """Recent SEC filings (accession, form, report date, acceptance time). forms e.g. ['10-K','10-Q','8-K']."""
    return data_tools.list_filings(ticker, forms=forms, limit=limit, as_of=as_of)


@server.tool(annotations=READ_ONLY)
@explain_errors
@point_in_time
def list_filing_documents(ticker: str, accession: str, as_of: str | None = None) -> dict:
    """All documents in one SEC filing: primary document and exhibits (e.g. 8-K EX-99.1 earnings press
    release). Read one with get_filing_text(accession=..., document=<file name>)."""
    return data_tools.list_filing_documents(ticker, accession, as_of=as_of)


@server.tool(annotations=READ_ONLY)
@explain_errors
@point_in_time
def get_filing_text(ticker: str, accession: str | None = None, form: str = "10-K",
                    section: str = "management_discussion", offset: int = 0, max_chars: int = 12000,
                    query: str | None = None, document: str | None = None, match_offset: int = 0,
                    as_of: str | None = None) -> dict:
    """Text of a 10-K/10-Q/8-K or one of its exhibits, or of an NT 10-K/NT 10-Q late-filing notice
    (always full_text; its Part III states why the report is late).
    section: business | risk_factors | management_discussion | full_text. Without accession, uses the
    latest filing of `form`. `document` (with accession) reads an exhibit file from list_filing_documents.
    Page with offset/next_offset. `query` returns excerpts: exact phrase first, else passages containing
    all query words; total_matches and next_match_offset allow paging; cover/TOC hits are listed last.
    Search contract terms (convertible, preferred, covenant, lease) in section=full_text."""
    return data_tools.get_filing_text(ticker, accession=accession, form=form, section=section, offset=offset,
                                      max_chars=max_chars, query=query, document=document,
                                      match_offset=match_offset, as_of=as_of)


@server.tool(annotations=READ_ONLY)
@explain_errors
@point_in_time
def get_macro_snapshot(as_of: str | None = None) -> dict:
    """US macro as of a date: 3M/2Y/10Y/30Y Treasury yields with 10Y-2Y spread (latest and 20/60/250 sessions
    earlier), CPI and core CPI YoY, unemployment, payroll changes (only months already released), the latest FOMC
    statement text, and upcoming BLS releases (current dates only). Works for historical dates."""
    return context_tools.get_macro_snapshot(as_of=as_of)


@server.tool(annotations=READ_ONLY)
@explain_errors
@point_in_time
def get_market_context(as_of: str | None = None) -> dict:
    """Market state: SPY, 11 sector ETFs, TLT, UUP, GLD, USO, HYG and VIX with last close and 5/20/60-session
    % change, plus recent market headlines. ETF values are proxies."""
    return context_tools.get_market_context(as_of=as_of)


@server.tool(annotations=READ_ONLY)
@explain_errors
@current_only
def get_peer_candidates(ticker: str) -> dict:
    """Unverified peer candidates (Yahoo related symbols; popularity-based, often noisy)."""
    return context_tools.get_peer_candidates(ticker)


@server.tool(annotations=READ_ONLY)
@explain_errors
@current_only
def get_peer_snapshot(tickers: list[str]) -> dict:
    """Side-by-side provider-reported statistics for up to 6 tickers: sector, industry, market cap, P/E,
    forward P/E, EV/revenue, EV/EBITDA, P/B, growth, margins, ROE, debt/equity, 52-week change."""
    return context_tools.get_peer_snapshot(tickers)


@server.tool(annotations=READ_ONLY)
@explain_errors
@point_in_time
def technical_stats(ticker: str, benchmark: str = "SPY", as_of: str | None = None) -> dict:
    """20/60/252-session total and relative return, annualized volatility, max drawdown, volume ratio,
    window high/low, and 50/200-day moving averages, versus a benchmark ETF. overnight_gap: {sessions, first_date,
    last_date, mean_pct, median_pct, suggested_min_band_half_width_pct, basis, note?}: mean and median of
    |open - previous close| / previous close in percent (2 places) over the last 20 completed sessions, from prices as
    traded at the cutoff; suggested_min_band_half_width_pct = 2 x mean_pct (use it as computed, do not recompute).
    With fewer than 10 such sessions the numbers are null and `note` says why."""
    return calc_tools.technical_stats(ticker, benchmark=benchmark, as_of=as_of)


@server.tool(annotations=READ_ONLY)
@explain_errors
@point_in_time
def pe_history(ticker: str, years: int = 5, as_of: str | None = None) -> dict:
    """Monthly trailing P/E from fiscal-year diluted EPS with min/median/max and current percentile."""
    return calc_tools.pe_history(ticker, years=years, as_of=as_of)


@server.tool(annotations=READ_ONLY)
@explain_errors
@point_in_time
def forward_returns(ticker: str, dates: list[str], horizons_days: list[int] | None = None,
                    benchmark: str = "SPY", as_of: str | None = None) -> dict:
    """Historical validation: what happened after given dates (e.g. past instances of a similar setup)?
    Returns total and excess return vs benchmark over N trading days (default 63/126/252) per date,
    with median excess and hit rate. Use to test whether a signal was reliable in the past."""
    return calc_tools.forward_returns(ticker, dates, horizons_days=horizons_days, benchmark=benchmark, as_of=as_of)


@server.tool(annotations=READ_ONLY)
@explain_errors
def valuation_multiples(price: str, shares_outstanding: str, valuation_date: str, financial_period: str,
                        evidence_refs: list[str], ttm_eps: str | None = None, ttm_revenue: str | None = None,
                        common_equity: str | None = None, ttm_operating_cash_flow: str | None = None,
                        ttm_capex: str | None = None, debt: str | None = None, cash: str | None = None,
                        preferred_stock: str | None = None, noncontrolling_interest: str | None = None,
                        ttm_ebitda: str | None = None, forward_eps: str | None = None,
                        forward_period: str | None = None, forward_basis: str | None = None) -> dict:
    """Market cap, trailing P/E, P/S, P/B, FCF yield, EV, EV/EBITDA and optional forward P/E.
    EV needs debt, cash, preferred_stock and noncontrolling_interest (pass '0' only if verified zero).
    forward_period: FY1|FY2|NTM; forward_basis: GAAP|ADJUSTED."""
    return calc_tools.valuation_multiples(
        price, shares_outstanding, valuation_date, financial_period, evidence_refs, ttm_eps=ttm_eps,
        ttm_revenue=ttm_revenue, common_equity=common_equity, ttm_operating_cash_flow=ttm_operating_cash_flow,
        ttm_capex=ttm_capex, debt=debt, cash=cash, preferred_stock=preferred_stock,
        noncontrolling_interest=noncontrolling_interest, ttm_ebitda=ttm_ebitda, forward_eps=forward_eps,
        forward_period=forward_period, forward_basis=forward_basis)


@server.tool(annotations=READ_ONLY)
@explain_errors
def financial_ratios(ttm_net_income: str, ending_equity: str, ending_assets: str, current_assets: str,
                     current_liabilities: str, cash_and_equivalents: str, marketable_securities: str,
                     net_receivables: str, restricted_cash: str, interest_bearing_debt: str, ttm_ebit: str,
                     ttm_operating_cash_flow: str, ttm_sbc: str, ttm_revenue: str, evidence_refs: list[str],
                     beginning_equity: str | None = None, beginning_assets: str | None = None,
                     ttm_interest_expense: str | None = None) -> dict:
    """Liquidity, leverage, return and cash-quality ratios (current/quick/cash ratio, ROE, ROA, D/E,
    interest coverage, OCF/net income, SBC/revenue). No thresholds or scores."""
    return calc_tools.financial_ratios(
        ttm_net_income, ending_equity, ending_assets, current_assets, current_liabilities, cash_and_equivalents,
        marketable_securities, net_receivables, restricted_cash, interest_bearing_debt, ttm_ebit,
        ttm_operating_cash_flow, ttm_sbc, ttm_revenue, evidence_refs, beginning_equity=beginning_equity,
        beginning_assets=beginning_assets, ttm_interest_expense=ttm_interest_expense)


@server.tool(annotations=READ_ONLY)
@explain_errors
def percent_change(earlier_value: str, later_value: str, earlier_period: str, later_period: str, unit: str,
                   evidence_refs: list[str]) -> dict:
    """Absolute and percentage change between two comparable periods (same unit)."""
    return calc_tools.percent_change(earlier_value, later_value, earlier_period, later_period, unit, evidence_refs)


@server.tool(annotations=READ_ONLY)
@explain_errors
def ratio(numerator: str, denominator: str, numerator_period: str, denominator_period: str,
          numerator_unit: str, denominator_unit: str, evidence_refs: list[str]) -> dict:
    """numerator / denominator. Both period labels must be the same string (e.g. "FQ4 FY26") and units must match."""
    return calc_tools.ratio(numerator, denominator, numerator_period, denominator_period,
                            numerator_unit, denominator_unit, evidence_refs)


@server.tool(annotations=READ_ONLY)
@explain_errors
def scenario_value(revenue: str, operating_margin: str, valuation_multiple: str, net_cash: str, shares: str,
                   period: str, assumptions: list[str], evidence_refs: list[str]) -> dict:
    """Per-share value for one explicit scenario: ((revenue x operating margin) x EV/EBIT multiple
    + net cash) / shares. State every assumption in `assumptions`."""
    return calc_tools.scenario_value(revenue, operating_margin, valuation_multiple, net_cash, shares, period,
                                     assumptions, evidence_refs)


@server.tool(annotations=READ_ONLY)
@explain_errors
@point_in_time
def get_insider_transactions(ticker: str, days: int = 180, as_of: str | None = None) -> dict:
    """Insider trades from SEC Form 4 filed in the `days` before as_of: open-market purchases and sales (who,
    role, shares, price, value, 10b5-1 plan flag) with totals; grants, option exercises and tax withholding are
    only counted. Point in time by filing acceptance time."""
    return ownership_tools.get_insider_transactions(ticker, days=days, as_of=as_of)


@server.tool(annotations=READ_ONLY)
@explain_errors
@point_in_time
def get_fund_holdings(ticker: str, as_of: str | None = None) -> dict:
    """Positions of ~18 well-known funds (Berkshire, Bridgewater, Renaissance, Pershing Square, Tiger, Coatue,
    Viking, Third Point, Duquesne, Soros, Scion, Elliott, D1, Icahn...) in this stock from their latest two
    13F-HR reports filed before as_of: shares, quarter-over-quarter change, new/exited, put/call. A fixed sample of
    managers, 45-day reporting lag, long positions only. First call per quarter can take ~2 minutes."""
    return ownership_tools.get_fund_holdings(ticker, as_of=as_of)


@server.tool(annotations=READ_ONLY)
@explain_errors
@point_in_time
def get_congress_trades(ticker: str, days: int = 365, as_of: str | None = None) -> dict:
    """U.S. House members' trades in this stock from Periodic Transaction Reports filed in the `days` before as_of:
    member, owner (self/spouse/joint/child), purchase/sale, trade date, amount range. Point in time by filing date
    (trades may be reported up to 45 days late). Senate not covered."""
    return congress_tools.get_congress_trades(ticker, days=days, as_of=as_of)


@server.tool(annotations=READ_ONLY)
@explain_errors
@point_in_time
def get_member_track_record(member: str, horizon_days: int = 252, as_of: str | None = None) -> dict:
    """Past record of one House member's disclosed trades (name substring, e.g. 'Pelosi'): hit rate and median
    excess return vs SPY over `horizon_days` sessions after each filing date, for purchases and sales, using only
    trades whose horizon ended before as_of. Use it to judge whether a member's trades in get_congress_trades
    deserve weight."""
    return congress_tools.get_member_track_record(member, horizon_days=horizon_days, as_of=as_of)


@server.tool(annotations=READ_ONLY)
@explain_errors
@point_in_time
def get_news_history(ticker: str, days: int = 30, query: str | None = None, as_of: str | None = None) -> dict:
    """English news headlines mentioning the company (GDELT) within `days` (max 90) before as_of, newest first,
    with domain and URL. Headlines only; name matching is noisy. Optional `query` replaces the default finance
    keywords, e.g. '(lawsuit OR investigation)'. Works for historical dates."""
    return context_tools.get_news_history(ticker, days=days, query=query, as_of=as_of)


@server.tool(annotations=READ_ONLY)
@explain_errors
def probability_weighted_value(values: list[str], probabilities: list[str], price: str,
                               labels: list[str] | None = None) -> dict:
    """Probability-weighted value of scenario values (e.g. from scenario_value) with subjective probabilities
    summing to 1 (or 100): weighted per-share value, expected return versus price, probability of a loss."""
    return calc_tools.probability_weighted_value(values, probabilities, price, labels)


@server.tool(annotations=READ_ONLY)
@explain_errors
@point_in_time
def get_signal_stats(signal: str, horizon_days: int = 60, as_of: str | None = None) -> dict:
    """Historical statistics of one explicit signal across the stock universe (method-card evidence): excess
    return vs sector ETF after the signal (before costs, plus an after-cost mean), hit rate, average win/loss,
    and the key comparison: mean_percentile_minus_50 = the event's mid-rank percentile within the whole
    universe's excess returns on the same entry date, minus 50 (percentile points; 0 = no better than a random
    stock that day; robust to extreme winners), with 95% cluster-bootstrap intervals by ticker and by month
    (ci95_cluster_by_ticker_pts / ci95_cluster_by_month_pts; reliable only if both exclude 0), plus by-year
    values. status: 高于对照 / 低于对照 only if both intervals exclude 0; 与对照无可靠差异; 需要验证 = too few
    events (<30). Only samples whose outcome window ended before as_of. Signal families:
    technical/fundamental trend_stage2_entry, trend_stage4_entry, ma_bull_alignment_entry,
    revenue_growth_acceleration, revenue_growth_deceleration, operating_margin_expansion,
    operating_margin_contraction (horizons 20/60/126); 8-K items as 8k_item_<code>, e.g. 8k_item_2.02,
    8k_item_5.02, 8k_item_1.01, 8k_item_2.05, 8k_item_4.02 (horizons 1/5/20/60); post-earnings drift by
    earnings-day reaction pead_strong_up, pead_up, pead_flat, pead_down, pead_strong_down, and with volume >= 2x
    pead_strong_up_high_volume, pead_strong_down_high_volume (v2: D1-open entry after the EDGAR-acceptance-based signal day,
    horizons 5/20/60); insider_buy, insider_buy_large,
    insider_buy_officer, insider_buy_cluster, insider_sell_cluster (Form 4); House member trades congress_buy,
    congress_buy_skilled, congress_buy_large, congress_buy_cluster, congress_sell (horizons 5/20/60/126/252
    for insider/congress)."""
    return reference_tools.get_signal_stats(signal, horizon_days=horizon_days, as_of=as_of)


@server.tool(annotations=READ_ONLY)
@explain_errors
@point_in_time
def get_key_moments(ticker: str, days: int = 20, as_of: str | None = None) -> dict:
    """Key chart moments for one ticker and what followed the same moments historically (probability x payoff).
    state: where the last close sits (is the last 40 sessions a tight platform, distance to the 40-day and 252-day
    extremes, trend share). recent_moments: moments detected in the last `days` sessions: platform_breakdown,
    platform_breakdown_new_low, platform_breakout, platform_breakout_new_high, failed_breakdown, failed_breakout,
    uptrend_break, downtrend_break, sharp_reversal_up, sharp_reversal_down (volatility-normalised definitions
    are returned). what_followed: for each detected moment, the pooled outcome distribution over 5/20/60 sessions
    across the universe (n, p_up, avg gain / loss, expectancy, return and sector-relative quartiles, drawdown on
    the way), next to baseline_any_day. Judge a moment by its difference from the baseline. Only outcomes known
    before as_of."""
    return reference_tools.get_key_moments(ticker, days=days, as_of=as_of)


@server.tool(annotations=READ_ONLY)
@explain_errors
@point_in_time
def get_reference_cases(method: str | None = None, as_of: str | None = None) -> dict:
    """Historical case cards (what was known then, the original judgement, what followed, why it worked or
    failed), optionally for one method card id, e.g. 'trend-stage'. Only cases whose outcome was known before
    as_of. Cases illustrate mechanisms; they are not statistics."""
    return reference_tools.get_reference_cases(method=method, as_of=as_of)


@server.tool(annotations=READ_ONLY)
@explain_errors
@point_in_time
def get_market_regime(as_of: str | None = None) -> dict:
    """Descriptive macro/market risk state known at as_of: rates (real yield, breakeven, 2y/10y, curve),
    volatility (VIX family, MOVE), credit proxies (HYG/IEF, LQD/IEF; HY OAS only since 2023-10), breadth
    (RSP/SPY, sector ETFs above 50-day average), NFCI first release. Each feature has its value, its percentile
    within panel history up to as_of, and known-at rules and lagged FRED observation dates. Not a signal: validated
    findings and limits are in evals/macro/. Requires the panel built by scripts/build-macro-panel.py."""
    return context_state_tools.get_market_regime(as_of=as_of)


@server.tool(annotations=READ_ONLY)
@explain_errors
@point_in_time
def get_short_interest(ticker: str, periods: int = 6, as_of: str | None = None) -> dict:
    """FINRA semi-monthly short interest (position snapshot, not daily short volume) for the last N periods that
    were public before as_of (usable from the trading day after publication_date): short interest, change_pct,
    days_to_cover, % of shares outstanding (with stale-denominator flag and source), split/revision flags and the
    ticker's own-history percentiles. Revised values only (no first release); non-commercial license; 106-stock
    universe."""
    return context_state_tools.get_short_interest(ticker, periods=periods, as_of=as_of)


@server.tool(annotations=READ_ONLY)
@explain_errors
@point_in_time
def get_attention_snapshot(ticker: str, days: int = 7, as_of: str | None = None) -> dict:
    """Community attention from the forward-collected moomoo archive (starts 2026-10-20): posts per covered hour
    over the last 24h and `days`, percentile vs the ticker's own short history, top co-mentioned tickers and
    keywords, CJK share, 10 most recent titles, and recent archived news headlines (first seen before as_of) when
    that archive exists. Only posts and snapshots known at as_of. Third-party content, reference only; no
    sentiment label is computed."""
    return context_state_tools.get_attention_snapshot(ticker, days=days, as_of=as_of)


@server.tool(annotations=READ_ONLY)
@explain_errors
@point_in_time
def get_estimate_change(ticker: str, period_end: str, period_kind: str, before_at: str,
                        as_of: str | None = None) -> dict:
    """Analyst EPS and revenue estimate for ONE fiscal period before vs after an event, from the forward-collected
    Yahoo estimates archive (source_id yahoo-estimates-archive). period_end = archive end_date (YYYY-MM-DD);
    period_kind = quarter | year (a quarter and a year ending the same day are separate); before_at = event time
    (ISO with timezone; a bare date = that day 00:00 New York). Rows are matched on (period_kind, end_date), never
    on the rolling 0q/+1q label, so a quarter rollover is not read as a revision. before = last observation
    retrieved before before_at, after = last one in [before_at, as_of]; only rows retrieved by as_of are used.
    Returns status (OK | NO_ARCHIVE | NO_OBSERVATION_BEFORE | NO_OBSERVATION_AFTER | PERIOD_NOT_FOUND |
    SAME_SNAPSHOT), before/after {retrieved_at, snapshot_date, period, end_date, eps_avg/low/high/analysts,
    revenue_avg/analysts, raw_content_hash}, change {eps_abs, eps_pct, revenue_abs, revenue_pct, analysts_delta}
    (null unless OK; pct in percent), gap_days, corrupt_rows_skipped, notes. The two ends are usually days apart:
    the change is a net change over that span, not proof of which news caused it. Missing or stale: state the date
    and reason, do not treat it as new evidence."""
    return context_state_tools.get_estimate_change(ticker, period_end, period_kind, before_at, as_of=as_of)


@server.tool(annotations=READ_ONLY)
@explain_errors
def implied_assumption(price: str, shares: str, net_cash: str, revenue: str, period: str,
                       evidence_refs: list[str], operating_margin: str | None = None,
                       valuation_multiple: str | None = None) -> dict:
    """Inverse of scenario_value. Give a price (current or a candidate BUY price) and exactly one of
    operating_margin or valuation_multiple; returns the EV/EBIT multiple or operating margin that
    price implies: EV = price x shares - net cash."""
    return calc_tools.implied_assumption(price, shares, net_cash, revenue, period, evidence_refs,
                                         operating_margin, valuation_multiple)


@server.tool(annotations=LOCAL_WRITE)
@explain_errors
def save_decision(ticker: str, action: str, confidence: str, horizon: str, thesis: str,
                  key_evidence: list[str], risks: list[str], invalidation: list[str], data_as_of: str,
                  report_markdown: str, price_at_decision: str | None = None,
                  no_trade_reason: str | None = None, host: str | None = None, model: str | None = None,
                  forecasts: list[dict] | None = None, expected_return_pct: str | None = None,
                  variant: str | None = None, methods: list[str] | None = None) -> dict:
    """Persist the final decision and full report to the private decision log (append-only).
    action: BUY|ADD|HOLD|REDUCE|EXIT|NO_TRADE; confidence: low|medium|high.
    price_at_decision: plain number only, e.g. "541.15" (required unless NO_TRADE).
    data_as_of: date of the data used, YYYY-MM-DD (put source details in the report, not here).
    report_markdown must use the investment-decision template "## " headings; missing sections are rejected.
    forecasts (required, also for NO_TRADE): list of {target, direction, probability, basis} for
      revenue_growth (accelerate|decelerate|flat: YoY growth in the 2nd quarter after the latest reported one
        vs YoY growth in the latest reported quarter, ±1pp),
      operating_margin (expand|contract|flat: GAAP margin in that quarter vs the same quarter a year earlier, ±0.5pp),
      relative_return_60d and relative_return_126d (outperform|underperform: next 60 / 126 sessions vs the
        sector ETF; probability is for the stated direction, 0.5 to 1; 0.5 = no edge),
      optional guidance (raise|cut|maintain|not_applicable). probability = chance the stated direction happens.
    expected_return_pct: optional; probability-weighted scenario value vs price (12-month space), e.g. "12.5".
    variant: experiment label if the task names one.
    methods: method cards used, as id@version (e.g. "trend-stage@1")."""
    return decision_log.save_decision(
        ticker, action, confidence, horizon, thesis, key_evidence, risks, invalidation, data_as_of,
        report_markdown, price_at_decision=price_at_decision, no_trade_reason=no_trade_reason,
        host=host, model=model, forecasts=forecasts, expected_return_pct=expected_return_pct, variant=variant,
        methods=methods)


@server.tool(annotations=LOCAL_WRITE)
@explain_errors
def save_group_forecasts(group: str, data_as_of: str, forecasts: list[dict], horizon_days: int = 60,
                         host: str | None = None, model: str | None = None, variant: str | None = None) -> dict:
    """Persist light direction forecasts for one peer group (direction-forecast Skill; append-only).
    forecasts: one {ticker, probability, basis} per ticker; probability = chance that the ticker's return over
    the next horizon_days sessions is above the group median (so about half should be below 0.5).
    data_as_of: YYYY-MM-DD. basis: one sentence of evidence."""
    return decision_log.save_group_forecasts(group, data_as_of, forecasts, horizon_days=horizon_days,
                                             host=host, model=model, variant=variant)


@server.tool(annotations=LOCAL_WRITE)
@explain_errors
def save_moment_review(ticker: str, moment: str, moment_date: str, primary_cause: str, summary: str,
                       items: list[dict], cause_public_by_close: bool, confidence: str, lesson: str,
                       holder_action: str, p_outperform_60d: float, other_causes: list[str] | None = None,
                       host: str | None = None, model: str | None = None) -> dict:
    """Persist a news review of one key chart moment (moment-review Skill; append-only), written without the
    outcome. primary_cause / other_causes: earnings_guidance | company_event | rumor_report | analyst_rating |
    competitor_customer | industry_peer | policy_regulation | flows_technical | macro_market | no_matching_news.
    items: list of {date YYYY-MM-DD, kind 8k|web|price, source, claim, timing
    before|same_day|after (after exactly when dated after moment_date), url?}; a cause other than
    no_matching_news needs an item dated before or on the moment day. cause_public_by_close: was the cause
    public by the moment day's close. confidence: low|medium|high. p_outperform_60d: 0.05-0.95, probability the stock beats its sector ETF over the next 60
    sessions (0.5 = no view). holder_action: ADD|HOLD|REDUCE, what a
    holder should have done at that close. lesson: one sentence a person could have used at the time; any
    description of what happened afterwards is rejected."""
    return decision_log.save_moment_review(ticker, moment, moment_date, primary_cause, summary, items,
                                           cause_public_by_close, confidence, lesson, holder_action, p_outperform_60d,
                                           other_causes=other_causes, host=host, model=model)


@server.tool(annotations=LOCAL_WRITE)
@explain_errors
def save_trade_decision(ticker: str, source: str, position_state: str, group: str, event: dict,
                        benchmark: str, action: str, cash_destination: str, p_outperform: dict,
                        review_triggers: list[str], thesis: str, report_markdown: str,
                        attribution: dict | None = None, hold_type: str | None = None,
                        prior_decision_id: str | None = None, replay_as_of: str | None = None,
                        host: str | None = None, model: str | None = None) -> dict:
    """Persist one decision-card record (decision/v2, append-only) that the forward protocol can fill and score.
    GENERATED BY THE TOOL, never pass them: schema, decision_id, decided_at, decided_at_effective, info_cutoff,
    w0, w1, horizon_days, fill_rule, code_version, report_sha256, report_path, replay. (w0/w1 come from
    position_state and action; horizon_days from group: E1 20, E0/E2 60.)
    source: scan|on_demand (scan must be held). position_state: held|not_held. group: E0|E1|E2, taken from
    classify_decision_event. event: {event_date YYYY-MM-DD; E2 also needs deviation_z; optional moment, d0,
    accession}. benchmark: sector ETF ticker or "no_sector" (not for E2). action: held ADD|HOLD|REDUCE|EXIT;
    not_held BUY|WAIT. cash_destination: cash|sector_etf (where a reduction's money goes).
    p_outperform: {baseline, case, basis}, probabilities 0-1 that the stock beats its sector ETF over
    horizon_days (0.5 allowed). attribution (required for E1/E2): {primary_cause one of earnings_guidance |
    company_event | rumor_report | analyst_rating | competitor_customer | industry_peer | policy_regulation |
    flows_technical | macro_market | no_matching_news, company_cause true|false|"unconfirmed",
    explicit_guidance_cut bool}. hold_type: no_edge|has_view, required for HOLD/WAIT and null otherwise.
    review_triggers: at least two re-decision conditions, at least one with a number (price level).
    thesis: one line. prior_decision_id: previous card of this ticker, must exist in trade_decisions.jsonl.
    replay_as_of: YYYY-MM-DD, only for historical replays (taken from STOCK_AGENT_REPLAY_AS_OF if set; must be a
    finished day); the record is then dated 23:59:59 New York that day (the same cutoff the tools use) and marked replay. report_markdown: the decision card; it
    must contain the "## " headings 结论, 概率与收益, 消息归因, 上次决策, 复核条件, 数据缺口, 来源 (missing ones are
    rejected; E0 may write 不适用 under 消息归因)."""
    # The event group decides the horizon and the event details decide B1 and the overlap score, so all of them
    # are re-derived here; the caller's copy is only checked, never stored.
    check = decision_tools.classify_decision_event(ticker, as_of=replay_as_of or settings.replay_as_of())
    given = {"group": group, "event_date": event.get("event_date") if isinstance(event, dict) else None,
             "benchmark": benchmark}
    derived = {"group": check["group"], "event_date": check["event_date"], "benchmark": check["benchmark"]}
    if given != derived:
        raise decision_log.DecisionLogError(
            f"EVENT_GROUP_MISMATCH: classify_decision_event now gives {derived}, the card says {given}. If the "
            "session close passed or a new event appeared since you classified, redo the card from step 1; do not "
            "just copy the new fields onto the old analysis")
    trusted = {"event_date": check["event_date"]}
    if check.get("e2") and check["group"] == "E2":
        trusted.update(moment=check["e2"]["moment"], deviation_z=check["e2"]["deviation_z"])
    if check.get("e1"):
        trusted.update(d0=check["e1"]["d0"], accession=check["e1"]["accession"])
    return decision_ledger.save_trade_decision(
        ticker, source, position_state, group, trusted, benchmark, action, cash_destination, p_outperform,
        review_triggers, thesis, report_markdown, attribution=attribution, hold_type=hold_type,
        prior_decision_id=prior_decision_id, replay_as_of=replay_as_of, host=host, model=model)


@server.tool(annotations=READ_ONLY)
@explain_errors
@point_in_time
def classify_decision_event(ticker: str, as_of: str | None = None, lookback_sessions: int = 3) -> dict:
    """Decision event group and the fixed horizon for a decision card (protocol v1 §2): E2 = key chart moment with
    5-session deviation vs the sector ETF |z| >= 2 -> 60 sessions; E1 = earnings 8-K (Item 2.02) whose D0 excess vs
    the sector ETF < -5% -> 20 sessions; both -> E2 (overlap); otherwise E0 -> 60 sessions. Only events in the last
    `lookback_sessions` sessions (including the as_of session) count. Returns group, horizon_days, event_date,
    benchmark ("no_sector" when unmapped: then neither E1 nor E2), e2 {moment, date, deviation_z, direction},
    e1 {accession, accepted_ny, d0, p_date, reaction_excess}, overlap, late_sessions, b1_action. The horizon is not
    yours to choose: copy group, event_date and benchmark into save_trade_decision."""
    return decision_tools.classify_decision_event(ticker, as_of=as_of, lookback_sessions=lookback_sessions)


@server.tool(annotations=READ_ONLY)
@explain_errors
@point_in_time
def earnings_follow_levels(ticker: str, as_of: str | None = None) -> dict:
    """Entry condition and invalidation level for the trade-plan earnings_follow template, with the same definition
    as phase A S1a. Finds the latest earnings 8-K (Item 2.02) whose D0 (first session reacting to it, from the EDGAR
    acceptance time) is already closed and within the last 120 sessions. Fields: reaction_excess = D0 close return
    minus the sector ETF's over the same day; qualifies = reaction_excess >= +0.05; d0_is_last_session = D0 is the
    latest completed session; entry_ref = D0 close; d0_low; sigma = stdev of the 20 daily close returns up to D0;
    stop_raw = D0 low; stop_bounded = entry_ref minus (entry_ref - D0 low) limited to [1 sigma, 4 sigma] x entry_ref;
    bound_applied = none | widened_to_1sigma | tightened_to_4sigma; hard_stop_preview = entry_ref - 2 x (entry_ref -
    stop_bounded), an estimate only (settlement uses the fill price). Only `qualifies and d0_is_last_session` fits
    the "enter at next open" condition. Also returns entry_window (before_next_open | missed_next_open |
    session_unknown), next_open_at and entry_window_source: only before_next_open lets you enter under this
    template; missed_next_open or session_unknown means the next-open entry is not available. No sector mapping or no recent earnings -> eligible=false with reason."""
    return decision_tools.earnings_follow_levels(ticker, as_of=as_of)


@server.tool(annotations=READ_ONLY)
@explain_errors
def get_prior_trade_decision(ticker: str, before: str | None = None) -> dict:
    """Latest earlier decision card for this ticker (decided strictly before `before`: YYYY-MM-DD = that day's close,
    or an ISO datetime; default now, the replay date's close in a replay). {"found": false} when none. Use it to say
    why the last card acted, which review trigger has fired, and what changes now. The earlier card is advice, not
    proof the user acted on it; the current position is whatever the user says now."""
    return decision_ledger.get_prior_trade_decision(ticker, before=before)


@server.tool(annotations=READ_ONLY)
@explain_errors
def size_trade_plan(entry_ref: float, price_invalidation: float, risk_budget: float = 300,
                    entry_high: float | None = None) -> dict:
    """Position size for a trade plan: shares = floor(risk_budget / (entry_ref - price_invalidation)), r0 = risk per
    share x shares (the budgeted loss if the stop fills exactly; a gap below it loses more). Returns
    {risk_per_share, shares, r0}. Optional entry_high (top of the entry range, >= entry_ref) also returns
    risk_per_share_at_high, risk_at_high and risk_at_high_multiple (risk if filled at entry_high vs the budget).
    Errors: INVALID_NUMBER, STOP_NOT_BELOW_ENTRY, RISK_BUDGET_TOO_SMALL, ENTRY_HIGH_BELOW_REF. save_trade_plan
    recomputes this itself; call this first to see the size before writing the card."""
    return plan_ledger.size_trade_plan(entry_ref, price_invalidation, risk_budget, entry_high=entry_high)


@server.tool(annotations=LOCAL_WRITE)
@explain_errors
def save_plan_candidate(ticker: str, outcome: str, reason: str, replay_as_of: str | None = None,
                        host: str | None = None, model: str | None = None, recheck_on: str | None = None) -> dict:
    """Record an opportunity that did NOT become a plan (every submitted opportunity must leave a record; append-only).
    outcome: wait (worth watching, not yet) | not_formed (the plan does not hold: no checkable thesis, no price
    invalidation, no abandon-facts). reason: one or two sentences. An opportunity that becomes a plan is recorded by
    save_trade_plan itself. recheck_on: YYYY-MM-DD, REQUIRED for wait (the day to look again, after today and within
    120 days; list_trade_plans shows it until a later plan or not_formed for the ticker), not allowed for not_formed.
    replay_as_of: YYYY-MM-DD, only for historical replays (taken from STOCK_AGENT_REPLAY_AS_OF
    if set; must be a finished day). GENERATED BY THE TOOL: candidate_id, created_at, created_at_effective, replay."""
    return plan_ledger.save_plan_candidate(ticker, outcome, reason,
                                           replay_as_of=replay_as_of or settings.replay_as_of(), host=host, model=model,
                                           recheck_on=recheck_on)


@server.tool(annotations=LOCAL_WRITE)
@explain_errors
def save_trade_plan(ticker: str, template: str, thesis: str, market_misread: str, catalyst: str,
                    abandon_facts: list[dict[str, str]], price_invalidation: float, entry_ref: float,
                    entry_band: list[float], hold_basis: str, review_dates: list[str], horizon_cap_days: int,
                    report_markdown: str, risk_budget: float = 300, replay_as_of: str | None = None,
                    host: str | None = None, model: str | None = None, entry_valid_sessions: int = 5) -> dict:
    """Freeze one paper trade plan (plan/v1, long common stock only, append-only; a candidate row with outcome=plan is
    written with it). GENERATED BY THE TOOL, never pass them: schema, plan_id, candidate_id, decided_at, frozen_at,
    replay, shares_planned, r0, fill_rule, stop_rule, cost_bps_per_side, code_version, model_recorded, report_path,
    report_sha256. (shares_planned = floor(risk_budget / (entry_ref - price_invalidation)), at least 1;
    r0 = (entry_ref - price_invalidation) x shares_planned and does not change with the actual fill price; the paper
    order is a LIMIT BUY with entry_band as the limit range, valid for entry_valid_sessions sessions from the first
    regular session after frozen_at. Per session: open inside [lo, hi] fills at the open; open above hi but the session
    low <= hi fills at hi; open below lo (price fell out of the band, no chasing) or above hi without touching it: no
    fill that session, try the next. If a session closes at or below the initial price_invalidation before any fill, the
    order is cancelled (cancelled_stop_before_fill). No fill in the whole window = unfilled. After the fill the stop is a
    CLOSE at or below price_invalidation (checked from the fill session's close) with exit at the next open, cost 10 bp
    per side.) entry_valid_sessions: integer 1-10, default 5.
    template: catalyst_event | earnings_follow (earnings_follow settles with a hard stop on the plan and simple_exit
    lines: fill price - 2 x (fill price - initial price_invalidation), checked on the open and the session low; the
    hold line has none). thesis: one line. market_misread, catalyst, hold_basis: text.
    abandon_facts: at least one {document, fact} (both non-empty): the checkable facts that would make you drop the
    thesis. price_invalidation: positive and below the whole entry_band. entry_ref and entry_band [lo, hi] with
    lo <= entry_ref <= hi; if nothing fills within entry_valid_sessions sessions the plan is settled as unfilled.
    risk_budget: positive, default 300 (dollars). review_dates: at least one YYYY-MM-DD later than the decision day. horizon_cap_days:
    integer 1-120 calendar days; the position is closed at the last session close on or before decision day + cap.
    Rules: at most 8 plans in progress (ACTIVE_PLAN_LIMIT) and one per ticker (ACTIVE_PLAN_EXISTS: review the old one to
    EXIT or record_plan_choice abandoned first). replay_as_of: YYYY-MM-DD, only for historical replays (taken from
    STOCK_AGENT_REPLAY_AS_OF if set; must be a finished day); the plan is then frozen at 23:59:59 New York that day and
    marked replay. report_markdown: the plan card; it must contain the "## " headings 论点, 催化剂, 放弃理由的事实,
    价格失效位与预算亏损, 持有依据与复核日, 数据缺口, 来源 (missing ones are rejected). Returns plan_id, shares_planned,
    r0, frozen_at, report_path."""
    return plan_ledger.save_trade_plan(
        ticker, template, thesis, market_misread, catalyst, abandon_facts, price_invalidation, entry_ref, entry_band,
        hold_basis, review_dates, horizon_cap_days, report_markdown, risk_budget=risk_budget,
        replay_as_of=replay_as_of or settings.replay_as_of(), host=host, model=model,
        entry_valid_sessions=entry_valid_sessions)


@server.tool(annotations=LOCAL_WRITE)
@explain_errors
def revise_trade_plan(plan_id: str, reason: str, sources: list[str | dict], changes: dict,
                      replay_as_of: str | None = None) -> dict:
    """Append a new version of an in-progress plan after a new public fact (append-only; never edits the frozen plan).
    changes may contain only price_invalidation, hold_basis, review_dates, abandon_facts (anything else, including
    r0, shares_planned, entry_ref, entry_band, thesis, is REVISION_FIELD_NOT_ALLOWED). price_invalidation only has to be
    positive: it may move up above cost to protect profit, and r0 stays the original budget, so a raised stop does not
    make R look better. The new stop applies to every session close that comes after the revision's effective time (a replay revision is
    effective at 23:59:59 New York, so from the next session; a live one made before 16:00 applies to that day's close). reason: why, tied to the fact.
    sources: at least one source (text, or {source, ...}). The plan must be in progress; the revision time must be after
    the freeze and after the previous revision; a replay plan needs replay_as_of (or the session variable), a live plan
    must not have one (PLAN_REPLAY_MISMATCH). version = number of earlier revisions + 2. Returns version and the
    current effective values."""
    return plan_ledger.revise_trade_plan(plan_id, reason, sources, changes,
                                         replay_as_of=replay_as_of or settings.replay_as_of())


@server.tool(annotations=LOCAL_WRITE)
@explain_errors
def save_plan_review(plan_id: str, thesis_verdict: str, evidence: list[dict[str, str]], action: str,
                     action_reason: str, report_markdown: str, plan_deviation: bool = False,
                     deviation_reason: str | None = None, replay_as_of: str | None = None,
                     host: str | None = None, model: str | None = None) -> dict:
    """Append one review of an in-progress plan (append-only). GENERATED BY THE TOOL: review_id, reviewed_at,
    reviewed_at_effective, report_path, report_sha256. thesis_verdict: strengthened | unchanged | weakened | broken |
    insufficient. action: HOLD | REDUCE | EXIT (REDUCE sells half the remaining shares, floor, at least 1; one share
    left: REDUCE = EXIT; EXIT sells everything at the next open). evidence: at least one {kind filing|news|price|other,
    source, published_at (ISO date or datetime), claim, original_condition (which frozen abandon-fact or thesis
    condition it bears on)}. A bare date means "some time that New York day" (00:00 to 23:59:59): it counts as already
    public only if its end is not after the review's effective time, otherwise EVIDENCE_TIME_AMBIGUOUS (give the exact
    time; a live review made the same day needs an ISO datetime), a later day is EVIDENCE_AFTER_REVIEW; it counts as
    newer than the previous review only if its start is. If thesis_verdict differs from the previous review (or from
    `unchanged` when there is none), at least one NON-price evidence item (kind filing|news|other) must be published
    after the previous review (or the plan freeze), else NEW_EVIDENCE_REQUIRED: a changed conclusion needs new public
    facts; a price move does not change the thesis conclusion, handle price in the action. plan_deviation true when the action goes
    against the frozen hold_basis or price_invalidation, then deviation_reason is required; with false it must be
    omitted. The review time must be after the plan freeze and the previous review; a replay plan needs replay_as_of
    (or the session variable) on a day after the plan day (PLAN_REPLAY_MISMATCH otherwise). report_markdown: must
    contain the "## " headings 论点复核, 价格与动作, 数据缺口, 来源. An EXIT review ends the plan's progress (the same
    ticker may then get a new plan with a new plan_id)."""
    return plan_ledger.save_plan_review(
        plan_id, thesis_verdict, evidence, action, action_reason, report_markdown, plan_deviation=plan_deviation,
        deviation_reason=deviation_reason, replay_as_of=replay_as_of or settings.replay_as_of(), host=host, model=model)


@server.tool(annotations=LOCAL_WRITE)
@explain_errors
def record_plan_choice(plan_id: str, ref_id: str, choice: str, note: str) -> dict:
    """Record what the user did with a plan or a review (append-only). ref_id: the plan_id or one of its review_ids.
    choice: followed | declined | abandoned. declined and abandoned need a non-empty note. abandoned ends the plan's
    progress (frees the ticker and a slot of the 8), is allowed only while the plan has no EXIT review, and cannot be
    repeated. Choices are counted in the funnel; they do not change the settlement. EFFECTIVE TIME: a choice is
    effective like a review: now in a live session, 23:59:59 New York on the replay date in a replay session
    (STOCK_AGENT_REPLAY_AS_OF); effective_at is generated by the tool. The session must match the plan
    (PLAN_REPLAY_MISMATCH): a replay session cannot touch a live plan nor a live session a replay plan. ref_id must
    be a review already effective at that time."""
    return plan_ledger.record_plan_choice(plan_id, ref_id, choice, note)


@server.tool(annotations=READ_ONLY)
@explain_errors
def get_trade_plan(plan_id: str, view: str = "full") -> dict:
    """Read one plan by plan_id, as of the session cutoff (live: now; replay: 23:59:59 New York on the replay date):
    records effective after the cutoff do not exist for this call (a plan frozen after it is {found: false}). The
    session must match the plan (PLAN_REPLAY_MISMATCH). view=full (default): {found, plan_id, plan (frozen record),
    revisions, current (version, price_invalidation, hold_basis, review_dates, abandon_facts after applying the
    revisions in order), reviews, choices, active, active_reason (active | abandoned | exit_review | cap_passed |
    not_yet_frozen), cap_date, report_markdown, report_integrity (ok | missing | mismatch: the report is looked up by
    id under the plan-reports directory and its sha256 checked against the frozen hash; on mismatch the text is
    withheld), position_status}. position_status is the paper position of the plan line COMPUTED BY PYTHON (use it,
    do not work it out yourself): {status (ok | price_unavailable | settle_error), as_of (last completed session it is
    computed at: live = today from 16:00 New York else yesterday; replay = the replay date), last_session, line_status
    (open | closed | pending | unfilled | expired_unfilled | not_fillable | cancelled_before_fill |
    cancelled_stop_before_fill | not_settleable), fill {filled, date, price, method, shares, valid_sessions,
    sessions_scanned}, remaining_shares (after stops / REDUCE / EXIT), last_close, last_close_date, unrealized_pnl
    ((last_close - fill price) x remaining_shares, before costs), unrealized_r (unrealized_pnl / r0), r0,
    shares_planned, stop_in_effect (the current price_invalidation, for the next close), flags, reason, basis}.
    unrealized_r is null whenever nothing is held (not filled, closed, not settleable) and `reason` says why; with
    status price_unavailable or settle_error every computed number (fill, remaining_shares, last_close,
    unrealized_pnl, unrealized_r) is null (never read it as 0); settle_error also covers any unexpected error computing
    it, with r0 / shares_planned / stop_in_effect null too -- the rest of the view is still returned. line_status
    pending with an EXIT review already saved: `reason` says the order is cancelled at the next open (nothing is
    held). It fetches prices, so it may take a few seconds. view=thesis (step one of a review, before looking at price): {found, plan_id, view, ticker, plan
    (thesis, market_misread, catalyst, abandon_facts, hold_basis, review_dates, frozen_at), cap_date, current
    (version, hold_basis, review_dates, abandon_facts), reviews (review_id, thesis_verdict, reviewed_at_effective,
    non-price evidence)}: no report text, no entry/price_invalidation/r0/shares, no action or action_reason, no
    position_status; use view=full afterwards for the price side. Other view values: VIEW_INVALID. {found: false}
    when unknown. Always read by plan_id: the same ticker can have several plans over time."""
    return plan_ledger.get_trade_plan(plan_id, view=view, position=view == "full")


@server.tool(annotations=READ_ONLY)
@explain_errors
def list_trade_plans(ticker: str | None = None, active_only: bool = True) -> dict:
    """Plan summaries without report text: {plans, count, active_count, active_max, waiting}. waiting: open wait
    records (latest opportunity record of that ticker is a wait) with reason, recheck_on and recheck_due. In progress = frozen, not
    abandoned, no EXIT review, and decision day + horizon_cap_days not passed. ticker filters the list (not
    active_count, which counts every in-progress plan of the same kind). A replay session lists replay plans only;
    otherwise only live plans are listed. The list is cut at the session cutoff like get_trade_plan: records effective
    later (revisions, reviews, choices, an abandon or EXIT) are not reflected. active_only=false also lists finished
    plans."""
    return plan_ledger.list_trade_plans(ticker=ticker, active_only=active_only)


def main() -> None:
    server.run("stdio")


if __name__ == "__main__":
    main()
