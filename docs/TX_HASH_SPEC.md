# Transactions: format, hash, signature, fee and submission

Everything that changes the chain's state is a transaction: an ART transfer, a validator action, a token or NFT action, a
market order. This page specifies the bytes so that any program, in any language, can build, sign and submit them. The
Python reference is `artcoin/core/models.py` (`Transaction`) and `artcoin/validator/standalone.py` (`build_action`), and the
test vectors are in [`tx_hash_vectors.json`](tx_hash_vectors.json).

## 1. Fields

A transaction is a JSON object with exactly these fields:

| Field | Type | Meaning |
|---|---|---|
| `sender` | string | the sender's address (`ART1` + 72 hex characters, see [29-address-v1.md](29-address-v1.md)) |
| `recipient` | string | the recipient's address; for an action (anything that is not a transfer) the zero address `"0" * 64` unless the action says otherwise |
| `amount` | integer | artoshi (1 ART = 100,000,000 artoshi). For a transfer, the amount sent; for an action, the exact amount the action requires (often 0) |
| `fee` | integer | artoshi paid to the miner of the block (section 5) |
| `nonce` | integer | the sender's account nonce: 1 for its first transaction, then +1 each time (section 4) |
| `timestamp` | integer | Unix time in seconds when the transaction was made |
| `tx_type` | string | `transfer`, or the name of an action (`token_create`, `listing_buy`, ...) |
| `memo` | string | free text for a transfer (optional); for an action, its parameters as a JSON object in a string |
| `chain_id` | string | the network's chain id (read it from `GET /address/<addr>` as `chain_id`); a transaction for another network is refused |
| `public_key` | string | hex of the sender's 96-byte spend key (192 hex characters): the 64-byte ECDSA key `X‖Y` followed by the 32-byte rescue commitment |
| `signature` | string | hex of the ECDSA signature (section 3) |

All amounts are integers. There are no floating-point numbers anywhere in a transaction.

## 2. Transaction hash (tx id)

```
payload = JSON.stringify(["artcoin-tx-v2", sender, recipient, amount, fee, nonce, timestamp, tx_type, memo, chain_id])
txid    = hex(SHA-256(UTF-8(payload)))
```

* The array has exactly ten elements in this order. Numbers are written as plain integers; strings are JSON strings.
* No spaces: the separators are `,` and nothing else (Python: `json.dumps(fields, separators=(",", ":"), ensure_ascii=False)`).
* Non-ASCII characters are written as UTF-8, not as `\u` escapes (`ensure_ascii=False`; JavaScript's `JSON.stringify` does
  the same).
* `public_key` and `signature` are not part of the hash.

Several asset actions take their new record id from the hash: a token, collection, listing, auction or order created by a
transaction has the id `txid[:16]` (the first 16 hex characters). A program therefore knows the id before the block confirms it.

## 3. Signature

```
message   = UTF-8 bytes of the 64-character lowercase txid string
digest    = SHA-256(message)
signature = ECDSA-secp256k1(private_key, digest), low-S
```

Note that the signed message is the txid written as text, so the digest is SHA-256 of that text (the txid itself is already a
SHA-256: the transaction is hashed twice in total).

Two encodings are accepted:

* **raw**: `r ‖ s`, exactly 64 bytes (128 hex characters), with `s ≤ n/2` (low-S). Recommended; this is what the web wallet
  and the browser extension send.
* **DER**: starts with `0x30`, as produced by libsecp256k1 (`coincurve`), low-S as well.

The node tells them apart by the first byte only: `0x30` means DER. So a raw signature whose `r` happens to begin with the
byte `0x30` (about 1 in 256) is read as DER and refused; a signer that makes raw signatures must sign again (a new
timestamp) when that happens, as the SDK's `signTransaction` does. `verifyTransaction` in the SDK applies the same rule.

A high-S signature is refused in both encodings. The node checks that `public_key` hashes to `sender` (address rule in
[29-address-v1.md](29-address-v1.md)) and verifies the signature with the first 64 bytes of `public_key`.

Wallet files made by `cli.py wallet` hold `address`, `private_key_hex` and `public_key_hex` (the 192-hex spend key); a program
that signs for such a wallet needs nothing else.

## 4. Nonce and ordering

* Every address has an account nonce: the nonce of its last confirmed transaction (0 before the first one).
* A new transaction must use `nonce = confirmed nonce + 1 + (its transactions still waiting in the mempool)`.
  `GET /address/<addr>` returns both `nonce` (confirmed) and `next_nonce` (the value to use now).
* One address may have at most 25 unconfirmed transactions at a time (`MAX_PENDING_PER_SENDER`), transfers and actions alike.
  A node dry-runs a new action on the state the address's earlier waiting transactions will leave, and refuses it if it would
  fail there.
* After every block a node replays each address's waiting transactions on the new state; the first one that no longer
  applies (for example a `listing_buy` for an item that another buyer got in that block) is dropped together with the ones
  queued behind it. It never reaches a block, so it costs nothing; the wallet can send new ones.
* Transactions of one sender are applied in nonce order. When you queue several, send them to the same node, in order.

## 5. Fee

```
size = 200 + bytes(memo) + bytes(signature) + bytes(public_key)
min_fee = max(size × FEE_PER_BYTE, MIN_TX_FEE)            FEE_PER_BYTE = 10 artoshi, MIN_TX_FEE = 1,000 artoshi
```

With a raw signature (64 bytes) and a spend key (96 bytes) a transfer without memo is 360 bytes, so its minimum fee is
3,600 artoshi (0.000036 ART). A higher fee gets a transaction into a block sooner when blocks are full: `GET /fee` returns
the current rates per byte (`low_priority`, `medium_priority`, `high_priority`). Since the fee is part of the hashed data and
the signature length is part of the size, compute the fee with the encoding you will use (DER signatures are up to 72 bytes).

Transfer fees and action fees go to the miner of the block. Trading fees of the native market are different (they go to the
validators, see [21-assets.md](21-assets.md)).

## 6. Other rules a transaction must meet

* `timestamp` at most 10 minutes in the future and at most 2 hours in the past when it reaches a node.
* A transfer's `amount` is at least 10,000 artoshi (0.0001 ART, dust limit) and the sender's spendable balance covers
  `amount + fee`. Newly mined ART is spendable after `COINBASE_MATURITY` blocks (100 on mainnet, 5 on testnet).
* An action's `amount` must be exactly what that action requires, and its `memo` must be a JSON object with exactly the
  keys the action defines (no extra keys), at most 4,096 characters (32,768 for the batch actions) and at most 16 levels deep.
* The mempool holds at most 5,000 transactions (500 on testnet).

## 7. Submitting

```
POST /tx/receive            body: the transaction JSON (all eleven fields)
→ 200 {"ok": true,  "msg": "..."}      accepted into the mempool and relayed to the node's peers
→ 200 {"ok": false, "msg": "<reason>"}  refused (the node dry-runs actions, so "Not your item" etc. come back at once)
→ 429                                    rate limit: 100 submissions per minute per client IP
```

"Accepted" means "in the mempool". The transaction takes effect when a block includes it (one block on testnet is about
30 seconds, on mainnet 10 minutes). Follow it with `GET /tx/<txid>`: a pending transaction has `"status": "pending"`, a
confirmed one has `block_idx` and `confirmations`.

## 8. Example (Python, no ArtCoin package needed)

```python
import hashlib, json, time, requests
from coincurve import PrivateKey            # pip install coincurve requests

NODE = "http://localhost:5001"
w = json.load(open("my_wallet.json"))       # address, private_key_hex, public_key_hex

info = requests.get(f"{NODE}/address/{w['address']}").json()
tx = {"sender": w["address"], "recipient": "ART1...recipient...", "amount": 1_000_000,   # 0.01 ART
      "fee": 3_600, "nonce": info["next_nonce"], "timestamp": int(time.time()),
      "tx_type": "transfer", "memo": "", "chain_id": info["chain_id"], "public_key": w["public_key_hex"]}

fields = ["artcoin-tx-v2", tx["sender"], tx["recipient"], tx["amount"], tx["fee"], tx["nonce"],
          tx["timestamp"], tx["tx_type"], tx["memo"], tx["chain_id"]]
txid = hashlib.sha256(json.dumps(fields, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()

sig = PrivateKey(bytes.fromhex(w["private_key_hex"])).sign_recoverable(
    hashlib.sha256(txid.encode()).digest(), hasher=None)[:64]          # raw r||s, low-S
tx["signature"] = sig.hex()

print(txid, requests.post(f"{NODE}/tx/receive", json=tx).json())
```

## 9. Example (JavaScript / Node.js)

```js
// npm install @noble/secp256k1@2 @noble/hashes@1
import * as secp from "@noble/secp256k1";
import { sha256 } from "@noble/hashes/sha256";
import { hmac } from "@noble/hashes/hmac";
import { bytesToHex, hexToBytes, utf8ToBytes } from "@noble/hashes/utils";
import { readFileSync } from "node:fs";
secp.etc.hmacSha256Sync = (k, ...m) => hmac(sha256, k, secp.etc.concatBytes(...m));

const NODE = "http://localhost:5001";
const w = JSON.parse(readFileSync("my_wallet.json", "utf8"));
const info = await (await fetch(`${NODE}/address/${w.address}`)).json();

const tx = { sender: w.address, recipient: "ART1...recipient...", amount: 1_000_000, fee: 3_600,
             nonce: info.next_nonce, timestamp: Math.floor(Date.now() / 1000), tx_type: "transfer",
             memo: "", chain_id: info.chain_id, public_key: w.public_key_hex };
const payload = JSON.stringify(["artcoin-tx-v2", tx.sender, tx.recipient, tx.amount, tx.fee, tx.nonce,
                                tx.timestamp, tx.tx_type, tx.memo, tx.chain_id]);
const txid = bytesToHex(sha256(utf8ToBytes(payload)));
tx.signature = secp.sign(sha256(utf8ToBytes(txid)), hexToBytes(w.private_key_hex), { lowS: true }).toCompactHex();

const r = await fetch(`${NODE}/tx/receive`, { method: "POST", headers: { "Content-Type": "application/json" },
                                             body: JSON.stringify(tx) });
console.log(txid, await r.json());
```

Amounts above 2^53 (90 million ART is about 2^53 artoshi, token amounts can be far larger) do not fit in a JavaScript number:
build the payload string yourself with the integers written as decimal text, or use a JSON library that writes `BigInt`.

## 10. Actions

An action is a transaction whose `tx_type` names the action and whose `memo` carries its parameters as JSON, for example:

```json
{"sender": "ART1...", "recipient": "0000000000000000000000000000000000000000000000000000000000000000",
 "amount": 0, "fee": 4500, "nonce": 7, "timestamp": 1765000000, "tx_type": "token_create",
 "memo": "{\"decimals\":8,\"mintable\":false,\"name\":\"My Token\",\"supply\":100000000000000,\"symbol\":\"MTK\"}",
 "chain_id": "...", "public_key": "...", "signature": "..."}
```

Key order inside the memo does not matter to the node, but it is part of the hashed bytes, so build the memo string once
and sign exactly that string (the reference tools write compact JSON with sorted keys). Every native-asset action and its
memo are specified in [21-assets.md](21-assets.md); the developer guides in [developers/](developers/README.md) show them
in use.
