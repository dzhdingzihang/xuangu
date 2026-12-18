from __future__ import annotations

import datetime as dt
import unittest
from zoneinfo import ZoneInfo

import market_calendar
import exchange_calendars


class MarketCalendarTests(unittest.TestCase):
    def test_december_rollover_preserves_ten_market_sessions(self) -> None:
        # First production failure after the final 2026 ten-session entry.
        before = market_calendar.market_trade_window("a_share", "2026-12-18T09:29:59+08:00")
        self.assertEqual(before["forecast_end_trade_date"], "2026-12-31")
        self.assertNotIn("calendar_supplement", before)
        windows = market_calendar.market_trade_windows("2026-12-18T20:17:00+08:00")
        self.assertEqual(windows["a_share"]["entry_trade_date"], "2026-12-21")
        self.assertEqual(windows["a_share"]["forecast_end_trade_date"], "2027-01-04")
        self.assertEqual(windows["a_share"]["forecast_end_session_close_at"], "2027-01-04T07:00:00+00:00")
        self.assertEqual(windows["a_share"]["calendar_supplement"]["status"], "provisional")
        self.assertEqual(windows["hk"]["forecast_end_trade_date"], "2027-01-05")
        self.assertEqual(windows["us"]["forecast_end_trade_date"], "2027-01-04")
        for market, window in windows.items():
            sessions = market_calendar.session_dates(
                market, window["entry_trade_date"], window["forecast_end_trade_date"]
            )
            self.assertEqual(len(sessions), 10)
            if market != "a_share":
                self.assertNotIn("calendar_supplement", window)

    def test_2027_shanghai_holidays_and_makeup_weekends_are_closed(self) -> None:
        for day in ("01-01", "01-31", "02-05", "02-12", "02-14", "04-05", "05-05", "05-08",
                    "06-09", "09-15", "09-26", "10-07", "10-09"):
            with self.subTest(day=day):
                self.assertFalse(market_calendar.is_market_session("a_share", "2027-" + day))
        for start, first_open in (("2026-12-31", "2027-01-04"), ("2027-02-04", "2027-02-15"),
                                  ("2027-09-30", "2027-10-08")):
            self.assertEqual(str(market_calendar.next_session("a_share", start, include_current=False)), first_open)
        self.assertEqual(str(market_calendar.expected_quote_session("a_share", "2027-01-04T09:29:59+08:00")),
                         "2026-12-31")
        with self.assertRaises(ValueError):
            market_calendar.is_market_session("a_share", "2028-01-05")

    def test_declared_calendar_version_matches_runtime_dependency(self) -> None:
        self.assertEqual(
            market_calendar.CALENDAR_VERSION,
            f"exchange-calendars-{exchange_calendars.__version__}",
        )
    def test_entry_is_first_regular_open_strictly_after_decision_time(self) -> None:
        shanghai = ZoneInfo("Asia/Shanghai")
        windows = market_calendar.market_trade_windows(
            dt.datetime(2026, 8, 24, 9, 58, tzinfo=shanghai),
            horizon_sessions=10,
        )

        self.assertEqual(windows["a_share"]["entry_trade_date"], "2026-08-25")
        self.assertEqual(windows["hk"]["entry_trade_date"], "2026-08-25")
        self.assertEqual(windows["us"]["entry_trade_date"], "2026-08-24")
        self.assertGreater(
            dt.datetime.fromisoformat(windows["us"]["entry_session_open_at"]),
            dt.datetime.fromisoformat(windows["us"]["decision_time"]),
        )

    def test_weekend_and_exact_open_boundaries_have_no_lookahead(self) -> None:
        shanghai = ZoneInfo("Asia/Shanghai")
        weekend = market_calendar.market_trade_windows(dt.datetime(2026, 8, 22, 12, 0, tzinfo=shanghai))
        self.assertEqual(
            {window["entry_trade_date"] for window in weekend.values()},
            {"2026-08-24"},
        )

        exact_us_open = market_calendar.market_trade_window(
            "us",
            dt.datetime(2026, 8, 24, 21, 30, tzinfo=shanghai),
        )
        self.assertEqual(exact_us_open["entry_trade_date"], "2026-08-25")

    def test_expected_quote_session_before_open_uses_previous_completed_session(self) -> None:
        shanghai = ZoneInfo("Asia/Shanghai")
        self.assertEqual(
            market_calendar.expected_quote_session(
                "hk", dt.datetime(2026, 8, 24, 8, 17, tzinfo=shanghai)
            ),
            dt.date(2026, 8, 21),
        )
        self.assertEqual(
            market_calendar.expected_quote_session(
                "us", dt.datetime(2026, 8, 24, 20, 17, tzinfo=shanghai)
            ),
            dt.date(2026, 8, 21),
        )
        self.assertEqual(
            market_calendar.expected_quote_session(
                "hk", dt.datetime(2026, 8, 24, 10, 0, tzinfo=shanghai)
            ),
            dt.date(2026, 8, 24),
        )
        self.assertEqual(
            market_calendar.expected_quote_session(
                "us", dt.datetime(2026, 8, 24, 23, 0, tzinfo=shanghai)
            ),
            dt.date(2026, 8, 24),
        )

    def test_exchange_specific_holidays_do_not_fall_back_to_weekdays(self) -> None:
        self.assertFalse(market_calendar.is_market_session("a_share", "2026-10-01"))
        self.assertEqual(market_calendar.next_session("a_share", "2026-10-01"), dt.date(2026, 10, 8))
        self.assertFalse(market_calendar.is_market_session("hk", "2026-07-01"))
        self.assertEqual(market_calendar.next_session("hk", "2026-07-01"), dt.date(2026, 7, 2))

    def test_nyse_labor_day_is_not_a_session(self) -> None:
        self.assertFalse(market_calendar.is_market_session("us", dt.date(2026, 9, 7)))
        self.assertEqual(
            market_calendar.session_on_or_after("us", dt.date(2026, 9, 7)),
            dt.date(2026, 9, 8),
        )

    def test_ten_session_window_uses_each_exchange_calendar(self) -> None:
        windows = market_calendar.market_trade_windows(dt.date(2026, 9, 7), horizon_sessions=10)

        self.assertEqual(windows["a_share"]["calendar_id"], "XSHG")
        self.assertEqual(windows["hk"]["calendar_id"], "XHKG")
        self.assertEqual(windows["us"]["calendar_id"], "XNYS")
        self.assertEqual(windows["us"]["entry_trade_date"], "2026-09-08")
        self.assertNotEqual(
            windows["us"]["entry_trade_date"],
            windows["us"]["forecast_end_trade_date"],
        )
        for market, window in windows.items():
            sessions = market_calendar.sessions_in_window(
                market,
                dt.date.fromisoformat(window["entry_trade_date"]),
                dt.date.fromisoformat(window["forecast_end_trade_date"]),
            )
            self.assertEqual(len(sessions), 10)


if __name__ == "__main__":
    unittest.main()
