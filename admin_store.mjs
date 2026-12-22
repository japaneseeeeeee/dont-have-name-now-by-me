import { dashboardHtml } from "./admin_dashboard.mjs";

const encoder = new TextEncoder();
const SNAPSHOT_PATH = "/internal/admin-snapshot";
const ACTION_USAGE_PATH = "/internal/admin-action-usage";
const API_PATH = "/admin/api/status";
const ROOT = "https://aircraft-alert.rwy-jp.workers.dev";
const NO_STORE = { "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff" };
const DAY = 86400000;
const AIRLABS_DAILY_LIMIT = 20;
const AIRLABS_DISCOVERY_LIMIT = 16;

function dateJst(stamp = Date.now()) {
  return new Date(stamp + 9 * 3600000).toISOString().slice(0, 10);
}

function bytesHex(bytes) {
  return Array.from(new Uint8Array(bytes), item => item.toString(16).padStart(2, "0")).join("");
}

async function hmacKey(secret, usage) {
  return crypto.subtle.importKey("raw", encoder.encode(secret), { name: "HMAC", hash: "SHA-256" }, false, [usage]);
}

async function sign(secret, message) {
  return bytesHex(await crypto.subtle.sign("HMAC", await hmacKey(secret, "sign"), encoder.encode(message)));
}

async function verify(secret, message, signature) {
  if (!secret || !/^[0-9a-f]{64}$/.test(signature)) return false;
  const bytes = Uint8Array.from(signature.match(/../g), pair => parseInt(pair, 16));
  return crypto.subtle.verify("HMAC", await hmacKey(secret, "verify"), bytes, encoder.encode(message));
}

export async function adminLink(env, now = Date.now()) {
  if (!env.DISCORD_BOT_TOKEN) return null;
  const expiry = Math.floor(now / 1000) + 3600;
  const nonce = bytesHex(crypto.getRandomValues(new Uint8Array(16)));
  const signature = await sign(env.DISCORD_BOT_TOKEN, `aircraft-admin-session:v1\n${expiry}\n${nonce}`);
  return `${ROOT}/admin#access=${expiry}.${nonce}.${signature}`;
}

export async function verifyAdminSession(env, value, now = Date.now()) {
  const match = /^(\d{10})\.([0-9a-f]{32})\.([0-9a-f]{64})$/.exec(String(value || ""));
  if (!match) return false;
  const [, expiry, nonce, signature] = match;
  const remaining = Number(expiry) - Math.floor(now / 1000);
  return remaining > 0 && remaining <= 3600 &&
    verify(env.DISCORD_BOT_TOKEN, `aircraft-admin-session:v1\n${expiry}\n${nonce}`, signature);
}

export function adminStore(env) {
  if (!env.ADMIN_STATUS) return null;
  return env.ADMIN_STATUS.get(env.ADMIN_STATUS.idFromName("aircraft-alert"));
}

async function safeStoreRequest(env, path, method = "GET", data) {
  try {
    const store = adminStore(env);
    if (!store) return null;
    const response = await store.fetch(`https://status.internal${path}`, {
      method, signal: AbortSignal.timeout(2000), ...(data === undefined ? {} : { body: JSON.stringify(data) }),
    });
    return response.ok ? await response.json() : null;
  } catch (error) {
    console.warn("Admin status storage:", error?.name);
    return null;
  }
}

export async function reserveAirLabsRequest(env, priority = false) {
  return safeStoreRequest(env, "/airlabs-budget", "POST", { priority });
}

export async function recordWorkerRequest(env, service, status, elapsed = 0) {
  await safeStoreRequest(env, "/usage", "POST", { service, status, elapsed });
}

export async function trackedWorkerFetch(env, service, url, init) {
  const started = Date.now();
  let status = "通信失敗";
  try {
    const result = await fetch(url, init);
    status = result.status;
    return result;
  } finally {
    await recordWorkerRequest(env, service, status, Date.now() - started);
  }
}

const airportAliases = {
  RJAA: "NRT", RJTT: "HND", RJBB: "KIX", RJOO: "ITM", RJCC: "CTS",
  RJGG: "NGO", RJFF: "FUK", ROAH: "OKA", RJAH: "IBR", RJBE: "UKB",
};
export function airportCacheCode(code) {
  return airportAliases[String(code).toUpperCase()] || String(code).toUpperCase();
}

export async function cachedAirportResponse(env, endpoint, query) {
  if (!env.ADMIN_STATUS) return { key: null, cached: null };
  const key = bytesHex(await crypto.subtle.digest("SHA-256", encoder.encode(`${endpoint}?${query}`)));
  const cached = await safeStoreRequest(env, `/airport-cache?key=${key}`);
  return { key, cached };
}

export async function saveAirportResponse(env, { key, endpoint, query, status, payload }) {
  if (!key || !env.ADMIN_STATUS) return;
  const match = /\/flights\/airports\/(?:iata|icao)\/([A-Z0-9]{3,4})$/i.exec(endpoint);
  const direction = query.get("direction");
  const airport = match && (direction === "Arrival" || direction === "Both") ? airportCacheCode(match[1]) : null;
  await safeStoreRequest(env, "/airport-cache", "POST", {
    key, status, payload, airport, direction, offset: Number(query.get("offsetMinutes") || 0),
    duration: Number(query.get("durationMinutes") || 0),
  });
}

export async function cachedArrivalBoard(env, airport) {
  return safeStoreRequest(env, `/arrival-board?airport=${encodeURIComponent(airportCacheCode(airport))}`);
}

export async function handleAdminRequest(request, env, path, build) {
  if (path === "/admin" && request.method === "GET") {
    return new Response(dashboardHtml, { headers: {
      ...NO_STORE, "Content-Type": "text/html;charset=UTF-8", "Referrer-Policy": "no-referrer",
      "Content-Security-Policy": "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; connect-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'",
      "X-Frame-Options": "DENY",
    } });
  }
  if (path === API_PATH && request.method === "GET") {
    const token = (request.headers.get("Authorization") || "").replace(/^Bearer /, "");
    if (!(await verifyAdminSession(env, token))) return Response.json({ error: "管理者認証が必要です" }, { status: 401, headers: NO_STORE });
    const status = await safeStoreRequest(env, "/summary");
    if (!status) return Response.json({ error: "集計ストレージに接続できません" }, { status: 503, headers: NO_STORE });
    return Response.json({ ...status, worker_build: build, server_time: Date.now(), airlabs_configured: Boolean(env.AIRLABS_API_KEY) }, { headers: NO_STORE });
  }
  if ((path === SNAPSHOT_PATH || path === ACTION_USAGE_PATH) && request.method === "POST") {
    const stamp = request.headers.get("X-Snapshot-Time") || "";
    const signature = request.headers.get("X-Snapshot-Signature") || "";
    if (!/^\d{10}$/.test(stamp) || Math.abs(Date.now() / 1000 - Number(stamp)) > 120) {
      return new Response(null, { status: 401, headers: NO_STORE });
    }
    if (Number(request.headers.get("Content-Length") || 0) > 150000) return new Response(null, { status: 413, headers: NO_STORE });
    const body = await request.arrayBuffer();
    if (body.byteLength > 150000) return new Response(null, { status: 413, headers: NO_STORE });
    const digest = bytesHex(await crypto.subtle.digest("SHA-256", body));
    const context = path === SNAPSHOT_PATH ? "aircraft-admin-snapshot:v1" : "aircraft-admin-action:v1";
    if (!(await verify(env.DISCORD_BOT_TOKEN, `${context}\n${stamp}\n${digest}`, signature))) {
      return new Response(null, { status: 401, headers: NO_STORE });
    }
    let snapshot;
    try { snapshot = JSON.parse(new TextDecoder().decode(body)); } catch { return new Response(null, { status: 400, headers: NO_STORE }); }
    if (!snapshot || (path === SNAPSHOT_PATH && typeof snapshot.generated_at !== "number") ||
        (path === ACTION_USAGE_PATH && !/^\d+-\d+$/.test(String(snapshot.run_id || "")))) {
      return new Response(null, { status: 400, headers: NO_STORE });
    }
    const result = await safeStoreRequest(env, path === SNAPSHOT_PATH ? "/snapshot" : "/action-usage", "POST", snapshot);
    return new Response(null, { status: result ? 204 : 503, headers: NO_STORE });
  }
  return new Response(null, { status: 404, headers: NO_STORE });
}

export class AdminStatusStore {
  constructor(state) {
    this.storage = state.storage;
  }

  async fetch(request) {
    const { pathname, searchParams } = new URL(request.url);
    const now = Date.now();
    if (pathname === "/airlabs-budget" && request.method === "POST") {
      const date = dateJst(now);
      const { priority } = await request.json();
      const result = await this.storage.transaction(async txn => {
        const previous = await txn.get("airlabs-budget");
        const used = previous?.date === date ? previous.used : 0;
        const limit = priority === true ? AIRLABS_DAILY_LIMIT : AIRLABS_DISCOVERY_LIMIT;
        if (used >= limit) return { allowed: false, used, limit: AIRLABS_DAILY_LIMIT, date };
        const next = { used: used + 1, limit: AIRLABS_DAILY_LIMIT, date };
        await txn.put("airlabs-budget", next);
        return { allowed: true, ...next };
      });
      return Response.json(result);
    }
    if (pathname === "/usage" && request.method === "POST") {
      const row = await request.json();
      const name = String(row.service || "その他").slice(0, 60);
      const key = `usage:${dateJst(now)}`;
      await this.storage.transaction(async txn => {
        const day = await txn.get(key) || {};
        const metric = day[name] || { attempts: 0, success: 0, errors: 0, limited: 0, duration: 0, cache_hits: 0 };
        if (row.status === "cache") {
          metric.cache_hits += 1;
        } else {
          metric.attempts += 1;
          const ok = Number.isFinite(row.status) && row.status >= 200 && row.status < 400;
          metric.success += Number(ok);
          metric.errors += Number(!ok);
          metric.limited += Number(row.status === 429);
          metric.duration += Math.max(0, Number(row.elapsed) || 0) / 1000;
          metric.last_status = String(row.status);
          metric.last_at = now / 1000;
        }
        day[name] = metric;
        await txn.put(key, day);
      });
      return Response.json({ ok: true });
    }
    if (pathname === "/snapshot" && request.method === "POST") {
      const snapshot = await request.json();
      const previous = await this.storage.get("snapshot");
      if (!previous || previous.generated_at <= snapshot.generated_at) {
        await this.storage.put("snapshot", { ...snapshot, received_at: now / 1000 });
      }
      const cleanupDay = dateJst(now);
      if (await this.storage.get("cleanup") !== cleanupDay) {
        const old = await this.storage.list({ prefix: "usage:" });
        for (const key of old.keys()) if (key.slice(6) < dateJst(now - 30 * DAY)) await this.storage.delete(key);
        const boards = await this.storage.list({ prefix: "cache:" });
        for (const [key, board] of boards) if (now - board.captured_at > DAY) await this.storage.delete(key);
        const actions = await this.storage.list({ prefix: "actions:" });
        for (const key of actions.keys()) if (key.slice(8) < dateJst(now - 30 * DAY)) await this.storage.delete(key);
        const batches = await this.storage.list({ prefix: "action-batch:" });
        for (const [key, savedAt] of batches) if (now - savedAt > 7 * DAY) await this.storage.delete(key);
        await this.storage.put("cleanup", cleanupDay);
      }
      return Response.json({ ok: true });
    }
    if (pathname === "/action-usage" && request.method === "POST") {
      const batch = await request.json();
      const dayKey = `actions:${dateJst(now)}`;
      const batchKey = `action-batch:${batch.run_id}`;
      await this.storage.transaction(async txn => {
        if (await txn.get(batchKey)) return;
        const day = await txn.get(dayKey) || {};
        for (const [service, row] of Object.entries(batch.providers || {}).slice(0, 30)) {
          const name = service.slice(0, 60);
          const metric = day[name] || { attempts: 0, success: 0, errors: 0, limited: 0, duration: 0 };
          for (const field of ["attempts", "success", "errors", "limited", "duration"]) {
            metric[field] += Math.max(0, Number(row[field]) || 0);
          }
          metric.last_status = String(row.last_status || "");
          metric.last_at = Number(row.last_at) || now / 1000;
          day[name] = metric;
        }
        await txn.put(dayKey, day);
        await txn.put(batchKey, now);
      });
      return Response.json({ ok: true });
    }
    if (pathname === "/summary") {
      const dates = Array.from({ length: 7 }, (_, i) => dateJst(now - (6 - i) * DAY));
      const today = dates.at(-1);
      const monthDates = Array.from({ length: Number(today.slice(8)) }, (_, i) => dateJst(now - i * DAY));
      const allDates = [...new Set([...dates, ...monthDates])];
      const usage = await this.storage.get(allDates.flatMap(day => [`usage:${day}`, `actions:${day}`]));
      const summary = prefix => {
        const days = dates.map(date => {
          const providers = usage.get(`${prefix}:${date}`) || {};
          return { date, attempts: Object.values(providers).reduce((sum, row) => sum + row.attempts, 0),
            errors: Object.values(providers).reduce((sum, row) => sum + row.errors, 0) };
        });
        const totals = {};
        for (const date of monthDates) for (const [name, row] of Object.entries(usage.get(`${prefix}:${date}`) || {})) {
          totals[name] = (totals[name] || 0) + row.attempts;
        }
        const current = usage.get(`${prefix}:${today}`) || {};
        const providers = [...new Set([...Object.keys(totals), ...Object.keys(current)])].map(name => ({
          name, attempts: 0, success: 0, errors: 0, limited: 0, duration: 0,
          ...current[name], month_attempts: totals[name] || 0,
        }));
        return { providers, days, date: today };
      };
      const latest = await this.storage.get("snapshot") || null;
      const airlabsBudget = await this.storage.get("airlabs-budget");
      return Response.json({ mac: latest, worker: summary("usage"), actions: summary("actions"),
        airlabs_budget: { used: airlabsBudget?.date === today ? airlabsBudget.used : 0, limit: AIRLABS_DAILY_LIMIT, discovery_limit: AIRLABS_DISCOVERY_LIMIT, date: today } });
    }
    if (pathname === "/airport-cache" && request.method === "GET") {
      const item = await this.storage.get(`cache:${searchParams.get("key")}`);
      if (!item || now - item.captured_at > 10 * 60000) return new Response(null, { status: 404 });
      return Response.json(item);
    }
    if (pathname === "/airport-cache" && request.method === "POST") {
      const item = await request.json();
      const record = { status: item.status, payload: item.payload, captured_at: now };
      await this.storage.put(`cache:${item.key}`, record);
      if (item.airport && Array.isArray(item.payload?.arrivals)) {
        const boardKey = `cache:arrival:${item.airport}`;
        const previous = await this.storage.get(boardKey);
        // 直近の情報を優先し、空の予定で長時間範囲の取得済みデータを上書きしない。
        const replace = !previous || now - previous.captured_at > 30 * 60000 ||
          (item.payload.arrivals.length && (item.duration >= (previous.duration || 0) || now - previous.captured_at > 10 * 60000));
        if (replace) await this.storage.put(boardKey, { arrivals: item.payload.arrivals, captured_at: now,
          offset: item.offset, duration: item.duration });
      }
      return Response.json({ ok: true });
    }
    if (pathname === "/arrival-board") {
      const item = await this.storage.get(`cache:arrival:${searchParams.get("airport")}`);
      if (!item || now - item.captured_at > 60 * 60000) return new Response(null, { status: 404 });
      return Response.json(item);
    }
    return new Response(null, { status: 404 });
  }
}
