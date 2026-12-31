//! artcoin-crypto: hashing, addresses and signature verification.
//!
//! Behaviour is pinned to the Python reference (artcoin/core/security.py),
//! including its error messages and its quirks (see `pyhex`).
#![forbid(unsafe_code)]

pub mod address;
pub mod hash;
pub mod p2p;
pub mod pyhex;
pub mod rescue;
pub mod ring;
pub mod scheme;
pub mod sig;

pub use address::{derive_address, is_valid_address};
pub use hash::{sha256, sha256_hex};
pub use scheme::{verify_sender, SenderError, SCHEME_INACTIVE_MSG};
pub use sig::{verify_signature, SigError};
