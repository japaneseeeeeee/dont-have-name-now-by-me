import BUNDLED_WATCHLIST from "./watchlist.json";
import { adminLink, handleAdminRequest, AdminStatusStore, trackedWorkerFetch, recordWorkerRequest,
  cachedAirportResponse, saveAirportResponse, cachedArrivalBoard } from "./admin_store.mjs";
import { fetchAirLabsArrivals } from "./airlabs.mjs";
export { AdminStatusStore };

/**
 * aircraft-alert — Discord スラッシュコマンドの受け口(Cloudflare Workers、依存ライブラリなし)
 *
 * /add /remove /find /list /flight を、すぐ(数秒で)返信する。
 * - ウォッチリスト(watchlist.json)は、GitHubのリポジトリに保存する(Contents API)。
 * - すぐに見つからなかった /add /flight は、GitHub Actions(lookup.yml)に依頼して、
 *   結果をチャンネルに投稿してもらう(60万機の機体データベースは、Workersの無料枠では重すぎるため)。
 *
 * 必要な設定(Cloudflareの「変数とシークレット」):
 *   DISCORD_PUBLIC_KEY  (シークレット) DiscordアプリのPUBLIC KEY
 *   DISCORD_BOT_TOKEN   (シークレット) 管理者チャンネルへの申請送信と申請者DMに使用
 *   GITHUB_TOKEN        (シークレット) このリポジトリだけに権限がある、Contents: Read and write のトークン
 *   GITHUB_REPO         (テキスト)     例: yourname/aircraft-alert
 *   GITHUB_BRANCH       (テキスト、省略可) 既定は main
 *   ALLOWED_CHANNEL_ID  (テキスト、省略可) 指定すると、一般用と管理者用チャンネルでコマンドを使える
 *   FEEDBACK_SOURCE_CHANNEL_ID      (テキスト、省略可) 質問・改善要望チャンネル
 *   FEEDBACK_DESTINATION_CHANNEL_ID (テキスト、省略可) 管理者専用の転送先チャンネル
 */

const UA = "aircraft-alert-worker/1.0";
const METRICS_ENV = Symbol("metrics-env");
// Bump this marker when the Discord interaction endpoint must be re-published.
// It is also returned by GET so the deployed revision can be checked without
// exposing any Discord or Cloudflare secrets.
const WORKER_BUILD = "2026-12-22-reliability-v29";
const DESTINATION_ARRIVALS_PREFIX = "/internal/destination-arrivals/";
const DISCORD_API = "https://discord.com/api/v10";
const DEFAULT_FEEDBACK_SOURCE_CHANNEL_ID = "1554454760038465576";
const DEFAULT_FEEDBACK_DESTINATION_CHANNEL_ID = "1552647426253389926";
const DEFAULT_GITHUB_REPO = "japaneseeeeeee/dont-have-name-now-by-me";
// 受信局のカバー範囲や一時的な遅延で1つの提供元に出ない便があるため、
// 同じADS-B形式を返す複数の提供元を順に照会する。
const ADSB_API_BASES = [
  "https://api.adsb.lol",
];
const PAGE_SIZE = 20;
const HEX6 = /^[0-9a-fA-F]{6}$/;
const UNKNOWN_TYPE = "不明";
const COLOR_AIRBORNE = 0x3498db;
const COLOR_GROUND = 0x2ecc71;
const TEMPORARILY_UNAVAILABLE =
  "⚠️ 現在一時的に利用できません。外部データサービスで障害または混雑が発生しています。少し待ってから再度お試しください。";
const AIRPORT_SHORT_NAMES = {
  NRT: "Narita", HND: "Haneda", NGO: "Chubu", KIX: "Kansai",
  ITM: "Itami", CTS: "New Chitose", FUK: "Fukuoka", OKA: "Naha",
};
let liveryCache = { key: "", expiresAt: 0, data: {} };
let watchlistCache = { key: "", expiresAt: 0, data: {}, sha: null };
const COMMAND_TIMEOUT_MS = 12000;
const GITHUB_READ_TIMEOUT_MS = 4000;
const INTERACTION_RESPONSE_TIMEOUT_MS = 2400;

// IATA航空会社コード → ICAOコード(コールサインの先頭3文字)。足りない会社は追記してよい。
// (GitHub側の lib.py の IATA_TO_ICAO と同じ内容)
const IATA_TO_ICAO = {
  JL: "JAL", NH: "ANA", MM: "APJ", GK: "JJP", BC: "SKY", "7G": "SFJ",
  NU: "JTA", HD: "ADO", IJ: "SJO", "6J": "SNJ", FW: "IBX", OC: "ORC", "3X": "JAC",
  KE: "KAL", OZ: "AAR", "7C": "JJA", LJ: "JNA", TW: "TWB", BX: "ABL",
  CX: "CPA", UO: "HKE", HX: "CRK", CI: "CAL", BR: "EVA", IT: "TTW",
  CA: "CCA", MU: "CES", CZ: "CSN", HU: "CHH", "3U": "CSC",
  SQ: "SIA", TR: "TGW", TG: "THA", FD: "AIQ", VN: "HVN", VJ: "VJC",
  PR: "PAL", MH: "MAS", AK: "AXM", GA: "GIA", AI: "AIC",
  QF: "QFA", JQ: "JST", "3K": "JSA", NZ: "ANZ", VA: "VOZ",
  AA: "AAL", DL: "DAL", UA: "UAL", AC: "ACA", HA: "HAL", AS: "ASA",
  BA: "BAW", LH: "DLH", AF: "AFR", KL: "KLM", AY: "FIN", TK: "THY",
  EK: "UAE", QR: "QTR", EY: "ETD",
  FX: "FDX", "5X": "UPS", KZ: "NCA", CV: "CLX", "5Y": "GTI", K4: "CKS",
};

// ============ エントリポイント ============

export default {
  async fetch(request, env, ctx) {
    const path = new URL(request.url).pathname;
    if (path === "/admin" || path.startsWith("/admin/") || path === "/internal/admin-snapshot" || path === "/internal/admin-action-usage") {
      return handleAdminRequest(request, env, path, WORKER_BUILD);
    }
    if (path.startsWith(DESTINATION_ARRIVALS_PREFIX)) {
      return handleDestinationArrivals(request, env, path);
    }
    if (request.method !== "POST") {
      return new Response(`aircraft-alert worker is running. build=${WORKER_BUILD}`, { status: 200 });
    }

    const body = await request.text();
    if (!(await verifyDiscordRequest(request, body, env.DISCORD_PUBLIC_KEY))) {
      return new Response("invalid request signature", { status: 401 });
    }

    let interaction;
    try {
      interaction = JSON.parse(body);
    } catch {
      return new Response("bad request", { status: 400 });
    }

    interaction[METRICS_ENV] = env;

    // 1: PING(Discordが、エンドポイントURLの確認に送ってくる)
    if (interaction.type === 1) return json({ type: 1 });

    // 2: スラッシュコマンド
    if (interaction.type === 2) {
      const allowed = (env.ALLOWED_CHANNEL_ID || "").trim();
      if (allowed && interaction.channel_id !== allowed && interaction.channel_id !== "1554455009037516830") {
        return json({ type: 4, data: { content: "このチャンネルでは使えません。", flags: 64 } });
      }
      if (["add", "remove", "priority", "special", "special-list", "nationwide", "menu"].includes(interaction.data?.name) && !isAdministrator(interaction)) {
        return json({
          type: 4,
          data: { content: "⛔ このコマンドはサーバー管理者だけが使用できます。", flags: 64 },
        });
      }
      // 3秒以内に返す必要があるので、まず「考え中…」を返し、結果はあとから書き換える
      ctx.waitUntil(processCommand(interaction, env));
      // /airport はチャンネルを埋めないよう、実行者本人だけに見える応答にする。
      return json(interaction.data?.name === "airport"
        ? { type: 5, data: { flags: 64 } }
        : { type: 5 });
    }

    // 3: メッセージ内のボタン
    if (interaction.type === 3 && interaction.data?.custom_id?.startsWith("menu|")) {
      return safeHandleMenuButton(interaction, env, ctx);
    }

    if (interaction.type === 3 && interaction.data?.custom_id?.startsWith("feedback:")) {
      return handleFeedbackButton(interaction);
    }

    if (interaction.type === 3 && interaction.data?.custom_id?.startsWith("aircraft_request|")) {
      if (!isAdministrator(interaction)) {
        return json({ type: 4, data: { flags: 64, content: "⛔ この申請を処理できるのはサーバー管理者だけです。" } });
      }
      const adminChannelId = String(env.FEEDBACK_DESTINATION_CHANNEL_ID || DEFAULT_FEEDBACK_DESTINATION_CHANNEL_ID).trim();
      if (adminChannelId && String(interaction.channel_id || "") !== adminChannelId) {
        return json({ type: 4, data: { flags: 64, content: "⛔ 管理者専用チャンネルで操作してください。" } });
      }
      ctx.waitUntil(processAircraftRequestDecision(interaction, env));
      return json({ type: 6 });
    }

    if (interaction.type === 3 && interaction.data?.custom_id?.startsWith("photo:")) {
      return handlePhotoButton(interaction);
    }

    if (interaction.type === 3 && interaction.data?.custom_id?.startsWith("equipment_server:")) {
      return handleEquipmentServerButton(interaction);
    }

    // 登録機一覧のページ移動（前へ・次へ・ページ選択）
    if (interaction.type === 3 && (
      interaction.data?.custom_id?.startsWith("listpage|") ||
      interaction.data?.custom_id === "listselect" ||
      interaction.data?.custom_id?.startsWith("listselect|")
    )) {
      return handleListPageInteraction(interaction, env, ctx);
    }

    // 空港発着予定の省略分を、同じ条件のまま全便表示する。
    if (interaction.type === 3 && interaction.data?.custom_id?.startsWith("airportall|")) {
      ctx.waitUntil(processAirportAllButton(interaction, env));
      return json({ type: 6 });
    }

    // 3: 管理画面内の操作ボタン
    if (interaction.type === 3 && interaction.data?.custom_id?.startsWith("admin|")) {
      return handleAdminButton(interaction, env, ctx);
    }

    // 3: 機体検索結果の「次の5件」ボタン
    if (interaction.type === 3 && interaction.data?.custom_id?.startsWith("searchpage|")) {
      ctx.waitUntil(processSearchPageButton(interaction, env));
      return json({ type: 4, data: { flags: 64, content: "🔎 次の5件を詳しく検索しています（1分ほどかかります）。" } });
    }

    // 3: 機体情報の候補選択・カード再読み込み・候補の続き
    if (interaction.type === 3 && (
      interaction.data?.custom_id?.startsWith("inforesult|") ||
      interaction.data?.custom_id?.startsWith("inforefresh|")
    )) {
      ctx.waitUntil(processInfoButton(interaction, env));
      return json({ type: 6 });
    }

    if (interaction.type === 3 && interaction.data?.custom_id?.startsWith("infopage|")) {
      ctx.waitUntil(processInfoPageButton(interaction, env));
      return json({ type: 4, data: { flags: 64, content: "🔎 次の候補を検索しています（1分ほどかかります）。" } });
    }

    // 3: 検索結果の「watchlistへ登録」ボタン
    if (interaction.type === 3 && interaction.data?.custom_id?.startsWith("watchadd|")) {
      if (!isAdministrator(interaction)) {
        return json({
          type: 4,
          data: { content: "⛔ watchlistへの登録はサーバー管理者だけが実行できます。", flags: 64 },
        });
      }
      ctx.waitUntil(processWatchAddButton(interaction, env));
      return json({ type: 6 });
    }

    // 3: 本人専用チャンネルの個人設定パネル
    if (interaction.type === 3 && interaction.data?.custom_id?.startsWith("personal_panel:")) {
      return handlePersonalPanelButton(interaction);
    }

    // 3: 個人設定パネル内の追加操作
    if (interaction.type === 3 && interaction.data?.custom_id?.startsWith("personal_action|")) {
      return handlePersonalPanelAction(interaction);
    }

    // 個人通知DMに付けた停止・24時間休止ボタン。
    if (interaction.type === 3 && interaction.data?.custom_id?.startsWith("personal_alert|")) {
      return handlePersonalAlertButton(interaction);
    }

    // 管理者DMの「特別塗装終了」「退役候補」確認ボタン。
    if (interaction.type === 3 && interaction.data?.custom_id?.startsWith("lifecycle|")) {
      const spec = lifecycleButtonSpec(interaction);
      if (!spec.ok) return personalAlertError(spec.error);
      ctx.waitUntil(processLifecycleButton(interaction, env, spec));
      return json({ type: 6 });
    }

    // 修正前に送信済みの通知はdiscord.py生成のランダムcustom_idを持つため、
    // メッセージ内のボタン名と埋め込みから操作内容を復元する。
    if (interaction.type === 3) {
      const legacyAlertResponse = handleLegacyPersonalAlertButton(interaction);
      if (legacyAlertResponse) return legacyAlertResponse;
    }

    // 5: Botメニューから開いた入力画面
    if (interaction.type === 5 && interaction.data?.custom_id?.startsWith("menu_modal|")) {
      const command = String(interaction.data.custom_id).split("|")[1] || "";
      const synthetic = menuModalToCommand(interaction, command);
      if (command === "list-filter") {
        // Discord rejects the pagination components when they are included in
        // this modal's initial reply. Send the proven component-free response
        // first, then edit that ephemeral message to add the result controls.
        ctx.waitUntil(processListFilterModal(synthetic, env, ctx));
        return json({
          type: 4,
          data: {
            flags: 64,
            content: "🔎 登録機を絞り込んでいます…",
            allowed_mentions: { parse: [] },
          },
        });
      }
      ctx.waitUntil(processCommand(synthetic, env));
      return json({ type: 5, data: { flags: 64 } });
    }

    // 5: 管理画面から開いた入力画面
    if (interaction.type === 5 && interaction.data?.custom_id?.startsWith("admin_modal|")) {
      if (!isAdministrator(interaction)) {
        return json({ type: 4, data: { content: "⛔ 管理者だけが使用できます。", flags: 64 } });
      }
      const command = String(interaction.data.custom_id).split("|")[1] || "";
      const synthetic = menuModalToCommand(interaction, command);
      ctx.waitUntil(processCommand(synthetic, env));
      return json({ type: 5, data: { flags: 64 } });
    }

    // 5: 個人設定パネルの入力画面
    if (interaction.type === 5 && interaction.data?.custom_id?.startsWith("personal_modal|")) {
      return personalModalSubmit(interaction);
    }

    if (interaction.type === 5 && interaction.data?.custom_id?.startsWith("feedback_modal|")) {
      return feedbackModalSubmit(interaction, env, ctx);
    }

    if (interaction.type === 5 && interaction.data?.custom_id?.startsWith("equipment_server_modal|")) {
      return equipmentServerModalSubmit(interaction);
    }

    return new Response("unsupported interaction", { status: 400 });
  },
};

function isAdministrator(interaction) {
  try {
    const permissions = BigInt(interaction.member?.permissions || "0");
    return (permissions & 8n) === 8n;
  } catch {
    return false;
  }
}

function json(obj, status = 200) {
  return new Response(JSON.stringify(obj), {
    status,
    headers: { "content-type": "application/json;charset=UTF-8" },
  });
}

function feedbackModal(kind) {
  if (kind === "aircraft-request") {
    return {
      custom_id: "feedback_modal|aircraft-request",
      title: "サーバー監視機体の追加要望",
      components: [{ type: 1, components: [{
        type: 4, custom_id: "registration", style: 1,
        label: "機体番号（登録記号）",
        placeholder: "例: JA738B / G-EZBZ",
        required: true, min_length: 3, max_length: 20,
      }] }],
    };
  }
  return {
    custom_id: `feedback_modal|${kind}`,
    title: kind === "question" ? "Botへの質問" : "Botの改善要望",
    components: [{ type: 1, components: [{
      type: 4, custom_id: "body", style: 2,
      label: kind === "question" ? "質問内容" : "改善してほしい内容",
      placeholder: "できるだけ詳しく入力してください", required: true,
      min_length: 3, max_length: 1500,
    }] }],
  };
}

function feedbackBridge(interaction, operation, body = "") {
  const userId = String(interaction.member?.user?.id || interaction.user?.id || "");
  const messageId = String(interaction.message?.id || "");
  return json({ type: 4, data: {
    content: `__FEEDBACK__|${userId}|${operation}|${encodeURIComponent(body)}|${messageId}`,
    allowed_mentions: { parse: [] },
  } });
}

function handleFeedbackButton(interaction) {
  const action = String(interaction.data?.custom_id || "").split(":")[1] || "";
  if (action === "aircraft-request") {
    return json({ type: 9, data: feedbackModal(action) });
  }
  if (action === "question" || action === "request") {
    return json({ type: 9, data: feedbackModal(action) });
  }
  if (action === "help") {
    return json({ type: 4, data: { flags: 64, content:
      "❓ **質問**：Botの使い方や動作について管理者へ送信します。\n" +
      "💡 **改善要望**：追加してほしい機能や直してほしい点を送信します。\n" +
      "🛩️ **機材追加を要望**：サーバー全体で検知してほしい機体を管理者へ申請します。\n" +
      "📖 **ボタンの説明**：この案内を表示します。\n" +
      "🔄 **最新位置へ移動**：管理者がパネルをチャンネルの一番下へ移動します。\n\n" +
      "回答はBotからDMで届くため、サーバーメンバーからのDMを許可してください。"
    } });
  }
  if (action === "refresh") {
    if (!isAdministrator(interaction)) {
      return json({ type: 4, data: { flags: 64, content: "⛔ パネルの移動は管理者だけが実行できます。" } });
    }
    return feedbackBridge(interaction, "refresh");
  }
  return json({ type: 4, data: { flags: 64, content: "⚠️ このボタンは利用できません。" } });
}

function feedbackModalSubmit(interaction, env = {}, ctx = null) {
  const kind = String(interaction.data?.custom_id || "").split("|")[1] || "question";
  if (kind === "aircraft-request") {
    const registration = String(interaction.data?.components?.[0]?.components?.[0]?.value || "").trim();
    if (!ctx || typeof ctx.waitUntil !== "function") {
      return json({ type: 4, data: { flags: 64, content: "⚠️ 申請処理を開始できませんでした。もう一度お試しください。" } });
    }
    ctx.waitUntil(processAircraftRequestSubmit(interaction, env, registration));
    return json({ type: 5, data: { flags: 64 } });
  }
  const body = String(interaction.data?.components?.[0]?.components?.[0]?.value || "").trim();
  return feedbackBridge(interaction, kind, body);
}

function aircraftRequestButton(action, requesterId, icao24, registration) {
  return ["aircraft_request", action, requesterId, icao24, encodeURIComponent(String(registration).toUpperCase())].join("|");
}

async function discordBotRequest(env, path, init = {}) {
  const token = String(env.DISCORD_BOT_TOKEN || "").trim();
  if (!token) throw new Error("DISCORD_BOT_TOKEN is not configured in Worker");
  const response = await trackedWorkerFetch(env, "Discord API", `${DISCORD_API}${path}`, {
    ...init,
    headers: {
      authorization: `Bot ${token}`,
      "content-type": "application/json",
      "user-agent": UA,
      ...(init.headers || {}),
    },
    signal: init.signal || AbortSignal.timeout(8000),
  });
  if (!response.ok) throw new Error(`Discord API failed: ${response.status} ${await response.text()}`);
  if (response.status === 204) return null;
  return response.json();
}

async function sendRequesterDm(env, requesterId, content) {
  const dm = await discordBotRequest(env, "/users/@me/channels", {
    method: "POST",
    body: JSON.stringify({ recipient_id: String(requesterId) }),
  });
  await discordBotRequest(env, `/channels/${dm.id}/messages`, {
    method: "POST",
    body: JSON.stringify({ content: String(content).slice(0, 2000), allowed_mentions: { parse: [] } }),
  });
}

async function hasPendingAircraftRequest(env, adminChannelId, icao24) {
  try {
    const messages = await discordBotRequest(env, `/channels/${adminChannelId}/messages?limit=100`);
    return Array.isArray(messages) && messages.some((message) =>
      (message.components || []).some((row) => (row.components || []).some((component) => {
        const parts = String(component.custom_id || "").split("|");
        return parts[0] === "aircraft_request" && parts[1] === "approve"
          && String(parts[3] || "").toLowerCase() === icao24;
      })),
    );
  } catch (err) {
    console.error("pending aircraft request check failed:", err?.message || err);
    return false;
  }
}

function aircraftRequestReviewEmbed({ requesterId, requesterName, registration, icao24, details }) {
  const yearLabel = details.year
    ? `${details.year}（${details.yearSource === "manufacture" ? "製造年" : "初飛行年"}）`
    : "不明";
  return {
    title: "🛩️ サーバー監視機体の追加要望",
    description: "内容を確認し、サーバー全体の検知対象へ追加するか選んでください。",
    color: 0xf1c40f,
    fields: [
      { name: "申請者", value: `${requesterName || "Discordユーザー"}\nID: \`${requesterId}\``, inline: true },
      { name: "登録記号", value: `\`${registration}\``, inline: true },
      { name: "ICAO24", value: `\`${icao24}\``, inline: true },
      { name: "機種", value: String(details.type || UNKNOWN_TYPE).slice(0, 1024), inline: false },
      { name: "運航会社・所有者", value: String(details.operator || "不明").slice(0, 1024), inline: true },
      { name: "登録国", value: String(details.country || "不明").slice(0, 1024), inline: true },
      { name: "製造・初飛行", value: yearLabel, inline: true },
    ],
    footer: { text: "承認するとGitHub上のサーバー全体watchlistへ追加され、申請者へDMします。" },
    timestamp: new Date().toISOString(),
  };
}

async function processAircraftRequestSubmit(interaction, env, rawRegistration = "") {
  const sourceChannelId = String(env.FEEDBACK_SOURCE_CHANNEL_ID || DEFAULT_FEEDBACK_SOURCE_CHANNEL_ID).trim();
  const requesterId = String(interaction.member?.user?.id || interaction.user?.id || "");
  try {
    if (sourceChannelId && String(interaction.channel_id || "") !== sourceChannelId) {
      throw new Error("この申請は質問・改善要望チャンネルから送信してください。");
    }
    if (!requesterId) throw new Error("申請者を確認できませんでした。");
    const compact = normalizeRegistration(rawRegistration);
    if (!/^[A-Z0-9]{3,12}$/.test(compact)) {
      throw new Error("機体番号は英数字とハイフンで入力してください（例: JA738B / G-EZBZ）。");
    }
    const icao24 = await lookupIcao24(rawRegistration, env);
    if (!icao24) {
      throw new Error(`\`${String(rawRegistration).toUpperCase()}\` のICAO24を確認できませんでした。登録記号を確認してください。`);
    }
    const [{ data: watchlist }, details] = await Promise.all([
      readWatchlist(env),
      lookupAircraftDetails(icao24, env),
    ]);
    const registration = String(details.registration || rawRegistration).trim().toUpperCase();
    const existing = Object.entries(watchlist).find(([hex, value]) => (
      hex.toLowerCase() === icao24 || normalizeRegistration(normalize(value).label) === normalizeRegistration(registration)
    ));
    if (existing) {
      await editOriginal(interaction, {
        content: `ℹ️ \`${normalize(existing[1]).label}\` (${existing[0]}) はサーバー全体の検知対象に登録済みです。`,
        components: [],
      });
      return;
    }
    const adminChannelId = String(env.FEEDBACK_DESTINATION_CHANNEL_ID || DEFAULT_FEEDBACK_DESTINATION_CHANNEL_ID).trim();
    if (await hasPendingAircraftRequest(env, adminChannelId, icao24)) {
      await editOriginal(interaction, {
        content: `ℹ️ \`${registration}\` (${icao24}) は既に管理者の確認待ちです。結果が確定するまでお待ちください。`,
        components: [],
      });
      return;
    }
    const requesterName = String(
      interaction.member?.nick
      || interaction.member?.user?.global_name
      || interaction.member?.user?.username
      || interaction.user?.global_name
      || interaction.user?.username
      || "Discordユーザー",
    );
    await discordBotRequest(env, `/channels/${adminChannelId}/messages`, {
      method: "POST",
      body: JSON.stringify({
        embeds: [aircraftRequestReviewEmbed({ requesterId, requesterName, registration, icao24, details })],
        components: [{ type: 1, components: [
          {
            type: 2, style: 3, label: "サーバー監視へ追加", emoji: { name: "✅" },
            custom_id: aircraftRequestButton("approve", requesterId, icao24, registration),
          },
          {
            type: 2, style: 4, label: "見送る", emoji: { name: "❌" },
            custom_id: aircraftRequestButton("reject", requesterId, icao24, registration),
          },
        ] }],
        allowed_mentions: { parse: [] },
      }),
    });
    await editOriginal(interaction, {
      content: `✅ \`${registration}\` (${icao24}) の追加要望を管理者へ送りました。結果はDMで届きます。`,
      components: [],
    });
  } catch (err) {
    console.error("aircraft request submit failed:", (err && err.stack) || err);
    const message = String(err?.message || "");
    const safeMessage = message.startsWith("Discord API failed") || message.includes("DISCORD_BOT_TOKEN")
      ? "現在、追加要望を受け付けられません。管理者へお知らせください。"
      : message || "追加要望の送信に失敗しました。もう一度お試しください。";
    await editOriginal(interaction, { content: `⚠️ ${safeMessage}`, components: [] });
  }
}

function aircraftRequestDecisionMessage(interaction, text, color) {
  const embeds = Array.isArray(interaction.message?.embeds)
    ? interaction.message.embeds.map((embed, index) => index === 0
      ? { ...embed, color, footer: { text }, timestamp: new Date().toISOString() }
      : embed)
    : [];
  return { content: `**${text}**`, embeds, components: [], allowed_mentions: { parse: [] } };
}

async function processAircraftRequestDecision(interaction, env) {
  const [, action, requesterId, rawIcao24, rawRegistration] =
    String(interaction.data?.custom_id || "").split("|");
  const icao24 = String(rawIcao24 || "").toLowerCase();
  const registration = decodeURIComponent(String(rawRegistration || "")).toUpperCase();
  try {
    if (!/^(approve|reject)$/.test(action || "") || !/^\d{15,22}$/.test(requesterId || "")
        || !HEX6.test(icao24) || !/^[A-Z0-9-]{3,20}$/.test(registration)) {
      throw new Error("invalid aircraft request custom_id");
    }
    if (action === "reject") {
      let dmNote = "";
      try {
        await sendRequesterDm(env, requesterId,
          `❌ 申請した機体 \`${registration}\` は、今回はサーバー全体の検知対象へ追加されませんでした。`);
      } catch (err) {
        console.error("aircraft request reject DM failed:", err?.message || err);
        dmNote = "（申請者へのDM送信には失敗しました）";
      }
      await editOriginal(interaction, aircraftRequestDecisionMessage(
        interaction, `❌ ${registration} の追加を見送りました。${dmNote}`, 0xe74c3c,
      ));
      return;
    }

    const details = await lookupAircraftDetails(icao24, env);
    const typeName = details.type || UNKNOWN_TYPE;
    const outcome = await updateWatchlist(env, (watchlist) => {
      const existing = Object.entries(watchlist).find(([hex, value]) => (
        hex.toLowerCase() === icao24 || normalizeRegistration(normalize(value).label) === normalizeRegistration(registration)
      ));
      if (existing) return { changed: false, existing: normalize(existing[1]).label };
      watchlist[icao24] = { label: registration, type: typeName };
      return { changed: true };
    }, `watchlist: approve requested aircraft ${registration}`);

    const resultText = outcome.existing
      ? `ℹ️ ${outcome.existing} は既にサーバー監視へ登録済みでした。`
      : `✅ ${registration} (${icao24} / ${typeName}) をサーバー監視へ追加しました。`;
    let dmNote = "";
    try {
      await sendRequesterDm(env, requesterId, outcome.existing
        ? `ℹ️ 申請した機体 \`${outcome.existing}\` は、サーバー全体の検知対象に登録済みです。`
        : `✅ 申請した機体 \`${registration}\` (${typeName}) が、サーバー全体の検知対象へ追加されました。`);
    } catch (err) {
      console.error("aircraft request approval DM failed:", err?.message || err);
      dmNote = "（申請者へのDM送信には失敗しました）";
    }
    await editOriginal(interaction, aircraftRequestDecisionMessage(
      interaction, `${resultText}${dmNote}`, outcome.existing ? 0x95a5a6 : 0x2ecc71,
    ));
  } catch (err) {
    console.error("aircraft request decision failed:", (err && err.stack) || err);
    await editOriginal(interaction, {
      content: "⚠️ 処理に失敗しました。ボタンは残しているため、少し待ってから再度お試しください。",
      embeds: interaction.message?.embeds || [],
      components: interaction.message?.components || [],
      allowed_mentions: { parse: [] },
    });
  }
}

function channelPanelBridge(interaction, panel, operation, args = []) {
  const userId = String(interaction.member?.user?.id || interaction.user?.id || "");
  const messageId = String(interaction.message?.id || "");
  const values = args.map((value) => encodeURIComponent(String(value || "").trim()));
  while (values.length < 2) values.push("");
  return json({ type: 4, data: {
    content: ["__CHANNEL_PANEL__", userId, panel, operation, values[0], values[1], messageId].join("|"),
    allowed_mentions: { parse: [] },
  } });
}

function handlePhotoButton(interaction) {
  const action = String(interaction.data?.custom_id || "").split(":")[1] || "";
  if (action === "help") return json({ type: 4, data: { flags: 64, content:
    "📖 **ボタンの説明**\n" +
    "📖 **ボタンの説明・投稿方法**：この案内と写真の書き方を表示します。\n" +
    "🛩️ **機体情報を調べる**：登録記号またはICAO24から機体の詳細を調べます。\n" +
    "🔄 **最新位置へ移動**：管理者がパネルをチャンネルの一番下へ移動します。\n\n" +
    "📸 **投稿方法**\n写真を添付し、本文を次の順に書いてください。\n`JA784A`\n`成田空港`\n`夕方の光がきれいでした！`\n\nBotが機体情報付きのスレッドを自動作成します。"
  } });
  if (action === "refresh") {
    return isAdministrator(interaction) ? channelPanelBridge(interaction, "photo", "refresh")
      : json({ type: 4, data: { flags: 64, content: "⛔ パネルの移動は管理者だけが実行できます。" } });
  }
  return json({ type: 4, data: { flags: 64, content: "⚠️ このボタンは利用できません。" } });
}

function equipmentServerModal(action) {
  if (action === "add") return { custom_id: "equipment_server_modal|add", title: "サーバー機材通知を追加", components: [
    textInput("flight", "便名", "例: JL12", true, 12),
    textInput("equipment", "機材コード", "例: B77W", true, 12),
  ] };
  if (action === "remove") return { custom_id: "equipment_server_modal|remove", title: "サーバー機材通知を解除", components: [
    textInput("rule_id", "登録ID", "例: 1", true, 8),
  ] };
  return null;
}

function handleEquipmentServerButton(interaction) {
  if (!isAdministrator(interaction)) return json({ type: 4, data: { flags: 64, content: "⛔ 管理者だけが使用できます。" } });
  const action = String(interaction.data?.custom_id || "").split(":")[1] || "";
  if (action === "add" || action === "remove") return json({ type: 9, data: equipmentServerModal(action) });
  if (action === "list" || action === "refresh") return channelPanelBridge(interaction, "equipment", action);
  if (action === "help") return json({ type: 4, data: { flags: 64, content:
    "📖 **ボタンの説明**\n" +
    "➕ **機材投入通知を追加**：便名と機材コードを登録します。\n" +
    "📋 **登録便を見る**：現在登録されている通知条件を表示します。\n" +
    "🗑️ **機材投入通知を解除**：登録IDを指定して解除します。\n" +
    "📖 **ボタンの説明**：この案内を表示します。\n" +
    "🔄 **最新位置へ移動**：パネルをチャンネルの一番下へ移動します。\n\n" +
    "指定した便に指定機材が実際に投入されたことをADS-Bで確認すると、このチャンネルへ通知します。予定表ではなく飛行中の実機情報を約2分ごとに確認します。"
  } });
  return json({ type: 4, data: { flags: 64, content: "⚠️ このボタンは利用できません。" } });
}

function equipmentServerModalSubmit(interaction) {
  if (!isAdministrator(interaction)) return json({ type: 4, data: { flags: 64, content: "⛔ 管理者だけが使用できます。" } });
  const action = String(interaction.data?.custom_id || "").split("|")[1] || "";
  const values = {};
  for (const row of interaction.data?.components || []) {
    for (const field of row.components || []) values[field.custom_id] = String(field.value || "").trim();
  }
  return action === "add" ? channelPanelBridge(interaction, "equipment", "add", [values.flight, values.equipment])
    : action === "remove" ? channelPanelBridge(interaction, "equipment", "remove", [values.rule_id])
    : json({ type: 4, data: { flags: 64, content: "⚠️ 入力内容を処理できません。" } });
}

// ============ Discordの署名検証 ============

function hexToBytes(hex) {
  const out = new Uint8Array(hex.length / 2);
  for (let i = 0; i < out.length; i++) out[i] = parseInt(hex.slice(i * 2, i * 2 + 2), 16);
  return out;
}

async function verifyDiscordRequest(request, body, publicKeyHex) {
  const signature = request.headers.get("X-Signature-Ed25519");
  const timestamp = request.headers.get("X-Signature-Timestamp");
  if (!signature || !timestamp || !publicKeyHex) return false;
  if (!/^[0-9a-fA-F]+$/.test(signature) || signature.length % 2 !== 0) return false;

  const data = new TextEncoder().encode(timestamp + body);
  const keyBytes = hexToBytes(publicKeyHex);
  const sigBytes = hexToBytes(signature);

  // Cloudflare Workers は標準の "Ed25519" と、従来の "NODE-ED25519" の両方に対応している
  for (const algo of [{ name: "Ed25519" }, { name: "NODE-ED25519", namedCurve: "NODE-ED25519" }]) {
    try {
      const key = await crypto.subtle.importKey("raw", keyBytes, algo, false, ["verify"]);
      return await crypto.subtle.verify(algo.name, key, sigBytes, data);
    } catch {
      // この名前に対応していない環境。次の名前を試す
    }
  }
  return false;
}

// ============ コマンドの振り分け ============

async function processCommand(interaction, env) {
  let message;
  try {
    message = await withTimeout(
      runCommand(interaction, env),
      COMMAND_TIMEOUT_MS,
      "command timed out",
    );
  } catch (err) {
    console.error("command failed:", (err && err.stack) || err);
    message = { content: TEMPORARILY_UNAVAILABLE };
  }
  await editOriginal(interaction, message);
  for (const followup of message.followups || []) {
    await sendFollowup(interaction, followup);
  }
}

function withTimeout(promise, timeoutMs, message = "operation timed out") {
  let timer;
  const timeout = new Promise((_, reject) => {
    timer = setTimeout(() => reject(new Error(message)), timeoutMs);
  });
  return Promise.race([promise, timeout]).finally(() => clearTimeout(timer));
}

function visibleMessageData(message, extra = {}) {
  const { followups: _followups, ...visible } = message || {};
  const payload = { allowed_mentions: { parse: [] }, ...extra, ...visible };
  if (payload.content) payload.content = payload.content.slice(0, 2000);
  return payload;
}

async function directListResponse(interaction, env, ctx, responseOptions = {}) {
  const includeComponents = responseOptions.includeComponents !== false;
  const includeLiveries = responseOptions.includeLiveries !== false;
  let message;
  try {
    message = await withTimeout(
      cmdList(optionsOf(interaction), env, { immediate: true, ctx, includeLiveries }),
      INTERACTION_RESPONSE_TIMEOUT_MS,
      "list response timed out",
    );
  } catch (err) {
    console.error("direct list failed:", (err && err.stack) || err);
    message = { content: TEMPORARILY_UNAVAILABLE, components: [] };
  }
  const visible = visibleMessageData(message, { flags: 64 });
  if (!includeComponents) delete visible.components;
  return json({ type: 4, data: visible });
}

async function processListFilterModal(interaction, env, ctx) {
  let message;
  try {
    message = await withTimeout(
      cmdList(optionsOf(interaction), env, {
        immediate: true,
        ctx,
        includeLiveries: false,
      }),
      INTERACTION_RESPONSE_TIMEOUT_MS,
      "list filter modal timed out",
    );
  } catch (err) {
    console.error("list filter modal failed:", (err && err.stack) || err);
    message = { content: TEMPORARILY_UNAVAILABLE, components: [] };
  }
  await editOriginal(interaction, message);
}

async function handleListPageInteraction(interaction, env, ctx) {
  let message;
  try {
    const customId = String(interaction.data?.custom_id || "");
    const parts = customId.split("|");
    const isSelect = parts[0] === "listselect";
    const selected = isSelect ? interaction.data?.values?.[0] : parts[1];
    let aircraft = "";
    try {
      aircraft = decodeURIComponent(parts[isSelect ? 1 : 2] || "");
    } catch {
      aircraft = "";
    }
    message = await withTimeout(
      cmdList({ page: Number(selected) || 1, aircraft }, env, { immediate: true, ctx }),
      INTERACTION_RESPONSE_TIMEOUT_MS,
      "list page response timed out",
    );
  } catch (err) {
    console.error("direct list page failed:", (err && err.stack) || err);
    message = { content: TEMPORARILY_UNAVAILABLE, components: [] };
  }
  return json({ type: 7, data: visibleMessageData(message) });
}

async function processListPageButton(interaction, env) {
  try {
    const customId = String(interaction.data?.custom_id || "");
    const parts = customId.split("|");
    const isSelect = parts[0] === "listselect";
    const selected = isSelect
      ? interaction.data?.values?.[0]
      : parts[1];
    let aircraft = "";
    try {
      aircraft = decodeURIComponent(parts[isSelect ? 1 : 2] || "");
    } catch {
      aircraft = "";
    }
    const message = await cmdList({ page: Number(selected) || 1, aircraft }, env);
    await editOriginal(interaction, message);
  } catch (err) {
    console.error("list page failed:", (err && err.stack) || err);
    await editOriginal(interaction, {
      content: TEMPORARILY_UNAVAILABLE,
      components: [],
    });
  }
}

async function processAirportAllButton(interaction, env) {
  try {
    const [, code, direction, hoursText, dateText, startTimeText, mode] =
      String(interaction.data?.custom_id || "").split("|");
    const filterLine = String(interaction.message?.content || "")
      .split("\n")
      .find((line) => line.startsWith("絞り込み:")) || "";
    const filters = {};
    for (const part of filterLine.replace(/^絞り込み:\s*/, "").split(" / ")) {
      if (part.startsWith("航空会社: ")) filters.airline = part.slice(6).trim();
      if (part.startsWith("機種: ")) filters.aircraft = part.slice(4).trim();
    }
    const message = await cmdAirport({
      airport: code,
      type: direction,
      hours: Number(hoursText) || 3,
      date: dateText === "-" ? "" : dateText,
      start_time: startTimeText === "-" ? "" : startTimeText,
      airline: filters.airline || "",
      aircraft: filters.aircraft || "",
      watchlist_only: mode === "watchlist",
      show_all: true,
    }, env);
    await editOriginal(interaction, message);
    for (const followup of message.followups || []) {
      await sendFollowup(interaction, { flags: 64, ...followup });
    }
  } catch (err) {
    console.error("airport all button failed:", (err && err.stack) || err);
    await editOriginal(interaction, {
      content: TEMPORARILY_UNAVAILABLE,
      components: [],
    });
  }
}

async function processWatchAddButton(interaction, env) {
  let message;
  try {
    const [, icao24, registration] = String(interaction.data.custom_id || "").split("|");
    if (!HEX6.test(icao24 || "") || !registration) throw new Error("invalid watchadd custom_id");
    const typeName = (await lookupAircraftType(icao24, env)) || UNKNOWN_TYPE;
    const outcome = await updateWatchlist(env, (wl) => {
      if (wl[icao24] !== undefined) {
        return { changed: false, existing: normalize(wl[icao24]).label };
      }
      wl[icao24] = { label: registration.toUpperCase(), type: typeName };
      return { changed: true };
    }, `watchlist: add ${registration.toUpperCase()}`);
    message = outcome.existing
      ? { content: `ℹ️ \`${outcome.existing}\` (${icao24}) は既に登録済みです。`, components: [] }
      : { content: `✅ \`${registration.toUpperCase()}\` (${icao24} / ${typeName}) をwatchlistに追加しました。`, components: [] };
  } catch (err) {
    console.error("watchadd button failed:", (err && err.stack) || err);
    message = { content: "⚠️ 登録に失敗しました。もう一度検索してください。", components: [] };
  }
  await editOriginal(interaction, message);
}

async function processSearchPageButton(interaction, env) {
  try {
    const [, offsetText, encodedQuery, encodedAirline = ""] = String(interaction.data.custom_id || "").split("|");
    const offset = Math.max(0, Number(offsetText) || 0);
    const query = decodeURIComponent(encodedQuery || "");
    const airline = decodeURIComponent(encodedAirline || "");
    if (!query) throw new Error("missing search query");
    const r = await gh(env, "/dispatches", {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({
        event_type: "lookup",
        client_payload: { op: "search", args: [query, airline, offset], channel_id: interaction.channel_id },
      }),
    });
    if (r.status !== 204) throw new Error(`dispatch failed: ${r.status} ${await r.text()}`);
  } catch (err) {
    console.error("search next page failed:", (err && err.stack) || err);
  }
}

async function processInfoPageButton(interaction, env) {
  try {
    const [, offsetText, encodedQuery] = String(interaction.data.custom_id || "").split("|");
    const offset = Math.max(0, Number(offsetText) || 0);
    const query = decodeURIComponent(encodedQuery || "");
    if (!query) throw new Error("missing info query");
    const r = await gh(env, "/dispatches", {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({
        event_type: "lookup",
        client_payload: { op: "info_search", args: [query, offset], channel_id: interaction.channel_id },
      }),
    });
    if (r.status !== 204) throw new Error(`dispatch failed: ${r.status} ${await r.text()}`);
  } catch (err) {
    console.error("info next page failed:", (err && err.stack) || err);
  }
}

async function processInfoButton(interaction, env) {
  try {
    const [, rawIcao24, encodedRegistration = "", encodedType = "", encodedYear = ""] =
      String(interaction.data.custom_id || "").split("|");
    const icao24 = String(rawIcao24 || "").toLowerCase();
    if (!HEX6.test(icao24)) throw new Error("invalid info custom_id");
    const message = await cmdInfo({
      aircraft: icao24,
      registration_hint: decodeURIComponent(encodedRegistration || ""),
      type_hint: decodeURIComponent(encodedType || ""),
      year_hint: decodeURIComponent(encodedYear || ""),
    }, env, interaction);
    await editOriginal(interaction, message);
  } catch (err) {
    console.error("info button failed:", (err && err.stack) || err);
    await editOriginal(interaction, { content: TEMPORARILY_UNAVAILABLE, embeds: [], components: [] });
  }
}

async function editOriginal(interaction, message) {
  const payload = visibleMessageData(message);
  const url = `${DISCORD_API}/webhooks/${interaction.application_id}/${interaction.token}/messages/@original`;
  for (let attempt = 0; attempt < 2; attempt++) {
    try {
      const r = await trackedWorkerFetch(interaction[METRICS_ENV] || {}, "Discord API", url, {
        method: "PATCH",
        headers: { "content-type": "application/json", "user-agent": UA },
        body: JSON.stringify(payload),
        signal: AbortSignal.timeout(5000),
      });
      if (r.ok) return;
      console.error("editOriginal failed:", r.status, await r.text());
      if (r.status < 500 && r.status !== 429) return;
    } catch (err) {
      console.error("editOriginal failed:", err?.name, err?.message);
    }
  }
}

async function sendFollowup(interaction, message) {
  const privateFlags = interaction.data?.name === "airport" ? { flags: 64 } : {};
  const payload = { allowed_mentions: { parse: [] }, ...privateFlags, ...message };
  if (payload.content) payload.content = payload.content.slice(0, 2000);
  const r = await trackedWorkerFetch(interaction[METRICS_ENV] || {}, "Discord API", `${DISCORD_API}/webhooks/${interaction.application_id}/${interaction.token}`, {
    method: "POST",
    headers: { "content-type": "application/json", "user-agent": UA },
    body: JSON.stringify(payload),
  });
  if (!r.ok) console.error("sendFollowup failed:", r.status, await r.text());
}

function optionsOf(interaction) {
  const out = {};
  for (const o of interaction.data.options || []) out[o.name] = o.value;
  return out;
}

async function runCommand(interaction, env) {
  const o = optionsOf(interaction);
  switch (interaction.data.name) {
    case "add": return cmdAdd(o, env, interaction);
    case "aircraft-search": return cmdAircraftSearch(o, env, interaction);
    case "remove": return cmdRemove(o, env);
    case "find": return cmdFind(o, env);
    case "list": return cmdList(o, env);
    case "info": return cmdInfo(o, env, interaction);
    case "flight": return cmdFlight(o, env, interaction);
    case "airport": return cmdAirport(o, env);
    case "menu": return cmdMenu();
    case "priority": return cmdPriority(o, env);
    case "special": return cmdSpecial(o, env);
    case "special-list": return cmdSpecialList(env);
    case "nationwide": return cmdNationwide(o, env);
    default: return { content: "未対応のコマンドです。" };
  }
}

function cmdMenu() {
  return {
    content: "✈️ **航空機通知Botメニュー**\n目的に近いカテゴリを選んでください。機能は次の画面に整理されています。入力内容と結果は、基本的に実行した本人だけに表示されます。",
    components: [
      {
        type: 1,
        components: [
          { type: 2, style: 1, custom_id: "menu|category-search", emoji: { name: "🔍" }, label: "検索・運航情報" },
          { type: 2, style: 1, custom_id: "menu|category-watchlist", emoji: { name: "📋" }, label: "登録・一覧" },
          { type: 2, style: 2, custom_id: "menu|category-other", emoji: { name: "📖" }, label: "ヘルプ" },
          { type: 2, style: 2, custom_id: "menu|refresh", emoji: { name: "🔄" }, label: "最新位置へ移動" },
        ],
      },
      {
        type: 1,
        components: [
          { type: 2, style: 4, custom_id: "menu|admin", emoji: { name: "⚙️" }, label: "管理者専用の設定" },
          { type: 2, style: 3, custom_id: "admin|status", emoji: { name: "📊" }, label: "管理サイトを開く" },
        ],
      },
    ],
  };
}

async function handleMenuButton(interaction, env, ctx) {
  let action = String(interaction.data.custom_id || "").split("|")[1] || "";
  if (action === "select") action = String(interaction.data?.values?.[0] || "");
  const categoryMenus = {
    "category-search": {
      content: "🔍 **検索・運航情報**\n利用する機能を選んでください。",
      placeholder: "検索・運航機能を選択",
      options: [
        ["aircraft-search", "機体を検索して登録", "登録記号・便名・機種から検索", "🔍"],
        ["info", "1機の詳しい情報", "登録記号またはICAO24の詳細", "🛩️"],
        ["flight", "便名で飛行中を検索", "現在飛行中の便を検索", "🛫"],
        ["airport", "空港の発着予定", "現在または指定日付の到着・出発便を表示", "🏢"],
        ["airport-watchlist", "登録機の発着予定", "サーバー登録機だけの到着・出発便を表示", "📋"],
      ],
    },
    "category-watchlist": {
      content: "📋 **登録・一覧**\n表示方法を選んでください。",
      placeholder: "登録機の表示方法を選択",
      options: [
        ["list", "登録機の全一覧", "サーバーの登録機を全件表示", "📋"],
        ["list-filter", "登録機を機種で検索", "ICAO・IATAコードや機種名で絞る", "🔎"],
      ],
    },
    "category-other": {
      content: "📖 **ヘルプ**\n確認する項目を選んでください。",
      placeholder: "ヘルプを選択",
      options: [
        ["help", "機能の使い方", "各機能と入力例を表示", "📖"],
      ],
    },
  };
  if (categoryMenus[action]) {
    const menu = categoryMenus[action];
    return json({ type: 4, data: { flags: 64, content: menu.content, components: [{
      type: 1,
      components: [{
        type: 3,
        custom_id: "menu|select",
        placeholder: menu.placeholder,
        min_values: 1,
        max_values: 1,
        options: menu.options.map(([value, label, description, emoji]) => ({
          value, label, description, emoji: { name: emoji },
        })),
      }],
    }] } });
  }
  if (action === "admin") {
    return isAdministrator(interaction)
      ? json({ type: 4, data: { flags: 64, ...adminPanel() } })
      : json({ type: 4, data: { flags: 64, content: "⛔ 管理画面はサーバー管理者だけが使用できます。" } });
  }
  if (action === "refresh") {
    if (!isAdministrator(interaction)) {
      return json({ type: 4, data: { flags: 64, content: "⛔ メニューの移動はサーバー管理者だけが実行できます。" } });
    }
    ctx.waitUntil(refreshMenuMessage(interaction));
    return json({ type: 6 });
  }
  if (action === "help") {
    return json({ type: 4, data: {
      flags: 64,
      content: "✈️ **主な使い方**\n`機体を検索して登録`：登録記号・便名・機種から検索し、サーバー監視へ登録\n`1機の詳しい情報`：登録記号（小文字・ハイフンなし・一部分も可）またはICAO24の詳細を表示\n`便名で飛行中を検索`：現在ADS-Bで確認できる便を便名から検索\n`空港の発着予定`：現在から、または日付を指定して表示。期間の入力例は `2026-12-12 15:00 6`（空港現地時刻の15:00から6時間）。航空会社・機種でも絞り込めます。\n`登録機の全一覧`：サーバー監視に登録された機体を全件表示\n`登録機を機種で検索`：ICAO/IATAコードや機種名で登録機を絞り込み\n\n例：`B77W` / `77W` / `Boeing 777-300ER` / `A359` / `359`\n従来のスラッシュコマンドも引き続き利用できます。",
    } });
  }
  if (action === "list") {
    const synthetic = { ...interaction, data: { name: "list", options: [] } };
    return directListResponse(synthetic, env, ctx);
  }
  const modal = menuModal(action);
  return modal
    ? json({ type: 9, data: modal })
    : json({ type: 4, data: { flags: 64, content: "⚠️ このボタンは現在利用できません。" } });
}

async function safeHandleMenuButton(interaction, env, ctx, handler = handleMenuButton) {
  try {
    // メニューはDiscordの3秒制限内に必ず返す。awaitしておくことで、将来
    // ハンドラー内に非同期処理が追加されても例外をここで返信へ変換できる。
    return await handler(interaction, env, ctx);
  } catch (err) {
    console.error("menu button failed:", (err && err.stack) || err);
    return json({
      type: 4,
      data: {
        flags: 64,
        content: "⚠️ ボタンの応答に失敗しました。一時的な問題の可能性があります。少し待ってからもう一度お試しください。",
        allowed_mentions: { parse: [] },
      },
    });
  }
}

function adminPanel() {
  return {
    content: "⚙️ **航空機通知Bot 管理画面**\n操作の種類を選んでください。この画面と操作結果は管理者本人だけに表示されます。",
    components: [
      { type: 1, components: [
        { type: 3, custom_id: "admin|select-change", placeholder: "登録内容を変更", min_values: 1, max_values: 1, options: [
          { value: "add", label: "機体を追加", description: "サーバーのwatchlistへ登録", emoji: { name: "➕" } },
          { value: "remove", label: "機体を削除", description: "watchlistから登録を削除", emoji: { name: "🗑️" } },
          { value: "priority", label: "通知レベルを変更", description: "NORMAL・WATCH・SPECIALを設定", emoji: { name: "⭐" } },
          { value: "special", label: "期間限定SPECIALを設定", description: "指定期間だけSPECIALに変更", emoji: { name: "🚨" } },
          { value: "nationwide", label: "全国通知を設定", description: "日本周辺チャンネルへの通知を変更", emoji: { name: "🗾" } },
        ] },
      ] },
      { type: 1, components: [
        { type: 3, custom_id: "admin|select-view", placeholder: "確認・ヘルプ", min_values: 1, max_values: 1, options: [
          { value: "list", label: "登録機を見る", description: "watchlistを表示", emoji: { name: "📋" } },
          { value: "special-list", label: "SPECIAL機を見る", description: "現在SPECIALの機体を表示", emoji: { name: "🔎" } },
          { value: "watchlist-status", label: "watchlist同期", description: "GitHub版とMac版の同期状態を確認", emoji: { name: "🔄" } },
          { value: "help", label: "管理機能の説明", description: "各操作の説明を表示", emoji: { name: "📖" } },
        ] },
      ] },
    ],
  };
}

function adminModal(action) {
  const definitions = {
    add: { title: "機体を追加（複数可）", rows: [
      textInput("tail", "登録記号（空白・カンマ区切り）", "例: JA784A, JA01XJ, JA02XJ", true, 500),
      textInput("icao24", "ICAO24（省略可）", "例: 867F7C", false, 6),
      textInput("type", "機種（省略可）", "例: Boeing 787-8", false, 60),
    ] },
    remove: { title: "機体を削除（複数可）", rows: [textInput("target", "登録記号・ICAO24（空白・カンマ区切り）", "例: JA784A, JA01XJ, 867F7C", true, 500)] },
    priority: { title: "通知レベルを変更", rows: [
      textInput("aircraft", "登録記号またはICAO24", "例: JA784A", true, 20),
      textInput("level", "通知レベル", "NORMAL / WATCH / SPECIAL", true, 7),
    ] },
    special: { title: "期間SPECIALを設定", rows: [
      textInput("aircraft", "登録記号またはICAO24", "例: JA784A", true, 20),
      textInput("duration", "期間", "例: 30m / 24h / 7d", true, 10),
    ] },
    nationwide: { title: "全国通知を変更", rows: [
      textInput("aircraft", "登録記号またはICAO24", "例: JA784A", true, 20),
      textInput("enabled", "全国通知", "ON または OFF", true, 5),
    ] },
  };
  const definition = definitions[action];
  return definition ? { custom_id: `admin_modal|${action}`, title: definition.title, components: definition.rows } : null;
}

async function handleAdminButton(interaction, env, ctx) {
  if (!isAdministrator(interaction)) {
    return json({ type: 4, data: { flags: 64, content: "⛔ 管理者だけが使用できます。" } });
  }
  let action = String(interaction.data.custom_id || "").split("|")[1] || "";
  if (action.startsWith("select")) action = String(interaction.data?.values?.[0] || "");
  if (action === "help") {
    return json({ type: 4, data: { flags: 64, content:
      "📖 **管理画面のボタン説明**\n" +
      "➕ **機体を追加**：サーバーのwatchlistへ機体を登録します。\n" +
      "🗑️ **機体を削除**：watchlistから機体を削除します。\n" +
      "⭐ **通知レベルを変更**：NORMAL・WATCH・SPECIALを設定します。\n" +
      "🚨 **期間限定SPECIALを設定**：指定期間だけSPECIALにします。\n" +
      "🗾 **全国通知を設定**：日本周辺チャンネルへの通知をON/OFFします。\n" +
      "📋 **登録機を見る**：watchlistを表示します。\n" +
      "🔎 **SPECIAL機を見る**：現在SPECIALの機体を表示します。\n" +
      "🔄 **watchlist同期**：GitHub版とMac版の件数・同期時刻・バックアップ状態を管理者DMへ送ります。\n" +
      "📊 **管理サイトを開く**：一般コマンドのメインメニューからAPI使用量と実際の稼働状況を確認できます。\n" +
      "📖 **ボタンの説明**：この案内を表示します。"
    } });
  }
  if (action === "watchlist-status") {
    const userId = personalUserId(interaction);
    if (!/^\d+$/.test(userId)) {
      return json({ type: 4, data: { flags: 64, content: "⚠️ 管理者を確認できませんでした。" } });
    }
    // Mac側Botがこの短いメッセージを受け取り、照合・必要な自動修復後にDMする。
    return json({ type: 4, data: {
      content: `__WATCHLIST_STATUS__|${userId}\n⏳ watchlistの同期状態を確認しています。結果は管理者DMへ送ります。`,
      allowed_mentions: { parse: [] },
    } });
  }
  if (action === "status") {
    const url = await adminLink(env);
    if (!url) return json({ type: 4, data: { flags: 64, content: "⚠️ 管理サイトの認証設定を確認してください。" } });
    return json({ type: 4, data: { flags: 64,
      content: "📊 **航空機通知Bot 管理ダッシュボード**\n現在の監視状態、API使用量、通知状況を確認できます。リンクは1時間有効です。",
      components: [{ type: 1, components: [{ type: 2, style: 5, label: "管理サイトを開く", url }] }],
    } });
  }
  if (action === "list" || action === "special-list") {
    const synthetic = { ...interaction, data: { name: action, options: [] } };
    ctx.waitUntil(processCommand(synthetic, env));
    return json({ type: 5, data: { flags: 64 } });
  }
  const modal = adminModal(action);
  return modal
    ? json({ type: 9, data: modal })
    : json({ type: 4, data: { flags: 64, content: "⚠️ この管理操作は利用できません。" } });
}

async function refreshMenuMessage(interaction) {
  // 新しいメニューを先に作り、成功した場合だけ古いメニューを削除する。
  const created = await trackedWorkerFetch(interaction[METRICS_ENV] || {}, "Discord API", `${DISCORD_API}/webhooks/${interaction.application_id}/${interaction.token}?wait=true`, {
    method: "POST",
    headers: { "content-type": "application/json", "user-agent": UA },
    body: JSON.stringify({ allowed_mentions: { parse: [] }, ...cmdMenu() }),
  });
  if (!created.ok) {
    console.error("refresh menu create failed:", created.status, await created.text());
    return;
  }
  const removed = await trackedWorkerFetch(interaction[METRICS_ENV] || {}, "Discord API",
    `${DISCORD_API}/webhooks/${interaction.application_id}/${interaction.token}/messages/@original`,
    { method: "DELETE", headers: { "user-agent": UA } },
  );
  if (!removed.ok && removed.status !== 404) {
    console.error("refresh menu delete failed:", removed.status, await removed.text());
  }
}

function textInput(customId, label, placeholder, required = true, maxLength = 100) {
  return { type: 1, components: [{
    type: 4,
    custom_id: customId,
    label,
    style: 1,
    placeholder,
    required,
    max_length: maxLength,
  }] };
}

function splitBulkValues(value, limit = 20) {
  const values = [];
  const seen = new Set();
  for (const item of String(value || "").trim().split(/[\s,、，]+/u)) {
    const cleaned = item.trim();
    const key = cleaned.toUpperCase();
    if (!cleaned || seen.has(key)) continue;
    seen.add(key);
    values.push(cleaned);
    if (values.length >= limit) break;
  }
  return values;
}

function personalModal(action) {
  const definitions = {
    aircraft_add: { title: "全国監視に機体を一括追加", rows: [
      textInput("aircraft", "機体（空白・カンマ区切り）", "例: JA784A, JA01XJ, JA02XJ", true, 500),
      textInput("level", "通知レベル", "NORMAL または SPECIAL", true, 7),
    ] },
    aircraft_remove: { title: "全国監視から機体を一括削除", rows: [
      textInput("aircraft", "機体（空白・カンマ区切り）", "例: JA784A, JA01XJ, JA02XJ", true, 500),
    ] },
    region_add: { title: "地方指定の機体を一括追加", rows: [
      textInput("aircraft", "機体（空白・カンマ区切り）", "例: JA738B, JA01XJ", true, 500),
      textInput("region", "通知する地方", "例: 九州 / 関東 / 北海道", true, 20),
    ] },
    region_remove: { title: "地方指定の登録を一括削除", rows: [
      textInput("aircraft", "機体（空白・カンマ区切り）", "例: JA738B, JA01XJ", true, 500),
      textInput("region", "解除する地方", "例: 九州", true, 20),
    ] },
    destination_add: { title: "登録機＋到着空港を一括追加", rows: [
      textInput("aircraft", "機体（空白・カンマ区切り）", "例: A7-BBA, A7-BBC", true, 500),
      textInput("destination", "目的空港", "例: NRT / RJAA", true, 4),
      textInput("duration", "監視期限（空欄は無期限）", "例: 24h、7d、2026-12-31", false, 20),
    ] },
    destination_fleet_add: { title: "航空会社＋機種の行き先監視", rows: [
      textInput("airline", "航空会社名・ICAO・IATAコード", "例: FedEx / FDX / FX", true, 35),
      textInput("aircraft_type", "機種コード", "例: MD-11 / MD11 / B77W", true, 20),
      textInput("destination", "目的空港", "例: NRT / RJAA", true, 4),
      textInput("duration", "監視期限（空欄は無期限）", "例: 24h、7d、2026-12-31", false, 20),
    ] },
    destination_remove: { title: "行き先の設定を一括削除", rows: [
      textInput("rule_id", "登録ID（空白・カンマ区切り）", "例: 1, 2, 3", true, 200),
    ] },
    airport_add: { title: "監視する空港を一括追加", rows: [
      textInput("airport", "空港コード（空白・カンマ区切り）", "例: HND, NRT, CTS", true, 100),
      textInput("radius", "通知半径（km）", "例: 50", false, 3),
    ] },
    airport_remove: { title: "空港周辺の監視を一括解除", rows: [
      textInput("airport", "空港コード（空白・カンマ区切り）", "例: HND, NRT, CTS", true, 100),
    ] },
    equipment_add: { title: "便名＋機種を一括追加", rows: [
      textInput("flight", "便名（空白・カンマ区切り）", "例: JL12, JL14, JL16", true, 300),
      textInput("equipment", "機材コード", "例: B77W", true, 12),
      textInput("duration", "監視期限（空欄は無期限）", "例: 24h、7d、2026-12-31", false, 20),
    ] },
    equipment_remove: { title: "便名＋機種の設定を一括削除", rows: [
      textInput("rule_id", "登録ID（空白・カンマ区切り）", "例: 1, 2, 3", true, 200),
    ] },
  };
  const definition = definitions[action];
  return definition ? { custom_id: `personal_modal|${action}`, title: definition.title, components: definition.rows } : null;
}

function personalUserId(interaction) {
  return String(interaction.member?.user?.id || interaction.user?.id || "");
}

function cleanBridgeValue(value) {
  return String(value || "").replace(/[|\r\n]/g, " ").trim();
}

function personalBridge(interaction, operation, values = []) {
  const userId = personalUserId(interaction);
  if (!/^\d+$/.test(userId)) {
    return json({ type: 4, data: { flags: 64, content: "⚠️ 利用者を確認できませんでした。" } });
  }
  const payload = ["__PERSONAL_PANEL__", userId, operation, ...values.map(cleanBridgeValue)].join("|");
  return json({ type: 4, data: { content: payload, allowed_mentions: { parse: [] } } });
}

function personalAlertBridge(interaction, operation, values = []) {
  const userId = personalUserId(interaction);
  const actionId = String(interaction.id || "");
  if (!/^\d+$/.test(userId) || !/^\d+$/.test(actionId)) {
    return json({ type: 4, data: { flags: 64, content: "⚠️ 操作情報を確認できませんでした。" } });
  }
  // DiscordのBot返信そのものを無料の永続キューとして使う。Macが停止中でも
  // このメッセージが残り、Bot再接続時に処理される。
  const payload = ["__PERSONAL_ALERT__", userId, operation, actionId, ...values.map(cleanBridgeValue)].join("|");
  return json({ type: 4, data: {
    content: `⏳ 通知設定の変更を受け付けました。\n||${payload}||`,
    allowed_mentions: { parse: [] },
  } });
}

function personalAlertError(message) {
  return json({ type: 4, data: { flags: 64, content: message } });
}

function personalAlertIcao24(interaction) {
  for (const embed of interaction.message?.embeds || []) {
    for (const field of embed.fields || []) {
      if (String(field.name || "").toUpperCase() !== "ICAO24") continue;
      const match = String(field.value || "").match(/[0-9a-fA-F]{6}/);
      if (match) return match[0].toLowerCase();
    }
  }
  return "";
}

function clickedComponent(interaction) {
  const customId = String(interaction.data?.custom_id || "");
  for (const row of interaction.message?.components || []) {
    for (const component of row.components || []) {
      if (String(component.custom_id || "") === customId) return component;
    }
  }
  return null;
}

function handlePersonalAlertButton(interaction) {
  const parts = String(interaction.data?.custom_id || "").split("|");
  const action = parts[1] || "";
  const ownerId = parts[2] || "";
  const userId = personalUserId(interaction);
  if (!/^\d+$/.test(ownerId) || ownerId !== userId) {
    return personalAlertError("この通知は登録者本人だけが操作できます。");
  }
  if (action === "mute") {
    const duration = ["1h", "6h", "morning", "24h"].includes(parts[3]) ? parts[3] : "24h";
    return personalAlertBridge(interaction, "alert_mute", [duration]);
  }
  if (action === "stop") {
    const icao24 = HEX6.test(parts[3] || "") ? parts[3].toLowerCase() : personalAlertIcao24(interaction);
    const airport = String(parts[4] || "").toUpperCase();
    const region = String(parts[5] || "").toLowerCase();
    if (!icao24 && !airport && !region) return personalAlertError("⚠️ 対象の機体を確認できませんでした。");
    return personalAlertBridge(interaction, "alert_stop", [icao24, airport, region]);
  }
  return personalAlertError("⚠️ この通知操作には対応していません。");
}

function handleLegacyPersonalAlertButton(interaction) {
  // 旧通知のランダムcustom_idはラベルを見ないと操作を判別できない。
  // サーバー内の一般ボタンを誤認しないよう、DMかつ既知ラベルだけに限定する。
  if (interaction.guild_id) return null;
  const component = clickedComponent(interaction);
  const label = String(component?.label || "");
  if (label === "個人通知を24時間休止") {
    return personalAlertBridge(interaction, "alert_mute", ["24h"]);
  }
  if (label === "この機体の通知を停止" || /^(?:[A-Z0-9]{3,4})の空港通知を停止$/.test(label)) {
    const icao24 = personalAlertIcao24(interaction);
    const airport = label.match(/^([A-Z0-9]{3,4})の空港通知を停止$/)?.[1] || "";
    if (!icao24 && !airport) return personalAlertError("⚠️ 対象の機体を確認できませんでした。");
    return personalAlertBridge(interaction, "alert_stop", [icao24, airport]);
  }
  return null;
}

function lifecycleButtonSpec(interaction) {
  const parts = String(interaction.data?.custom_id || "").split("|");
  const [, kind, action, ownerId, rawTarget] = parts;
  const userId = personalUserId(interaction);
  if (interaction.guild_id || !/^\d+$/.test(ownerId || "") || ownerId !== userId) {
    return { ok: false, error: "この確認は管理者本人だけが操作できます。" };
  }
  if (!["livery", "retirement"].includes(kind) || !["remove", "keep"].includes(action)) {
    return { ok: false, error: "⚠️ この確認操作には対応していません。" };
  }
  const target = kind === "livery"
    ? normalizeRegistration(rawTarget)
    : String(rawTarget || "").toLowerCase();
  if ((kind === "livery" && !/^[A-Z0-9]{3,12}$/.test(target)) ||
      (kind === "retirement" && !HEX6.test(target))) {
    return { ok: false, error: "⚠️ 対象の機体を確認できませんでした。" };
  }
  return { ok: true, kind, action, ownerId, target };
}

async function processLifecycleButton(interaction, env, spec) {
  let resultText;
  try {
    if (spec.kind === "livery" && spec.action === "remove") {
      const outcome = await updateLiveries(env, (data) => {
        const key = Object.keys(data).find((value) => normalizeRegistration(value) === spec.target);
        if (!key) return { changed: false, missing: true };
        const removed = data[key];
        delete data[key];
        return { changed: true, removed };
      }, `livery: remove expired ${spec.target}`);
      resultText = outcome.missing
        ? `ℹ️ \`${spec.target}\` の特別塗装情報はすでに削除されています。`
        : `🎨 \`${spec.target}\` の特別塗装情報だけを削除しました。機体はwatchlistに残しています。`;
    } else if (spec.kind === "retirement" && spec.action === "remove") {
      const outcome = await updateWatchlist(env, (data) => {
        const key = Object.keys(data).find((value) => String(value).toLowerCase() === spec.target);
        if (!key) return { changed: false, missing: true };
        const removed = normalize(data[key]);
        delete data[key];
        return { changed: true, removed };
      }, `watchlist: remove retirement candidate ${spec.target}`);
      resultText = outcome.missing
        ? "ℹ️ 対象機はすでにwatchlistから削除されています。"
        : `🗑️ \`${outcome.removed.label}\` (${spec.target}) をwatchlistから削除しました。`;
    } else if (spec.kind === "livery") {
      resultText = `ℹ️ \`${spec.target}\` の特別塗装情報を残しました。`;
    } else {
      resultText = "ℹ️ 機体をwatchlistに残しました。約6か月後に再確認します。";
    }

    await editOriginal(interaction, { content: resultText, embeds: [], components: [] });
    const actionId = String(interaction.id || "");
    const payload = [
      "__LIFECYCLE__", spec.ownerId, spec.kind, spec.action, spec.target, actionId,
    ].join("|");
    await sendFollowup(interaction, {
      content: `⏳ Mac側の控えにも反映しています。\n||${payload}||`,
      allowed_mentions: { parse: [] },
    });
  } catch (err) {
    console.error("lifecycle button failed:", (err && err.stack) || err);
    await editOriginal(interaction, {
      content: "⚠️ 変更を反映できませんでした。しばらく待ってからもう一度押してください。",
      components: interaction.message?.components || [],
    });
  }
}

function handlePersonalPanelButton(interaction) {
  let action = String(interaction.data.custom_id || "").split(":")[1] || "";
  if (action === "select") action = String(interaction.data?.values?.[0] || "");
  const categoryMenus = {
    notifications: {
      content: "🔔 **個人通知を設定**\n設定する通知の種類を選んでください。",
      placeholder: "通知の種類を選択",
      options: [
        ["aircraft", "機体通知", "登録機を全国で検知したら通知", "✈️"],
        ["region", "地域指定通知", "登録機を指定地方で検知したら通知", "📍"],
        ["flight_route", "便・目的地通知", "機体の行き先や便の機材を通知", "🧭"],
        ["airport", "空港周辺通知", "指定空港の周辺で検知したら通知", "🏢"],
      ],
    },
    overview: {
      content: "📋 **登録・状態**\n確認または変更する項目を選んでください。",
      placeholder: "登録内容または通知条件を選択",
      options: [
        ["summary", "登録内容をまとめて確認", "登録数と通知状態を表示", "📋"],
        ["settings", "通知条件を確認・初期化", "現在の設定確認と絞り込み解除", "⚙️"],
      ],
    },
    support: {
      content: "🕘 **履歴・ヘルプ**\n表示する内容を選んでください。",
      placeholder: "履歴または使い方を選択",
      options: [
        ["history", "通知履歴を見る", "最近届いた個人通知を表示", "🕘"],
        ["help", "各機能の使い方", "個人設定の説明を表示", "📖"],
      ],
    },
    manage: {
      content: "⚙️ **その他の操作**\n実行する操作を選んでください。",
      placeholder: "パネル操作を選択",
      options: [
        ["refresh", "パネルを下へ移動", "最新の位置へパネルを移動", "🔄"],
        ["delete", "個人チャンネルを削除", "個人通知データもすべて削除", "🗑️"],
      ],
    },
  };
  if (categoryMenus[action]) {
    const menu = categoryMenus[action];
    return json({ type: 4, data: { flags: 64, content: menu.content, components: [{
      type: 1,
      components: [{
        type: 3,
        custom_id: "personal_panel:select",
        placeholder: menu.placeholder,
        min_values: 1,
        max_values: 1,
        options: menu.options.map(([value, label, description, emoji]) => ({
          value, label, description, emoji: { name: emoji },
        })),
      }],
    }] } });
  }
  if (action === "launcher_help") {
    return json({ type: 4, data: { flags: 64, content:
      "📖 **個人設定を作るパネル**\n" +
      "🔒 **自分専用の通知設定を作る**：本人とBotだけが見られる個人設定チャンネルを作ります。\n" +
      "🔄 **最新位置へ移動**：管理者がこのパネルをチャンネルの一番下へ移動します。\n" +
      "📖 **ボタンの説明**：この案内を表示します。"
    } });
  }
  if (action === "help") {
    return json({ type: 4, data: { flags: 64, content:
      "📖 **個人設定のボタン説明**\n" +
      "✈️ **全国で機体を監視**：登録機を日本国内のどこかで検出したら通知します。\n" +
      "📍 **地方限定で機体を監視**：登録機を選んだ地方で検出したときだけ通知します。例：JA738B＋九州。\n" +
      "🧭 **便・目的地を監視**：機体番号や航空会社＋機種で行き先を監視したり、特定便の機材を監視したりできます。\n" +
      "🏢 **空港周辺を監視**：指定空港の周辺で対象機を検出したら通知します。\n" +
      "⚙️ **通知条件を確認・初期化**：現在の設定確認と共通の絞り込み条件を初期化します。\n" +
      "🔔 **機能ごとのON/OFF**：各通知メニューを開き、その機能のON/OFFボタンで変更します。\n" +
      "📋 **登録内容をまとめて確認**：すべての登録数と通知状態を表示します。\n" +
      "🔄 **このパネルを下へ移動**：このパネルをチャンネルの一番下へ移動します。\n" +
      "🗑️ **個人チャンネルを削除**：チャンネルと個人通知データをすべて削除します。\n" +
      "📖 **各ボタンの使い方**：この案内を表示します。\n" +
      "🕘 **通知履歴を見る**：最近届いた個人通知を確認します。"
    } });
  }
  if (action === "create") {
    return personalBridge(interaction, "create");
  }
  if (action === "launcher_refresh") {
    return isAdministrator(interaction)
      ? personalBridge(interaction, "launcher_refresh")
      : json({ type: 4, data: { flags: 64, content: "⛔ パネルの移動はサーバー管理者だけが実行できます。" } });
  }
  if (action === "summary") return personalBridge(interaction, "summary");
  if (action === "history") return personalBridge(interaction, "history");
  if (action === "refresh") return personalBridge(interaction, "refresh");
  if (action === "delete") {
    return json({ type: 4, data: { flags: 64, content: "⚠️ **個人チャンネルを削除しますか？**\n全国の機体監視・地方限定の機体監視・登録機の目的地・空港周辺の監視・便名×機種・通知条件もすべて削除され、個人通知は停止します。この操作は元に戻せません。", components: [
      { type: 1, components: [
        { type: 2, style: 4, custom_id: "personal_action|channel_delete_confirm", emoji: { name: "🗑️" }, label: "チャンネルと個人データを削除" },
      ] },
    ] } });
  }
  if (action === "flight_route") {
    return json({ type: 4, data: { flags: 64, content:
      "🧭 **便・目的地の通知**\n" +
      "監視したい条件を選んでください。\n" +
      "🌍 行き先：機体番号または航空会社＋機種が一致し、指定空港へ向かうと通知\n" +
      "🔔 便名の機種：特定の便名に指定機種が入ると通知",
      components: [{ type: 1, components: [
        { type: 2, style: 1, custom_id: "personal_panel:destination", emoji: { name: "🌍" }, label: "行き先を監視" },
        { type: 2, style: 1, custom_id: "personal_panel:equipment", emoji: { name: "🔔" }, label: "便名に入る機種を監視" },
      ] }],
    } });
  }
  if (["aircraft", "region", "airport", "equipment"].includes(action)) {
    const labels = { aircraft: "✈️ **全国で機体を監視**", region: "📍 **地方限定で機体を監視**", airport: "🏢 **空港周辺を監視**", equipment: "🔔 **便名に入る機種を監視**" };
    const buttonLabels = {
      aircraft: ["全国監視に機体を追加", "全国監視の登録を見る", "全国監視から機体を削除", "全国監視をON/OFF"],
      region: ["地方指定の機体を追加", "地方指定の登録を見る", "地方指定の登録を削除", "地方限定監視をON/OFF"],
      airport: ["監視する空港を追加", "監視中の空港を見る", "空港周辺の監視を解除", "空港周辺監視をON/OFF"],
      equipment: ["便名＋機種を追加", "便名＋機種の設定を見る", "便名＋機種の設定を削除", "便名＋機種監視をON/OFF"],
    }[action];
    return json({ type: 4, data: { flags: 64, content: labels[action], components: [
      { type: 1, components: [
        { type: 2, style: 3, custom_id: `personal_action|${action}_add`, emoji: { name: "➕" }, label: buttonLabels[0] },
        { type: 2, style: 1, custom_id: `personal_action|${action}_list`, emoji: { name: "📋" }, label: buttonLabels[1] },
        { type: 2, style: 4, custom_id: `personal_action|${action}_remove`, emoji: { name: "🗑️" }, label: buttonLabels[2] },
        { type: 2, style: 2, custom_id: `personal_action|${action}_toggle`, emoji: { name: "🔔" }, label: buttonLabels[3] },
      ] },
    ] } });
  }
  if (action === "destination") {
    return json({ type: 4, data: { flags: 64, content: "🌍 **行き先を監視**\n登録機または航空会社＋機種を指定できます。", components: [
      { type: 1, components: [
        { type: 2, style: 3, custom_id: "personal_action|destination_add", emoji: { name: "🌍" }, label: "登録機＋到着空港を追加" },
        { type: 2, style: 3, custom_id: "personal_action|destination_fleet_add", emoji: { name: "✈️" }, label: "航空会社＋機種＋到着空港を追加" },
      ] },
      { type: 1, components: [
        { type: 2, style: 1, custom_id: "personal_action|destination_list", emoji: { name: "📋" }, label: "行き先の設定を見る" },
        { type: 2, style: 4, custom_id: "personal_action|destination_remove", emoji: { name: "🗑️" }, label: "行き先の設定を削除" },
        { type: 2, style: 2, custom_id: "personal_action|destination_toggle", emoji: { name: "🔔" }, label: "行き先監視をON/OFF" },
      ] },
    ] } });
  }
  if (action === "settings") {
    return json({ type: 4, data: { flags: 64, content: "⚙️ **通知条件の確認・初期化**\n通知のON/OFFは、それぞれの通知メニュー内で機能ごとに変更できます。", components: [
      { type: 1, components: [
        { type: 2, style: 1, custom_id: "personal_action|summary", emoji: { name: "📋" }, label: "現在の設定を見る" },
        { type: 2, style: 2, custom_id: "personal_action|filters_reset", emoji: { name: "↩️" }, label: "絞り込み条件を初期化" },
      ] },
    ] } });
  }
  return json({ type: 4, data: { flags: 64, content: "⚠️ この個人設定は利用できません。" } });
}

function handlePersonalPanelAction(interaction) {
  const action = String(interaction.data.custom_id || "").split("|")[1] || "";
  if (["aircraft_add", "aircraft_remove", "region_add", "region_remove", "destination_add", "destination_fleet_add", "destination_remove", "airport_add", "airport_remove", "equipment_add", "equipment_remove"].includes(action)) {
    return json({ type: 9, data: personalModal(action) });
  }
  if (["aircraft_list", "region_list", "destination_list", "airport_list", "equipment_list", "aircraft_toggle", "region_toggle", "destination_toggle", "airport_toggle", "equipment_toggle", "summary", "settings_toggle", "filters_reset"].includes(action)) {
    return personalBridge(interaction, action);
  }
  if (action === "channel_delete_confirm") return personalBridge(interaction, "channel_delete");
  return json({ type: 4, data: { flags: 64, content: "⚠️ この操作は利用できません。" } });
}

function personalModalSubmit(interaction) {
  const action = String(interaction.data.custom_id || "").split("|")[1] || "";
  const values = {};
  for (const row of interaction.data?.components || []) {
    for (const field of row.components || []) values[field.custom_id] = cleanBridgeValue(field.value);
  }
  const args = {
    aircraft_add: [values.aircraft, values.level || "NORMAL"],
    aircraft_remove: [values.aircraft],
    region_add: [values.aircraft, values.region],
    region_remove: [values.aircraft, values.region],
    destination_add: [values.aircraft, values.destination, ...(values.duration ? [values.duration] : [])],
    destination_fleet_add: [values.airline, values.aircraft_type, values.destination, ...(values.duration ? [values.duration] : [])],
    destination_remove: [values.rule_id],
    airport_add: [values.airport, values.radius || "50"],
    airport_remove: [values.airport],
    equipment_add: [values.flight, values.equipment, ...(values.duration ? [values.duration] : [])],
    equipment_remove: [values.rule_id],
  }[action];
  return args ? personalBridge(interaction, action, args)
    : json({ type: 4, data: { flags: 64, content: "⚠️ 入力内容を処理できません。" } });
}

function menuModal(action) {
  const definitions = {
    "aircraft-search": {
      title: "機体を検索",
      rows: [
        textInput("query", "検索する機体", "例: JA78 / 8691AA / JL12 / B77W", true, 50),
        textInput("airline", "航空会社（省略可）", "例: ANA / NH / JAL / JL", false, 20),
      ],
    },
    info: {
      title: "機体情報を表示",
      rows: [textInput("aircraft", "登録記号（一部分も可）またはICAO24", "例: JA784A / ja784a / JA78 / 867F7C", true, 20)],
    },
    "list-filter": {
      title: "サーバー登録機を機種で絞る",
      rows: [
        textInput("aircraft", "機種・ICAO/IATAコード", "例: B77W / 77W / A359 / 359", true, 40),
      ],
    },
    flight: {
      title: "運航中の便を検索",
      rows: [textInput("query", "便名・登録記号・ICAO24", "例: JL12 / JAL12 / JA784A", true, 50)],
    },
    airport: {
      title: "空港の発着予定",
      rows: [
        textInput("airport", "空港コード", "例: HND / RJTT", true, 4),
        textInput("type", "表示する便（省略可）", "both / arrival / departure", false, 9),
        textInput("period", "日付・開始時刻・時間数（省略可）", "例: 2026-12-12 / 2026-12-12 15:00 6 / 3", false, 32),
        textInput("airline", "航空会社（省略可）", "例: ANA / NH / JAL", false, 40),
        textInput("aircraft", "機種・ICAO/IATAコード", "例: B773 / 77W / A359 / 32Q", false, 40),
      ],
    },
    "airport-date": {
      title: "日付を指定して発着予定を表示",
      rows: [
        textInput("airport", "空港コード", "例: HND / RJTT", true, 4),
        textInput("date", "日付（空港の現地日付）", "例: 2026-10-03", true, 10),
        textInput("start_time", "開始時刻（省略時 00:00）", "例: 15:00", false, 5),
        textInput("hours", "時間範囲（省略時12・最大12時間）", "例: 6", false, 2),
        textInput("type", "表示する便（省略可）", "both / arrival / departure", false, 9),
      ],
    },
    "airport-airline": {
      title: "航空会社で発着予定を絞り込み",
      rows: [
        textInput("airport", "空港コード", "例: HND / RJTT", true, 4),
        textInput("airline", "航空会社名・コード", "例: ANA / NH / JAL / JL", true, 40),
        textInput("date", "日付（省略時は現在から）", "例: 2026-10-03", false, 10),
        textInput("type", "表示する便（省略可）", "both / arrival / departure", false, 9),
        textInput("hours", "時間範囲（1〜12時間）", "例: 3", false, 2),
      ],
    },
  };
  const definition = action === "airport-watchlist"
    ? { ...definitions.airport, title: "登録機の発着予定" }
    : definitions[action];
  if (!definition) return null;
  return { custom_id: `menu_modal|${action}`, title: definition.title, components: definition.rows };
}

function menuModalToCommand(interaction, command) {
  const values = {};
  for (const row of interaction.data?.components || []) {
    for (const field of row.components || []) values[field.custom_id] = String(field.value || "").trim();
  }
  const options = Object.entries(values)
    .filter(([, value]) => value !== "")
    .map(([name, value]) => {
      if (name === "hours") return { name, value: Number(value) };
      if (name === "enabled") return { name, value: ["on", "true", "1", "yes"].includes(value.toLowerCase()) };
      return { name, value };
    });
  if (command === "airport-watchlist") options.push({ name: "watchlist_only", value: true });
  const commandName = ["airport-date", "airport-airline", "airport-watchlist"].includes(command)
    ? "airport"
    : command === "list-filter" ? "list" : command;
  return { ...interaction, data: { name: commandName, options } };
}

async function cmdAircraftSearch(o, env, interaction) {
  const query = String(o.query || "").trim();
  const airline = String(o.airline || "").trim();
  if (query.replace(/[\s-]/g, "").length < 3) {
    return { content: "⚠️ 3文字以上入力してください。例: `/aircraft-search query:JA78`" };
  }
  return startSlowLookup(env, "search", [query, airline, 0], interaction, {
    failure: `❓ \`${query}\` に一致する機体を見つけられませんでした。`,
  });
}

async function cmdSpecial(o, env) {
  const aircraft = String(o.aircraft || "").trim();
  const match = String(o.duration || "24h").trim().match(/^(\d+)(m|h|d)$/i);
  if (!aircraft || !match) return { content: "⚠️ 期間は `30m` / `24h` / `7d` の形式で指定してください。" };
  const seconds = Number(match[1]) * ({m:60,h:3600,d:86400}[match[2].toLowerCase()]);
  const result = await updateWatchlist(env, (wl) => {
    const id = wl[aircraft.toLowerCase()] !== undefined ? aircraft.toLowerCase() : Object.keys(wl).find((x) => normalize(wl[x]).label.toUpperCase() === aircraft.toUpperCase());
    if (!id) return { changed:false };
    const entry = normalize(wl[id]);
    wl[id] = {
      ...(typeof wl[id] === "object" ? wl[id] : {}),
      label: entry.label,
      type: entry.type,
      priority: "SPECIAL",
      priority_after_special: entry.priority || "NORMAL",
      special_until: Date.now() / 1000 + seconds,
    };
    return { changed:true, id, label:entry.label, until:Math.floor(Date.now()/1000 + seconds) };
  }, `watchlist: special ${aircraft}`);
  return result.changed ? { content:`🚨 \`${result.label}\` (${result.id}) を <t:${result.until}:F> まで **SPECIAL** に設定しました。` } : { content:`⚠️ \`${aircraft}\` はwatchlistに見つかりませんでした。` };
}

async function cmdSpecialList(env) {
  const { data } = await readWatchlist(env);
  const now = Date.now() / 1000;
  const items = Object.entries(data).filter(([, value]) => {
    if (String(value?.priority || "NORMAL").toUpperCase() !== "SPECIAL") return false;
    const until = Number(value?.special_until || 0);
    return !until || until > now;
  });
  if (!items.length) return { content: "SPECIAL登録機はありません。" };
  return { content: `🚨 SPECIAL登録機\n${items.map(([id, value]) => {
    const label = normalize(value).label;
    return `\`${label}\` (${id})`;
  }).join("\n")}`.slice(0, 1990) };
}

async function cmdPriority(o, env) {
  const aircraft = String(o.aircraft || "").trim();
  const level = String(o.level || "").trim().toUpperCase();
  if (!aircraft || !["NORMAL", "WATCH", "SPECIAL"].includes(level)) return { content: "⚠️ aircraft と level を指定してください。" };
  const result = await updateWatchlist(env, (wl) => {
    const key = aircraft.toLowerCase();
    const id = wl[key] !== undefined ? key : Object.keys(wl).find((x) => normalize(wl[x]).label.toUpperCase() === aircraft.toUpperCase());
    if (!id) return { changed: false };
    const entry = normalize(wl[id]);
    wl[id] = { ...(typeof wl[id] === "object" ? wl[id] : {}), label: entry.label, type: entry.type, priority: level };
    return { changed: true, id, label: entry.label };
  }, `watchlist: priority ${aircraft} ${level}`);
  return result.changed ? { content: `✅ \`${result.label}\` (${result.id}) を **${level}** に設定しました。` } : { content: `⚠️ \`${aircraft}\` はwatchlistに見つかりませんでした。` };
}

async function cmdNationwide(o, env) {
  const aircraft = String(o.aircraft || "").trim();
  const enabled = o.enabled === true;
  if (!aircraft || typeof o.enabled !== "boolean") {
    return { content: "⚠️ aircraft と enabled を指定してください。" };
  }
  const result = await updateWatchlist(env, (wl) => {
    const key = aircraft.toLowerCase();
    const id = wl[key] !== undefined ? key : Object.keys(wl).find((x) => normalize(wl[x]).label.toUpperCase() === aircraft.toUpperCase());
    if (!id) return { changed: false };
    const entry = normalize(wl[id]);
    const original = typeof wl[id] === "object" ? wl[id] : {};
    wl[id] = { ...original, label: entry.label, type: entry.type };
    if (enabled) wl[id].nationwide_alert = true;
    else delete wl[id].nationwide_alert;
    return { changed: true, id, label: entry.label };
  }, `watchlist: nationwide ${aircraft} ${enabled ? "on" : "off"}`);
  if (!result.changed) return { content: `⚠️ \`${aircraft}\` はwatchlistに見つかりませんでした。` };
  return { content: `🗾 \`${result.label}\` (${result.id}) の全国通知を **${enabled ? "ON" : "OFF"}** にしました。` };
}

// ============ コマンド ============

async function cmdAdd(o, env, interaction) {
  const tails = splitBulkValues(o.tail).map((value) => value.toUpperCase());
  const tail = tails[0] || "";
  let icao24 = o.icao24 ? String(o.icao24).trim() : null;
  let typeName = o.type ? String(o.type).trim() : null;
  if (!tail) return { content: "⚠️ 使い方: `/add tail:<登録記号>`" };

  if (tails.length > 1) {
    if (icao24) {
      return { content: "⚠️ 複数登録ではICAO24欄を空欄にしてください。登録記号から自動取得します。" };
    }
    const resolved = await Promise.all(tails.map(async (registration) => {
      const hex = await lookupIcao24(registration);
      if (!hex) return { registration, error: "ICAO24を確認できませんでした" };
      const aircraftType = typeName || (await lookupAircraftType(hex, env)) || UNKNOWN_TYPE;
      return { registration, icao24: hex.toLowerCase(), type: aircraftType };
    }));
    const valid = resolved.filter((item) => item.icao24);
    let outcome = { changed: false, added: [], existing: [] };
    if (valid.length) {
      outcome = await updateWatchlist(env, (wl) => {
        const added = [];
        const existing = [];
        for (const item of valid) {
          if (wl[item.icao24] !== undefined) {
            existing.push(normalize(wl[item.icao24]).label);
          } else {
            wl[item.icao24] = { label: item.registration, type: item.type };
            added.push(item);
          }
        }
        return { changed: added.length > 0, added, existing };
      }, `watchlist: bulk add ${tails.length} aircraft`);
    }
    const lines = [
      ...outcome.added.map((item) => `✅ \`${item.registration}\` (${item.icao24} / ${item.type}) を追加。`),
      ...outcome.existing.map((label) => `ℹ️ \`${label}\`：登録済みです。`),
      ...resolved.filter((item) => item.error).map((item) => `⚠️ \`${item.registration}\`：${item.error}。`),
    ];
    return { content: `✈️ **watchlist一括登録結果**\n${lines.join("\n")}` };
  }

  // icao24の欄に機種名が書かれた場合(例: icao24=Boeing type=777)は、機種として扱う
  if (icao24 && !HEX6.test(icao24)) {
    typeName = typeName ? `${icao24} ${typeName}` : icao24;
    icao24 = null;
  }

  if (!icao24) {
    icao24 = await lookupIcao24(tail, env);
    if (!icao24) {
      // すぐには見つからない → GitHub Actionsで、60万機のデータベースを使って詳しく検索する
      return startSlowLookup(env, "add", [tail, ...(typeName ? [typeName] : [])], interaction, {
        failure: `⚠️ \`${tail}\` のicao24が自動取得できませんでした。` +
          `\`/add tail:${tail} icao24:<icao24>\` の形で手動指定してください。`,
      });
    }
  }
  icao24 = icao24.toLowerCase();
  if (!typeName) typeName = (await lookupAircraftType(icao24, env)) || UNKNOWN_TYPE;

  const outcome = await updateWatchlist(env, (wl) => {
    if (wl[icao24] !== undefined) return { changed: false, existing: normalize(wl[icao24]).label };
    wl[icao24] = { label: tail, type: typeName };
    return { changed: true };
  }, `watchlist: add ${tail}`);

  if (outcome.existing) return { content: `ℹ️ \`${outcome.existing}\` (${icao24}) は既に登録済みです。` };
  return { content: `✅ \`${tail}\` (${icao24} / ${typeName}) をwatchlistに追加しました。` };
}

async function cmdRemove(o, env) {
  const targets = splitBulkValues(o.target);
  const key = targets[0] || "";
  if (!key) return { content: "⚠️ 使い方: `/remove target:<登録記号 または icao24>`" };

  if (targets.length > 1) {
    const outcome = await updateWatchlist(env, (wl) => {
      const removed = [];
      const missing = [];
      for (const target of targets) {
        const lower = target.toLowerCase();
        const id = wl[lower] !== undefined
          ? lower
          : Object.keys(wl).find((icao24) => normalize(wl[icao24]).label.toUpperCase() === target.toUpperCase());
        if (!id) {
          missing.push(target);
          continue;
        }
        const { label } = normalize(wl[id]);
        delete wl[id];
        removed.push({ label, icao24: id });
      }
      return { changed: removed.length > 0, removed, missing };
    }, `watchlist: bulk remove ${targets.length} aircraft`);
    const lines = [
      ...outcome.removed.map((item) => `🗑️ \`${item.label}\` (${item.icao24}) を削除。`),
      ...outcome.missing.map((target) => `⚠️ \`${target}\`：見つかりません。`),
    ];
    return { content: `✈️ **watchlist一括削除結果**\n${lines.join("\n")}` };
  }

  const outcome = await updateWatchlist(env, (wl) => {
    const lower = key.toLowerCase();
    if (wl[lower] !== undefined) {
      const { label } = normalize(wl[lower]);
      delete wl[lower];
      return { changed: true, label, icao24: lower };
    }
    for (const [icao24, value] of Object.entries(wl)) {
      const { label } = normalize(value);
      if (label.toUpperCase() === key.toUpperCase()) {
        delete wl[icao24];
        return { changed: true, label, icao24 };
      }
    }
    return { changed: false };
  }, `watchlist: remove ${key}`);

  if (!outcome.changed) return { content: `⚠️ \`${key}\` はwatchlistに見つかりませんでした。` };
  return { content: `🗑️ \`${outcome.label}\` (${outcome.icao24}) をwatchlistから削除しました。` };
}

async function cmdFind(o, env) {
  const keyword = String(o.keyword || "").trim();
  if (!keyword) return { content: "⚠️ 使い方: `/find keyword:<キーワード>`" };
  const { data } = await readWatchlist(env);
  const upper = keyword.toUpperCase();
  const matches = [];
  for (const [icao24, value] of Object.entries(data)) {
    const { label, type } = normalize(value);
    if (label.toUpperCase().includes(upper) || icao24.toUpperCase().includes(upper)) {
      matches.push(`\`${label}\` (${icao24} / ${type})`);
    }
  }
  if (matches.length === 0) return { content: `「${keyword}」に一致する機体はありません。` };
  let text = matches.slice(0, PAGE_SIZE).join("\n");
  if (matches.length > PAGE_SIZE) text += `\n…他 ${matches.length - PAGE_SIZE} 件(キーワードを絞ってください)`;
  return { content: text };
}

async function cmdInfo(o, env, interaction = null) {
  const query = String(o.aircraft || "").trim().toUpperCase();
  if (!query) return { content: "⚠️ 使い方: 登録記号の全部または一部分、もしくはICAO24を入力してください。" };

  const compact = normalizeRegistration(query);
  if (compact.length < 3) {
    return { content: "⚠️ 登録記号の一部分で探す場合は、3文字以上入力してください。例: `JA78`" };
  }
  let data = {};
  try {
    ({ data } = await readWatchlist(env));
  } catch (err) {
    console.error("primary watchlist read failed in /info:", err?.message || err);
  }
  let icao24 = HEX6.test(compact) ? compact.toLowerCase() : null;
  let entry = icao24 ? data[icao24] : null;

  if (!entry) {
    const found = Object.entries(data).find(([id, value]) =>
      id.toUpperCase() === compact || normalizeRegistration(normalize(value).label) === compact,
    );
    if (found) {
      [icao24, entry] = found;
    }
  }
  // Cloudflare側のリポジトリ変数やブランチ設定が一時的にずれていても、
  // 公開中の正規watchlistを参照して登録機を見失わないようにする。
  if (!entry && !icao24) {
    const canonical = await readCanonicalWatchlist(env);
    const found = Object.entries(canonical).find(([id, value]) =>
      id.toUpperCase() === compact || normalizeRegistration(normalize(value).label) === compact,
    );
    if (found) {
      [icao24, entry] = found;
    }
  }
  if (!icao24) icao24 = await lookupIcao24(query, env);
  if (!icao24) {
    if (!interaction?.channel_id) return { content: `❓ \`${query}\` の機体情報は見つかりませんでした。` };
    return startSlowLookup(env, "info_search", [query, 0], interaction, {
      failure: `❓ \`${query}\` に一致する機体を見つけられませんでした。`,
    });
  }

  const normalized = entry ? normalize(entry) : { label: "", type: UNKNOWN_TYPE };
  const [details, liveAircraft] = await Promise.all([
    lookupAircraftDetails(icao24, env),
    adsbLookup("hex", icao24, env),
  ]);
  const registration = (
    normalized.label && normalized.label !== "?" ? normalized.label
      : details.registration || String(o.registration_hint || "").trim().toUpperCase() || query
  );
  const typeHint = String(o.type_hint || "").trim();
  const type = normalized.type !== UNKNOWN_TYPE ? normalized.type : details.type || typeHint || UNKNOWN_TYPE;
  const priority = effectivePriority(entry);
  const hintedYear = firstYear(o.year_hint);
  const year = details.year || hintedYear;
  const age = aircraftAge(year);
  const yearSource = details.year ? details.yearSource : hintedYear ? "database" : null;
  const yearNote = yearSource === "first-flight" ? "（初飛行年）" : "";
  const live = liveAircraft[0] || null;
  const status = live ? (live.alt_baro === "ground" ? "🟢 地上で受信中" : "🟢 飛行中") : "⚪ 現在位置を受信していません";
  const specialUntil = priority === "SPECIAL" && Number(entry?.special_until || 0) > Date.now() / 1000
    ? `（<t:${Math.floor(Number(entry.special_until))}:R>まで）`
    : "";
  const liveValue = live
    ? `${status}\nコールサイン: \`${String(live.flight || "不明").trim() || "不明"}\`` +
      (num(live.alt_baro) ? `\n高度: ${fmt0(live.alt_baro)} ft` : "") +
      (num(live.gs) ? `\n速度: ${fmt0(live.gs * 1.852)} km/h` : "")
    : status;
  const yearValue = year
    ? `${year}${yearNote}${age !== null ? `\n機齢 約${age}年` : ""}`
    : "現在の公開機体データでは確認できません";
  const watchValue = entry
    ? `👁️ 登録済み\n通知: **${priority}**${specialUntil}\n全国通知: **${entry?.nationwide_alert === true ? "ON" : "OFF"}**`
    : "未登録";
  const mapUrl = `https://globe.adsbexchange.com/?icao=${icao24}`;
  const refreshId = [
    "inforefresh",
    icao24,
    encodeURIComponent(registration).slice(0, 30),
    encodeURIComponent(typeHint || (type.length <= 12 ? type : "")).slice(0, 24),
    encodeURIComponent(year || ""),
  ].join("|").slice(0, 100);
  const buttons = [
    { type: 2, style: 1, custom_id: refreshId, emoji: { name: "🔄" }, label: "現在位置を更新" },
    { type: 2, style: 5, url: mapUrl, emoji: { name: "🗺️" }, label: "地図を見る" },
  ];
  if (!entry && interaction && isAdministrator(interaction)) {
    buttons.unshift({
      type: 2,
      style: 3,
      custom_id: `watchadd|${icao24}|${registration}`.slice(0, 100),
      emoji: { name: "🔔" },
      label: "通知対象に登録",
    });
  }
  return {
    content: "",
    embeds: [{
      title: `✈️ ${registration}`,
      url: mapUrl,
      color: live ? 0x2ecc71 : 0x5865f2,
      description: entry ? "通知対象として登録されている機体です。" : "公開機体データをもとに表示しています。",
      fields: [
        { name: "機種", value: type, inline: false },
        { name: "登録情報", value: `登録記号: \`${registration}\`\nICAO24: \`${icao24}\``, inline: true },
        { name: "製造年・機齢", value: yearValue, inline: true },
        { name: "運航会社・所有者", value: details.operator || "現在の公開データでは確認できません", inline: true },
        { name: "登録国", value: details.country || "現在の公開データでは確認できません", inline: true },
        { name: "現在の状態", value: liveValue, inline: false },
        { name: "通知設定", value: watchValue, inline: false },
      ],
      footer: { text: "Data: HexDB / ADSBDB / AeroDataBox / ADS-B（取得できた情報を照合）" },
      timestamp: new Date().toISOString(),
    }],
    components: [{ type: 1, components: buttons }],
  };
}

async function cmdList(o, env, displayContext = {}) {
  const data = await readWatchlistForDisplay(env, displayContext);
  const aircraftFilter = String(o.aircraft || "").trim();
  const allItems = Object.entries(data)
    .map(([icao24, value]) => ({ icao24, ...normalize(value) }))
    .sort((a, b) => a.label.toUpperCase().localeCompare(b.label.toUpperCase()));
  if (allItems.length === 0) return { content: "watchlistは空です。" };
  const items = aircraftFilter
    ? allItems.filter((item) => watchlistAircraftMatches(item, aircraftFilter))
    : allItems;
  if (items.length === 0) {
    const safeFilter = aircraftFilter.replace(/`/g, "");
    return { content: `⚠️ 機種 \`${safeFilter}\` に一致する登録機はありません。`, components: [] };
  }

  const pages = Math.ceil(items.length / PAGE_SIZE);
  const page = Math.max(1, Math.min(Number(o.page) || 1, pages));
  const encodedFilter = encodeURIComponent(aircraftFilter).slice(0, 80);
  const lines = items
    .slice((page - 1) * PAGE_SIZE, page * PAGE_SIZE)
    .map((x) => `\`${x.label}\` (${x.icao24} / ${x.type})`);
  const pageOptions = Array.from({ length: Math.min(pages, 25) }, (_, index) => ({
    label: `${index + 1}ページ`,
    value: String(index + 1),
    description: `${(index * PAGE_SIZE) + 1}〜${Math.min((index + 1) * PAGE_SIZE, items.length)}機目`,
    default: index + 1 === page,
  }));
  return {
    content: (
      `📋 watchlist ${aircraftFilter ? `機種絞り込み：\`${aircraftFilter.replace(/`/g, "")}\`・` : ""}`
      + `${items.length}機(ページ ${page}/${pages})\n${lines.join("\n")}`
    ).slice(0, 1990),
    components: [
      {
        type: 1,
        components: [
          { type: 2, style: 2, custom_id: `listpage|${Math.max(1, page - 1)}|${encodedFilter}`, label: "◀ 前へ", disabled: page <= 1 },
          { type: 2, style: 2, custom_id: `listpage|${Math.min(pages, page + 1)}|${encodedFilter}`, label: "次へ ▶", disabled: page >= pages },
        ],
      },
      {
        type: 1,
        components: [{
          type: 3,
          custom_id: `listselect|${encodedFilter}`,
          placeholder: "表示するページを選択",
          min_values: 1,
          max_values: 1,
          options: pageOptions,
        }],
      },
    ],
  };
}

async function cmdFlight(o, env, interaction) {
  const query = String(o.query || "").trim();
  if (!query) {
    return { content: "⚠️ 使い方: `/flight query:<便名 / コールサイン / 登録記号 / icao24>`" };
  }

  // /flight のリアルタイムADS-B検索はGitHub Actions側で実行する。
  // Cloudflareからadsb.lolへアクセスすると429になるため直接検索しない。
  return startSlowLookup(
    env,
    "flight",
    [query],
    interaction,
    { failure: notFoundText(query) },
  );
}

function airportFidsQuery(direction) {
  return new URLSearchParams({
    direction,
    withLeg: "true",
    withCancelled: "true",
    withCodeshared: "false",
    withCargo: "true",
    withPrivate: "false",
    withLocation: "false",
  });
}

async function fetchAirportFids(endpoint, query, env) {
  const { key, cached } = await cachedAirportResponse(env, endpoint, query);
  if (cached) {
    await recordWorkerRequest(env, "AeroDataBox 到着・出発予定", "cache");
    return new Response(cached.status === 204 ? null : JSON.stringify(cached.payload), {
      status: cached.status, headers: { "Content-Type": "application/json", "X-Aircraft-Cache": "hit" },
    });
  }
  const response = await trackedWorkerFetch(env, "AeroDataBox 到着・出発予定", `${endpoint}?${query}`, {
    headers: {
      "x-rapidapi-key": env.AERODATABOX_RAPIDAPI_KEY,
      "x-rapidapi-host": "aerodatabox.p.rapidapi.com",
      "user-agent": UA,
    },
    signal: AbortSignal.timeout(8000),
  });
  if (key && response.ok) {
    try {
      const payload = response.status === 204 ? { arrivals: [], departures: [] } : await response.clone().json();
      await saveAirportResponse(env, { key, endpoint, query, status: response.status, payload });
    } catch (error) { console.warn("Airport cache:", error?.name); }
  }
  return response;
}

async function handleDestinationArrivals(request, env, path) {
  const noStore = { "Cache-Control": "no-store" };
  if (request.method !== "GET") return new Response(null, { status: 405, headers: noStore });
  const airport = path.slice(DESTINATION_ARRIVALS_PREFIX.length);
  if (!/^[a-z]{3,4}$/.test(airport)) return new Response(null, { status: 404, headers: noStore });
  const stamp = request.headers.get("X-Arrival-Time") || "";
  const signature = request.headers.get("X-Arrival-Signature") || "";
  if (!env.DISCORD_BOT_TOKEN || !/^\d{10}$/.test(stamp) || !/^[0-9a-f]{64}$/.test(signature)
      || Math.abs(Date.now() / 1000 - Number(stamp)) > 60) {
    return new Response(null, { status: 401, headers: noStore });
  }
  const encoder = new TextEncoder();
  const key = await crypto.subtle.importKey(
    "raw", encoder.encode(env.DISCORD_BOT_TOKEN), { name: "HMAC", hash: "SHA-256" }, false, ["verify"],
  );
  const message = encoder.encode(`aircraft-alert:arrivals:v1\n${path}\n${stamp}`);
  const signatureBytes = Uint8Array.from(signature.match(/../g), (byte) => parseInt(byte, 16));
  if (!(await crypto.subtle.verify("HMAC", key, signatureBytes, message))) {
    return new Response(null, { status: 401, headers: noStore });
  }
  const params = new URL(request.url).searchParams;
  if (params.get("provider") === "airlabs") {
    const airline = String(params.get("airline") || "").toUpperCase();
    const flight = String(params.get("flight") || "").toUpperCase();
    if ((airline && !/^[A-Z]{3}$/.test(airline)) || (flight && !/^[A-Z]{3}\d{1,6}[A-Z0-9]{0,4}$/.test(flight))) {
      return new Response(null, { status: 400, headers: noStore });
    }
    const result = await fetchAirLabsArrivals(env, airport, { airline, flight });
    if (result.status !== 200) return new Response(null, { status: result.status, headers: noStore });
    const { status, ...payload } = result;
    return Response.json(payload, { headers: noStore });
  }
  if (params.get("cache") === "only") {
    const cached = await cachedArrivalBoard(env, airport);
    if (!cached) return new Response(null, { status: 404, headers: noStore });
    return Response.json({ arrivals: cached.arrivals, fetched_at: cached.captured_at / 1000,
      offset: cached.offset, duration: cached.duration }, { headers: noStore });
  }
  if (!env.AERODATABOX_RAPIDAPI_KEY) return new Response(null, { status: 503, headers: noStore });
  const query = airportFidsQuery("Arrival");
  query.set("offsetMinutes", "-90");
  query.set("durationMinutes", "720");
  try {
    const codeType = airport.length === 3 ? "iata" : "icao";
    const endpoint = `https://aerodatabox.p.rapidapi.com/flights/airports/${codeType}/${airport.toUpperCase()}`;
    const response = await fetchAirportFids(endpoint, query, env);
    if (response.status === 204) return Response.json({ arrivals: [] }, { headers: noStore });
    if (response.status === 404) return new Response(null, { status: 404, headers: noStore });
    if (!response.ok) {
      console.warn("Destination arrivals HTTP error:", airport, response.status);
      return new Response(null, { status: response.status === 429 ? 429 : 502, headers: noStore });
    }
    const data = await response.json();
    if (!Array.isArray(data.arrivals)) return new Response(null, { status: 502, headers: noStore });
    return Response.json({ arrivals: data.arrivals }, { headers: noStore });
  } catch (error) {
    console.warn("Destination arrivals request failed:", airport, error?.name);
    return new Response(null, { status: 502, headers: noStore });
  }
}

async function cmdAirport(o, env) {
  const code = String(o.airport || "").trim().toUpperCase();
  const direction = String(o.type || "both").toLowerCase();
  let date = String(o.date || "").trim();
  let start = String(o.start_time || "").trim();
  let hoursValue = o.hours;
  const period = String(o.period || "").trim();
  if (period) {
    const input = period.match(/^(?:(\d{4}-\d{2}-\d{2})(?:[ T](\d{2}:\d{2}))?(?:\s+(\d{1,2}))?|(\d{1,2}))$/);
    if (!input) {
      return { content: "⚠️ 日付は `2026-12-12`、時刻・時間数も指定するときは `2026-12-12 15:00 6` のように入力してください。現在から検索する場合は `3` のように時間数だけ指定できます。" };
    }
    const [, inputDate, inputTime, datedHours, relativeHours] = input;
    date = inputDate || "";
    start = inputTime || "";
    hoursValue = datedHours ?? relativeHours;
    if (hoursValue !== undefined && (Number(hoursValue) < 1 || Number(hoursValue) > 12)) {
      return { content: "⚠️ 時間数は1〜12の範囲で入力してください。" };
    }
  }
  const startTime = start || "00:00";
  const hours = Math.max(1, Math.min(Number(hoursValue) || (date ? 12 : 3), 12));
  const airline = String(o.airline || "").trim();
  const aircraft = String(o.aircraft || "").trim();
  const showAll = o.show_all === true;
  const watchlistOnly = o.watchlist_only === true;
  if (!/^[A-Z]{3,4}$/.test(code)) {
    return { content: "⚠️ 空港は3文字のIATA（例: HND）または4文字のICAO（例: RJTT）で指定してください。" };
  }
  if (date && !isValidLocalDate(date)) {
    return { content: "⚠️ 日付は `YYYY-MM-DD` 形式の実在する日付で指定してください。例: `2026-10-03`" };
  }
  if (start && !date) {
    return { content: "⚠️ `start_time`を使用する場合は`date`も指定してください。" };
  }
  if (date && !/^([01]\d|2[0-3]):[0-5]\d$/.test(startTime)) {
    return { content: "⚠️ 開始時刻は24時間表記の `HH:MM` で指定してください。例: `15:00`" };
  }
  if (!env.AERODATABOX_RAPIDAPI_KEY) {
    return {
      content: "⚠️ 空港の発着予定は現在一時的に利用できません。管理者側のAPI設定を確認してください。",
    };
  }

  const codeType = code.length === 3 ? "iata" : "icao";
  const query = airportFidsQuery(direction === "arrival" ? "Arrival" : direction === "departure" ? "Departure" : "Both");
  let endpoint = `https://aerodatabox.p.rapidapi.com/flights/airports/${codeType}/${code}`;
  if (date) {
    const fromLocal = `${date}T${startTime}`;
    const [hour, minute] = startTime.split(":").map(Number);
    const end = new Date(Date.UTC(2000, 0, 1, hour, minute + hours * 60));
    const endDate = new Date(`${date}T00:00:00Z`);
    endDate.setUTCDate(endDate.getUTCDate() + Math.floor((hour * 60 + minute + hours * 60) / 1440));
    const toLocal = `${endDate.toISOString().slice(0, 10)}T${String(end.getUTCHours()).padStart(2, "0")}:${String(end.getUTCMinutes()).padStart(2, "0")}`;
    endpoint += `/${encodeURIComponent(fromLocal)}/${encodeURIComponent(toLocal)}`;
  } else {
    query.set("offsetMinutes", "0");
    query.set("durationMinutes", String(hours * 60));
  }
  let response;
  try {
    response = await fetchAirportFids(endpoint, query, env);
  } catch (err) {
    console.error("airport schedule failed:", err?.name, err?.message);
    return { content: "⚠️ 空港の発着予定は現在一時的に利用できません。少し待ってから再度お試しください。" };
  }
  if (response.status === 404) {
    return { content: `❓ 空港 \`${code}\` の発着予定は見つかりませんでした。コードを確認してください。` };
  }
  if (!response.ok) {
    console.error("airport schedule HTTP error:", response.status, await response.text());
    const hint = [401, 403, 429].includes(response.status) ? "APIキー・契約枠・利用上限を確認してください。" : "少し待ってから再試行してください。";
    return { content: `⚠️ 空港の発着予定は現在一時的に利用できません。${hint}` };
  }
  const schedule = response.status === 204 ? { arrivals: [], departures: [] } : await response.json();
  const { data: watchlist } = await readWatchlist(env);
  return buildAirportMessage(code, hours, direction, schedule, watchlist, {
    airline,
    aircraft,
    showAll,
    watchlistOnly,
    date,
    startTime,
  });
}

function isValidLocalDate(value) {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(value)) return false;
  const parsed = new Date(`${value}T00:00:00Z`);
  return !Number.isNaN(parsed.getTime()) && parsed.toISOString().slice(0, 10) === value;
}


function notFoundText(query) {
  return `❓ 「${query}」に一致する機体は、いまのADS-Bでは見つかりませんでした。` +
    "離陸前・着陸後、受信範囲外、または便名とコールサインが違う便の可能性があります" +
    "（便名・コールサイン・登録記号・icao24で検索できます）。";
}

// 「JL123」「JAL123」のような便名・コールサインでなければ、登録記号とみなす
function looksLikeRegistration(query) {
  const t = query.toUpperCase().replace(/[\s-]/g, "");
  if (t.length < 4) return false;
  if (/^[A-Z0-9]{2}\d{1,4}[A-Z]?$/.test(t)) return false; // IATA便名(JL123)
  if (/^[A-Z]{3}\d{1,4}[A-Z]?$/.test(t)) return false;    // コールサイン(JAL123)
  if (HEX6.test(t)) return false;                          // icao24
  return true;
}

// ============ 詳しい検索(GitHub Actionsに依頼) ============

async function startSlowLookup(env, op, args, interaction, { failure }) {
  let r;
  try {
    r = await gh(env, "/dispatches", {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ event_type: "lookup", client_payload: { op, args, channel_id: interaction.channel_id } }),
    });
  } catch (err) {
    console.error("dispatch failed:", err?.name, err?.message);
    return { content: TEMPORARILY_UNAVAILABLE };
  }
  if (r.status !== 204) {
    console.error("dispatch failed:", r.status, await r.text());
    return { content: TEMPORARILY_UNAVAILABLE };
  }
  return {
    content: "🔎 すぐには見つからなかったため、詳しく検索しています(1分ほどかかります)。" +
      "結果は、このチャンネルにあらためて送ります。",
  };
}

// ============ ウォッチリスト(GitHub Contents API) ============

function branchOf(env) {
  return (env.GITHUB_BRANCH || "main").trim();
}

function gh(env, path, init = {}) {
  const repo = String(env.GITHUB_REPO || DEFAULT_GITHUB_REPO).trim();
  return trackedWorkerFetch(env, "GitHub", `https://api.github.com/repos/${repo}${path}`, {
    ...init,
    headers: {
      authorization: `Bearer ${env.GITHUB_TOKEN}`,
      accept: "application/vnd.github+json",
      "x-github-api-version": "2022-11-28",
      "user-agent": UA,
      ...(init.headers || {}),
    },
    signal: init.signal || AbortSignal.timeout(8000),
  });
}

function utf8ToB64(str) {
  let bin = "";
  for (const b of new TextEncoder().encode(str)) bin += String.fromCharCode(b);
  return btoa(bin);
}

function b64ToUtf8(b64) {
  const bin = atob(b64.replace(/\s/g, ""));
  return new TextDecoder().decode(Uint8Array.from(bin, (c) => c.charCodeAt(0)));
}

// Python側の json.dump(sort_keys=True, indent=2) と同じ並び・形式にそろえる(差分が出ないように)
function sortDeep(value) {
  if (Array.isArray(value)) return value.map(sortDeep);
  if (value && typeof value === "object") {
    return Object.fromEntries(Object.keys(value).sort().map((k) => [k, sortDeep(value[k])]));
  }
  return value;
}

async function readWatchlist(env, { allowFallback = true } = {}) {
  const key = `${String(env.GITHUB_REPO || DEFAULT_GITHUB_REPO).trim()}@${branchOf(env)}`;
  try {
    const r = await gh(env, `/contents/watchlist.json?ref=${encodeURIComponent(branchOf(env))}`, {
      signal: AbortSignal.timeout(GITHUB_READ_TIMEOUT_MS),
    });
    if (r.status === 404) {
      throw new Error("GitHub上のwatchlist.jsonまたは参照先リポジトリが見つかりません");
    }
    if (!r.ok) throw new Error(`GitHub read failed: ${r.status} ${await r.text()}`);
    const file = await r.json();
    const parsed = JSON.parse(b64ToUtf8(file.content) || "{}");
    const data = parsed && typeof parsed === "object" && !Array.isArray(parsed) ? parsed : {};
    watchlistCache = {
      key,
      expiresAt: Date.now() + 5 * 60 * 1000,
      data: JSON.parse(JSON.stringify(data)),
      sha: file.sha || null,
    };
    return { data, sha: file.sha };
  } catch (err) {
    if (!allowFallback) throw err;
    console.error("primary watchlist read failed:", err?.name, err?.message);
    if (
      watchlistCache.key === key &&
      watchlistCache.expiresAt > Date.now() &&
      Object.keys(watchlistCache.data).length > 0
    ) {
      return { data: JSON.parse(JSON.stringify(watchlistCache.data)), sha: watchlistCache.sha };
    }
    const data = await readCanonicalWatchlist(env);
    if (Object.keys(data).length > 0) {
      watchlistCache = {
        key,
        expiresAt: Date.now() + 5 * 60 * 1000,
        data: JSON.parse(JSON.stringify(data)),
        sha: null,
      };
      return { data, sha: null };
    }
    throw err;
  }
}

async function readLiveries(env) {
  const key = `${String(env.GITHUB_REPO || DEFAULT_GITHUB_REPO).trim()}@${branchOf(env)}`;
  if (liveryCache.key === key && liveryCache.expiresAt > Date.now()) return liveryCache.data;
  try {
    const r = await gh(env, `/contents/liveries.json?ref=${encodeURIComponent(branchOf(env))}`, {
      signal: AbortSignal.timeout(2500),
    });
    if (!r.ok) throw new Error(`GitHub livery read failed: ${r.status}`);
    const file = await r.json();
    const parsed = JSON.parse(b64ToUtf8(file.content) || "{}");
    const data = parsed && typeof parsed === "object" && !Array.isArray(parsed) ? parsed : {};
    liveryCache = { key, expiresAt: Date.now() + 5 * 60 * 1000, data };
    return data;
  } catch (err) {
    console.error("livery data read failed:", err?.message || err);
    return liveryCache.key === key ? liveryCache.data : {};
  }
}

async function updateLiveries(env, mutate, message) {
  for (let attempt = 0; attempt < 3; attempt++) {
    const path = `/contents/liveries.json?ref=${encodeURIComponent(branchOf(env))}`;
    const current = await gh(env, path);
    if (!current.ok) throw new Error(`GitHub livery read failed: ${current.status}`);
    const file = await current.json();
    const parsed = JSON.parse(b64ToUtf8(file.content) || "{}");
    const data = parsed && typeof parsed === "object" && !Array.isArray(parsed) ? parsed : {};
    const outcome = mutate(data);
    if (!outcome.changed) return outcome;
    const response = await gh(env, "/contents/liveries.json", {
      method: "PUT",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({
        message,
        content: utf8ToB64(JSON.stringify(sortDeep(data), null, 2) + "\n"),
        branch: branchOf(env),
        sha: file.sha,
      }),
    });
    if (response.ok) {
      const key = `${String(env.GITHUB_REPO || DEFAULT_GITHUB_REPO).trim()}@${branchOf(env)}`;
      liveryCache = { key, expiresAt: Date.now() + 5 * 60 * 1000, data };
      return outcome;
    }
    if (response.status === 409 || response.status === 422) continue;
    throw new Error(`GitHub livery write failed: ${response.status} ${await response.text()}`);
  }
  throw new Error("GitHub livery write conflict (3回試して失敗)");
}

function lookupLiveryName(liveries, registration, today = new Date().toISOString().slice(0, 10)) {
  const key = normalizeRegistration(registration);
  const entry = key ? liveries?.[key] : null;
  if (typeof entry === "string") return entry.trim() || null;
  if (!entry || typeof entry !== "object") return null;
  const name = String(entry.name || "").trim();
  if (!name) return null;
  const validUntil = String(entry.valid_until || "").trim();
  if (validUntil && (!/^\d{4}-\d{2}-\d{2}$/.test(validUntil) || today > validUntil)) return null;
  return name;
}

async function readCanonicalWatchlist(env = {}) {
  const url = `https://raw.githubusercontent.com/${DEFAULT_GITHUB_REPO}/main/watchlist.json`;
  const data = await fetchJson(url, 5000, {}, env);
  return data && typeof data === "object" && !Array.isArray(data) ? data : {};
}

function storeWatchlistDisplayCache(key, data) {
  watchlistCache = {
    key,
    expiresAt: Date.now() + 5 * 60 * 1000,
    data: JSON.parse(JSON.stringify(data)),
    sha: watchlistCache.key === key ? watchlistCache.sha : null,
  };
  return data;
}

async function readWatchlistForDisplay(env, { immediate = false, ctx = null } = {}) {
  const repo = String(env.GITHUB_REPO || DEFAULT_GITHUB_REPO).trim();
  const branch = branchOf(env);
  const key = `${repo}@${branch}`;
  const hasCache = (
    watchlistCache.key === key &&
    watchlistCache.expiresAt > Date.now() &&
    Object.keys(watchlistCache.data).length > 0
  );

  // Discordの初回応答は3秒以内。Contents APIとraw配信を並行して読み、
  // 先に取得できた正しいJSONを使うことで「考え中」のまま残るのを防ぐ。
  const apiRead = readWatchlist(env).then(({ data }) => data);
  const rawRead = (async () => {
    const url = `https://raw.githubusercontent.com/${repo}/${encodeURIComponent(branch)}/watchlist.json`;
    const data = await fetchJson(url, 1800, {}, env);
    if (!data || typeof data !== "object" || Array.isArray(data) || Object.keys(data).length === 0) {
      throw new Error("raw watchlist unavailable");
    }
    return data;
  })();
  const freshRead = Promise.any([apiRead, rawRead])
    .then((data) => storeWatchlistDisplayCache(key, data));

  // Discordの入力画面は送信から3秒以内に初回応答が必要。コールドスタート時は
  // デプロイ時に同梱した一覧を即時表示し、最新版の取得だけをバックグラウンドで行う。
  if (immediate) {
    if (ctx && typeof ctx.waitUntil === "function") {
      ctx.waitUntil(freshRead.catch((err) => {
        console.error("watchlist background refresh failed:", err?.message || err);
      }));
    } else {
      freshRead.catch(() => {});
    }
    if (hasCache) return JSON.parse(JSON.stringify(watchlistCache.data));
    if (BUNDLED_WATCHLIST && Object.keys(BUNDLED_WATCHLIST).length > 0) {
      return JSON.parse(JSON.stringify(BUNDLED_WATCHLIST));
    }
  }

  if (!hasCache) return freshRead;
  return Promise.any([
    freshRead,
    new Promise((resolve) => setTimeout(
      () => resolve(JSON.parse(JSON.stringify(watchlistCache.data))),
      250,
    )),
  ]);
}

// mutate(data) が { changed: true } を返したときだけ書き込む。他と衝突したら読み直して再試行する
async function updateWatchlist(env, mutate, message) {
  for (let attempt = 0; attempt < 3; attempt++) {
    const { data, sha } = await readWatchlist(env, { allowFallback: false });
    const outcome = mutate(data);
    if (!outcome.changed) return outcome;

    const r = await gh(env, "/contents/watchlist.json", {
      method: "PUT",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({
        message,
        content: utf8ToB64(JSON.stringify(sortDeep(data), null, 2) + "\n"),
        branch: branchOf(env),
        ...(sha ? { sha } : {}),
      }),
    });
    if (r.ok) return outcome;
    if (r.status === 409 || r.status === 422) continue; // 読んでから書くまでの間に、別の更新が入った
    throw new Error(`GitHub write failed: ${r.status} ${await r.text()}`);
  }
  throw new Error("GitHub write conflict (3回試して失敗)");
}

function normalize(value) {
  if (value && typeof value === "object") {
    return { ...value, label: value.label || "?", type: value.type || UNKNOWN_TYPE };
  }
  return { label: String(value), type: UNKNOWN_TYPE };
}

function effectivePriority(value, now = Date.now() / 1000) {
  if (!value || typeof value !== "object") return "NORMAL";
  const priority = String(value.priority || "NORMAL").toUpperCase();
  if (priority !== "SPECIAL" || !value.special_until) return priority;
  if (Number(value.special_until) > now) return "SPECIAL";
  return String(value.priority_after_special || "NORMAL").toUpperCase();
}

// ============ 機体情報の検索 ============

// Discordの応答期限内に必ず返すため、外部APIの待機時間は短くする。
async function fetchJson(url, timeoutMs = 4000, extraHeaders = {}, env = null) {
  try {
    const init = {
      headers: { "user-agent": UA, ...extraHeaders },
      signal: AbortSignal.timeout(timeoutMs),
    };
    const host = new URL(url).hostname;
    const service = host.includes("aerodatabox") ? "AeroDataBox 機体情報" :
      host.includes("hexdb") ? "HexDB" : host.includes("adsbdb") ? "ADSBDB" : host;
    const r = env ? await trackedWorkerFetch(env, service, url, init) : await fetch(url, init);
    if (!r.ok) {
      console.error("fetchJson HTTP error:", r.status, url);
      return null;
    }
    return await r.json();
  } catch (err) {
    console.error("fetchJson failed:", url, err?.name, err?.message);
    return null;
  }
}

function normalizeRegistration(value) {
  return String(value || "").trim().toUpperCase().replace(/[\s-]/g, "");
}

function registrationLookupCandidates(registration) {
  const raw = String(registration || "").trim().toUpperCase().replace(/\s/g, "");
  const compact = normalizeRegistration(raw);
  let inferred = "";
  if (/^[DGFC][A-Z0-9]{4}$/.test(compact)) inferred = `${compact[0]}-${compact.slice(1)}`;
  if (/^(?:4X|A6|A7|A9|AP|EC|EI|HB|HS|RA|TC|YU)[A-Z0-9]{3,5}$/.test(compact)) {
    inferred = `${compact.slice(0, 2)}-${compact.slice(2)}`;
  }
  return [...new Set([raw.includes("-") ? raw : inferred, raw, compact].filter(Boolean))];
}

function aeroDataBoxIcao24(data) {
  const records = Array.isArray(data)
    ? data
    : [data, ...(Array.isArray(data?.items) ? data.items : []), ...(Array.isArray(data?.registrations) ? data.registrations : [])];
  const active = records.find((record) => record && record.active !== false && HEX6.test(String(
    record.hexIcao || record.modeS || record.icao24 || "",
  )));
  const any = active || records.find((record) => record && HEX6.test(String(
    record.hexIcao || record.modeS || record.icao24 || "",
  )));
  const value = String(any?.hexIcao || any?.modeS || any?.icao24 || "").trim();
  return HEX6.test(value) ? value.toLowerCase() : null;
}

async function lookupIcao24(registration, env = {}) {
  for (const candidate of registrationLookupCandidates(registration)) {
    try {
      const r = await trackedWorkerFetch(env, "HexDB", `https://hexdb.io/reg-hex?reg=${encodeURIComponent(candidate)}`, {
        headers: { "user-agent": UA },
        signal: AbortSignal.timeout(4000),
      });
      if (!r.ok) continue;
      const text = (await r.text()).trim();
      if (HEX6.test(text)) return text.toLowerCase();
    } catch {
      // 次の表記候補を試す。
    }
  }
  if (env.AERODATABOX_RAPIDAPI_KEY) {
    for (const candidate of registrationLookupCandidates(registration)) {
      const data = await fetchJson(
        `https://aerodatabox.p.rapidapi.com/aircrafts/reg/${encodeURIComponent(candidate)}`,
        3000,
        {
          "x-rapidapi-key": env.AERODATABOX_RAPIDAPI_KEY,
          "x-rapidapi-host": "aerodatabox.p.rapidapi.com",
        },
        env,
      );
      const icao24 = aeroDataBoxIcao24(data);
      if (icao24) return icao24;
    }
  }
  return null;
}

async function lookupAircraftType(icao24, env = {}) {
  const data = await fetchJson(`https://hexdb.io/api/v1/aircraft/${icao24}`, 1200, {}, env);
  if (!data) return null;
  const maker = data.Manufacturer || "";
  const type = data.Type || data.ICAOTypeCode || "";
  return `${maker} ${type}`.trim() || null;
}

async function lookupAircraftDetails(icao24, env = {}) {
  // HexDBは機種と所有者には強いが、登録国を返さない機体が多い。
  // ADSBDBも並行して参照し、片方にしかない項目を補完する。
  const [hexData, adsbData] = await Promise.all([
    fetchJson(`https://hexdb.io/api/v1/aircraft/${icao24}`, 1800, {}, env),
    fetchJson(`https://api.adsbdb.com/v0/aircraft/${icao24}`, 1800, {}, env),
  ]);
  const data = hexData || {};
  const adsb = adsbData?.response?.aircraft || {};
  let manufactureYear = firstYear(
    data.Year,
    data.YearOfManufacture,
    data.ManufactureYear,
    data.ManufactureDate,
    data.Manufactured,
    data.Built,
    data.BuildYear,
    data.DateBuilt,
    data.DeliveryDate,
    adsb.year,
    adsb.year_built,
    adsb.year_of_manufacture,
    adsb.manufacture_year,
    adsb.built,
  );
  let firstFlightYear = firstYear(
    data.FirstFlight,
    data.FirstFlightDate,
    data.FirstRegistered,
    data.Registered,
    adsb.first_flight_date,
    adsb.first_registered,
    adsb.registration_date,
  );
  let registration = data.Registration || adsb.registration || null;
  let aero = {};
  // 既存のAeroDataBox無料枠は、他の公開DBで年が取れない場合だけ使う。
  // 通常の監視では呼ばず、詳細カードを開いた時だけなので消費を最小限にする。
  if (env.AERODATABOX_RAPIDAPI_KEY && (!registration || (!manufactureYear && !firstFlightYear))) {
    const searchBy = registration ? "reg" : "icao24";
    const searchValue = registration || icao24;
    aero = await fetchJson(
      `https://aerodatabox.p.rapidapi.com/aircrafts/${searchBy}/${encodeURIComponent(searchValue)}`,
      3000,
      {
        "x-rapidapi-key": env.AERODATABOX_RAPIDAPI_KEY,
        "x-rapidapi-host": "aerodatabox.p.rapidapi.com",
      },
      env,
    ) || {};
    manufactureYear = firstYear(
      aero.year,
      aero.yearBuilt,
      aero.manufactureYear,
      aero.manufactureDate,
      aero.rollOutDate,
      aero.rolloutDate,
      aero.built,
    );
    firstFlightYear = firstYear(aero.firstFlightDate, aero.deliveryDate);
    registration = registration || aero.reg || aero.registration || null;
  }
  const wikidataYear = manufactureYear || firstFlightYear ? null : await lookupWikidataAircraftYear(registration, env);
  return {
    type: (
      `${data.Manufacturer || ""} ${data.Type || data.ICAOTypeCode || ""}`.trim()
      || `${adsb.manufacturer || ""} ${adsb.type || adsb.icao_type || ""}`.trim()
      || aero.model
      || aero.modelCode
      || null
    ),
    registration,
    year: manufactureYear || firstFlightYear || wikidataYear,
    yearSource: manufactureYear ? "manufacture" : (firstFlightYear || wikidataYear) ? "first-flight" : null,
    operator: (
      data.RegisteredOwners
      || data.RegisteredOwnerOperatorName
      || data.RegisteredOwnerOperator
      || data.RegisteredOwner
      || adsb.registered_owner
      || aero.airlineName
      || null
    ),
    country: (
      data.RegisteredOwnerCountry
      || data.RegisteredOwnerNationality
      || adsb.registered_owner_country_name
      || adsb.registered_owner_country_iso_name
      || aero.countryName
      || null
    ),
  };
}

function firstYear(...values) {
  const currentYear = new Date().getUTCFullYear();
  for (const value of values) {
    const match = String(value || "").match(/(?:19|20)\d{2}/);
    const year = match ? Number(match[0]) : 0;
    if (year >= 1903 && year <= currentYear) return String(year);
  }
  return null;
}

async function lookupWikidataAircraftYear(registration, env = {}) {
  if (!registration) return null;
  const search = await fetchJson(
    "https://www.wikidata.org/w/api.php?action=wbsearchentities&format=json&language=en&limit=3&search="
      + encodeURIComponent(registration),
    3500, {}, env,
  );
  const exact = (search?.search || []).find((item) =>
    String(item.label || "").toUpperCase() === String(registration).toUpperCase()
    || String(item.description || "").toUpperCase().includes(String(registration).toUpperCase()),
  );
  if (!exact?.id) return null;
  const entityData = await fetchJson(
    `https://www.wikidata.org/wiki/Special:EntityData/${exact.id}.json`,
    3500, {}, env,
  );
  const claims = entityData?.entities?.[exact.id]?.claims || {};
  // P606=初飛行、P571=開始日。製造年が無い場合の近似値として使う。
  const claimTime = (claims.P606 || claims.P571 || [])
    .map((claim) => claim?.mainsnak?.datavalue?.value?.time)
    .find(Boolean);
  return firstYear(claimTime);
}

function aircraftAge(year) {
  const value = Number(year);
  const currentYear = new Date().getUTCFullYear();
  return Number.isInteger(value) && value > 1900 && value <= currentYear ? currentYear - value : null;
}

function callsignCandidates(text) {
  const t = text.toUpperCase().replace(/[\s-]/g, "");
  const out = [];
  const m = /^([A-Z0-9]{2})(\d{1,4}[A-Z]?)$/.exec(t);
  if (m && IATA_TO_ICAO[m[1]]) out.push(IATA_TO_ICAO[m[1]] + m[2]);
  out.push(t);
  return [...new Set(out.filter(Boolean))];
}

async function adsbLookup(kind, value, env = {}) {
  const results = await Promise.all(
    ADSB_API_BASES.map((base) => fetchJson(`${base}/v2/${kind}/${encodeURIComponent(value)}`, 4000, {}, env)),
  );
  const data = results.find((item) => item && Array.isArray(item.ac) && item.ac.length > 0);
  return data ? data.ac : [];
}

async function findLive(text) {
  for (const callsign of callsignCandidates(text)) {
    const found = await adsbLookup("callsign", callsign);
    if (found.length > 0) return found;
  }
  const compact = text.replace(/[\s-]/g, "");
  if (HEX6.test(compact)) {
    const found = await adsbLookup("hex", compact.toLowerCase());
    if (found.length > 0) return found;
  }
  const hex = await lookupIcao24(text.trim().toUpperCase());
  if (hex) {
    const found = await adsbLookup("hex", hex);
    if (found.length > 0) return found;
  }
  return [];
}

async function fetchRoute(callsign) {
  const cs = (callsign || "").trim();
  if (!cs) return null;
  const data = await fetchJson(`https://api.adsbdb.com/v0/callsign/${encodeURIComponent(cs)}`, 1200);
  const fr = data && data.response && typeof data.response === "object" ? data.response.flightroute : null;
  if (!fr || !fr.origin || !fr.destination) return null;
  return { origin: fr.origin, destination: fr.destination, flightIata: fr.callsign_iata };
}

// ============ Embed ============

const COMPASS = ["北", "北東", "東", "南東", "南", "南西", "西", "北西"];
const compass = (deg) => COMPASS[Math.floor((deg + 22.5) / 45) % 8];
const num = (v) => typeof v === "number" && Number.isFinite(v);
const fmt0 = (v) => Math.round(v).toLocaleString("en-US");

function formatAirport(a) {
  const iata = String(a.iata_code || "").toUpperCase();
  const code = iata || a.icao_code || "?";
  const name = AIRPORT_SHORT_NAMES[iata] || a.name || a.municipality || "";
  return name ? `${name} (${code})` : code;
}

function buildFlightEmbed(ac, route) {
  const callsign = (ac.flight || "").trim();
  const hex = (ac.hex || "").toLowerCase();
  const reg = ac.r;
  const alt = ac.alt_baro;
  const onGround = alt === "ground";

  const fields = [
    { name: "機種", value: ac.desc || ac.t || "不明", inline: true },
    { name: "登録記号", value: reg ? `\`${reg}\`` : "不明", inline: true },
    { name: "icao24", value: `\`${hex}\``, inline: true },
  ];
  if (route) {
    const flight = route.flightIata ? `${route.flightIata} · ` : "";
    fields.push({
      name: "区間(予定)",
      value: `${flight}${formatAirport(route.origin)} → ${formatAirport(route.destination)}`,
      inline: false,
    });
  }
  if (!onGround) {
    if (num(alt)) fields.push({ name: "高度", value: `${fmt0(alt)} ft (${fmt0(alt * 0.3048)} m)`, inline: true });
    if (num(ac.gs)) fields.push({ name: "速度", value: `${fmt0(ac.gs * 1.852)} km/h (${fmt0(ac.gs)} kt)`, inline: true });
    if (num(ac.track)) fields.push({ name: "進行方向", value: `${compass(ac.track)} (${Math.round(ac.track)}°)`, inline: true });
    if (num(ac.baro_rate) && Math.abs(ac.baro_rate) >= 64) {
      const arrow = ac.baro_rate > 0 ? "↑ 上昇" : "↓ 降下";
      fields.push({ name: "垂直速度", value: `${arrow} ${fmt0(Math.abs(ac.baro_rate))} ft/min`, inline: true });
    }
  }
  if (num(ac.lat) && num(ac.lon)) {
    fields.push({ name: "位置", value: `${ac.lat.toFixed(3)}, ${ac.lon.toFixed(3)}`, inline: true });
  } else {
    fields.push({ name: "位置", value: "位置情報なし", inline: true });
  }
  if (num(ac.seen_pos) && ac.seen_pos > 60) {
    fields.push({ name: "最終位置受信", value: `${Math.round(ac.seen_pos)}秒前`, inline: true });
  }

  let footer = "ADS-B: adsb.lol / adsb.one · タイトルをタップで地図";
  if (reg) footer += ` · 監視に追加: /add tail:${reg}`;
  return {
    title: `✈️ ${callsign || hex}${reg ? ` (${reg})` : ""}`,
    url: `https://globe.adsbexchange.com/?icao=${hex}`,
    description: onGround ? "**地上**" : "**飛行中**",
    color: onGround ? COLOR_GROUND : COLOR_AIRBORNE,
    fields,
    footer: { text: footer },
  };
}

function airportWatchlistIndex(watchlist) {
  const byHex = new Map();
  const byRegistration = new Map();
  for (const [icao24, entry] of Object.entries(watchlist)) {
    if (!entry) continue;
    if (HEX6.test(icao24)) byHex.set(icao24.toLowerCase(), entry);
    const registration = normalizeRegistration(normalize(entry).label);
    if (registration) {
      byRegistration.set(registration, byRegistration.has(registration) ? null : entry);
    }
  }
  return { byHex, byRegistration };
}

function airportWatchlistMatch(index, item, movement, strict) {
  const specific = movement?.aircraft || {};
  const general = item?.aircraft || {};
  const icao24 = [specific, general].flatMap(ac => [ac.modeS, ac.icao24, ac.hexIcao])
    .map(value => String(value || "").trim().toLowerCase()).find(value => HEX6.test(value));
  const registration = String(
    specific.reg || specific.registration || general.reg || general.registration || "",
  ).trim().toUpperCase();
  const byRegistration = index.byRegistration.get(normalizeRegistration(registration));
  const byHex = index.byHex.get(icao24);
  if (strict && icao24 && (!byHex || (byRegistration && byHex !== byRegistration))) return null;
  const entry = byHex || byRegistration;
  if (!entry) return null;
  return { entry, registration: registration || normalize(entry).label };
}

function airportWatchlistBadge(entry) {
  if (!entry) return "";
  const priority = effectivePriority(entry);
  return priority === "SPECIAL" ? " 🚨SPECIAL" : priority === "WATCH" ? " 👁️WATCH" : " 👁️監視中";
}

function movementTime(movement) {
  return movement?.revisedTime?.local
    || movement?.revisedTimeLocal
    || movement?.predictedTime?.local
    || movement?.predictedTimeLocal
    || movement?.scheduledTime?.local
    || movement?.scheduledTimeLocal
    || movement?.runwayTime?.local
    || movement?.runwayTimeLocal
    || "";
}

function scheduledMovementTime(movement) {
  return movement?.scheduledTime?.local
    || movement?.scheduledTimeLocal
    || "";
}

function updatedMovementTime(movement) {
  return movement?.revisedTime?.local
    || movement?.revisedTimeLocal
    || movement?.predictedTime?.local
    || movement?.predictedTimeLocal
    || "";
}

function hhmmOf(value) {
  const text = String(value || "").trim();
  return text.match(/(?:T|\s)([01]\d|2[0-3]):([0-5]\d)/)?.slice(1).join(":")
    || text.match(/^([01]\d|2[0-3]):([0-5]\d)/)?.slice(1).join(":")
    || "";
}

function airportAircraft(item, movement) {
  const flightAircraft = item?.aircraft || {};
  const movementAircraft = movement?.aircraft || {};
  const merged = { ...flightAircraft, ...movementAircraft };
  const flightModel = String(flightAircraft.model || "").trim();
  const movementModel = String(movementAircraft.model || "").trim();
  if (!movementModel) {
    merged.model = flightModel;
  } else if (flightModel && genericAircraftFamily(movementModel) && !genericAircraftFamily(flightModel)) {
    // 発着側が系列名だけでも、便全体により詳しい型式があればそちらを使う。
    merged.model = flightModel;
  }
  return merged;
}

const GENERIC_AIRCRAFT_FAMILIES = [
  ["A220", "Airbus A220", ["A220", "AIRBUSA220"]],
  ["A300", "Airbus A300", ["A300", "AIRBUSA300"]],
  ["A310", "Airbus A310", ["A310", "AIRBUSA310"]],
  ["A319", "Airbus A319", ["A319", "AIRBUSA319"]],
  ["A320", "Airbus A320", ["A320", "AIRBUSA320"]],
  ["A321", "Airbus A321", ["A321", "AIRBUSA321"]],
  ["A330", "Airbus A330", ["A330", "AIRBUSA330"]],
  ["A340", "Airbus A340", ["A340", "AIRBUSA340"]],
  ["A350", "Airbus A350", ["A350", "AIRBUSA350"]],
  ["A380", "Airbus A380", ["A380", "AIRBUSA380"]],
  ["B717", "Boeing 717", ["717", "B717", "BOEING717"]],
  ["B727", "Boeing 727", ["727", "B727", "BOEING727"]],
  ["B737", "Boeing 737", ["737", "B737", "BOEING737"]],
  ["B747", "Boeing 747", ["747", "B747", "BOEING747"]],
  ["B757", "Boeing 757", ["757", "B757", "BOEING757"]],
  ["B767", "Boeing 767", ["767", "B767", "BOEING767"]],
  ["B777", "Boeing 777", ["777", "B777", "BOEING777"]],
  ["B787", "Boeing 787", ["787", "B787", "BOEING787"]],
  ["CRJ", "Bombardier CRJ", ["CRJ", "BOMBARDIERCRJ", "CANADAIRREGIONALJET"]],
  ["DHC8", "DHC-8", ["DHC8", "DASH8", "DEHAVILLANDCANADADHC8", "BOMBARDIERDASH8"]],
  ["ATR42", "ATR 42", ["ATR42"]],
  ["ATR72", "ATR 72", ["ATR72"]],
  ["E170", "Embraer 170", ["E170", "EMBRAER170"]],
  ["E175", "Embraer 175", ["E175", "EMBRAER175"]],
  ["E190", "Embraer 190", ["EMBRAER190"]],
  ["E195", "Embraer 195", ["EMBRAER195"]],
];

const AIRCRAFT_TYPE_DISPLAY_NAMES = new Map([
  ["BCS1", ["A220", "Airbus A220-100"]], ["221", ["A220", "Airbus A220-100"]],
  ["BCS3", ["A220", "Airbus A220-300"]], ["223", ["A220", "Airbus A220-300"]],
  ["A306", ["A300", "Airbus A300-600"]], ["306", ["A300", "Airbus A300-600"]],
  ["313", ["A310", "Airbus A310-300"]],
  ["A19N", ["A319", "Airbus A319neo"]], ["31N", ["A319", "Airbus A319neo"]],
  ["A319", ["A319", "Airbus A319ceo"]], ["319", ["A319", "Airbus A319ceo"]],
  ["A20N", ["A320", "Airbus A320neo"]], ["32N", ["A320", "Airbus A320neo"]],
  ["A320", ["A320", "Airbus A320ceo"]], ["320", ["A320", "Airbus A320ceo"]],
  ["A21N", ["A321", "Airbus A321neo"]], ["32Q", ["A321", "Airbus A321neo"]],
  ["A321", ["A321", "Airbus A321ceo"]], ["321", ["A321", "Airbus A321ceo"]],
  ["A332", ["A330", "Airbus A330-200"]], ["332", ["A330", "Airbus A330-200"]],
  ["A333", ["A330", "Airbus A330-300"]], ["333", ["A330", "Airbus A330-300"]],
  ["A338", ["A330", "Airbus A330-800neo"]], ["338", ["A330", "Airbus A330-800neo"]],
  ["A339", ["A330", "Airbus A330-900neo"]], ["339", ["A330", "Airbus A330-900neo"]],
  ["A342", ["A340", "Airbus A340-200"]], ["342", ["A340", "Airbus A340-200"]],
  ["A343", ["A340", "Airbus A340-300"]], ["343", ["A340", "Airbus A340-300"]],
  ["A345", ["A340", "Airbus A340-500"]], ["345", ["A340", "Airbus A340-500"]],
  ["A346", ["A340", "Airbus A340-600"]], ["346", ["A340", "Airbus A340-600"]],
  ["A359", ["A350", "Airbus A350-900"]], ["359", ["A350", "Airbus A350-900"]],
  ["A35K", ["A350", "Airbus A350-1000"]], ["351", ["A350", "Airbus A350-1000"]],
  ["A388", ["A380", "Airbus A380-800"]], ["388", ["A380", "Airbus A380-800"]],
  ["B712", ["B717", "Boeing 717-200"]], ["717", ["B717", "Boeing 717-200"]],
  ["B721", ["B727", "Boeing 727-100"]], ["721", ["B727", "Boeing 727-100"]],
  ["B722", ["B727", "Boeing 727-200"]], ["722", ["B727", "Boeing 727-200"]],
  ["B37M", ["B737", "Boeing 737 MAX 7"]], ["7M7", ["B737", "Boeing 737 MAX 7"]],
  ["B38M", ["B737", "Boeing 737 MAX 8"]], ["7M8", ["B737", "Boeing 737 MAX 8"]],
  ["B39M", ["B737", "Boeing 737 MAX 9"]], ["7M9", ["B737", "Boeing 737 MAX 9"]],
  ["B3XM", ["B737", "Boeing 737 MAX 10"]], ["7MJ", ["B737", "Boeing 737 MAX 10"]],
  ["B736", ["B737", "Boeing 737-600"]], ["736", ["B737", "Boeing 737-600"]],
  ["B737", ["B737", "Boeing 737-700"]], ["73G", ["B737", "Boeing 737-700"]],
  ["B738", ["B737", "Boeing 737-800"]], ["738", ["B737", "Boeing 737-800"]],
  ["B739", ["B737", "Boeing 737-900"]], ["739", ["B737", "Boeing 737-900"]],
  ["B741", ["B747", "Boeing 747-100"]], ["741", ["B747", "Boeing 747-100"]],
  ["B742", ["B747", "Boeing 747-200"]], ["742", ["B747", "Boeing 747-200"]],
  ["B743", ["B747", "Boeing 747-300"]], ["743", ["B747", "Boeing 747-300"]],
  ["B744", ["B747", "Boeing 747-400"]], ["744", ["B747", "Boeing 747-400"]],
  ["B748", ["B747", "Boeing 747-8"]], ["748", ["B747", "Boeing 747-8"]],
  ["B752", ["B757", "Boeing 757-200"]], ["752", ["B757", "Boeing 757-200"]],
  ["B753", ["B757", "Boeing 757-300"]], ["753", ["B757", "Boeing 757-300"]],
  ["B762", ["B767", "Boeing 767-200"]], ["762", ["B767", "Boeing 767-200"]],
  ["B763", ["B767", "Boeing 767-300"]], ["763", ["B767", "Boeing 767-300"]],
  ["B764", ["B767", "Boeing 767-400"]], ["764", ["B767", "Boeing 767-400"]],
  ["B772", ["B777", "Boeing 777-200"]], ["772", ["B777", "Boeing 777-200"]],
  ["B773", ["B777", "Boeing 777-300"]], ["773", ["B777", "Boeing 777-300"]],
  ["B77W", ["B777", "Boeing 777-300ER"]], ["77W", ["B777", "Boeing 777-300ER"]],
  ["B77L", ["B777", "Boeing 777-200LR/F"]], ["77L", ["B777", "Boeing 777-200LR"]],
  ["77F", ["B777", "Boeing 777F"]],
  ["B788", ["B787", "Boeing 787-8"]], ["788", ["B787", "Boeing 787-8"]],
  ["B789", ["B787", "Boeing 787-9"]], ["789", ["B787", "Boeing 787-9"]],
  ["B78X", ["B787", "Boeing 787-10"]], ["78X", ["B787", "Boeing 787-10"]],
  ["CRJ1", ["CRJ", "Bombardier CRJ100"]], ["CR1", ["CRJ", "Bombardier CRJ100"]],
  ["CRJ2", ["CRJ", "Bombardier CRJ200"]], ["CR2", ["CRJ", "Bombardier CRJ200"]],
  ["CRJ7", ["CRJ", "Bombardier CRJ700"]], ["CR7", ["CRJ", "Bombardier CRJ700"]],
  ["CRJ9", ["CRJ", "Bombardier CRJ900"]], ["CR9", ["CRJ", "Bombardier CRJ900"]],
  ["CRJX", ["CRJ", "Bombardier CRJ1000"]], ["CRK", ["CRJ", "Bombardier CRJ1000"]],
  ["DH8A", ["DHC8", "DHC-8-100"]], ["DH1", ["DHC8", "DHC-8-100"]],
  ["DH8B", ["DHC8", "DHC-8-200"]], ["DH2", ["DHC8", "DHC-8-200"]],
  ["DH8C", ["DHC8", "DHC-8-300"]], ["DH3", ["DHC8", "DHC-8-300"]],
  ["DH8D", ["DHC8", "DHC-8-400 / Q400"]], ["DH4", ["DHC8", "DHC-8-400 / Q400"]],
  ["AT43", ["ATR42", "ATR 42-300/320"]], ["AT4", ["ATR42", "ATR 42-300/320"]],
  ["AT44", ["ATR42", "ATR 42-400"]],
  ["AT45", ["ATR42", "ATR 42-500"]], ["AT5", ["ATR42", "ATR 42-400/500"]],
  ["AT46", ["ATR42", "ATR 42-600"]], ["AT6", ["ATR42", "ATR 42-600"]],
  ["AT72", ["ATR72", "ATR 72-200/210"]],
  ["AT75", ["ATR72", "ATR 72-500"]],
  ["AT76", ["ATR72", "ATR 72-600"]], ["AT7", ["ATR72", "ATR 72（派生型不明）"]],
  ["E170", ["E170", "Embraer 170"]], ["E70", ["E170", "Embraer 170"]],
  ["E75L", ["E175", "Embraer 175"]], ["E75S", ["E175", "Embraer 175"]], ["E75", ["E175", "Embraer 175"]],
  ["E190", ["E190", "Embraer 190"]], ["E90", ["E190", "Embraer 190"]],
  ["E195", ["E195", "Embraer 195"]], ["E95", ["E195", "Embraer 195"]],
  ["E290", ["E190", "Embraer E190-E2"]], ["290", ["E190", "Embraer E190-E2"]],
  ["E295", ["E195", "Embraer E195-E2"]], ["295", ["E195", "Embraer E195-E2"]],
]);

function genericAircraftFamily(value) {
  const normalized = normalizeAircraftFilter(value).replace(/FAMILY$/, "");
  const match = GENERIC_AIRCRAFT_FAMILIES.find(([, , aliases]) => aliases.includes(normalized));
  return match ? { family: match[0], name: match[1] } : null;
}

function directAircraftTypeCodes(aircraft) {
  return new Set([
    aircraft.icao,
    aircraft.icaoCode,
    aircraft.icaoTypeCode,
    aircraft.iata,
    aircraft.iataCode,
    aircraft.iataTypeCode,
    aircraft.typeCode,
    aircraft.modelCode,
  ].map(normalizeAircraftFilter).filter(Boolean));
}

function airportAircraftDisplayName(item, movement) {
  const aircraft = airportAircraft(item, movement);
  const model = String(aircraft.model || aircraft.typeName || aircraft.type || "").trim();
  const generic = genericAircraftFamily(model);
  const codes = directAircraftTypeCodes(aircraft);

  if (!generic) {
    if (model) return model;
    for (const code of codes) {
      const known = AIRCRAFT_TYPE_DISPLAY_NAMES.get(code);
      if (known) return known[1];
    }
    return "";
  }

  // AeroDataBoxが系列名だけを返しても、同じレスポンス内に正式な型式コードが
  // ある場合だけ安全に補完する。便名や航空会社からの推測はしない。
  for (const code of codes) {
    const known = AIRCRAFT_TYPE_DISPLAY_NAMES.get(code);
    if (known?.[0] === generic.family) return known[1];
  }
  return `${generic.name}（派生型不明）`;
}

function airportAirlineText(item) {
  const airline = item.airline || {};
  return [airline.name, airline.iata, airline.icao, item.number, item.callSign]
    .filter(Boolean)
    .join(" ")
    .toUpperCase();
}

const AIRCRAFT_ALIAS_RULES = [
  [["A220100"], ["BCS1"]],
  [["A220300"], ["BCS3"]],
  [["A300600"], ["A306"]],
  [["A310300", "A310"], ["A310"]],
  [["A318"], ["A318"]],
  [["A319NEO"], ["A19N"]],
  [["A319"], ["A319"], ["NEO"]],
  [["A320NEO"], ["A20N"]],
  [["A320"], ["A320"], ["NEO"]],
  [["A321NEO"], ["A21N"]],
  [["A321"], ["A321"], ["NEO"]],
  [["A3302"], ["A332"]],
  [["A3303"], ["A333"]],
  [["A330800"], ["A338"]],
  [["A330900"], ["A339"]],
  [["A3402"], ["A342"]],
  [["A3403"], ["A343"]],
  [["A3405"], ["A345"]],
  [["A3406"], ["A346"]],
  [["A3509"], ["A359"]],
  [["A35010"], ["A35K"]],
  [["A3808"], ["A388"]],
  [["BOEING717200", "B717200"], ["B712"]],
  [["BOEING727100", "B727100"], ["B721"]],
  [["BOEING727200", "B727200"], ["B722"]],
  [["737MAX7"], ["B37M"]],
  [["737MAX8"], ["B38M"]],
  [["737MAX9"], ["B39M"]],
  [["737MAX10"], ["B3XM"]],
  [["7376"], ["B736"]],
  [["7377"], ["B737"]],
  [["7378"], ["B738"]],
  [["7379"], ["B739"]],
  [["7471"], ["B741"]],
  [["7472"], ["B742"]],
  [["7473"], ["B743"]],
  [["7474"], ["B744"]],
  [["7478"], ["B748"]],
  [["7572"], ["B752"]],
  [["7573"], ["B753"]],
  [["7672"], ["B762"]],
  [["7673"], ["B763"]],
  [["7674"], ["B764"]],
  [["777200LR", "777F", "777FREIGHTER"], ["B77L"]],
  [["7772"], ["B772"], ["777200LR", "777F", "777FREIGHTER"]],
  [["7878"], ["B788"]],
  [["7879"], ["B789"]],
  [["78710"], ["B78X"]],
  [["E170", "EMBRAER170"], ["E170"]],
  [["E175", "EMBRAER175"], ["E75L", "E75S"]],
  [["E190E2", "EMBRAER190E2"], ["E290"]],
  [["E195E2", "EMBRAER195E2"], ["E295"]],
  [["E190", "EMBRAER190"], ["E190"], ["E2"]],
  [["E195", "EMBRAER195"], ["E195"], ["E2"]],
  [["CRJ100"], ["CRJ1"]],
  [["CRJ200"], ["CRJ2"]],
  [["CRJ700"], ["CRJ7"]],
  [["CRJ900"], ["CRJ9"]],
  [["CRJ1000"], ["CRJX"]],
  [["DHC8100", "DASH8100"], ["DH8A"]],
  [["DHC8200", "DASH8200"], ["DH8B"]],
  [["DHC8300", "DASH8300"], ["DH8C"]],
  [["DHC8400", "DASH8400", "Q400"], ["DH8D"]],
  [["ATR42300", "ATR42320"], ["AT43"]],
  [["ATR42400"], ["AT44"]],
  [["ATR42500"], ["AT45"]],
  [["ATR42600"], ["AT46"]],
  [["ATR72200", "ATR72210"], ["AT72"]],
  [["ATR72500"], ["AT75"]],
  [["ATR72600"], ["AT76"]],
  [["SAAB340"], ["SF34"]],
  [["SAAB2000"], ["SB20"]],
  [["FOKKER50"], ["F50"]],
  [["FOKKER70"], ["F70"]],
  [["FOKKER100"], ["F100"]],
  [["SUPERJET100", "SSJ100"], ["SU95"]],
  [["C919"], ["C919"]],
];

const IATA_AIRCRAFT_ALIAS_RULES = [
  [["A220100"], ["221"]],
  [["A220300"], ["223"]],
  [["A300600"], ["306"]],
  [["A310300", "A310"], ["313"]],
  [["A318"], ["318"]],
  [["A319NEO"], ["31N"]],
  [["A319"], ["319"], ["NEO"]],
  [["A320NEO"], ["32N"]],
  [["A320"], ["320"], ["NEO"]],
  [["A321NEO"], ["32Q"]],
  [["A321"], ["321"], ["NEO"]],
  [["A3302"], ["332"]],
  [["A3303"], ["333"]],
  [["A330800"], ["338"]],
  [["A330900"], ["339"]],
  [["A3402"], ["342"]],
  [["A3403"], ["343"]],
  [["A3405"], ["345"]],
  [["A3406"], ["346"]],
  [["A3509"], ["359"]],
  [["A35010"], ["351"]],
  [["A3808"], ["388"]],
  [["BOEING717200", "B717200"], ["717"]],
  [["BOEING727100", "B727100"], ["721"]],
  [["BOEING727200", "B727200"], ["722"]],
  [["737MAX7"], ["7M7"]],
  [["737MAX8"], ["7M8"]],
  [["737MAX9"], ["7M9"]],
  [["737MAX10"], ["7MJ"]],
  [["7376"], ["736"]],
  [["7377"], ["73G"]],
  [["7378"], ["738"]],
  [["7379"], ["739"]],
  [["7471"], ["741"]],
  [["7472"], ["742"]],
  [["7473"], ["743"]],
  [["7474"], ["744"]],
  [["7478"], ["748"]],
  [["7572"], ["752"]],
  [["7573"], ["753"]],
  [["7672"], ["762"]],
  [["7673"], ["763"]],
  [["7674"], ["764"]],
  [["777200LR"], ["77L"]],
  [["777F", "777FREIGHTER"], ["77F"]],
  [["7772"], ["772"], ["777200LR", "777F", "777FREIGHTER"]],
  [["7878"], ["788"]],
  [["7879"], ["789"]],
  [["78710"], ["78X"]],
  [["E170", "EMBRAER170"], ["E70"]],
  [["E175", "EMBRAER175"], ["E75"]],
  [["E190E2", "EMBRAER190E2"], ["290"]],
  [["E195E2", "EMBRAER195E2"], ["295"]],
  [["E190", "EMBRAER190"], ["E90"], ["E2"]],
  [["E195", "EMBRAER195"], ["E95"], ["E2"]],
  [["CRJ100"], ["CR1"]],
  [["CRJ200"], ["CR2"]],
  [["CRJ700"], ["CR7"]],
  [["CRJ900"], ["CR9"]],
  [["CRJ1000"], ["CRK"]],
  [["DHC8100", "DASH8100"], ["DH1"]],
  [["DHC8200", "DASH8200"], ["DH2"]],
  [["DHC8300", "DASH8300"], ["DH3"]],
  [["DHC8400", "DASH8400", "Q400"], ["DH4"]],
  [["ATR42300", "ATR42320"], ["AT4"]],
  [["ATR42400", "ATR42500"], ["AT5"]],
  [["ATR42600"], ["AT6"]],
  [["ATR72"], ["AT7"]],
  [["SAAB340"], ["SF3"]],
  [["SAAB2000"], ["S20"]],
  [["SUPERJET100", "SSJ100"], ["SU9"]],
  [["C919"], ["919"]],
];

const KNOWN_AIRCRAFT_TYPE_CODES = new Set(["B773", "773", "B77W", "77W"]);
for (const [, codes] of AIRCRAFT_ALIAS_RULES) {
  for (const code of codes) {
    KNOWN_AIRCRAFT_TYPE_CODES.add(code);
    if (/^[AB][A-Z0-9]{3}$/.test(code)) KNOWN_AIRCRAFT_TYPE_CODES.add(code.slice(1));
  }
}
for (const [, codes] of IATA_AIRCRAFT_ALIAS_RULES) {
  for (const code of codes) KNOWN_AIRCRAFT_TYPE_CODES.add(code);
}

function normalizeAircraftFilter(value) {
  return String(value || "").toUpperCase().replace(/[^A-Z0-9]/g, "");
}

function aircraftTypeTokens(rawValues) {
  const values = rawValues.map(normalizeAircraftFilter).filter(Boolean);
  const tokens = new Set(values);
  for (const value of values) {
    if (value.startsWith("BOEING")) {
      tokens.add(value.slice(6));
      tokens.add(`B${value.slice(6)}`);
    }
    if (value.startsWith("AIRBUS")) {
      tokens.add(value.slice(6));
      tokens.add(value.slice(6).startsWith("A") ? value.slice(6) : `A${value.slice(6)}`);
    }
  }
  const is777300Er = [...tokens].some((value) =>
    value.includes("77W") || /7773[A-Z0-9]*ER/.test(value),
  );
  const is777300 = [...tokens].some((value) => value.includes("7773"));
  if (is777300Er) {
    tokens.add("B77W");
  } else if (is777300) {
    tokens.add("B773");
  }
  for (const [patterns, aliases, exclusions = []] of AIRCRAFT_ALIAS_RULES) {
    const valuesNow = [...tokens];
    const matched = patterns.some((pattern) => valuesNow.some((value) => value.includes(pattern)));
    const excluded = exclusions.some((pattern) => valuesNow.some((value) => value.includes(pattern)));
    if (matched && !excluded) {
      for (const alias of aliases) tokens.add(alias);
    }
  }
  for (const [patterns, aliases, exclusions = []] of IATA_AIRCRAFT_ALIAS_RULES) {
    const valuesNow = [...tokens];
    const matched = patterns.some((pattern) => valuesNow.some((value) => value.includes(pattern)));
    const excluded = exclusions.some((pattern) => valuesNow.some((value) => value.includes(pattern)));
    if (matched && !excluded) {
      for (const alias of aliases) tokens.add(alias);
    }
  }
  for (const value of [...tokens]) {
    if (/^[AB][A-Z0-9]{3}$/.test(value)) tokens.add(value.slice(1));
  }
  return tokens;
}

function aircraftTypeTokensMatch(tokens, filter) {
  const needle = normalizeAircraftFilter(filter);
  if (!needle) return true;
  const is777300Er = [...tokens].some((value) =>
    value.includes("77W") || /7773[A-Z0-9]*ER/.test(value),
  );
  if (["773", "B773"].includes(needle) && is777300Er) return false;
  if (KNOWN_AIRCRAFT_TYPE_CODES.has(needle)) return tokens.has(needle);
  const generic = genericAircraftFamily(filter);
  if (generic) {
    const familyDefinition = GENERIC_AIRCRAFT_FAMILIES.find(([family]) => family === generic.family);
    const aliases = familyDefinition?.[2] || [];
    return [...tokens].some((token) => {
      const known = AIRCRAFT_TYPE_DISPLAY_NAMES.get(token);
      if (known?.[0] === generic.family) return true;
      return aliases.some((alias) => token.startsWith(alias));
    });
  }
  return [...tokens].some((value) => value.includes(needle));
}

function airportAircraftTokens(item, movement) {
  const aircraft = airportAircraft(item, movement);
  return aircraftTypeTokens([
    aircraft.model,
    aircraft.type,
    aircraft.typeName,
    aircraft.typeCode,
    aircraft.modelCode,
    aircraft.iata,
    aircraft.iataCode,
    aircraft.iataTypeCode,
    aircraft.icao,
    aircraft.icaoCode,
    aircraft.icaoTypeCode,
    aircraft.reg,
    aircraft.registration,
    aircraft.modeS,
    aircraft.icao24,
  ]);
}

function airportAircraftMatches(item, movement, filter) {
  return aircraftTypeTokensMatch(airportAircraftTokens(item, movement), filter);
}

function watchlistAircraftMatches(item, filter) {
  return aircraftTypeTokensMatch(aircraftTypeTokens([item.type]), filter);
}

function movementUtcTime(movement) {
  return movement?.runwayTime?.utc
    || movement?.runwayTimeUtc
    || movement?.revisedTime?.utc
    || movement?.revisedTimeUtc
    || movement?.predictedTime?.utc
    || movement?.predictedTimeUtc
    || movement?.scheduledTime?.utc
    || movement?.scheduledTimeUtc
    || "";
}

function isLikelyInFlight(item, now = Date.now()) {
  const departure = Date.parse(movementUtcTime(item?.departure));
  const arrival = Date.parse(movementUtcTime(item?.arrival));
  if (!Number.isFinite(departure) || !Number.isFinite(arrival) || arrival <= departure) return false;
  const departureGraceMs = 5 * 60 * 1000;
  const arrivalGraceMs = 20 * 60 * 1000;
  return now >= departure + departureGraceMs && now <= arrival + arrivalGraceMs;
}

function airportStatusIcon(item) {
  const status = String(item?.status || "").toLowerCase().replace(/[\s_-]/g, "");
  if (status.includes("cancel")) return "🔴";
  if (status.includes("arriv") || status.includes("land")) return "🔵";
  if (status.includes("divert")) return "🟣";
  if (["enroute", "departed", "approaching", "airborne"].some((name) => status.includes(name))) {
    return "🟢";
  }
  if (["expected", "unknown", "delayed", ""].includes(status) && isLikelyInFlight(item)) return "🟢";
  if (status.includes("delay")) return "🟠";
  return "🟡";
}

function airportFlightLine(item, kind, match, showRegistration) {
  const movement = kind === "arrival" ? item.arrival : item.departure;
  const opposite = kind === "arrival" ? item.departure?.airport : item.arrival?.airport;
  const scheduled = hhmmOf(scheduledMovementTime(movement));
  const updated = hhmmOf(updatedMovementTime(movement));
  const fallback = hhmmOf(movementTime(movement));
  const hhmm = scheduled || fallback || "--:--";
  const timeText = scheduled && updated && scheduled !== updated
    ? `${scheduled}→${updated}`
    : !scheduled && updated
      ? `${updated}見込`
      : hhmm;
  const flight = item.number || item.callSign || "便名不明";
  const airport = opposite?.iata || opposite?.icao || "---";
  const type = airportAircraftDisplayName(item, movement);
  const icon = airportStatusIcon(item);
  const gate = movement?.gate ? ` G${movement.gate}` : "";
  const registration = showRegistration && match?.registration ? ` · \`${match.registration}\`` : "";
  return `${icon} \`${timeText}\` **${flight}** ${kind === "arrival" ? "←" : "→"} ${airport}${registration}${type ? ` · ${type}` : ""}${gate}${airportWatchlistBadge(match?.entry)}`;
}

function splitAirportMessages(header, sections, footer) {
  const messages = [];
  let current = "";
  const lines = [header, "", ...sections.flatMap((section, index) => [section, ...(index < sections.length - 1 ? [""] : [])]), "", footer];
  for (const line of lines.flatMap((value) => String(value).split("\n"))) {
    const addition = `${current ? "\n" : ""}${line}`;
    if ((current + addition).length > 1900 && current) {
      messages.push(current);
      current = line;
    } else {
      current += addition;
    }
  }
  if (current) messages.push(current);
  return messages;
}

function buildAirportMessage(code, hours, direction, schedule, watchlist, filters = {}) {
  const groups = [];
  if (direction !== "departure") groups.push(["到着", "arrival", schedule.arrivals || []]);
  if (direction !== "arrival") groups.push(["出発", "departure", schedule.departures || []]);
  const sections = [];
  let matchedCount = 0;
  let hasOmittedFlights = false;
  const airlineFilter = String(filters.airline || "").toUpperCase();
  const aircraftFilter = String(filters.aircraft || "").trim();
  const aircraftIndex = airportWatchlistIndex(watchlist);
  for (const [label, kind, flights] of groups) {
    const filtered = [];
    for (const item of flights) {
      const movement = kind === "arrival" ? item.arrival : item.departure;
      if (airlineFilter && !airportAirlineText(item).includes(airlineFilter)) continue;
      if (!airportAircraftMatches(item, movement, aircraftFilter)) continue;
      const match = airportWatchlistMatch(aircraftIndex, item, movement, filters.watchlistOnly);
      if (filters.watchlistOnly && !match) continue;
      filtered.push({ item, match, time: movementTime(movement) });
    }
    filtered.sort((a, b) => a.time.localeCompare(b.time));
    matchedCount += filtered.length;
    const visible = filters.showAll ? filtered : filtered.slice(0, 12);
    const lines = visible.map(({ item, match }) => airportFlightLine(item, kind, match, filters.watchlistOnly));
    const isOmitted = !filters.showAll && filtered.length > visible.length;
    hasOmittedFlights ||= isOmitted;
    const omitted = isOmitted
      ? `\n…ほか ${filtered.length - visible.length}便（下のボタンで全便表示）`
      : "";
    sections.push(`**${kind === "arrival" ? "🛬" : "🛫"} ${label}（${filtered.length}便）**\n${lines.length ? lines.join("\n") : "該当便なし"}${omitted}`);
  }
  const airport = schedule.airport || {};
  const title = airport.name ? `${airport.name}（${airport.iata || code} / ${airport.icao || code}）` : code;
  const legend = "🟢運航中 · 🟡予定/搭乗中 · 🟠遅延 · 🔵到着済み · 🔴欠航 · 🟣目的地変更\n時刻は空港現地時刻（予定→変更後）";
  const filterLabels = [
    filters.airline ? `航空会社: ${filters.airline}` : "",
    filters.aircraft ? `機種: ${filters.aircraft}` : "",
  ].filter(Boolean);
  const filterLine = filterLabels.length ? `\n絞り込み: ${filterLabels.join(" / ")}` : "";
  const rangeLabel = filters.date
    ? `${filters.date} ${filters.startTime || "00:00"}から${hours}時間（空港現地時刻）`
    : `今から${hours}時間`;
  const heading = filters.watchlistOnly ? "登録機の発着予定" : "発着予定";
  const watchlistNote = filters.watchlistOnly ? "\n機体番号またはICAO24でサーバー登録機と照合しています。" : "";
  const header = `🏢 **${title} ${heading}**（${rangeLabel}・${matchedCount}便）${filterLine}\n${legend}${watchlistNote}`;
  const messages = splitAirportMessages(header, sections, "Data: AeroDataBox");
  return {
    content: messages[0] || `${header}\n\n該当便なし`,
    followups: messages.slice(1).map((content) => ({ content, ...(filters.watchlistOnly ? { flags: 64 } : {}) })),
    components: hasOmittedFlights ? [{
      type: 1,
      components: [{
        type: 2,
        style: 1,
        custom_id: [
          "airportall",
          code,
          direction,
          String(hours),
          filters.date || "-",
          filters.date ? (filters.startTime || "00:00") : "-",
          ...(filters.watchlistOnly ? ["watchlist"] : []),
        ].join("|"),
        emoji: { name: "📋" },
        label: `全便を表示（${matchedCount}便）`,
      }],
    }] : [],
  };
}
