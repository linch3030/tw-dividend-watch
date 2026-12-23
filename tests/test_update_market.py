import unittest
from contextlib import redirect_stdout
from datetime import date, timedelta
from email.message import Message
from io import StringIO
from unittest.mock import MagicMock, call, patch
from urllib.error import HTTPError

import scripts.update_market as update_market
from scripts.update_market import (
    UpdateError,
    fetch_json_payload,
    parse_eps_rows,
    parse_annual_dividends,
    parse_etf_yield,
    parse_institutional_rows,
    parse_market_index,
    parse_number,
    parse_stock_month,
    parse_stock_name,
    parse_roc_compact_date,
    parse_roc_chinese_date,
    parse_tpex_foreign_net,
    parse_tpex_etf_distributions,
    parse_tpex_screener_quotes,
    parse_tpex_valuation_rows,
    parse_twse_etf_distributions,
    parse_twse_screener_quotes,
    parse_valuation_rows,
    parse_twse_date,
    add_moving_average_signals,
    foreign_buy_streak,
    is_common_stock_symbol,
    update_screener_price_history,
)


class FetchJsonPayloadTests(unittest.TestCase):
    @patch("scripts.update_market.time.sleep")
    @patch("scripts.update_market.urlopen")
    def test_retries_timeout_then_returns_response(
        self,
        mock_urlopen: MagicMock,
        mock_sleep: MagicMock,
    ) -> None:
        response = MagicMock()
        response.__enter__.return_value = response
        response.read.return_value = b'{"ok": true}'
        mock_urlopen.side_effect = [TimeoutError("read timed out"), response]

        result = fetch_json_payload("https://example.test/data")

        self.assertEqual(result, {"ok": True})
        self.assertEqual(mock_urlopen.call_count, 2)
        mock_sleep.assert_called_once_with(2)

    @patch("scripts.update_market.time.sleep")
    @patch("scripts.update_market.urlopen")
    def test_retries_temporary_http_error(
        self,
        mock_urlopen: MagicMock,
        mock_sleep: MagicMock,
    ) -> None:
        response = MagicMock()
        response.__enter__.return_value = response
        response.read.return_value = b"[]"
        mock_urlopen.side_effect = [
            HTTPError("https://example.test/data", 503, "Unavailable", Message(), None),
            response,
        ]

        self.assertEqual(fetch_json_payload("https://example.test/data"), [])
        self.assertEqual(mock_urlopen.call_count, 2)
        mock_sleep.assert_called_once_with(2)

    @patch("scripts.update_market.time.sleep")
    @patch("scripts.update_market.urlopen")
    def test_raises_update_error_after_retries_are_exhausted(
        self,
        mock_urlopen: MagicMock,
        mock_sleep: MagicMock,
    ) -> None:
        mock_urlopen.side_effect = TimeoutError("read timed out")

        with self.assertRaisesRegex(UpdateError, "read timed out"):
            fetch_json_payload("https://example.test/data")

        self.assertEqual(mock_urlopen.call_count, 3)
        mock_sleep.assert_has_calls([call(2), call(4)])


class MarketUpdateFallbackTests(unittest.TestCase):
    def test_second_update_refreshes_screener_after_first_provider_failure(self) -> None:
        market_payload = {
            "data_date": "2026-12-23",
            "symbols": {
                "2330": {
                    "price_history": [{"date": "2026-12-23"}],
                },
            },
        }
        previous_screener = {"schema_version": 1, "data_date": "2026-12-21"}
        screener_payload = {
            "schema_version": 1,
            "data_date": "2026-12-23",
            "stocks": [{"symbol": "2330"}],
        }
        output = StringIO()

        with (
            patch("scripts.update_market.read_symbols", return_value=["2330"]),
            patch("scripts.update_market.collect_market_data", return_value=market_payload),
            patch(
                "scripts.update_market.read_snapshot",
                side_effect=[
                    None,
                    previous_screener,
                    None,
                    market_payload,
                    previous_screener,
                    None,
                ],
            ),
            patch(
                "scripts.update_market.collect_screener_data",
                side_effect=[UpdateError("TPEx read timed out"), screener_payload],
            ) as collect_screener_data,
            patch("scripts.update_market.write_snapshot") as write_snapshot,
            redirect_stdout(output),
        ):
            update_market.main()
            update_market.main()

        self.assertEqual(
            [write.args[0] for write in write_snapshot.call_args_list],
            [
                update_market.OUTPUT_PATH,
                update_market.SCREENER_HISTORY_OUTPUT_PATH,
                update_market.SCREENER_OUTPUT_PATH,
            ],
        )
        saved_screener = write_snapshot.call_args_list[-1].args[1]
        self.assertEqual(saved_screener["stocks"][0]["golden_cross_20_60"], False)
        self.assertEqual(saved_screener["moving_average_history"]["trading_days"], 1)
        self.assertEqual(collect_screener_data.call_count, 2)
        self.assertIn("::warning::Screener refresh failed", output.getvalue())
        self.assertIn("snapshot dated 2026-12-21", output.getvalue())
        self.assertIn("TPEx read timed out", output.getvalue())
        self.assertIn("Wrote 1 screener symbols for 2026-12-23", output.getvalue())


class ScreenerMovingAverageTests(unittest.TestCase):
    def _history(self, closes: list[float]) -> dict[str, object]:
        dates = [
            (date(2026, 1, 1) + timedelta(days=offset)).isoformat()
            for offset in range(len(closes))
        ]
        return {
            "schema_version": 1,
            "data_date": dates[-1],
            "trading_dates": dates[-61:],
            "symbols": {
                "2330": [
                    {"date": trading_date, "close": close}
                    for trading_date, close in zip(dates[-61:], closes[-61:])
                ]
            },
        }

    def test_history_update_replaces_same_day_and_keeps_latest_61_closes(self) -> None:
        initial = self._history([float(day) for day in range(1, 62)])
        next_date = "2026-03-03"
        screener = {
            "data_date": next_date,
            "stocks": [{"symbol": "2330", "close": 100.0}],
        }

        updated = update_screener_price_history(initial, screener)
        repeated = update_screener_price_history(updated, screener)

        self.assertEqual(len(repeated["trading_dates"]), 61)
        self.assertEqual(len(repeated["symbols"]["2330"]), 61)
        self.assertEqual(
            repeated["symbols"]["2330"][-1],
            {"date": next_date, "close": 100.0},
        )
        self.assertEqual(repeated["trading_dates"].count(next_date), 1)

    def test_detects_latest_day_golden_cross_with_rising_averages(self) -> None:
        history = self._history([100.0] * 60 + [130.0])
        screener = {
            "data_date": history["data_date"],
            "stocks": [{"symbol": "2330", "close": 130.0}],
        }

        result = add_moving_average_signals(screener, history)

        self.assertTrue(result["stocks"][0]["golden_cross_20_60"])
        self.assertAlmostEqual(result["stocks"][0]["ma20"], 101.5)
        self.assertAlmostEqual(result["stocks"][0]["ma60"], 100.5)

    def test_does_not_signal_when_ma60_is_not_rising(self) -> None:
        history = self._history([120.0] + [100.0] * 59 + [120.0])
        screener = {
            "data_date": history["data_date"],
            "stocks": [{"symbol": "2330", "close": 120.0}],
        }

        result = add_moving_average_signals(screener, history)

        self.assertFalse(result["stocks"][0]["golden_cross_20_60"])

    def test_does_not_signal_when_cross_happened_before_latest_day(self) -> None:
        history = self._history([100.0] * 59 + [130.0, 130.0])
        screener = {
            "data_date": history["data_date"],
            "stocks": [{"symbol": "2330", "close": 130.0}],
        }

        result = add_moving_average_signals(screener, history)

        self.assertFalse(result["stocks"][0]["golden_cross_20_60"])

    def test_does_not_signal_when_close_is_below_ma20(self) -> None:
        background = (4000 - 99) / 39
        recent = (2000 - 90) / 19
        history = self._history([99.0] + [background] * 39 + [90.0] + [recent] * 19 + [100.0])
        screener = {
            "data_date": history["data_date"],
            "stocks": [{"symbol": "2330", "close": 100.0}],
        }

        result = add_moving_average_signals(screener, history)

        self.assertGreater(result["stocks"][0]["ma20"], 100.0)
        self.assertTrue(result["stocks"][0]["ma_20_60_ready"])
        self.assertFalse(result["stocks"][0]["golden_cross_20_60"])

    def test_marks_history_unready_until_61_closes_exist(self) -> None:
        history = self._history([100.0] * 60)
        screener = {
            "data_date": history["data_date"],
            "stocks": [{"symbol": "2330", "close": 100.0}],
        }

        result = add_moving_average_signals(screener, history)

        self.assertFalse(result["stocks"][0]["ma_20_60_ready"])
        self.assertFalse(result["stocks"][0]["golden_cross_20_60"])
        self.assertFalse(result["moving_average_history"]["ready"])

    def test_does_not_use_signal_from_stale_history(self) -> None:
        history = self._history([100.0] * 60 + [130.0])
        screener = {
            "data_date": "2026-03-03",
            "stocks": [{"symbol": "2330", "close": 130.0}],
        }

        result = add_moving_average_signals(screener, history)

        self.assertFalse(result["stocks"][0]["ma_20_60_ready"])
        self.assertFalse(result["stocks"][0]["golden_cross_20_60"])


class MarketDataParsingTests(unittest.TestCase):
    def test_parse_number_handles_commas_and_signed_values(self) -> None:
        self.assertEqual(parse_number("1,234.50"), 1234.5)
        self.assertEqual(parse_number("-12.3"), -12.3)
        self.assertIsNone(parse_number("-"))
        self.assertIsNone(parse_number("X0.00"))

    def test_parse_twse_roc_date(self) -> None:
        self.assertEqual(parse_twse_date("115/12/18"), "2026-12-18")

    def test_parse_compact_roc_date(self) -> None:
        self.assertEqual(parse_roc_compact_date("1151218"), "2026-12-18")

    def test_parse_chinese_roc_date(self) -> None:
        self.assertEqual(parse_roc_chinese_date("115年1月7日"), "2026-01-07")

    def test_parse_stock_month_converts_roc_dates_and_prices(self) -> None:
        result = parse_stock_month(
            {
                "stat": "OK",
                "fields": ["日期", "開盤價", "最高價", "最低價", "收盤價", "漲跌價差"],
                "data": [["115/12/18", "2,155.00", "2,165.00", "2,105.00", "2,125.00", "+35.00"]],
            }
        )
        self.assertEqual(
            result,
            [
                {
                    "date": "2026-12-18",
                    "open": 2155.0,
                    "high": 2165.0,
                    "low": 2105.0,
                    "close": 2125.0,
                    "change": 35.0,
                }
            ],
        )

    def test_parse_stock_name_from_twse_title(self) -> None:
        self.assertEqual(
            parse_stock_name(
                {"title": "115年12月 0050 元大台灣50       各日成交資訊"},
                "0050",
            ),
            "元大台灣50",
        )

    def test_parse_valuation_preserves_missing_pe_and_yield(self) -> None:
        result = parse_valuation_rows(
            {
                "stat": "OK",
                "fields": ["股票代號", "股票名稱", "本益比", "殖利率(%)"],
                "data": [["0050", "元大台灣50", "-", "3.25"]],
            }
        )
        self.assertEqual(
            result["0050"],
            {"name": "元大台灣50", "pe": None, "dividend_yield": 3.25},
        )

    def test_parse_institutional_data_uses_foreign_trust_and_dealer_net(self) -> None:
        result = parse_institutional_rows(
            {
                "stat": "OK",
                "fields": [
                    "證券代號",
                    "外陸資買賣超股數(不含外資自營商)",
                    "投信買賣超股數",
                    "自營商買賣超股數",
                ],
                "data": [["2330", "1,200", "-300", "100"], ["2317", "0", "0", "0"]],
            },
            {"2330"},
        )
        self.assertEqual(
            result,
            {"2330": {"foreign": 1200, "investment_trust": -300, "dealer": 100}},
        )

    def test_parse_market_index_applies_direction_to_points(self) -> None:
        result = parse_market_index(
            {
                "tables": [
                    {
                        "title": "價格指數",
                        "fields": ["指數", "收盤指數", "漲跌(+/-)", "漲跌點數", "漲跌百分比(%)"],
                        "data": [["發行量加權股價指數", "20,000", "<p style='color:green'>-</p>", "100", "-0.50"]],
                    }
                ]
            },
            "2026-12-18",
        )
        self.assertEqual(result["change"], -100)
        self.assertEqual(result["change_pct"], -0.5)

    def test_parse_twse_screener_quote_calculates_change_percentage(self) -> None:
        result = parse_twse_screener_quotes(
            {
                "tables": [
                    {
                        "title": "每日收盤行情(全部)",
                        "fields": ["證券代號", "證券名稱", "收盤價", "漲跌(+/-)", "漲跌價差"],
                        "data": [["2330", "台積電", "1,000", "<p>-</p>", "10"]],
                    }
                ]
            },
            "2026-12-18",
        )
        self.assertEqual(result["2330"]["close"], 1000)
        self.assertEqual(result["2330"]["change_pct"], -0.9900990099009901)

    def test_parse_tpex_screener_quote_and_valuation(self) -> None:
        quote_date, quotes = parse_tpex_screener_quotes(
            [
                {
                    "Date": "1151218",
                    "SecuritiesCompanyCode": "6488",
                    "CompanyName": "環球晶",
                    "Close": "500",
                    "Change": "-5",
                }
            ]
        )
        valuation = parse_tpex_valuation_rows(
            [
                {
                    "Date": "1151218",
                    "SecuritiesCompanyCode": "6488",
                    "CompanyName": "環球晶",
                    "PriceEarningRatio": "12.5",
                    "YieldRatio": "4.2",
                }
            ]
        )
        self.assertEqual(quote_date, "2026-12-18")
        self.assertEqual(quotes["6488"]["change_pct"], -5 / 505 * 100)
        self.assertEqual(valuation["6488"]["pe"], 12.5)
        self.assertEqual(valuation["6488"]["dividend_yield"], 4.2)

    def test_tpex_foreign_net_uses_first_investor_group(self) -> None:
        result = parse_tpex_foreign_net(
            {
                "stat": "ok",
                "tables": [
                    {
                        "title": "三大法人買賣明細資訊",
                        "fields": [
                            "代號",
                            "名稱",
                            "買進股數",
                            "賣出股數",
                            "買賣超股數",
                            "買進股數",
                            "賣出股數",
                            "買賣超股數",
                        ],
                        "data": [["6488", "環球晶", "1,000", "700", "300", "0", "0", "0"]],
                    }
                ],
            }
        )
        self.assertEqual(result, {"6488": 300})

    def test_parse_twse_etf_distributions_filters_dates_and_regular_stocks(self) -> None:
        result = parse_twse_etf_distributions(
            {
                "fields": [
                    "證券代號",
                    "除息交易日",
                    "收益分配金額 (每1受益權益單位)",
                ],
                "data": [
                    ["0050", "115年01月22日", "1.0"],
                    ["2330", "115年01月22日", "5.0"],
                    ["00878", "114年12月18日", "2.0"],
                    ["00919", "116年01月07日", "3.0"],
                ],
            },
            "2026-12-18",
        )
        self.assertEqual(result, {"0050": 1.0})

    def test_parse_tpex_etf_distributions_filters_dates_and_sums_cash_amounts(self) -> None:
        result = parse_tpex_etf_distributions(
            [
                {"stockNo": "00900", "divDate": "115年01月07日", "amount": "0.12"},
                {"stockNo": "00900", "divDate": "115年06月07日", "amount": "0.18"},
                {"stockNo": "00900", "divDate": "116年01月07日", "amount": ""},
                {"stockNo": "6488", "divDate": "115年01月07日", "amount": "5.0"},
            ],
            "2026-12-18",
        )
        self.assertEqual(result, {"00900": 0.3})

    def test_foreign_buy_streak_stops_at_nonpositive_day(self) -> None:
        self.assertEqual(foreign_buy_streak([100, 25, 1]), 3)
        self.assertEqual(foreign_buy_streak([100, 0, 25]), 1)
        self.assertEqual(foreign_buy_streak([25, -1]), 0)

    def test_common_stock_universe_excludes_receipts_and_share_classes(self) -> None:
        self.assertTrue(is_common_stock_symbol("2330"))
        self.assertFalse(is_common_stock_symbol("910322"))
        self.assertFalse(is_common_stock_symbol("1101B"))

    def test_parse_eps_keeps_latest_four_quarters(self) -> None:
        result = parse_eps_rows(
            {
                "status": 200,
                "data": [
                    {"date": f"2025-0{quarter}-01", "type": "EPS", "value": quarter}
                    for quarter in range(1, 6)
                ],
            }
        )
        self.assertEqual(len(result), 4)
        self.assertEqual(result[-1]["value"], 5)

    def test_parse_etf_yield_uses_trailing_cash_distributions(self) -> None:
        result = parse_etf_yield(
            {
                "status": 200,
                "data": [
                    {
                        "date": "2026-01-22",
                        "stock_or_cache_dividend": "息",
                        "stock_and_cache_dividend": 1.0,
                    },
                    {
                        "date": "2026-03-22",
                        "stock_or_cache_dividend": "股",
                        "stock_and_cache_dividend": 2.0,
                    },
                    {
                        "date": "2025-12-17",
                        "stock_or_cache_dividend": "息",
                        "stock_and_cache_dividend": 3.0,
                    },
                ],
            },
            50.0,
            "2026-12-18",
        )
        self.assertEqual(result, 2.0)

    def test_parse_annual_dividends_groups_cash_amounts_by_ex_date_year(self) -> None:
        result = parse_annual_dividends(
            {
                "status": 200,
                "data": [
                    {
                        "date": "2025-07-02",
                        "stock_or_cache_dividend": "息",
                        "stock_and_cache_dividend": 5.8,
                    },
                    {
                        "date": "2026-07-02",
                        "stock_or_cache_dividend": "息",
                        "stock_and_cache_dividend": 7.17,
                    },
                    {
                        "date": "2026-07-02",
                        "stock_or_cache_dividend": "股",
                        "stock_and_cache_dividend": 2.0,
                    },
                    {
                        "date": "2024-07-02",
                        "stock_or_cache_dividend": "息",
                        "stock_and_cache_dividend": 1.0,
                    },
                ],
            },
            [2026, 2025],
        )
        self.assertEqual(result, {"2026": 7.17, "2025": 5.8})


if __name__ == "__main__":
    unittest.main()
