"""A 股交易日历与直接调用方的离线回归。"""

import hashlib
import runpy
from datetime import date, datetime
from unittest.mock import Mock

import pandas as pd
import pytest

import czsc


def test_snapshot_matches_historical_feather_and_2027_trade_cal():
    days = czsc.get_trading_dates("20100101", "20271231")
    assert all(isinstance(d, pd.Timestamp) for d in days)
    # v0.10.12 历史交易日和 2027 年 SSE/SZSE 开市日，按升序拼成 ISO 日期，每行一个。
    payload = "\n".join(d.date().isoformat() for d in days).encode()
    assert hashlib.sha256(payload).hexdigest() == "88e839b6ffcf02b98b3bdbe9167e6ea42f1be85cd8e22b8008ada6f55a23ee93"
    assert len(czsc.get_trading_dates("20270101", "20271231")) == 243


def test_inclusive_dates_and_market_hours():
    assert czsc.get_trading_dates(datetime(2026, 12, 31, 15), date(2027, 1, 4)) == [
        pd.Timestamp("2026-12-31"),
        pd.Timestamp("2027-01-04"),
    ]
    assert czsc.get_trading_dates("20270205", "20270214") == []
    assert not czsc.is_trading_time(datetime(2027, 2, 8, 10), "astock")
    assert czsc.is_trading_time(datetime(2027, 2, 15, 10), "astock")
    assert czsc.is_trading_time(datetime(2027, 2, 8, 10), "crypto")
    for start, end in [("20091231", "20100104"), ("20271231", "20280101"), ("20280101", "20271231")]:
        with pytest.raises(ValueError, match="超出范围"):
            czsc.get_trading_dates(start, end)


def test_trade_utils_skip_holidays_and_keep_daily_mode():
    expected = [pd.Timestamp("2026-12-31"), pd.Timestamp("2027-01-04")]
    frame = pd.DataFrame({"dt": expected, "value": [1, 2]})
    assert czsc.risk_free_returns(*expected)["date"].tolist() == expected
    assert czsc.resample_to_daily(frame)["dt"].tolist() == expected
    assert len(czsc.resample_to_daily(frame, only_trade_date=False)) == 5
    closed = czsc.resample_to_daily(frame, "20270101", "20270103")
    assert closed.empty and closed.dtypes.equals(frame.dtypes)
    returns = czsc.risk_free_returns("20270101", "20270103")
    assert returns.empty and pd.api.types.is_datetime64_any_dtype(returns["date"])


def test_daily_basic_skips_holidays(monkeypatch):
    client = Mock()
    monkeypatch.setattr(czsc, "DataClient", Mock(return_value=client))
    get_daily_basic = runpy.run_module("czsc.connectors.ts_connector")["get_daily_basic"]
    closed = get_daily_basic("20270101", "20270103")
    assert closed.empty and {"ts_code", "trade_date", "close"} <= set(closed)
    client.daily_basic.assert_not_called()
    client.daily_basic.return_value = pd.DataFrame({"trade_date": ["20270104"]})
    assert get_daily_basic("20270101", "20270104")["trade_date"].tolist() == ["20270104"]
    client.daily_basic.assert_called_once_with(trade_date="20270104")


def test_risk_free_returns_preserves_local_midnight_and_timezone():
    start = pd.Timestamp("2026-12-31 15:00", tz="Asia/Shanghai")
    end = pd.Timestamp("2027-01-04 10:00", tz="Asia/Shanghai")
    expected = pd.DataFrame({"date": [start.normalize(), end.normalize()]})
    rates = czsc.risk_free_returns(start, end)
    assert rates["date"].tolist() == expected["date"].tolist()
    assert len(expected.merge(rates, on="date")) == 2
    closed = czsc.risk_free_returns("2027-01-01 00:00+08:00", "2027-01-03 00:00+08:00")
    assert closed.empty and closed["date"].dt.tz == pd.Timestamp("2027-01-01 00:00+08:00").tz
    with pytest.raises((TypeError, ValueError)):
        czsc.risk_free_returns(start, end.tz_localize(None))
