# Explorer website (Vercel)

`./build.sh` assembles `public/`: the explorer (`/`), live explorer (`/live`), web wallet (`/wallet`) and the network
dashboard (`/network`). `api/proxy.js` forwards every other path to a public node over one HTTPS origin, so the pages
need no CORS and a browser never calls plain HTTP. Point it at another node with the `ARTCOIN_NODE` environment
variable in Vercel (default `http://149.28.21.138`).

- `network.src.html` + `landmask.json` (1.5° land grid) + `centroids.json` (country centres) → `network.html`.
- The map needs a node with `/network/map` and, for countries, `pip install geoip2fast` on that node.
