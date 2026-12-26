"""标记时序/截面波动率最大/最小的时间段（后验工具，不可用于实盘）。

2026-05-17 PR-B 起，本函数从 ``czsc/eda.py`` 拆分为独立文件。
"""

from __future__ import annotations

import loguru
import numpy as np
import pandas as pd


class _SymbolWindow(pd.api.indexers.BaseIndexer):
    """限制滚动窗口左边界，保证每个品种都从空的方差累加器开始。"""

    def get_window_bounds(self, num_values=0, min_periods=None, center=None, closed=None, step=None):
        end = np.arange(1, num_values + 1, dtype=np.int64)
        start = end - self.window_size
        # index_array 保存各品种首行位置。不能只屏蔽跨组结果，否则浮点余差会打破并列。
        start[self.index_array] = self.index_array
        np.maximum.accumulate(start, out=start)
        return start, end


def _forward_volatility(df, window):
    """输入按时间排好序，返回按行位置对齐的未来 window 期收益标准差。"""
    codes, symbols = pd.factorize(df["symbol"])
    if len(symbols) < 2:
        raise ValueError(f"品种数量太少(仅 {len(symbols)})，无法计算截面波动率")
    if not isinstance(window, (int, np.integer)) or window < 0:
        raise ValueError("window 必须为非负整数")

    volatility = np.full(len(df), np.nan)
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
    windows = _SymbolWindow(index_array=starts, window_size=window)
    volatility[order] = returns.rolling(windows).std().shift(-window).to_numpy()
    return volatility


def mark_volatility(df: pd.DataFrame, kind="ts", **kwargs):
    """【后验，有未来信息，不能用于实盘】标记时序/截面波动率最大/最小的N个时间段

    :param df: 标准K线数据，必须包含 dt, symbol, open, close, high, low, vol, amount 列
    :param kind: 波动率类型，'ts' 表示时序波动率，'cs' 表示截面波动率。截面并列取平均排名，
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
        valid = np.flatnonzero(~np.isnan(vol))
        high = np.zeros(len(dfr), dtype=bool)
        low = np.zeros(len(dfr), dtype=bool)
        if len(valid):
            # 仅对有效截面排名。并列取平均秩，避免大量并列的最低组被选入前 q1。
            values = vol[valid]
            groups = pd.Series(values).groupby(dfr["dt"].array.take(valid), sort=False, observed=True)
            rank = groups.rank(method="average", ascending=False, pct=True).to_numpy()
            maximum = groups.transform("max").to_numpy()
            minimum = groups.transform("min").to_numpy()
            distinct = maximum > minimum
            # 小截面即使没有跨过阈值，也保留真正的极值组；相等时两端均不选。
            if q1 > 0:
                high[valid] = distinct & ((rank <= q1) | (values == maximum))
            if q2 > 0:
                low[valid] = distinct & ((rank > 1 - q2) | (values == minimum))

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
