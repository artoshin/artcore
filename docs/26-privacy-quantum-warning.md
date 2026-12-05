# 26 — Privacy features and quantum computers: the warning (whitepaper text)

This file holds the wording to use everywhere: the whitepaper, the website, the wallet, the explorer, announcements. Use the
**Notice** verbatim and the **Short form** wherever space is tight.

---

### Notice (whitepaper, website)

> **Privacy features and quantum computers.**
> ArtCoin's shield pool, private staking pools and stealth addresses are protected by elliptic-curve cryptography (secp256k1).
> That cryptography can be broken by a sufficiently large quantum computer. No such computer exists today, and nobody can say
> when, or whether, one will. We state the risk plainly because of what it would mean.
>
> **Why these features are more exposed than ordinary addresses.** An ordinary ArtCoin address is a *hash* of a public key; the key
> itself stays off the blockchain until the address first sends a transaction. A shield note, a private-staking note and a stealth
> meta-address instead publish their public keys on the blockchain *at the moment they are created*. Blockchain data is permanent
> and public, so an attacker can record it today and break it later.
>
> **What a quantum attacker could then do:**
> 1. *Take funds.* Spend every shield and private-staking note that is still in a pool at that time, and spend stealth payments
>    made to a published meta-address.
> 2. *Remove the privacy.* Work out, for each past withdrawal, which note was spent. Anonymity that exists today would not survive.
>
> **What you should do.**
> * Treat shield, private staking and stealth as **classical-strength privacy**: good against today's observers, not a vault.
> * Keep in them only what you could afford to lose, and **withdraw as soon as you no longer need the privacy**.
> * Keep savings in an ordinary address that has never sent a transaction, and use a new address after you spend (the wallet's
>   `rotate` command does this).
> * Use 24-word seed phrases for long-term holdings.
>
> **What the project will do.** The protocol already names the signature scheme in every address (`ART1` = secp256k1; `ART2` is
> reserved for a post-quantum scheme). A migration plan, an activation height and the algorithm choice are published in the
> protocol documentation (doc 25). A quantum-resistant version of the shield pool is a separate design that does not exist yet;
> until it does, the limits above apply. **To limit the damage, the protocol caps the value held by the shield pool and by the private staking pools at 5 % each of the supply that exists at the end of the current halving cycle (10 % together, never more than 2.1 million ART). When a cap is reached, deposits pause; withdrawals never do. On mainnet both features switch on only after a governance vote, never before block 210,000.**

### Short form (wallet, explorer, CLI)

> ⚠️ Quantum-computer warning: shielded notes and private stakes use classical cryptography. Their keys are public on the chain from
> the moment you deposit. A future quantum computer could spend what is still in the pool and trace past withdrawals. Keep only what
> you can afford to lose and withdraw when you no longer need the privacy.

### One-line form (API field, tooltip)

> Classical privacy only: a future quantum computer could spend remaining notes and trace past withdrawals.

### FAQ
* **Is my money at risk today?** No quantum computer able to do this exists today.
* **Why say it now?** The data is permanent: it can be recorded now and broken later. People should decide with that in mind.
* **Is the shield pool unsafe?** It is as strong as secp256k1 is. The warning is about a possible future, and about how long funds stay in the pool.
* **Does it affect ordinary transfers?** Less: the public key is revealed only when an address first sends. Rotate after spending.
* **Will there be a fix?** The migration path (doc 25) is designed; a quantum-resistant shield is future work and is not promised for a date.
