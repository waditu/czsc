//! 截面标签的前向样本标准差。只合并窗口内的统计量，不从方差中减去已滑出的收益。

#[derive(Clone, Copy, Default)]
struct Moments {
    mean: f64,
    m2: f64,
}

impl Moments {
    // Welford 在线更新。非有限收益（含品种边界的 NaN）只污染包含它的前缀或后缀。
    fn push(&mut self, x: f64, len: usize) {
        let delta = x - self.mean;
        self.mean += delta / len as f64;
        self.m2 += delta * (x - self.mean);
    }
}

/// out[i] 对应 returns[i+1..=i+window]；窗口不满或不足两个观测时为 NaN。
/// 每个长度为 window 的块预存后缀统计量，再依次合入下一块的前缀。
/// 每项至多进入两次累加器，总耗时 O(n)，额外空间 O(window)。
pub(crate) fn forward_std(returns: &[f64], window: usize) -> Vec<f64> {
    let mut out = vec![f64::NAN; returns.len()];
    if window < 2 || window >= returns.len() {
        return out;
    }
    let valid_len = returns.len() - window;
    let mut suffix = vec![Moments::default(); window.min(valid_len)];
    for (block, chunk) in out[..valid_len].chunks_mut(window).enumerate() {
        let data = &returns[block * window + 1..];
        // 这一项属于块内的每一个窗口。以它为原点，避免大数的均值舍入到端点丢失方差。
        let origin = data[window - 1];
        if !origin.is_finite() {
            continue;
        }
        let mut left = Moments::default();
        for i in (0..window).rev() {
            left.push(data[i] - origin, window - i);
            if i < chunk.len() {
                suffix[i] = left;
            }
        }
        let mut right = Moments::default();
        for (i, result) in chunk.iter_mut().enumerate() {
            let mut m2 = suffix[i].m2;
            if i > 0 {
                right.push(data[window + i - 1] - origin, i);
                // 两段合并时补上均值差产生的组间离差平方和。
                let diff = suffix[i].mean - right.mean;
                let weight = i as f64 * (window - i) as f64 / window as f64;
                m2 += right.m2 + diff * diff * weight;
            }
            *result = (m2 / (window - 1) as f64).sqrt();
        }
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn adjacent_large_values_keep_their_spread_across_a_block_boundary() {
        let a = 2_f64.powi(27);
        let step = 2_f64.powi(-25);
        let out = forward_std(&[f64::NAN, a, a + step, a], 2);
        let expected = step / 2_f64.sqrt();
        assert!((out[0] - expected).abs() < expected * 1e-14);
        assert_eq!(out[0], out[1]);
    }

    #[test]
    fn windows_match_direct_sample_std_across_blocks_and_missing_returns() {
        let mut data: Vec<_> = (0..71).map(|i| (i as f64 * 0.7).sin()).collect();
        data[0] = f64::NAN;
        data[13] = f64::INFINITY;
        data[29] = f64::NAN;
        for w in 0..=data.len() + 1 {
            let out = forward_std(&data, w);
            assert_eq!(out.len(), data.len());
            for (i, &actual) in out.iter().enumerate() {
                if w < 2 || i + w >= data.len() {
                    assert!(actual.is_nan());
                    continue;
                }
                let window = &data[i + 1..=i + w];
                if window.iter().any(|v| !v.is_finite()) {
                    assert!(actual.is_nan());
                    continue;
                }
                let mean = window.iter().sum::<f64>() / w as f64;
                let m2: f64 = window.iter().map(|x| (x - mean).powi(2)).sum();
                let expected = (m2 / (w - 1) as f64).sqrt();
                assert!((actual - expected).abs() < 1e-13, "i={i}, w={w}");
            }
        }
    }
}
