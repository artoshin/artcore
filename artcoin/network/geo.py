"""Coarse, privacy-preserving network map: which COUNTRIES the nodes, miners and validators talking to this node are in.

Nothing here stores or returns an IP address. A client is remembered for one hour by a salted hash of its IP, only to count
it once; the reply holds per-country counts and the country's centre point. The country comes from the optional offline
`geoip2fast` package (in requirements; ARTCOIN_NO_GEO=1 turns it off); without it /network/map answers {"geo": false} and the
counts only. Nodes also tell each other the countries of their own peers (P2P "peercc": country codes only), which gives the
map its country-to-country edges."""
import hashlib, ipaddress, os, threading, time

CENTROIDS = {"AD":[42.5,1.5],"AE":[24,54],"AF":[33,65],"AG":[17.1,-61.8],"AI":[18.2,-63.2],"AL":[41,20],"AM":[40,45],"AO":[-12.5,18.5],"AR":[-34,-64],"AS":[-14.3,-170],"AT":[47.3,13.3],"AU":[-27,133],"AW":[12.5,-70.0],"AZ":[40.5,47.5],"BA":[44,18],"BB":[13.2,-59.5],"BD":[24,90],"BE":[50.8,4],"BF":[13,-2],"BG":[43,25],"BH":[26,50.5],"BI":[-3.5,30],"BJ":[9.5,2.2],"BM":[32.3,-64.8],"BN":[4.5,114.7],"BO":[-17,-65],"BR":[-10,-55],"BS":[24.2,-76],"BT":[27.5,90.5],"BW":[-22,24],"BY":[53,28],"BZ":[17.2,-88.8],"CA":[60,-95],"CC":[-12.5,96.8],"CD":[0,25],"CF":[7,21],"CG":[-1,15],"CH":[47,8],"CI":[8,-5],"CK":[-21.2,-159.8],"CL":[-30,-71],"CM":[6,12],"CN":[35,105],"CO":[4,-72],"CR":[10,-84],"CS":[44.0,21.0],"CU":[21.5,-80],"CV":[16,-24],"CX":[-10.5,105.7],"CY":[35,33],"CZ":[49.8,15.5],"DE":[51,9],"DJ":[11.5,43],"DK":[56,10],"DM":[15.4,-61.3],"DO":[19,-70.7],"DZ":[28,3],"EC":[-2,-77.5],"EE":[59,26],"EG":[27,30],"EH":[24.5,-13],"ER":[15,39],"ES":[40,-4],"ET":[8,38],"FI":[64,26],"FJ":[-18,175],"FK":[-51.8,-59],"FM":[6.9,158.2],"FO":[62,-7],"FR":[46,2],"GA":[-1,11.8],"GB":[54,-2],"GD":[12.1,-61.7],"GE":[42,43.5],"GF":[4,-53],"GG":[49.5,-2.6],"GH":[8,-2],"GI":[36.1,-5.3],"GL":[72,-40],"GM":[13.5,-16.6],"GN":[11,-10],"GP":[16.2,-61.6],"GQ":[2,10],"GR":[39,22],"GS":[-54.5,-37],"GT":[15.5,-90.2],"GU":[13.5,144.8],"GW":[12,-15],"GY":[5,-59],"HK":[22.2,114.2],"HM":[-53.1,72.5],"HN":[15,-86.5],"HR":[45.2,15.5],"HT":[19,-72.4],"HU":[47,20],"ID":[-5,120],"IE":[53,-8],"IL":[31.5,34.8],"IM":[54.2,-4.5],"IN":[20,77],"IO":[-6,71.5],"IQ":[33,44],"IR":[32,53],"IS":[65,-18],"IT":[42.8,12.8],"JE":[49.2,-2.2],"JM":[18.0,-76.8],"JO":[31,36],"JP":[36,138],"KE":[1,38],"KG":[41,75],"KH":[13,105],"KI":[1.4,173],"KM":[-12.2,44.2],"KN":[17.3,-62.8],"KP":[40,127],"KR":[37,127.5],"KW":[29.5,45.8],"KY":[19.5,-80.5],"KZ":[48,68],"LA":[18,105],"LB":[33.8,35.8],"LC":[13.9,-61.0],"LI":[47.3,9.5],"LK":[7,81],"LR":[6.5,-9.5],"LS":[-29.5,28.5],"LT":[56,24],"LU":[49.8,6.2],"LV":[57,25],"LY":[25,17],"MA":[32,-5],"MC":[43.7,7.4],"MD":[47,29],"ME":[42.7,19.4],"MG":[-20,47],"MH":[9,168],"MK":[41.8,22],"ML":[17,-4],"MM":[19.8,96.1],"MN":[46,105],"MO":[22.2,113.5],"MP":[15.2,145.8],"MQ":[14.7,-61],"MR":[20,-12],"MS":[16.8,-62.2],"MT":[35.8,14.6],"MU":[-20.3,57.5],"MV":[3.2,73],"MW":[-13.5,34],"MX":[23,-102],"MY":[2.5,112.5],"MZ":[-18.2,35],"NA":[-22,17],"NC":[-21.5,165.5],"NE":[16,8],"NF":[-29.0,167.9],"NG":[10,8],"NI":[13,-85],"NL":[52.5,5.8],"NO":[62,10],"NP":[28,84],"NR":[-0.5,166.9],"NU":[-19.0,-169.9],"NZ":[-41,174],"OM":[21,57],"PA":[9,-80],"PE":[-10,-76],"PF":[-15,-140],"PG":[-6,147],"PH":[13,122],"PK":[30,70],"PL":[52,20],"PM":[46.8,-56.3],"PN":[-25.1,-130.1],"PR":[18.2,-66.5],"PS":[31.9,35.2],"PT":[39.5,-8],"PW":[7.5,134.5],"PY":[-23,-58],"QA":[25.5,51.2],"RE":[-21.1,55.5],"RO":[46,25],"RS":[44.0,21.0],"RU":[60,100],"RW":[-2,30],"SA":[25,45],"SB":[-8,159],"SC":[-4.6,55.7],"SD":[15,30],"SE":[62,15],"SG":[1.4,103.8],"SH":[-15.9,-5.7],"SI":[46.1,14.8],"SJ":[78,20],"SK":[48.7,19.5],"SL":[8.5,-11.5],"SM":[43.8,12.4],"SN":[14,-14],"SO":[10,49],"SR":[4,-56],"SS":[7,30],"ST":[1,7],"SV":[13.8,-88.9],"SY":[35,38],"SZ":[-26.5,31.5],"TD":[15,19],"TF":[-49.2,69.2],"TG":[8,1.2],"TH":[15,100],"TJ":[39,71],"TK":[-9,-172],"TL":[-8.8,125.9],"TM":[40,60],"TN":[34,9],"TO":[-20,-175],"TR":[39,35],"TT":[11,-61],"TV":[-8,178],"TW":[23.5,121],"TZ":[-6,35],"UA":[49,32],"UG":[1,32],"US":[38,-97],"UY":[-33,-56],"UZ":[41,64],"VA":[41.9,12.5],"VC":[13.2,-61.2],"VE":[8,-66],"VN":[16.2,107.8],"VU":[-16,167],"WF":[-13.3,-176.2],"WS":[-13.6,-172.3],"YE":[15,48],"YT":[-12.8,45.2],"ZA":[-29,24],"ZM":[-15,30],"ZW":[-20,30]}

_WINDOW = 3600            # a miner / validator counts as connected for one hour after its last request
_MAX_CLIENTS = 20000
# Published only when there are enough of them: with a handful of participants a country is a person.
MIN_COUNTRIES, MIN_PARTICIPANTS, MIN_PER_COUNTRY = 5, 20, 3


def public_view(snap, key=""):
    """What /network/map answers: `snap` as it is when enough countries and participants are on it, or when the caller has the
    operator's key (ARTCOIN_MAP_KEY); otherwise only {"few": true}. A country counts, and is named, from MIN_PER_COUNTRY on."""
    import hmac
    mine = os.environ.get("ARTCOIN_MAP_KEY", "")
    n = lambda c: c["nodes"] + c["miners"] + c["validators"]
    known = [c for c in snap["countries"] if c["cc"] in CENTROIDS and n(c) >= MIN_PER_COUNTRY]
    enough = len(known) >= MIN_COUNTRIES and sum(snap["totals"].values()) >= MIN_PARTICIPANTS
    if len(mine) >= 16 and hmac.compare_digest(mine.encode(), str(key).encode()):
        return {**snap, "few": False, "private": not enough}
    if enough:                                                  # a country with one or two of them stays out of the list
        shown = {c["cc"] for c in known}
        return {**snap, "few": False, "countries": known,
                "edges": [e for e in snap.get("edges", []) if e.get("a") in shown and e.get("b") in shown]}
    return {"geo": snap["geo"], "few": True, "countries": [], "edges": []}


class GeoTracker:
    def __init__(self, lookup=None):
        self._salt = os.urandom(16)
        self._lock = threading.Lock()
        self._seen = {"miner": {}, "validator": {}}          # role -> {ip_hash: (cc, last_seen)}
        self._cache = {}
        self._lookup = lookup
        if self._lookup is None and os.environ.get("ARTCOIN_NO_GEO", "").lower() in ("1", "true", "yes"):
            self._lookup = False
        if self._lookup is None:
            try:
                from geoip2fast import GeoIP2Fast            # optional, offline database bundled in the package
                g = GeoIP2Fast(verbose=False)
                self._lookup = lambda ip: (g.lookup(ip).country_code or None)
            except Exception:
                self._lookup = False

    @property
    def enabled(self):
        return bool(self._lookup)

    def country(self, ip):
        """ISO country code, "LOCAL" for private / loopback addresses, None when unknown."""
        try:
            a = ipaddress.ip_address(str(ip).strip("[]"))
        except ValueError:
            return None
        if a.is_private or a.is_loopback or a.is_link_local:
            return "LOCAL"
        if not self._lookup:
            return None
        if ip not in self._cache:
            if len(self._cache) > _MAX_CLIENTS:
                self._cache.clear()
            try:
                cc = self._lookup(str(a))
            except Exception:
                cc = None
            self._cache[ip] = cc if cc and len(cc) == 2 and cc.upper() in CENTROIDS else None
        return self._cache[ip]

    def seen(self, role, ip):
        if role not in self._seen or not ip:
            return
        h = hashlib.sha256(self._salt + str(ip).encode()).hexdigest()[:20]
        cc = self.country(ip)
        now = time.time()
        with self._lock:
            d = self._seen[role]
            if len(d) > _MAX_CLIENTS:
                for k in [k for k, (_, t) in d.items() if now - t > _WINDOW]:
                    d.pop(k, None)
            d[h] = (cc, now)

    def snapshot(self, peer_ips=()):
        """{"geo": bool, "countries": [{cc, lat, lon, nodes, miners, validators}], "totals": {...}}"""
        now = time.time()
        rows = {}
        def add(cc, key):
            cc = cc or "??"
            r = rows.setdefault(cc, {"cc": cc, "nodes": 0, "miners": 0, "validators": 0})
            r[key] += 1
        for ip in peer_ips:
            add(self.country(ip), "nodes")
        with self._lock:
            for role, key in (("miner", "miners"), ("validator", "validators")):
                for cc, t in self._seen[role].values():
                    if now - t <= _WINDOW:
                        add(cc, key)
        out = []
        for r in rows.values():
            ll = CENTROIDS.get(r["cc"])
            if ll:
                r["lat"], r["lon"] = ll
            out.append(r)
        out.sort(key=lambda r: -(r["nodes"] + r["miners"] + r["validators"]))
        tot = {k: sum(r[k] for r in out) for k in ("nodes", "miners", "validators")}
        return {"geo": self.enabled, "window_s": _WINDOW, "countries": out, "totals": tot,
                "self": os.environ.get("ARTCOIN_GEO_SELF", "").upper() or None}
