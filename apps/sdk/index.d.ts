// Type declarations for artcoin-sdk.

/** An integer: Number, BigInt, or a decimal string. Amounts in ART are artoshi; token amounts are base units. */
export type Int = number | bigint | string;

/** An unsigned action, made by `actions.*`. */
export interface Action {
  tx_type: string;
  recipient: string;
  amount: number;
  memo: string;
}

/** The JSON body POST /tx/receive takes, plus the transaction hash. */
export interface SignedTransaction extends Action {
  sender: string;
  fee: number;
  nonce: number;
  timestamp: number;
  chain_id: string;
  signature: string;
  public_key: string;
  hash: string;
}

export interface SignedMessage {
  address: string;
  public_key: string;
  message: string;
  signature: string;
}

// ---- crypto ----
export function sha256Hex(hex: string): string;
export function sha256Utf8(text: string): string;
export function bytesToHex(b: Uint8Array): string;
export function hexToBytes(hex: string): Uint8Array;
export const NO_RESCUE: string;
export function rescueCommitment(entropyHex: string, account?: number): string;
export function deriveAddress(spendKeyHex: string): string;
export function isValidAddress(address: unknown): boolean;
export function publicKeyFromPrivate(privateKeyHex: string): string;
export function signText(privateKeyHex: string, text: string): string;
export function verifyText(publicKeyHex: string, text: string, signatureHex: string): boolean;
/** The node's transaction signature rule: first byte 0x30 = DER, otherwise raw r||s (low S). */
export function verifyNodeSignature(publicKeyHex: string, text: string, signatureHex: string): boolean;
export function entropyToMnemonic(entropyHex: string): string;
export function mnemonicToEntropy(phrase: string): string;
export function generateMnemonic(words?: 12 | 24): string;
/** m/44'/4280916'/account'/0/0 and the rescue commitment of m/8554'/4280916'/account' */
export function keysFromMnemonic(phrase: string, account?: number): { privateKey: string; rescue: string };
export function deriveKey(seed: Uint8Array, path: number[]): string;
export const COIN_TYPE: number;
/** The earlier ("v2") derivation. */
export function privateKeyFromEntropy(entropyHex: string, account?: number): string;

// ---- units ----
export const ARTOSHI: bigint;
export function toArtoshi(art: string | number | bigint): bigint;
export function fromArtoshi(artoshi: Int): string;

// ---- transactions ----
export const ZERO_ADDRESS: string;
export const FEE_PER_BYTE: number;
export const MIN_TX_FEE: number;
export function canonicalJson(value: unknown): string;
export function txSize(memo: string): number;
export function minFee(memo: string): number;
export function txHash(tx: Omit<SignedTransaction, 'signature' | 'public_key' | 'hash'>): string;
export function signTransaction(
  key: { address: string; privateKey: string; spendKey: string },
  tx: Action & { chain_id: string; nonce: Int; fee?: Int; timestamp?: Int },
): SignedTransaction;
export function verifyTransaction(tx: Omit<SignedTransaction, 'hash'>): boolean;
export function createdId(hash: string): string;

// ---- wallet ----
export class Wallet {
  constructor(privateKeyHex: string, rescueHex?: string);
  readonly privateKey: string;
  readonly publicKey: string;
  readonly spendKey: string;
  readonly address: string;
  static fromMnemonic(phrase: string, account?: number, options?: { scheme?: 'bip44' | 'v2' }): Wallet;
  static fromPrivateKey(hex: string): Wallet;
  static generate(words?: 12 | 24): { mnemonic: string; wallet: Wallet };
  signTransaction(tx: Action & { chain_id: string; nonce: Int; fee?: Int; timestamp?: Int }): SignedTransaction;
  signMessage(message: string): SignedMessage;
}
export function verifyMessage(m: SignedMessage): boolean;
export function messageText(message: string): string;
export function messageHash(message: string): string;

// ---- actions ----
export const VALIDATOR_BURN: number;
export const GOV_DEPOSIT: number;
export const MAX_BATCH_ITEMS: number;
export const MAX_FILLS_PER_ORDER: number;
export const MIN_TX_AMOUNT: number;
export const SUPPORTED_TX_TYPES: string[];
/** Actions that may carry an app fee (rules v11). */
export const APP_FEE_TYPES: string[];
/** Most an app fee may be, in artoshi (1,000 ART). */
export const APP_FEE_MAX: number;
/** Adds an app fee: `amount` artoshi to `to`, paid in the same transaction. */
export function withAppFee(action: Action, fee: { to: string; amount: Int }): Action;
export function artNamePrice(name: string, years?: number): number;
export function bareName(name: string): string;

type ItemRef = { collection: string; token: Int };
type Output = { to: string; amount: Int };

export interface Actions {
  transfer(to: string, amount: Int, memo?: string): Action;
  artMultisend(outputs: Output[]): Action;
  nftTransfer(to: string, nftId: string): Action;
  nftMerge(nftIds: string[], burn: Int): Action;
  validatorRegister(o: { burn: string[]; lock: string[]; name?: string }): Action;
  validatorSetName(name: string): Action;
  validatorExit(): Action;
  validatorCommission(bps: Int): Action;
  stake(validator: string, amount: Int): Action;
  unstake(validator: string, amount: Int): Action;
  claim(): Action;
  govProposeText(title: string, text?: string): Action;
  govProposeFeature(feature: 'shield' | 'spool', action: 'activate' | 'pause' | 'resume', title: string): Action;
  govVote(prop: string, choice: 'yes' | 'no' | 'veto'): Action;
  nameRegister(name: string, years?: number): Action;
  nameRenew(name: string, years?: number): Action;
  nameTransfer(name: string, to: string): Action;
  nameSetPrimary(name: string): Action;
  fairCreate(o: { name: string; symbol: string; decimals?: number; per_mint: Int; mints: Int; price?: Int; per_tx?: number;
    per_block?: number; per_address?: Int; start?: number; end?: number; uri?: string; premine?: Int; premine_unlock?: number;
    pool_tokens?: Int; pool_bps?: number }): Action;
  fairMint(o: { asset: string; qty?: number; price?: Int }): Action;
  fairClose(asset: string): Action;
  fairUnlock(asset: string): Action;
  tokenCreate(o: { name: string; symbol: string; decimals: number; supply: Int; mintable?: boolean; max_supply?: Int; uri?: string }): Action;
  tokenTransfer(asset: string, to: string, amount: Int): Action;
  tokenMint(asset: string, to: string, amount: Int): Action;
  tokenBurn(asset: string, amount: Int): Action;
  tokenMultisend(asset: string, outputs: Output[]): Action;
  collectionCreate(o: { name: string; symbol: string; max_supply?: number; royalty_bps?: number; mintable?: boolean; base_uri?: string; provenance?: string }): Action;
  itemMint(o: { collection: string; to: string; uri: string; sha256?: string }): Action;
  itemMintBatch(collection: string, items: { to: string; uri: string; sha256?: string }[]): Action;
  itemTransfer(collection: string, token: Int, to: string): Action;
  itemTransferBatch(items: (ItemRef & { to: string })[]): Action;
  itemBurn(collection: string, token: Int): Action;
  collectionSaleOpen(o: { collection: string; price: Int; start: number; end: number; per_address: number; per_tx: number; allowlist?: string }): Action;
  collectionSaleClose(collection: string): Action;
  publicMint(o: { collection: string; qty: number; price: Int; proof?: string[] }): Action;
  listingCreate(what: ItemRef | { asset: string; qty: Int } | { nft: string } | { name: string; expires?: number }, price: Int, expires?: number): Action;
  listingCancel(listing: string): Action;
  listingBuy(listing: string, price: Int): Action;
  auctionCreate(what: ItemRef | { nft: string } | { name: string }, o: { reserve: Int; duration: number; min_increment_bps: number }): Action;
  auctionBid(auction: string, amount: Int): Action;
  auctionSettle(auction: string): Action;
  auctionCancel(auction: string): Action;
  orderPlace(o: { asset: string; side: 'buy' | 'sell'; price: Int; qty: Int; expires?: number; tif?: string }, decimals?: number): Action;
  orderCancel(order: string): Action;
  poolCreate(o: { asset: string; token_amount: Int; art: Int }): Action;
  poolAdd(o: { asset: string; token_amount: Int; art: Int; min_lp?: Int }): Action;
  poolRemove(o: { asset: string; lp: Int; min_token?: Int; min_art?: Int }): Action;
  poolSwap(o: { asset: string; dir: 'buy' | 'sell'; amount_in: Int; min_out?: Int }): Action;
  msigCreate(owners: string[], threshold: number): Action;
  msigDeposit(msig: string, amount: Int, asset?: string): Action;
  msigPropose(msig: string, to: string, amount: Int, asset?: string): Action;
  msigApprove(proposal: string): Action;
  msigCancel(proposal: string): Action;
  lockCreate(o: { to: string; amount: Int; start: number; end: number; cliff?: number; asset?: string }): Action;
  lockClaim(lock: string): Action;
  htlcCreate(o: { to: string; amount: Int; hash: string; timeout: number; asset?: string }): Action;
  htlcClaim(htlc: string, preimage: string): Action;
  htlcRefund(htlc: string): Action;
}
export const actions: Actions;

/** client.actions: the same builders; these three read the price / decimals from the node. */
export interface ResolvingActions extends Omit<Actions, 'listingBuy' | 'publicMint' | 'orderPlace'> {
  listingBuy(listing: string): Promise<Action>;
  publicMint(o: { collection: string; qty: number; proof?: string[] }): Promise<Action>;
  orderPlace(o: { asset: string; side: 'buy' | 'sell'; price: Int; qty: Int; expires?: number; tif?: string }): Promise<Action>;
}

// ---- node client ----
export const CHAINS: { mainnet: string; testnet: string };
export const NODES: { mainnet: string; testnet: string };
export const MEMPOOL_PER_ADDRESS: number;
export class NodeError extends Error { status: number; body: unknown; }
export interface Sent { hash: string; id: string; message?: string }

export class ArtcoinClient {
  constructor(o?: { node?: string; network?: 'mainnet' | 'testnet' | 'custom'; chainId?: string; fetch?: typeof fetch });
  readonly node: string;
  readonly network: string;
  readonly actions: ResolvingActions;
  get(path: string): Promise<any>;
  post(path: string, body: unknown): Promise<any>;
  chainId(): Promise<string>;
  account(address: string): Promise<any>;
  balance(address: string): Promise<bigint>;
  nextNonce(address: string): Promise<number>;
  stats(): Promise<any>;
  fee(): Promise<any>;
  block(height: number): Promise<any>;
  transaction(hash: string): Promise<any | null>;
  assetsOf(address: string): Promise<any>;
  token(id: string): Promise<any>;
  fair(id: string): Promise<any>;
  fairs(o?: { status?: 'live' | 'not started' | 'ended' | 'done' | 'all'; sort?: 'progress' | 'newest' | 'minters'; limit?: number; offset?: number }): Promise<any>;
  collection(id: string): Promise<any>;
  item(collection: string, n: number): Promise<any>;
  listing(id: string): Promise<any>;
  pool(asset: string): Promise<any>;
  validators(): Promise<any>;
  params(): Promise<any>;
  resolveName(name: string): Promise<string | null>;
  primaryName(address: string): Promise<string | null>;
  submit(signed: SignedTransaction): Promise<Sent>;
  send(wallet: Wallet, action: Action | Promise<Action>, opts?: { fee?: Int; nonce?: Int }): Promise<Sent>;
  sendMany(wallet: Wallet, actions: (Action | Promise<Action>)[], opts?: { fee?: Int }): Promise<Sent[]>;
  waitFor(hash: string, o?: { confirmations?: number; timeout?: number; interval?: number }): Promise<any>;
  /** InstantLock status of an unmined transaction. */
  instantStatus(hash: string): Promise<{ locked: boolean; weight_pct: number; validators: number; ilocks: any[] }>;
  /** Resolves when validators locked the payment (instant: true) or it was mined (instant: false); rejects after timeout. */
  waitInstant(hash: string, o?: { timeout?: number; interval?: number }): Promise<{ instant: boolean; block?: number; weight_pct?: number; validators?: number }>;
}

// ---- wallet extension (window.artcoin) ----
export interface ArtcoinProvider {
  isArtcoin: true;
  version: string;
  request(args: { method: string; params?: unknown }): Promise<any>;
  on(event: 'accountsChanged' | 'chainChanged' | 'disconnect', fn: (data: any) => void): ArtcoinProvider;
  removeListener(event: string, fn: (data: any) => void): ArtcoinProvider;
}
export interface WalletSession {
  provider: ArtcoinProvider;
  address: string | null;
  chainId: string | null;
  network: string | null;
  send(action: Action | Promise<Action>, o?: { fee?: Int }): Promise<{ hash: string; id: string; nonce: number }>;
  signMessage(message: string): Promise<SignedMessage>;
  disconnect(): Promise<boolean>;
  on(event: 'accountsChanged' | 'chainChanged' | 'disconnect', fn: (data: any) => void): WalletSession;
}
export function getProvider(o?: { timeout?: number }): Promise<ArtcoinProvider | null>;
export function connect(o?: { timeout?: number; expectChainId?: string }): Promise<WalletSession>;

declare global {
  interface Window { artcoin?: ArtcoinProvider }
}
