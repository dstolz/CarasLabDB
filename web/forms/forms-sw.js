/* Caras Lab session forms: the service worker (design_docs/forms.md §7).
 *
 * It keeps a copy of the page -- forms.html, forms.js and forms.css, nothing
 * else -- so that the page opens while the forms server cannot be reached.
 * Entries made then go to the page's outbox, as always; this worker sends
 * nothing and stores no data.
 *
 * - The copy is one version of the page, in a cache of its own
 *   ("caraslab-forms-page-<version>"). The server writes the version and the
 *   SHA-256 of each file into MANIFEST below when it serves this script, so a
 *   change to any file changes this script, and the browser installs it
 *   again. Installing fetches every file afresh and keeps it only when its
 *   bytes have the hash the manifest gives: a copy is complete and of one
 *   version, or it is not kept. The older copies are deleted when the new
 *   one takes over.
 * - The page is taken from the server whenever it answers (in 5 seconds,
 *   and not with a proxy's 5xx error); only then from the copy. A page taken
 *   from the copy takes its script and style from the same copy.
 * - Only GET requests for those three files are answered here. Every other
 *   request -- api/ above all -- is not touched, so no answer that carries
 *   data or a session is ever kept. Of a kept file only the headers that
 *   describe it are kept (its type, its Content-Security-Policy and the
 *   other security headers, its date), never one that could carry
 *   credentials, and the page is not kept without its
 *   Content-Security-Policy.
 */
"use strict";

// Written by the server (server.py, worker_script): {"version": "...",
// "files": {"./": sha256, "forms.js": sha256, "forms.css": sha256}}.
const MANIFEST = /*CARASLAB-FORMS-MANIFEST*/null;

const PREFIX = "caraslab-forms-page-";
const CACHE = PREFIX + (MANIFEST ? MANIFEST.version : "none");
const SCOPE = new URL(self.registration.scope);
const NETWORK_WAIT_MS = 5000;
const KEEP_HEADERS = ["content-type", "content-security-policy", "x-content-type-options",
  "x-frame-options", "referrer-policy", "cache-control", "date"];

// The kept file a request is for ("./", "forms.js" or "forms.css"), or null.
function keptAddress(url, navigate) {
  if (url.origin !== SCOPE.origin || !url.pathname.startsWith(SCOPE.pathname)) return null;
  const rest = url.pathname.slice(SCOPE.pathname.length);
  if (navigate) return rest === "" || rest === "forms.html" ? "./" : null;
  if (url.search) return null;
  return rest === "forms.js" || rest === "forms.css" ? rest : null;
}

async function sha256(buffer) {
  const d = new Uint8Array(await crypto.subtle.digest("SHA-256", buffer));
  return Array.from(d, (b) => b.toString(16).padStart(2, "0")).join("");
}

self.addEventListener("install", (event) => {
  event.waitUntil((async () => {
    if (!MANIFEST) throw new Error("this script was served without its manifest");
    const cache = await caches.open(CACHE);
    try {
      for (const [name, digest] of Object.entries(MANIFEST.files)) {
        const url = new URL(name, SCOPE).href;
        const resp = await fetch(url, { cache: "no-store", credentials: "same-origin", redirect: "error" });
        if (resp.status !== 200 || resp.type !== "basic") throw new Error(`${name} was answered ${resp.status}`);
        const body = await resp.arrayBuffer();
        if (await sha256(body) !== digest) throw new Error(`${name} is not the file the server described (it changed meanwhile)`);
        if (name === "./" && !resp.headers.get("Content-Security-Policy")) throw new Error("the page came without its Content-Security-Policy");
        const headers = new Headers();
        for (const h of KEEP_HEADERS) {
          const v = resp.headers.get(h);
          if (v !== null) headers.set(h, v);
        }
        await cache.put(url, new Response(body, { status: 200, statusText: "OK", headers }));
      }
    } catch (e) {
      // a copy is complete or not kept; the worker that runs now stays
      await caches.delete(CACHE);
      throw e;
    }
    await self.skipWaiting();
  })());
});

self.addEventListener("activate", (event) => {
  event.waitUntil((async () => {
    for (const name of await caches.keys()) {
      if (name.startsWith(PREFIX) && name !== CACHE) await caches.delete(name);
    }
    await self.clients.claim();
  })());
});

// How each page this worker served was served: window client id ->
// {fromCache, savedAt}. In memory only; the page asks right after it opens.
const served = new Map();
function remember(id, how) {
  if (!id) return;
  served.set(id, how);
  if (served.size > 50) served.delete(served.keys().next().value);
}

function fromNetwork(request) {
  return new Promise((resolve, reject) => {
    const timer = setTimeout(() => reject(new Error("no answer in time")), NETWORK_WAIT_MS);
    fetch(request).then((r) => { clearTimeout(timer); resolve(r); }, (e) => { clearTimeout(timer); reject(e); });
  });
}

async function answer(event, name) {
  const request = event.request, navigate = request.mode === "navigate";
  const page = navigate ? null : served.get(event.clientId);
  let net = null;
  if (!(page && page.fromCache)) {
    try { net = await fromNetwork(request); } catch (e) { net = null; }
    // a 5xx is the proxy's own answer: the forms server did not answer
    if (net && net.status < 500) {
      if (navigate) remember(event.resultingClientId, { fromCache: false, savedAt: null });
      return net;
    }
  }
  const kept = await caches.match(new URL(name, SCOPE).href, { cacheName: CACHE });
  if (kept) {
    if (navigate) remember(event.resultingClientId, { fromCache: true, savedAt: kept.headers.get("Date") });
    return kept;
  }
  return net || Response.error();
}

self.addEventListener("fetch", (event) => {
  const request = event.request;
  if (request.method !== "GET") return;
  const name = keptAddress(new URL(request.url), request.mode === "navigate");
  if (!name) return; // not answered here, so never kept: api/ and everything else
  event.respondWith(answer(event, name));
});

// The page asks how it was served, to say so while the server cannot be
// reached and to offer a reload once a newer copy is kept.
self.addEventListener("message", (event) => {
  const source = event.source;
  if (!source || !event.data || event.data.type !== "caraslab-forms-status?") return;
  const how = served.get(source.id) || null;
  source.postMessage({ type: "caraslab-forms-status", version: MANIFEST ? MANIFEST.version : null,
    fromCache: how ? how.fromCache : null, savedAt: how ? how.savedAt : null });
});
