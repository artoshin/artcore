"""Cut the DOM-free crypto core (hash, sign, address, BIP39, KDF) out of the wallet
HTML so it can be tested in plain node against the Python reference."""
import sys


def extract(html_path: str, out_path: str) -> None:
    html = open(html_path, encoding="utf-8").read()
    a = html.index("function hexToBytes"); b = html.index("function showMsg")
    c = html.index("function deriveAddress"); d = html.index("// ---------- AES-GCM local encryption")
    e = html.index("// ---------- UI helpers ----------")
    core = html[a:b] + "\n" + html[c:d] + "\n" + html[d:e]
    exports = ("hexToBytes,bytesToHex,sha256Hex,deriveAddress,txHash,signMessage,pubKeyFromPriv,calcMinFee,"
               "isValidAddress,entropyToMnemonic,mnemonicToEntropy,privFromEntropy,packSecret,parseSecret,"
               "encryptSecret,decryptSecret,deriveAesKey,KDF_ITER,KDF_ITER_LEGACY,EC,artToArtoshi,hashToGrid,sha256Utf8,"
               "rescueCommitment,NO_RESCUE_HEX,phraseWallet,hdDerive")
    open(out_path, "w").write("const EC = new elliptic.ec('secp256k1');\n"
                              "const FEE_PER_BYTE = 10, MIN_TX_FEE = 1000;\n" + core +
                              "\nmodule.exports={" + exports + "};\n")


if __name__ == "__main__":
    extract(sys.argv[1], sys.argv[2])
