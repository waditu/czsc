"""K 线、指标及研究标签的回归用例；不在 CI 中断言耗时或 RSS。"""

import numpy as np
import pandas as pd
import pytest

import czsc
from czsc._native import ta
from czsc.utils.kline_quality import check_datetime_order


def sample(n=25, seed=11):
    return czsc.mock.generate_symbol_kines("S", "日线", "20220101", "20240101", seed=seed).iloc[:n].copy()


def test_multi_symbol_bp_scaled_only_once():
    data = pd.concat([sample(20, i).assign(symbol=str(i)) for i in range(5)], ignore_index=True)
    data["price"] = data.close
    first = data.query("symbol == '0'").price.to_numpy()
    raw = czsc.update_nxb(data, copy=True, nseq=(1, 5))
    bp = czsc.update_nxb(data, copy=True, nseq=(1, 5), bp=True)
    np.testing.assert_allclose(raw.query("symbol == '0'").n1b.iloc[:-1], first[1:] / first[:-1] - 1)
    for n in (1, 5):
        col = f"n{n}b"
        pd.testing.assert_series_equal(bp[col], raw[col] * 10000)
        assert (bp.groupby("symbol").tail(n)[col] == 0).all()
    assert "n1b" not in data


def test_ic_pairwise_ties_and_custom_column():
    d = sample(4).rename(columns={"dt": "trade_date"}).loc[lambda df: df.index.repeat(5)].reset_index(drop=True)
    d["open"] = [1.0, 2.0, 3.0, 3.0, 4.0] * 4
    d["n1b"] = [8.0, 6.0, np.nan, 1.0, 0.0] * 4
    d.loc[:4, "open"] = 1.0
    d.loc[6, "open"] = np.nan
    result, stats = czsc.cross_sectional_ic(d, dt_col="trade_date")
    expected = d.iloc[5:].groupby("trade_date").apply(lambda g: g.open.corr(g.n1b, method="spearman")).dropna()
    np.testing.assert_allclose(result.ic, expected)
    assert stats["IC均值"] == round(expected.mean(), 4)
    empty, stats = czsc.cross_sectional_ic(d.assign(open=0), dt_col="trade_date")
    assert empty.empty and stats["IC胜率"] == 0
    empty, stats = czsc.cross_sectional_ic(d.iloc[:0], dt_col="trade_date")
    assert empty.columns.tolist() == ["trade_date", "ic"] and stats["年均值"] == 0


def test_volatility_does_not_mix_symbols():
    a = sample(20).assign(symbol="A", close=100.0)
    b = sample(20).assign(symbol="B", close=np.tile([100.0, 105.0], 10))
    got = czsc.mark_volatility(pd.concat([a, b], ignore_index=True), kind="cs", window=3)
    assert got.query("symbol=='A'").is_min_volatility.iloc[:-3].eq(1).all()
    assert got.query("symbol=='B'").is_max_volatility.iloc[:-3].eq(1).all()
    assert got.groupby("symbol").tail(3).is_mid_volatility.eq(1).all()


def test_volatility_does_not_assign_both_extremes_when_only_one_symbol_is_valid():
    a = sample(20).assign(symbol="A")
    b = sample(10).assign(symbol="B")
    got = czsc.mark_volatility(pd.concat([a, b], ignore_index=True), kind="cs", window=3)
    assert got.is_mid_volatility.eq(1).all()
    assert (got.is_min_volatility + got.is_max_volatility + got.is_mid_volatility).eq(1).all()


@pytest.mark.parametrize("moving", [1, 9])
@pytest.mark.parametrize("q1, q2", [(0.3, 0.3), (0, 0.4), (0.4, 0)])
def test_partial_volatility_ties_are_exclusive(moving, q1, q2):
    data = sample(10)
    # 保留重复的行索引，覆盖一个极端值与九个并列值的两种方向。
    df = pd.concat(
        [data.assign(symbol=str(i), close=np.tile([100.0, 105.0], 5) if i < moving else 100.0) for i in range(10)]
    )
    out = czsc.mark_volatility(df, kind="cs", window=3, q1=q1, q2=q2)
    assert (out.is_min_volatility + out.is_max_volatility + out.is_mid_volatility).eq(1).all()
    active = out.dt < data.dt.iloc[-3]
    np.testing.assert_array_equal(out.is_max_volatility, active & (out.symbol.astype(int) < moving) & (q1 > 0))
    np.testing.assert_array_equal(out.is_min_volatility, active & (out.symbol.astype(int) >= moving) & (q2 > 0))


def test_volatility_resets_rolling_variance_between_symbols():
    # 边界只置一个 NaN 而不重置方差累加器，会把两个完全相同的序列排出高低。
    data = sample(120)
    df = pd.concat([data.assign(symbol=s) for s in "ABC"]).sample(frac=1, random_state=11)
    assert czsc.mark_volatility(df, kind="cs", window=20).is_mid_volatility.eq(1).all()


@pytest.mark.parametrize("window", [3, 20])
def test_volatility_ties_ignore_history_before_the_window(window):
    data = czsc.mock.generate_symbol_kines("A", "日线", "20220101", "20230101", seed=382).iloc[:100]
    if window == 3:
        data = data.iloc[:5].assign(close=[100.0, 100.0, 101.0, 102.0, 103.0])
    # B 比 A 晚一天上市，重叠区间内未来收益完全相同；保留重复行索引。
    df = pd.concat([data, data.iloc[1:].assign(symbol="B")])
    out = czsc.mark_volatility(df, kind="cs", window=window)
    assert out.is_mid_volatility.eq(1).all()
    assert not out[["is_max_volatility", "is_min_volatility"]].any().any()


def test_volatility_small_moves_after_a_large_return():
    # 旧收益从方差中做减法时，残差会超过 1e-12，不能靠加宽并列容差来掩盖。
    a = sample(5).assign(symbol="A", close=[90.0, 100.0, 100.01, 100.02, 100.03])
    df = pd.concat([a, a.iloc[1:].assign(symbol="B")])
    assert czsc.mark_volatility(df, kind="cs", window=3).is_mid_volatility.eq(1).all()


def test_volatility_near_ties_share_rank_but_real_differences_survive():
    data = sample(5)
    prices = np.array([100.0, 100.0, 101.0, 102.0, 103.0])
    # A、B 在第 2 天并列第 2、3 名，平均秩 2.5/5；C 的波动率仅略高，仍应独占最高组。
    df = pd.concat(
        [
            data.assign(symbol="A", close=prices),
            data.iloc[1:].assign(symbol="B", close=prices[1:]),
            data.assign(symbol="C", close=prices - [0, 0, 0, 0, 1e-8]),
            data.assign(symbol="D", close=100.0),
            data.assign(symbol="E", close=100.0),
        ]
    )
    out = czsc.mark_volatility(df, kind="cs", window=3, q1=0.4, q2=0.4)
    day = out[out.dt == data.dt.iloc[1]]
    assert day.loc[day.is_max_volatility == 1, "symbol"].tolist() == ["C"]
    assert day.loc[day.is_mid_volatility == 1, "symbol"].tolist() == ["A", "B"]
    assert day.loc[day.is_min_volatility == 1, "symbol"].tolist() == ["D", "E"]


def test_volatility_tie_cannot_bridge_distinct_extremes():
    data = sample(3)
    # 相邻差约为 7.8e-13，但最高和最低之间超过 1e-12，不能将整个截面视作并列。
    df = pd.concat([data.assign(symbol=s, close=[1.0, 1.0, 1 + i * 1.1e-12]) for i, s in enumerate("ABC")])
    out = czsc.mark_volatility(df, kind="cs", window=2)
    first = out[out.dt == data.dt.iloc[0]]
    assert first.loc[first.is_max_volatility == 1, "symbol"].tolist() == ["B", "C"]
    assert first.loc[first.is_min_volatility == 1, "symbol"].tolist() == ["A"]


def test_volatility_sparse_windows_match_per_symbol_reference():
    data = pd.concat([sample(n, i).assign(symbol=str(i)) for i, n in enumerate([31, 25, 17, 10, 3])])
    data.iloc[8, data.columns.get_loc("close")] = np.nan
    out = czsc.mark_volatility(data.sample(frac=1, random_state=3), kind="cs", window=5, q1=0.25, q2=0.25)
    # 不足六行的组、含缺失价格的窗口和每个品种最后五行不参与当日排名。
    ref = out.groupby("symbol").close.transform(lambda s: s.pct_change(fill_method=None).rolling(5).std().shift(-5))
    daily = ref.groupby(out.dt)
    distinct = daily.transform("max") > daily.transform("min")
    # 此样本每日最多四个有效品种，25% 阈值只选两端极值。
    np.testing.assert_array_equal(out.is_max_volatility, distinct & (ref == daily.transform("max")))
    np.testing.assert_array_equal(out.is_min_volatility, distinct & (ref == daily.transform("min")))


def test_ultimate_bands_keep_order_after_price_step():
    mid, upper, lower = np.array(ta.ultimate_bands([100.0] * 35 + [110.0] * 65, 20, 2.0, 10))
    assert np.isfinite([mid[19:], upper[19:], lower[19:]]).all()
    assert (upper[19:] >= mid[19:]).all() and (lower[19:] <= mid[19:]).all()


def test_short_series_without_bis_is_normal():
    assert czsc.mark_cta_periods(sample(2), verbose=True).is_normal_period.eq(1).all()


def test_quality_checks_input_order_on_non_range_index():
    d = sample(6).iloc[[2, 1, 0, 4, 5]]
    assert len(check_datetime_order(d)["rows"]) == 2
    assert len(czsc.check_kline_quality(d)["S"]["datetime_order"]["rows"]) == 2


def test_native_guards():
    for fn in [
        lambda: czsc.CZSC([]),
        lambda: czsc.ZS([]),
        lambda: ta.true_range([1.0], [], [0.0]),
        lambda: ta.double_sma_positions([1.0], 2, 1),
        lambda: ta.triple_sma_positions([1.0], 1, 2, 3),
        lambda: ta.ultimate_channel([1.0], [], [1.0], 1, 1.0),
        lambda: ta.ultimate_oscillator([1.0], [1.0], [], 1, 2, 3),
    ]:
        with pytest.raises(ValueError):
            fn()
    df = sample().astype({"vol": "float64"})
    df.loc[0, "dt"] = pd.NaT
    with pytest.raises(ValueError, match="null values in dt"):
        czsc.CZSC.from_dataframe(czsc.to_arrow(df), czsc.Freq.D)


def test_rank_nan_and_tolerance():
    np.testing.assert_allclose(
        czsc.rolling_rank([1.0, 1.0 + 1e-9, np.nan, 2.0, 3.0], 2), [np.nan, 1.0, np.nan, np.nan, 2.0], equal_nan=True
    )


def test_kline_ids_match_native_dataframe_path_and_ignore_dataframe_index():
    data = sample(500).astype({"vol": "float64"})
    data.index = data.index % 3
    bars = czsc.format_standard_kline(data, czsc.Freq.D)
    assert [b.id for b in bars] == list(range(len(data)))
    native = czsc.CZSC.from_dataframe(czsc.to_arrow(data), czsc.Freq.D, max_bi_num=500)
    direct = czsc.CZSC(bars, max_bi_num=500)
    assert [(b.id, b.dt) for b in direct.bars_raw] == [(b.id, b.dt) for b in native.bars_raw]
    for key in ("bar_td9_V240616", "obvm_line_V230610", "zdy_macd_dif_V230516"):
        assert [str(v) for v in czsc._native.call_signal(key, direct)] == [
            str(v) for v in czsc._native.call_signal(key, native)
        ]
