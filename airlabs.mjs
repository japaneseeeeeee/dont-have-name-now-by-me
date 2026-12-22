import { cachedAirportResponse, saveAirportResponse, recordWorkerRequest, reserveAirLabsRequest } from "./admin_store.mjs";

const ENDPOINT = "https://airlabs.co/api/v9/schedules";
const SERVICE = "AirLabs 到着予定";
const PAGE_SIZE = 50;
const MAX_PAGES = 8;

function airportCode(value, length) {
  const code = String(value || "").trim().toUpperCase();
  return code.length === length && /^[A-Z0-9]+$/.test(code) ? code : "";
}

function movementTime(row, field) {
  const stamp = row[`${field}_ts`];
  if (Number.isFinite(stamp) && stamp > 0) return { utc: new Date(stamp * 1000).toISOString() };
  const utc = row[`${field}_utc`];
  if (typeof utc === "string" && /^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}/.test(utc)) {
    const iso = utc.replace(" ", "T");
    return { utc: /(?:Z|[+-]\d{2}:?\d{2})$/i.test(iso) ? iso : `${iso}Z` };
  }
  const local = row[field];
  return typeof local === "string" && /^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}/.test(local)
    ? { local: local.replace(" ", "T") } : undefined;
}

function movement(row, prefix) {
  return {
    airport: { iata: airportCode(row[`${prefix}_iata`], 3), icao: airportCode(row[`${prefix}_icao`], 4) },
    scheduledTime: movementTime(row, `${prefix}_time`),
    revisedTime: movementTime(row, `${prefix}_estimated`),
    actualTime: movementTime(row, `${prefix}_actual`),
  };
}

export function normalizeAirLabsArrival(row, airport) {
  if (!row || typeof row !== "object") return null;
  const arrival = movement(row, "arr");
  const departure = movement(row, "dep");
  const number = String(row.flight_iata || row.flight_icao || "").replace(/\s+/g, "").toUpperCase();
  const callSign = String(row.flight_icao || "").replace(/\s+/g, "").toUpperCase();
  if (!number || !Object.values(arrival.airport).includes(airport) ||
      !Object.values(departure.airport).some(Boolean) || !arrival.scheduledTime) return null;
  const statuses = { active: "EnRoute", "en-route": "EnRoute", scheduled: "Scheduled", landed: "Landed",
    cancelled: "Cancelled", canceled: "Cancelled", diverted: "Diverted" };
  return {
    number, ...(callSign ? { callSign } : {}),
    status: statuses[String(row.status || "").toLowerCase()] || "Unknown",
    departure, arrival,
    aircraft: { reg: row.reg_number || "", icao24: row.hex || "", type: row.aircraft_icao || "" },
    _arrival_provider: "AirLabs",
  };
}

async function fetchPage(env, query) {
  const reservation = await reserveAirLabsRequest(env, query.has("flight_icao"));
  if (!reservation) return { status: 503 };
  if (!reservation.allowed) return { status: 429 };
  const started = Date.now();
  let status = 502;
  try {
    const url = new URL(ENDPOINT);
    for (const [key, value] of query) url.searchParams.set(key, value);
    url.searchParams.set("api_key", env.AIRLABS_API_KEY);
    const response = await fetch(url, { signal: AbortSignal.timeout(4500) });
    status = response.status;
    if (!response.ok) return { status };
    const payload = await response.json();
    if (payload?.error) {
      const code = String(payload.error.code || "");
      status = /limit|quota|rate/.test(code) ? 429 : /key|access|denied/.test(code) ? 403 : 502;
      return { status };
    }
    if (!Array.isArray(payload?.response)) return { status: status = 502 };
    return { status, rows: payload.response, hasMore: payload.request?.has_more ?? payload.response.length === PAGE_SIZE };
  } catch {
    return { status: status = 502 };
  } finally {
    await recordWorkerRequest(env, SERVICE, status, Date.now() - started);
  }
}

export async function fetchAirLabsArrivals(env, airport, { airline = "", flight = "" } = {}) {
  if (!env.AIRLABS_API_KEY) return { status: 501 };
  const code = String(airport).toUpperCase();
  const query = new URLSearchParams({ [code.length === 3 ? "arr_iata" : "arr_icao"]: code, limit: String(PAGE_SIZE) });
  if (airline) query.set("airline_icao", airline);
  if (flight) query.set("flight_icao", flight);
  // キャッシュキーと保存データにAPIキーを含めない。
  const { key, cached } = await cachedAirportResponse(env, ENDPOINT, query);
  if (cached) {
    await recordWorkerRequest(env, SERVICE, "cache");
    return { status: 200, ...cached.payload, fetched_at: cached.captured_at / 1000 };
  }
  const rows = [];
  let partial = false;
  // 最初のページも取得できないときは失敗を返し、既存の到着予定を保持する。
  for (let page = 0; page < MAX_PAGES; page++) {
    const pageQuery = new URLSearchParams(query);
    pageQuery.set("offset", String(page * PAGE_SIZE));
    const result = await fetchPage(env, pageQuery);
    if (result.status !== 200) {
      if (page === 0) return { status: result.status };
      partial = true;
      break;
    }
    if (page > 0 && !result.rows.length) {
      partial = true;
      break;
    }
    rows.push(...result.rows);
    if (!result.hasMore || !result.rows.length) break;
    if (page === MAX_PAGES - 1) partial = true;
  }
  const unique = new Map();
  for (const row of rows) {
    const item = normalizeAirLabsArrival(row, code);
    if (item) unique.set(JSON.stringify(item), item);
  }
  const payload = { arrivals: [...unique.values()], partial, source: "AirLabs" };
  await saveAirportResponse(env, { key, endpoint: ENDPOINT, query, status: 200, payload });
  return { status: 200, ...payload, fetched_at: Date.now() / 1000 };
}
