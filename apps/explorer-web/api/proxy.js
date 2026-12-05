// Forwards every API call to the public testnet node, so the explorer and wallet pages and the API share one HTTPS
// origin (a browser refuses plain-HTTP calls from an HTTPS page). Change NODE to use another node.
const NODE = process.env.ARTCOIN_NODE || "http://149.28.21.138";

module.exports = async function handler(req, res) {
  try {
    const url = new URL(req.url, "http://x");
    const path = url.searchParams.get("p") || "";
    url.searchParams.delete("p");
    if (path.startsWith("node/")) { res.statusCode = 403; return res.end("forbidden"); }
    const qs = url.searchParams.toString();
    const target = `${NODE}/${path}${qs ? "?" + qs : ""}`;
    let body;
    if (req.method !== "GET" && req.method !== "HEAD") {
      const chunks = [];
      for await (const c of req) chunks.push(c);
      body = Buffer.concat(chunks);
      if (body.length > 3 * 1024 * 1024) { res.statusCode = 413; return res.end("too large"); }
    }
    const r = await fetch(target, {
      method: req.method,
      headers: { "content-type": req.headers["content-type"] || "application/json" },
      body,
    });
    res.statusCode = r.status;
    res.setHeader("content-type", r.headers.get("content-type") || "application/json");
    res.setHeader("cache-control", "no-store");
    res.end(Buffer.from(await r.arrayBuffer()));
  } catch (e) {
    res.statusCode = 502;
    res.setHeader("content-type", "application/json");
    res.end(JSON.stringify({ error: "node unreachable", detail: String(e && e.message || e) }));
  }
};
