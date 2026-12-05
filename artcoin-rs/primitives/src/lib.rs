//! artcoin-primitives: units, exact integer helpers and Python-compatible JSON text.
//!
//! Everything consensus-critical in ArtCoin is an integer. This crate holds the
//! few building blocks the other crates share. No floating point, no I/O, no clock.
#![forbid(unsafe_code)]
#![deny(clippy::float_arithmetic)]

pub mod json;
pub mod units;

pub use units::*;
