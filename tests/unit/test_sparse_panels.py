"""稀疏截面只在观测过的键上计算；以小规模宽表为对照。"""

import numpy as np
import pandas as pd
import pytest

import czsc


def sample(n=25):
    return czsc.mock.generate_symbol_kines("S", "日线", "20220101", "20240101", seed=11).iloc[:n].copy()


def test_daily_unsorted_repeated_keys_extension_and_empty_range():
    data = sample(4).iloc[[3, 0, 3, 1]].copy()
    data["key"] = pd.array([1, 2, 3, None], dtype="Int64")
    first, last = data.dt.min(), data.dt.max()
    out = czsc.resample_to_daily(data, first - pd.Timedelta(days=2), last, False)
    assert out.dt.min() == first
    assert out[out.dt == last].key.tolist() == [1, 3]
    assert out.key.dtype == data.key.dtype and out.dt.dtype == "datetime64[ns]"
    assert czsc.resample_to_daily(data.iloc[:0].copy()).empty
    assert czsc.resample_to_daily(data, first - pd.Timedelta(days=3), first - pd.Timedelta(days=1), False).empty


def test_holding_duplicate_missing_and_sparse_panel():
    df = sample(4).iloc[[3, 0, 0, 1, 2, 2, 3, 3]][["dt"]].reset_index(drop=True)
    df["symbol"] = ["B", "A", "A", "B", "B", "A", "A", "C"]
    df["weight"] = [0.2, 0.4, 0.6, 0.5, 0.8, np.nan, 0.1, np.nan]
    df["n1b"] = np.arange(len(df))
    out = czsc.adjust_holding_weights(df, 2)
    np.testing.assert_allclose(out.weight, [0.8, 0.5, 0.5, 0, 0.8, 0, 0, np.nan], equal_nan=True)
    assert out.n1b.tolist() == list(range(len(df)))
    df.loc[df.dt == df.dt.sort_values().unique()[2], "weight"] = np.nan
    np.testing.assert_allclose(
        czsc.adjust_holding_weights(df, 2).weight, [0, 0.5, 0.5, 0, 0, 0.5, 0.5, np.nan], equal_nan=True
    )


@pytest.mark.parametrize("ordered", [True, False])
def test_holding_uses_chronology_not_category_order(ordered):
    df = sample(5).assign(weight=[0.1, 0.2, 0.3, 0.4, 0.5], n1b=0.0).reset_index(drop=True)
    df["dt"] = pd.Categorical(df.dt, categories=df.dt.iloc[::-1], ordered=ordered)
    before = czsc.adjust_holding_weights(df, 2)
    pd.testing.assert_series_equal(before.dt, df.dt)
    np.testing.assert_allclose(before.weight, [0.1, 0.1, 0.3, 0.3, 0.5])
    # 修改未来的调仓权重，不能改变此前的持仓。
    df.loc[2, "weight"] = 0.99
    after = czsc.adjust_holding_weights(df, 2)
    pd.testing.assert_frame_equal(before.iloc[:2], after.iloc[:2])
    np.testing.assert_allclose(after.weight, [0.1, 0.1, 0.99, 0.99, 0.5])


def test_holding_does_not_round_nullable_nanosecond_keys():
    df = sample(4).assign(weight=[0.1, 0.2, 0.3, 0.4], n1b=0.0)
    ns = df.dt.iloc[0].value
    df["dt"] = pd.array([ns, ns + 1, ns + 2, None], dtype="Int64")
    np.testing.assert_allclose(czsc.adjust_holding_weights(df, 2).weight, [0.1, 0.1, 0.3, np.nan], equal_nan=True)


def test_nxb_sparse_horizons_bound_the_group_shift_buffer(monkeypatch):
    # 只有一个长序列，其余品种各一行；仅检查缓冲区的规模，不依赖机器可用内存。
    df = sample(40).reset_index(drop=True)
    df["symbol"] = pd.Categorical(["A"] * 12 + [f"S{i}" for i in range(27)] + [None])
    df["price"] = df.close.astype("Float32")
    group_type = type(df.groupby("symbol", observed=True)["price"])
    shift = group_type.shift

    def bounded_shift(group, periods, *args, **kwargs):
        assert group.ngroups * abs(periods) <= len(df)
        return shift(group, periods, *args, **kwargs)

    monkeypatch.setattr(group_type, "shift", bounded_shift)
    periods = (1, 8, 12, 2000, -8)
    out = czsc.update_nxb(df, nseq=periods, bp=True)
    for n in periods:
        expected = (df.price.iloc[:12].shift(-n) / df.price.iloc[:12] - 1).fillna(0) * 10000
        col = out[f"n{n}b"]
        pd.testing.assert_series_equal(col.iloc[:12], expected, check_names=False)
        assert col.iloc[12:-1].eq(0).all() and pd.isna(col.iloc[-1])


def test_nxb_sparse_integer_symbols_keep_their_identity():
    data = sample(28).assign(symbol=[2**54, 2**54 + 1] * 8 + list(range(12)), price=np.arange(1.0, 29.0))
    out = czsc.update_nxb(data, nseq=(5,))
    expected = (data.groupby("symbol").price.shift(-5) / data.price - 1).fillna(0)
    np.testing.assert_allclose(out.n5b, expected)


def test_weighted_index_does_not_consume_input_dates():
    d = sample().assign(returns=0.01)
    w = d[["dt"]].iloc[::2].assign(S=0.5)
    expected = w.copy()
    out = czsc.index_composition(d, weights=w)
    pd.testing.assert_frame_equal(expected, w)
    np.testing.assert_allclose(out.returns, 0.005)
    d.loc[d.index[0], "symbol"] = "T"
    np.testing.assert_allclose(czsc.index_composition(d).returns, 0.005)


@pytest.mark.parametrize("precomputed", [False, True])
@pytest.mark.parametrize("weighted", [False, True])
@pytest.mark.parametrize("duplicates", [False, True])
def test_index_ignores_unrelated_factor_columns(monkeypatch, precomputed, weighted, duplicates):
    data = sample(10)[["dt", "symbol", "close", "vol", "amount"]]
    weights = data[["dt"]].iloc[::2].assign(S=0.25, T=0.75) if weighted else None
    narrow = pd.concat([data, data.assign(symbol="T", close=data.close[::-1].to_numpy())])
    if duplicates:
        narrow = pd.concat([narrow, data.iloc[:2].assign(close=data.close.iloc[:2] * 1.01)])
    narrow["dt"] = narrow.dt.astype(str)
    if precomputed:
        narrow["returns"] = np.arange(len(narrow)) / 1000
        narrow = narrow.drop(columns="close")
    expected = czsc.index_composition(narrow, weights=weights)
    wide = narrow.copy()
    for i in range(32):
        wide[f"factor_{i}"] = float(i)
    original = wide.copy()

    # 不依赖机器的内存阈值；未开启写时复制时，整表 assign 会深拷贝并合并所有因子列。
    copy = pd.DataFrame.copy

    def bounded_copy(frame, deep=True):
        assert frame is not wide or deep is False
        return copy(frame, deep=deep)

    monkeypatch.setattr(pd.DataFrame, "copy", bounded_copy)
    pd.testing.assert_frame_equal(czsc.index_composition(wide, weights=weights), expected)
    pd.testing.assert_frame_equal(wide, original)


@pytest.mark.parametrize("periods", [2, 5, 40])
def test_sparse_panels_match_dense_reference(periods):
    rng = np.random.default_rng(507)
    df = sample(30).iloc[np.repeat(np.arange(30), 3)].copy()
    df["symbol"] = rng.choice(list("ABCDE"), len(df))
    df["weight"] = rng.uniform(-1, 1, len(df))
    df["n1b"] = rng.normal(size=len(df))
    df = df.sample(frac=1, random_state=507).reset_index(drop=True)
    df.loc[df.dt == df.dt.min(), "weight"] = np.nan
    dates = pd.Index(df.dt.unique()).sort_values()
    wide = df.pivot_table(index="dt", columns="symbol", values="weight").fillna(0)
    rebalance = wide.loc[wide.index.isin(dates[::periods])]
    expected = rebalance.reindex(dates, method="ffill").fillna(0)
    out = czsc.adjust_holding_weights(df, periods)
    np.testing.assert_allclose(out.weight, [expected.at[d, s] for d, s in zip(df.dt, df.symbol, strict=True)])
    pd.testing.assert_frame_equal(out[["dt", "symbol", "n1b"]], df[["dt", "symbol", "n1b"]])

    # 同一品种同一时间的多条报价先取均值，等权分母取全期品种数。
    returns = df.pivot_table(index="dt", columns="symbol", values="n1b")
    index = czsc.index_composition(df.rename(columns={"n1b": "returns"}))
    np.testing.assert_allclose(index.returns, returns.sum(axis=1) / len(returns.columns))


def test_sparse_panels_do_not_materialize_a_pivot(monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("等权指数和固定周期调仓不应物化日期 × 品种宽表")

    monkeypatch.setattr(pd, "pivot_table", unexpected)
    monkeypatch.setattr(pd.DataFrame, "pivot_table", unexpected)
    df = sample(30).assign(weight=1.0, n1b=0.0)
    df["symbol"] = [f"S{i}" for i in range(len(df))]
    np.testing.assert_array_equal(czsc.adjust_holding_weights(df, 5).weight, np.arange(len(df)) % 5 == 0)
    np.testing.assert_allclose(czsc.index_composition(df).returns, 0.0)
