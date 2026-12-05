//! v5 feature-switch governance (artcoin/governance/proposals.py, docs/28-governance.md).
//!
//! Governance can only switch on the shield pool / private staking pools, pause or resume their deposits, or record a text
//! proposal. Votes are weighted by bonded stake = min(bonded at the proposal, bonded at the end of voting); a delegator's own
//! vote overrides its validator's. A passed feature proposal needs miner signalling (coinbase memo `gov:<16 hex>`) and is then
//! enacted after a delay. Every amount is integer artoshi; every verdict must equal the Python reference.

use crate::params::Params;
use crate::pyjson::PyJson;
use artcoin_primitives::json::Json;
use std::collections::{BTreeMap, BTreeSet};

pub const FEATURES: [&str; 2] = ["shield", "spool"];
const ACTIONS: [&str; 3] = ["activate", "pause", "resume"];
const CHOICES: [&str; 3] = ["yes", "no", "veto"];
const TITLE_MAX: usize = 100;
const TEXT_MAX: usize = 1000;

/// Bonded stake: `ext[validator][delegator]`, `own[validator]` (artoshi). Same shape as `registry._snapshot(None)`.
#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct Snap {
    pub ext: BTreeMap<String, BTreeMap<String, u64>>,
    pub own: BTreeMap<String, u64>,
}

impl Snap {
    fn view(&self) -> Json {
        Json::obj([
            (
                "ext",
                Json::Obj(
                    self.ext
                        .iter()
                        .map(|(v, row)| (v.clone(), Json::Obj(row.iter().map(|(s, x)| (s.clone(), Json::Int(*x as i128))).collect())))
                        .collect(),
                ),
            ),
            ("own", Json::Obj(self.own.iter().map(|(v, x)| (v.clone(), Json::Int(*x as i128))).collect())),
        ])
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub struct Tally {
    pub eligible: u128,
    pub yes: u128,
    pub no: u128,
    pub veto: u128,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Proposal {
    pub id: String,
    pub proposer: String,
    pub kind: String,
    pub feature: String,
    pub action: String,
    pub title: String,
    pub text: String,
    pub created: i128,
    pub vote_end: i128,
    pub snapshot: Snap,
    pub votes: BTreeMap<String, String>,
    pub status: String,
    pub tally: Option<Tally>,
    pub signals: i128,
    pub enact_at: i128,
}

impl Proposal {
    fn view(&self) -> Json {
        let tally = match &self.tally {
            None => Json::Null,
            Some(t) => Json::obj([
                ("eligible", Json::Int(t.eligible as i128)),
                ("yes", Json::Int(t.yes as i128)),
                ("no", Json::Int(t.no as i128)),
                ("veto", Json::Int(t.veto as i128)),
            ]),
        };
        Json::obj([
            ("id", Json::str(&self.id)),
            ("proposer", Json::str(&self.proposer)),
            ("kind", Json::str(&self.kind)),
            ("feature", Json::str(&self.feature)),
            ("action", Json::str(&self.action)),
            ("title", Json::str(&self.title)),
            ("text", Json::str(&self.text)),
            ("created", Json::Int(self.created)),
            ("vote_end", Json::Int(self.vote_end)),
            ("snapshot", self.snapshot.view()),
            ("votes", Json::Obj(self.votes.iter().map(|(a, c)| (a.clone(), Json::str(c))).collect())),
            ("status", Json::str(&self.status)),
            ("tally", tally),
            ("signals", Json::Int(self.signals)),
            ("enact_at", Json::Int(self.enact_at)),
        ])
    }

    fn unfinished(&self) -> bool {
        matches!(self.status.as_str(), "voting" | "signalling" | "scheduled")
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub struct FeatureState {
    pub active: bool,
    pub paused: bool,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Governance {
    pub proposals: BTreeMap<String, Proposal>,
    pub features: BTreeMap<String, FeatureState>,
    pub cooldown: BTreeMap<String, i128>,
}

impl Default for Governance {
    fn default() -> Self {
        Governance {
            proposals: BTreeMap::new(),
            features: FEATURES.iter().map(|f| (f.to_string(), FeatureState::default())).collect(),
            cooldown: BTreeMap::new(),
        }
    }
}

type R = Result<(), String>;

/// The proposal id prefixes a coinbase memo signals for: space-separated tokens `gov:<16 lowercase hex>`.
pub fn signal_tokens(memo: &str) -> BTreeSet<String> {
    memo.split(' ')
        .filter_map(|tok| {
            let h = tok.strip_prefix("gov:")?;
            (tok.chars().count() == 20 && h.len() == 16 && h.bytes().all(|c| c.is_ascii_digit() || (b'a'..=b'f').contains(&c)))
                .then(|| h.to_string())
        })
        .collect()
}

/// Coinbase memo signalling for the given proposal ids (sorted, de-duplicated 16-hex prefixes).
pub fn signal_memo(ids: &[String]) -> String {
    let set: BTreeSet<String> = ids.iter().filter(|s| s.len() >= 16).map(|s| s[..16].to_lowercase()).collect();
    set.into_iter().map(|p| format!("gov:{p}")).collect::<Vec<_>>().join(" ")
}

fn py_len(s: &str) -> usize {
    s.chars().count()
}

fn earliest(p: &Params, feature: &str) -> i128 {
    if feature == "shield" {
        p.shield_activation_height as i128
    } else {
        p.spool_activation_height as i128
    }
}

/// `feature_of` + `feature_problem`: the activation rule of a shield / staking-pool action in block `block_index`.
pub fn feature_problem(p: &Params, g: &Governance, tx_type: &str, block_index: i128) -> Option<String> {
    let f = match tx_type {
        "shield_deposit" | "shield_withdraw" => "shield",
        "spool_deposit" | "spool_withdraw" | "spool_transfer" => "spool",
        _ => return None,
    };
    let act = earliest(p, f);
    if block_index < act {
        return Some(format!("{tx_type} is not active before block {act}"));
    }
    if p.feature_governance {
        let st = g.features.get(f).copied().unwrap_or_default();
        if !st.active {
            return Some(format!("{tx_type} is not active: the {f} feature has not been switched on by governance"));
        }
        if (tx_type == "shield_deposit" || tx_type == "spool_deposit") && st.paused {
            return Some(format!("{tx_type} is paused by governance (withdrawals stay open)"));
        }
    }
    None
}

fn min_view(then: &Snap, now: &Snap) -> Vec<(String, String, u128)> {
    let mut out = Vec::new();
    for (v, x) in &then.own {
        let w = (*x).min(now.own.get(v).copied().unwrap_or(0));
        if w > 0 {
            out.push((v.clone(), v.clone(), w as u128));
        }
    }
    for (v, row) in &then.ext {
        let later = now.ext.get(v);
        for (d, x) in row {
            let w = (*x).min(later.and_then(|l| l.get(d)).copied().unwrap_or(0));
            if w > 0 {
                out.push((v.clone(), d.clone(), w as u128));
            }
        }
    }
    out
}

impl Governance {
    pub fn feature(&self, f: &str) -> FeatureState {
        self.features.get(f).copied().unwrap_or_default()
    }

    fn open(&self) -> Vec<&Proposal> {
        self.proposals.values().filter(|p| p.unfinished()).collect()
    }

    pub fn view(&self) -> Json {
        Json::obj([
            ("proposals", Json::Obj(self.proposals.iter().map(|(k, p)| (k.clone(), p.view())).collect())),
            (
                "features",
                Json::Obj(
                    self.features
                        .iter()
                        .map(|(f, s)| (f.clone(), Json::obj([("active", Json::Bool(s.active)), ("paused", Json::Bool(s.paused))])))
                        .collect(),
                ),
            ),
            ("cooldown", Json::Obj(self.cooldown.iter().map(|(k, v)| (k.clone(), Json::Int(*v))).collect())),
        ])
    }

    /// `Governance.propose`. `d` = the memo parsed as a JSON object (None when it is not one).
    #[allow(clippy::too_many_arguments)]
    pub fn propose(
        &mut self,
        p: &Params,
        d: Option<&BTreeMap<String, PyJson>>,
        proposer: &str,
        prop_id: &str,
        tip: i128,
        block_index: i128,
        snapshot: Snap,
    ) -> R {
        if !p.gov_enabled {
            return Err("Governance is disabled in this version".into());
        }
        if block_index < p.gov_start_height as i128 {
            return Err(format!("Governance starts at block {}", p.gov_start_height));
        }
        let bad = || Err("Invalid gov_propose payload".to_string());
        let d = match d {
            Some(d) => d,
            None => return bad(),
        };
        let kind = match d.get("kind").and_then(|v| v.as_str()) {
            Some(k @ ("feature" | "text")) => k.to_string(),
            _ => return bad(),
        };
        let keys: &[&str] = if kind == "feature" { &["action", "feature", "kind", "title"] } else { &["kind", "text", "title"] };
        if d.len() != keys.len() || !keys.iter().all(|k| d.get(*k).and_then(|v| v.as_str()).is_some()) {
            return bad();
        }
        let s = |k: &str| d.get(k).and_then(|v| v.as_str()).unwrap_or("").to_string();
        let title = s("title");
        if !(1..=TITLE_MAX).contains(&py_len(&title)) {
            return Err(format!("Title must be 1-{TITLE_MAX} characters"));
        }
        let text = if kind == "text" { s("text") } else { String::new() };
        if kind == "text" && py_len(&text) > TEXT_MAX {
            return Err(format!("Text must be at most {TEXT_MAX} characters"));
        }
        let (mut feature, mut action) = (String::new(), String::new());
        if kind == "feature" {
            feature = s("feature");
            action = s("action");
            if !FEATURES.contains(&feature.as_str()) || !ACTIONS.contains(&action.as_str()) {
                return Err("Unknown feature or action".into());
            }
        }
        let open = self.open();
        if open.len() >= p.gov_max_open {
            return Err(format!("Too many open proposals (max {})", p.gov_max_open));
        }
        if open.iter().any(|x| x.id.get(..16) == prop_id.get(..16)) {
            return Err("Proposal id prefix clash".into());
        }
        if kind == "feature" {
            if open.iter().any(|x| x.kind == "feature" && x.feature == feature) {
                return Err(format!("A proposal for {feature} is already open"));
            }
            let st = self.feature(&feature);
            if action == "activate" && st.active {
                return Err(format!("{feature} is already active"));
            }
            if action == "pause" && (!st.active || st.paused) {
                return Err(format!("{feature} is not active or already paused"));
            }
            if action == "resume" && (!st.active || !st.paused) {
                return Err(format!("{feature} is not paused"));
            }
            let until = self.cooldown.get(&format!("{feature}:{action}")).copied().unwrap_or(0);
            if block_index < until {
                return Err(format!("Cooldown: a new {feature} {action} proposal is possible from block {until}"));
            }
        }
        if self.proposals.contains_key(prop_id) {
            return Err("Proposal id already exists".into());
        }
        self.proposals.insert(
            prop_id.to_string(),
            Proposal {
                id: prop_id.to_string(),
                proposer: proposer.to_string(),
                kind,
                feature,
                action,
                title,
                text,
                created: tip,
                vote_end: tip + p.gov_voting_period,
                snapshot,
                votes: BTreeMap::new(),
                status: "voting".into(),
                tally: None,
                signals: 0,
                enact_at: 0,
            },
        );
        Ok(())
    }

    /// `Governance.vote`.
    pub fn vote(&mut self, p: &Params, d: Option<&BTreeMap<String, PyJson>>, voter: &str, block_index: i128, has_stake: bool) -> R {
        if !p.gov_enabled {
            return Err("Governance is disabled in this version".into());
        }
        let (prop, choice) = match d {
            Some(d) if d.len() == 2 => match (d.get("prop").and_then(|v| v.as_str()), d.get("choice").and_then(|v| v.as_str())) {
                (Some(a), Some(b)) => (a.to_string(), b.to_string()),
                _ => return Err("Invalid gov_vote payload".into()),
            },
            _ => return Err("Invalid gov_vote payload".into()),
        };
        let pr = self.proposals.get_mut(&prop).ok_or("Proposal not found")?;
        if pr.status != "voting" || block_index > pr.vote_end {
            return Err("Voting has ended".into());
        }
        if !CHOICES.contains(&choice.as_str()) {
            return Err("Invalid choice (yes, no or veto)".into());
        }
        if !has_stake {
            return Err("Only bonded stake can vote".into());
        }
        pr.votes.insert(voter.to_string(), choice);
        Ok(())
    }

    fn fail(cooldown: &mut BTreeMap<String, i128>, p: &Params, pr: &mut Proposal, status: &str, n: i128) {
        pr.status = status.to_string();
        if pr.kind == "feature" {
            cooldown.insert(format!("{}:{}", pr.feature, pr.action), n + p.gov_cooldown);
        }
    }

    /// End of block `block_index` (after its transactions and unbonding). `now` = the bonded snapshot at this point (only called
    /// for when a tally is due); `refunds` receives (proposer, artoshi) credits for the claimable rewards.
    pub fn block_hook(
        &mut self,
        p: &Params,
        block_index: i128,
        coinbase_memo: &str,
        active_validators: usize,
        now: &dyn Fn() -> Snap,
        refunds: &mut Vec<(String, u64)>,
    ) {
        let n = block_index;
        let sig = signal_tokens(coinbase_memo);
        let mut now_snap: Option<Snap> = None;
        let ids: Vec<String> = self.proposals.keys().cloned().collect();
        for id in &ids {
            let mut pr = self.proposals.remove(id).expect("id");
            if pr.status == "voting" && n >= pr.vote_end {
                let snap_now = now_snap.get_or_insert_with(now);
                self.tally(p, &mut pr, n, active_validators, snap_now, refunds);
            } else if pr.status == "signalling" {
                if pr.vote_end < n && n <= pr.vote_end + p.gov_signal_window && sig.contains(&id[..16.min(id.len())]) {
                    pr.signals += 1;
                }
                if n >= pr.vote_end + p.gov_signal_window {
                    if pr.signals * 10_000 >= p.gov_signal_window * p.gov_signal_bps as i128 {
                        pr.status = "scheduled".into();
                        pr.enact_at = (pr.vote_end + p.gov_enact_delay).max(earliest(p, &pr.feature));
                    } else {
                        Self::fail(&mut self.cooldown, p, &mut pr, "failed_signal", n);
                    }
                }
            }
            self.proposals.insert(id.clone(), pr);
        }
        for id in &ids {
            let pr = self.proposals.get_mut(id).expect("id");
            if pr.status == "scheduled" && pr.enact_at <= n + 1 {
                let st = self.features.entry(pr.feature.clone()).or_default();
                match pr.action.as_str() {
                    "activate" => st.active = true,
                    "pause" => st.paused = true,
                    _ => st.paused = false,
                }
                pr.status = "enacted".into();
            }
        }
    }

    fn tally(&mut self, p: &Params, pr: &mut Proposal, n: i128, active_validators: usize, now: &Snap, refunds: &mut Vec<(String, u64)>) {
        let mut t = Tally::default();
        for (v, holder, w) in min_view(&pr.snapshot, now) {
            t.eligible += w;
            let choice = pr.votes.get(&holder).or_else(|| pr.votes.get(&v));
            match choice.map(|s| s.as_str()) {
                Some("yes") => t.yes += w,
                Some("no") => t.no += w,
                Some("veto") => t.veto += w,
                _ => {}
            }
        }
        let voted = t.yes + t.no + t.veto;
        pr.tally = Some(t);
        let deposit = p.gov_deposit;
        if active_validators < p.gov_min_validators {
            Self::fail(&mut self.cooldown, p, pr, "failed_validators", n);
            refunds.push((pr.proposer.clone(), deposit));
        } else if t.eligible == 0 || voted * 10_000 < t.eligible * p.gov_quorum_bps as u128 {
            Self::fail(&mut self.cooldown, p, pr, "failed_quorum", n);
        } else if 3 * t.veto >= voted {
            Self::fail(&mut self.cooldown, p, pr, "vetoed", n);
        } else if 3 * t.yes < 2 * voted {
            Self::fail(&mut self.cooldown, p, pr, "rejected", n);
            refunds.push((pr.proposer.clone(), deposit));
        } else {
            pr.status = if pr.kind == "text" { "passed" } else { "signalling" }.into();
            refunds.push((pr.proposer.clone(), deposit));
        }
    }

    /// Ids of the proposals a miner may signal for right now.
    pub fn signalling_ids(&self) -> Vec<String> {
        self.proposals.values().filter(|p| p.status == "signalling").map(|p| p.id.clone()).collect()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn p() -> Params {
        Params {
            gov_enabled: true,
            feature_governance: true,
            gov_start_height: 1,
            gov_voting_period: 5,
            gov_signal_window: 2,
            gov_signal_bps: 7_500,
            gov_enact_delay: 4,
            gov_min_validators: 1,
            gov_cooldown: 10,
            gov_max_open: 3,
            shield_activation_height: 1,
            spool_activation_height: 1,
            ..Params::mainnet()
        }
    }

    fn obj(s: &str) -> BTreeMap<String, PyJson> {
        crate::pyjson::loads(s).unwrap().as_obj().unwrap().clone()
    }

    fn snap() -> Snap {
        let mut s = Snap::default();
        s.own.insert("A".into(), 100);
        s.own.insert("B".into(), 50);
        s.ext.entry("B".into()).or_default().insert("D".into(), 30);
        s
    }

    #[test]
    fn whole_life_of_a_feature_proposal() {
        let p = p();
        let mut g = Governance::default();
        let d = obj(r#"{"kind":"feature","feature":"shield","action":"activate","title":"on"}"#);
        g.propose(&p, Some(&d), "M", &"a".repeat(64), 10, 11, snap()).unwrap();
        assert!(g.propose(&p, Some(&d), "M", &"b".repeat(64), 10, 11, snap()).unwrap_err().contains("already open"));
        let id = "a".repeat(64);
        g.vote(&p, Some(&obj(&format!(r#"{{"prop":"{id}","choice":"yes"}}"#))), "A", 12, true).unwrap();
        g.vote(&p, Some(&obj(&format!(r#"{{"prop":"{id}","choice":"no"}}"#))), "B", 12, true).unwrap();
        g.vote(&p, Some(&obj(&format!(r#"{{"prop":"{id}","choice":"yes"}}"#))), "D", 12, true).unwrap();
        assert!(g.vote(&p, Some(&obj(&format!(r#"{{"prop":"{id}","choice":"yes"}}"#))), "X", 12, false).is_err());
        let mut refunds = vec![];
        g.block_hook(&p, 15, "", 2, &snap, &mut refunds);
        let pr = &g.proposals[&id];
        assert_eq!(pr.tally, Some(Tally { eligible: 180, yes: 130, no: 50, veto: 0 }));
        assert_eq!(pr.status, "signalling");
        assert_eq!(refunds, vec![("M".to_string(), p.gov_deposit)]);
        let memo = signal_memo(&[id.clone()]);
        g.block_hook(&p, 16, &memo, 2, &snap, &mut refunds);
        g.block_hook(&p, 17, &memo, 2, &snap, &mut refunds);
        assert_eq!(g.proposals[&id].status, "scheduled");
        assert_eq!(g.proposals[&id].enact_at, 19);
        g.block_hook(&p, 17, "", 2, &snap, &mut refunds);
        assert!(!g.feature("shield").active);
        g.block_hook(&p, 18, "", 2, &snap, &mut refunds);
        assert!(g.feature("shield").active && g.proposals[&id].status == "enacted");
        assert!(feature_problem(&p, &g, "shield_deposit", 19).is_none());
    }

    #[test]
    fn signal_tokens_are_strict() {
        let t = signal_tokens("gov:0123456789abcdef gov:FFFF gov:0123456789abcdeg x");
        assert_eq!(t.into_iter().collect::<Vec<_>>(), vec!["0123456789abcdef".to_string()]);
    }
}
