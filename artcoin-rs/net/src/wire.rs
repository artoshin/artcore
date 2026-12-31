//! Frame format shared with `artcoin/network/p2p.py`:
//!
//! ```text
//! [4 magic "ART2"][12 command, NUL padded][4 length, LE][4 checksum = sha256(sha256(body))[..4]][body = JSON]
//! ```

use artcoin_crypto::hash::sha256;
use serde_json::Value;

pub const MAGIC: [u8; 4] = *b"ART2";
pub const HEADER_LEN: usize = 24;
pub const MAX_MSG_SIZE: usize = 4 * 1024 * 1024;

/// A decoded message: the command (ASCII) and the JSON payload.
#[derive(Debug, Clone, PartialEq)]
pub struct Message {
    pub command: String,
    pub payload: Value,
}

pub fn checksum(body: &[u8]) -> [u8; 4] {
    let d = sha256(&sha256(body));
    [d[0], d[1], d[2], d[3]]
}

/// Frame `body` (already serialised JSON) under `command` (cut / padded to 12 bytes like Python's `ljust(12)[:12]`).
pub fn encode_frame(command: &str, body: &[u8]) -> Vec<u8> {
    let mut out = Vec::with_capacity(HEADER_LEN + body.len());
    out.extend_from_slice(&MAGIC);
    let mut cmd = [0u8; 12];
    for (slot, b) in cmd.iter_mut().zip(command.bytes()) {
        *slot = b;
    }
    out.extend_from_slice(&cmd);
    out.extend_from_slice(&(body.len() as u32).to_le_bytes());
    out.extend_from_slice(&checksum(body));
    out.extend_from_slice(body);
    out
}

/// Serialise a JSON value (compact) and frame it.
pub fn encode_message(command: &str, payload: &Value) -> Vec<u8> {
    let body = serde_json::to_vec(payload).expect("a Value always serialises");
    encode_frame(command, &body)
}

/// The command field as Python reads it: trailing NULs stripped, then `decode('ascii', errors='ignore')`
/// (bytes >= 0x80 vanish, NULs in the middle stay).
fn command_text(raw: &[u8]) -> String {
    let end = raw.iter().rposition(|&b| b != 0).map_or(0, |i| i + 1);
    raw[..end].iter().filter(|b| b.is_ascii()).map(|&b| b as char).collect()
}

/// `decode_msg`: one complete frame at the start of `data` (extra bytes after it are ignored).
/// `None` for anything Python's `decode_msg` refuses: short data, wrong magic, length above `MAX_MSG_SIZE`,
/// truncated body, bad checksum, a body that is not valid UTF-8 / JSON.
pub fn decode_message(data: &[u8]) -> Option<Message> {
    if data.len() < HEADER_LEN || data[..4] != MAGIC {
        return None;
    }
    let length = u32::from_le_bytes([data[16], data[17], data[18], data[19]]) as usize;
    if length > MAX_MSG_SIZE {
        return None;
    }
    let end = HEADER_LEN.checked_add(length)?;
    if data.len() < end {
        return None;
    }
    let body = &data[HEADER_LEN..end];
    if checksum(body) != data[20..24] {
        return None;
    }
    // NOTE: serde_json rejects NaN / Infinity and allows nesting only up to 128; CPython's json.loads accepts the
    // former. No protocol message needs either, so a frame that differs here is malformed for us.
    let payload: Value = serde_json::from_slice(body).ok()?;
    Some(Message { command: command_text(&data[4..16]), payload })
}

/// The receive buffer of one connection (the part of `PeerConnection` that parses bytes).
#[derive(Debug, Default)]
pub struct FrameBuffer {
    buf: Vec<u8>,
}

/// The peer must be disconnected: its unprocessed data exceeds 2 x `MAX_MSG_SIZE`.
#[derive(Debug, PartialEq, Eq)]
pub struct Overflow;

impl FrameBuffer {
    pub fn new() -> Self {
        Self::default()
    }

    /// Bytes waiting for the rest of a frame.
    pub fn pending(&self) -> usize {
        self.buf.len()
    }

    /// `_recv_loop` + `_process_buf`: append `chunk`, refuse a buffer above 2 x `MAX_MSG_SIZE` (checked BEFORE
    /// parsing, as in Python), then return every complete frame in order.  Bytes before a magic are skipped, a
    /// frame whose checksum or JSON is bad is consumed and dropped silently, and a frame is consumed only once all
    /// `24 + length` bytes are present (even a length above `MAX_MSG_SIZE`: the 2 x MAX rule ends such a wait).
    pub fn feed(&mut self, chunk: &[u8]) -> Result<Vec<Message>, Overflow> {
        self.buf.extend_from_slice(chunk);
        if self.buf.len() > MAX_MSG_SIZE * 2 {
            return Err(Overflow);
        }
        let mut out = Vec::new();
        let mut pos = 0usize;
        while self.buf.len() - pos >= HEADER_LEN {
            let view = &self.buf[pos..];
            if view[..4] != MAGIC {
                // resynchronise on the next magic; keep a possible partial magic at the end
                match view.windows(4).position(|w| w == MAGIC) {
                    Some(i) => pos += i,
                    None => pos = self.buf.len() - 3,
                }
                continue;
            }
            let length = u32::from_le_bytes([view[16], view[17], view[18], view[19]]) as usize;
            let total = HEADER_LEN + length;
            if view.len() < total {
                break;
            }
            if let Some(m) = decode_message(&view[..total]) {
                out.push(m);
            }
            pos += total;
        }
        self.buf.drain(..pos);
        Ok(out)
    }
}
