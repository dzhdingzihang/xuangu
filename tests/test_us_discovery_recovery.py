import datetime as dt
import unittest
from unittest import mock

import server
from tests.test_selector_v2 import eastmoney_page_response


class UsDiscoveryRecoveryTests(unittest.TestCase):
    def test_failed_delayed_scan_uses_independent_us_push2_scan(self):
        now = dt.datetime.fromisoformat("2026-12-17T22:39:00+08:00")
        stamp = int((now - dt.timedelta(minutes=1)).timestamp())
        backup_url = "https://push2.eastmoney.com/api/qt/clist/get"
        directory = {"T0001": [{
            "source": "nasdaq_symbol_directory", "field": "ETF", "raw_value": "Y",
            "symbol": "T0001", "retrieved_at": now.isoformat(),
        }]}
        requests = []

        def fetch(url, **kwargs):
            params = kwargs["params"]
            requests.append((url, params["fs"]))
            if url == server.EASTMONEY_DELAYED_URL:
                raise TimeoutError("delayed US page unavailable")
            first = (params["pn"] - 1) * 100 + 1
            rows = [{
                "f12": f"T{n:04}", "f13": 105, "f14": f"Company {n}",
                "f124": stamp - 86400 if n == 2 else stamp,
                "f26": "20261216" if n == 3 else "20000101",
                "f2": 20, "f3": 1, "f5": 2_000_000, "f6": 40_000_000,
                "f20": 2_000_000_000,
            } for n in range(first, first + 100)]
            return eastmoney_page_response(rows)

        with (
            mock.patch.object(server, "now_cn", return_value=now),
            mock.patch.object(server, "_us_security_directory", return_value=directory),
            mock.patch.object(server, "market_data_get_with_retry", side_effect=fetch),
            mock.patch.object(server, "_fetch_sina_us_dynamic_rows", return_value=([], {})) as sina,
            mock.patch.object(server, "_load_dynamic_market_cache", return_value=None) as cache,
            mock.patch.object(server, "_save_dynamic_market_cache") as save,
        ):
            selected, coverage = server.load_dynamic_market_pool("us")
        self.assertEqual({url for url, _ in requests}, {server.EASTMONEY_DELAYED_URL, backup_url})
        self.assertEqual({fs for _, fs in requests}, {
            "m:105+t:1,m:105+t:3,m:106+t:1,m:106+t:3,m:107+t:1,m:107+t:3"
        })
        sina.assert_not_called()
        cache.assert_not_called()
        save.assert_called_once()
        self.assertEqual([r["recall_selected_size"] for r in coverage["discovery_attempts"]], [0, 300])
        self.assertTrue(server._dynamic_market_discovery_is_live_complete(coverage, "us"))
        self.assertEqual(coverage["selected_source_fresh_count"], 300)
        codes = {row["symbol"] for row in selected}
        self.assertEqual(len(codes), 300)
        self.assertFalse({"T0001", "T0002", "T0003"} & codes)
        self.assertEqual(len(coverage["recall_manifest"]), 300)
        for row in coverage["recall_manifest"]:
            self.assertEqual(row["source"], "eastmoney_push2_us_market")
            self.assertEqual(row["recall_metrics"]["source_timestamp"], stamp)
            self.assertEqual(row["listing_history_eligibility"]["source_url"], backup_url)
            self.assertEqual(row["listing_history_eligibility"]["source_field"], "f26")

    def test_older_us_observation_cannot_replace_a_fresh_zero_move(self):
        for newest_first in (True, False):
            with self.subTest(newest_first=newest_first):
                fresh = {
                    "symbol": "TEST", "source": "eastmoney_push2_us_market", "name": "Company",
                    "recall_metrics": {"price": 23, "change_pct": 0, "source_timestamp": 1797518280},
                }
                older = {
                    "symbol": "TEST", "source": "sina_us_market", "name": "Company",
                    "recall_metrics": {"price": 25, "change_pct": 9, "source_timestamp": 1797517800},
                }
                rows = [fresh, older] if newest_first else [older, fresh]
                merged = server._merge_dynamic_market_rows(rows, "us")[0]
                self.assertEqual(merged["source"], "eastmoney_push2_us_market")
                self.assertEqual(merged["recall_metrics"]["source_timestamp"], 1797518280)
                self.assertEqual(merged["recall_metrics"]["price"], 23)
                self.assertEqual(merged["recall_metrics"]["change_pct"], 0)

    @staticmethod
    def quote(symbol, **overrides):
        fields = [""] * 63
        values = {
            0: "200", 1: "Company", 2: symbol + ".OQ", 3: "40", 30: "2026-12-17 09:40:20",
            32: "0", 35: "USD", 36: "900000", 37: "36000000", 39: "21.1",
            45: "40", 56: "GP", 62: "100000000",
        }
        for i, value in {**values, **overrides}.items():
            fields[int(i)] = value
        return f'v_us{symbol}="{"~".join(fields)}";'

    def test_us_ranking_expands_and_uses_independent_prices_before_admission(self):
        import json
        now = dt.datetime.fromisoformat("2026-12-17T22:41:00+08:00")
        requests = []
        symbols = []

        def fetch(url, **kwargs):
            result = mock.Mock()
            if "qt.gtimg.cn" in url:
                batch = [code[2:] for code in url.split("q=")[1].split(",")]
                symbols.extend(batch)
                result.content = "".join(self.quote(code) for code in batch).encode("gbk")
                return result
            params = kwargs["params"]
            requests.append((params["sort"], params["page"]))
            # The first 15 pages on all three rankings overlap completely.
            # The initial price and change must never acquire a newer timestamp.
            first = (params["page"] - 1) * 20
            records = [{
                "symbol": f"T{n:04d}", "name": f"Company {n}", "market": "NASDAQ",
                "price": 10, "chg": 8, "volume": 1200000, "mktcap": 3000000000,
            } for n in range(first, first + 20)]
            result.text = "callback(" + json.dumps({"count": 7000, "data": records}) + ")"
            return result

        with (
            mock.patch.object(server, "now_cn", return_value=now),
            mock.patch.object(server, "_us_security_directory", return_value={}),
            mock.patch.object(server, "_fetch_eastmoney_dynamic_rows", return_value=([], {})),
            mock.patch.object(server, "market_data_get_with_retry", side_effect=fetch),
            mock.patch.object(server, "_save_dynamic_market_cache") as save,
        ):
            selected, coverage = server.load_dynamic_market_pool("us")
        save.assert_called_once()
        self.assertEqual(len(requests), 75)
        self.assertIn(("volume", 30), requests)
        self.assertIn(("mktcap", 30), requests)
        self.assertEqual(len(symbols), len(set(symbols)))
        self.assertEqual(coverage["eligible_discovery_size"], 600)
        self.assertEqual(coverage["selected_source_fresh_count"], 300)
        self.assertEqual(coverage["us_quote_recovered_symbols"], 600)
        self.assertTrue(server._dynamic_market_discovery_is_live_complete(coverage, "us"))
        self.assertEqual(len(selected), 300)
        for row in selected:
            self.assertEqual(row["source"], "tencent_us_market")
            metrics = row["recall_metrics"]
            self.assertEqual(metrics["price"], 40)
            self.assertEqual(metrics["change_pct"], 0)
            self.assertEqual(metrics["market_cap"], 4_000_000_000)
            self.assertEqual(metrics["amount"], 36_000_000)
            self.assertEqual(metrics["source_timestamp"], int(now.timestamp()) - 40)

    def test_us_rejects_unbound_or_invalid_tencent_prints(self):
        observed = "2026-12-17T22:41:00+08:00"
        for field, value in [(0, "100"), (2, "WRONG.OQ"), (2, "X.BAD"), (30, "1970-01-01 00:00:00"),
                             (30, ""), (35, "HKD"), (36, "NaN"), (45, "4"), (56, "ETF"), (62, "0")]:
            with self.subTest(field=field):
                raw = self.quote("X", **{str(field): value})
                self.assertEqual(server._tencent_us_scan_quotes(raw, {"X"}, observed), {})
        self.assertEqual(server._tencent_us_scan_quotes(self.quote("X"), {"Y"}, observed), {})
