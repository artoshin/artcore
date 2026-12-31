"""Facts about the environment that consensus silently depends on. If one of these
fails, a node on this machine would accept/reject different data than the others."""
import hashlib

from artcoin.core import security as S

N = 0xFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFEBAAEDCE6AF48A03BBFD25E8CD0364141


def _der(r, s):
    def enc(x):
        b = x.to_bytes((x.bit_length() + 7) // 8 or 1, "big")
        return b"\x02" + bytes([len(b) + (b[0] >> 7)]) + (b"\x00" if b[0] & 0x80 else b"") + b
    body = enc(r) + enc(s)
    return b"\x30" + bytes([len(body)]) + body


def _parse(d):
    rl = d[3]
    r = int.from_bytes(d[4:4 + rl], "big")
    i = 4 + rl
    return r, int.from_bytes(d[i + 2:i + 2 + d[i + 1]], "big")


def test_high_s_der_signature_is_rejected():
    """libsecp256k1 rejects high-S; older coincurve releases normalised it first and would
    ACCEPT it. Accepting a signature the other nodes reject splits the chain, so this is
    pinned. If this fails: install a coincurve version that does not normalise."""
    from coincurve import PrivateKey
    sk = PrivateKey(b"\x01" * 32)
    pub = sk.public_key.format(compressed=False)[1:].hex()
    msg = "ab" * 32
    r, s = _parse(sk.sign(msg.encode()))
    assert S.verify_signature(pub, _der(r, s).hex(), msg)[0] is True
    assert S.verify_signature(pub, _der(r, N - s).hex(), msg)[0] is False


def test_bytes_fromhex_accepts_whitespace_between_bytes():
    """Public keys / signatures are parsed with bytes.fromhex, which skips whitespace. The Rust
    core copies this rule exactly (crypto/src/pyhex.rs); if CPython ever changes it, update both."""
    assert bytes.fromhex("ab cd\n01") == b"\xab\xcd\x01"
    try:
        bytes.fromhex("a bcd")
    except ValueError:
        pass
    else:
        raise AssertionError("space inside a byte pair must stay invalid")


def test_ripemd160_available():
    hashlib.new("ripemd160", b"x")      # OpenSSL 3 builds may drop it: addresses need it


def test_action_memo_json_rules():
    """Consensus rules on top of json.loads (shared with the Rust core, see pyjson.rs)."""
    from types import SimpleNamespace as NS
    from artcoin.core.actions import _json, MAX_JSON_DEPTH
    ok = lambda m: _json(NS(memo=m))
    assert ok('{"a": 1}') == {"a": 1}
    assert ok('{"a": NaN}') is not None                      # CPython accepts NaN; so do we
    assert ok('{"a":1,"a":2}') == {"a": 2}                   # last duplicate wins
    assert ok("[1]") is None                                 # not an object
    deep = lambda n: '{"k":' + "[" * n + "]" * n + "}"
    assert ok(deep(MAX_JSON_DEPTH - 1)) is not None
    assert ok(deep(MAX_JSON_DEPTH)) is None                  # object (1) + 16 arrays = depth 17
    assert ok("[" * 5000) is None                            # no RecursionError, plain rejection
    assert ok('{"a":"\\ud800"}') is None                     # lone surrogate
    assert ok('{"a":"\\ud83d\\ude00"}') == {"a": "\U0001F600"}
    assert ok('{"a":"[[[[ not nesting"}') is not None        # brackets inside strings do not count


def test_name_rule_whitespace_table_equals_cpython_isspace():
    """The validator-name rules use an explicit whitespace table (registry._SPACE_CPS) instead of
    str.isspace(). They must agree for EVERY code point; if a future Python changes isspace(), the
    table (and artcoin-rs/consensus/src/names.rs) must be reviewed on purpose."""
    from artcoin.validator.registry import _SPACE_CPS
    bad = [cp for cp in range(0x110000) if chr(cp).isspace() != (cp in _SPACE_CPS)]
    assert bad == [], bad[:5]
