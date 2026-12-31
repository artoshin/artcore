//! Consensus parameters. Python mutates module constants for testnet/regtest;
//! Rust makes them an explicit value that is passed to every rule.

use artcoin_primitives::ARTOSHI;

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Params {
    pub block_reward: u64,
    pub halving_interval: u64,
    pub max_supply: u64,
    /// Bits of work of the first mined block. 0 = PoW disabled (regtest).
    pub initial_difficulty_bits: u32,
    pub min_difficulty_bits: u32,
    pub block_time: i64,
    pub asert_halflife: i64,
    pub stall_threshold: i64,
    pub stall_step: i64,
    pub max_future_drift: i64,
    pub min_tx_fee: u64,
    pub fee_per_byte: u64,
    pub validator_phase_start: u64,
    /// Smallest transfer amount (dust limit); 0-amount transfers are allowed.
    pub min_tx_amount: u64,
    pub attest_window: u64,
    pub validator_burn: u64,
    pub validator_stake_min: u64,
    pub validator_nft_burn: usize,
    pub validator_nft_lock: usize,
    pub delegator_min_stake: u64,
    pub stake_cap_bps: u64,
    pub stake_cap_min_validators: usize,
    pub epoch_blocks: u64,
    pub uptime_bps: u64,
    pub unbonding_blocks: i128,
    /// blocks a new validator waits before it counts as active (registry.MIN_ACTIVE_BLOCKS)
    pub min_active_blocks: i128,
    /// Validator share of the block reward in basis points (0.50 -> 5000).
    pub validator_share_bps: u64,
    /// governance transactions are valid (`C.GOVERNANCE_ENABLED`; v5: on)
    pub gov_enabled: bool,
    /// shield / staking-pool actions also need the governance switch (`C.FEATURE_GOVERNANCE`; regtest: off)
    pub feature_governance: bool,
    /// v5 governance parameters (`C.GOV_*`, docs/28-governance.md)
    pub gov_start_height: u64,
    pub gov_deposit: u64,
    pub gov_voting_period: i128,
    pub gov_signal_window: i128,
    pub gov_signal_bps: u64,
    pub gov_enact_delay: i128,
    pub gov_quorum_bps: u64,
    pub gov_min_validators: usize,
    pub gov_cooldown: i128,
    pub gov_max_open: usize,
    /// a fork older than this is never accepted (finality depth)
    pub max_reorg_depth: i128,
    pub max_side_blocks: usize,
    pub max_orphans: usize,
    /// first block index at which the native asset actions (tokens, collections, market, order book, pools) are
    /// valid (`C.ASSETS_ACTIVATION_HEIGHT`): block 105,000 on mainnet
    pub assets_activation_height: u64,
    /// first block of the ArtName actions and of name listings / auctions (`C.ARTNAMES_ACTIVATION_HEIGHT`, rules v10)
    pub artnames_activation_height: u64,
    /// first block in which ArtNFTs may be sent, listed or auctioned (`C.ARTNFT_TRANSFER_HEIGHT`, rules v10)
    pub artnft_transfer_height: u64,
    /// first block of the fair mint actions (`C.FAIR_MINT_ACTIVATION_HEIGHT`, rules v11)
    pub fair_mint_activation_height: u64,
    /// first block an `app_fee` is valid in (`C.APP_FEE_ACTIVATION_HEIGHT`)
    pub app_fee_activation_height: u64,
    /// rules v12 InstantLock: first block a `validator_slash` with ilock evidence is valid in
    pub ilock_activation_height: u64,
    /// rules v13: first block whose `ilock_attest` evidence must show the lock formed (`C.ILOCK_PROOF_HEIGHT`; a params file
    /// without the key = never, the v12 rule)
    pub ilock_proof_height: u64,
    /// rules v15: from this block every unstake is remembered until its epoch ends (`C.EPOCH_LOW_HEIGHT`; missing in a file = never)
    pub epoch_low_height: u64,
    /// rules v16: queued private staking deposits, rings without the notes of an emptied pool, names in dead listings
    /// (`C.RULES_V16_HEIGHT`; missing in a file = never)
    pub rules_v16_height: u64,
    /// rules v17: with four or more validators the lock weight is capped at 30 %, not 1/3 (`C.RULES_V17_HEIGHT`; missing = never)
    pub rules_v17_height: u64,
    /// rules v14: first block whose art is drawn from sha256(block hash) (`C.ART_SEED_HEIGHT`; a params file without the
    /// key = never, the block hash itself)
    pub art_seed_height: u64,
    /// most ilocks a v13 "lock" proof may list (`C.ILOCK_PROOF_MAX_SIGS`)
    pub ilock_proof_max_sigs: usize,
    /// Community Grants address ("" = none: its share of ArtName payments goes to the validator pool); `C.GRANTS_ADDRESS`
    pub grants_address: String,
    /// first block index at which the shield pool actions are valid (`C.SHIELD_ACTIVATION_HEIGHT`; v5: the EARLIEST height, 210,000 on mainnet; plus the governance switch)
    pub shield_activation_height: u64,
    /// cap on the unspent shield notes, in basis points of the supply at the end of the current halving cycle (`C.SHIELD_CAP_BPS`; 0 = no cap)
    pub shield_cap_bps: u64,
    /// cap on what the private staking pools hold (principal + streamed + streaming rewards), same unit (`C.SPOOL_CAP_BPS`; 0 = no cap)
    pub spool_cap_bps: u64,
    /// ChainLocks exist only while at least this many validators are active (`C.CHAINLOCK_MIN_VALIDATORS`)
    pub chainlock_min_validators: usize,
    /// a block is locked only once it is at least this many blocks below the tip (`C.CHAINLOCK_DEPTH`)
    pub chainlock_depth: u64,
    /// share of its own stake a slashed validator loses for ever, basis points (`C.SLASH_BPS`)
    pub slash_bps: u64,
    /// no block timestamp may be earlier than this (`C.LAUNCH_TIMESTAMP`, audit #1); 0 = off
    pub launch_timestamp: u64,
    /// block 1 must be stamped within `launch_timestamp ..= launch_timestamp + launch_window` (`C.LAUNCH_WINDOW`)
    pub launch_window: u64,
    /// blocks a minted output (coinbase / claim) stays locked (`C.COINBASE_MATURITY`; 1 = spendable in the next block)
    pub coinbase_maturity: i128,
    /// blocks an unshield payout (`shield_withdraw` / `spool_withdraw`) stays locked (`C.UNSHIELD_DELAY`; 1 = spendable in the next block)
    pub unshield_delay: i128,
    /// first block index at which the staking pool actions are valid (`C.SPOOL_ACTIVATION_HEIGHT`)
    pub spool_activation_height: u64,
    /// hash of the consensus parameters this node was given (`consensus_params.params_hash()`); empty for the built-in profiles.
    /// Goes into the P2P handshake: a peer with different parameters is on a different consensus and is refused.
    pub params_hash: String,
}

impl Params {
    /// Mainnet defaults = artcoin/core/constants.py.
    pub fn mainnet() -> Params {
        Params {
            block_reward: 50 * ARTOSHI,
            halving_interval: 210_000,
            max_supply: 21_000_000 * ARTOSHI,
            initial_difficulty_bits: 30,
            min_difficulty_bits: 1,
            block_time: 600,
            asert_halflife: 43_200,
            stall_threshold: 7_200,
            stall_step: 1_800,
            max_future_drift: 300,
            min_tx_fee: 1_000,
            fee_per_byte: 10,
            validator_phase_start: 1_000,
            min_tx_amount: 10_000,
            attest_window: 3,
            validator_burn: 10 * ARTOSHI,
            validator_stake_min: 1_024 * ARTOSHI,
            validator_nft_burn: 10,
            validator_nft_lock: 10,
            delegator_min_stake: ARTOSHI,
            stake_cap_bps: 1_500,
            stake_cap_min_validators: 7,
            epoch_blocks: 144,
            uptime_bps: 8_000,
            unbonding_blocks: 10,
            min_active_blocks: 100,
            gov_enabled: true,
            feature_governance: true,
            gov_start_height: 1_000,
            gov_deposit: 100 * ARTOSHI,
            gov_voting_period: 4_032,
            gov_signal_window: 2_016,
            gov_signal_bps: 7_500,
            gov_enact_delay: 4_320,
            gov_quorum_bps: 4_000,
            gov_min_validators: 21,
            gov_cooldown: 26_280,
            gov_max_open: 8,
            max_reorg_depth: 144,
            max_side_blocks: 2_048,
            max_orphans: 256,
            validator_share_bps: 5_000,
            assets_activation_height: 52_500, // fixed height (~1 year), not governed
            artnames_activation_height: 3_282,
            artnft_transfer_height: 6_562,
            fair_mint_activation_height: 52_500, // with the assets
            app_fee_activation_height: 3_282,    // with ArtNames
            ilock_activation_height: 0,          // InstantLock: from the mainnet's genesis
            epoch_low_height: 0,
            rules_v16_height: 0,
            rules_v17_height: 0,
            ilock_proof_height: 0,               // rules v13 evidence: from the mainnet's genesis
            art_seed_height: 0,                  // rules v14 art seed: from the mainnet's genesis
            ilock_proof_max_sigs: 256,
            grants_address: "ART1f3639e10bcbce059a12c46f6f56f1033d161319d56993af09805092215f4d50c1275d012".to_string(),
            shield_activation_height: 210_000, // EARLIEST height; the pool also needs governance (feature_governance)
            shield_cap_bps: 500,
            spool_cap_bps: 500,
            chainlock_min_validators: 4,
            chainlock_depth: 6,
            slash_bps: 1_000,
            launch_timestamp: 1_799_159_880, // 2027-01-05 14:38:00 UTC (`C.LAUNCH_TIMESTAMP`)
            launch_window: 21_600,
            coinbase_maturity: 100,
            unshield_delay: 10,
            spool_activation_height: 210_000,
            params_hash: String::new(),
        }
    }

    /// Regtest = artcoin/core/regtest.py (PoW off, short eras).
    pub fn regtest() -> Params {
        Params {
            initial_difficulty_bits: 0,
            block_time: 1,
            max_future_drift: 10 * 365 * 86_400,
            halving_interval: 200,
            validator_phase_start: 5,
            assets_activation_height: 1,
            artnames_activation_height: 1,
            artnft_transfer_height: 1,
            fair_mint_activation_height: 1,
            app_fee_activation_height: 1,
            ilock_activation_height: 1,
            epoch_low_height: 1,
            rules_v16_height: 1,
            rules_v17_height: 1,
            ilock_proof_height: 1,
            art_seed_height: 1,
            launch_timestamp: 0,
            unshield_delay: 1,
            shield_activation_height: 1,
            spool_activation_height: 1,
            shield_cap_bps: 0,
            spool_cap_bps: 0,
            feature_governance: false,
            gov_start_height: 5,
            gov_voting_period: 10,
            gov_signal_window: 4,
            gov_enact_delay: 6,
            gov_min_validators: 1,
            gov_cooldown: 20,
            ..Params::mainnet()
        }
    }
}

/// The consensus rules this binary implements. A parameter file written for another rule set (`C.RULES_VERSION`) is refused.
pub const RULES_VERSION: i128 = 12;
/// address format this binary implements (`C.ADDRESS_VERSION`, docs/29-address-v1.md)
pub const ADDRESS_VERSION: i128 = 1;

/// Node-local policy keys: not part of the consensus hash (Python `consensus_params.LOCAL_ONLY`).
const LOCAL_ONLY: [&str; 13] = [
    "MAX_SIDE_BLOCKS", "MAX_ORPHANS", "BLOCK_BASE_BYTES", "DEFAULT_PORT", "DEFAULT_PRUNE_BLOCKS", "MAX_MEMPOOL_SIZE",
    "MAX_PENDING_PER_SENDER", "ACTION_FAIL_LIMIT", "MAX_RESYNC_BYTES", "MAX_SIDE_BLOCK_TXS", "MINING_POOL_ENABLED", "SNAPSHOT_INTERVAL",
    "TESTNET_PORT",
];

impl Params {
    /// Hash of EVERY key in the parameter file except the node-local ones: the file is the single source, so there is no list to keep in
    /// step with Python. `items` = (name, decimal digits); same text as Python `consensus_params.canonical_text` (sorted, compact,
    /// integers only), sha256, first 8 bytes in hex.
    pub fn consensus_hash(items: &std::collections::BTreeMap<String, String>) -> String {
        let body: Vec<String> = items.iter().filter(|(k, _)| !LOCAL_ONLY.contains(&k.as_str())).map(|(k, v)| format!("\"{k}\":{v}")).collect();
        let text = format!("{{{}}}", body.join(","));
        artcoin_crypto::sha256(text.as_bytes()).iter().take(8).map(|b| format!("{b:02x}")).collect()
    }

    /// Build from the constant names used by the Python reference (`C.NAME`), as exported by
    /// `tools/gen_golden_chain.py::params()`.
    pub fn from_lookup(get: &dyn Fn(&str) -> Option<i128>) -> Result<Params, String> {
        let g = |k: &str| get(k).ok_or_else(|| format!("missing param {k}"));
        Ok(Params {
            block_reward: g("BLOCK_REWARD")? as u64,
            halving_interval: g("HALVING_INTERVAL")? as u64,
            max_supply: g("MAX_SUPPLY")? as u64,
            initial_difficulty_bits: g("INITIAL_DIFFICULTY")? as u32,
            min_difficulty_bits: g("MIN_DIFFICULTY_BITS")? as u32,
            block_time: g("BLOCK_TIME")? as i64,
            asert_halflife: g("ASERT_HALFLIFE")? as i64,
            stall_threshold: g("STALL_THRESHOLD")? as i64,
            stall_step: g("STALL_STEP")? as i64,
            max_future_drift: g("MAX_FUTURE_DRIFT")? as i64,
            min_tx_fee: g("MIN_TX_FEE")? as u64,
            fee_per_byte: g("FEE_PER_BYTE")? as u64,
            validator_phase_start: g("VALIDATOR_PHASE_START")? as u64,
            validator_share_bps: g("VALIDATOR_SHARE_BPS")? as u64,
            min_tx_amount: g("MIN_TX_AMOUNT")? as u64,
            attest_window: g("ATTEST_WINDOW")? as u64,
            validator_burn: g("VALIDATOR_BURN")? as u64,
            validator_stake_min: g("VALIDATOR_STAKE_MIN")? as u64,
            validator_nft_burn: g("VALIDATOR_NFT_BURN")? as usize,
            validator_nft_lock: g("VALIDATOR_NFT_LOCK")? as usize,
            delegator_min_stake: g("DELEGATOR_MIN_STAKE")? as u64,
            stake_cap_bps: g("STAKE_CAP_BPS")? as u64,
            stake_cap_min_validators: g("STAKE_CAP_MIN_VALIDATORS")? as usize,
            epoch_blocks: g("EPOCH_BLOCKS")? as u64,
            uptime_bps: g("UPTIME_BPS")? as u64,
            unbonding_blocks: g("VALIDATOR_UNBONDING")?,
            min_active_blocks: g("MIN_ACTIVE_BLOCKS")?,
            gov_enabled: get("GOVERNANCE_ENABLED").map_or(false, |v| v != 0),
            feature_governance: get("FEATURE_GOVERNANCE").map_or(false, |v| v != 0),
            gov_start_height: g("GOV_START_HEIGHT")? as u64,
            gov_deposit: g("GOV_DEPOSIT")? as u64,
            gov_voting_period: g("GOV_VOTING_PERIOD")?,
            gov_signal_window: g("GOV_SIGNAL_WINDOW")?,
            gov_signal_bps: g("GOV_SIGNAL_BPS")? as u64,
            gov_enact_delay: g("GOV_ENACT_DELAY")?,
            gov_quorum_bps: g("GOV_QUORUM_BPS")? as u64,
            gov_min_validators: g("GOV_MIN_VALIDATORS")? as usize,
            gov_cooldown: g("GOV_COOLDOWN")?,
            gov_max_open: g("GOV_MAX_OPEN")? as usize,
            max_reorg_depth: g("MAX_REORG_DEPTH")?,
            max_side_blocks: g("MAX_SIDE_BLOCKS")? as usize,
            max_orphans: g("MAX_ORPHANS")? as usize,
            // optional: parameter files written before the native assets do not have it (= the first halving)
            assets_activation_height: get("ASSETS_ACTIVATION_HEIGHT").map_or(g("HALVING_INTERVAL")? as u64, |v| v as u64),
            artnames_activation_height: get("ARTNAMES_ACTIVATION_HEIGHT").map_or(1, |v| v as u64),
            artnft_transfer_height: get("ARTNFT_TRANSFER_HEIGHT").map_or(1, |v| v as u64),
            // optional: parameter files written before rules v11 do not have it (= never)
            fair_mint_activation_height: get("FAIR_MINT_ACTIVATION_HEIGHT").map_or(u64::MAX, |v| v as u64),
            // optional: before it had a height of its own, app_fee started with the fair mint
            app_fee_activation_height: get("APP_FEE_ACTIVATION_HEIGHT").or(get("FAIR_MINT_ACTIVATION_HEIGHT")).map_or(u64::MAX, |v| v as u64),
            // optional: parameter files written before rules v12 do not have it (= never)
            ilock_activation_height: get("ILOCK_ACTIVATION_HEIGHT").map_or(u64::MAX, |v| v as u64),
            rules_v16_height: get("RULES_V16_HEIGHT").map_or(u64::MAX, |v| v as u64),
            rules_v17_height: get("RULES_V17_HEIGHT").map_or(u64::MAX, |v| v as u64),
            epoch_low_height: get("EPOCH_LOW_HEIGHT").map_or(u64::MAX, |v| v as u64),
            ilock_proof_height: get("ILOCK_PROOF_HEIGHT").map_or(u64::MAX, |v| v as u64),
            art_seed_height: get("ART_SEED_HEIGHT").map_or(u64::MAX, |v| v as u64),
            ilock_proof_max_sigs: get("ILOCK_PROOF_MAX_SIGS").map_or(256, |v| v as usize),
            grants_address: grants_address_from([0, 1, 2, 3, 4, 5].map(|i| get(&format!("GRANTS_ADDR_{i}")).unwrap_or(0))),
            // optional: parameter files written before the shield pool do not have it (= live from block 1)
            shield_activation_height: get("SHIELD_ACTIVATION_HEIGHT").map_or(1, |v| v as u64),
            // one cap per product (older files: no cap; an older-rules file is refused anyway by RULES_VERSION)
            shield_cap_bps: get("SHIELD_CAP_BPS").map_or(0, |v| v as u64),
            spool_cap_bps: get("SPOOL_CAP_BPS").map_or(0, |v| v as u64),
            chainlock_min_validators: get("CHAINLOCK_MIN_VALIDATORS").map_or(4, |v| v as usize),
            chainlock_depth: get("CHAINLOCK_DEPTH").map_or(6, |v| v as u64),
            slash_bps: get("SLASH_BPS").map_or(1_000, |v| v as u64),
            // optional: older parameter files have no floor
            launch_timestamp: get("LAUNCH_TIMESTAMP").map_or(0, |v| v as u64),
            launch_window: get("LAUNCH_WINDOW").map_or(21_600, |v| v as u64),
            coinbase_maturity: get("COINBASE_MATURITY").map_or(1, |v| v.max(1)), // (a file without the key = the old rule)
            unshield_delay: get("UNSHIELD_DELAY").map_or(1, |v| v.max(1)),
            spool_activation_height: get("SPOOL_ACTIVATION_HEIGHT").map_or(1000, |v| v as u64),
            params_hash: String::new(), // set by `Params::consensus_hash` from the parameter file (see node/src/main.rs)
        })
    }
}

/// Testnet genesis tag (`C.TESTNET_GENESIS_MEMO`): the memo of the testnet genesis coinbase. Mainnet: empty.
pub const TESTNET_GENESIS_MEMO: &str = "ArtCoin testnet 5";
/// Mainnet genesis message (`C.MAINNET_GENESIS_MEMO`): part of the genesis coinbase, so of the genesis hash and the chain id.
pub const MAINNET_GENESIS_MEMO: &str = "US debt to the penny, 28/Dec/2026: $40,913,914,962,918.97. Their money has no limit. ART has one: 21,000,000. Work becomes art, art becomes value. Happy Birthday, Artoshi.";

/// The Community Grants address from its six parameter integers (`consensus_params.grants_address_ints`): 12 hex digits
/// each after "ART1"; all zero = none.
pub fn grants_address_from(parts: [i128; 6]) -> String {
    if parts.iter().all(|p| *p == 0) {
        return String::new();
    }
    let hex: String = parts.iter().map(|p| format!("{p:012x}")).collect();
    format!("ART1{hex}")
}
