//! Rebuild consensus state from its canonical JSON view (the exact text `State::view().canonical()` writes).
//! This is what a snapshot is. Strict: a missing or mistyped field is an error, never a default.

use crate::assets::AssetState;
use crate::governance::{FeatureState, Governance, Proposal, Snap, Tally};
use crate::pyjson::{self, PyJson};
use crate::registry::{Boundary, Epoch, Registry, Unbond, Validator};
use crate::state::{Nft, State};
use crate::utxo::UtxoSet;
use num_bigint::BigUint;
use std::collections::{BTreeMap, BTreeSet};

type M = BTreeMap<String, PyJson>;

fn field<'a>(m: &'a M, k: &str) -> Result<&'a PyJson, String> {
    m.get(k).ok_or_else(|| format!("snapshot: missing field {k}"))
}
fn fobj<'a>(m: &'a M, k: &str) -> Result<&'a M, String> {
    field(m, k)?.as_obj().ok_or_else(|| format!("snapshot: {k} is not an object"))
}
fn farr<'a>(m: &'a M, k: &str) -> Result<&'a Vec<PyJson>, String> {
    match field(m, k)? {
        PyJson::Arr(a) => Ok(a),
        _ => Err(format!("snapshot: {k} is not a list")),
    }
}
fn fstr(m: &M, k: &str) -> Result<String, String> {
    field(m, k)?.as_str().map(|s| s.to_string()).ok_or_else(|| format!("snapshot: {k} is not text"))
}
fn fint(m: &M, k: &str) -> Result<i128, String> {
    field(m, k)?.as_int().ok_or_else(|| format!("snapshot: {k} is not an integer"))
}
fn fu64(m: &M, k: &str) -> Result<u64, String> {
    u64::try_from(fint(m, k)?).map_err(|_| format!("snapshot: {k} out of range"))
}
fn fbool(m: &M, k: &str) -> Result<bool, String> {
    match field(m, k)? {
        PyJson::Bool(b) => Ok(*b),
        _ => Err(format!("snapshot: {k} is not a boolean")),
    }
}
fn strings(a: &[PyJson], what: &str) -> Result<Vec<String>, String> {
    a.iter().map(|x| x.as_str().map(|s| s.to_string()).ok_or_else(|| format!("snapshot: {what} holds a non-text item"))).collect()
}

impl Nft {
    pub fn from_view(m: &M) -> Result<Nft, String> {
        Ok(Nft {
            nft_id: fstr(m, "nft_id")?,
            block_idx: fint(m, "block_idx")?,
            block_height: fint(m, "block_height")?,
            miner: fstr(m, "miner")?,
            art_score_q: fu64(m, "art_score_q")?,
            art_hash: fstr(m, "art_hash")?,
            symmetry_q: fu64(m, "symmetry_q")?,
            entropy_q: fu64(m, "entropy_q")?,
            era: fu64(m, "era")?,
            rarity: fstr(m, "rarity")?,
            boost_pct: fu64(m, "boost_pct")?,
            owner: fstr(m, "owner")?,
            generation: fint(m, "generation")?,
            parents: strings(farr(m, "parents")?, "parents")?,
            burned_count: fint(m, "burned_count")?,
            timestamp: fint(m, "timestamp")?,
            mint_timestamp: fint(m, "mint_timestamp")?,
            staked_to: fstr(m, "staked_to")?,
        })
    }
}

impl Registry {
    pub fn from_view(m: &M) -> Result<Registry, String> {
        let mut r = Registry::default();
        for (addr, v) in fobj(m, "validators")? {
            let v = v.as_obj().ok_or("snapshot: validator is not an object")?;
            r.validators.insert(
                addr.clone(),
                Validator {
                    address: fstr(v, "address")?,
                    stake: fu64(v, "stake_sat")?,
                    nft_ids: strings(farr(v, "nft_ids")?, "nft_ids")?,
                    nft_boost: fu64(v, "nft_boost")?,
                    registered_at: fint(v, "registered_at")?,
                    active: fbool(v, "active")?,
                    reputation_pm: i64::try_from(fint(v, "reputation_pm")?).map_err(|_| "snapshot: reputation out of range")?,
                    ema_bond: fu64(v, "ema_bond_sat")?,
                    total_earned: fu64(v, "total_earned_sat")?,
                    slash_count: fint(v, "slash_count")?,
                    exited: fbool(v, "exited")?,
                    exit_at: fint(v, "exit_at")?,
                    commission_bps: fu64(v, "commission_bps")?,
                    commission_updated_at: fint(v, "commission_updated_at")?,
                    name: fstr(v, "name")?,
                },
            );
        }
        for (val, d) in fobj(m, "staker_balances")? {
            let d = d.as_obj().ok_or("snapshot: staker_balances entry is not an object")?;
            let mut inner = BTreeMap::new();
            for (st, a) in d {
                inner.insert(st.clone(), u64::try_from(a.as_int().ok_or("snapshot: stake is not an integer")?).map_err(|_| "snapshot: stake out of range")?);
            }
            r.staker_balances.insert(val.clone(), inner);
        }
        for (a, x) in fobj(m, "staker_rewards")? {
            r.staker_rewards.insert(a.clone(), u64::try_from(x.as_int().ok_or("snapshot: reward is not an integer")?).map_err(|_| "snapshot: reward out of range")?);
        }
        for e in farr(m, "unbonding_queue")? {
            let e = e.as_obj().ok_or("snapshot: unbonding entry is not an object")?;
            r.unbonding.push(Unbond { staker: fstr(e, "staker")?, validator: fstr(e, "validator")?, amount: fu64(e, "amount")?, unlock_block: fint(e, "unlock_block")? });
        }
        for (n, e) in fobj(m, "epochs")? {
            let e = e.as_obj().ok_or("snapshot: epoch is not an object")?;
            let mut attested = BTreeMap::new();
            for (a, c) in fobj(e, "attested")? {
                attested.insert(a.clone(), c.as_int().ok_or("snapshot: attestation count is not an integer")?);
            }
            r.epochs.insert(n.parse::<i128>().map_err(|_| "snapshot: epoch number")?, Epoch { pool: fint(e, "pool")?, heights: fint(e, "heights")?, attested });
        }
        if let Some(bv) = m.get("boundaries") {
            for (n, b) in bv.as_obj().ok_or("snapshot: boundaries is not an object")? {
                let b = b.as_obj().ok_or("snapshot: boundary is not an object")?;
                let mut bd = Boundary::default();
                for (v, row) in fobj(b, "ext")? {
                    let row = row.as_obj().ok_or("snapshot: boundary row is not an object")?;
                    let mut inner = BTreeMap::new();
                    for (st, x) in row {
                        inner.insert(st.clone(), u64::try_from(x.as_int().ok_or("snapshot: boundary stake")?).map_err(|_| "snapshot: boundary stake range")?);
                    }
                    bd.ext.insert(v.clone(), inner);
                }
                for (v, x) in fobj(b, "own")? {
                    bd.own.insert(v.clone(), u64::try_from(x.as_int().ok_or("snapshot: boundary own stake")?).map_err(|_| "snapshot: boundary own range")?);
                }
                if let Some(pv) = b.get("pool") {
                    for (v, x) in pv.as_obj().ok_or("snapshot: boundary pool is not an object")? {
                        match x {
                            PyJson::Arr(a) if a.len() == 2 => {
                                bd.pool.insert(v.clone(), (a[0].as_int().ok_or("snapshot: pool shares")?, a[1].as_int().ok_or("snapshot: pool price")?));
                            }
                            _ => return Err("snapshot: boundary pool entry".into()),
                        }
                    }
                }
                if let Some(lv) = b.get("low") {
                    bd.low = low_from_view(lv)?;
                }
                if let Some(lv) = b.get("pool_low") {
                    for (v, x) in lv.as_obj().ok_or("snapshot: pool_low is not an object")? {
                        bd.pool_low.insert(v.clone(), x.as_int().ok_or("snapshot: pool_low value")?);
                    }
                }
                r.boundaries.insert(n.parse::<i128>().map_err(|_| "snapshot: boundary number")?, bd);
            }
        }
        if let Some(lv) = m.get("low") {
            r.low = low_from_view(lv)?;
        }
        if let Some(sv) = m.get("slashed") {
            // stake locked for ever by slashing (absent while nobody was slashed)
            for (a, x) in sv.as_obj().ok_or("snapshot: slashed is not an object")? {
                r.slashed.insert(a.clone(), u64::try_from(x.as_int().ok_or("snapshot: slashed amount")?).map_err(|_| "snapshot: slashed range")?);
            }
        }
        Ok(r)
    }
}

/// {validator: {staker: artoshi}} (rules v15)
fn low_from_view(v: &PyJson) -> Result<BTreeMap<String, BTreeMap<String, u64>>, String> {
    let mut out = BTreeMap::new();
    for (v, row) in v.as_obj().ok_or("snapshot: low is not an object")? {
        let mut inner = BTreeMap::new();
        for (st, x) in row.as_obj().ok_or("snapshot: low row is not an object")? {
            inner.insert(st.clone(), u64::try_from(x.as_int().ok_or("snapshot: low stake")?).map_err(|_| "snapshot: low stake range")?);
        }
        out.insert(v.clone(), inner);
    }
    Ok(out)
}

impl Governance {
    pub fn from_view(m: &M) -> Result<Governance, String> {
        let mut g = Governance::default();
        let u = |x: &PyJson, what: &str| -> Result<u64, String> {
            u64::try_from(x.as_int().ok_or_else(|| format!("snapshot: {what}"))?).map_err(|_| format!("snapshot: {what} range"))
        };
        for (id, p) in fobj(m, "proposals")? {
            let p = p.as_obj().ok_or("snapshot: proposal is not an object")?;
            let sn = fobj(p, "snapshot")?;
            let mut snapshot = Snap::default();
            for (v, row) in fobj(sn, "ext")? {
                let row = row.as_obj().ok_or("snapshot: gov ext row")?;
                let mut r = BTreeMap::new();
                for (d, x) in row {
                    r.insert(d.clone(), u(x, "gov ext amount")?);
                }
                snapshot.ext.insert(v.clone(), r);
            }
            for (v, x) in fobj(sn, "own")? {
                snapshot.own.insert(v.clone(), u(x, "gov own amount")?);
            }
            let mut votes = BTreeMap::new();
            for (a, c) in fobj(p, "votes")? {
                votes.insert(a.clone(), c.as_str().ok_or("snapshot: vote choice")?.to_string());
            }
            let tally = match field(p, "tally")? {
                PyJson::Null => None,
                PyJson::Obj(t) => {
                    let n = |k: &str| -> Result<u128, String> { u128::try_from(fint(t, k)?).map_err(|_| "snapshot: tally".to_string()) };
                    Some(Tally { eligible: n("eligible")?, yes: n("yes")?, no: n("no")?, veto: n("veto")? })
                }
                _ => return Err("snapshot: tally".into()),
            };
            g.proposals.insert(
                id.clone(),
                Proposal {
                    id: fstr(p, "id")?,
                    proposer: fstr(p, "proposer")?,
                    kind: fstr(p, "kind")?,
                    feature: fstr(p, "feature")?,
                    action: fstr(p, "action")?,
                    title: fstr(p, "title")?,
                    text: fstr(p, "text")?,
                    created: fint(p, "created")?,
                    vote_end: fint(p, "vote_end")?,
                    snapshot,
                    votes,
                    status: fstr(p, "status")?,
                    tally,
                    signals: fint(p, "signals")?,
                    enact_at: fint(p, "enact_at")?,
                },
            );
        }
        for (f, st) in fobj(m, "features")? {
            let st = st.as_obj().ok_or("snapshot: feature")?;
            g.features.insert(f.clone(), FeatureState { active: fbool(st, "active")?, paused: fbool(st, "paused")? });
        }
        for (k, v) in fobj(m, "cooldown")? {
            g.cooldown.insert(k.clone(), v.as_int().ok_or("snapshot: cooldown")?);
        }
        Ok(g)
    }
}

impl State {
    /// Inverse of `State::view().canonical()`.
    pub fn from_json(text: &str) -> Result<State, String> {
        let v = pyjson::loads(text).ok_or("snapshot: not valid JSON")?;
        let m = v.as_obj().ok_or("snapshot: not an object")?;
        let tip = fobj(m, "tip")?;
        let anchor_target = BigUint::parse_bytes(fstr(m, "anchor_target")?.as_bytes(), 16).ok_or("snapshot: anchor_target")?;
        let tip_height = fu64(tip, "height")?;
        let view_anchor = match field(m, "anchor_time")? {
            PyJson::Null => None,
            x => Some(x.as_int().ok_or("snapshot: anchor_time")?),
        };
        // With PoW off the view shows block #1's timestamp as `anchor_time` (Python back-fills it), but the
        // live difficulty state has none; with PoW on it is the real anchor.
        let pow = num_traits::Zero::is_zero(&anchor_target) == false;
        let (anchor_time, block1_ts) = if pow { (view_anchor, view_anchor) } else { (None, view_anchor) };
        let mut account_nonces = BTreeMap::new();
        for (a, n) in fobj(m, "account_nonces")? {
            account_nonces.insert(a.clone(), n.as_int().ok_or("snapshot: nonce")?);
        }
        let mut unspent = vec![];
        for u in farr(m, "utxo")? {
            match u {
                PyJson::Arr(a) if a.len() == 5 || a.len() == 6 => unspent.push((
                    a[0].as_str().ok_or("snapshot: utxo hash")?.to_string(),
                    a[1].as_int().ok_or("snapshot: utxo index")?,
                    a[2].as_str().ok_or("snapshot: utxo owner")?.to_string(),
                    a[3].as_int().ok_or("snapshot: utxo amount")?,
                    a[4].as_int().ok_or("snapshot: utxo block")?,
                    // the 6th element is the lock kind: 1 = minted output, 2 = unshield payout
                    if a.len() == 6 { a[5].as_int().ok_or("snapshot: utxo lock")? as u8 } else { 0 },
                )),
                _ => return Err("snapshot: malformed utxo entry".into()),
            }
        }
        let mut nfts = BTreeMap::new();
        for (k, n) in fobj(m, "nfts")? {
            nfts.insert(k.clone(), Nft::from_view(n.as_obj().ok_or("snapshot: nft is not an object")?)?);
        }
        let mut attest_book: BTreeMap<i128, BTreeSet<String>> = BTreeMap::new();
        for (h, list) in fobj(m, "attest_book")? {
            let arr = match list {
                PyJson::Arr(a) => a,
                _ => return Err("snapshot: attest_book entry".into()),
            };
            attest_book.insert(h.parse::<i128>().map_err(|_| "snapshot: attest_book height")?, strings(arr, "attest_book")?.into_iter().collect());
        }
        Ok(State {
            tip_height,
            tip_hash: fstr(tip, "hash")?,
            chain_id: fstr(m, "chain_id")?,
            difficulty: fu64(m, "difficulty")?,
            anchor_target,
            anchor_time,
            block1_ts,
            reward_pool: fint(m, "reward_pool")?,
            account_nonces,
            utxo: UtxoSet::from_unspent_marked(&unspent, 1), // (the chain sets the real maturity when it takes the state)
            nfts,
            attest_book,
            registry: Registry::from_view(fobj(m, "registry")?)?,
            governance: Governance::from_view(fobj(m, "governance")?)?,
            assets: AssetState::from_view(fobj(m, "assets")?)?,
        })
    }
}
