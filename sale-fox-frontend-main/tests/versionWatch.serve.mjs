// Local QA server for the version watcher: serves a build folder and a fake /api/build-info whose "frontend"
// can be switched, so a "deploy" can be simulated without touching any backend.
//   node tests/versionWatch.serve.mjs <buildDir> [port]
//   POST /__set?frontend=index-NEW.js   -> build-info now reports that bundle
//   POST /__down?ms=4000                -> build-info fails for that long (backend restart)
// All other /api/* calls get an empty 200 JSON so the page renders.
import { createServer } from "node:http";
import { readFile } from "node:fs/promises";
import { extname, join, normalize } from "node:path";

const root = process.argv[2];
const port = Number(process.argv[3] || 5199);
if (!root) { console.error("usage: node tests/versionWatch.serve.mjs <buildDir> [port]"); process.exit(2); }

let frontend = null; // null = report the bundle that index.html loads
let downUntil = 0;
const types = { ".html": "text/html", ".js": "text/javascript", ".css": "text/css", ".svg": "image/svg+xml" };

createServer(async (req, res) => {
  const url = new URL(req.url, `http://127.0.0.1:${port}`);
  if (url.pathname === "/__set") { frontend = url.searchParams.get("frontend"); res.end(`frontend=${frontend}\n`); return; }
  if (url.pathname === "/__down") { downUntil = Date.now() + Number(url.searchParams.get("ms") || 4000); res.end("down\n"); return; }
  if (url.pathname === "/api/build-info") {
    console.log(new Date().toISOString(), "build-info", Date.now() < downUntil ? "DOWN" : frontend || "(page bundle)");
    if (Date.now() < downUntil) { req.socket.destroy(); return; }
    const html = await readFile(join(root, "index.html"), "utf8");
    const own = html.match(/assets\/(index-[\w-]+\.js)/)?.[1];
    const f = frontend || own;
    res.setHeader("Content-Type", "application/json");
    res.end(JSON.stringify({ backend_started: "qa", frontend: f, version: `${f}|qa` }));
    return;
  }
  if (url.pathname.startsWith("/api/")) { res.setHeader("Content-Type", "application/json"); res.end("{}"); return; }
  const path = normalize(url.pathname === "/" ? "/index.html" : url.pathname).replace(/^(\.\.[/\\])+/, "");
  try {
    const body = await readFile(join(root, path));
    if (path.endsWith("index.html")) console.log(new Date().toISOString(), "PAGE LOAD", url.search);
    res.setHeader("Content-Type", types[extname(path)] || "application/octet-stream");
    res.end(body);
  } catch {
    res.statusCode = 404; res.end("not found");
  }
}).listen(port, "127.0.0.1", () => console.log(`serving ${root} on http://127.0.0.1:${port}`));
