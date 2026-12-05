"""Writes docs/wire_vectors.json (and artcoin-rs/vectors/) -- reference vectors for the P2P wire format.

The ORACLE is the real Python code: `encode_msg`, `decode_msg`, `parse_addr` and `PeerConnection._process_buf`
(driven exactly like `_recv_loop` does: append, overflow check, process).  The Rust `artcoin-net` crate must
reproduce every value.  Payloads avoid floats, NaN and huge integers on purpose: JSON number text is the one
place where CPython and serde_json differ, and none of the protocol messages carries a float.

Usage: python3 tools/gen_wire_vectors.py [out.json]"""
import json, os, random, sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ.setdefault("ARTCOIN_NO_RUST", "1")
from artcoin.network import p2p as P  # noqa: E402

OUT = sys.argv[1] if len(sys.argv) > 1 else os.path.join(ROOT, "docs", "wire_vectors.json")


def canon(v):
    return json.dumps(v, sort_keys=True, separators=(",", ":"))


class _Sock:                         # PeerConnection only needs these three on disconnect
    def shutdown(self, *_): pass
    def close(self): pass


def run_stream(chunks):
    """Feed `chunks` (bytes) to a real PeerConnection exactly like _recv_loop; return (messages, overflow)."""
    out = []
    pc = P.PeerConnection(_Sock(), ("1.2.3.4", 1), lambda peer, cmd, payload: out.append([cmd, canon(payload)]),
                          lambda peer: None, autostart=False)
    for ch in chunks:
        pc._buf += ch
        if len(pc._buf) > P.MAX_MSG_SIZE * 2:
            return out, True
        pc._process_buf()
        if not pc.connected:
            return out, True
    return out, False


def rand_payload(r, depth=0):
    kinds = ["int", "str", "bool", "null"] + (["list", "dict"] if depth < 3 else [])
    k = r.choice(kinds)
    if k == "int": return r.choice([0, 1, -1, 255, 2**31, 2**53, -2**40, r.randrange(-10**9, 10**9)])
    if k == "bool": return r.random() < .5
    if k == "null": return None
    if k == "str":
        return "".join(r.choice(["a", "Z", " ", "\"", "\\", "\n", "\t", "é", "Ж", "монгол", "😀", "\u2028", "\x7f", "\x00", "/"])
                       for _ in range(r.randrange(0, 12)))
    if k == "list": return [rand_payload(r, depth + 1) for _ in range(r.randrange(0, 4))]
    return {r.choice(["a", "b", "type", "hash", "items", "ключ", "k k"]) + str(i): rand_payload(r, depth + 1)
            for i in range(r.randrange(0, 4))}


def build() -> dict:
    r = random.Random(20261031)
    cmds = ["version", "verack", "getblocks", "inv", "getdata", "block", "tx", "attest", "ping", "pong",
            "getpeers", "peers", "reject", "x", "abcdefghijkl", "abcdefghijklmnop", "wörd"]
    # 1. encode: command + payload -> frame bytes (payload text is what json.dumps wrote)
    encode = []
    for i in range(300):
        cmd = cmds[i % len(cmds)]
        pl = {"n": i} if i < 20 else {"p": rand_payload(r)}
        frame = P.encode_msg(cmd, pl)
        encode.append({"command": cmd, "body": frame[24:].decode(), "frame": frame.hex()})
    # 2. decode: any bytes -> (command, payload) or None
    good = [bytes.fromhex(e["frame"]) for e in encode]
    decode = []

    def add(b: bytes):
        res = P.decode_msg(b)
        decode.append({"data": b.hex(), "result": None if res is None else [res[0], canon(res[1])]})
    for b in good[:80]:
        add(b)
    for b in good[:60]:                                  # truncated / extended / corrupted
        add(b[:len(b) - 1]); add(b + b"junk"); add(b[:10])
        c = bytearray(b); c[-1] ^= 1; add(bytes(c))      # body changed -> checksum
        c = bytearray(b); c[21] ^= 1; add(bytes(c))      # checksum changed
        c = bytearray(b); c[0] ^= 1; add(bytes(c))       # magic
    # hand-made frames: wrong JSON, bad UTF-8, empty body, huge length, non-ascii command, NUL inside command
    def frame(cmd_raw: bytes, body: bytes, length=None, chk=None):
        return (P.MAGIC + cmd_raw.ljust(12, b"\0")[:12] + (len(body) if length is None else length).to_bytes(4, "little")
                + (P.msg_checksum(body) if chk is None else chk) + body)
    for body in [b"", b"{}", b"[]", b"null", b"12", b'"x"', b"{", b"\xff\xfe", b'{"a":1}  ', b' {"a":1}',
                 b'{"a":1,"a":2}', b'{"a":[1,2,3,{"b":null}]}', "{\"é\":\"\\u00e9\"}".encode(),
                 b'{"a":1}\n', b"\xef\xbb\xbf{}"]:
        add(frame(b"ping", body))
    add(frame(b"p\xc3\xa9ng", b"{}"))                    # non-ascii bytes in the command are dropped
    add(frame(b"pi\0ng", b"{}"))                         # NUL inside stays
    add(frame(b"\0" * 12, b"{}"))                        # empty command
    add(frame(b"abcdefghijkl", b"{}"))                   # full 12-byte command
    add(frame(b"ping", b"{}", length=P.MAX_MSG_SIZE + 1))
    add(frame(b"ping", b"{}", length=3))                 # length shorter than the body -> checksum of the cut
    add(frame(b"ping", b"{}", length=5))                 # length longer than the data
    add(frame(b"ping", b"{}", chk=b"\0\0\0\0"))
    big = b'{"x":"' + b"a" * 100000 + b'"}'
    add(frame(b"block", big))
    # 3. streams: chunked delivery incl. garbage between frames (the buffer resynchronises byte by byte)
    streams = []

    def stream(chunks):
        msgs, dead = run_stream(chunks)
        enc = []
        for c in chunks:                      # long runs of one byte are stored as {"fill": byte, "count": n}
            enc.append({"fill": c[0], "count": len(c)} if len(c) > 4096 and len(set(c)) == 1 else c.hex())
        streams.append({"chunks": enc, "messages": msgs, "closed": dead})
    for i in range(60):
        parts = [good[r.randrange(len(good))] for _ in range(r.randrange(1, 6))]
        noise = lambda: bytes(r.randrange(256) for _ in range(r.randrange(0, 40))) if r.random() < .5 else b""
        blob = b"".join(noise() + p for p in parts) + noise()
        cuts = sorted(r.sample(range(1, len(blob)), min(len(blob) - 1, r.randrange(0, 8)))) if len(blob) > 1 else []
        chunks, last = [], 0
        for c in cuts + [len(blob)]:
            chunks.append(blob[last:c]); last = c
        stream([c for c in chunks if c])
    stream([good[0][:7], good[0][7:]])                                     # split inside the header
    stream([b"".join(good[:5])])                                           # five frames in one read
    stream([b"".join(good[:5])[i:i + 1] for i in range(len(b"".join(good[:5])))])   # byte by byte
    stream([b"\0" * 30, good[1]])                                          # leading zeros
    stream([P.MAGIC[:3] + P.MAGIC + good[2][4:]])                          # a false magic prefix
    stream([frame(b"ping", b"{}", length=100) , b"x" * 99])               # announced length, junk body: consumed once complete
    stream([frame(b"ping", b"{}", length=P.MAX_MSG_SIZE * 3)[:24], b"z" * 1000])   # huge length: waits (no early reject)
    stream([b"a" * (P.MAX_MSG_SIZE * 2 + 1)])                              # > 2 x MAX in the buffer -> disconnect
    stream([b"a" * (P.MAX_MSG_SIZE * 2)])                                  # exactly 2 x MAX: still alive
    # exact size boundary: JSON `{}` padded with spaces to N body bytes (stored as a spec, not as 8 MB of hex)
    boundary = []
    for n in (P.MAX_MSG_SIZE - 1, P.MAX_MSG_SIZE, P.MAX_MSG_SIZE + 1):
        body = b"{}" + b" " * (n - 2)
        res = P.decode_msg(frame(b"ping", body))
        boundary.append({"body_len": n, "result": None if res is None else [res[0], canon(res[1])]})
    # 4. peer addresses
    addrs = ["1.2.3.4:6001", "localhost:5001", "a:1", "a:65535", "a:65536", "a:0", "a:", ":80", "a", "a:b", "a:80:90",
             "a:0080", "a:²", "a:٣", "münchen:80", "ex ample:80", "h\x1f:80", "h\u00a0:80", "h\t:80", "::1:80",
             "[::1]:80", "a:+80", "a:-1", "a: 80", "a:80 ", "x" * 98 + ":1", "x" * 99 + ":1", "x" * 100 + ":1", "a:١٢٣",
             "h~:1", "h!:1", "h\x7f:1", "h\x00:1", "seed1.artcoin.network:6001", "😀:80", "a:8\u0663"]
    parse = []
    for a in addrs:
        res = P.parse_addr(a)
        parse.append({"addr": a, "result": None if res is None else [res[0], res[1]]})
    return {
        "spec": "Frame = MAGIC(4) cmd(12, NUL padded) len(4 LE) checksum(4 = dsha256(body)[:4]) body(JSON). "
                "Python is the oracle: encode_msg, decode_msg, PeerConnection._process_buf, parse_addr.",
        "magic": P.MAGIC.hex(), "max_msg_size": P.MAX_MSG_SIZE,
        "encode": encode, "decode": decode, "decode_boundary": boundary, "streams": streams, "parse_addr": parse,
    }


if __name__ == "__main__":
    data = build()
    text = json.dumps(data, indent=0, ensure_ascii=True)
    with open(OUT, "w") as f:
        f.write(text)
    vec = os.path.join(ROOT, "artcoin-rs", "vectors", "wire_vectors.json")
    if os.path.isdir(os.path.dirname(vec)) and os.path.abspath(OUT) != os.path.abspath(vec):
        with open(vec, "w") as f:
            f.write(text)
    print("wrote", OUT, f"({len(text)//1024} KiB): {len(data['encode'])} encode, {len(data['decode'])} decode, "
          f"{len(data['streams'])} streams, {len(data['parse_addr'])} addresses")
