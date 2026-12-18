//! A 股交易日历。2010–2026 沿用 v0.10.12 的 czsc/py/china_calendar.feather。
//! 2027 取自 2026-12-17 的 Tushare trade_cal（SSE 和 SZSE 逐日一致）。
//! 更新时核对全年每个自然日和上一交易日，确认周末均休市，再按年追加工作日休市表。
use chrono::{Datelike, NaiveDate, Weekday};

const FIRST_YEAR: i32 = 2010;
const LAST_YEAR: i32 = FIRST_YEAR + CLOSED.len() as i32 - 1;

// 按月日升序排列，数值为 month * 100 + day。周末调休上班也不交易。
#[rustfmt::skip]
const CLOSED: &[&[u16]] = &[
    /* 2010 */ &[101, 215, 216, 217, 218, 219, 405, 503, 614, 615, 616, 922, 923, 924, 1001, 1004, 1005, 1006, 1007],
    /* 2011 */ &[103, 202, 203, 204, 207, 208, 404, 405, 502, 606, 912, 1003, 1004, 1005, 1006, 1007],
    /* 2012 */ &[102, 103, 123, 124, 125, 126, 127, 402, 403, 404, 430, 501, 622, 1001, 1002, 1003, 1004, 1005],
    /* 2013 */ &[101, 102, 103, 211, 212, 213, 214, 215, 404, 405, 429, 430, 501, 610, 611, 612, 919, 920, 1001, 1002, 1003, 1004, 1007],
    /* 2014 */ &[101, 131, 203, 204, 205, 206, 407, 501, 502, 602, 908, 1001, 1002, 1003, 1006, 1007],
    /* 2015 */ &[101, 102, 218, 219, 220, 223, 224, 406, 501, 622, 903, 904, 1001, 1002, 1005, 1006, 1007],
    /* 2016 */ &[101, 208, 209, 210, 211, 212, 404, 502, 609, 610, 915, 916, 1003, 1004, 1005, 1006, 1007],
    /* 2017 */ &[102, 127, 130, 131, 201, 202, 403, 404, 501, 529, 530, 1002, 1003, 1004, 1005, 1006],
    /* 2018 */ &[101, 215, 216, 219, 220, 221, 405, 406, 430, 501, 618, 924, 1001, 1002, 1003, 1004, 1005, 1231],
    /* 2019 */ &[101, 204, 205, 206, 207, 208, 405, 501, 502, 503, 607, 913, 1001, 1002, 1003, 1004, 1007],
    /* 2020 */ &[101, 124, 127, 128, 129, 130, 131, 406, 501, 504, 505, 625, 626, 1001, 1002, 1005, 1006, 1007, 1008],
    /* 2021 */ &[101, 211, 212, 215, 216, 217, 405, 503, 504, 505, 614, 920, 921, 1001, 1004, 1005, 1006, 1007],
    /* 2022 */ &[103, 131, 201, 202, 203, 204, 404, 405, 502, 503, 504, 603, 912, 1003, 1004, 1005, 1006, 1007],
    /* 2023 */ &[102, 123, 124, 125, 126, 127, 405, 501, 502, 503, 622, 623, 929, 1002, 1003, 1004, 1005, 1006],
    /* 2024 */ &[101, 209, 212, 213, 214, 215, 216, 404, 405, 501, 502, 503, 610, 916, 917, 1001, 1002, 1003, 1004, 1007],
    /* 2025 */ &[101, 128, 129, 130, 131, 203, 204, 404, 501, 502, 505, 602, 1001, 1002, 1003, 1006, 1007, 1008],
    /* 2026 */ &[101, 102, 216, 217, 218, 219, 220, 223, 406, 501, 504, 505, 619, 925, 1001, 1002, 1005, 1006, 1007],
    /* 2027 */ &[101, 205, 208, 209, 210, 211, 212, 405, 503, 504, 505, 609, 915, 1001, 1004, 1005, 1006, 1007],
];

pub(crate) fn is_open(day: NaiveDate) -> Option<bool> {
    let holidays = CLOSED.get((day.year() - FIRST_YEAR) as usize)?;
    let mmdd = (day.month() * 100 + day.day()) as u16;
    Some(
        !matches!(day.weekday(), Weekday::Sat | Weekday::Sun)
            && holidays.binary_search(&mmdd).is_err(),
    )
}

/// 查询闭区间内的 A 股交易日。请求超出快照时返回错误，避免产生部分结果。
pub fn get_trading_dates(sdt: NaiveDate, edt: NaiveDate) -> anyhow::Result<Vec<NaiveDate>> {
    anyhow::ensure!(
        (FIRST_YEAR..=LAST_YEAR).contains(&sdt.year())
            && (FIRST_YEAR..=LAST_YEAR).contains(&edt.year()),
        "A 股交易日历覆盖 {FIRST_YEAR}-01-01 至 {LAST_YEAR}-12-31，请求 {sdt} 至 {edt} 超出范围"
    );
    Ok(sdt
        .iter_days()
        .take_while(|d| *d <= edt)
        .filter(|d| is_open(*d) == Some(true))
        .collect())
}

#[cfg(test)]
mod tests {
    use super::*;
    fn day(s: &str) -> NaiveDate {
        s.parse().unwrap()
    }

    #[test]
    fn snapshot_is_sorted_and_complete() {
        for (i, holidays) in CLOSED.iter().enumerate() {
            assert!(holidays.windows(2).all(|pair| pair[0] < pair[1]));
            for &mmdd in *holidays {
                let d = NaiveDate::from_ymd_opt(
                    FIRST_YEAR + i as i32,
                    u32::from(mmdd / 100),
                    u32::from(mmdd % 100),
                )
                .unwrap();
                assert!(!matches!(d.weekday(), Weekday::Sat | Weekday::Sun));
            }
        }
        assert_eq!(
            get_trading_dates(day("2010-01-01"), day("2027-12-31"))
                .unwrap()
                .len(),
            4371
        );
        assert_eq!(
            get_trading_dates(day("2027-01-01"), day("2027-12-31"))
                .unwrap()
                .len(),
            243
        );
    }

    #[test]
    fn cross_year_and_boundaries() {
        assert_eq!(
            get_trading_dates(day("2026-12-31"), day("2027-01-04")).unwrap(),
            [day("2026-12-31"), day("2027-01-04")]
        );
        assert!(
            get_trading_dates(day("2027-02-05"), day("2027-02-14"))
                .unwrap()
                .is_empty()
        );
        assert!(get_trading_dates(day("2027-12-31"), day("2028-01-01")).is_err());
        assert!(get_trading_dates(day("2009-12-31"), day("2010-01-01")).is_err());
    }
}
