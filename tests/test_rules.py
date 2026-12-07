"""Tests for rule-based labels and news filters. Synthetic inputs only."""
import json
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
from build_digest import classify  # noqa: E402
import fetch_news  # noqa: E402

CFG = json.loads((ROOT / "config" / "keywords.json").read_text())
LABELS = {"up": "up", "flat": "flat", "down": "down"}


class TestSignals(unittest.TestCase):
    def test_flat_band_inclusive(self):
        self.assertEqual(classify(2.0, 2.0, LABELS), "flat")
        self.assertEqual(classify(-2.0, 2.0, LABELS), "flat")
        self.assertEqual(classify(2.1, 2.0, LABELS), "up")
        self.assertEqual(classify(-2.1, 2.0, LABELS), "down")
        self.assertIsNone(classify(None, 2.0, LABELS))


class TestNewsFilters(unittest.TestCase):
    def keep(self, headline, source="Test"):
        return fetch_news.make_filter(CFG)({"source": source, "headline": headline, "tags": ["competitors"]})

    def test_zacks_template_dropped(self):
        self.assertFalse(self.keep("Strata Critical Medical, Inc. (SRTA) Upgraded to Buy: What Does It Mean for the Stock?"))
        self.assertFalse(self.keep("TransMedics (TMDX) Downgraded to Strong Sell"))

    def test_broker_actions_kept(self):
        self.assertTrue(self.keep("Needham reiterates Buy on TransMedics stock, names new CFO"))
        self.assertTrue(self.keep("Weekly Recap: TMDX CFO appointment and TD Cowen $120 target"))

    def test_other_company_analyst_dropped(self):
        self.assertFalse(self.keep("Danske Bank cuts target price for Xvivo Perfusion"))

    def test_unos_case_sensitive_and_sardinia_and_blade(self):
        self.assertFalse(self.keep("Metrovacesa registra unos ingresos de 465 millones de euros"))
        self.assertTrue(self.keep("UNOS reports record transplant year"))
        self.assertFalse(self.keep("Sardinia: New multi-organ donation at the Polyclinic"))
        self.assertFalse(self.keep("Blade Air Mobility passenger count rises 10 percent"))

    def test_digest_angle_word_start(self):
        angle = [re.compile(r"\b" + re.escape(a), re.I) for a in CFG["digest"]["angle_terms"]]
        self.assertFalse(any(a.search("Egypt death-row organ proposal sparks debate") for a in angle))
        self.assertTrue(any(a.search("OPO decertified by CMS") for a in angle))


class TestDigestHeadlines(unittest.TestCase):
    def pick(self, items, sec=None):
        from datetime import datetime, timezone
        from build_digest import news_block
        now = datetime(2026, 10, 9, 12, tzinfo=timezone.utc)
        news = {"items": items, "groups": [{"id": "strata", "label": "Strata"}, {"id": "competitors", "label": "Comp"}]}
        return news_block(news, now, sec)

    def item(self, h, d, tags=("competitors",)):
        return {"headline": h, "source": "Test", "date": f"{d}T12:00:00+00:00", "url": f"u/{h}", "tags": list(tags)}

    def test_none_when_fewer_than_two(self):
        r = self.pick([self.item("TransMedics expands transplant logistics", "2026-10-08")])
        self.assertEqual(r["top_headlines"], [])
        self.assertEqual(r["none_text"], "No major news this week")

    def test_housekeeping_opinion_and_stale_results_skipped(self):
        sec = {"filings": [{"form": "8-K", "items": "2.02,9.01", "filed": "2026-08-04"}]}
        items = [self.item("Nomination Committee of XVIVO Perfusion AB", "2026-10-08"),
                 self.item("Opinion: OPO reform is overdue", "2026-10-08", ("competitors", "opinion")),
                 self.item("Strata Critical Medical Q2 Results: revenue rises 60%", "2026-09-28", ("strata",)),
                 self.item("TransMedics expands transplant logistics", "2026-10-08"),
                 self.item("Paragonix wins FDA clearance for perfusion device", "2026-10-07")]
        heads = [h["headline"] for h in self.pick(items, sec)["top_headlines"]]
        self.assertEqual(heads, ["TransMedics expands transplant logistics", "Paragonix wins FDA clearance for perfusion device"])



class FixedRng:
    """Deterministic stand-in for random: uniform(a, b) always returns the lower bound."""
    def uniform(self, a, b):
        return a


class TestNewsRetry(unittest.TestCase):
    def _err(self, code):
        import urllib.error
        return urllib.error.HTTPError("https://news.google.com/rss", code, "x", {}, None)

    def test_retries_503_then_succeeds(self):
        import io
        from unittest import mock
        calls, slept = [], []

        def fake_open(req, timeout):
            calls.append(1)
            if len(calls) < 3:
                raise self._err(503)
            return io.BytesIO(b"<rss/>")
        with mock.patch("urllib.request.urlopen", fake_open):
            out = fetch_news.get_with_retry("req", waits=(10, 30, 90), sleep=slept.append, rng=FixedRng())
        self.assertEqual(out, b"<rss/>")
        lo = fetch_news.JITTER[0]
        self.assertEqual((len(calls), slept), (3, [10 * lo, 30 * lo]))

    def test_jitter_stays_in_range(self):
        import random
        rng = random.Random(7)
        for base in (10, 30, 90):
            for _ in range(50):
                w = fetch_news.jittered(base, rng)
                self.assertGreaterEqual(w, round(base * fetch_news.JITTER[0], 1))
                self.assertLessEqual(w, round(base * fetch_news.JITTER[1], 1))

    def test_429_retried_404_not(self):
        from unittest import mock
        seen = []

        def fake_open(req, timeout):
            seen.append(1)
            raise self._err(404)
        with mock.patch("urllib.request.urlopen", fake_open):
            with self.assertRaises(Exception):
                fetch_news.get_with_retry("req", waits=(1,), sleep=lambda s: None, rng=FixedRng())
        self.assertEqual(len(seen), 1)

    def test_gives_up_after_all_waits(self):
        from unittest import mock
        seen = []

        def fake_open(req, timeout):
            seen.append(1)
            raise self._err(503)
        with mock.patch("urllib.request.urlopen", fake_open):
            with self.assertRaises(Exception):
                fetch_news.get_with_retry("req", waits=(1, 2, 3), sleep=lambda s: None, rng=FixedRng())
        self.assertEqual(len(seen), 4)  # first try + 3 retries

    def test_rss_request_uses_browser_user_agent(self):
        from unittest import mock
        captured = {}

        def fake_get(req, *a, **k):
            captured["ua"] = req.get_header("User-agent")
            return b"<rss><channel/></rss>"
        with mock.patch.object(fetch_news, "get_with_retry", fake_get):
            fetch_news.fetch_query({"id": "x"}, ["TransMedics"], 90)
        self.assertEqual(captured["ua"], fetch_news.BROWSER_UA["User-Agent"])


class TestFetchAllGroups(unittest.TestCase):
    groups = [{"id": "a"}, {"id": "b"}, {"id": "c"}]

    def test_failed_group_recovers_in_final_pass(self):
        tries = {"a": 0, "b": 0, "c": 0}

        def fetch(g, days):
            tries[g["id"]] += 1
            if g["id"] == "b" and tries["b"] == 1:
                raise RuntimeError("HTTP Error 503: Service Unavailable")
            return [{"id": g["id"]}]
        slept = []
        fresh, errors = fetch_news.fetch_all_groups(self.groups, 90, fetch=fetch, sleep=slept.append, rng=FixedRng())
        self.assertEqual(errors, [])
        self.assertEqual(sorted(i["id"] for i in fresh), ["a", "b", "c"])
        self.assertEqual(tries, {"a": 1, "b": 2, "c": 1})
        # pauses between groups, then the jittered final-pass pause
        q = fetch_news.QUERY_PAUSE[0]
        self.assertEqual(slept, [q, q, fetch_news.FINAL_PASS_PAUSE * fetch_news.JITTER[0]])

    def test_still_failing_group_recorded_as_error(self):
        def fetch(g, days):
            if g["id"] == "c":
                raise RuntimeError("HTTP Error 503: Service Unavailable")
            return [{"id": g["id"]}]
        fresh, errors = fetch_news.fetch_all_groups(self.groups, 90, fetch=fetch, sleep=lambda s: None, rng=FixedRng())
        self.assertEqual(errors, ["c: HTTP Error 503: Service Unavailable"])
        self.assertEqual(sorted(i["id"] for i in fresh), ["a", "b"])

    def test_no_final_pass_when_all_succeed(self):
        slept = []
        fresh, errors = fetch_news.fetch_all_groups(self.groups, 90, fetch=lambda g, d: [], sleep=slept.append, rng=FixedRng())
        self.assertEqual(errors, [])
        self.assertEqual(len(slept), 2)  # only the between-group pauses


if __name__ == "__main__":
    unittest.main()
