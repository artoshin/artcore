import sys,json,random,os
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..'))
from artcoin.core.models import Transaction
from artcoin.core.security import is_valid_address
from artcoin.wallet.wallet import Wallet
rnd=random.Random(7)
cases={"tx":[],"wallets":[],"addr":[]}
for i in range(150):
    w=Wallet("t")
    tx=Transaction(sender=w.address,recipient=Wallet("r").address if i%5 else "0"*64,amount=rnd.randrange(0,2*10**15),fee=rnd.randrange(1000,10**7),
        nonce=rnd.randrange(1,10**6),timestamp=rnd.randrange(1_700_000_000,1_800_000_000),tx_type=rnd.choice(["transfer","stake","unstake","claim","nft_transfer","gov_vote"]),
        memo=rnd.choice(["","hello","привет ₳ 🎨",'{"amount":5,"validator":"x"}',"a\"b\\c\n"]),chain_id=os.urandom(8).hex())
    cases["tx"].append({"f":{k:getattr(tx,k) for k in("sender","recipient","amount","fee","nonce","timestamp","tx_type","memo","chain_id")},"hash":tx.tx_hash()})
for i in range(40):
    ent=os.urandom(16); w=Wallet("w",_entropy=ent)
    cases["wallets"].append({"entropy":ent.hex(),"seed":w.seed_phrase,"priv":w.private_key_hex,"pub":w.public_key_hex,"addr":w.address})
for i in range(20):      # 24-word seeds (256-bit entropy)
    ent=os.urandom(32); w=Wallet("w",_entropy=ent)
    cases["wallets"].append({"entropy":ent.hex(),"seed":w.seed_phrase,"priv":w.private_key_hex,"pub":w.public_key_hex,"addr":w.address})
from artcoin.core import rescue
cases["rescue"]=[]
for i in range(12):      # rescue commitments for further accounts of a seed
    ent=os.urandom(16 if i%2 else 32); acct=rnd.choice([0,1,2,7,1000,2**31-1])
    cases["rescue"].append({"entropy":ent.hex(),"account":acct,"commitment":rescue.commitment(ent,acct).hex()})
g=Wallet("g").address
bad=[g[:-1]+("0" if g[-1]!="0" else "1"),"hello","ART1"+"0"*72,"0"*64,g.upper(),g+"0",g[:-2]]
for a in [g]+bad: cases["addr"].append({"a":a,"valid":is_valid_address(a)})
from artcoin.core.poaw import hash_to_grid
import hashlib
cases["grids"]=[{"h":h,"grid":hash_to_grid(h)} for h in [hashlib.sha256(b"g%d"%i).hexdigest() for i in range(120)]+["", "ab", "0"*64, "f"*64, "1ca3d6ff2f350e091221ff1d8b684fff64279fdbf0f2528d7fbe0da39f3b5b77"]]
json.dump(cases,open(sys.argv[1],"w"))
print(len(cases["tx"]),"tx",len(cases["wallets"]),"wallets",len(cases["addr"]),"addr")
