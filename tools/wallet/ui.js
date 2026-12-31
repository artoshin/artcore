const {JSDOM}=require('jsdom'); const fs=require('fs');
const html=fs.readFileSync(''+(process.argv[2]||'wallet/artcoin-wallet.html')+'','utf8');
const errors=[];
const dom=new JSDOM(html,{runScripts:'dangerously',pretendToBeVisual:true,url:'http://localhost/',
  beforeParse(w){ w.crypto2=require('crypto').webcrypto; Object.defineProperty(w,'crypto',{value:require('crypto').webcrypto,configurable:true});
    w.TextEncoder=TextEncoder; w.TextDecoder=TextDecoder; w.addEventListener('error',e=>errors.push('script error: '+e.message));
    w.HTMLDialogElement.prototype.showModal=function(){this.open=true}; w.HTMLDialogElement.prototype.close=function(){this.open=false}; }});
const w=dom.window; const $=id=>w.document.getElementById(id);
(async()=>{
  const log=(...a)=>console.log(...a);
  log("loaded; functions:", ['createNewWallet','importWallet','doUnlock','sendArt','isValidAddress','entropyToMnemonic'].map(f=>f+':'+typeof w[f]).join(' '));
  // --- create (the seed dialog is auto-acknowledged)
  let shownSeed=null; w.dlg=(h)=>{ const m=h.match(/line-height:1.8">([^<]+)</); if(m) shownSeed=m[1]; return Promise.resolve(true); };
  $('newLabel').value='t1'; $('newPass1').value='correct horse'; $('newPass2').value='correct horse';
  await w.createNewWallet();
  const idx=JSON.parse(w.localStorage.getItem('aw_wallet_index')); const rec=JSON.parse(w.localStorage.getItem('aw_wallet_'+idx[0]));
  log("created:",idx[0].slice(0,14)+'…',"| seed shown:",shownSeed&&shownSeed.split(' ').length+' words',"| kdf iter in record:",rec.iter,"| private key or seed visible in localStorage?", (()=>{const p=w.privFromEntropy(w.mnemonicToEntropy(shownSeed)); const all=JSON.stringify(w.localStorage); return all.includes(p)||all.includes(shownSeed.split(' ')[0]+' '+shownSeed.split(' ')[1]);})());
  log("address checksum valid:", w.isValidAddress(idx[0]));
  // --- unlock
  w.promptUnlock(idx[0]); $('unlockPass').value='correct horse'; await w.doUnlock();
  log("unlocked:", !!w.eval('session') , "| session address ok:", w.eval('session.address')===idx[0]);
  // --- restore the same wallet from the shown seed phrase into a SECOND browser profile
  w.localStorage.clear(); w.eval('session=null');
  $('importMode').value='seed'; w.toggleImportMode(); $('importSeed').value=shownSeed; $('importPass1').value='another pw 1'; $('importPass2').value='another pw 1'; $('importLabel').value='restored';
  await w.importWallet();
  const idx2=JSON.parse(w.localStorage.getItem('aw_wallet_index')); log("restored from seed -> same address:", idx2[0]===idx[0]);
  // --- bad seed
  $('importSeed').value=shownSeed.split(' ').reverse().join(' '); $('importPass1').value='another pw 1'; $('importPass2').value='another pw 1'; await w.importWallet(); log("reversed words rejected msg:", $('importMsg').textContent.slice(0,90));
  // --- legacy v4 record (200k, plain private key) upgrades on unlock
  const A=w.eval('(function(){return {enc:encryptSecret,deriveAesKey}})()');
  const priv='11'.repeat(32), pub=w.pubKeyFromPriv(priv), addr=w.deriveAddress(pub);
  const {key,saltB64}=await w.deriveAesKey('oldpass1',null,200000); const iv=crypto.getRandomValues?new Uint8Array(12):0; require('crypto').webcrypto.getRandomValues(iv);
  const ct=new Uint8Array(await require('crypto').webcrypto.subtle.encrypt({name:'AES-GCM',iv},key,Buffer.from(priv)));
  w.saveWalletRec({address:addr,label:'old',publicKeyHex:pub,backedUp:true,saltB64,ivB64:Buffer.from(iv).toString('base64'),ctB64:Buffer.from(ct).toString('base64')});
  w.promptUnlock(addr); $('unlockPass').value='oldpass1'; await w.doUnlock();
  await new Promise(r=>setTimeout(r,800));
  const after=JSON.parse(w.localStorage.getItem('aw_wallet_'+addr)); log("legacy wallet unlocked:", w.eval('session&&session.address')===addr, "| upgraded to iter:", after.iter);
  // --- send form refuses a mistyped address BEFORE any network call
  const good=idx[0]; const typo=good.slice(0,-1)+(good.slice(-1)==='0'?'1':'0');
  let fetched=false; w.fetch=()=>{fetched=true; return Promise.reject(new Error('no network'))};
  $('sendToAddr').value=typo; $('sendAmount').value='1'; await w.sendArt(); log("typo address ->", $('sendMsg').textContent.slice(0,80), "| network call made:",fetched);
  log("page errors:", errors.length?errors:'none');
  process.exit(0);
})().catch(e=>{console.log("TEST ERROR",e.stack||e); process.exit(1)});
