import datetime as dt
import pathlib
import tempfile
import unittest
from unittest import mock

import server
from scripts.validate_snapshot import _append_current_hk_liquidity_row_errors, _xhkg_exchange_clock
from tests.test_selector_v2 import eastmoney_hk_fixture_row, eastmoney_page_response, fixture_kline


class DynamicInputRecoveryTests(unittest.TestCase):
    @staticmethod
    def tencent_hk_line(code, overrides=None):
        fields = [""] * 78
        for i, value in {
            0: "100", 1: f"Company {code}", 2: code, 3: "12", 30: "2026/12/17 10:03:00",
            32: "1.4", 36: "350000", 37: "4200000", 44: "6", 45: "12", 63: "GP",
            69: "100000000", 75: "HKD", **(overrides or {}),
        }.items():
            fields[i] = value
        return f'v_hk{code}="{"~".join(fields)}";'

    def test_hk_sina_without_cap_uses_complete_tencent_observations_not_grafted_values(self):
        now = dt.datetime.fromisoformat("2026-12-17T10:04:18+08:00")
        requested = []

        def fetch(url, **kwargs):
            response = mock.Mock()
            if "getHKStockCount" in url:
                response.json.return_value = 3000
            elif "getHKStockData" in url:
                first = (kwargs["params"]["page"] - 1) * 60 + 1
                response.json.return_value = [{
                    "symbol": f"{n:05d}", "name": f"Company {n}", "lasttrade": "10",
                    "amount": 30_000_000 if n <= 90 else 3_000_000, "volume": "300000",
                    "ticktime": "2026/12/17 09:49:00", "changepercent": "1.1",
                } for n in range(first, first + 60)]
            else:
                codes = [s[2:] for s in url.split("q=")[1].split(",")]
                requested.extend(codes)
                response.content = "".join(self.tencent_hk_line(code) for code in codes).encode("gbk")
            return response

        with (
            mock.patch.object(server, "now_cn", return_value=now),
            mock.patch.object(server, "_fetch_eastmoney_dynamic_rows", return_value=([], {})),
            mock.patch.object(server, "market_data_get_with_retry", side_effect=fetch),
            mock.patch.object(server, "_save_dynamic_market_cache"),
        ):
            selected, coverage = server.load_dynamic_market_pool("hk")
        self.assertEqual(sorted(requested), [f"{n:05d}" for n in range(91, 301)])
        self.assertEqual(coverage["hk_quote_recovered_symbols"], 210)
        self.assertEqual(coverage["hk_quote_batches_completed"], 4)
        self.assertEqual(len({r["symbol"] for r in selected}), 200)
        self.assertTrue(server._dynamic_market_discovery_is_live_complete(coverage, "hk"))
        row = next(r for r in coverage["recall_manifest"] if r["source"] == "tencent_hk_market")
        metrics = row["recall_metrics"]
        self.assertEqual(metrics["price"], 12)
        self.assertEqual(metrics["amount"], 4_200_000)
        self.assertEqual(metrics["source_ticktime"], "2026/12/17 10:03:00")
        self.assertEqual(metrics["market_cap"], 1_200_000_000)
        self.assertEqual(metrics["market_cap_source_field"], "qt[45]")
        errors = []
        _append_current_hk_liquidity_row_errors(row, "HK", errors)
        self.assertEqual(errors, [])
        metrics["total_shares"] *= 2
        _append_current_hk_liquidity_row_errors(row, "HK", errors)
        self.assertTrue(any("tencent_market_cap_evidence" in err for err in errors))

    def test_hk_quote_recovery_rejects_wrong_security_clock_units_and_missing_cap(self):
        for changes in (
            {2: "00002"}, {63: "ETF"}, {75: "USD"}, {45: ""}, {45: "1200000000"},
            {69: "50000000"}, {30: "09:48:00"}, {30: "2026/12/16 16:00:00"},
            {30: "2026/12/17 10:10:00"}, {37: "nan"}, {37: "1000000"},
        ):
            with self.subTest(changes=changes):
                self.assertEqual(server._tencent_hk_scan_quotes(
                    self.tencent_hk_line("00001", changes), {"00001"}, "2026-12-17T10:04:18+08:00"
                ), [])

    def test_short_hk_morning_scan_uses_one_complete_backup_with_its_own_clocks(self):
        now = dt.datetime.fromisoformat("2026-12-17T09:49:15+08:00")
        stamp = int((now - dt.timedelta(minutes=1)).timestamp())
        requests = []

        def fetch(url, **kwargs):
            params = kwargs["params"]
            requests.append((url, params["fs"]))
            first = (params["pn"] - 1) * 100 + 1
            delayed = url == server.EASTMONEY_DELAYED_URL
            rows = []
            for number in range(first, first + 100):
                row = eastmoney_hk_fixture_row(
                    number,
                    stamp - 900 if delayed else stamp,
                    amount=1_000_000 if delayed and number >= 200 else 3_000_000,
                )
                if not delayed and number == 1:
                    row["f13"] = 105  # out-of-market row cannot complete an HK pool
                if not delayed and number == 2:
                    row["f26"] = "20261216"  # IPO
                if not delayed and number == 3:
                    row["f20"] = None  # must not borrow the delayed row's market cap
                if not delayed and number == 4:
                    row["f124"] = stamp - 86400
                rows.append(row)
            return eastmoney_page_response(rows)

        with (
            mock.patch.object(server, "now_cn", return_value=now),
            mock.patch.object(server, "market_data_get_with_retry", side_effect=fetch),
            mock.patch.object(server, "_fetch_sina_hk_dynamic_rows") as sina,
            mock.patch.object(server, "_save_dynamic_market_cache") as save,
        ):
            selected, coverage = server.load_dynamic_market_pool("hk")
        sina.assert_not_called()
        save.assert_called_once()
        self.assertEqual({fs for _, fs in requests}, {"m:128+t:3,m:128+t:4"})
        self.assertEqual([s["recall_selected_size"] for s in coverage["discovery_attempts"]], [199, 200])
        self.assertTrue(server._dynamic_market_discovery_is_live_complete(coverage, "hk"))
        self.assertEqual(coverage["selected_source_fresh_count"], 200)
        codes = {row["symbol"] for row in selected}
        self.assertEqual(len(codes), 200)
        self.assertFalse({"0001.HK", "0002.HK", "0003.HK", "0004.HK"} & codes)
        errors = []
        for row in coverage["recall_manifest"]:
            self.assertEqual(row["source"], "eastmoney_push2_hk_market")
            self.assertEqual(row["listing_history_eligibility"]["source_url"], server.EASTMONEY_HK_BACKUP_URL)
            self.assertEqual(row["recall_metrics"]["source_timestamp"], stamp)
            self.assertEqual(row["recall_metrics"]["market_cap_source_field"], "f20")
            self.assertEqual(row["recall_metrics"]["liquidity_admission"], "intraday_scaled")
            _append_current_hk_liquidity_row_errors(row, row["symbol"], errors)
        self.assertEqual(errors, [])

    def test_incomplete_hk_backup_never_certifies_partial_or_stale_membership(self):
        now = dt.datetime.fromisoformat("2026-12-17T10:04:18+08:00")
        for case in ("partial", "stale", "one_old_row"):
            rows = [{
                "symbol": f"{index:04}.HK", "name": f"Company {index}",
                "observed_at": now.isoformat(), "source": "eastmoney_push2_hk_market",
                "recall_routes": ["liquidity"],
                "recall_metrics": {"amount": 50_000_000, "source_timestamp": int(now.timestamp()) - (86400 if case == "stale" else 0)},
            } for index in range(1, 211)]
            if case == "one_old_row":
                rows[0]["recall_metrics"].update({"amount": 900_000_000, "source_timestamp": int(now.timestamp()) - 86400})
            with (
                self.subTest(case=case),
                mock.patch.object(server, "_fetch_eastmoney_dynamic_rows", side_effect=[
                    ([], {}), (rows, {"discovery_pagination_complete": case != "partial"}),
                ]) as eastmoney,
                mock.patch.object(server, "_fetch_sina_hk_dynamic_rows", return_value=([], {})),
                mock.patch.object(server, "_load_dynamic_market_cache", return_value=None),
                mock.patch.object(server, "_save_dynamic_market_cache") as save,
            ):
                selected, coverage = server.load_dynamic_market_pool("hk", as_of=now)
                self.assertEqual(selected, [])
                self.assertFalse(coverage["discovery_pagination_complete"])
                self.assertEqual(len(coverage["discovery_attempts"]), 3)
                if case == "one_old_row":
                    self.assertEqual(coverage["discovery_attempts"][1]["eligible_discovery_size"], 209)
                self.assertEqual(eastmoney.call_args_list[0].kwargs["deadline"], eastmoney.call_args_list[1].kwargs["deadline"])
                save.assert_not_called()

    def test_bad_hk_clock_is_excluded_without_losing_healthy_rows(self):
        now = dt.datetime.fromisoformat("2026-12-17T10:04:18+08:00")
        quote = {"name": "HK Company", "lasttrade": 10, "amount": 31_000_000, "volume": 3_100_000}
        ticks = ["1970/01/01 08:00:01", 1, "2100-01-05 10:01:00", float("inf"), float("nan"),
                 "2026/12/17 10:03:00"]
        rows = []
        for i, tick in enumerate(ticks, 1):
            row, _ = server._dynamic_hk_candidate(
                {**quote, "symbol": f"{i:05d}", "ticktime": tick}, "liquidity", now.isoformat()
            )
            if row:
                rows.append(row)
        selected, _ = server._select_fresh_dynamic_pool(rows, "hk", as_of=now)
        self.assertEqual([row["symbol"] for row in selected], ["0006.HK"])
        for clock in (dt.datetime.fromtimestamp(1, dt.timezone.utc), now.replace(year=2100)):
            self.assertIsNone(_xhkg_exchange_clock(clock))
            self.assertIsNone(server._hk_exchange_clock(clock))
        self.assertFalse(server._hk_intraday_liquidity_policy(
            "1970/01/01 08:00:01", now.isoformat()
        )["liquidity_intraday_scaling_eligible"])

    def test_incomplete_market_retries_before_scoring_and_preserves_last_publication(self):
        for market, expected, calls in (
            ("a_share", "A_SHARE universe incomplete: 299/300", []),
            ("hk", "HK universe incomplete: 199/200.*eligible_discovery_size", [mock.call("hk")]),
            ("us", "US universe incomplete: 299/300", [mock.call("hk"), mock.call("us")]),
        ):
            size = 299 if market == "a_share" else 300
            pools = {
                "hk": ([{}] * (199 if market == "hk" else 200),
                       {"discovery_attempts": [{"eligible_discovery_size": 199}]}),
                "us": ([{}] * 299, {}),
            }
            with (
                self.subTest(market=market),
                tempfile.TemporaryDirectory() as folder,
                mock.patch.object(server, "PICKS", pathlib.Path(folder)),
                mock.patch.object(server, "find_hot_pool", return_value=("2026-12-16", [])),
                mock.patch.object(server, "load_broad_market_pool", return_value=[{}] * 300),
                mock.patch.object(server, "merge_candidate_pools", return_value=[]),
                mock.patch.object(server, "select_diversified_a_share_pool", return_value=([{}] * size, {})),
                mock.patch.object(server, "index_quotes", return_value={}),
                mock.patch.object(server, "industry_heat", return_value={}),
                mock.patch.object(server, "score_candidates", return_value={"candidates": []}) as score_a,
                mock.patch.object(server, "make_decision", return_value={}),
                mock.patch.object(server, "load_dynamic_market_pool", side_effect=pools.get) as load,
                mock.patch.object(server, "score_serenity_candidates") as score,
            ):
                latest = server.PICKS / "latest.json"
                latest.write_text("previous verified snapshot")
                with self.assertRaisesRegex(RuntimeError, expected):
                    server.run_selector("2026-12-17", force=True, for_publication=True)
                self.assertEqual(latest.read_text(), "previous verified snapshot")
                if market == "a_share":
                    score_a.assert_not_called()
                score.assert_not_called()
                self.assertEqual(load.call_args_list, calls)

    def test_live_quote_freshness_uses_finished_clock_after_seven_minute_retry(self):
        start = dt.datetime.fromisoformat("2026-09-10T22:00:00+08:00")
        finished = start + dt.timedelta(minutes=7)
        clock = {"now": start}
        bars = fixture_kline(40)
        bars[-1] = {**bars[-1], "date": "2026-09-10"}
        def fetch_quotes(_symbols):
            clock["now"] = finished
            return {"TEST": {"price": 10, "change_pct": 1, "session": "regular", "session_label": "盘中", "source": "Yahoo 1m includePrePost", "source_as_of": finished.isoformat(), "fetched_at": finished.isoformat()}}
        candidate = {"symbol": "TEST", "name": "Test Company", "themes": [], "lens": {}}
        with mock.patch.object(server, "now_cn", side_effect=lambda: clock["now"]), mock.patch.object(server, "yahoo_realtime_quotes", side_effect=fetch_quotes), mock.patch.object(server, "yahoo_kline_map", return_value={"TEST": bars}), mock.patch.object(server, "cached_market_kline", return_value=[]):
            live = server.score_serenity_candidates("us", [dict(candidate)])
            self.assertEqual(live["quote_health"]["realtime_count"], 1)
            clock["now"] = start
            frozen = server.score_serenity_candidates("us", [dict(candidate)], as_of=start)
            self.assertEqual(frozen["quote_health"]["realtime_count"], 0)
            self.assertEqual(live["candidates"][0]["realtime"]["source_as_of"], finished.isoformat())

    def test_discovery_budget_stops_new_network_requests_without_claiming_completeness(self):
        import itertools
        with mock.patch.object(server.time, "monotonic", side_effect=itertools.chain([0], itertools.repeat(100))), mock.patch.object(server, "market_data_get_with_retry") as network:
            _rows, coverage = server._fetch_eastmoney_dynamic_rows("us")
        network.assert_not_called()
        self.assertFalse(coverage["discovery_pagination_complete"])
        self.assertTrue(coverage["discovery_budget_exhausted"])
        self.assertEqual(coverage["discovery_budget_seconds"], 75)

    def test_live_discovery_uses_completion_clock_but_explicit_asof_stays_frozen(self):
        start = dt.datetime.fromisoformat("2026-09-10T22:00:00+08:00")
        finished = start + dt.timedelta(minutes=7)
        rows = [{"symbol": f"T{index:04}", "name": f"Company {index}", "source": "fixture", "observed_at": finished.isoformat(), "recall_routes": ["liquidity"], "recall_metrics": {"amount": 50_000_000 + index, "price": 10, "source_timestamp": int(finished.timestamp())}} for index in range(320)]
        discovery = {"discovery_pagination_complete": True, "discovery_requested_pages": 10, "discovery_completed_pages": 10, "raw_discovery_size": 320}
        with mock.patch.object(server, "now_cn", return_value=finished), mock.patch.object(server, "_us_security_directory", return_value={}), mock.patch.object(server, "_fetch_eastmoney_dynamic_rows", return_value=(rows, discovery)), mock.patch.object(server, "_fetch_sina_us_dynamic_rows", return_value=([], {})) as fallback, mock.patch.object(server, "_load_dynamic_market_cache", return_value=None), mock.patch.object(server, "_save_dynamic_market_cache"):
            _selected, live = server.load_dynamic_market_pool("us")
            self.assertEqual(live["selected_source_fresh_count"], 300)
            self.assertFalse(fallback.called)
            _selected, frozen = server.load_dynamic_market_pool("us", as_of=start)
            self.assertEqual(frozen["selected_source_fresh_count"], 0)

    def test_selector_does_not_share_pre_hk_anchor_with_later_us_calls(self):
        import inspect
        source = inspect.getsource(server.run_selector)
        self.assertNotIn("hk_us_as_of", source)
        self.assertIn('load_dynamic_market_pool("us")', source)
        self.assertIn('score_serenity_candidates("us", us_universe)', source)

    def test_observed_hk_ipo_is_removed_before_final_200_selection(self):
        anchor = "2026-09-10T21:43:59+08:00"
        rows = [{"symbol": f"{index:04}.HK", "name": f"Company {index}", "source": "eastmoney_delay_hk_market", "observed_at": anchor, "recall_routes": ["liquidity"], "recall_metrics": {"price": 10, "amount": 50_000_000 + index, "listing_date": 20000101}} for index in range(1, 211)]
        rows.append({**rows[0], "symbol": "9976.HK", "name": "江波龙", "recall_metrics": {"price": 212.6, "amount": 271406272, "listing_date": 20260908}})
        selected, coverage = server.select_dynamic_market_pool(rows, "hk")
        self.assertEqual(len(selected), 200)
        self.assertNotIn("9976.HK", [row["symbol"] for row in selected])
        self.assertEqual(coverage["admission_exclusions"][0]["reason"], "INSUFFICIENT_LISTED_HISTORY")

    def test_listing_unknown_is_not_falsely_claimed_old_or_new(self):
        eligibility = server._listing_history_eligibility({"symbol": "0001.HK", "observed_at": "2026-09-10T21:43:59+08:00", "recall_metrics": {}}, "hk")
        self.assertEqual(eligibility["status"], "UNKNOWN")

    def test_us_expands_bounded_liquidity_pages_when_two_pages_insufficient(self):
        now = dt.datetime.fromisoformat("2026-09-10T22:00:00+08:00")
        stamp = int(now.timestamp())
        calls = []
        def fetch(*args, **kwargs):
            params = kwargs["params"]
            page = int(params["pn"])
            calls.append(page)
            rows = [{"f12": f"T{number:04}", "f13": 105, "f14": f"Company {number}", "f124": stamp, "f2": 20, "f3": 1, "f5": 2_000_000, "f6": 40_000_000, "f20": 2_000_000_000} for number in range(page * 100, page * 100 + 100)]
            return eastmoney_page_response(rows)
        with mock.patch.object(server, "now_cn", return_value=now), mock.patch.object(server, "market_data_get_with_retry", side_effect=fetch):
            rows, coverage = server._fetch_eastmoney_dynamic_rows("us")
        self.assertGreaterEqual(len({row["symbol"] for row in rows}), 315)
        self.assertTrue(coverage["discovery_pagination_complete"])
        self.assertEqual(coverage["discovery_scan_scope"], "bounded_route_pages")
        self.assertFalse(coverage["discovery_full_exchange_scan"])
        self.assertGreater(max(calls), 2)

    def test_independent_hk_qfq_parser_preserves_adjustment_and_symbol(self):
        payload = {"data": {"hk00668": {"qfqday": [["2026-09-09", "126", "126.1", "129", "123", "220800"], ["2026-09-10", "126.1", "124", "127.5", "122.2", "220800"]]}}}
        rows = server._parse_tencent_hk_daily(payload, "0668.HK", 90)
        self.assertEqual(rows[-1]["date"], "2026-09-10")
        self.assertEqual(rows[-1]["price_adjustment"], "tencent_hk_qfqday")
        self.assertEqual(server._parse_tencent_hk_daily(payload, "3308.HK", 90), [])
        self.assertEqual(server._parse_tencent_hk_daily({"data": {"hk00668": {"day": payload["data"]["hk00668"]["qfqday"]}}}, "0668.HK", 90), [])

    def test_fallback_parser_rejects_invalid_or_duplicate_ohlc_dates(self):
        bad = [["2026-09-10", "100", "124", "99", "122.2", "220800"]]
        self.assertEqual(server._parse_tencent_hk_daily({"data": {"hk00668": {"qfqday": bad}}}, "0668.HK", 90), [])

    def test_sina_time_only_or_missing_clock_is_never_fabricated_from_fetch_time(self):
        item = {"symbol": "TEST", "name": "Test Company", "price": 10, "volume": 3_000_000, "mktcap": 2_000_000_000, "chg": 1, "market": "NASDAQ"}
        for value in (None, "09:43:59"):
            candidate, reason = server._dynamic_us_candidate({**item, "ticktime": value}, "liquidity", "2026-09-10T22:00:00+08:00")
            self.assertIsNone(reason)
            self.assertIsNone(candidate["recall_metrics"]["source_timestamp"])
        candidate, _ = server._dynamic_us_candidate({**item, "ticktime": "2026-09-10 09:43:59"}, "liquidity", "2026-09-10T22:00:00+08:00")
        self.assertEqual(candidate["recall_metrics"]["source_timestamp"], int(dt.datetime.fromisoformat("2026-09-10T09:43:59-04:00").timestamp()))

    def test_fresh_replacements_are_chosen_before_higher_scored_unknown_clock(self):
        now = dt.datetime.fromisoformat("2026-09-10T22:00:00+08:00")
        rows = [{"symbol": f"T{index:04}", "name": f"Company {index}", "source": "fixture", "observed_at": now.isoformat(), "recall_routes": ["liquidity"], "recall_metrics": {"amount": 50_000_000 + index, "source_timestamp": int(now.timestamp())}} for index in range(320)]
        rows.append({**rows[0], "symbol": "MISS", "recall_metrics": {"amount": 9_000_000_000}})
        selected, coverage = server._select_fresh_dynamic_pool(rows, "us", as_of=now)
        self.assertEqual(len(selected), 300)
        self.assertNotIn("MISS", [row["symbol"] for row in selected])
        self.assertEqual(coverage["discovery_stale_excluded_symbols"], ["MISS"])

    def test_complete_quote_bundle_moves_together_when_fresher_provider_is_merged(self):
        old = {"symbol": "TEST", "source": "old", "name": "Test", "recall_metrics": {"price": 10, "amount": 100, "source_timestamp": 1789052400, "listing_date": 20260901, "listing_date_source": "eastmoney_delay_market"}}
        newer = {"symbol": "TEST", "source": "new", "name": "Test", "recall_metrics": {"price": 12, "amount": 120, "source_timestamp": 1789052500}}
        merged = server._merge_dynamic_market_rows([old, newer], "us")[0]
        self.assertEqual(merged["source"], "new")
        self.assertEqual(merged["recall_metrics"]["price"], 12)
        self.assertEqual(merged["recall_metrics"]["listing_date"], 20260901)

    def test_failed_base_page_is_retried_without_refetching_successful_pages(self):
        now = dt.datetime.fromisoformat("2026-09-10T22:00:00+08:00")
        calls = {}
        def fetch(*args, **kwargs):
            params = kwargs["params"]
            key = (params["fid"], params["po"], params["pn"])
            calls[key] = calls.get(key, 0) + 1
            if key == ("f6", "1", 1) and calls[key] == 1:
                raise ValueError("transient incomplete provider payload")
            first = (int(params["pn"]) - 1) * 100 + 1
            return eastmoney_page_response([eastmoney_hk_fixture_row(number, int(now.timestamp())) for number in range(first, first + 100)])
        with mock.patch.object(server, "now_cn", return_value=now), mock.patch.object(server, "market_data_get_with_retry", side_effect=fetch):
            _rows, coverage = server._fetch_eastmoney_dynamic_rows("hk")
        self.assertTrue(coverage["discovery_pagination_complete"])
        self.assertEqual(coverage["discovery_retried_pages"], 1)
        self.assertEqual(calls[("f6", "1", 1)], 2)
        self.assertEqual(calls[("f10", "1", 1)], 1)


if __name__ == "__main__":
    unittest.main()
