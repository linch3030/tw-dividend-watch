import unittest

from scripts.update_market import (
    parse_eps_rows,
    parse_annual_dividends,
    parse_etf_yield,
    parse_institutional_rows,
    parse_market_index,
    parse_number,
    parse_stock_month,
    parse_stock_name,
    parse_valuation_rows,
    parse_twse_date,
)


class MarketDataParsingTests(unittest.TestCase):
    def test_parse_number_handles_commas_and_signed_values(self) -> None:
        self.assertEqual(parse_number("1,234.50"), 1234.5)
        self.assertEqual(parse_number("-12.3"), -12.3)
        self.assertIsNone(parse_number("-"))
        self.assertIsNone(parse_number("X0.00"))

    def test_parse_twse_roc_date(self) -> None:
        self.assertEqual(parse_twse_date("115/12/18"), "2026-12-18")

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
