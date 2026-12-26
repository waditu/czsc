"""标记时序/截面波动率最大/最小的时间段（后验工具，不可用于实盘）。

2026-05-17 PR-B 起，本函数从 ``czsc/eda.py`` 拆分为独立文件。
"""

from __future__ import annotations

import loguru
import numpy as np
import pandas as pd

from czsc._native import _forward_std

# 合并顺序不同会产生浮点余差。绝对容差覆盖接近零的波动率，较大值按比例比较。
_VOL_ATOL = 1e-12
_VOL_RTOL = 1e-12


def _forward_volatility(df, window):
    """输入按时间排好序，返回按行位置对齐的未来 window 期收益标准差。"""
    codes, symbols = pd.factorize(df["symbol"])
    if len(symbols) < 2:
        raise ValueError(f"品种数量太少(仅 {len(symbols)})，无法计算截面波动率")
    if not isinstance(window, (int, np.integer)) or window < 0:
        raise ValueError("window 必须为非负整数")

    volatility = np.full(len(df), np.nan)
    if window < 2:
        return volatility
    # 一段 window 期收益需要 window + 1 个收盘价。跳过短序列和缺失的品种代码。
    counts = np.bincount(codes[codes >= 0])
    rows = np.flatnonzero((codes >= 0) & (counts[codes] > window))
    if not len(rows):
        return volatility

    # 同品种连续存放，保留时间顺序。每组首个收益置空，使跨组窗口永远不满。
    order = rows[np.argsort(codes[rows], kind="stable")]
    starts = np.r_[0, np.flatnonzero(np.diff(codes[order])) + 1]
    close = df["close"].take(order).reset_index(drop=True)
    returns = close.pct_change(fill_method=None)
    returns.iloc[starts] = np.nan
    # 分块合并窗口内的前后两段，避免已滑出的大幅涨跌污染低波动窗口。
    values = returns.to_numpy(dtype=np.float64, na_value=np.nan)
    volatility[order] = _forward_std(np.ascontiguousarray(values), window)
    return volatility


def _volatility_bounds(values, new_day):
    """同日内按降序分组，组内所有波动率都须与组首近似相等。"""
    tolerance = _VOL_ATOL + _VOL_RTOL * values
    tied = ~new_day & (values[:-1] - values[1:] <= tolerance[:-1])
    # 近似相等不具有传递性。仅当连续并列的首尾已超出容差，才需要按组首重新切分。
    if (tied[:-1] & tied[1:]).any():
        starts, ends = np.flatnonzero(np.diff(tied, prepend=False, append=False)).reshape(-1, 2).T
        chained = values[starts] - values[ends] > tolerance[starts]
        for start, end in zip(starts[chained], ends[chained], strict=True):
            anchor = start
            for i in range(start + 2, end + 1):
                if values[anchor] - values[i] > tolerance[anchor]:
                    tied[i - 1] = False
                    anchor = i
    return np.r_[0, np.flatnonzero(~tied) + 1, len(values)]


def _volatility_groups(dt, vol, rows):
    """按日期、波动率降序分组，返回排序行号及每个并列组的日内起点、组大小、当日有效数。"""
    days, _ = dt.array.take(rows).factorize()
    # 输入已按日期排序，日内重排不改变 days 序列。
    rows = rows[np.lexsort((-vol[rows], days))]
    new_day = days[1:] != days[:-1]
    bounds = _volatility_bounds(vol[rows], new_day)
    day_bounds = np.r_[0, np.flatnonzero(new_day) + 1, len(rows)]
    days = days[bounds[:-1]]
    offset = bounds[:-1] - day_bounds[days]
    return rows, offset, np.diff(bounds), np.diff(day_bounds)[days]


def mark_volatility(df: pd.DataFrame, kind="ts", **kwargs):
    """【后验，有未来信息，不能用于实盘】标记时序/截面波动率最大/最小的N个时间段

    :param df: 标准K线数据，必须包含 dt, symbol, open, close, high, low, vol, amount 列
    :param kind: 波动率类型，'ts' 表示时序波动率，'cs' 表示截面波动率。截面按波动率降序排列，
        与组首在浮点容差内（rtol=atol=1e-12）视为并列，取平均排名；
        仅一个有效值或全部并列时标为中性；比例为 0 时不标记对应的极端组。
    :param kwargs:

        - copy: 是否复制数据
        - verbose: 是否打印日志
        - logger: 日志记录器
        - window: 计算波动率的窗口
        - q1: 波动率最大的K线数量占比
        - q2: 波动率最小的K线数量占比

    :return: 带有标记的K线数据，新增列 'is_max_volatility', 'is_min_volatility'
    """
    window = kwargs.get("window", 20)
    q1 = kwargs.get("q1", 0.3)
    q2 = kwargs.get("q2", 0.3)
    assert 0.4 >= q1 >= 0.0, "q1 必须在 0.4 和 0.0 之间"
    assert 0.4 >= q2 >= 0.0, "q2 必须在 0.4 和 0.0 之间"
    assert kind in ["ts", "cs"], "kind 必须是 'ts' 或 'cs'"

    if kind == "ts" and kwargs.get("copy", True):
        df = df.copy()

    verbose = kwargs.get("verbose", False)
    logger = kwargs.get("logger", loguru.logger)

    # 计算波动率
    if kind == "ts":
        # 时序波动率：每个股票单独计算时间序列上的波动率
        rows = []
        for symbol, dfg in df.groupby("symbol"):
            if verbose:
                logger.info(
                    f"正在处理 {symbol} 数据，共 {len(dfg)} 根K线；时间范围：{dfg['dt'].min()} - {dfg['dt'].max()}"
                )

            dfg = dfg.sort_values("dt").copy().reset_index(drop=True)
            # 计算波动率，使用未来window个周期的数据
            dfg["volatility"] = dfg["close"].pct_change().rolling(window=window).std().shift(-window)

            # 计算波动率的历史分位数，使用300个周期的滚动窗口
            dfg["volatility_rank"] = (
                dfg["volatility"].rolling(window=300, min_periods=100).rank(method="min", ascending=False, pct=True)
            )

            # 标记高波动区间：波动率排名在前q1%的区间
            dfg["is_max_volatility"] = np.where(dfg["volatility_rank"] <= q1, 1, 0)

            # 标记低波动区间：波动率排名在后q2%的区间
            dfg["is_min_volatility"] = np.where(dfg["volatility_rank"] >= (1 - q2), 1, 0)

            # 如果 is_max_volatility 和 is_min_volatility 都为 0，则标记为 is_mid_volatility
            dfg["is_mid_volatility"] = np.where((dfg["is_max_volatility"] == 0) & (dfg["is_min_volatility"] == 0), 1, 0)

            rows.append(dfg)

        dfr = pd.concat(rows, ignore_index=True).drop(columns=["volatility", "volatility_rank"])

    elif kind == "cs":
        dfr = df.sort_values(["dt", "symbol"])
        vol = _forward_volatility(dfr, window)
        valid = np.flatnonzero(np.isfinite(vol) & ~dfr["dt"].array.isna())
        high = np.zeros(len(dfr), dtype=bool)
        low = np.zeros(len(dfr), dtype=bool)
        if len(valid) > 1 and (q1 or q2):
            rows, offset, size, count = _volatility_groups(dfr["dt"], vol, valid)
            # 每组占据第 offset+1 到 offset+size 名，排名和极值判断共用同一组边界。
            rank = (offset + (size + 1) / 2) / count
            distinct = size < count
            if q1 > 0:
                high[rows] = np.repeat(distinct & ((rank <= q1) | (offset == 0)), size)
            if q2 > 0:
                low[rows] = np.repeat(distinct & ((rank > 1 - q2) | (offset + size == count)), size)

        dfr["is_max_volatility"] = high.astype(int)
        dfr["is_min_volatility"] = low.astype(int)
        dfr["is_mid_volatility"] = (~(high | low)).astype(int)

    else:
        raise ValueError(f"kind 必须是 'ts' 或 'cs'，当前值为 {kind}")

    if verbose:
        # 计算波动率最大和最小的占比
        max_volatility_pct = dfr["is_max_volatility"].sum() / len(dfr)
        mid_volatility_pct = dfr["is_mid_volatility"].sum() / len(dfr)
        min_volatility_pct = dfr["is_min_volatility"].sum() / len(dfr)
        logger.info(
            f"处理完成，波动率计算方式：{kind}，高波动覆盖率：{max_volatility_pct:.2%}, "
            f"中波动覆盖率：{mid_volatility_pct:.2%}, "
            f"低波动覆盖率：{min_volatility_pct:.2%}"
        )

    return dfr
