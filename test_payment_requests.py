"""Payment requests (docs/developers/payment-requests.md): the artcoin: URI / …/pay link parser shared by the wallet
extension and the explorer's /pay page (apps/wallet-extension/popup/payuri.js), and the memo the receiver matches."""
import json, os, shutil, subprocess, sys
import pytest
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

HERE = os.path.dirname(os.path.abspath(__file__))
LIB = os.path.join(HERE, "apps", "wallet-extension", "popup", "payuri.js")
A = "ART1" + "ab" * 36
B = "ART1" + "cd" * 36

JS = r"""
const P = require(process.argv[2]), A = process.argv[3], B = process.argv[4], out = {};
const tryp = (s) => { try { const r = P.parse(s); return { ...r, amount: r.amount === null ? null : r.amount.toString() }; } catch (e) { return { error: e.message }; } };
out.uri = tryp('artcoin:' + A + '?amount=100.5&label=Coffee%20Shop&message=Latte&invoice=INV-1042&exp=1797400000&net=testnet');
out.link = tryp('https://artcoinexplorer.vercel.app/pay?to=' + A + '&amount=0.00000001&invoice=X1');
out.name = tryp('artcoin:Coffee.art?amount=2');
out.noamt = tryp('artcoin:' + A);
out.req = tryp('artcoin:' + A + '?amount=1&req-tip=5');
out.unknown = tryp('artcoin:' + A + '?amount=1&foo=bar');
out.bad = ['artcoin:' + A + '?amount=1.123456789', 'artcoin:' + A + '?amount=-1', 'artcoin:' + A + '?amount=0', 'artcoin:ART1xyz',
           'artcoin:' + A + '?invoice=has%20space', 'artcoin:' + A + '?exp=soon', 'artcoin:' + A + '?net=moon', 'https://x.example/other?to=' + A,
           'artcoin:' + A + '?label=' + 'x'.repeat(101)].map((s) => tryp(s).error || 'ACCEPTED');
const f = { to: A, amount: '2.25', label: 'Coffee Shop', message: 'Latte & cake', invoice: 'INV-7', exp: 1797400000, net: 'testnet' };
out.built = P.build(f); out.round = tryp(out.built);
out.linkb = P.link('https://site.example/', f); out.roundl = tryp(out.linkb);
const r = P.parse(out.built);
out.expired = [P.expired(r, 1797400001), P.expired(r, 1797399999), P.expired(P.parse('artcoin:' + A), 4e9)];
out.memo = P.memo(r);
out.pays = [
  P.pays({ tx_type: 'transfer', sender: B, recipient: A, amount: 225000000, memo: 'INV-7' }, r, A),
  P.pays({ tx_type: 'transfer', sender: B, recipient: A, amount: 224999999, memo: 'INV-7' }, r, A),
  P.pays({ tx_type: 'transfer', sender: B, recipient: A, amount: 225000000, memo: 'INV-8' }, r, A),
  P.pays({ tx_type: 'transfer', sender: A, recipient: A, amount: 225000000, memo: 'INV-7' }, r, A),
  P.pays({ tx_type: 'token_transfer', sender: B, recipient: A, amount: 225000000, memo: 'INV-7' }, r, A),
];
const ids = new Set(); for (let i = 0; i < 200; i++) ids.add(P.newInvoice());
out.inv = { n: ids.size, ok: [...ids].every((x) => /^INV-[2-9A-HJ-NP-Z]{8}$/.test(x) && !P.check({ to: A, invoice: x }).error) };
const link = 'https://site.example/pay?to=' + A + '&amount=1&invoice=INV-7&exp=1797400000', uri = 'artcoin:' + A + '?amount=1&invoice=INV-7', ex = 'https://site.example/address/' + A;
out.reqs = [link, 'Please pay: ' + link + '. Thanks!', '"' + link + '"', '<' + link + '>', '(' + link + ')', link.replace(/&/g, '&amp;'), link.replace('https://', ''),
  link.replace('https', 'Https'), link.replace('/pay?', '/pay/?'), '\n ' + link + '\u200b\n', 'Pay ' + uri, uri + ',', uri.replace('artcoin', 'ArtCoin'), link + ' or ' + link]
  .map((s) => { const g = P.read(s), r = tryp(s); return [g && g.kind, P.isRequest(s), r.to, r.amount, r.invoice]; });
out.addrs = [A, ' ' + A + '\n', A.slice(0, 30) + '\n' + A.slice(30), A.toUpperCase(), 'my address: ' + A + '.', ex, ex + '?tab=art'].map((s) => P.read(s));
out.none = ['', 'hello', A + 'ab', A.slice(0, -1), A + ' ' + B, link + ' ' + link.replace('amount=1', 'amount=2'), 'https://site.example/payment?to=' + A.slice(0, 20), null].map((s) => P.read(s));
out.namek = P.read(' Coffee.ART ');
console.log(JSON.stringify(out));
"""


@pytest.fixture(scope="module")
def out(tmp_path_factory):
    if not shutil.which("node"):
        pytest.skip("node is not installed")
    d = tmp_path_factory.mktemp("payuri")
    js = d / "t.js"; js.write_text(JS)
    r = subprocess.run(["node", str(js), LIB, A, B], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


def test_uri_and_link(out):
    u = out["uri"]
    assert (u["to"], u["amount"], u["label"], u["message"], u["invoice"], u["exp"], u["net"]) == \
        (A, "10050000000", "Coffee Shop", "Latte", "INV-1042", 1797400000, "testnet")
    assert out["link"]["to"] == A and out["link"]["amount"] == "1" and out["link"]["invoice"] == "X1"
    assert out["name"]["name"] == "coffee.art" and out["name"]["to"] == "" and out["name"]["amount"] == "200000000"
    assert out["noamt"]["amount"] is None and out["unknown"]["amount"] == "100000000"
    assert "req-tip" in out["req"]["error"]


def test_bad_requests_are_refused(out):
    assert "ACCEPTED" not in out["bad"], out["bad"]


def test_build_round_trip(out):
    assert out["built"].startswith("artcoin:" + A + "?amount=2.25&")
    assert "%20" in out["built"] and "+" not in out["built"]
    for k in ("round", "roundl"):
        r = out[k]
        assert (r["to"], r["amount"], r["label"], r["message"], r["invoice"], r["exp"], r["net"]) == \
            (A, "225000000", "Coffee Shop", "Latte & cake", "INV-7", 1797400000, "testnet")
    assert out["linkb"].startswith("https://site.example/pay?to=" + A)


def test_expiry_memo_and_matching(out):
    assert out["expired"] == [True, False, False]
    assert out["memo"] == "INV-7"
    assert out["pays"] == [True, False, False, False, False]
    assert out["inv"] == {"n": 200, "ok": True}


def test_explorer_copy_is_identical():
    ex = os.path.join(os.path.dirname(HERE), "artcoin-explorer", "payuri.js")
    if not os.path.exists(ex):
        pytest.skip("explorer checkout not next to this repo")
    assert open(ex).read() == open(LIB).read()


def test_what_people_paste_is_understood(out):
    assert all(r == ["request", True, A, "100000000", "INV-7"] for r in out["reqs"]), out["reqs"]
    assert all(a == {"kind": "address", "value": A} for a in out["addrs"]), out["addrs"]
    assert out["none"] == [None] * 8 and out["namek"] == {"kind": "name", "value": "coffee.art"}


def test_the_web_wallet_carries_the_same_parser():
    html = open(os.path.join(HERE, "wallet", "artcoin-wallet.html"), encoding="utf-8").read()
    assert html.split("<script data-payuri>")[1].split("</script>")[0] == open(LIB, encoding="utf-8").read()
