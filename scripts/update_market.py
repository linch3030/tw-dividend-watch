#!/usr/bin/env python3
"""Fetch public Taiwan market data for the configured default watchlist."""

from __future__ import annotations

import json
import math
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
SCREENER_OUTPUT_PATH = ROOT / "data" / "screener.json"
SCREENER_HISTORY_OUTPUT_PATH = ROOT / "data" / "screener_history.json"
MOVING_AVERAGE_HISTORY_DAYS = 61
TWSE_BASE = "https://www.twse.com.tw/rwd/zh"
TWSE_OPENAPI_BASE = "https://openapi.twse.com.tw/v1"
TPEX_OPENAPI_BASE = "https://www.tpex.org.tw/openapi/v1"
TPEX_BASE = "https://www.tpex.org.tw/www/zh-tw"
FINMIND_URL = "https://api.finmindtrade.com/api/v4/data"
TAIPEI = ZoneInfo("Asia/Taipei")
TIMEOUT_SECONDS = 30
MAX_FETCH_ATTEMPTS = 3
FETCH_RETRY_BASE_DELAY_SECONDS = 2


class UpdateError(RuntimeError):
    """Raised when a public market data response is unavailable or invalid."""


def fetch_json_payload(
    url: str,
    data: bytes | None = None,
    extra_headers: dict[str, str] | None = None,
) -> Any:
    request = Request(
        url,
        data=data,
        headers={
            "User-Agent": "tw-dividend-watch/1.0",
            "Accept": "application/json",
            **(extra_headers or {}),
        },
    )
    for attempt in range(1, MAX_FETCH_ATTEMPTS + 1):
        try:
            with urlopen(request, timeout=TIMEOUT_SECONDS) as response:
                return json.loads(response.read().decode("utf-8"))
        except HTTPError as error:
            error.close()
            if error.code not in {408, 425, 429} and not 500 <= error.code < 600:
                raise UpdateError(f"Unable to read public data from {url}: {error}") from error
            if attempt == MAX_FETCH_ATTEMPTS:
                raise UpdateError(f"Unable to read public data from {url}: {error}") from error
        except (URLError, TimeoutError) as error:
            if attempt == MAX_FETCH_ATTEMPTS:
                raise UpdateError(f"Unable to read public data from {url}: {error}") from error
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise UpdateError(f"Unable to read public data from {url}: {error}") from error

        time.sleep(FETCH_RETRY_BASE_DELAY_SECONDS * 2 ** (attempt - 1))

    raise AssertionError("Fetch retry loop exited without a response or error")


def fetch_json(url: str) -> dict[str, Any]:
    payload = fetch_json_payload(url)
    if not isinstance(payload, dict):
        raise UpdateError(f"Invalid JSON object returned by {url}")
    return payload


def fetch_json_list(url: str) -> list[Any]:
    payload = fetch_json_payload(url)
    if not isinstance(payload, list):
        raise UpdateError(f"Invalid JSON array returned by {url}")
    return payload


def fetch_json_post_list(url: str, data: dict[str, str]) -> list[Any]:
    payload = fetch_json_payload(
        url,
        urlencode(data).encode("utf-8"),
        {"Content-Type": "application/x-www-form-urlencoded"},
    )
    if not isinstance(payload, list):
        raise UpdateError(f"Invalid JSON array returned by {url}")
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


def parse_roc_compact_date(value: object) -> str:
    if not isinstance(value, str):
        raise UpdateError(f"Invalid compact ROC date: {value!r}")
    match = re.fullmatch(r"(\d{3})(\d{2})(\d{2})", value.strip())
    if not match:
        raise UpdateError(f"Unrecognized compact ROC date: {value!r}")
    year, month, day = map(int, match.groups())
    return date(year + 1911, month, day).isoformat()


def parse_roc_chinese_date(value: object) -> str:
    if not isinstance(value, str):
        raise UpdateError(f"Invalid Chinese ROC date: {value!r}")
    match = re.fullmatch(r"(\d{2,3})年(\d{1,2})月(\d{1,2})日", value.strip())
    if not match:
        raise UpdateError(f"Unrecognized Chinese ROC date: {value!r}")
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
        foreign = parse_number(row[indexes[required[1]]])
        investment_trust = parse_number(row[indexes[required[2]]])
        dealer = parse_number(row[indexes[required[3]]])
        if foreign is None or investment_trust is None or dealer is None:
            continue
        result[symbol] = {
            "foreign": int(foreign),
            "investment_trust": int(investment_trust),
            "dealer": int(dealer),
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
        if not isinstance(row, dict) or row.get("stock_or_cache_dividend") not in {"息", "除息"}:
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


def parse_twse_etf_distributions(
    payload: dict[str, Any], data_date: str
) -> dict[str, float]:
    if payload.get("stat") not in {None, "OK"}:
        raise UpdateError(f"TWSE ETF distribution request failed: {payload.get('stat')}")
    fields = payload.get("fields")
    rows = payload.get("data")
    if not isinstance(fields, list) or not isinstance(rows, list):
        raise UpdateError("TWSE ETF distribution response has no fields or data")
    indexes = {str(name): index for index, name in enumerate(fields)}
    amount_field = next(
        (name for name in indexes if name.startswith("收益分配金額")), None
    )
    required = ("證券代號", "除息交易日")
    if amount_field is None or any(name not in indexes for name in required):
        raise UpdateError("TWSE ETF distribution response is missing required columns")

    end_date = date.fromisoformat(data_date)
    start_date = end_date - timedelta(days=365)
    result: dict[str, float] = {}
    for row in rows:
        if not isinstance(row, list) or len(row) < len(fields):
            continue
        symbol = str(row[indexes["證券代號"]]).strip()
        if not symbol.startswith("00"):
            continue
        ex_date = date.fromisoformat(
            parse_roc_chinese_date(row[indexes["除息交易日"]])
        )
        amount = parse_number(row[indexes[amount_field]])
        if start_date < ex_date <= end_date and amount is not None and amount >= 0:
            result[symbol] = result.get(symbol, 0.0) + amount
    return result


def parse_tpex_etf_distributions(
    payload: list[Any], data_date: str
) -> dict[str, float]:
    end_date = date.fromisoformat(data_date)
    start_date = end_date - timedelta(days=365)
    result: dict[str, float] = {}
    for row in payload:
        if not isinstance(row, dict):
            continue
        required = ("stockNo", "divDate", "amount")
        if any(field not in row for field in required):
            raise UpdateError("TPEx ETF distribution response is missing required fields")
        symbol = str(row["stockNo"]).strip()
        if not symbol.startswith("00"):
            continue
        ex_date = date.fromisoformat(parse_roc_chinese_date(row["divDate"]))
        amount = parse_number(row["amount"])
        if start_date < ex_date <= end_date and amount is not None and amount >= 0:
            result[symbol] = result.get(symbol, 0.0) + amount
    return result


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


def parse_twse_screener_quotes(
    payload: dict[str, Any], data_date: str
) -> dict[str, dict[str, Any]]:
    tables = payload.get("tables")
    if not isinstance(tables, list):
        raise UpdateError("TWSE screener quote response has no tables")
    for table in tables:
        if not isinstance(table, dict) or "每日收盤行情(全部)" not in str(table.get("title", "")):
            continue
        fields = table.get("fields")
        rows = table.get("data")
        if not isinstance(fields, list) or not isinstance(rows, list):
            continue
        indexes = {str(name): index for index, name in enumerate(fields)}
        required = ("證券代號", "證券名稱", "收盤價", "漲跌(+/-)", "漲跌價差")
        if any(name not in indexes for name in required):
            raise UpdateError("TWSE screener quote response is missing required columns")
        result: dict[str, dict[str, Any]] = {}
        for row in rows:
            if not isinstance(row, list) or len(row) < len(fields):
                continue
            symbol = str(row[indexes["證券代號"]]).strip()
            close = parse_number(row[indexes["收盤價"]])
            if not symbol or close is None:
                continue
            sign_text = re.sub(r"<[^>]*>", "", str(row[indexes["漲跌(+/-)"]])).strip()
            raw_change = parse_number(row[indexes["漲跌價差"]])
            change = None
            if raw_change is not None and sign_text != "X":
                change = -abs(raw_change) if sign_text.startswith("-") else abs(raw_change)
            previous_close = close - change if change is not None else None
            change_pct = (
                change / previous_close * 100
                if change is not None and previous_close is not None and previous_close > 0
                else None
            )
            result[symbol] = {
                "name": str(row[indexes["證券名稱"]]).strip(),
                "close": close,
                "change_pct": change_pct,
                "date": data_date,
            }
        return result
    raise UpdateError(f"TWSE screener quote table for {data_date} was not found")


def parse_tpex_screener_quotes(
    payload: list[Any],
) -> tuple[str, dict[str, dict[str, Any]]]:
    if not payload:
        raise UpdateError("TPEx screener quote response is empty")
    result: dict[str, dict[str, Any]] = {}
    dates: set[str] = set()
    required = ("Date", "SecuritiesCompanyCode", "CompanyName", "Close", "Change")
    for row in payload:
        if not isinstance(row, dict):
            continue
        if any(field not in row for field in required):
            raise UpdateError("TPEx screener quote response is missing required fields")
        dates.add(parse_roc_compact_date(row["Date"]))
        symbol = str(row["SecuritiesCompanyCode"]).strip()
        close = parse_number(row["Close"])
        change = parse_number(row["Change"])
        if not symbol or close is None:
            continue
        previous_close = close - change if change is not None else None
        result[symbol] = {
            "name": str(row["CompanyName"]).strip(),
            "close": close,
            "change_pct": (
                change / previous_close * 100
                if change is not None and previous_close is not None and previous_close > 0
                else None
            ),
            "date": parse_roc_compact_date(row["Date"]),
        }
    if len(dates) != 1:
        raise UpdateError("TPEx screener quote response contains mixed trading dates")
    return dates.pop(), result


def parse_tpex_valuation_rows(payload: list[Any]) -> dict[str, dict[str, Any]]:
    if not payload:
        raise UpdateError("TPEx valuation response is empty")
    result: dict[str, dict[str, Any]] = {}
    for row in payload:
        if not isinstance(row, dict):
            continue
        required = (
            "Date",
            "SecuritiesCompanyCode",
            "CompanyName",
            "PriceEarningRatio",
            "YieldRatio",
        )
        if any(field not in row for field in required):
            raise UpdateError("TPEx valuation response is missing required fields")
        symbol = str(row["SecuritiesCompanyCode"]).strip()
        if not symbol:
            continue
        result[symbol] = {
            "name": str(row["CompanyName"]).strip(),
            "pe": parse_number(row["PriceEarningRatio"]),
            "dividend_yield": parse_number(row["YieldRatio"]),
            "date": parse_roc_compact_date(row["Date"]),
        }
    return result


def parse_twse_company_symbols(payload: list[Any]) -> dict[str, str]:
    if not payload:
        raise UpdateError("TWSE listed-company response is empty")
    result: dict[str, str] = {}
    for row in payload:
        if not isinstance(row, dict):
            continue
        symbol = str(row.get("公司代號", "")).strip()
        name = str(row.get("公司簡稱", "")).strip()
        if symbol and name:
            result[symbol] = name
    if not result:
        raise UpdateError("TWSE listed-company response contains no stock symbols")
    return result


def parse_tpex_company_symbols(payload: list[Any]) -> dict[str, str]:
    if not payload:
        raise UpdateError("TPEx listed-company response is empty")
    result: dict[str, str] = {}
    for row in payload:
        if not isinstance(row, dict):
            continue
        symbol = str(row.get("SecuritiesCompanyCode", "")).strip()
        name = str(row.get("CompanyAbbreviation") or row.get("CompanyName") or "").strip()
        if symbol and name:
            result[symbol] = name
    if not result:
        raise UpdateError("TPEx listed-company response contains no stock symbols")
    return result


def is_common_stock_symbol(symbol: str) -> bool:
    return re.fullmatch(r"\d{4}", symbol) is not None


def parse_tpex_foreign_net(payload: dict[str, Any]) -> dict[str, int]:
    if str(payload.get("stat", "")).lower() != "ok":
        raise UpdateError(f"TPEx institutional request failed: {payload.get('stat')}")
    tables = payload.get("tables")
    if not isinstance(tables, list):
        raise UpdateError("TPEx institutional response has no tables")
    for table in tables:
        if not isinstance(table, dict) or "三大法人買賣明細" not in str(table.get("title", "")):
            continue
        fields = table.get("fields")
        rows = table.get("data")
        if not isinstance(fields, list) or not isinstance(rows, list):
            raise UpdateError("TPEx institutional response has no fields or rows")
        if fields[:5] != ["代號", "名稱", "買進股數", "賣出股數", "買賣超股數"]:
            raise UpdateError("TPEx institutional response has an unexpected foreign-investor column layout")
        result: dict[str, int] = {}
        for row in rows:
            if not isinstance(row, list) or len(row) < 5:
                continue
            symbol = str(row[0]).strip()
            net = parse_number(row[4])
            if symbol and net is not None:
                result[symbol] = int(net)
        return result
    raise UpdateError("TPEx institutional response has no daily trading table")


def foreign_buy_streak(daily_net_buys: list[int]) -> int:
    streak = 0
    for net_buy in reversed(daily_net_buys):
        if net_buy <= 0:
            break
        streak += 1
    return streak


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


def collect_screener_data(
    data_date: str, trading_dates: list[str]
) -> dict[str, Any]:
    if not trading_dates or trading_dates[-1] != data_date:
        raise UpdateError("Screener trading dates must end on the latest market date")

    twse_symbols = parse_twse_company_symbols(
        fetch_json_list(f"{TWSE_OPENAPI_BASE}/opendata/t187ap03_L")
    )
    tpex_symbols = parse_tpex_company_symbols(
        fetch_json_list(f"{TPEX_OPENAPI_BASE}/mopsfin_t187ap03_O")
    )

    twse_quotes_payload = twse_request(
        "afterTrading/MI_INDEX",
        {"date": data_date.replace("-", ""), "type": "ALL", "response": "json"},
    )
    twse_quotes = parse_twse_screener_quotes(twse_quotes_payload, data_date)
    tpex_quote_date, tpex_quotes = parse_tpex_screener_quotes(
        fetch_json_list(f"{TPEX_OPENAPI_BASE}/tpex_mainboard_quotes")
    )
    if tpex_quote_date != data_date:
        raise UpdateError(
            f"TPEx quote date {tpex_quote_date} does not match market date {data_date}"
        )

    twse_valuations = parse_valuation_rows(
        twse_request(
            "afterTrading/BWIBBU_ALL",
            {"date": data_date.replace("-", ""), "response": "json"},
        )
    )
    tpex_valuations = parse_tpex_valuation_rows(
        fetch_json_list(f"{TPEX_OPENAPI_BASE}/tpex_mainboard_peratio_analysis")
    )
    tpex_valuations = {
        symbol: row
        for symbol, row in tpex_valuations.items()
        if row["date"] == data_date
    }

    quotes: dict[str, dict[str, Any]] = {
        symbol: {**row, "market": "上市"}
        for symbol, row in twse_quotes.items()
    }
    quotes.update(
        {
            symbol: {**row, "market": "上櫃"}
            for symbol, row in tpex_quotes.items()
        }
    )
    universe = {
        symbol: {
            **quote,
            "name": quote["name"] or twse_symbols.get(symbol) or tpex_symbols.get(symbol, symbol),
            "market": (
                "上市"
                if symbol in twse_symbols or quote["market"] == "上市"
                else "上櫃"
            ),
            "is_etf": symbol.startswith("00"),
        }
        for symbol, quote in quotes.items()
        if symbol.startswith("00")
        or (
            is_common_stock_symbol(symbol)
            and (symbol in twse_symbols or symbol in tpex_symbols)
        )
    }

    foreign_by_date: dict[str, dict[str, int]] = {}
    market_symbols = set(universe)
    for trading_date in trading_dates:
        twse_institutional = parse_institutional_rows(
            twse_request(
                "fund/T86",
                {
                    "date": trading_date.replace("-", ""),
                    "selectType": "ALLBUT0999",
                    "response": "json",
                },
            ),
            market_symbols,
        )
        tpex_institutional = parse_tpex_foreign_net(
            fetch_json(
                f"{TPEX_BASE}/insti/dailyTrade?"
                f"{urlencode({'type': 'Daily', 'sect': 'EW', 'date': date.fromisoformat(trading_date).strftime('%Y/%m/%d'), 'id': '', 'response': 'json'})}"
            )
        )
        foreign_by_date[trading_date] = {
            symbol: row["foreign"] for symbol, row in twse_institutional.items()
        }
        foreign_by_date[trading_date].update(tpex_institutional)
        time.sleep(0.1)

    year = date.fromisoformat(data_date).year
    twse_etf_distributions = parse_twse_etf_distributions(
        twse_request(
            "ETF/etfDiv",
            {
                "stkNo": "",
                "startDate": "2013",
                "endDate": str(year),
                "response": "json",
            },
        ),
        data_date,
    )
    tpex_etf_distributions = parse_tpex_etf_distributions(
        fetch_json_post_list(
            "https://info.tpex.org.tw/api/etfExDiv",
            {
                "stkNo": "",
                "startDate": (
                    date.fromisoformat(data_date) - timedelta(days=365)
                ).strftime("%Y%m%d"),
                "endDate": date.fromisoformat(data_date).strftime("%Y%m%d"),
                "lang": "zh-tw",
            },
        ),
        data_date,
    )

    stocks: list[dict[str, Any]] = []
    for symbol, item in universe.items():
        is_etf = item["is_etf"]
        if is_etf:
            pe = None
            distributions = (
                twse_etf_distributions
                if item["market"] == "上市"
                else tpex_etf_distributions
            )
            total_distribution = distributions.get(symbol)
            dividend_yield = (
                total_distribution / item["close"] * 100
                if total_distribution is not None and item["close"] > 0
                else None
            )
        else:
            valuation = (
                twse_valuations.get(symbol, {})
                if item["market"] == "上市"
                else tpex_valuations.get(symbol, {})
            )
            pe = valuation.get("pe")
            dividend_yield = valuation.get("dividend_yield")
        daily_net_buys = [
            foreign_by_date[trading_date].get(symbol, 0)
            for trading_date in trading_dates
        ]
        stocks.append(
            {
                "symbol": symbol,
                "name": item["name"],
                "market": item["market"],
                "is_etf": is_etf,
                "close": item["close"],
                "change_pct": item["change_pct"],
                "dividend_yield": dividend_yield,
                "pe": pe,
                "foreign_5d_net": sum(daily_net_buys),
                "foreign_streak": foreign_buy_streak(daily_net_buys),
            }
        )
    stocks.sort(key=lambda row: row["symbol"])

    return {
        "schema_version": 1,
        "updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "data_date": data_date,
        "trading_dates": trading_dates,
        "sources": {
            "quotes": "TWSE MI_INDEX、TPEx OpenAPI tpex_mainboard_quotes",
            "valuation": "TWSE BWIBBU_ALL、TPEx OpenAPI tpex_mainboard_peratio_analysis",
            "institutional": "TWSE T86、TPEx insti/dailyTrade",
            "etf_yield": "TWSE ETF/etfDiv、TPEx ETF 除息資料，近 12 個月收益分配／收盤價",
            "listed_symbols": "TWSE、TPEx 公司基本資料",
        },
        "stocks": stocks,
    }


def update_screener_price_history(
    history_payload: dict[str, Any] | None,
    screener_payload: dict[str, Any],
) -> dict[str, Any]:
    data_date = screener_payload.get("data_date")
    stocks = screener_payload.get("stocks")
    if not isinstance(data_date, str) or not isinstance(stocks, list):
        raise UpdateError("Screener data is missing its date or stock rows")
    try:
        parsed_data_date = date.fromisoformat(data_date)
    except ValueError as error:
        raise UpdateError(f"Invalid screener data date: {data_date!r}") from error
    if parsed_data_date.isoformat() != data_date:
        raise UpdateError(f"Invalid screener data date: {data_date!r}")

    trading_dates: list[str] = []
    symbols: dict[str, list[dict[str, Any]]] = {}
    if history_payload is not None:
        if (
            history_payload.get("schema_version") != 1
            or not isinstance(history_payload.get("trading_dates"), list)
            or not isinstance(history_payload.get("symbols"), dict)
        ):
            raise UpdateError("Existing screener price history has an invalid format")
        trading_dates = history_payload["trading_dates"]
        previous_symbols = history_payload["symbols"]
        for day in trading_dates:
            try:
                if not isinstance(day, str) or date.fromisoformat(day).isoformat() != day:
                    raise ValueError
            except ValueError as error:
                raise UpdateError(
                    "Existing screener price history has invalid trading dates"
                ) from error
        history_date = history_payload.get("data_date")
        try:
            if (
                not isinstance(history_date, str)
                or date.fromisoformat(history_date).isoformat() != history_date
                or history_date not in trading_dates
            ):
                raise ValueError
        except ValueError as error:
            raise UpdateError("Existing screener price history has an invalid data date") from error
        if history_date > data_date:
            raise UpdateError(
                f"Screener history date {history_date} is newer than {data_date}"
            )
        for symbol, rows in previous_symbols.items():
            if not isinstance(symbol, str) or not isinstance(rows, list):
                raise UpdateError("Existing screener price history has invalid symbols")
            for row in rows:
                row_date = row.get("date") if isinstance(row, dict) else None
                if (
                    not isinstance(row, dict)
                    or not isinstance(row_date, str)
                    or not isinstance(row.get("close"), (int, float))
                    or isinstance(row.get("close"), bool)
                    or not math.isfinite(row["close"])
                    or row["close"] <= 0
                ):
                    raise UpdateError(
                        f"Existing screener price history for {symbol} is invalid"
                    )
                try:
                    if date.fromisoformat(row_date).isoformat() != row_date:
                        raise ValueError
                except ValueError as error:
                    raise UpdateError(
                        f"Existing screener price history for {symbol} has an invalid date"
                    ) from error
                if row_date > history_date:
                    raise UpdateError(
                        f"Existing screener price history for {symbol} is newer than its data date"
                    )
        symbols = {symbol: list(rows) for symbol, rows in previous_symbols.items()}

    for stock in stocks:
        if not isinstance(stock, dict) or not isinstance(stock.get("symbol"), str):
            raise UpdateError("Screener data contains an invalid stock row")
        symbol = stock["symbol"]
        rows = {row["date"]: row for row in symbols.get(symbol, [])}
        close = stock.get("close")
        if (
            isinstance(close, (int, float))
            and not isinstance(close, bool)
            and math.isfinite(close)
            and close > 0
        ):
            rows[data_date] = {"date": data_date, "close": float(close)}
        else:
            rows.pop(data_date, None)
        symbols[symbol] = [
            rows[day] for day in sorted(rows)[-MOVING_AVERAGE_HISTORY_DAYS:]
        ]

    trading_dates = sorted(set(trading_dates) | {data_date})[
        -MOVING_AVERAGE_HISTORY_DAYS:
    ]
    return {
        "schema_version": 1,
        "updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "data_date": data_date,
        "trading_dates": trading_dates,
        "symbols": symbols,
    }


def add_moving_average_signals(
    screener_payload: dict[str, Any],
    history_payload: dict[str, Any],
) -> dict[str, Any]:
    data_date = screener_payload["data_date"]
    history_symbols = history_payload["symbols"]
    stocks = []
    for stock in screener_payload["stocks"]:
        symbol_history = history_symbols.get(stock["symbol"], [])
        ready = (
            len(symbol_history) >= MOVING_AVERAGE_HISTORY_DAYS
            and symbol_history[-1]["date"] == data_date
        )
        ma20 = ma60 = None
        crossed_up = False
        if ready:
            closes = [row["close"] for row in symbol_history]
            ma20_previous = sum(closes[-21:-1]) / 20
            ma20 = sum(closes[-20:]) / 20
            ma60_previous = sum(closes[-61:-1]) / 60
            ma60 = sum(closes[-60:]) / 60
            close = stock.get("close")
            crossed_up = (
                isinstance(close, (int, float))
                and not isinstance(close, bool)
                and math.isfinite(close)
                and close > max(ma20, ma60)
                and ma20_previous <= ma60_previous
                and ma20 > ma60
                and ma20 > ma20_previous
                and ma60 > ma60_previous
            )
        stocks.append(
            {
                **stock,
                "ma20": ma20,
                "ma60": ma60,
                "ma_20_60_ready": ready,
                "golden_cross_20_60": crossed_up,
            }
        )

    trading_days = len(history_payload["trading_dates"])
    return {
        **screener_payload,
        "moving_average_history": {
            "trading_days": trading_days,
            "required_trading_days": MOVING_AVERAGE_HISTORY_DAYS,
            "ready": trading_days >= MOVING_AVERAGE_HISTORY_DAYS,
        },
        "stocks": stocks,
    }


def read_snapshot(path: Path) -> dict[str, Any] | None:
    if not path.exists():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise UpdateError(f"Cannot read existing snapshot {path}: {error}") from error
    if not isinstance(payload, dict):
        raise UpdateError(f"Existing snapshot {path} is not a JSON object")
    return payload


def write_snapshot(path: Path, payload: dict[str, Any]) -> None:
    temporary_path = path.with_suffix(".json.tmp")
    temporary_path.write_text(
        json.dumps(payload, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    temporary_path.replace(path)


def main() -> None:
    symbols = read_symbols()
    payload = collect_market_data(symbols, datetime.now(TAIPEI).date())
    previous_market = read_snapshot(OUTPUT_PATH)
    previous_screener = read_snapshot(SCREENER_OUTPUT_PATH)
    previous_screener_history = read_snapshot(SCREENER_HISTORY_OUTPUT_PATH)
    previous_market_date = previous_market.get("data_date") if previous_market else None
    if isinstance(previous_market_date, str) and previous_market_date > payload["data_date"]:
        print(
            f"No new trading session; keeping existing "
            f"{previous_market_date} snapshots."
        )
        return

    market_unchanged = (
        isinstance(previous_market, dict)
        and previous_market_date == payload["data_date"]
        and {key: value for key, value in previous_market.items() if key != "updated_at"}
        == {key: value for key, value in payload.items() if key != "updated_at"}
    )
    screener_unchanged = (
        isinstance(previous_screener, dict)
        and previous_screener.get("schema_version") == 1
        and previous_screener.get("data_date") == payload["data_date"]
        and market_unchanged
        and isinstance(previous_screener.get("moving_average_history"), dict)
        and isinstance(previous_screener_history, dict)
        and previous_screener_history.get("schema_version") == 1
        and previous_screener_history.get("data_date") == payload["data_date"]
        and isinstance(previous_screener_history.get("trading_dates"), list)
        and isinstance(previous_screener_history.get("symbols"), dict)
    )
    if market_unchanged and screener_unchanged:
        print(f"Market and screener data for {payload['data_date']} are unchanged.")
        return

    if not market_unchanged:
        write_snapshot(OUTPUT_PATH, payload)
        print(
            f"Wrote {len(payload['symbols'])} watchlist symbols for {payload['data_date']} "
            f"to {OUTPUT_PATH.relative_to(ROOT)}"
        )

    trading_dates = sorted(
        {
            row["date"]
            for item in payload["symbols"].values()
            for row in item.get("price_history", [])
            if isinstance(row.get("date"), str)
        }
    )[-5:]
    if not screener_unchanged:
        try:
            screener_payload = collect_screener_data(payload["data_date"], trading_dates)
        except UpdateError as error:
            previous_screener_date = (
                previous_screener.get("data_date") if previous_screener else None
            )
            if isinstance(previous_screener_date, str):
                retained_message = (
                    f"retaining existing screener snapshot dated {previous_screener_date}"
                )
            else:
                retained_message = "no previous screener snapshot is available"
            print(
                f"::warning::Screener refresh failed; {retained_message}. "
                f"Reason: {error}"
            )
            return

        screener_history = update_screener_price_history(
            previous_screener_history,
            screener_payload,
        )
        screener_payload = add_moving_average_signals(screener_payload, screener_history)
        write_snapshot(SCREENER_HISTORY_OUTPUT_PATH, screener_history)
        write_snapshot(SCREENER_OUTPUT_PATH, screener_payload)
        print(
            f"Wrote {len(screener_payload['stocks'])} screener symbols for "
            f"{payload['data_date']} to {SCREENER_OUTPUT_PATH.relative_to(ROOT)}"
        )


if __name__ == "__main__":
    main()
