//! ArtCoin node, layers 3-4: the Rust chain behind the P2P protocol engine, and a plain-threads TCP driver.
//! (`std::net` + threads: the engine is sans-I/O, so an async runtime can replace this file later without touching it.)
pub mod adapter;
pub mod driver;
pub mod persist;
