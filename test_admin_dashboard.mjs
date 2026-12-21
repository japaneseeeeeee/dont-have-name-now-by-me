import assert from "node:assert/strict";
import { createHmac, createHash } from "node:crypto";
import {
  AdminStatusStore, adminLink, verifyAdminSession, handleAdminRequest,
  recordWorkerRequest, cachedAirportResponse, saveAirportResponse, cachedArrivalBoard,
} from "./admin_store.mjs";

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
const query = new URLSearchParams({ direction: "Both", offsetMinutes: "0", durationMinutes: "180" });
const endpoint = "https://aerodatabox.p.rapidapi.com/flights/airports/iata/NRT";
const cache = await cachedAirportResponse(env, endpoint, query);
assert.equal(cache.cached, null);
await saveAirportResponse(env, { key: cache.key, endpoint, query, status: 200, payload: { arrivals: [{ number: "TEST1" }], departures: [] } });
assert.equal((await cachedAirportResponse(env, endpoint, query)).cached.payload.arrivals[0].number, "TEST1");
assert.equal((await cachedArrivalBoard(env, "RJAA")).arrivals[0].number, "TEST1");
console.log("Admin dashboard authentication, telemetry and airport cache tests passed.");
