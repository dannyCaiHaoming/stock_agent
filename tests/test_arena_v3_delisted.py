"""Names delisted after the frozen inputs end (design harness-v3-mission.md §9.2): the registered rows must repeat the
frozen panel's last sessions exactly and continue it over exactly the sessions to the last one; the pinned series is
the frozen one plus those rows and nothing after; the fetch entry never requests the name; a live experiment that
starts after its last session does not offer it. No network, no model."""

from __future__ import annotations

import copy
import json
import shutil
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np

from product.arena import readiness
from product.arena_v3 import daily, delisted as dl, snapshot as sn
from product.arena_v3.store import sha256_hex
from product.harness.data import FIELDS
from tests.harness_v2_helpers import CFG2
from tests.test_arena_v3_daily import DAYS, NO_UNAVAILABLE, PANEL, Base, scripted
from tests.test_arena_v3_unavailable import load_script

REPO = Path(__file__).resolve().parents[1]

FP = "f" * 64
CAL = [f"2026-11-{d:02d}" for d in range(1, 31)]                         # a made-up calendar: every day a session
AFTER = [f"2026-12-{d:02d}" for d in range(1, 11)]


def arrays(n, base=10.0):
    c = base + np.arange(n) * 0.25
    return {"o": c - 0.1, "h": c + 0.5, "l": c - 0.5, "c": c.copy(), "adj": c * 0.5, "v": np.full(n, 1000.0),
            "div": np.zeros(n), "split": np.ones(n)}


def frozen():
    return SimpleNamespace(calendar=list(CAL), data={"GONE": arrays(30), "AAA": arrays(30, 50.0)},
                           filings={"GONE": ["2026-11-05T16:05"]})


def rows(fz, last="2026-12-04", scale=0.9):
    """25 overlap rows and the tail through `last`, adj_close on the provider's later basis (one factor off)."""
    a = fz.data["GONE"]
    out = [(CAL[i], a["o"][i], a["h"][i], a["l"][i], a["c"][i], a["adj"][i] * scale, a["v"][i], 0.0, 1.0)
           for i in range(5, 30)]
    c = float(a["c"][-1])
    for d in [x for x in AFTER if x <= last]:
        c += 1.0
        out.append((d, c - 0.1, c + 0.5, c - 0.5, c, c * 0.5 * scale, 2000.0, 0.0, 1.0))
    return [tuple(float(x) if k else x for k, x in enumerate(r)) for r in out]


def registry(fz, **kw):
    v = {"last_session": "2026-12-04", "reason": "acquired", "rows": rows(fz), "filings_202": [],
         "filings_window": ("2026-11-30", "2026-12-04")}
    return {"names": {"GONE": dict(v, **kw)}, "sha256": "r" * 64}


def verify(reg, fz, **kw):
    args = dict(pool=["GONE", "AAA", "TECH"], unavailable=["TECH"], frozen=fz, frozen_fingerprint=FP,
                registered_fingerprints={"T0006": FP, "T0005": FP},
                sessions=lambda a, b: [d for d in CAL + AFTER if a <= d <= b])
    return dl.verify(reg, **dict(args, **kw))


class Verify(unittest.TestCase):
    def refused(self, code, reg, fz, **kw):
        with self.assertRaisesRegex(dl.DelistedError, code):
            verify(reg, fz, **kw)

    def test_the_pinned_series_is_the_frozen_one_plus_the_registered_rows(self):
        fz = frozen()
        D = verify(registry(fz), fz)
        self.assertEqual((D["names"], D["registry_sha256"]), ({"GONE": "2026-12-04"}, "r" * 64))
        s = dl.series(D["pinned"]["GONE"], CAL + AFTER)
        for f in s:
            np.testing.assert_array_equal(s[f][:30], fz.data["GONE"][f])    # the frozen values themselves
        np.testing.assert_allclose(s["c"][30:34], [18.25, 19.25, 20.25, 21.25])
        np.testing.assert_allclose(s["adj"][30:34], np.array([18.25, 19.25, 20.25, 21.25]) * 0.5)   # frozen scale
        self.assertTrue(np.isnan(s["c"][34:]).all() and np.isnan(s["v"][34:]).all())
        self.assertEqual((set(s["div"][34:]), set(s["split"][34:])), ({0.0}, {1.0}))
        early = dl.series(D["pinned"]["GONE"], CAL[:10])                    # a day before the end: no later value
        np.testing.assert_array_equal(early["c"], fz.data["GONE"]["c"][:10])

    def test_eligibility_is_decided_by_the_frozen_inputs(self):
        fz = frozen()
        self.refused("DELISTED_FINGERPRINT", registry(fz), fz, registered_fingerprints={"T0006": FP, "T0005": "0" * 64})
        self.refused("DELISTED_FINGERPRINT", registry(fz), fz, frozen_fingerprint="0" * 64)
        self.refused("DELISTED_NOT_IN_POOL", registry(fz), fz, pool=["AAA"])
        self.refused("DELISTED_ALSO_UNAVAILABLE", registry(fz), fz, unavailable=["GONE"])
        fz2 = frozen()
        fz2.data["GONE"]["c"][-1] = np.nan
        self.refused("DELISTED_NOT_TRADING_AT_THE_FROZEN_END", registry(fz), fz2)

    def test_rows_that_do_not_repeat_and_continue_the_frozen_panel_are_refused(self):
        fz = frozen()
        good = rows(fz)

        def edit(k, col, x):
            r = copy.copy(good)
            r[k] = tuple(x if j == col else y for j, y in enumerate(r[k]))
            return r
        for code, rs in (("HISTORY_DIFFERS", edit(3, 4, good[3][4] + 0.01)),          # one close differs
                         ("HISTORY_DIFFERS", edit(3, 6, 999.0)),                      # one volume differs
                         ("ADJ_BASIS", edit(3, 5, good[3][5] * 1.001)),               # not one factor
                         ("SESSIONS", good[:-2] + good[-1:]),                         # a session missing in the tail
                         ("SESSIONS", good[:-1]),                                     # ends before the last session
                         ("SESSIONS", good + [("2026-12-05", 21.25, 21.25, 21.25, 21.25, 9.5, 0.0, 0.0, 1.0)]),
                         ("OVERLAP", good[10:]),                                      # 15 sessions repeated
                         ("BAR", edit(-1, 6, 0.0)),                                   # an invented zero-volume bar
                         ("BAR", edit(-1, 8, 4.0)),                                   # a split in the tail
                         ("BAR", edit(-1, 2, 1.0)),                                   # a high below the close
                         ("ROWS_ORDER", [good[1], good[0], *good[2:]])):
            with self.subTest(code):
                self.refused(code, registry(fz, rows=rs), fz)
        self.refused("DELISTED_SESSIONS", registry(fz, last_session="2026-11-30", rows=good[:25]), fz)  # not after the end
        self.refused("DELISTED_FILINGS", registry(fz, filings_202=["2026-12-07T08:00"]), fz)
        self.refused("DELISTED_FILINGS", registry(fz, filings_window=("2026-11-30", "2026-12-03")), fz)   # one day short

    def test_names_gone_by_a_start(self):
        self.assertEqual(dl.gone_by({"GONE": "2026-12-04"}, "2026-12-04"), set())      # still trades that day
        self.assertEqual(dl.gone_by({"GONE": "2026-12-04"}, "2026-12-05"), {"GONE"})

    def test_the_registry_file(self):
        reg = dl.load()
        self.assertEqual(sorted(reg["names"]), ["IRDM"])
        v = reg["names"]["IRDM"]
        self.assertEqual((v["last_session"], v["rows"][-1][0], len(v["rows"])), ("2026-12-16", "2026-12-16", 54))
        self.assertEqual(v["rows"][-2][7], 0.16)                              # the dividend of 2026-12-15
        self.assertEqual(v["filings_202"], [])                                # two 8-Ks in the window, none a 2.02

    def test_a_202_filing_in_the_index_reaches_the_panel_times(self):
        window = ("2026-11-30", "2026-12-04")
        self.assertEqual(dl.filings_202("X", [["a", "8-K", "2026-12-03T21:01:38Z", "7.01, 2.02"],
                                              ["b", "8-K/A", "2026-12-04T12:00:00Z", "8.01"]], *window), ["2026-12-03T16:01"])
        for bad in ([["a", "10-Q", "2026-12-03T21:01:38Z", "2.02"]], [["a", "8-K", "2026-12-03T21:01:38Z", "7.01"]] * 2,
                    [["a", "8-K", "2026-12-07T21:01:38Z", "7.01"]]):          # outside the window, whatever its items
            with self.assertRaisesRegex(dl.DelistedError, "DELISTED_FILINGS"):
                dl.filings_202("X", bad, *window)


class Source(unittest.TestCase):
    """Design audit r1 B1: every registered row is the raw response's own; the auditor's edits keep the dates, the bars
    and the digest of the source plausible and are still refused."""

    def setUp(self):
        base = REPO / ".local" / "runs" / "harness-tests"
        base.mkdir(parents=True, exist_ok=True)
        self.tmp = Path(tempfile.mkdtemp(dir=base))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        (self.tmp / "delisted_sources").mkdir()
        self.body = json.loads(dl.REGISTRY.read_text())
        self.irdm = self.body["names"]["IRDM"]
        self.raw = (dl.REGISTRY.parent / self.irdm["source"]["file"]).read_bytes()

    def load(self, raw=None):
        (self.tmp / self.irdm["source"]["file"]).write_bytes(raw if raw is not None else self.raw)
        (self.tmp / "delisted.json").write_text(json.dumps(self.body))
        return dl.load(self.tmp / "delisted.json")

    def test_edited_rows_are_refused(self):
        self.assertEqual(sorted(self.load()["names"]), ["IRDM"])
        good = copy.deepcopy(self.irdm)
        k = next(i for i, r in enumerate(good["rows"]) if r[0] == "2026-12-15")
        for label, col, x in (("adj_close", 5, "480.9"), ("dividend", 7, "16"), ("close", 4, "48.10"),
                              ("volume", 6, "4576301"), ("split", 8, "2")):
            with self.subTest(label):
                self.irdm.update(copy.deepcopy(good))
                self.irdm["rows"][k][col] = x
                with self.assertRaisesRegex(dl.DelistedError, "DELISTED_SOURCE: IRDM 2026-12-15"):
                    self.load()

    def test_the_neighbouring_rounding_is_refused(self):
        """Implementation audit r1 R1: a raw value near a half step is within 6e-5 of two 4-decimal values; only the
        one the data layer rounds to is the response's."""
        good = copy.deepcopy(self.irdm)
        for day, right, wrong in (("2026-12-02", "45.6907", "45.6906"), ("2026-12-11", "45.5213", "45.5212")):
            self.irdm.update(copy.deepcopy(good))
            k = next(i for i, r in enumerate(good["rows"]) if r[0] == day)
            self.assertEqual(self.irdm["rows"][k][5], right)
            self.irdm["rows"][k][5] = wrong
            with self.assertRaisesRegex(dl.DelistedError, f"DELISTED_SOURCE: IRDM {day}"):
                self.load()

    def test_two_payments_on_one_day_are_rounded_one_by_one(self):
        """Implementation audit r2 B1: the data layer rounds each payment and the panel adds them up (0.08 + 0.08);
        rounding the sum (0.1601) is not what a panel would hold."""
        raw = json.loads(self.raw)
        ev = raw["chart"]["result"][0]["events"]["dividends"]
        (k, one), = ev.items()
        ev.clear()
        ev.update({str(int(k) + s): {"amount": 0.08004, "date": int(k) + s} for s in (0, 60)})
        body = json.dumps(raw).encode()
        self.irdm["source"]["raw_content_sha256"] = sha256_hex(body)
        r = next(r for r in self.irdm["rows"] if r[0] == "2026-12-15")
        self.assertEqual((r[7], one["amount"]), ("0.16", 0.16))
        self.load(body)
        r[7] = "0.1601"
        with self.assertRaisesRegex(dl.DelistedError, "DELISTED_SOURCE: IRDM 2026-12-15"):
            self.load(body)

    def test_an_invented_last_session_is_refused(self):
        self.irdm["last_session"] = "2026-12-17"
        self.irdm["rows"].append(["2026-12-17", "48.46", "48.46", "48.46", "48.46", "48.46", "1", "0", "1"])
        with self.assertRaisesRegex(dl.DelistedError, "DELISTED_SOURCE: IRDM 2026-12-17"):
            self.load()

    def test_a_last_session_before_the_last_trade_is_refused(self):
        self.irdm["last_session"] = "2026-12-15"
        self.irdm["rows"].pop()
        with self.assertRaisesRegex(dl.DelistedError, "a traded session after 2026-12-15"):
            self.load()

    def test_other_source_bytes_are_refused(self):
        with self.assertRaisesRegex(dl.DelistedError, "DELISTED_SOURCE_BYTES"):
            self.load(self.raw.replace(b"48.459999084472656", b"48.469999084472656"))
        other = self.raw.replace(b'"symbol":"IRDM"', b'"symbol":"IRDX"')
        self.irdm["source"]["raw_content_sha256"] = sha256_hex(other)
        with self.assertRaisesRegex(dl.DelistedError, "another symbol"):
            self.load(other)


GONE, FROZEN_END, LAST = "SAB", PANEL.index[DAYS[0]] - 3, DAYS[1]            # frozen three sessions before the start


def pinned(tail_shift: float = 0.0):
    """`D` for SAB as verify() returns it: frozen through FROZEN_END, then PANEL's own rows through LAST."""
    fz = PANEL.truncated(FROZEN_END)
    a = PANEL.data[GONE]
    span = range(FROZEN_END - 24, PANEL.index[LAST] + 1)
    rs = [(PANEL.calendar[i], *(float(a[f][i]) + (tail_shift if i > FROZEN_END and f in "ohlc" else 0.0)
                                for f in ("o", "h", "l", "c", "adj", "v", "div", "split"))) for i in span]
    window = (PANEL.calendar[FROZEN_END], LAST)
    times = [x for x in PANEL.filings.get(GONE, []) if window[0] < x[:10] <= LAST]
    reg = {"names": {GONE: {"last_session": LAST, "reason": "acquired", "rows": rs, "filings_202": times,
                            "filings_window": window}}, "sha256": "r" * 64}
    return dl.verify(reg, pool=PANEL.tickers(), unavailable=[], frozen=fz, frozen_fingerprint=FP,
                     registered_fingerprints={"T0006": FP, "T0005": FP},
                     sessions=lambda x, y: [d for d in PANEL.calendar if x <= d <= y])


class Days(Base):
    """The fetch entry and the daily cycle around a name's last session."""

    def fetcher(self, D, target=DAYS[-1]):
        m, asked = load_script(), []
        full = PANEL.truncated(PANEL.index[target])

        def build(names, etfs, **kw):
            asked.append(set(names))
            keep = set(names) | full.etfs
            return daily.Panel(full.calendar, {t: a for t, a in full.data.items() if t in keep},
                               {t: s for t, s in full.sector.items() if t in keep}, set(full.etfs),
                               {t: x for t, x in full.filings.items() if t in keep}, set(full.early_closes), full.role,
                               dict(full.meta))
        pool = {t: PANEL.sector[t] for t in PANEL.tickers()}
        with mock.patch("product.arena_v2.forward.build", build), \
                mock.patch.object(m, "v2", return_value=(SimpleNamespace(bench_etfs=lambda c: sorted(PANEL.etfs)), None)):
            f = m.warmup_fetcher(CFG2, target, pool=pool, unavailable=NO_UNAVAILABLE, delisted=D)
            f(target)
        self.assertTrue(asked and all(GONE not in a and len(a) == len(pool) - 1 for a in asked))      # never requested
        return f

    def test_the_fetched_panel_holds_the_pinned_series_and_its_derived_arrays(self):
        p, n = self.fetcher(pinned())(DAYS[-1]), PANEL.index[LAST] + 1
        for f in FIELDS:
            np.testing.assert_array_equal(p.data[GONE][f][:n], PANEL.data[GONE][f][:n], f)
        self.assertTrue(np.isnan(p.data[GONE]["c"][n:]).all())
        for k in ("valid", "tr", "adv20", "hist"):                       # rebuilt for the name, not left without it
            np.testing.assert_array_equal(getattr(p, k)[GONE][:n], getattr(PANEL, k)[GONE][:n], k)
        self.assertFalse(p.valid[GONE][n:].any())
        self.assertEqual(p.filings[GONE], [x for x in PANEL.filings.get(GONE, []) if x[:10] <= LAST])
        self.assertEqual((p.sector[GONE], p.meta["registered_delisted"], p.meta["delisted_registry_sha256"]),
                         (PANEL.sector[GONE], [GONE], "r" * 64))
        self.assertNotIn(LAST, json.dumps(p.meta["registered_delisted"]))          # the date stays in the configuration

    def test_no_later_row_reaches_an_earlier_day(self):
        """Two different tails: every panel through the frozen end is the same, byte for byte."""
        a, b = self.fetcher(pinned()), self.fetcher(pinned(tail_shift=5.0))
        for i in (FROZEN_END - 5, FROZEN_END):
            d = PANEL.calendar[i]
            self.assertEqual(a(d).to_bytes(), b(d).to_bytes())
        self.assertNotEqual(a(LAST).fingerprint(), b(LAST).fingerprint())

    def test_the_cycle_through_the_last_session_equals_the_one_with_the_real_series(self):
        """Up to the last session route A's records and the accepted panel are those of the unpinned run."""
        ref = self.ctx(name="ref")
        daily.run(ref, DAYS[:2])
        c = self.ctx(name="pin", fresh_for=self.fetcher(pinned(), DAYS[1]), delisted={GONE: LAST})
        self.assertIsNone(daily.run(c, DAYS[:2])["stopped"])
        rec = lambda x: [a["record"] for a in self.ledgers(x)["days-A"]]                      # noqa: E731
        self.assertEqual(rec(c), rec(ref))
        p, q = (sn.SnapshotView(x.store, self.ledgers(x)["versions"][-1]["version"]).panel() for x in (c, ref))
        for f in FIELDS:
            np.testing.assert_array_equal(p.data[GONE][f], q.data[GONE][f], f)
        np.testing.assert_array_equal(p.tr[GONE], q.tr[GONE])

    def nodes(self):
        rows = [{"date": d, "ticker": GONE, "strategy": "S1a", "type": "x", "detected_at": f"{d}T21:00:00Z"} for d in DAYS]
        return rows, {"mode": "detected_at_only"}

    def test_a_name_leaves_the_questions_the_day_after_its_last_session(self):
        """Design audit r1 B2: one experiment runs through L-1, L and L+1; a node on the name is a question through L
        and none from L+1 on, though the panel still holds the name - by the registered date alone, also when the
        panel carries a bar after it (the day's-bar rule of §9.4 would let that one through)."""
        for name, fresh, later_bar in (("pinned", self.fetcher(pinned()), False), ("stray", None, True)):
            with self.subTest(name=name):
                c = self.ctx(name=name, delisted={GONE: LAST}, nodes_for=self.nodes,
                             **({"fresh_for": fresh} if fresh else {}))
                self.assertIsNone(daily.run(c, DAYS)["stopped"])
                asked = {}
                for v in self.ledgers(c)["versions"]:
                    view = sn.SnapshotView(c.store, v["version"])
                    asked[v["decision_day"]] = GONE in {q["ticker"] for q in view.questions()}
                self.assertEqual(bool(view.panel().valid[GONE][-1]), later_bar)
                self.assertEqual(asked, {DAYS[0]: True, DAYS[1]: True, DAYS[2]: False, DAYS[3]: False})

    def test_the_missing_share_no_longer_counts_the_name(self):
        """Design audit r1 B3: the name in the previous day's list (rightly on its last session, or from an invented
        bar in another experiment) is not an ordinary missing bar; at the edge of 1% it would stop the day."""
        others = [t for t in readiness.snapshot(PANEL, PANEL.index[DAYS[1]]) if t != GONE]
        k = int(readiness.MAX_MISSING * len(others)) + 1
        i = PANEL.index[DAYS[2]]
        f = self.fetcher(pinned())

        def fresh(n):
            def g(d):
                p = f(d)
                if d == DAYS[2]:
                    for t in others[-n:] if n else []:
                        p.data[t]["o"][i] = p.data[t]["c"][i] = np.nan
                return p
            return g
        for n, stopped in ((k - 1, False), (k, True)):
            c = self.ctx(name=f"share{n}", fresh_for=fresh(n), delisted={GONE: LAST})
            with mock.patch.object(readiness, "check", wraps=readiness.check) as chk:
                out = daily.run(c, DAYS[:3])
            self.assertEqual(bool(out["stopped"]), stopped, out["stopped"])
            self.assertIn(GONE, chk.call_args_list[1].args[2])                    # still counted on its last session
            self.assertNotIn(GONE, chk.call_args_list[2].args[2])

    def test_a_position_across_the_last_session_still_stops(self):
        """No settlement is assumed: held into L+1, the missing bar stops the cycle as before."""
        c = self.ctx(strategy=scripted([(DAYS[0], GONE)]), fresh_for=self.fetcher(pinned()), delisted={GONE: LAST})
        out = daily.run(c, DAYS)
        self.assertIn(f"MUST_NAME_BAR_MISSING: {GONE}", out["stopped"])
        self.assertEqual(len(self.ledgers(c)["versions"]), 2)

    def test_an_order_across_the_last_session_still_stops(self):
        """Implementation audit r1 A4: route A's order queued on the last session, or a name route B has queued: the
        name has left the questions, its missing bar still stops the cycle."""
        f = self.fetcher(pinned())
        c = self.ctx(name="order", strategy=scripted([(LAST, GONE)]), fresh_for=f, delisted={GONE: LAST})
        out = daily.run(c, DAYS)
        self.assertIn(GONE, {o["ticker"] for o in self.ledgers(c)["days-A"][-1]["record"]["pending"]})
        self.assertIn(f"MUST_NAME_BAR_MISSING: {GONE}", out["stopped"])
        b = self.ctx(name="route-b", fresh_for=f, delisted={GONE: LAST}, other_names=lambda d: ({GONE}, set()))
        self.assertIn(f"MUST_NAME_BAR_MISSING: {GONE}", daily.run(b, DAYS)["stopped"])
        self.assertEqual([len(self.ledgers(x)["versions"]) for x in (c, b)], [2, 2])

    def test_a_live_baseline_drops_the_names_gone_by_its_start(self):
        """Design audit r1 B3, at the entry: whatever bar another experiment holds for the name, a live experiment
        starting after its last session binds the same readiness names; one starting on that session keeps it."""
        m = load_script()
        prov = {"panel_fingerprint": FP, "params_table_sha256": "t", "selection": {}}
        strat = SimpleNamespace(spec_sha256="s", plugin_sha256="p", params={}, schedule={}, provenance=prov)
        g1 = SimpleNamespace(dev_pool=lambda: {"AAA": "XLK", "GONE": "XLK", "TECH": "XLV"})
        g2 = SimpleNamespace(load_config=lambda: CFG2, impl_sha=lambda: "i")
        for start, want in (("2026-12-16", {"TECH"}), ("2026-12-17", {"TECH", "GONE"})):
            with mock.patch.object(m, "v2", return_value=(g1, g2)), \
                    mock.patch.object(m, "REGISTERED_POOL_SIZE", 3), \
                    mock.patch.object(m, "forward_strategies", return_value={"T0006": strat, "T0005": strat}), \
                    mock.patch.object(m, "registered_unavailable", return_value={
                        "names": ["TECH"], "reasons": {"TECH": "r"}, "registry_sha256": "u" * 64}), \
                    mock.patch.object(m, "registered_delisted", return_value={
                        "names": {"GONE": "2026-12-16"}, "registry_sha256": "d" * 64, "pinned": {},
                        "frozen": SimpleNamespace(meta={}), "frozen_fingerprint": FP}), \
                    mock.patch.object(m, "live_baseline", return_value=(["AAA"], {"experiment": "x"})) as base:
                ident = m.live_identity(SimpleNamespace(start=start, baseline_experiment="x", reserve=5.0, minutes=90.0,
                                                        stand_in=True))
            self.assertEqual(set(base.call_args.kwargs["drop"]), want, start)
            self.assertEqual(ident["config"]["delisted"], {"names": {"GONE": "2026-12-16"}, "registry_sha256": "d" * 64})
            self.assertEqual(sorted(ident["effective_pool"]), ["AAA", "GONE"])      # the panel's names, whatever the day

    def test_the_mission_stock_set_by_day(self):
        m = load_script()
        ident = {"effective_pool": {GONE: "XLK", "AAA": "XLK"}, "delisted": {"names": {GONE: LAST}}}
        self.assertEqual([GONE in m.mission_universe(ident, d)["stocks"] for d in DAYS], [True, True, False, False])


UN = {"names": ["TECH"], "reasons": {"TECH": "r"}, "registry_sha256": "u" * 64}


class FrozenBasis(Base):
    """Design §9.4: the rehearsal's days are the frozen inputs themselves; a downloaded name on another price basis
    keeps the frozen series and has no bar after it."""

    def frozen(self, end=FROZEN_END, **missing):
        fz = PANEL.truncated(end)
        fz.meta = dict(fz.meta, missing_prices=dict(missing))
        return {"names": {}, "registry_sha256": "d" * 64, "pinned": {}, "frozen": fz, "frozen_fingerprint": FP}

    def test_a_rehearsal_day_is_the_frozen_panel_cut_at_that_day(self):
        m, end = load_script(), PANEL.index[DAYS[-1]]
        de = self.frozen(end, TECH="NO_PRICE_ROWS")
        with mock.patch("product.arena_v2.forward.build", side_effect=AssertionError("a download")):
            f = m.rehearsal_panels(DAYS[-1], unavailable=UN, delisted=de)
            for d in DAYS:
                got, want = f(d), PANEL.truncated(PANEL.index[d])
                self.assertEqual((got.calendar, got.sector, got.etfs, got.filings, got.early_closes),
                                 (want.calendar, want.sector, want.etfs, want.filings, want.early_closes))
                for t in want.data:
                    for k in FIELDS:
                        np.testing.assert_array_equal(got.data[t][k], want.data[t][k])
                self.assertEqual(got.meta["missing_prices"], {})                     # TECH is registered
        self.assertEqual((got.meta["panel_source"], got.meta["frozen_fingerprint"]), ("frozen inputs", FP))
        with self.assertRaisesRegex(SystemExit, "REHEARSAL_BEYOND_THE_FROZEN_INPUTS"):
            m.rehearsal_panels("2026-12-01", unavailable=UN, delisted=de)
        other = m.rehearsal_panels(DAYS[-1], unavailable=UN, delisted=self.frozen(end, SAB="NO_PRICE_ROWS"))
        self.assertEqual(daily.fetch_problems(other(DAYS[0])), ["PRICES_FETCH_FAILED: 1 (SAB)"])   # not registered

    def test_the_identity_names_the_source_its_missing_record_and_the_shared_program(self):
        """Audit r1 A3: the frozen inputs' own record of missing prices and the shared day-cycle modules decide a day,
        so a change of either is another experiment."""
        m = load_script()
        self.assertEqual(m.panel_source("frozen inputs", self.frozen(TECH="NO_PRICE_ROWS")),
                         {"source": "frozen inputs", "frozen_fingerprint": FP,
                          "frozen_missing": {"prices": ["TECH"], "filings": []}})
        real, before = Path.read_bytes, m.code_digest()
        self.assertEqual(m.code_digest(), before)
        for f in ("product/arena_v2/tape.py", "product/arena/readiness.py", "product/arena_v3/mission/visible.py"):
            with mock.patch.object(Path, "read_bytes", lambda p, f=f: real(p) + (b"#" if p.as_posix().endswith(f) else b"")):
                self.assertNotEqual(m.code_digest(), before, f)

    def test_only_the_rehearsal_reads_the_frozen_panel(self):
        """Through the real entry: a rehearsal hands the cycle frozen panels and downloads nothing, a warm-up downloads."""
        import contextlib
        m, de = load_script(), self.frozen(PANEL.index[DAYS[-1]])

        class Built(Exception):
            pass
        seen = []
        ident = {"cfg": dict(CFG2), "strategies": {}, "route_version": "rv", "pool": {"SAB": "XLK"},
                 "effective_pool": {"SAB": "XLK"}, "unavailable": UN, "delisted": de, "baseline": None, "config": {},
                 "config_sha": "c" * 64, "experiment": "v3-x"}

        def run(ctx, days):
            seen.append(ctx.fresh_for(DAYS[0]))
            raise Built
        with mock.patch.object(m, "route_a_identity", return_value=ident), \
                mock.patch.object(m, "V3", self.tmp / "v3"), mock.patch.object(m, "RUNS", self.tmp), \
                mock.patch.object(m, "installed_run_cache", contextlib.nullcontext), \
                mock.patch("product.arena.clock.sessions", return_value=(DAYS, set())), \
                mock.patch("product.arena_v3.daily.run", run), \
                mock.patch("product.arena_v2.forward.build", side_effect=ConnectionError("asked the provider")):
            with self.assertRaises(Built):
                m.route_a_experiment(DAYS[0], DAYS[-1], "rehearsal")
            with self.assertRaisesRegex(ConnectionError, "asked the provider"):
                m.route_a_experiment(DAYS[0], DAYS[-1], "warmup")
        self.assertEqual(seen[0].calendar[-1], DAYS[0])
        np.testing.assert_array_equal(seen[0].data["SAB"]["c"], PANEL.data["SAB"]["c"][:seen[0].T])

    def fetched(self, change):
        m = load_script()
        full = PANEL.truncated(PANEL.index[DAYS[-1]])
        full.data = {t: {k: x.copy() for k, x in a.items()} for t, a in full.data.items()}
        change(full.data)
        with mock.patch("product.arena_v2.forward.build", return_value=full), \
                mock.patch.object(m, "v2", return_value=(SimpleNamespace(bench_etfs=lambda c: sorted(PANEL.etfs)), None)):
            f = m.warmup_fetcher(CFG2, DAYS[-1], pool={t: PANEL.sector[t] for t in PANEL.tickers()},
                                 unavailable=NO_UNAVAILABLE, delisted=self.frozen())
            return f, f(DAYS[-1])

    @staticmethod
    def scale(a, upto, k=1.118):
        """IP's case: every session before the corporate action multiplied up, volume divided, returns unchanged."""
        for x in ("o", "h", "l", "c", "adj"):
            a[x][:upto] = a[x][:upto] * k
        a["v"][:upto] = a["v"][:upto] / k

    def test_a_name_on_another_basis_keeps_the_frozen_series_and_no_later_bar(self):
        f, p = self.fetched(lambda data: self.scale(data["SAB"], FROZEN_END + 3))
        n = FROZEN_END + 1
        self.assertEqual(f.shifted, ["SAB"])
        for k in FIELDS:
            np.testing.assert_array_equal(p.data["SAB"][k][:n], PANEL.data["SAB"][k][:n], k)
        self.assertTrue(np.isnan(p.data["SAB"]["c"][n:]).all() and not p.valid["SAB"][n:].any())   # derived arrays too
        np.testing.assert_array_equal(p.data["SAC"]["c"], PANEL.data["SAC"]["c"][:p.T])
        self.assertNotIn("SAB", json.dumps(p.meta))

    def test_one_revised_bar_or_none_changes_nothing(self):
        def one(data):
            data["SAB"]["c"][FROZEN_END - 1] *= 1.118
        for change in (one, lambda data: None):
            f, p = self.fetched(change)
            self.assertEqual(f.shifted, [])
            self.assertTrue(np.isfinite(p.data["SAB"]["c"][-1]))

    def test_a_required_etf_on_another_basis_is_not_ready(self):
        f, _ = self.fetched(lambda data: self.scale(data["SPY"], FROZEN_END + 3))
        self.assertEqual(f.shifted, ["SPY"])
        out = daily.run(self.ctx(fresh_for=f), DAYS[:1])
        self.assertIn("SPY", out["stopped"])

    def test_another_calendar_is_refused(self):
        m, p = load_script(), PANEL.truncated(PANEL.index[DAYS[-1]])
        fz = SimpleNamespace(calendar=["2000-01-03", *PANEL.calendar[1:FROZEN_END]], data={})
        with self.assertRaisesRegex(SystemExit, "FROZEN_CALENDAR_DIFFERS"):
            m.frozen_basis(p, fz)


if __name__ == "__main__":
    unittest.main()
