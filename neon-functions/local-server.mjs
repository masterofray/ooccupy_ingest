/*
__________________________________________
author     = "Aryanto"
copyright  = "Copyright 2026, Masterofray/OOccupy"
credits    = ["aryanto"]
version    = "1.2.1"
email      = "aryanto.dandan@gmail.com"
status     = "Development"
created    = "2026-12-07"
modified   = "2026-12-07"
__________________________________________
*/


import { execSync } from "node:child_process";
import fs from "node:fs";
import http from "node:http";
import path from "node:path";
import { Readable } from "node:stream";
import { fileURLToPath, pathToFileURL } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const compiledEntry = path.join(__dirname, ".local-server", "src", "index.js");

// Auto-compile TypeScript into .local-server/ if not already built.
if (!fs.existsSync(compiledEntry)) {
  console.log("Compiled handler not found; running tsc into .local-server/...");
  execSync("npx tsc --noEmit false --outDir .local-server", {
    cwd: __dirname,
    stdio: "inherit",
  });
}

const { default: handler } = await import(pathToFileURL(compiledEntry).href);

const PORT = Number(process.env.LOCAL_NEON_PORT || 8787);
const HOST = "127.0.0.1";

const server = http.createServer(async (req, res) => {
  try {
    const url = `http://${HOST}:${PORT}${req.url || "/"}`;
    const headers = new Headers();
    for (const [key, value] of Object.entries(req.headers)) {
      if (Array.isArray(value)) {
        for (const item of value) headers.append(key, item);
      } else if (typeof value === "string") {
        headers.set(key, value);
      }
    }

    const hasBody = req.method !== "GET" && req.method !== "HEAD";
    const init = {
      method: req.method,
      headers,
      ...(hasBody ? { body: Readable.toWeb(req), duplex: "half" } : {}),
    };

    const webReq = new Request(url, init);
    const webRes = await handler.fetch(webReq);

    res.statusCode = webRes.status;
    webRes.headers.forEach((value, key) => {
      res.setHeader(key, value);
    });

    const buf = Buffer.from(await webRes.arrayBuffer());
    res.end(buf);
  } catch (err) {
    console.error("Local Neon bridge error:", err);
    res.statusCode = 500;
    res.setHeader("content-type", "application/json; charset=utf-8");
    res.end(JSON.stringify({ error: "Local Neon bridge internal error" }));
  }
});

server.listen(PORT, HOST, () => {
  console.log(`Local Neon Function server listening on http://${HOST}:${PORT}/`);
});