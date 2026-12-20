#!/usr/bin/env python3
"""Fetch public Taiwan market data for the configured default watchlist."""

from __future__ import annotations

import json
import re
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

import truststore

truststore.inject_into_ssl()

ROOT = Path(__file__).resolve().parents[1]
WATCHLIST_PATH = ROOT / "data" / "watchlist.json"
OUTPUT_PATH = ROOT / "data" / "market.json"
TWSE_BASE = "https://www.twse.com.tw/rwd/zh"
FINMIND_URL = "https://api.finmindtrade.com/api/v4/data"
TAIPEI = ZoneInfo("Asia/Taipei")
TIMEOUT_SECONDS = 30


class UpdateError(RuntimeError):
    """Raised when a public market data response is unavailable or invalid."""


def fetch_json(url: str) -> dict[str, Any]:
    request = Request(
        url,
        headers={
            "User-Agent": "tw-dividend-watch/1.0",
            "Accept": "application/json",
        },
    )
    try:
        with urlopen(request, timeout=TIMEOUT_SECONDS) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except (HTTPError, URLError, TimeoutError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise UpdateError(f"Unable to read public data from {url}: {error}") from error
    if not isinstance(payload, dict):
        raise UpdateError(f"Invalid JSON object returned by {url}")
    return payload


def parse_number(value: object) -> float | None:
    if not isinstance(value, (str, int, float)) or isinstance(value, bool):
        return None
    text = str(value).strip().replace(",", "")
    if not text or text in {"-", "--", "X"} or text.startswith("X"):
        return None
    match = re.search(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)", text)
    if not match:
        return None
    try:
        return float(match.group())
    except ValueError:
        return None


def parse_twse_date(value: object) -> str:
    if not isinstance(value, str):
        raise UpdateError(f"Invalid TWSE date: {value!r}")
    match = re.fullmatch(r"(\d{2,3})/(\d{1,2})/(\d{1,2})", value.strip())
    if not match:
        raise UpdateError(f"Unrecognized TWSE date: {value!r}")
    year, month, day = map(int, match.groups())
    return date(year + 1911, month, day).isoformat()


def parse_stock_month(payload: dict[str, Any]) -> list[dict[str, Any]]:
    if payload.get("stat") != "OK":
        raise UpdateError(f"TWSE stock history request failed: {payload.get('stat')}")
    fields = payload.get("fields")
    rows = payload.get("data")
    if not isinstance(fields, list) or not isinstance(rows, list):
        raise UpdateError("TWSE stock history response has no fields or data")
    indexes = {str(name): index for index, name in enumerate(fields)}
    required = ("日期", "開盤價", "最高價", "最低價", "收盤價", "漲跌價差")
    if any(name not in indexes for name in required):
        raise UpdateError("TWSE stock history response is missing required columns")

    parsed: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, list) or len(row) < len(fields):
            continue
        closing = parse_number(row[indexes["收盤價"]])
        if closing is None:
            continue
        parsed.append(
            {
                "date": parse_twse_date(row[indexes["日期"]]),
                "open": parse_number(row[indexes["開盤價"]]),
                "high": parse_number(row[indexes["最高價"]]),
                "low": parse_number(row[indexes["最低價"]]),
                "close": closing,
                "change": parse_number(row[indexes["漲跌價差"]]),
            }
        )
    return parsed


def parse_stock_name(payload: dict[str, Any], symbol: str) -> str | None:
    title = payload.get("title")
    if not isinstance(title, str):
        return None
    match = re.search(
        rf"(?:^|\s){re.escape(symbol)}\s+(.+?)\s+各日成交資訊",
        title,
    )
    return " ".join(match.group(1).split()) if match else None


def parse_valuation_rows(payload: dict[str, Any]) -> dict[str, dict[str, Any]]:
    if payload.get("stat") != "OK":
        raise UpdateError(f"TWSE valuation request failed: {payload.get('stat')}")
    fields = payload.get("fields")
    rows = payload.get("data")
    if not isinstance(fields, list) or not isinstance(rows, list):
        raise UpdateError("TWSE valuation response has no fields or data")
    indexes = {str(name): index for index, name in enumerate(fields)}
    required = ("股票代號", "股票名稱", "本益比", "殖利率(%)")
    if any(name not in indexes for name in required):
        raise UpdateError("TWSE valuation response is missing required columns")
    result: dict[str, dict[str, Any]] = {}
    for row in rows:
        if not isinstance(row, list) or len(row) < len(fields):
            continue
        symbol = str(row[indexes["股票代號"]]).strip()
        if not symbol:
            continue
        result[symbol] = {
            "name": str(row[indexes["股票名稱"]]).strip(),
            "pe": parse_number(row[indexes["本益比"]]),
            "dividend_yield": parse_number(row[indexes["殖利率(%)"]]),
        }
    return result


def parse_institutional_rows(
    payload: dict[str, Any], stock_symbols: set[str]
) -> dict[str, dict[str, int]]:
    if payload.get("stat") != "OK":
        raise UpdateError(f"TWSE institutional data request failed: {payload.get('stat')}")
    fields = payload.get("fields")
    rows = payload.get("data")
    if not isinstance(fields, list) or not isinstance(rows, list):
        raise UpdateError("TWSE institutional response has no fields or data")
    indexes = {str(name): index for index, name in enumerate(fields)}
    required = (
        "證券代號",
        "外陸資買賣超股數(不含外資自營商)",
        "投信買賣超股數",
        "自營商買賣超股數",
    )
    if any(name not in indexes for name in required):
        raise UpdateError("TWSE institutional response is missing required columns")
    result: dict[str, dict[str, int]] = {}
    for row in rows:
        if not isinstance(row, list) or len(row) < len(fields):
            continue
        symbol = str(row[indexes["證券代號"]]).strip()
        if symbol not in stock_symbols:
            continue
        values = [
            parse_number(row[indexes[field]]) for field in required[1:]
        ]
        if any(value is None for value in values):
            continue
        result[symbol] = {
            "foreign": int(values[0]),
            "investment_trust": int(values[1]),
            "dealer": int(values[2]),
        }
    return result


def parse_market_index(payload: dict[str, Any], data_date: str) -> dict[str, Any]:
    tables = payload.get("tables")
    if not isinstance(tables, list):
        raise UpdateError("TWSE index response has no tables")
    for table in tables:
        if not isinstance(table, dict) or "價格指數" not in str(table.get("title", "")):
            continue
        fields = table.get("fields")
        rows = table.get("data")
        if not isinstance(fields, list) or not isinstance(rows, list):
            continue
        indexes = {str(name): index for index, name in enumerate(fields)}
        required = ("指數", "收盤指數", "漲跌(+/-)", "漲跌點數", "漲跌百分比(%)")
        if any(name not in indexes for name in required):
            continue
        for row in rows:
            if not isinstance(row, list) or len(row) < len(fields):
                continue
            if str(row[indexes["指數"]]).strip() != "發行量加權股價指數":
                continue
            close = parse_number(row[indexes["收盤指數"]])
            points = parse_number(row[indexes["漲跌點數"]])
            percent = parse_number(row[indexes["漲跌百分比(%)"]])
            if close is None or points is None or percent is None:
                raise UpdateError("TWSE index row contains invalid numeric values")
            sign_text = str(row[indexes["漲跌(+/-)"]])
            sign = -1 if "-" in sign_text or "green" in sign_text.lower() else 1
            return {
                "name": "發行量加權股價指數",
                "close": close,
                "change": sign * abs(points),
                "change_pct": percent,
                "date": data_date,
            }
    raise UpdateError(f"TWSE index data for {data_date} was not found")


def parse_eps_rows(payload: dict[str, Any]) -> list[dict[str, Any]]:
    if payload.get("status") != 200 or not isinstance(payload.get("data"), list):
        raise UpdateError(f"FinMind EPS request failed: {payload.get('msg')}")
    rows: list[dict[str, Any]] = []
    for item in payload["data"]:
        if not isinstance(item, dict) or str(item.get("type", "")).upper() != "EPS":
            continue
        value = parse_number(item.get("value"))
        period = item.get("date")
        if value is not None and isinstance(period, str):
            rows.append({"date": period, "value": value})
    return sorted(rows, key=lambda row: row["date"])[-4:]


def parse_etf_yield(
    payload: dict[str, Any], close: float | None, data_date: str
) -> float | None:
    if payload.get("status") != 200 or not isinstance(payload.get("data"), list):
        raise UpdateError(f"FinMind ETF distribution request failed: {payload.get('msg')}")
    if close is None or close <= 0:
        return None
    end_date = date.fromisoformat(data_date)
    start_date = end_date - timedelta(days=365)
    distributions: list[float] = []
    for row in payload["data"]:
        if not isinstance(row, dict) or row.get("stock_or_cache_dividend") != "息":
            continue
        event_date = row.get("date")
        if not isinstance(event_date, str):
            continue
        parsed_date = date.fromisoformat(event_date)
        amount = parse_number(row.get("stock_and_cache_dividend"))
        if start_date < parsed_date <= end_date and amount is not None and amount >= 0:
            distributions.append(amount)
    if not distributions:
        return None
    return sum(distributions) / close * 100


def parse_annual_dividends(
    payload: dict[str, Any], years: list[int]
) -> dict[str, float]:
    if payload.get("status") != 200 or not isinstance(payload.get("data"), list):
        raise UpdateError(f"FinMind annual dividend request failed: {payload.get('msg')}")
    totals = {str(year): 0.0 for year in years}
    for row in payload["data"]:
        if not isinstance(row, dict) or row.get("stock_or_cache_dividend") != "息":
            continue
        event_date = row.get("date")
        if not isinstance(event_date, str):
            raise UpdateError("FinMind returned a cash dividend without a date")
        year = str(date.fromisoformat(event_date).year)
        if year not in totals:
            continue
        amount = parse_number(row.get("stock_and_cache_dividend"))
        if amount is None or amount < 0:
            raise UpdateError(f"FinMind returned an invalid cash dividend for {event_date}")
        totals[year] += amount
    return totals


def read_symbols() -> list[str]:
    try:
        config = json.loads(WATCHLIST_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise UpdateError(f"Cannot read {WATCHLIST_PATH}: {error}") from error
    symbols = config.get("symbols") if isinstance(config, dict) else None
    if not isinstance(symbols, list) or not symbols:
        raise UpdateError("data/watchlist.json must contain a non-empty symbols array")
    result: list[str] = []
    for item in symbols:
        if not isinstance(item, str):
            raise UpdateError(f"Invalid stock symbol: {item!r}")
        symbol = item.strip()
        if not re.fullmatch(r"\d{4,6}", symbol):
            raise UpdateError(f"Invalid Taiwan stock symbol: {item!r}")
        if symbol not in result:
            result.append(symbol)
    return result


def month_start(value: date, offset: int) -> date:
    month_index = value.year * 12 + value.month - 1 + offset
    return date(month_index // 12, month_index % 12 + 1, 1)


def twse_request(endpoint: str, params: dict[str, str]) -> dict[str, Any]:
    return fetch_json(f"{TWSE_BASE}/{endpoint}?{urlencode(params)}")


def finmind_request(dataset: str, symbol: str, start_date: str) -> dict[str, Any]:
    return fetch_json(
        f"{FINMIND_URL}?{urlencode({'dataset': dataset, 'data_id': symbol, 'start_date': start_date})}"
    )


def collect_market_data(symbols: list[str], today: date) -> dict[str, Any]:
    histories: dict[str, list[dict[str, Any]]] = {}
    stock_names: dict[str, str] = {}
    for symbol in symbols:
        by_date: dict[str, dict[str, Any]] = {}
        for offset in range(-5, 1):
            month = month_start(today, offset)
            payload = twse_request(
                "afterTrading/STOCK_DAY",
                {
                    "date": month.strftime("%Y%m%d"),
                    "stockNo": symbol,
                    "response": "json",
                },
            )
            stock_name = parse_stock_name(payload, symbol)
            if stock_name:
                stock_names[symbol] = stock_name
            for row in parse_stock_month(payload):
                by_date[row["date"]] = row
            time.sleep(0.1)
        histories[symbol] = sorted(by_date.values(), key=lambda row: row["date"])[-120:]

    available_dates = sorted(
        {
            row["date"]
            for history in histories.values()
            for row in history
        }
    )
    if not available_dates:
        raise UpdateError("No daily prices were returned for the configured symbols")
    data_date = available_dates[-1]

    valuation_payload = twse_request(
        "afterTrading/BWIBBU_ALL",
        {"date": data_date.replace("-", ""), "response": "json"},
    )
    valuations = parse_valuation_rows(valuation_payload)

    trading_dates = [value for value in available_dates if value <= data_date][-5:]
    institutional_by_date: dict[str, dict[str, dict[str, int]]] = {}
    symbol_set = set(symbols)
    for trading_date in trading_dates:
        daily_payload = twse_request(
            "fund/T86",
            {
                "date": trading_date.replace("-", ""),
                "selectType": "ALLBUT0999",
                "response": "json",
            },
        )
        institutional_by_date[trading_date] = parse_institutional_rows(
            daily_payload, symbol_set
        )
        time.sleep(0.1)

    index_payload = twse_request(
        "afterTrading/MI_INDEX",
        {"date": data_date.replace("-", ""), "type": "IND", "response": "json"},
    )
    market_index = parse_market_index(index_payload, data_date)

    start_eps_date = (today - timedelta(days=365 * 2)).isoformat()
    dividend_years = [date.fromisoformat(data_date).year, date.fromisoformat(data_date).year - 1]
    start_dividend_date = f"{dividend_years[-1]}-01-01"
    symbol_data: dict[str, dict[str, Any]] = {}
    for symbol in symbols:
        history = [row for row in histories[symbol] if row["date"] <= data_date]
        quote = history[-1] if history else None
        previous_close = history[-2]["close"] if len(history) > 1 else None
        change = quote["change"] if quote else None
        change_pct = (
            change / previous_close * 100
            if change is not None and previous_close
            else None
        )
        institutional = [
            {
                "date": trading_date,
                **institutional_by_date[trading_date][symbol],
            }
            for trading_date in trading_dates
            if symbol in institutional_by_date[trading_date]
        ]
        foreign_net = sum(item["foreign"] for item in institutional) if institutional else None
        eps_payload = finmind_request(
            "TaiwanStockFinancialStatements", symbol, start_eps_date
        )
        time.sleep(0.1)
        dividend_payload = finmind_request(
            "TaiwanStockDividendResult", symbol, start_dividend_date
        )
        annual_dividends = parse_annual_dividends(dividend_payload, dividend_years)
        time.sleep(0.1)
        valuation = valuations.get(symbol, {})
        dividend_yield = valuation.get("dividend_yield")
        is_etf = symbol.startswith("00")
        if is_etf and dividend_yield is None:
            dividend_yield = parse_etf_yield(
                dividend_payload,
                quote["close"] if quote else None,
                data_date,
            )
        symbol_data[symbol] = {
            "name": stock_names.get(symbol, valuation.get("name", symbol)),
            "quote": (
                {
                    "date": quote["date"],
                    "close": quote["close"],
                    "change": change,
                    "change_pct": change_pct,
                    "volume": quote.get("volume"),
                }
                if quote
                else None
            ),
            "valuation": {
                "pe": valuation.get("pe"),
                "pe_applicability": "不適用" if is_etf else None,
                "dividend_yield": dividend_yield,
                "yield_method": "近12個月現金配息合計／收盤價" if is_etf else None,
                "date": data_date,
            },
            "foreign_5d_net": foreign_net,
            "foreign_5d_days": len(institutional),
            "annual_dividends": annual_dividends,
            "price_history": history,
            "institutional": institutional,
            "eps": parse_eps_rows(eps_payload),
        }

    return {
        "updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "data_date": data_date,
        "dividend_years": dividend_years,
        "sources": {
            "market_index": "證交所公開資料（MI_INDEX）",
            "prices": "證交所公開資料（STOCK_DAY）",
            "valuation": (
                "證交所公開資料（BWIBBU_ALL）；ETF 殖利率採 FinMind 近12個月現金配息合計／收盤價"
            ),
            "institutional": "證交所公開資料（T86）",
            "eps": "FinMind 公開資料（TaiwanStockFinancialStatements）",
            "dividends": "FinMind 公開資料（TaiwanStockDividendResult，依除息日加總現金配息）",
        },
        "market_index": market_index,
        "symbols": symbol_data,
    }


def main() -> None:
    symbols = read_symbols()
    payload = collect_market_data(symbols, datetime.now(TAIPEI).date())
    if OUTPUT_PATH.exists():
        try:
            previous = json.loads(OUTPUT_PATH.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as error:
            raise UpdateError(f"Cannot read existing market snapshot: {error}") from error
        previous_date = previous.get("data_date") if isinstance(previous, dict) else None
        if isinstance(previous_date, str) and previous_date > payload["data_date"]:
            print(
                f"No new trading session; keeping the existing "
                f"{previous_date} snapshot."
            )
            return
        if (
            previous_date == payload["data_date"]
            and isinstance(previous, dict)
            and {key: value for key, value in previous.items() if key != "updated_at"}
            == {key: value for key, value in payload.items() if key != "updated_at"}
        ):
            print(f"Market data for {payload['data_date']} is unchanged.")
            return
    temporary_path = OUTPUT_PATH.with_suffix(".json.tmp")
    temporary_path.write_text(
        json.dumps(payload, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    temporary_path.replace(OUTPUT_PATH)
    print(
        f"Wrote {len(payload['symbols'])} symbols for {payload['data_date']} "
        f"to {OUTPUT_PATH.relative_to(ROOT)}"
    )


if __name__ == "__main__":
    main()
