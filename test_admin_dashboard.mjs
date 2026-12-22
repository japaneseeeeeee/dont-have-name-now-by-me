import assert from "node:assert/strict";
import { createHmac, createHash } from "node:crypto";
import {
  AdminStatusStore, adminLink, verifyAdminSession, handleAdminRequest,
  recordWorkerRequest, cachedAirportResponse, saveAirportResponse, cachedArrivalBoard, reserveAirLabsRequest,
} from "./admin_store.mjs";
import { fetchAirLabsArrivals } from "./airlabs.mjs";

const records = new Map();
const storage = {
  async get(key) {
    if (Array.isArray(key)) return new Map(key.map(item => [item, records.get(item)]));
    return records.get(key);
  },
  async put(key, value) { records.set(key, structuredClone(value)); },
  async delete(key) { records.delete(key); },
  async list({ prefix }) { return new Map([...records].filter(([key]) => key.startsWith(prefix))); },
  async transaction(callback) { return callback(this); },
};
const object = new AdminStatusStore({ storage });
const env = {
  DISCORD_BOT_TOKEN: "fake-token-for-test",
  ADMIN_STATUS: { idFromName: value => value, get: () => ({ fetch: (url, init) => object.fetch(new Request(url, init)) }) },
};
const link = await adminLink(env);
const token = new URL(link).hash.slice("#access=".length);
assert.ok(await verifyAdminSession(env, token));
assert.equal(await verifyAdminSession(env, token + "x"), false);
assert.equal(await verifyAdminSession(env, token, Date.now() + 3601000), false);
const root = "https://aircraft-alert.rwy-jp.workers.dev";
const bad = await handleAdminRequest(new Request(root + "/admin/api/status"), env, "/admin/api/status", "test");
assert.equal(bad.status, 401);
const page = await handleAdminRequest(new Request(root + "/admin"), env, "/admin", "test");
assert.equal(page.status, 200);
assert.match(await page.text(), /API別の利用状況/);
const snapshot = { generated_at: Date.now() / 1000, watchlist: 123, providers: [], arrival_budget: { used: 3, limit: 4 } };
const body = JSON.stringify(snapshot);
const stamp = String(Math.floor(Date.now() / 1000));
const signature = createHmac("sha256", env.DISCORD_BOT_TOKEN)
  .update(`aircraft-admin-snapshot:v1\n${stamp}\n${createHash("sha256").update(body).digest("hex")}`).digest("hex");
const push = await handleAdminRequest(new Request(root + "/internal/admin-snapshot", {
  method: "POST", body, headers: { "X-Snapshot-Time": stamp, "X-Snapshot-Signature": signature },
}), env, "/internal/admin-snapshot", "test");
assert.equal(push.status, 204);
await recordWorkerRequest(env, "AeroDataBox 到着・出発予定", 200, 200);
await recordWorkerRequest(env, "AeroDataBox 到着・出発予定", 429, 20);
await recordWorkerRequest(env, "AeroDataBox 到着・出発予定", "cache");
const report = await handleAdminRequest(new Request(root + "/admin/api/status", {
  headers: { Authorization: "Bearer " + token },
}), env, "/admin/api/status", "test");
const data = await report.json();
assert.equal(data.mac.watchlist, 123);
assert.equal(data.mac.arrival_budget.used, 3);
assert.equal(data.worker.providers[0].attempts, 2);
assert.equal(data.worker.providers[0].success, 1);
assert.equal(data.worker.providers[0].limited, 1);
assert.equal(data.worker.providers[0].cache_hits, 1);
const actionBody = JSON.stringify({run_id:"111-1", providers:{"GitHub":{attempts:3,success:2,errors:1,limited:0,duration:0.3,last_status:"500",last_at:Date.now()/1000}}});
const actionSignature = createHmac("sha256", env.DISCORD_BOT_TOKEN)
  .update(`aircraft-admin-action:v1\n${stamp}\n${createHash("sha256").update(actionBody).digest("hex")}`).digest("hex");
for (let attempt = 0; attempt < 2; attempt++) {
  const actionResponse = await handleAdminRequest(new Request(root + "/internal/admin-action-usage", {
    method: "POST", body: actionBody, headers: { "X-Snapshot-Time": stamp, "X-Snapshot-Signature": actionSignature },
  }), env, "/internal/admin-action-usage", "test");
  assert.equal(actionResponse.status, 204);
}
const updated = await handleAdminRequest(new Request(root + "/admin/api/status", {
  headers: { Authorization: "Bearer " + token },
}), env, "/admin/api/status", "test");
assert.equal((await updated.json()).actions.providers[0].attempts, 3);
const query = new URLSearchParams({ direction: "Both", offsetMinutes: "0", durationMinutes: "180" });
const endpoint = "https://aerodatabox.p.rapidapi.com/flights/airports/iata/NRT";
const cache = await cachedAirportResponse(env, endpoint, query);
assert.equal(cache.cached, null);
await saveAirportResponse(env, { key: cache.key, endpoint, query, status: 200, payload: { arrivals: [{ number: "TEST1" }], departures: [] } });
assert.equal((await cachedAirportResponse(env, endpoint, query)).cached.payload.arrivals[0].number, "TEST1");
assert.equal((await cachedArrivalBoard(env, "RJAA")).arrivals[0].number, "TEST1");
const airlabsEnv = { ...env, AIRLABS_API_KEY: "mock-airlabs-key" };
assert.equal((await fetchAirLabsArrivals(env, "NRT")).status, 501);
const originalFetch = globalThis.fetch;
const offsets = [];
try {
  globalThis.fetch = async (endpoint) => {
    const url = new URL(endpoint);
    assert.equal(url.hostname, "airlabs.co");
    assert.equal(url.searchParams.get("api_key"), airlabsEnv.AIRLABS_API_KEY);
    const offset = Number(url.searchParams.get("offset"));
    offsets.push(offset);
    if (url.searchParams.get("arr_iata") === "KIX") {
      return Response.json({ error: { code: "month_limit_exceeded" } });
    }
    assert.equal(url.searchParams.get("arr_iata"), "NRT");
    if (url.searchParams.get("flight_icao") === "WGN9804") {
      return Response.json({ request: { has_more: false }, response: [{
        flight_iata: "KD9804", flight_icao: "WGN9804", dep_iata: "ICN", arr_iata: "NRT", arr_time: "2026-12-22 16:05",
      }] });
    }
    if (url.searchParams.get("airline_icao") === "WGN") {
      return Response.json({ request: { has_more: false }, response: [] });
    }
    const rows = Array.from({ length: offset === 0 ? 50 : 1 }, (_, i) => ({
      flight_iata: `KD${1000 + offset + i}`, dep_iata: "ICN", arr_iata: "NRT", arr_time: "2026-12-22 16:05",
    }));
    return Response.json({ request: { has_more: offset === 0 }, response: rows });
  };
  const board = await fetchAirLabsArrivals(airlabsEnv, "NRT");
  assert.equal(board.status, 200);
  assert.equal(board.arrivals.length, 51);
  assert.equal(board.arrivals[50].number, "KD1050");
  assert.equal(board.arrivals[0].arrival.scheduledTime.local, "2026-12-22T16:05");
  assert.equal(board.arrivals[0]._arrival_provider, "AirLabs");
  assert.equal(board.arrivals[0].aircraft.reg, "");
  assert.equal(board.partial, false);
  assert.deepEqual(offsets, [0, 50]);
  assert.equal((await fetchAirLabsArrivals(airlabsEnv, "NRT")).arrivals.length, 51);
  assert.equal(offsets.length, 2);
  assert.equal((await fetchAirLabsArrivals(airlabsEnv, "KIX")).status, 429);
  const filtered = await fetchAirLabsArrivals(airlabsEnv, "NRT", { flight: "WGN9804" });
  assert.equal(filtered.arrivals.length, 1);
  assert.equal(filtered.arrivals[0].callSign, "WGN9804");
  assert.equal((await fetchAirLabsArrivals(airlabsEnv, "NRT", { airline: "WGN" })).arrivals.length, 0);
  assert.equal(offsets.length, 5);
  for (let i = 5; i < 16; i++) assert.equal((await reserveAirLabsRequest(airlabsEnv)).allowed, true);
  assert.equal((await reserveAirLabsRequest(airlabsEnv)).allowed, false);
  for (let i = 16; i < 20; i++) assert.equal((await reserveAirLabsRequest(airlabsEnv, true)).allowed, true);
  assert.equal((await reserveAirLabsRequest(airlabsEnv, true)).allowed, false);
  assert.equal((await fetchAirLabsArrivals(airlabsEnv, "HND")).status, 429);
  assert.equal(offsets.length, 5);
  const current = await handleAdminRequest(new Request(root + "/admin/api/status", {
    headers: { Authorization: "Bearer " + token },
  }), airlabsEnv, "/admin/api/status", "test");
  const state = await current.json();
  assert.equal(state.airlabs_configured, true);
  assert.equal(state.airlabs_budget.used, 20);
  assert.equal(state.worker.providers.find(item => item.name === "AirLabs 到着予定").limited, 1);
  assert.equal(state.worker.providers.find(item => item.name === "AirLabs 到着予定").cache_hits, 1);
  assert.doesNotMatch(JSON.stringify([...records]), /mock-airlabs-key/);
} finally {
  globalThis.fetch = originalFetch;
}
console.log("Admin dashboard authentication, telemetry, airport cache and AirLabs fallback tests passed.");
