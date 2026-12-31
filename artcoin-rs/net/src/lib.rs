//! ArtCoin P2P, layer 1: the wire format.  No sockets, no clock, no threads (sans-I/O): everything here
//! is a pure function of bytes, so it can be tested against the Python node's own output
//! (`tools/gen_wire_vectors.py`) and later driven by any I/O wrapper.
//!
//! Network code is *behaviour*, not consensus: a difference here cannot split the chain.  It still has to
//! interoperate with the Python node byte for byte, which the vectors check.

pub mod addr;
pub mod wire;
pub mod proto;
