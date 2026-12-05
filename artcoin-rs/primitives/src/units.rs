//! Units and exact integer arithmetic (mirrors artcoin/core/units.py and fixed.py).

/// 1 ART = 10^8 artoshi.
pub const ARTOSHI: u64 = 100_000_000;
/// Hard supply cap: 21,000,000 ART in artoshi (2.1e15 < 2^51).
pub const MAX_SUPPLY: u64 = 21_000_000 * ARTOSHI;
/// Basis points: 1.00 = 10_000.
pub const BPS: u64 = 10_000;
/// Scores are integers in ten-thousandths.
pub const SCORE_SCALE: u64 = 10_000;

/// `num / den` rounded half-up on the exact fraction: `(2*num + den) / (2*den)`.
/// Panics only if `den == 0` (a programming error, never reachable from input).
#[inline]
pub fn round_div(num: u128, den: u128) -> u128 {
    (2 * num + den) / (2 * den)
}

/// Consensus arithmetic error. Overflow is an error value, never a wrap or a panic.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum MathError {
    Overflow,
    DivByZero,
}

impl core::fmt::Display for MathError {
    fn fmt(&self, f: &mut core::fmt::Formatter<'_>) -> core::fmt::Result {
        match self {
            MathError::Overflow => f.write_str("arithmetic overflow"),
            MathError::DivByZero => f.write_str("division by zero"),
        }
    }
}

impl std::error::Error for MathError {}

pub type MathResult<T> = Result<T, MathError>;

#[inline]
pub fn add_u128(a: u128, b: u128) -> MathResult<u128> {
    a.checked_add(b).ok_or(MathError::Overflow)
}

#[inline]
pub fn mul_u128(a: u128, b: u128) -> MathResult<u128> {
    a.checked_mul(b).ok_or(MathError::Overflow)
}

#[inline]
pub fn div_u128(a: u128, b: u128) -> MathResult<u128> {
    a.checked_div(b).ok_or(MathError::DivByZero)
}

/// `a * b / c` with floor division, computed in u128 with overflow checking.
#[inline]
pub fn mul_div(a: u128, b: u128, c: u128) -> MathResult<u128> {
    div_u128(mul_u128(a, b)?, c)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn round_div_is_half_up() {
        assert_eq!(round_div(1, 2), 1);
        assert_eq!(round_div(1, 3), 0);
        assert_eq!(round_div(2, 3), 1);
        assert_eq!(round_div(5, 10), 1);
        assert_eq!(round_div(0, 7), 0);
    }

    #[test]
    fn overflow_is_an_error() {
        assert_eq!(mul_u128(u128::MAX, 2), Err(MathError::Overflow));
        assert_eq!(div_u128(1, 0), Err(MathError::DivByZero));
        assert_eq!(mul_div(10, 3, 4), Ok(7));
    }

    #[test]
    fn supply_fits_51_bits() {
        assert!(MAX_SUPPLY < (1u64 << 51));
    }
}
