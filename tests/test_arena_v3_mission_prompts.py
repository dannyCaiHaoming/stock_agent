"""Prompts and method sections (design harness-v3-mission.md §6; second-round A7)."""

from __future__ import annotations

import hashlib
import json
import unittest

from product.arena_v3.mission import prompts


class Prompts(unittest.TestCase):
    def test_c_and_d_differ_only_in_the_method_section(self):
        self.assertTrue(prompts.diff_only_in_method("C", "D"))
        self.assertTrue(prompts.diff_only_in_method("B", "C"))
        c, d = prompts.render("C"), prompts.render("D")
        self.assertNotEqual(c["registration"]["sha256"], d["registration"]["sha256"])
        self.assertEqual(c["registration"]["template_sha256"], d["registration"]["template_sha256"])

    def test_c_sources_match_the_skill_files(self):
        src = json.loads((prompts.ROOT / "sources_C.json").read_text())
        from pathlib import Path
        repo = Path(prompts.__file__).resolve().parents[3]
        for s in src["sources"]:
            self.assertEqual(hashlib.sha256((repo / s["path"]).read_bytes()).hexdigest(), s["sha256"], s["skill"])
            self.assertTrue(s["selected"] and s["removed"] is not None)

    def test_methods_carry_no_unavailable_instructions(self):
        banned = ("get_signal_stats", "get_reference_cases", "product/references", "方法卡", "save_decision",
                  "子 Agent", "Skill", "get_analyst_snapshot", "get_key_moments", "get_market_regime",
                  "get_short_interest", "get_attention_snapshot", "pe_history", "get_peer_candidates",
                  "get_peer_snapshot", "get_macro_snapshot", "get_market_context", "trader-playbooks", "Read",
                  "evals/", "forward_returns")
        for route in ("B", "C", "D"):
            text = (prompts.ROOT / f"method_{route}.md").read_text()
            for word in banned:
                if word == "Skill" and route == "C":
                    text_c = text.replace("研究 Skill", "")              # the provenance line names its source
                    self.assertNotIn(word, text_c, route)
                    continue
                self.assertNotIn(word, text, f"{route}: {word}")

    def test_d_adds_no_preferences(self):
        d = (prompts.ROOT / "method_D.md").read_text()
        self.assertLess(len(d), 400)
        for word in ("优先", "先", "风险偏好", "保守", "激进", "不要"):
            self.assertNotIn(word, d)

    def test_the_path_format_and_the_metrics_are_told(self):
        """First real sessions: nothing told the model how a path is written, nor which metrics a screen takes."""
        import re
        from product.arena_v3.mission import tools
        text = (prompts.ROOT / "common.md").read_text()
        for m in tools.SCREEN_METRICS:
            self.assertIn(f"`{m}`", text)
        part = text[text.index("- `path` 是以"):text.index("`inputs_read`")]
        examples = re.findall(r"`(/[^`]+)`", part)
        self.assertGreaterEqual(len(examples), 8)
        for wrong in ("rows[24][4]", "result.rows.24.4"):
            self.assertIn(wrong, part)

    def test_one_placeholder(self):
        bad = prompts.ROOT / "common.md"
        self.assertEqual(bad.read_text().count(prompts.PLACEHOLDER), 1)


if __name__ == "__main__":
    unittest.main()
