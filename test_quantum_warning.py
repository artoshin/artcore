"""The quantum-computer warning (docs/25-post-quantum.md) is shown, and a deposit needs the person's acknowledgement."""
import os, re, sys
os.environ.setdefault("ARTCOIN_NO_RUST", "1")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pytest
import artcoin.shield_cli as sc

HTML = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "wallet", "artcoin-wallet.html"), encoding="utf-8").read()


def _func(name):
    i = HTML.index(f"async function {name}(")
    return HTML[i:HTML.index("\n}\n", i)]


def test_web_wallet_shows_the_warning_and_both_deposit_buttons_check_the_box():
    assert 'id="pvQuantumWarn"' in HTML and 'id="pvQAck"' in HTML
    for must in ("quantum computer", "public on the blockchain", "spend every note", "trace back", "never keep savings"):
        assert must in HTML.split('id="pvQuantumWarn"')[1].split("</div>")[0], must
    for fn in ("pvShieldDeposit", "pvSpoolDeposit"):
        body = _func(fn)
        assert "$('pvQAck').checked" in body, fn
        # the check comes before any network call or key generation
        assert body.index("pvQAck") < min(i for i in (body.find("nodeGet("), body.find("PV.busy = true"), body.find("pvChainId")) if i >= 0), fn


def test_cli_always_prints_the_warning_and_a_terminal_must_confirm(monkeypatch, capsys):
    sc._quantum_gate(False)                                   # no terminal (pytest): warned, not blocked
    assert "QUANTUM-COMPUTER WARNING" in capsys.readouterr().err
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda _="": "yes")
    with pytest.raises(SystemExit):
        sc._quantum_gate(False)                               # a person who does not type I UNDERSTAND deposits nothing
    monkeypatch.setattr("builtins.input", lambda _="": "I UNDERSTAND")
    sc._quantum_gate(False)
    sc._quantum_gate(True)                                    # --yes
