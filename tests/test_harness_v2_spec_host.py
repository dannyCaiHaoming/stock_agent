"""strategy_spec/v2 validation, plugin state rules, entry digest, and the v2 host's manage() isolation and
market_state time boundary. Design: harness-v2-core.md sections 3.2-3.4."""

from __future__ import annotations

import copy
import json
import unittest
from pathlib import Path

from product.harness.spec import SpecError
from product.harness_v2 import plugin_host as host
from product.harness_v2.runner import InProcessDecider2, RunnerError
from product.harness_v2.spec import entry_digest, scan_plugin, validate_spec

REPO = Path(__file__).resolve().parents[1]
S1A = REPO / "evals/harness/strategies/s1a_earnings_follow"


def v2_spec(**over):
    s = json.loads((S1A / "spec.json").read_text())
    pp = s["position_and_hedge_policy"]
    pp.pop("max_positions")
    pp.pop("max_per_sector")
    pp.update({"long_slots": 12, "short_slots": 0, "max_per_sector_long": 3, "max_per_sector_short": 1})
    s.update({"spec_version": "strategy_spec/v2", "sleeve": "A"})
    for k, v in over.items():
        cur = s
        parts = k.split(".")
        for p in parts[:-1]:
            cur = cur[p]
        cur[parts[-1]] = v
    return s


def v2_source():
    return (S1A / "plugin.py").read_text().replace("product.harness.api", "product.harness_v2.api")


class SpecV2(unittest.TestCase):
    def test_valid_and_v1_rules_still_apply(self):
        validate_spec(v2_spec())
        validate_spec(v2_spec(**{"exit_and_stop_geometry.max_hold_sessions": 252}))
        for bad, code in ((v2_spec(**{"exit_and_stop_geometry.max_hold_sessions": 253}), "SPEC_SCHEMA"),
                          (v2_spec(sleeve="B"), "SPEC_SLEEVE"),
                          (v2_spec(**{"position_and_hedge_policy.long_slots": 41}), "SPEC_SCHEMA"),
                          (v2_spec(**{"position_and_hedge_policy.short_slots": 2}), "SPEC_SCHEMA"),
                          (v2_spec(**{"universe_scope.etf_trades": ["XLK", "TLT"]}), "SPEC_SCHEMA"),
                          (v2_spec(**{"mechanism_hypothesis.falsifiers": ["one falsifier only"]}), "SPEC_FALSIFIERS"),
                          (v2_spec(spec_version="strategy_spec/v1"), "SPEC_SCHEMA")):
            with self.assertRaises(SpecError) as cm:
                validate_spec(bad)
            self.assertEqual(cm.exception.code, code, bad.get("sleeve"))
        validate_spec(v2_spec(**{"universe_scope.etf_trades": ["XLE", "GDX", "URA"]}))

    def test_hedge_rules(self):
        h = {"instruments": ["SPY"], "max_ratio": 0.5, "rebalance_band": 0.05}
        validate_spec(v2_spec(**{"position_and_hedge_policy.hedge": h, "position_and_hedge_policy.short_cap": 0.5}))
        with self.assertRaises(SpecError):          # two-sided base
            validate_spec(v2_spec(**{"position_and_hedge_policy.hedge": h, "position_and_hedge_policy.direction": "long_short",
                                     "position_and_hedge_policy.short_cap": 0.5}))
        with self.assertRaises(SpecError):          # band above 0.2
            validate_spec(v2_spec(**{"position_and_hedge_policy.hedge": dict(h, rebalance_band=0.25),
                                     "position_and_hedge_policy.short_cap": 0.5}))
        with self.assertRaises(SpecError):          # hedge instrument also traded
            validate_spec(v2_spec(**{"position_and_hedge_policy.hedge": h, "position_and_hedge_policy.short_cap": 0.5,
                                     "universe_scope.etf_trades": ["SPY"]}))
        c = v2_spec(**{"position_and_hedge_policy.hedge": h, "position_and_hedge_policy.short_cap": 0.5,
                       "mechanism_hypothesis.mechanism_class": "risk_regime_hedge"}, sleeve="C")
        with self.assertRaises(SpecError):          # C needs base_trial
            validate_spec(c)
        c["base_trial"] = "T0003"
        validate_spec(c)

    def test_plugin_state_rules(self):
        scan_plugin(v2_source())
        with self.assertRaises(SpecError) as cm:
            scan_plugin(v2_source() + "\nSEEN = {}\n")
        self.assertEqual(cm.exception.code, "PLUGIN_STATE")
        with self.assertRaises(SpecError):
            scan_plugin(v2_source() + "\ndef helper(x, memo=[]):\n    return x\n")
        with self.assertRaises(SpecError):
            scan_plugin(v2_source() + "\nclass Box:\n    pass\n")
        scan_plugin(v2_source() + "\nLEVELS = (1, 2)\n")
        with self.assertRaises(SpecError) as cm:                              # state on a function object
            scan_plugin(v2_source() + "\ndef keep(x):\n    keep.seen = x\n    return x\n")
        self.assertEqual(cm.exception.code, "PLUGIN_STATE")
        with self.assertRaises(SpecError):                                    # decorators
            scan_plugin(v2_source() + "\ndef deco(f):\n    return f\n@deco\ndef other(x):\n    return x\n")
        with self.assertRaises(SpecError) as cm:
            scan_plugin((S1A / "plugin.py").read_text())                     # v1 API in a v2 plugin
        self.assertEqual(cm.exception.code, "PLUGIN_IMPORT")

    def test_entry_digest_ignores_manage_and_hedge_only(self):
        base = v2_source()
        with_hedge = base + "\ndef hedge(ctx):\n    return {}\n"
        self.assertEqual(entry_digest(base), entry_digest(with_hedge))
        self.assertNotEqual(entry_digest(base), entry_digest(base.replace("reaction_threshold", "sigma_window", 1)))


MANAGE_PEEK = '''
from product.harness_v2.api import Signal, StopLevel, Exit
def candidates(ctx):
    return []
def manage(ctx, pos):
    others = [p for p in ctx.positions() if p.ticker != pos.ticker]
    seen = 0
    for v in range(3):
        if v == pos.params_version or v == 2:
            continue
        try:
            ctx.params_of(v)
            seen = seen + 1
        except KeyError:
            pass
    if others or seen:
        return Exit(reason="peeked")
    return None
'''


def view(ticker, version):
    return {"ticker": ticker, "side": "long", "shares": 10, "entry_day": "2021-01-04", "sessions_held": 3,
            "fill_price": 100.0, "stop": 95.0, "initial_stop": 95.0, "risk_per_share": 5.0, "unrealized_R": 0.0,
            "params_version": version, "mfe_R": 0.0, "mfe_close_R": 0.0, "mae_R": 0.0}


class HostIsolation(unittest.TestCase):
    def _dec(self, source):
        d = InProcessDecider2(source, {"AAA": "XLK", "BBB": "XLK"}, ["SPY"], 10)
        d.day({"t": 0, "date": "2021-01-04", "bars": {"AAA": [100, 101, 99, 100, 1e6, 1e8, None],
                                                      "BBB": [50, 51, 49, 50, 1e6, 5e7, None]},
               "universe": ["AAA", "BBB"], "shortable": [], "events": [],
               "market_state": {"day": "2021-01-04", "vix": 20.0, "themes": {"SMH": {"rs20": 0.1}}, "sectors": {}}}, None)
        return d

    def test_manage_sees_only_its_position_and_versions(self):
        d = self._dec(MANAGE_PEEK)
        params = {"0": {}, "1": {}, "2": {}}
        alone = d.decide_only({"version": 2, "params": params, "positions": [view("AAA", 0)], "manage": True,
                               "candidates": False, "hedge": False})
        with_peer = d.decide_only({"version": 2, "params": params, "positions": [view("BBB", 1), view("AAA", 0)],
                                   "manage": True, "candidates": False, "hedge": False})
        self.assertEqual(alone["manage"], {})
        self.assertEqual(with_peer["manage"], {})        # neither the peer nor its version 1 reach AAA's manage

    def test_nested_params_do_not_carry_between_callbacks(self):
        src = '''
from product.harness_v2.api import Exit
def candidates(ctx):
    return []
def manage(ctx, pos):
    marks = ctx.params["marks"]
    if len(marks) > 0:
        return Exit(reason="saw_a_previous_call")
    marks.append(1)
    return None
'''
        d = self._dec(src)
        req = {"version": 0, "params": {"0": {"marks": []}}, "positions": [view("AAA", 0), view("BBB", 0)],
               "manage": True, "candidates": False, "hedge": False}
        self.assertEqual(d.decide_only(req)["manage"], {})
        self.assertEqual(d.decide_only(req)["manage"], {})

    def test_market_state_lag_and_read_only(self):
        src = '''
from product.harness_v2.api import Signal
def candidates(ctx):
    ms = ctx.market_state()
    ms.themes["XLK"] = 1
    return []
'''
        d = self._dec(src)
        with self.assertRaises(RunnerError):
            d.decide_only({"version": 0, "params": {"0": {}}, "positions": [], "manage": False, "candidates": True,
                           "hedge": False})
        src2 = '''
from product.harness_v2.api import Signal
def candidates(ctx):
    ctx.market_state(lag=-1)
    return []
'''
        with self.assertRaises(RunnerError) as cm:
            self._dec(src2).decide_only({"version": 0, "params": {"0": {}}, "positions": [], "manage": False,
                                         "candidates": True, "hedge": False})
        self.assertIn("LEAK_ACCESS", str(cm.exception))

    def test_v2_host_store_keeps_states_by_session(self):
        store = host.HostStore2({}, ["SPY"], 5)
        for t in range(3):
            store.append({"t": t, "date": f"2021-01-0{4 + t}", "bars": {}, "universe": [], "shortable": [],
                          "events": [], "market_state": {"day": f"2021-01-0{4 + t}", "vix": 10.0 + t}})
        src = host.HostSource2(store)
        self.assertEqual(src.market_state(2, 0).vix, 12.0)
        self.assertEqual(src.market_state(2, 2).vix, 10.0)
        self.assertIsNone(src.market_state(2, 3))


if __name__ == "__main__":
    unittest.main()
