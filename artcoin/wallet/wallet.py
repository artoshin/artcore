"""ArtCoin — Wallet (ECDSA secp256k1 + BIP39 mnemonic)"""

import hashlib, json, os, time, base64
from typing import Optional

from ..core.models import Transaction
from ..core.constants import MIN_TX_FEE, FEE_PER_BYTE
from ..core.units import art_to_artoshi, artoshi_to_str
from ..core.security import derive_address
from ..core import rescue as _rescue
from . import hd as _hd


def _rescue_for(privkey, given_entropy, rescue_secret, account, given_rescue) -> bytes:
    """The rescue commitment of a new Wallet object (see Wallet._set_rescue)."""
    if privkey is not None and given_entropy is None:
        return given_rescue if given_rescue is not None else _rescue.NO_RESCUE
    return _rescue.commitment(rescue_secret, account)


class Wallet:
    """
    ECDSA secp256k1 + BIP39 12-word seed phrase.
    - Address: ART1... (similar to Base58Check)
    - Signing: signs transactions with the private key
    """

    # entropy bytes of the seed phrase lengths a wallet may have: 12 words = 128 bit, 24 words = 256 bit.
    # 24 words are the choice for a coin that should outlive Grover-style attacks on a 128-bit seed (docs/25-post-quantum.md);
    # 12 stays the default so existing instructions, wallets and the web wallet keep working unchanged.
    WORDS_TO_BYTES = {12: 16, 24: 32}

    def __init__(self, label: str = "", _entropy: Optional[bytes] = None,
                 _privkey: Optional[bytes] = None, words: int = 12, account: int = 0,
                 _rescue: Optional[bytes] = None, scheme: Optional[str] = None):
        """A new wallet derives its keys the standard way (BIP39 / BIP32 / BIP44, wallet/hd.py). `scheme` chooses it
        explicitly; entropy passed without one keeps the earlier derivation ("v2"), which the golden vectors use."""
        self.label = label
        if scheme is None:
            scheme = _hd.SCHEME_V2 if _entropy is not None else _hd.SCHEME_BIP44
        if scheme not in _hd.SCHEMES:
            raise ValueError("unknown key derivation: " + str(scheme))
        self.scheme = scheme
        self._generate(_entropy=_entropy, _privkey=_privkey, words=words, account=account, _rescue=_rescue)

    def _generate(self, _entropy: Optional[bytes] = None,
                  _privkey: Optional[bytes] = None, words: int = 12, account: int = 0,
                  _rescue: Optional[bytes] = None):
        """
        the private key is deterministically derived from the seed phrase
        (self.scheme: "bip44", or "v2" for wallets made earlier) instead of
        being generated independently of it. Before that, the
        12-word mnemonic only ever encoded the *first half* of a randomly
        generated 32-byte private key -- the other 16 bytes were never
        recoverable from the seed phrase at all, so `from_seed_phrase()`
        could never actually reconstruct the original wallet. Deriving the
        full private key from the entropy (which the mnemonic *does* fully
        encode) makes seed-phrase restoration actually work.
        """
        if words not in self.WORDS_TO_BYTES:
            raise ValueError("a seed phrase has 12 or 24 words")
        if not (isinstance(account, int) and 0 <= account < 2 ** 32):
            raise ValueError("account must be an integer in 0 .. 2**32-1")
        self.account = account
        if _privkey is not None:
            if account:
                raise ValueError("an account index needs a seed phrase, not a bare private key")
            entropy   = _entropy or hashlib.sha256(_privkey).digest()[:16]
            priv_bytes = _privkey
            rescue_secret = entropy
        else:
            entropy    = _entropy or os.urandom(self.WORDS_TO_BYTES[words])
            rescue_secret = entropy
            if self.scheme == _hd.SCHEME_BIP44:
                priv_bytes, rescue_secret = _hd.phrase_keys(self._generate_mnemonic(entropy), account)
            elif account == 0:
                priv_bytes = hashlib.sha256(entropy + b"ARTCOIN-V2-SEED").digest()
            else:
                # account i >= 1 of the same seed: a separate key (and so a separate, never-yet-revealed address) that
                # the seed phrase alone restores. Account 0 is the original key, unchanged.
                priv_bytes = hashlib.sha256(entropy + b"ARTCOIN-V2-ACCT" + account.to_bytes(4, "big")).digest()

        self._load_keys(priv_bytes)

        self._entropy    = entropy
        # the rescue commitment (core/rescue.py): derived from the seed phrase, so a wallet restored from a bare private key
        # cannot compute it -- it is then given by the caller (taken from the wallet file) or NO_RESCUE
        self._set_rescue(_rescue_for(_privkey, _entropy, rescue_secret, account, _rescue))
        self.address     = self._derive_address(self.public_key_hex)
        # audit #13: a wallet restored from a bare private key has no seed phrase -- showing one that derives ANOTHER
        # address would mislead the owner into backing up the wrong thing
        self.seed_phrase = "" if (_privkey is not None and _entropy is None) else self._generate_mnemonic(entropy)

    def _load_keys(self, priv_bytes: bytes):
        """
        (Step 2 -- crypto hardening) coincurve (libsecp256k1, the
        same C library Bitcoin Core itself uses, audited and constant-time)
        is now the primary backend. The pure-Python `ecdsa` package is kept
        only as a fallback for environments where coincurve can't be
        installed. `public_key_hex` is always the same 64-byte raw X||Y
        encoding regardless of backend, so addresses and stored wallet
        files are unaffected by which backend produced them.
        """
        self.private_key_hex = priv_bytes.hex()
        try:
            from coincurve import PrivateKey
            sk = PrivateKey(priv_bytes)
            pub_uncompressed = sk.public_key.format(compressed=False)  # 0x04 + X + Y
            self.ecdsa_public_key_hex = pub_uncompressed[1:].hex()
            self.public_key_hex = self.ecdsa_public_key_hex + getattr(self, "rescue_commitment_hex", _rescue.NO_RESCUE_HEX)
            self._sk, self._vk, self._backend = sk, None, "coincurve"
            return
        except ImportError:
            pass

        try:
            from ecdsa import SigningKey, SECP256k1
            sk = SigningKey.from_string(priv_bytes, curve=SECP256k1)
            self._sk, self._vk = sk, sk.get_verifying_key()
            self.ecdsa_public_key_hex = self._vk.to_string().hex()
            self.public_key_hex = self.ecdsa_public_key_hex + getattr(self, "rescue_commitment_hex", _rescue.NO_RESCUE_HEX)
            self._backend = "ecdsa"
            return
        except ImportError:
            pass

        # audit #13: NEVER fall back to a fake key -- funds sent to an address nobody can sign for are lost
        raise RuntimeError("no secp256k1 library: install coincurve (pip install coincurve) before creating a wallet")

    def _set_rescue(self, commitment: bytes):
        """public_key_hex is the SPEND KEY that goes into every transaction: the 64-byte ECDSA key + the 32-byte rescue
        commitment (docs/29-address-v1.md). ecdsa_public_key_hex is the ECDSA key alone."""
        if len(commitment) != 32:
            raise ValueError("a rescue commitment has 32 bytes")
        self.rescue_commitment_hex = commitment.hex()
        self.public_key_hex = self.ecdsa_public_key_hex + self.rescue_commitment_hex

    @property
    def has_rescue_key(self) -> bool:
        return getattr(self, "rescue_commitment_hex", _rescue.NO_RESCUE_HEX) != _rescue.NO_RESCUE_HEX

    def _derive_address(self, pubkey_hex: str) -> str:
        """Spend key -> ART1... address (matches core.security.derive_address)"""
        return derive_address(pubkey_hex)

    def _generate_mnemonic(self, entropy: bytes) -> str:
        """BIP39 12-word seed phrase (16 bytes of entropy)"""
        # audit #13: a made-up phrase that does not restore the wallet is worse than none -- require the real library
        try:
            from mnemonic import Mnemonic
        except ImportError:
            raise RuntimeError("the 'mnemonic' package is required (pip install mnemonic): refusing to invent a seed phrase") from None
        return Mnemonic("english").to_mnemonic(entropy)

    @classmethod
    def from_seed_phrase(cls, label: str, seed_phrase: str, account: int = 0, scheme: str = _hd.SCHEME_BIP44) -> "Wallet":
        """Restore a wallet from its 12- or 24-word seed phrase (fully restores the private key).
        `account` > 0 restores a further account of the same seed (see derive_account). A phrase made before the standard
        derivation needs scheme="v2": the same words give another address there."""
        from mnemonic import Mnemonic
        mnemo   = Mnemonic("english")
        entropy = bytes(mnemo.to_entropy(seed_phrase))
        if len(entropy) not in cls.WORDS_TO_BYTES.values():
            raise ValueError("a seed phrase has 12 or 24 words")
        return cls(label=label, _entropy=entropy, account=account, scheme=scheme)

    def derive_account(self, index: int) -> "Wallet":
        """Another account of the same seed phrase: a fresh address whose public key has never been on chain.
        Moving funds there after spending (`cli.py rotate`) keeps a balance from sitting on an address whose public key
        is already public -- the exposure a quantum attacker would use (docs/25-post-quantum.md)."""
        if not self.seed_phrase:
            raise ValueError("this wallet has no seed phrase (it was restored from a bare private key): "
                             "only seed-derived wallets can derive further accounts")
        return Wallet.from_seed_phrase(self.label, self.seed_phrase, account=index, scheme=self.scheme)

    @classmethod
    def from_private_key(cls, label: str, private_key_hex: str, rescue_commitment_hex: str = "") -> "Wallet":
        """Restore a wallet from a private key hex. A private key alone does not hold the rescue commitment: pass it (it is
        the last 32 bytes of the wallet's public key) to get the wallet's real address; without it the wallet gets
        NO_RESCUE, which is a DIFFERENT address unless the key never had a rescue key (a stealth one-time key)."""
        rc = bytes.fromhex(rescue_commitment_hex) if rescue_commitment_hex else None
        return cls(label=label, _privkey=bytes.fromhex(private_key_hex), _rescue=rc)

    def sign(self, message: str) -> str:
        """
        Signs a message with ECDSA/secp256k1.
        - coincurve backend: DER-encoded signature, libsecp256k1
          normalizes low-S automatically so no extra step is needed.
        - ecdsa backend (fallback): raw r||s, low-S (BIP-62) is enforced
          manually here (-- otherwise ~50% of the time it would
          reject its own valid signature).
        Both hash the message with SHA-256 before signing (the `ecdsa`
        library's hidden default used to be SHA-1 -- a weaker hash
        function).
        """
        msg_bytes = message.encode()
        if self._backend == "coincurve" and self._sk:
            return self._sk.sign(msg_bytes, hasher=lambda m: hashlib.sha256(m).digest()).hex()
        if self._backend == "ecdsa" and self._sk:
            from ecdsa import SECP256k1
            sig = self._sk.sign(msg_bytes, hashfunc=hashlib.sha256)
            n = SECP256k1.order
            r = int.from_bytes(sig[:32], "big")
            s_ = int.from_bytes(sig[32:], "big")
            if s_ > n // 2:
                s_ = n - s_
            return (r.to_bytes(32, "big") + s_.to_bytes(32, "big")).hex()
        # audit #14: never return a made-up signature
        raise RuntimeError("cannot sign: no usable secp256k1 backend")

    def create_tx(self, blockchain, recipient: str,
                  amount, fee=None, memo: str = "") -> Transaction:
        """
        Build a signed transaction.
        `amount`/`fee` are given by the caller as plain ART amounts (e.g.
        1.5, "0.001") -- converted to int artoshi exactly once, here.
        """
        nonce   = self._next_nonce(blockchain)
        min_fee = max(250 * FEE_PER_BYTE, MIN_TX_FEE)

        amount_artoshi = art_to_artoshi(amount)
        fee_artoshi    = art_to_artoshi(fee) if fee is not None else min_fee

        chain_id = getattr(blockchain, 'chain_id', '')
        tx = Transaction(
            sender     = self.address,
            recipient  = recipient,
            amount     = amount_artoshi,
            fee        = fee_artoshi,
            nonce      = nonce,
            timestamp  = int(time.time()),
            tx_type    = "transfer",
            memo       = memo,
            public_key = self.public_key_hex,
            chain_id   = chain_id,
        )
        tx.signature = self.sign(tx.tx_hash())
        if fee is None:
            # default fee = the REAL minimum for this tx's size (signature and
            # public key included), with headroom for DER-signature jitter
            tx.fee = tx.calc_min_fee() + 8 * FEE_PER_BYTE
            for _ in range(8):
                tx.signature = self.sign(tx.tx_hash())
                if tx.fee >= tx.calc_min_fee():
                    break
                tx.fee += 8 * FEE_PER_BYTE
        return tx

    def _next_nonce(self, blockchain) -> int:
        """Nonce for this wallet's next transaction. A chain object that knows
        its mempool (Blockchain.next_nonce, or a stub carrying the node's
        `next_nonce`) counts the transactions still waiting, so several
        transfers can be queued before a block confirms the first."""
        fn = getattr(blockchain, "next_nonce", None)
        if callable(fn):
            return int(fn(self.address))
        return blockchain.account_nonces[self.address] + 1

    # -- On-chain actions (see core/actions.py) ----------------------------
    def create_action(self, blockchain, tx_type: str, recipient: str = "0" * 64,
                      amount: int = 0, memo: str = "", fee=None,
                      nonce: Optional[int] = None) -> Transaction:
        """Build a signed action transaction. `amount` is INT ARTOSHI (the burn
        some actions require; 0 otherwise). The fee defaults to the minimum for
        the transaction's size. Every node applies it identically."""
        chain_id = getattr(blockchain, "chain_id", blockchain if isinstance(blockchain, str) else "")
        if nonce is None:
            nonce = self._next_nonce(blockchain)
        tx = Transaction(sender=self.address, recipient=recipient, amount=int(amount),
                         fee=0, nonce=nonce, timestamp=int(time.time()),
                         tx_type=tx_type, memo=memo, public_key=self.public_key_hex,
                         chain_id=chain_id)
        tx.signature = self.sign(tx.tx_hash())   # only to know the signature's size
        if fee is not None:
            tx.fee = art_to_artoshi(fee)
            tx.signature = self.sign(tx.tx_hash())
        else:
            # DER signatures vary by a byte or two (and a random-k signer gives a
            # different one every time), so leave 8 bytes of headroom in the fee
            # and re-check against the FINAL signature.
            tx.fee = tx.calc_min_fee() + 8 * FEE_PER_BYTE
            for _ in range(8):
                tx.signature = self.sign(tx.tx_hash())
                if tx.fee >= tx.calc_min_fee():
                    break
                tx.fee += 8 * FEE_PER_BYTE
        return tx

    @staticmethod
    def _j(obj) -> str:
        return json.dumps(obj, separators=(",", ":"), sort_keys=True, ensure_ascii=False)

    def nft_transfer_tx(self, blockchain, to_address: str, nft_id: str, **kw):
        return self.create_action(blockchain, "nft_transfer", to_address, 0, nft_id, **kw)

    def nft_merge_tx(self, blockchain, nft_ids, burn_artoshi: int, **kw):
        return self.create_action(blockchain, "nft_merge", "0" * 64, burn_artoshi,
                                  self._j({"nfts": list(nft_ids)}), **kw)

    def validator_register_tx(self, blockchain, burn_ids, lock_ids, name: str = "", **kw):
        from ..core.constants import VALIDATOR_BURN
        return self.create_action(blockchain, "validator_register", "0" * 64, VALIDATOR_BURN,
                                  self._j({"burn": list(burn_ids), "lock": list(lock_ids),
                                           "name": name}), **kw)

    def validator_exit_tx(self, blockchain, **kw):
        return self.create_action(blockchain, "validator_exit", **kw)

    def validator_name_tx(self, blockchain, name: str, **kw):
        return self.create_action(blockchain, "validator_set_name", memo=name, **kw)

    def validator_commission_tx(self, blockchain, rate: float, **kw):
        return self.create_action(blockchain, "validator_commission",
                                  memo=self._j({"bps": int(round(rate * 10000))}), **kw)

    def validator_slash_tx(self, blockchain, att_a, att_b, **kw):
        """ report a validator that attested two different blocks at one height. `att_a` / `att_b` are the two signed
        attestation transactions (or their dicts); the reporter receives the slashed validator's unclaimed rewards."""
        a = att_a.to_dict() if hasattr(att_a, "to_dict") else dict(att_a)
        b = att_b.to_dict() if hasattr(att_b, "to_dict") else dict(att_b)
        if a["sender"] != b["sender"] or a["nonce"] != b["nonce"] or a["public_key"] != b["public_key"]:
            raise ValueError("the two attestations must be by the same validator at the same height")
        return self.create_action(blockchain, "validator_slash", memo=self._j(
            {"validator": a["sender"], "height": int(a["nonce"]), "pk": a["public_key"],
             "a": {"hash": a["memo"], "sig": a["signature"]}, "b": {"hash": b["memo"], "sig": b["signature"]}}), **kw)

    def ilock_slash_tx(self, blockchain, ilock_a: dict, ilock_b: dict, **kw):
        """InstantLock (rules v12): report a validator that locked two different transactions for one (sender, nonce).
        `ilock_a` / `ilock_b` are the two ilock messages."""
        a, b = ilock_a, ilock_b
        if a["validator"] != b["validator"] or a["from"] != b["from"] or a["nonce"] != b["nonce"] or a["pk"] != b["pk"]:
            raise ValueError("the two ilocks must be by the same validator for the same sender and nonce")
        return self.create_action(blockchain, "validator_slash", memo=self._j(
            {"kind": "ilock", "validator": a["validator"], "pk": a["pk"], "from": a["from"], "nonce": int(a["nonce"]),
             "a": {"height": int(a["height"]), "tx": a["tx"], "sig": a["sig"]},
             "b": {"height": int(b["height"]), "tx": b["tx"], "sig": b["sig"]}}), **kw)

    def ilock_attest_slash_tx(self, blockchain, ilock: dict, attestation, lock=None, **kw):
        """InstantLock: report a validator that locked a payment and then attested a block of this chain that contradicts
        it (or a descendant of one). From rules v13 (C.ILOCK_PROOF_HEIGHT) `lock` is required: the other validators'
        ilocks for the same transaction (dicts with validator, pk, height, sig), which with the accused held > 2/3 of the
        lock weight at the ilock's height -- the lock formed."""
        at = attestation.to_dict() if hasattr(attestation, "to_dict") else dict(attestation)
        if at["sender"] != ilock["validator"]:
            raise ValueError("the ilock and the attestation must be by the same validator")
        d = {"kind": "ilock_attest", "validator": ilock["validator"], "pk": ilock["pk"],
             "ilock": {"height": int(ilock["height"]), "from": ilock["from"], "nonce": int(ilock["nonce"]),
                       "tx": ilock["tx"], "sig": ilock["sig"]},
             "attest": {"height": int(at["nonce"]), "hash": at["memo"], "sig": at["signature"]}}
        if lock is not None:
            d["lock"] = [{"validator": m["validator"], "pk": m["pk"], "height": int(m["height"]), "sig": m["sig"]}
                         for m in lock if m["validator"] != ilock["validator"]]
        return self.create_action(blockchain, "validator_slash", memo=self._j(d), **kw)

    def stake_tx(self, blockchain, validator: str, amount_art, **kw):
        return self.create_action(blockchain, "stake", memo=self._j(
            {"validator": validator, "amount": art_to_artoshi(amount_art)}), **kw)

    def unstake_tx(self, blockchain, validator: str, amount_art, **kw):
        return self.create_action(blockchain, "unstake", memo=self._j(
            {"validator": validator, "amount": art_to_artoshi(amount_art)}), **kw)

    def claim_tx(self, blockchain, **kw):
        return self.create_action(blockchain, "claim", **kw)

    def propose_tx(self, blockchain, title: str, text: str = "", kind: str = "text",
                   feature: str = "", action: str = "", **kw):
        """v5 governance (docs/28-governance.md): kind "text" (title, text) or "feature" (feature shield|spool,
        action activate|pause|resume). Burns C.GOV_DEPOSIT."""
        from ..core import constants as _C
        body = ({"kind": "feature", "feature": feature, "action": action, "title": title} if kind == "feature"
                else {"kind": "text", "title": title, "text": text})
        return self.create_action(blockchain, "gov_propose", "0" * 64, _C.GOV_DEPOSIT, self._j(body), **kw)

    def vote_tx(self, blockchain, prop_id: str, choice: str, **kw):
        return self.create_action(blockchain, "gov_vote", memo=self._j(
            {"prop": prop_id, "choice": choice}), **kw)

    # -- Native assets (tokens, NFT collections, marketplace, auctions, order book, pools; docs/21-assets.md) ---------
    # Every helper returns a signed Transaction. `amount` is INT ARTOSHI and must equal what the action requires
    # (a creation fee, a price, a bid, the ART side of a deposit, ...); the helpers fill it in where it is known.
    def asset_tx(self, blockchain, tx_type: str, payload: dict, amount: int = 0, **kw) -> Transaction:
        return self.create_action(blockchain, tx_type, "0" * 64, int(amount), self._j(payload), **kw)

    # -- native shield pool (docs/22-shield-pool.md) ---------------------------------
    def shield_deposit_tx(self, blockchain, note: dict, **kw) -> Transaction:
        """Deposit one note (see core.shield.new_note) into the shield pool: locks note['denom'] artoshi."""
        return self.asset_tx(blockchain, "shield_deposit", {"denom": note["denom"], "pk": note["pk"]},
                             amount=note["denom"], **kw)

    def shield_withdraw_tx(self, blockchain, payload: dict, **kw) -> Transaction:
        """Submit a shield_withdraw payload (core.shield.build_withdraw). THIS wallet is the relayer: it pays the
        network fee and receives payload['rfee']; the payload must have been built with relayer=self.address."""
        return self.asset_tx(blockchain, "shield_withdraw", payload, amount=0, **kw)

    # -- shielded staking pools (docs/24-shielded-staking.md) ---------------------------
    def spool_deposit_tx(self, blockchain, validator: str, note: dict, budget_pct: int = 100, **kw) -> Transaction:
        """Stake `note['denom']` shares in `validator`'s pool: the amount is denom x the CURRENT share price."""
        from ..core import spool
        amount = note["denom"] * spool.price(blockchain.assets, validator)
        if spool.v16(blockchain.height + 1):         # a budget: the price is fixed at the next settlement, the rest comes back
            amount = note["denom"] * spool.entry_price(blockchain.assets, validator) * (100 + budget_pct) // 100
        return self.asset_tx(blockchain, "spool_deposit", {"validator": validator, "denom": note["denom"], "pk": note["pk"]},
                             amount=amount, **kw)

    def spool_withdraw_tx(self, blockchain, payload: dict, **kw) -> Transaction:
        """Submit a spool_withdraw payload (core.spool.build_withdraw); THIS wallet is the relayer (pays the fee, gets payload['rfee'])."""
        return self.asset_tx(blockchain, "spool_withdraw", payload, amount=0, **kw)

    def spool_transfer_tx(self, blockchain, payload: dict, **kw) -> Transaction:
        """Submit a spool_transfer payload (core.spool.build_transfer): hands a staked note to someone else inside the pool."""
        return self.asset_tx(blockchain, "spool_transfer", payload, amount=0, **kw)

    def token_create_tx(self, blockchain, name: str, symbol: str, decimals: int, supply: int,
                        mintable: bool = False, max_supply=None, uri: str = "", **kw):
        from ..core import constants as C
        p = {"name": name, "symbol": symbol, "decimals": decimals, "supply": supply, "mintable": mintable}
        if max_supply is not None:
            p["max_supply"] = max_supply
        if uri:
            p["uri"] = uri
        return self.asset_tx(blockchain, "token_create", p, C.TOKEN_CREATE_FEE, **kw)

    def token_transfer_tx(self, blockchain, asset: str, to: str, amount: int, **kw):
        return self.asset_tx(blockchain, "token_transfer", {"asset": asset, "to": to, "amount": amount}, **kw)

    def token_mint_tx(self, blockchain, asset: str, to: str, amount: int, **kw):
        return self.asset_tx(blockchain, "token_mint", {"asset": asset, "to": to, "amount": amount}, **kw)

    def token_burn_tx(self, blockchain, asset: str, amount: int, **kw):
        return self.asset_tx(blockchain, "token_burn", {"asset": asset, "amount": amount}, **kw)

    def collection_create_tx(self, blockchain, name: str, symbol: str, max_supply=None, royalty_bps: int = 0,
                             mintable: bool = True, base_uri: str = "", **kw):
        from ..core import constants as C
        p = {"name": name, "symbol": symbol}
        if max_supply is not None:
            p["max_supply"] = max_supply
        if royalty_bps:
            p["royalty_bps"] = royalty_bps
        if not mintable:
            p["mintable"] = False
        if base_uri:
            p["base_uri"] = base_uri
        return self.asset_tx(blockchain, "collection_create", p, C.COLLECTION_CREATE_FEE, **kw)

    def item_mint_tx(self, blockchain, collection: str, to: str, uri: str, sha256: str = "", **kw):
        from ..core import constants as C
        p = {"collection": collection, "to": to, "uri": uri}
        if sha256:
            p["sha256"] = sha256
        return self.asset_tx(blockchain, "item_mint", p, C.ITEM_MINT_FEE, **kw)

    def item_transfer_tx(self, blockchain, collection: str, token: int, to: str, **kw):
        return self.asset_tx(blockchain, "item_transfer", {"collection": collection, "token": token, "to": to}, **kw)

    def item_burn_tx(self, blockchain, collection: str, token: int, **kw):
        return self.asset_tx(blockchain, "item_burn", {"collection": collection, "token": token}, **kw)

    def listing_create_tx(self, blockchain, price: int, collection: str = "", token: int = 0, asset: str = "",
                          qty: int = 0, expires: int = 0, **kw):
        p = ({"kind": "item", "collection": collection, "token": token, "price": price} if collection
             else {"kind": "token", "asset": asset, "qty": qty, "price": price})
        if expires:
            p["expires"] = expires
        return self.asset_tx(blockchain, "listing_create", p, **kw)

    def listing_cancel_tx(self, blockchain, listing: str, **kw):
        return self.asset_tx(blockchain, "listing_cancel", {"listing": listing}, **kw)

    def listing_buy_tx(self, blockchain, listing: str, price: int, **kw):
        return self.asset_tx(blockchain, "listing_buy", {"listing": listing}, price, **kw)

    def auction_create_tx(self, blockchain, collection: str, token: int, reserve: int, duration: int,
                          min_increment_bps: int = 500, **kw):
        return self.asset_tx(blockchain, "auction_create", {
            "collection": collection, "token": token, "reserve": reserve, "duration": duration,
            "min_increment_bps": min_increment_bps}, **kw)

    def auction_bid_tx(self, blockchain, auction: str, amount: int, **kw):
        return self.asset_tx(blockchain, "auction_bid", {"auction": auction, "amount": amount}, amount, **kw)

    def auction_settle_tx(self, blockchain, auction: str, **kw):
        return self.asset_tx(blockchain, "auction_settle", {"auction": auction}, **kw)

    def auction_cancel_tx(self, blockchain, auction: str, **kw):
        return self.asset_tx(blockchain, "auction_cancel", {"auction": auction}, **kw)

    def order_place_tx(self, blockchain, asset: str, side: str, price: int, qty: int, tif: str = "gtc",
                       expires: int = 0, decimals=None, **kw):
        """A limit order. A buy order carries its ART lock: ceil(qty * price / 10^decimals) + MAX_FILLS_PER_ORDER."""
        from ..core import constants as C
        p = {"asset": asset, "side": side, "price": price, "qty": qty}
        if tif != "gtc":
            p["tif"] = tif
        if expires:
            p["expires"] = expires
        lock = 0
        if side == "buy":
            if decimals is None:
                decimals = blockchain.assets.get("tokens", asset)["decimals"]
            lock = -(-(qty * price) // 10 ** decimals) + C.MAX_FILLS_PER_ORDER
        return self.asset_tx(blockchain, "order_place", p, lock, **kw)

    def order_cancel_tx(self, blockchain, order: str, **kw):
        return self.asset_tx(blockchain, "order_cancel", {"order": order}, **kw)

    def pool_create_tx(self, blockchain, asset: str, token_amount: int, art: int, **kw):
        return self.asset_tx(blockchain, "pool_create", {"asset": asset, "token_amount": token_amount, "art": art},
                             art, **kw)

    def pool_add_tx(self, blockchain, asset: str, token_amount: int, art: int, min_lp: int = 0, **kw):
        return self.asset_tx(blockchain, "pool_add", {"asset": asset, "token_amount": token_amount, "art": art,
                                                      "min_lp": min_lp}, art, **kw)

    def pool_remove_tx(self, blockchain, asset: str, lp: int, min_token: int = 0, min_art: int = 0, **kw):
        return self.asset_tx(blockchain, "pool_remove", {"asset": asset, "lp": lp, "min_token": min_token,
                                                         "min_art": min_art}, **kw)

    def pool_swap_tx(self, blockchain, asset: str, direction: str, amount_in: int, min_out: int = 0, **kw):
        return self.asset_tx(blockchain, "pool_swap", {"asset": asset, "dir": direction, "amount_in": amount_in,
                                                       "min_out": min_out},
                             amount_in if direction == "buy" else 0, **kw)

    def create_attestation(self, chain_id: str, height: int, block_hash: str) -> Transaction:
        """Signed statement "I saw block `block_hash` at `height`" -- what a
        validator node submits (POST /attest) to earn its share of that block's
        validator pool. Moves no money; timestamp is fixed at 0 so signing the
        same block twice yields the identical transaction."""
        tx = Transaction(
            sender     = self.address,
            recipient  = "0" * 64,
            amount     = 0,
            fee        = 0,
            nonce      = int(height),
            timestamp  = 0,
            tx_type    = "attestation",
            memo       = block_hash,
            public_key = self.public_key_hex,
            chain_id   = chain_id,
        )
        tx.signature = self.sign(tx.tx_hash())
        return tx

    def save(self, path: str, passphrase: str = ""):
        """
        Save the wallet to a file.
        If a passphrase is given, encrypts the private key + seed phrase
        with AES-256-GCM.
        """
        if passphrase:
            enc_pk, enc_seed = self._encrypt_secrets(passphrase)
            data = {
                "version":         2,
                "kdf":             dict(self.KDF_DEFAULT),     # the parameters used, so they can be raised later
                "label":           self.label,
                "address":         self.address,
                "public_key_hex":  self.public_key_hex,
                "encrypted":       True,
                "enc_private_key": enc_pk,
                "enc_seed_phrase": enc_seed,
                "created_at":      time.time(),
            }
            if getattr(self, "account", 0):
                data["account"] = self.account
        else:
            # Unencrypted -- test/demo only
            data = {
                "label":           self.label,
                "address":         self.address,
                "private_key_hex": self.private_key_hex,
                "public_key_hex":  self.public_key_hex,
                "seed_phrase":     self.seed_phrase,
                "encrypted":       False,
                "created_at":      time.time(),
            }
            if getattr(self, "account", 0):
                data["account"] = self.account
        if self.seed_phrase and self.scheme != _hd.SCHEME_V2:
            data["derivation"] = self.scheme          # how the phrase gives the keys; files without it are "v2"
        # Atomic write: write to a tmp file, then os.replace()
        # Protects against losing the private key to a half-written file
        import tempfile as _tf
        dir_path = os.path.dirname(os.path.abspath(path)) or '.'
        fd, tmp_path = _tf.mkstemp(dir=dir_path, suffix='.tmp')
        try:
            with os.fdopen(fd, 'w') as f:
                json.dump(data, f, indent=2)
            os.replace(tmp_path, path)   # atomic on POSIX + Windows
        except Exception:
            try: os.unlink(tmp_path)
            except OSError: pass
            raise

    # scrypt parameters of NEW wallet files (64 MiB, ~0.2 s). Every file records the parameters it was written with, so they can
    # be raised in a later release without breaking old files; files written before this field existed used n=2**14.
    KDF_DEFAULT = {"name": "scrypt", "n": 2 ** 16, "r": 8, "p": 1}
    KDF_LEGACY  = {"name": "scrypt", "n": 2 ** 14, "r": 8, "p": 1}

    @staticmethod
    def _check_kdf(kdf) -> dict:
        """Parameters read from a (possibly hostile) wallet file: bounded, so a file cannot demand gigabytes of memory."""
        if (not isinstance(kdf, dict) or kdf.get("name") != "scrypt"
                or not all(isinstance(kdf.get(k), int) and not isinstance(kdf.get(k), bool) for k in ("n", "r", "p"))):
            raise ValueError("Unsupported wallet key-derivation parameters")
        n, r, p = kdf["n"], kdf["r"], kdf["p"]
        # memory = 128 * n * r bytes: at most 128 MiB (n = 2**17, r = 8), one lane: a file can never cost more than that
        if n < 2 ** 14 or n & (n - 1) or not 1 <= r <= 8 or p != 1 or 128 * n * r > 128 * 1024 * 1024:
            raise ValueError("Unsupported wallet key-derivation parameters")
        return {"name": "scrypt", "n": n, "r": r, "p": p}

    def _encrypt_secrets(self, passphrase: str) -> tuple:
        """AES-256-GCM encryption. Returns (enc_private_key, enc_seed_phrase)."""
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        from cryptography.hazmat.primitives.kdf.scrypt import Scrypt
        from cryptography.hazmat.backends import default_backend

        salt = os.urandom(32)
        # scrypt KDF: passphrase → 256-bit key
        kp = self.KDF_DEFAULT
        kdf = Scrypt(salt=salt, length=32, n=kp["n"], r=kp["r"], p=kp["p"],
                     backend=default_backend())
        key = kdf.derive(passphrase.encode())
        aesgcm = AESGCM(key)

        def enc(plaintext: str) -> str:
            nonce = os.urandom(12)
            ct    = aesgcm.encrypt(nonce, plaintext.encode(), None)
            # salt + nonce + ciphertext → base64
            return base64.b64encode(salt + nonce + ct).decode()

        return enc(self.private_key_hex), enc(self.seed_phrase)

    @staticmethod
    def _decrypt_secret(encoded: str, passphrase: str, kdf=None) -> str:
        """AES-256-GCM decryption. `kdf` = the parameters stored in the wallet file (None: a file from before they were recorded)."""
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        from cryptography.hazmat.primitives.kdf.scrypt import Scrypt
        from cryptography.hazmat.backends import default_backend

        raw   = base64.b64decode(encoded)
        salt  = raw[:32]
        nonce = raw[32:44]
        ct    = raw[44:]

        kp = Wallet._check_kdf(kdf if kdf is not None else Wallet.KDF_LEGACY)
        kdf = Scrypt(salt=salt, length=32, n=kp["n"], r=kp["r"], p=kp["p"],
                     backend=default_backend())
        key = kdf.derive(passphrase.encode())
        try:
            pt = AESGCM(key).decrypt(nonce, ct, None)
            return pt.decode()
        except Exception:
            raise ValueError("Wrong passphrase -- could not decrypt")

    @classmethod
    def load(cls, path: str, passphrase: str = "") -> "Wallet":
        """
        Load a wallet from a file.
        A passphrase is required for an encrypted file.
        """
        with open(path) as f:
            data = json.load(f)

        w = cls.__new__(cls)
        w.label          = data.get("label", "")
        w.address        = data["address"]
        # a file written by an older stand-alone miner names its keys public_key / private_key
        w.public_key_hex = data.get("public_key_hex") or data["public_key"]
        w.account        = int(data.get("account", 0))
        w.scheme         = data.get("derivation", _hd.SCHEME_V2)
        if w.scheme not in _hd.SCHEMES:
            raise ValueError("this wallet file uses a key derivation this version does not know: update ArtCoin")

        if data.get("encrypted"):
            if not passphrase:
                raise ValueError("Encrypted wallet -- passphrase is required")
            w.private_key_hex = cls._decrypt_secret(data["enc_private_key"], passphrase, data.get("kdf"))
            w.seed_phrase     = cls._decrypt_secret(data["enc_seed_phrase"], passphrase, data.get("kdf"))
        else:
            w.private_key_hex = data.get("private_key_hex") or data.get("private_key", "")
            w.seed_phrase     = data.get("seed_phrase", "")

        w._load_keys(bytes.fromhex(w.private_key_hex))
        stored = data.get("public_key_hex", "")
        if w.seed_phrase:
            from mnemonic import Mnemonic
            entropy = bytes(Mnemonic("english").to_entropy(w.seed_phrase))
            secret = _hd.phrase_keys(w.seed_phrase, w.account)[1] if w.scheme == _hd.SCHEME_BIP44 else entropy
            w._set_rescue(_rescue.commitment(secret, w.account))
            if "derivation" not in data and derive_address(w.public_key_hex) != w.address:
                # the field was lost (a hand-made or converted file): the address tells which derivation it is
                w._set_rescue(_rescue.commitment(_hd.phrase_keys(w.seed_phrase, w.account)[1], w.account))
                w.scheme = _hd.SCHEME_BIP44
        elif len(stored) == 2 * 96:
            w._set_rescue(bytes.fromhex(stored[128:]))
        else:
            w._set_rescue(_rescue.NO_RESCUE)
        if derive_address(w.public_key_hex) != w.address:
            raise ValueError("this wallet file does not match its address: it was made with an earlier ArtCoin address "
                             "format (before v1.01) -- create a new wallet, or restore the seed phrase with this version")
        return w

    def __repr__(self):
        return f"Wallet({self.label!r}, {self.address[:20]}...)"
