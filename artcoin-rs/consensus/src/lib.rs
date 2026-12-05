//! artcoin-consensus: the deterministic rules of the ArtCoin chain.
//!
//! Pure functions and data types only: no I/O, no clock, no randomness, no
//! floating point, no `HashMap` iteration in consensus paths. Time is always an
//! explicit parameter. The Python implementation is the reference; every
//! function here is tested against vectors/differential runs produced by it.
#![forbid(unsafe_code)]
#![deny(clippy::float_arithmetic)]

pub mod assets;
pub mod block_check;
pub mod codec;
pub mod chain;
pub mod difficulty;
pub mod fork;
pub mod governance;
pub mod mining;
pub mod models;
pub mod names;
pub mod nft_ops;
pub mod params;
pub mod poaw;
pub mod pyjson;
pub mod registry;
pub mod restore;
pub mod registry_math;
pub mod state;
pub mod rewards;
pub mod utxo;
