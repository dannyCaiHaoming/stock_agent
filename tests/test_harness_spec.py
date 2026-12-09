"""strategy_spec/v1 and plugin scan: the S1a baseline passes; indicator soup, over-budget and mechanism-free specs fail
with their own error codes. Design: harness-core.md section 3.2."""

from __future__ import annotations

import copy
import json
import unittest
from pathlib import Path

from product.harness.spec import SpecError, grid_combos, scan_plugin, soup_hits, validate_spec, validate_strategy

S1A = Path("evals/harness/strategies/s1a_earnings_follow")


def s1a_spec() -> dict:
    return json.loads((S1A / "spec.json").read_text())


class Baseline(unittest.TestCase):
    def test_s1a_is_valid_and_has_one_combination(self):
        spec, _ = validate_strategy(S1A)
        self.assertEqual(len(grid_combos(spec)), 1)
        self.assertEqual(grid_combos(spec)[0]["reaction_threshold"], 0.05)

    def test_schema_keys_are_not_matched_as_words(self):
        self.assertEqual(soup_hits("version spec_version reversion stochastic_process"), ["stochastic"])
        self.assertEqual(soup_hits("crossover cross_section"), [])
        self.assertEqual(soup_hits("ema_cross of prices"), ["ema cross"])


class Rejections(unittest.TestCase):
    def code(self, spec=None, source=None) -> str:
        with self.assertRaises(SpecError) as ctx:
            if spec is not None:
                validate_spec(spec)
            if source is not None:
                scan_plugin(source)
        return ctx.exception.code

    def test_indicator_strategy_renamed_only_is_rejected(self):
        spec = s1a_spec()
        spec["signal_inputs"] = [{"name": "rsi_14_oversold", "definition": "14-day RSI below 30",
                                  "mechanism_link": "oversold stocks mean-revert"}]
        self.assertEqual(self.code(spec=spec), "SPEC_INDICATOR_SOUP")
        spec = s1a_spec()
        spec["mechanism_hypothesis"]["mechanism"] = ("Buy when the MACD line crosses above the signal line and the "
                                                     "golden cross of the 50 and 200 day averages confirms the trend.")
        self.assertEqual(self.code(spec=spec), "SPEC_INDICATOR_SOUP")
        src = "from product.harness.api import Signal\n\ndef candidates(ctx):\n    macd_value = 0\n    return []\n"
        self.assertEqual(self.code(source=src), "PLUGIN_FORBIDDEN_NAME")

    def test_over_budget(self):
        spec = s1a_spec()
        spec["param_budget"]["free_params"] = {f"p{i}": {"grid": [1, 2]} for i in range(4)}
        self.assertEqual(self.code(spec=spec), "SPEC_PARAM_BUDGET")
        spec = s1a_spec()
        spec["param_budget"]["free_params"] = {"a": {"grid": [1, 2, 3, 4]}, "b": {"grid": [1, 2, 3, 4]},
                                               "c": {"grid": [1, 2, 3, 4]}}
        self.assertEqual(self.code(spec=spec), "SPEC_PARAM_BUDGET")       # 64 combinations > 27

    def test_mechanism_and_falsifiers_required(self):
        spec = s1a_spec()
        del spec["mechanism_hypothesis"]
        self.assertEqual(self.code(spec=spec), "SPEC_MECHANISM_MISSING")
        spec = s1a_spec()
        spec["mechanism_hypothesis"]["mechanism"] = "momentum"
        self.assertEqual(self.code(spec=spec), "SPEC_MECHANISM_MISSING")
        spec = s1a_spec()
        spec["mechanism_hypothesis"]["falsifiers"] = ["it stops working"]
        self.assertEqual(self.code(spec=spec), "SPEC_FALSIFIERS")

    def test_llm_hook_filter_rejected(self):
        spec = s1a_spec()
        spec["llm_hook"] = {"mode": "filter"}
        self.assertEqual(self.code(spec=spec), "SPEC_LLM_HOOK")

    def test_non_finite_numbers_rejected(self):
        spec = json.loads(Path("evals/harness/strategies/s1a_earnings_follow/spec.json").read_text())
        for path, value in ((("position_and_hedge_policy", "risk_per_trade"), float("nan")),
                            (("position_and_hedge_policy", "max_position_weight"), float("inf")),
                            (("position_and_hedge_policy", "net_range"), [True, 1.0])):
            with self.subTest(path=path):
                bad = copy.deepcopy(spec)
                bad[path[0]][path[1]] = value
                self.assertEqual(self.code(spec=bad), "SPEC_SCHEMA")

    def test_plugin_rules(self):
        head = "from product.harness.api import Signal\n\n"
        cases = [
            ("PLUGIN_IMPORT", head + "import os\n\ndef candidates(ctx):\n    return []\n"),
            ("PLUGIN_IMPORT", head + "from product.mcp import data_tools\n\ndef candidates(ctx):\n    return []\n"),
            ("PLUGIN_IO", head + "def candidates(ctx):\n    print(ctx.day)\n    return []\n"),
            ("PLUGIN_MAGIC_NUMBER", head + "def candidates(ctx):\n    x = 0.07\n    return []\n"),
            ("PLUGIN_TICKER_LITERAL", head + "def candidates(ctx):\n    names = ['NVDA']\n    return []\n"),
        ]
        for code, src in cases:
            with self.subTest(code=code):
                self.assertEqual(self.code(source=src), code)
        for src in (head + "def candidates(ctx):\n    return ctx._source\n",
                    head + "def candidates(ctx):\n    return getattr(ctx, 'params')\n",
                    head + "def candidates(ctx):\n    return open('x')\n",
                    # Gemini implementation audit A: routes from a whitelisted module to the interpreter
                    "import dataclasses\n" + head + "M = dataclasses.sys.modules\ndef candidates(ctx):\n    return []\n",
                    head + "def candidates(ctx):\n    t = b'NVDA'.decode()\n    return []\n",
                    head + "def candidates(ctx):\n    x = 3.14j.imag\n    return []\n",
                    "import numpy as np\n" + head + "def candidates(ctx):\n    return np.load('x')\n"):
            with self.subTest(src=src):
                self.assertEqual(self.code(source=src), "PLUGIN_IO")
        # Gemini confirmation advisory 2: the imported name is the same route as the attribute
        for line in ("from dataclasses import sys as s\n", "from numpy import load as ld\n",
                     "from numpy import ctypeslib\n", "from math import *\n", "from typing import _alias\n"):
            with self.subTest(line=line):
                self.assertEqual(self.code(source=line + head + "def candidates(ctx):\n    return []\n"),
                                 "PLUGIN_IMPORT")


if __name__ == "__main__":
    unittest.main()
