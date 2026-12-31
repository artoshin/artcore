// dApp side of the ArtCoin Wallet extension (window.artcoin). The page never sees a key: every transaction and
// message is shown to the user in the wallet and signed there.
import { verifyMessage } from './wallet.js';

/** Resolves to window.artcoin once the extension has injected it, or null after `timeout` ms. */
export function getProvider({ timeout = 3000 } = {}) {
  if (typeof window === 'undefined') return Promise.resolve(null);
  if (window.artcoin) return Promise.resolve(window.artcoin);
  return new Promise((resolve) => {
    const done = () => { clearTimeout(t); window.removeEventListener('artcoin#initialized', done); resolve(window.artcoin || null); };
    const t = setTimeout(done, timeout);
    window.addEventListener('artcoin#initialized', done, { once: true });
  });
}

/**
 * Ask the user to connect. Resolves to a session object:
 *   address, chainId, network
 *   send(action, {fee})      -> {hash, id}   (action from `actions.*`)
 *   signMessage(text)        -> {address, public_key, message, signature}  (check with verifyMessage)
 *   disconnect()
 *   on(event, fn)            accountsChanged | chainChanged | disconnect
 */
export async function connect({ timeout, expectChainId } = {}) {
  const p = await getProvider({ timeout });
  if (!p) throw new Error('ArtCoin Wallet extension not found');
  const [address] = await p.request({ method: 'art_requestAccounts' });
  const { network, chainId } = await p.request({ method: 'art_network' });
  if (expectChainId && chainId !== expectChainId) throw new Error(`The wallet is on ${network} (${chainId}), this app needs ${expectChainId}`);
  const s = {
    provider: p, address, chainId, network,
    async send(action, { fee } = {}) {
      const a = await action;
      return p.request({ method: 'art_sendTransaction', params: { tx_type: a.tx_type, recipient: a.recipient, amount: a.amount, memo: a.memo, fee } });
    },
    async signMessage(message) {
      const r = await p.request({ method: 'art_signMessage', params: { message: String(message) } });
      if (!verifyMessage(r)) throw new Error('The wallet returned a signature that does not verify');
      return r;
    },
    disconnect: () => p.request({ method: 'wallet_disconnect' }),
    on(ev, fn) { p.on(ev, fn); return s; },
  };
  p.on('accountsChanged', (a) => { s.address = a[0] || null; });
  p.on('chainChanged', (c) => { s.chainId = c; });
  return s;
}
