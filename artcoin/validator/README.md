# ArtCoin validator tool

The validator tool (in the node package: `python -m artcoin.validator.standalone`) registers and runs a validator, stakes and unstakes,
claims rewards and takes part in governance, over the REST API of a node.

## Requirements
- A node you trust, ideally your own (`artcoin-node`), reachable at e.g. `http://localhost:5001`.
- From the validator phase on: 20 ArtNFTs (10 burned, 10 locked), the stake of the current era (mainnet era 0:
  1,024 ART; testnet: 10 ART) and a 10 ART registration burn.

## Install
Unzip `artcoin-node-<ver>.zip`, then in its folder:
```sh
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
```

## Validate
```sh
python -m artcoin.validator.standalone register --wallet wallet.json --node http://localhost:5001 --name mynode
python -m artcoin.validator.standalone attest   --wallet wallet.json --node http://localhost:5001          # keep running
python -m artcoin.validator.standalone status   --wallet wallet.json --node http://localhost:5001
python -m artcoin.validator.standalone validators --node http://localhost:5001
```
A validator is active 100 blocks after registering and must be online for at least 80% of each 144-block epoch.
The attester writes `wallet.json.attest_guard.json` next to the wallet: it prevents signing two blocks at the same
height (which is slashed). **Never delete it.**

## Stake and rewards
```sh
python -m artcoin.validator.standalone stake   --wallet w.json --validator ART1... --amount 100 --node http://localhost:5001
python -m artcoin.validator.standalone unstake --wallet w.json --validator ART1... --amount 100 --node http://localhost:5001
python -m artcoin.validator.standalone rewards --wallet w.json --node http://localhost:5001
python -m artcoin.validator.standalone claim   --wallet w.json --node http://localhost:5001
python -m artcoin.validator.standalone set-commission --wallet w.json --commission 0.10 --node http://localhost:5001
```

## Governance
```sh
python -m artcoin.validator.standalone proposals --node http://localhost:5001
python -m artcoin.validator.standalone propose --wallet w.json --node http://localhost:5001 --kind feature --feature spool --action activate --title "Private staking"
python -m artcoin.validator.standalone vote --wallet w.json --node http://localhost:5001 --proposal <id> --choice yes
```
A proposal costs a 100 ART deposit. Miners then signal for a passed feature proposal (`--signal <id>` on a node,
`ARTCOIN_SIGNAL=<id>` for the miner).
