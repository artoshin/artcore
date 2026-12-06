global.window=global;
require('./vendor/elliptic.bundle.js');require('./vendor/cryptojs.bundle.js');
const m=require(process.env.WALLET_CORE); const fs=require('fs');
const cases=JSON.parse(fs.readFileSync(process.env.WALLET_CASES));
const out={fail:[],sigs:[],ok:{}}; const bad=(k,x)=>out.fail.push(k+': '+x);
let n=0; for(const c of cases.tx){ if(m.txHash(c.f)!==c.hash) bad('txHash',JSON.stringify(c.f).slice(0,80)); n++; }
out.ok.txHash=n;
n=0; for(const w of cases.wallets){
  if(m.entropyToMnemonic(w.entropy)!==w.seed) bad('entropyToMnemonic',w.seed);
  if(m.mnemonicToEntropy(w.seed)!==w.entropy) bad('mnemonicToEntropy',w.seed);
  const priv=m.privFromEntropy(w.entropy); if(priv!==w.priv) bad('priv',w.seed);
  const pub=m.pubKeyFromPriv(priv); if(pub!==w.pub.slice(0,128)) bad('pub',w.seed);
  const rc=m.rescueCommitment(w.entropy,0); if(rc!==w.pub.slice(128)) bad('rescueCommitment',w.seed);
  if(m.deriveAddress(pub+rc)!==w.addr) bad('addr',w.seed);
  let short=false; try{ m.deriveAddress(pub); }catch(e){ short=true; } if(!short) bad('64-byte key accepted',w.seed);
  const msg=m.txHash({sender:w.addr,recipient:'0'.repeat(64),amount:1,fee:3400,nonce:1,timestamp:1,tx_type:'transfer',memo:'',chain_id:'cid'});
  out.sigs.push({pub,msg,sig:m.signMessage(priv,msg)}); n++; }
out.ok.wallets=n;
const w0=cases.wallets[0].seed.split(' ');
for(const [name,p] of [['11 words',w0.slice(1).join(' ')],['unknown word',['zzzz',...w0.slice(1)].join(' ')]]){
  let threw=false; try{ m.mnemonicToEntropy(p);}catch(e){threw=true}
  if(!threw) bad('bad seed accepted',name);
}
let flipped=0, detected=0;                     // checksum detects a changed word
for(const w of cases.wallets){ const ws=w.seed.split(' '); const alt=ws.slice(); alt[3]=(alt[3]==='abandon')?'zoo':'abandon';
  flipped++; try{ m.mnemonicToEntropy(alt.join(' ')); }catch(e){ detected++; } }
out.ok.seed_typo_detected=detected+'/'+flipped+' (BIP39 checksum is 4 bits: ~15/16 expected)';
n=0; for(const c of cases.rescue){ if(m.rescueCommitment(c.entropy,c.account)!==c.commitment) bad('rescueCommitment',c.account); n++; }
out.ok.rescue=n;
if(m.deriveAddress(m.pubKeyFromPriv('11'.repeat(32))+m.NO_RESCUE_HEX).length!==76) bad('address length','76');
n=0; for(const c of cases.addr){ if(m.isValidAddress(c.a)!==c.valid) bad('isValidAddress',c.a.slice(0,30)+' want '+c.valid); n++; }
out.ok.addr=n;
n=0; for(const c of cases.grids){ if(JSON.stringify(m.hashToGrid(c.h))!==JSON.stringify(c.grid)) bad('hashToGrid',c.h.slice(0,16)); n++; }
out.ok.nft_grids=n;
(async()=>{
  let t=Date.now(); const rec=await m.encryptSecret('correct horse', m.packSecret('ab'.repeat(32),'w1 w2'));
  out.ok.kdf_600k_ms=Date.now()-t; if(rec.iter!==600000) bad('iter',rec.iter);
  const p=m.parseSecret(await m.decryptSecret('correct horse',rec)); if(p.priv!=='ab'.repeat(32)||p.seed!=='w1 w2') bad('pack round trip',JSON.stringify(p));
  let wrong=false; try{ await m.decryptSecret('nope',rec);}catch(e){wrong=/Wrong password/.test(e.message)} if(!wrong) bad('wrong password accepted');
  const {key,saltB64}=await m.deriveAesKey('oldpw',null,200000); const iv=crypto.getRandomValues(new Uint8Array(12));
  const ct=new Uint8Array(await crypto.subtle.encrypt({name:'AES-GCM',iv},key,new TextEncoder().encode('cd'.repeat(32))));
  const legacy={saltB64,ivB64:btoa(String.fromCharCode(...iv)),ctB64:btoa(String.fromCharCode(...ct))};
  const lp=m.parseSecret(await m.decryptSecret('oldpw',legacy)); if(lp.priv!=='cd'.repeat(32)||lp.seed!=='') bad('legacy 200k record',JSON.stringify(lp));
  out.ok.legacy_v4_wallet_opens=true;
  console.log(JSON.stringify(out));
})();
