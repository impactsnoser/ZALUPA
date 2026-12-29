import { createReadStream } from "node:fs";
import { stat } from "node:fs/promises";
import { createServer } from "node:http";
import { request as httpsRequest } from "node:https";
import { request as httpRequest } from "node:http";
import { extname, resolve, sep } from "node:path";
import { fileURLToPath } from "node:url";

const ROOT = resolve(fileURLToPath(new URL("./dist/", import.meta.url)));
const BACKEND_RAW =
  process.env.API_PROXY_TARGET ||
  process.env.BACKEND_URL ||
  "https://zalupa-production-8e1dec14.up.railway.app";
let BACKEND;
try {
  BACKEND = new URL(BACKEND_RAW);
} catch {
  throw new Error("API_PROXY_TARGET/BACKEND_URL must be a valid http(s) URL");
}
if (BACKEND.protocol !== "https:" && BACKEND.protocol !== "http:") {
  throw new Error("API_PROXY_TARGET/BACKEND_URL must use http or https");
}

const PORT = Number(process.env.PORT || 8443);
// Railway requires binding 0.0.0.0; override HOST=127.0.0.1 for local-only.
const HOST = process.env.HOST || "0.0.0.0";
const MAX_BODY_BYTES = 2_000_000;
const ALLOWED_PROXY_METHODS = new Set(["GET", "HEAD", "POST", "DELETE", "OPTIONS"]);

const CONTENT_TYPES = {
  ".avif": "image/avif",
  ".css": "text/css; charset=utf-8",
  ".gif": "image/gif",
  ".html": "text/html; charset=utf-8",
  ".ico": "image/x-icon",
  ".jpeg": "image/jpeg",
  ".jpg": "image/jpeg",
  ".js": "text/javascript; charset=utf-8",
  ".json": "application/json; charset=utf-8",
  ".mp3": "audio/mpeg",
  ".png": "image/png",
  ".svg": "image/svg+xml",
  ".txt": "text/plain; charset=utf-8",
  ".webp": "image/webp",
  ".woff2": "font/woff2",
};

const CONTENT_SECURITY_POLICY = [
  "default-src 'self'",
  "script-src 'self' https://telegram.org",
  "style-src 'self' 'unsafe-inline'",
  "img-src 'self' data: blob: https:",
  "font-src 'self' data:",
  "connect-src 'self' https: wss:",
  "frame-src https://web.telegram.org https://*.telegram.org",
  "frame-ancestors https://web.telegram.org https://*.telegram.org",
  "base-uri 'self'",
  "form-action 'self'",
  "object-src 'none'",
].join("; ");

function applySecurityHeaders(req, res) {
  res.setHeader("Content-Security-Policy", CONTENT_SECURITY_POLICY);
  res.setHeader("X-Content-Type-Options", "nosniff");
  res.setHeader("Referrer-Policy", "no-referrer");
  res.setHeader("Permissions-Policy", "camera=(), microphone=(), geolocation=()");
  res.setHeader("X-Permitted-Cross-Domain-Policies", "none");
  const forwardedProto = String(req.headers["x-forwarded-proto"] || "")
    .split(",")[0]
    .trim();
  if (forwardedProto === "https") {
    res.setHeader(
      "Strict-Transport-Security",
      "max-age=31536000; includeSubDomains",
    );
  }
}

function proxyApi(req, res) {
  applySecurityHeaders(req, res);
  if (!ALLOWED_PROXY_METHODS.has(req.method || "")) {
    res.writeHead(405, { allow: [...ALLOWED_PROXY_METHODS].join(", ") });
    res.end("Method not allowed");
    return;
  }

  const declaredLength = Number(req.headers["content-length"] || 0);
  if (Number.isFinite(declaredLength) && declaredLength > MAX_BODY_BYTES) {
    res.writeHead(413, { "content-type": "application/json; charset=utf-8" });
    res.end(JSON.stringify({ detail: "Payload too large" }));
    return;
  }

  const headers = { ...req.headers, host: BACKEND.host };
  const target = new URL(req.url || "/api", BACKEND);
  const requestFn = target.protocol === "https:" ? httpsRequest : httpRequest;
  let aborted = false;
  let receivedBytes = 0;
  const upstream = requestFn(
    target,
    { method: req.method, headers },
    (upstreamResponse) => {
      res.writeHead(upstreamResponse.statusCode || 502, upstreamResponse.headers);
      upstreamResponse.pipe(res);
    },
  );
  req.on("data", (chunk) => {
    if (aborted) return;
    receivedBytes += chunk?.length || 0;
    if (receivedBytes > MAX_BODY_BYTES) {
      aborted = true;
      req.destroy();
      upstream.destroy();
      if (!res.headersSent) {
        res.writeHead(413, { "content-type": "application/json; charset=utf-8" });
        res.end(JSON.stringify({ detail: "Payload too large" }));
      }
    }
  });

  upstream.on("error", (error) => {
    if (aborted) return;
    console.error("API proxy error:", error.message);
    if (!res.headersSent) {
      res.writeHead(502, { "content-type": "application/json; charset=utf-8" });
      res.end(JSON.stringify({ detail: "Backend API is temporarily unavailable" }));
    } else {
      res.destroy(error);
    }
  });
  req.pipe(upstream);
}

async function serveFile(req, res, pathname) {
  applySecurityHeaders(req, res);
  let decoded;
  try {
    decoded = decodeURIComponent(pathname);
  } catch {
    res.writeHead(400).end("Bad request");
    return;
  }

  const relative = decoded.replace(/^\/+/, "");
  let file = resolve(ROOT, relative || "index.html");
  if (file !== ROOT && !file.startsWith(ROOT + sep)) {
    res.writeHead(403).end("Forbidden");
    return;
  }

  try {
    const info = await stat(file);
    if (info.isDirectory()) file = resolve(file, "index.html");
    await stat(file);
  } catch {
    // Client-side routes fall back to the app shell; missing asset URLs stay 404.
    if (extname(file)) {
      res.writeHead(404).end("Not found");
      return;
    }
    file = resolve(ROOT, "index.html");
  }

  const cache = file.endsWith("index.html")
    ? "no-store, no-cache, must-revalidate"
    : "public, max-age=31536000, immutable";
  res.writeHead(200, {
    "content-type": CONTENT_TYPES[extname(file).toLowerCase()] || "application/octet-stream",
    "cache-control": cache,
  });
  if (req.method === "HEAD") {
    res.end();
    return;
  }
  createReadStream(file).pipe(res);
}

const server = createServer((req, res) => {
  const pathname = new URL(req.url || "/", "http://localhost").pathname;
  if (pathname === "/api" || pathname.startsWith("/api/")) {
    proxyApi(req, res);
    return;
  }
  if (req.method !== "GET" && req.method !== "HEAD") {
    applySecurityHeaders(req, res);
    res.writeHead(405, { allow: "GET, HEAD" }).end("Method not allowed");
    return;
  }
  void serveFile(req, res, pathname).catch((error) => {
    console.error("Static file error:", error.message);
    if (!res.headersSent) {
      applySecurityHeaders(req, res);
      res.writeHead(500).end("Internal server error");
    }
  });
});

server.listen(PORT, HOST, () => {
  console.log(`PresentKlein frontend and API proxy listening on ${HOST}:${PORT}`);
});
