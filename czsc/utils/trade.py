"""
author: zengbin93
email: zeng_bin8888@163.com
create_dt: 2023/3/21 16:04
describe: 交易相关的工具函数
"""

import numpy as np
import pandas as pd

from czsc._native import _trading_date_index


def risk_free_returns(start_date="20180101", end_date="20210101", year_returns=0.03):
    """按 A 股交易日创建无风险收益率序列

    创建一个 Pandas DataFrame，包含两列："date" 和 "returns"。"date" 列包含从 trade_dates 获取的所有交易日期，
    "returns" 列包含无风险收益率序列，计算方法是将年化收益率（year_returns）除以 252（一年的交易日数量，假设为每周 5 天）

    同一时区的起止日期保留该时区。范围限 2010–2027 年，越界抛出 ValueError。

    :param start_date: 起始日期
    :param end_date: 截止日期
    :param year_returns: 年化收益率
    :return: pd.DataFrame
    """
    trade_dates = _trading_date_index(start_date, end_date, preserve_tz=True)
    df = pd.DataFrame({"date": trade_dates, "returns": year_returns / 252})
    return df


def update_nxb(df: pd.DataFrame, **kwargs) -> pd.DataFrame:
    """在给定的 df 上计算并添加后面 n 根 bar 的累计收益列

    默认返回收益率；bp=True 时转换为 BP，1 倍涨幅 = 10000 BP。

    :param df: 数据，DataFrame结构，必须包含 dt, symbol, price 列
    :param kwargs: 参数字典

        - nseq: 考察的bar的数目的列表，默认为 (1, 2, 3, 5, 8, 10, 13)
        - bp: 是否将收益转换为BP，默认为 False

    :return: pd.DataFrame
    """
    if kwargs.get("copy", False):
        df = df.copy()

    assert "dt" in df.columns, "必须包含 dt 列，标记K线结束时刻"
    assert "symbol" in df.columns, "必须包含 symbol 列，标记K线所属的品种"
    assert "price" in df.columns, "必须包含 price 列，标记K线结束时刻的可交易价格"

    df["dt"] = pd.to_datetime(df["dt"])
    df = df.sort_values(["dt", "symbol"]).reset_index(drop=True)

    nseq = kwargs.get("nseq", (1, 2, 3, 5, 8, 10, 13))
    if df.empty:
        return df
    prices = df.groupby("symbol", sort=False, observed=True)["price"]
    valid = df["symbol"].notna()
    sizes = None
    # groupby.shift 的缓冲区大小为品种数 × 位移。短周期保留快路径，长周期只移有足够数据的组。
    limit = len(df) // max(prices.ngroups, 1)
    for n in nseq:
        if abs(n) <= limit:
            shifted = prices.shift(-n)
        else:
            if sizes is None:
                sizes = prices.transform("size")
            eligible = sizes > abs(n)
            if eligible.any():
                # 每个保留组至少有 |n|+1 行，故位移缓冲区不会超过输入行数。
                # 先筛行而不往品种列写 NaN，避免大整数代码被转换成有精度损失的浮点数。
                subset = df.loc[eligible, ["symbol", "price"]]
                future = subset.groupby("symbol", sort=False, observed=True)["price"].shift(-n)
                shifted = future.reindex(df.index)
            else:
                # 没有任何组可以配对；保留与正常位移一致的浮点精度和可空类型。
                shifted = df["price"].shift(len(df))
        ret = (shifted / df["price"] - 1).fillna(0).where(valid)
        df[f"n{n}b"] = ret * 10000 if kwargs.get("bp", False) is True else ret
    return df


def update_bbars(da, price_col="close", numbers=(1, 2, 5, 10, 20, 30)) -> None:
    """在给定的 da 数据上计算并添加前面 n 根 bar 的累计收益列

    函数的逻辑如下：

    1. 首先，检查 price_col 是否在输入的 DataFrame（da）的列名中。如果不在，抛出 ValueError。
    2. 使用 for 循环遍历 numbers 列表中的每个整数 n，对于每个整数 n，计算 n 根 bar 的累计收益。
    3. 返回 None，表示这个函数会直接修改输入的 da，而不返回新的 DataFrame。

    :param da: K线数据，DataFrame结构
    :param price_col: 价格列
    :param numbers: 考察的bar的数目的列表
    :return: bbars_cols: 后面n根bar的bp值列名
    """
    if price_col not in da.columns:
        raise ValueError(f"price_col {price_col} not in da.columns")

    for n in numbers:
        # 收益计量单位：BP；1倍涨幅 = 10000BP
        da[f"b{n}b"] = (da[price_col] / da[price_col].shift(n) - 1) * 10000


def update_tbars(da: pd.DataFrame, event_col: str) -> None:
    """计算带 Event 方向信息的未来收益

    函数的逻辑如下：

    1. 从输入的 da的列名中提取所有以 'n' 开头，以 'b' 结尾的列名，这些列名表示未来 n 根 bar 的累计收益。将这些列名存储在 n_seq 列表中。
    2. 使用 for 循环遍历 n_seq 列表中的每个整数 n。
    3. 对于每个整数 n，计算带有 Event 方向信息的未来收益。
        计算方法是：将前面 n 根 bar 的累计收益（列名 f'n{n}b'）与事件信号列（event_col）的值相乘。
        将计算结果存储在一个新的列中，列名为 f't{n}b'。
    4. 返回 None，表示这个函数会直接修改输入的 da，而不返回新的 DataFrame。

    :param da: K线数据，DataFrame结构
    :param event_col: 事件信号列名，含有 0, 1, -1 三种值，0 表示无事件，1 表示看多事件，-1 表示看空事件
    :return: None
    """
    n_seq = [int(x.strip("nb")) for x in da.columns if x[0] == "n" and x[-1] == "b"]
    for n in n_seq:
        da[f"t{n}b"] = da[f"n{n}b"] * da[event_col]


def resample_to_daily(df: pd.DataFrame, sdt=None, edt=None, only_trade_date=True):
    """将非日线数据转换为日线数据，以便进行日线级别的分析

    使用场景：

    1. 将周频选股结果转换为日线级别，以便进行日线级别的分析

    函数执行逻辑：

    1. 首先，函数接收一个数据框`df`，以及可选的开始日期`sdt`，结束日期`edt`，和一个布尔值`only_trade_date`。
    2. 函数将`df`中的`dt`列转换为日期时间格式。如果没有提供`sdt`或`edt`，则使用`df`中的最小和最大日期作为开始和结束日期。
    3. 创建一个日期序列。如果`only_trade_date`为真，则只包含交易日期；否则，包含`sdt`和`edt`之间的所有日期。
    4. 按时间稳定排序，通过二分查找定位不晚于目标日的最近截面。
    5. 一次性提取所有命中行，同一截面内保留输入顺序。

    :param df: 日线以上周期的数据，必须包含 dt 列
    :param sdt: 开始日期
    :param edt: 结束日期
    :param only_trade_date: 是否只保留 A 股交易日数据（超出内置日历范围时抛出 ValueError）
    :return: pd.DataFrame
    """
    df["dt"] = pd.to_datetime(df["dt"]).astype("datetime64[ns]")
    if not df["dt"].notna().any():
        return df.iloc[:0].reset_index(drop=True)
    sdt = df["dt"].min() if not sdt else pd.to_datetime(sdt)
    edt = df["dt"].max() if not edt else pd.to_datetime(edt)

    # 创建日期序列
    trade_dates = _trading_date_index(sdt, edt) if only_trade_date else pd.date_range(sdt, edt, freq="D")
    dates = pd.DatetimeIndex(trade_dates).astype("datetime64[ns]").to_numpy()
    source = df["dt"].to_numpy()
    # 只对行号排序，不复制整个宽表；NaT 不能成为有效截面。
    order = np.flatnonzero(~pd.isna(source))
    order = order[np.argsort(source[order], kind="stable")]
    times = source[order]
    ends = times.searchsorted(dates, side="right")
    matched = ends > 0
    ends = ends[matched]
    starts = times.searchsorted(times[ends - 1], side="left")
    counts = ends - starts
    # 展开各 [start, end) 范围，避免每天一个 DataFrame 和一次深拷贝。
    offsets = starts - (counts.cumsum() - counts)
    positions = np.repeat(offsets, counts) + np.arange(counts.sum())
    result = df.take(order[positions]).reset_index(drop=True)
    result["dt"] = np.repeat(dates[matched], counts)
    return result


def adjust_holding_weights(df, hold_periods=1, **kwargs):
    """根据 hold_periods 调整截面数据的 weight 列，固定间隔调仓

    使用场景：

    1. 截面选品种，固定持仓周期为 hold_periods，每隔 hold_periods 个周期调整一次仓位

    :param df: pd.DataFrame, 截面数据, 至少包含 dt, symbol, weight, n1b 列

        **注意：** df 中必须有原始交易中每个时刻的持仓数据，不要求时间等间隔拆分，但是 n1b 要能代表两个交易时刻之间的收益率

    :param hold_periods: int, 固定持仓周期，大于等于1；1 表示每个交易周期调整一次仓位
    :return: pd.DataFrame
    """
    assert hold_periods >= 1, "hold_periods 必须大于等于1"
    if hold_periods == 1:
        return df.copy()

    # 只保存观测到的 (时间, 品种)，不构造 dates × symbols 的稠密矩阵。
    # 去掉类别字典的排序语义，按日期值编码。不能统一转 numpy，含空值的整数纳秒会丢精度。
    dt = df["dt"]
    if isinstance(dt.dtype, pd.CategoricalDtype):
        dt = dt.astype(object)
    dates, unique_dates = pd.factorize(dt, sort=True)
    symbols, unique_symbols = pd.factorize(df["symbol"])
    result = df[["dt", "symbol", "n1b"]].reset_index(drop=True).copy()
    valid = (dates >= 0) & (symbols >= 0) & df["weight"].notna().to_numpy()
    width = len(unique_symbols)
    keys = dates[valid] * width + symbols[valid]
    # 与旧 pivot_table 的 mean、整行/整列全缺失时的 dropna 语义一致。
    means = df["weight"][valid].groupby(keys, sort=False).mean().dropna()
    if means.empty:
        result["weight"] = np.nan
        return result
    present = np.zeros(len(unique_dates), dtype=bool)
    present[means.index.to_numpy() // width] = True
    scheduled = np.arange(len(unique_dates))[::hold_periods]
    scheduled = scheduled[present[scheduled]]
    # 在首个有效调仓日前，用不存在的日期编码 -1，已知品种的缺仓按 0 处理。
    previous = np.searchsorted(scheduled, dates, side="right")
    source = np.r_[-1, scheduled][previous]
    values = means.reindex(source * width + symbols, fill_value=0).reset_index(drop=True)
    # 末尾保留 False，供 factorize 返回的缺失品种编码 -1 查询。
    known = np.zeros(width + 1, dtype=bool)
    known[means.index.to_numpy() % width] = True
    result["weight"] = values.where(known[symbols] & (dates >= 0))
    return result
