/**
 * Адрес API.
 *
 * Vite подставляет import.meta.env.VITE_API_URL ВО ВРЕМЯ СБОРКИ, а не в рантайме.
 * Значит переменную нужно задать в настройках фронтенд-сервиса Railway и пересобрать.
 *
 * Порядок поиска:
 *   1. window.__PRESENTKLEIN_API_URL__ — рантайм-переопределение (если понадобится);
 *   2. VITE_API_URL из окружения сборки;
 *   3. localhost — только для локальной разработки.
 */
import type { CaseDef, Prize } from "./data/cases";
import { tg } from "./telegram";

const DEFAULT_API_URL = "http://localhost:8000";
const REQUEST_TIMEOUT_MS = 20_000;
const RETRY_DELAY_MS = 2_000;

declare global {
  interface Window {
    /** Позволяет задать адрес API без пересборки бандла. */
    __PRESENTKLEIN_API_URL__?: string;
  }
}

function resolveApiUrl(): string {
  // Telegram WebViews on some devices fail cross-origin fetches to the API
  // even when preflight/CORS are valid. Railway frontend proxies /api to the
  // backend, so use that same origin in the Mini App.
  if (
    typeof window !== "undefined" &&
    window.location.hostname === "sublime-dream-production-94c24379.up.railway.app"
  ) {
    return "";
  }
  const fromWindow = typeof window !== "undefined" ? window.__PRESENTKLEIN_API_URL__ : undefined;
  const raw = (fromWindow || import.meta.env.VITE_API_URL || "").trim();
  if (raw) return raw.replace(/\/+$/, "");
  return DEFAULT_API_URL;
}

export const API_URL = resolveApiUrl();

/** true, если адрес взят по умолчанию (на Railway это почти всегда ошибка конфигурации). */
export const IS_FALLBACK_API_URL = API_URL === DEFAULT_API_URL;

/** Должен совпадать с MARGIN_COEF на бэкенде (только для предпросмотра шанса). */
export const MARGIN = 0.92;

export interface Gift {
  id: number;
  name: string;
  price_stars: number;
  image_url: string | null;
  is_nft: boolean;
}

export interface InventoryItem {
  inventory_id: number;
  gift_id: number | null;
  name: string;
  price_stars: number;
  image_url: string | null;
  is_nft: boolean;
  kind: "gift" | "prize";
  emoji: string | null;
}

export interface UserProfile {
  id: number;
  telegram_id: number;
  username: string | null;
  balance_stars: number;
  balance_ton?: number;
  stars_per_ton?: number;
  inventory: InventoryItem[];
}

export interface WalletTransaction {
  id: number;
  amount_stars: number;
  amount_ton: number;
  kind: string;
  label: string | null;
  balance_after: number;
  created_at: string;
}

export interface Wallet {
  telegram_id: number;
  balance_stars: number;
  balance_ton: number;
  stars_per_ton: number;
  ton_deposit_enabled: boolean;
  ton_address: string | null;
  is_admin?: boolean;
  activity_count: number;
  best_drop?: BestDrop | null;
  favorite_case?: FavoriteCase | null;
  ref_code?: string | null;
  ref_link?: string | null;
  referred_by?: number | null;
  transactions: WalletTransaction[];
}

export interface PromoActivation {
  ok: boolean;
  amount_stars: number;
  uses_left: number;
  balance_stars: number;
  balance_ton: number;
}

export interface ReferralStats {
  invited: number;
  earned_stars: number;
  earned_ton: number;
  percent: number;
  ref_code: string | null;
  ref_link: string | null;
}

export interface BestDrop {
  name: string;
  value_stars: number;
  value_ton: number;
  image_url: string | null;
  emoji: string | null;
  kind: string;
}

export interface FavoriteCase {
  id: string;
  title: string;
  box: string;
  price: number;
  opens: number;
}

export interface StarsInvoice {
  payment_id: number;
  invoice_link: string;
  stars: number;
  amount_ton: number;
}

export interface TonInvoice {
  payment_id: number;
  address: string;
  comment: string;
  amount_ton: number;
  amount_nano: number;
  amount_stars: number;
  expires_at: string | null;
}

export interface TonCheckResult {
  status: "pending" | "paid" | "expired";
  balance_stars: number;
  balance_ton?: number;
  amount_ton?: number | null;
  amount_stars?: number | null;
}

export interface TonConnectDeposit {
  depositId: string;
  transaction: { network: string; validUntil: number; messages: { address: string; amount: string; payload: string }[] };
  amountStars: number;
}

export interface InventoryList {
  items: InventoryItem[];
}

export interface SellResult {
  sold_stars: number;
  sold_ton: number;
  balance_stars: number;
  balance_ton: number;
}

export interface SellAllResult extends SellResult {
  sold_count: number;
}

export type WithdrawalStatus =
  | "queued"
  | "processing"
  | "delivered"
  | "failed"
  | "uncertain"
  | "cancelled"
  | "pending"
  | "waiting";

export interface WithdrawalInfo {
  id?: number;
  inventory_id: number;
  gift_name: string;
  status: WithdrawalStatus;
  detail: string | null;
  attempts: number;
  updated_at: string | null;
}

export interface WithdrawResult {
  delivered: boolean;
  status: WithdrawalStatus;
  inventory_id: number;
  gift_name: string;
  item_removed: boolean;
  message: string;
  withdrawn: {
    inventory_id: number;
    name: string;
    image_url: string | null;
    is_nft: boolean;
  };
}

export interface WithdrawalsResponse {
  bank_ready: boolean;
  bank_connected: boolean;
  owner_configured: boolean;
  backend?: "userbot" | "business" | "none";
  queue_size: number;
  withdrawals: WithdrawalInfo[];
}

export interface GiveawayPrize {
  id: number;
  place: number;
  gift_id: number | null;
  title: string;
  image_url: string | null;
  amount_stars: number;
  amount_ton: number;
}

export interface GiveawayWinner {
  place: number;
  gift_id: number | null;
  title: string;
  image_url: string | null;
  amount_stars: number;
  amount_ton: number;
  username: string | null;
  tickets_count: number;
  user_id?: number;
  telegram_id?: number;
}

export interface GiveawayWin extends GiveawayWinner {
  id: number;
  giveaway_id: number;
  giveaway_title: string;
  won_at: string | null;
}

export interface GiveawayInfo {
  id: number;
  title: string;
  description: string | null;
  status: "active" | "finished" | "cancelled";
  /** Сколько победителей (призовых мест) разыгрывается. */
  places: number;
  accepting: boolean;
  ends_at: string | null;
  created_at: string | null;
  finished_at: string | null;
  prizes: GiveawayPrize[];
  participants: number;
  tickets_total: number;
  tickets: { participation: number; friend: number; deposit: number };
  winners?: GiveawayWinner[];
}

export interface GiveawayChannel {
  username: string;
  url: string;
  subscribed: boolean;
}

export interface GiveawayMyTickets {
  joined: boolean;
  tickets: { participation: number; friend: number; deposit: number; total: number };
}

export interface GiveawayStatus {
  active: GiveawayInfo | null;
  last: GiveawayInfo | null;
  me: GiveawayMyTickets;
  channels: GiveawayChannel[];
  all_subscribed: boolean;
}

export interface AdminPromo {
  code: string;
  amount_stars: number;
  uses_total: number;
  uses_left: number;
  used: number;
  expires_at: string | null;
  created_by: number | null;
  created_at: string | null;
}

export interface UserbotStatus {
  available: boolean;
  configured: boolean;
  api_id_set: boolean;
  api_hash_set: boolean;
  session_set: boolean;
  connected: boolean;
}

export interface VaultStatus {
  owner_configured: boolean;
  owner_id: number;
  backend: "userbot" | "business" | "none";
  userbot: UserbotStatus;
  connected: boolean;
  ready: boolean;
  can_view_gifts: boolean;
  can_transfer_gifts: boolean;
  connection_enabled: boolean;
  connection_updated_at: string | null;
  gifts_in_bank: number;
  bank_stars_balance?: number | null;
  available_gifts: { name: string; count: number }[];
  missing_gifts?: { name: string; pending: number; available: number; shortfall: number; in_inventories: number }[];
  stock_error: string;
  queue: {
    queued: number;
    processing: number;
    delivered: number;
    failed: number;
    uncertain: number;
    pending: number;
  };
  poll_seconds: number;
}

export interface AdminUser {
  telegram_id: number;
  username: string | null;
  balance_stars: number;
  is_admin: boolean;
  is_root: boolean;
  luck_multiplier: number;
  has_access: boolean;
}

export interface AdminCaseSetting {
  id: string;
  title: string;
  price: number;
  luck_multiplier: number;
}

export interface AdminSettings {
  cases: AdminCaseSetting[];
  max_luck: number;
  global_return_factor: number;
}

export interface AdminActionEntry {
  id: number;
  admin_telegram_id: number;
  target_telegram_id: number | null;
  action: string;
  detail: string | null;
  created_at: string | null;
}

export interface RtpGame {
  id: string;
  title: string;
  bets_stars: number;
  payouts_stars: number;
  rtp: number | null;
  plan_rtp: number | null;
  rounds: number;
  win_rate?: number | null;
  plan_win_rate?: number | null;
}

export interface RtpReport {
  days: number;
  since: string;
  return_factor: number;
  totals: {
    bets_stars: number;
    payouts_stars: number;
    rtp: number | null;
    house_stars: number;
  };
  games: RtpGame[];
}

export interface CraftTier {
  multiplier: number;
  chance: number;
}

export interface CraftSettings {
  min_items: number;
  max_items: number;
  min_multiplier: number;
  max_multiplier: number;
  tiers: CraftTier[];
}

export interface GlobalGameSettings {
  global_return_factor: number;
  craft?: CraftSettings;
}

export interface CraftPrize {
  inventory_id: number;
  id: string;
  name: string;
  price_stars: number;
  price_ton: number;
  image_url: string | null;
  emoji?: string | null;
  is_nft: boolean;
}

export interface LiveWin {
  id: number;
  /** Настоящий ник из Telegram или «игрок», если ник скрыт. */
  user: string;
  /** case | craft | upgrade | game */
  kind: string;
  item: string;
  value_stars: number;
  value_ton: number;
  image_url: string | null;
  emoji: string | null;
  created_at: string | null;
}

export interface OnlineStats {
  online: number;
  real: number;
  bonus: number;
}

export interface CraftQuote {
  total_stars: number;
  total_ton: number;
  min_stars: number;
  min_ton: number;
  max_stars: number;
  max_ton: number;
  outcomes: number;
}

export interface CraftResult extends CraftQuote {
  consumed_count: number;
  multiplier: number;
  chance: number;
  better: boolean;
  same: boolean;
  result: CraftPrize;
}

export interface ServerMinesGame {
  session_id: number;
  status: "active" | "lost" | "won" | "abandoned";
  bet_stars: number;
  bet_ton: number;
  mines_count: number;
  opened: number[];
  mines: number[] | null;
  multiplier: number;
  payout_stars: number;
  payout_ton: number;
  balance_stars: number;
  balance_ton: number;
}

export type RocketRoundStatus = "waiting" | "countdown" | "flying" | "finished";

export interface RocketBetInfo {
  user_id: number;
  name: string;
  bet_stars: number;
  status: "active" | "won" | "lost";
}

export interface RocketMyBet {
  bet_stars: number;
  status: "active" | "won" | "lost";
  cashout_milli: number | null;
  payout_stars: number;
}

export interface RocketRound {
  round_id: number;
  status: RocketRoundStatus;
  multiplier: number;
  crash_multiplier: number | null;
  /** Осталось секунд отсчёта (3, 2, 1) — только в статусе countdown. */
  countdown_seconds: number | null;
  /** Осталось секунд приёма ставок — только в статусе waiting. */
  waiting_seconds: number | null;
  /** Секунды полёта — только в статусе flying. */
  elapsed: number | null;
  /** Серверное время ответа (epoch ms) — для синхронизации часов клиента. */
  server_time_ms?: number | null;
  /** Когда сервер начал полёт (epoch ms сервера) — только в flying. */
  flying_started_at_ms?: number | null;
  my_bet: RocketMyBet | null;
  bets: RocketBetInfo[];
  balance_stars: number;
  balance_ton: number;
}

export interface RocketBetResult {
  round_id: number;
  status: RocketRoundStatus;
  bet_stars: number;
  balance_stars: number;
  balance_ton: number;
}

export interface RocketHistory {
  items: number[];
}

export interface UpgradeResult {
  win: boolean;
  /** Куда встала стрелка, 0..1. Победа всегда < chance, проигрыш > chance. */
  roll: number;
  /** Номинальный шанс, который видит игрок (ставка / цель). */
  chance: number;
  new_inventory_id: number | null;
  consumed_count?: number;
  balance_stars?: number;
  balance_ton?: number;
  reward: Pick<Gift, "name" | "price_stars" | "image_url" | "is_nft"> | null;
}

export interface RegisterResult {
  telegram_id: number;
  created: boolean;
}

export interface BattleCase {
  id: string;
  title: string;
  price: number;
  prizes?: { name: string; value: number; image_url: string }[];
}
export interface BattleRoom {
  battle_id: string;
  status: "waiting" | "completed" | "expired" | "cancelled";
  case: BattleCase;
  bet_stars: number;
  bet_ton: number;
  creator_username: string;
  opponent_username: string | null;
  expires_at: number;
  reveal_at: number | null;
  result: {
    you: { name: string; value_stars: number; image_url: string | null } | null;
    opponent: { name: string; value_stars: number; image_url: string | null } | null;
    won: boolean;
    draw: boolean;
    winner_username: string | null;
    opponent_username: string;
    you_receive_both: boolean;
  } | null;
  balance_stars: number;
  balance_ton: number;
}

async function requestOnce<T>(path: string, init?: RequestInit, includeTelegramInitData = true): Promise<T> {
  const url = `${API_URL}${path}`;
  const controller = new AbortController();
  const timer = window.setTimeout(() => controller.abort(), REQUEST_TIMEOUT_MS);

  let res: Response;
  try {
    res = await fetch(url, {
      ...init,
      headers: {
        // Не задаём JSON Content-Type форме: browser form-urlencoded POST остаётся simple request.
        ...(init?.body && !(init.body instanceof URLSearchParams) ? { "Content-Type": "application/json" } : {}),
        // Подпись Telegram: бэкенд проверяет её и не доверяет telegram_id из тела
        ...(includeTelegramInitData && tg?.initData ? { "X-Telegram-Init-Data": tg.initData } : {}),
        ...(init?.headers as Record<string, string> | undefined),
      },
      signal: init?.signal ?? controller.signal,
    });
  } catch (err) {
    const timedOut = (err as Error)?.name === "AbortError";
    const browserFailure = err instanceof Error ? `${err.name}: ${err.message}` : String(err);
    const pageOrigin = typeof window !== "undefined" ? window.location.origin : "unknown";
    const online = typeof navigator !== "undefined" ? (navigator.onLine ? "online" : "offline") : "unknown";
    const reason = timedOut
      ? `сервер не ответил за ${REQUEST_TIMEOUT_MS / 1000} c (возможно, просыпается после простоя)`
      : `сбой запроса (${browserFailure})`;
    console.error(`[api] ${url} — ${reason}; origin=${pageOrigin}; online=${online}`, err);
    const error = new Error(
      `Нет связи с API: ${API_URL} (${reason}). ` +
        `Страница: ${pageOrigin}; сеть браузера: ${online}.`,
    );
    error.name = "NetworkError";
    throw error;
  } finally {
    window.clearTimeout(timer);
  }

  const raw = await res.text();
  const contentType = res.headers.get("content-type") ?? "";
  const isJson = contentType.includes("json") || /^\s*[\[{]/.test(raw);

  if (!res.ok) {
    let detail = `Ошибка ${res.status}`;
    try {
      const body = JSON.parse(raw);
      if (typeof body?.detail === "string") detail = body.detail;
    } catch {
      /* не JSON */
    }
    console.error(`[api] ${url} — ${res.status} ${detail}`);
    throw new Error(detail);
  }

  if (!isJson) {
    const preview = raw.replace(/\s+/g, " ").slice(0, 120);
    console.error(`[api] ${url} — ожидался JSON, пришёл ${contentType || "текст"}`, preview);
    throw new Error(
      `Адрес API (${API_URL}) вернул HTML/текст вместо JSON. ` +
        "Похоже, VITE_API_URL указывает на фронтенд или заглушку, а не на FastAPI. " +
        `Начало ответа: ${preview}`,
    );
  }

  return JSON.parse(raw) as T;
}

/**
 * GET-запросы повторяем один раз: бэкенд на Railway может «просыпаться»
 * и на первый запрос отдать таймаут или HTML-страницу шлюза.
 */
export async function request<T>(
  path: string,
  init?: RequestInit,
  options: { includeTelegramInitData?: boolean } = {},
): Promise<T> {
  const method = (init?.method ?? "GET").toUpperCase();
  const attempts = method === "GET" ? 2 : 1;

  for (let attempt = 1; ; attempt += 1) {
    try {
      return await requestOnce<T>(path, init, options.includeTelegramInitData !== false);
    } catch (err) {
      const retryable = err instanceof Error && err.name === "NetworkError";
      if (!retryable || attempt >= attempts) throw err;
      console.warn(`[api] повтор ${path} (попытка ${attempt + 1}/${attempts})`);
      await new Promise((resolve) => window.setTimeout(resolve, RETRY_DELAY_MS));
    }
  }
}

export const api = {
  getGameSettings: () => request<GlobalGameSettings>("/api/game-settings"),
  getCaseSubscriptions: (telegramId: number) =>
    request<{ channels: { username: string; url: string; subscribed: boolean }[]; all: boolean }>(
      `/api/case-subscriptions?telegram_id=${telegramId}`,
    ),
  getFreeCaseStatus: (telegramId: number) =>
    request<{ cases: Record<string, boolean> }>(`/api/free-case-status?telegram_id=${telegramId}`),
  getOnline: () => request<OnlineStats>("/api/stats/online"),
  getLiveFeed: (limit = 18) => request<{ wins: LiveWin[] }>(`/api/feed/live?limit=${limit}`),
  craftQuote: (telegramId: number, inventoryIds: number[]) =>
    request<CraftQuote>("/api/craft/quote", {
      method: "POST",
      body: JSON.stringify({ telegram_id: telegramId, inventory_ids: inventoryIds }),
    }),
  craft: (telegramId: number, inventoryIds: number[]) =>
    request<CraftResult>("/api/craft", {
      method: "POST",
      body: JSON.stringify({ telegram_id: telegramId, inventory_ids: inventoryIds }),
    }),
  getUser: (telegramId: number) => request<UserProfile>(`/api/user/${telegramId}`),
  getBattleCases: () => request<BattleCase[]>("/api/battles/cases"),
  getBattleLobby: (telegramId: number) => request<{ rooms: { battle_id: string; username: string; case: BattleCase; bet_stars: number; bet_ton: number; expires_at: number }[] }>(`/api/battles/lobby?telegram_id=${telegramId}`),
  getMyBattle: (telegramId: number) => request<{ battle: BattleRoom | null }>(`/api/battles/mine?telegram_id=${telegramId}`),
  getBattle: (battleId: string, telegramId: number) => request<BattleRoom>(`/api/battles/${encodeURIComponent(battleId)}?telegram_id=${telegramId}`),
  createBattle: (telegramId: number, caseId: string) => request<BattleRoom>("/api/battles", { method: "POST", body: JSON.stringify({ telegram_id: telegramId, case_id: caseId }) }),
  joinBattle: (telegramId: number, battleId: string) => request<BattleRoom>(`/api/battles/${encodeURIComponent(battleId)}/join`, { method: "POST", body: JSON.stringify({ telegram_id: telegramId }) }),
  cancelBattle: (telegramId: number, battleId: string) => request<BattleRoom>(`/api/battles/${encodeURIComponent(battleId)}/cancel`, { method: "POST", body: JSON.stringify({ telegram_id: telegramId }) }),
  rematchBattle: (telegramId: number, battleId: string) => request<BattleRoom>(`/api/battles/${encodeURIComponent(battleId)}/rematch?telegram_id=${telegramId}`, { method: "POST" }),
  getGifts: () => request<Gift[]>("/api/gifts"),
  getCases: () => request<CaseDef[]>("/api/cases"),
  getWallet: (telegramId: number) => request<Wallet>(`/api/wallet/${telegramId}`),
  getGiveawayStatus: (telegramId: number) =>
    request<GiveawayStatus>(`/api/giveaway/status?telegram_id=${telegramId}`),
  getGiveawayWins: (telegramId: number) =>
    request<{ wins: GiveawayWin[] }>(
      `/api/giveaway/wins?telegram_id=${telegramId}`,
    ),
  joinGiveaway: (telegramId: number) =>
    request<{ ok: boolean; already_joined: boolean } & GiveawayStatus>(
      `/api/giveaway/join?telegram_id=${telegramId}`,
      { method: "POST" },
    ),
  adminGiveaways: (telegramId: number) =>
    request<{ giveaways: GiveawayInfo[] }>(
      `/api/admin/giveaways?telegram_id=${telegramId}`,
    ),
  createGiveaway: (
    telegramId: number,
    payload: {
      title: string;
      description?: string | null;
      ends_at?: string | null;
      places: number;
      prizes: { gift_id: number }[];
    },
  ) =>
    request<{ ok: boolean; giveaway: GiveawayInfo }>(
      `/api/admin/giveaways?telegram_id=${telegramId}`,
      { method: "POST", body: JSON.stringify(payload) },
    ),
  drawGiveaway: (telegramId: number, giveawayId: number) =>
    request<{ ok: boolean; giveaway: GiveawayInfo }>(
      `/api/admin/giveaways/${giveawayId}/draw?telegram_id=${telegramId}`,
      { method: "POST" },
    ),
  cancelGiveaway: (telegramId: number, giveawayId: number) =>
    request<{ ok: boolean; giveaway: GiveawayInfo }>(
      `/api/admin/giveaways/${giveawayId}/cancel?telegram_id=${telegramId}`,
      { method: "POST" },
    ),
  referralStats: (telegramId: number) =>
    request<ReferralStats>(`/api/referrals/${telegramId}`),
  activatePromo: (telegramId: number, code: string) =>
    request<PromoActivation>("/api/promo/activate", {
      method: "POST",
      body: JSON.stringify({ telegram_id: telegramId, code }),
    }),
  register: (telegramId: number, username: string | null) =>
    request<RegisterResult>("/api/register", {
      method: "POST",
      body: JSON.stringify({ telegram_id: telegramId, username }),
    }),
  upgrade: (body: { telegram_id: number; inventory_ids?: number[]; target_gift_id?: number; mystery?: boolean; bet_stars?: number }) => {
    const form = new URLSearchParams({
      telegram_id: String(body.telegram_id),
      ...(body.inventory_ids && body.inventory_ids.length > 0 ? { inventory_ids: JSON.stringify(body.inventory_ids) } : {}),
      ...(body.bet_stars !== undefined && body.bet_stars > 0 ? { bet_stars: String(body.bet_stars) } : {}),
      ...(body.target_gift_id !== undefined ? { target_gift_id: String(body.target_gift_id) } : {}),
      ...(body.mystery ? { mystery: "true" } : {}),
      ...(tg?.initData ? { init_data: tg.initData } : {}),
    });
    return request<UpgradeResult>("/api/upgrade", { method: "POST", body: form }, { includeTelegramInitData: false });
  },
  startMines: (telegramId: number, betStars: number, mines: number) =>
    request<ServerMinesGame>("/api/mines/start", { method: "POST", body: JSON.stringify({ telegram_id: telegramId, bet_stars: betStars, mines }) }),
  openMine: (telegramId: number, sessionId: number, cell: number) =>
    request<ServerMinesGame>("/api/mines/open", { method: "POST", body: JSON.stringify({ telegram_id: telegramId, session_id: sessionId, cell }) }),
  cashoutMines: (telegramId: number, sessionId: number) =>
    request<ServerMinesGame>("/api/mines/cashout", { method: "POST", body: JSON.stringify({ telegram_id: telegramId, session_id: sessionId }) }),
  rocketRound: (telegramId: number) =>
    request<RocketRound>(`/api/rocket/round?telegram_id=${telegramId}`),
  rocketBet: (telegramId: number, betStars: number) =>
    request<RocketBetResult>("/api/rocket/bet", { method: "POST", body: JSON.stringify({ telegram_id: telegramId, bet_stars: betStars }) }),
  rocketCashout: (telegramId: number, roundId: number) =>
    request<RocketRound>("/api/rocket/cashout", { method: "POST", body: JSON.stringify({ telegram_id: telegramId, round_id: roundId }) }),
  rocketHistory: () =>
    request<RocketHistory>("/api/rocket/history"),
  spend: (telegramId: number, amountStars: number, label: string) =>
    request<{ balance_stars: number; balance_ton: number }>("/api/wallet/spend", {
      method: "POST",
      body: JSON.stringify({ telegram_id: telegramId, amount_stars: amountStars, label }),
    }),
  credit: (telegramId: number, amountStars: number, label: string) =>
    request<{ balance_stars: number; balance_ton: number }>("/api/wallet/credit", {
      method: "POST",
      body: JSON.stringify({ telegram_id: telegramId, amount_stars: amountStars, label }),
    }),
  depositStars: (telegramId: number, stars: number) =>
    request<StarsInvoice>("/api/wallet/deposit/stars", {
      method: "POST",
      body: JSON.stringify({ telegram_id: telegramId, stars }),
    }),
  depositTon: (telegramId: number, ton: number) =>
    request<TonInvoice>("/api/wallet/deposit/ton", {
      method: "POST",
      body: JSON.stringify({ telegram_id: telegramId, ton }),
    }),
  checkTonDeposit: (telegramId: number, paymentId: number) =>
    request<TonCheckResult>("/api/wallet/deposit/ton/check", {
      method: "POST",
      body: JSON.stringify({ telegram_id: telegramId, payment_id: paymentId }),
    }),
  createDeposit: (telegramId: number, amount: number) =>
    request<TonConnectDeposit>("/api/deposits", { method: "POST", body: JSON.stringify({ telegram_id: telegramId, amount }) }),
  getDeposit: (depositId: string, telegramId: number) =>
    request<{ status: "pending" | "credited" | "expired"; balance_stars?: number }>(`/api/deposits/${encodeURIComponent(depositId)}?telegram_id=${telegramId}`),
  getInventory: (telegramId: number) =>
    request<InventoryList>(`/api/inventory/${telegramId}`),
  openCase: (telegramId: number, caseId: string) =>
    request<{
      prize: Prize;
      bet_stars: number;
      prize_stars: number;
      sell_value_stars: number;
      inventory_id: number;
      balance_stars: number;
      balance_ton: number;
    }>(`/api/cases/open?telegram_id=${telegramId}`, {
      method: "POST",
      body: JSON.stringify({ case_id: caseId }),
    }),
  openCasesMany: (telegramId: number, caseId: string, count: number) =>
    request<{
      case_id: string;
      count: number;
      results: { prize: Prize; prize_stars: number; inventory_id: number | null }[];
      total_bet_stars: number;
      total_bet_ton: number;
      total_prize_stars: number;
      total_prize_ton: number;
      balance_stars: number;
      balance_ton: number;
    }>(`/api/cases/open-many?telegram_id=${telegramId}`, {
      method: "POST",
      body: JSON.stringify({ case_id: caseId, count }),
    }),
  sellInventoryItem: (telegramId: number, inventoryId: number) =>
    request<SellResult>(`/api/inventory/sell-item?telegram_id=${telegramId}`, {
      method: "POST",
      body: JSON.stringify({ inventory_id: inventoryId }),
    }),
  sellAllInventory: (telegramId: number) =>
    request<SellAllResult>(`/api/inventory/sell-all?telegram_id=${telegramId}`, {
      method: "POST",
      body: JSON.stringify({}),
    }),
  withdrawInventoryItem: (telegramId: number, inventoryId: number) =>
    request<WithdrawResult>(`/api/inventory/withdraw-item?telegram_id=${telegramId}`, {
      method: "POST",
      body: JSON.stringify({ inventory_id: inventoryId }),
    }),
  getWithdrawals: (telegramId: number) =>
    request<WithdrawalsResponse>(`/api/inventory/withdrawals/${telegramId}`),
  cancelWithdrawal: (telegramId: number, withdrawalId: number) =>
    request<{ id: number; status: string; inventory_id: number; message: string }>(
      `/api/inventory/withdrawals/${withdrawalId}/cancel?telegram_id=${telegramId}`,
      { method: "POST" },
    ),
  getVaultStatus: (telegramId: number) =>
    request<VaultStatus>(`/api/admin/vault?telegram_id=${telegramId}`),
  runVault: (telegramId: number) =>
    request<{ processed: Record<string, number>; status: VaultStatus }>(
      `/api/admin/vault/run?telegram_id=${telegramId}`,
      { method: "POST" },
    ),
  syncVault: (telegramId: number) =>
    request<{ synced: number; error: string; status: VaultStatus }>(
      `/api/admin/vault/sync?telegram_id=${telegramId}`,
      { method: "POST" },
    ),
  resetUsersData: (telegramId: number) =>
    request<{ ok: boolean; cleared: string[] }>(
      `/api/admin/reset-users?telegram_id=${telegramId}`,
      { method: "POST", body: JSON.stringify({ confirm: "RESET" }) },
    ),
  adminPromos: (telegramId: number) =>
    request<{ promos: AdminPromo[] }>(`/api/admin/promos?telegram_id=${telegramId}`),
  createPromo: (
    telegramId: number,
    payload: { code: string; amount_stars: number; uses_total: number; expires_in_hours?: number | null },
  ) =>
    request<{ ok: boolean; promo: AdminPromo }>(
      `/api/admin/promos?telegram_id=${telegramId}`,
      { method: "POST", body: JSON.stringify(payload) },
    ),
  deletePromo: (telegramId: number, code: string) =>
    request<{ ok: boolean; code: string; used: number; uses_total: number }>(
      `/api/admin/promos/${encodeURIComponent(code)}?telegram_id=${telegramId}`,
      { method: "DELETE" },
    ),
  adminUsers: (telegramId: number, query: string) =>
    request<{ users: AdminUser[] }>(
      `/api/admin/users?telegram_id=${telegramId}&q=${encodeURIComponent(query)}`,
    ),
  setAdminRights: (telegramId: number, targetId: number, enabled: boolean) =>
    request<{ ok: boolean; user: AdminUser }>(
      `/api/admin/users/${targetId}/admin?telegram_id=${telegramId}`,
      { method: "POST", body: JSON.stringify({ enabled }) },
    ),
  setUserAccess: (telegramId: number, targetId: number, enabled: boolean) =>
    request<{ ok: boolean; user: AdminUser }>(
      `/api/admin/users/${targetId}/access?telegram_id=${telegramId}`,
      { method: "POST", body: JSON.stringify({ enabled }) },
    ),
  setUserLuck: (telegramId: number, targetId: number, luck: number) =>
    request<{ ok: boolean; user: AdminUser }>(
      `/api/admin/users/${targetId}/luck?telegram_id=${telegramId}`,
      { method: "POST", body: JSON.stringify({ luck }) },
    ),
  addBalance: (telegramId: number, targetId: number, amountStars: number) =>
    request<{ ok: boolean; user: AdminUser }>(
      `/api/admin/users/${targetId}/balance?telegram_id=${telegramId}`,
      { method: "POST", body: JSON.stringify({ amount_stars: amountStars }) },
    ),
  adminSettings: (telegramId: number) =>
    request<AdminSettings>(`/api/admin/settings?telegram_id=${telegramId}`),
  adminActions: (telegramId: number, limit = 50) =>
    request<{ actions: AdminActionEntry[] }>(
      `/api/admin/actions?telegram_id=${telegramId}&limit=${limit}`,
    ),
  adminRtp: (telegramId: number, days: number) =>
    request<RtpReport>(`/api/admin/rtp?telegram_id=${telegramId}&days=${days}`),
  setGlobalReturnFactor: (telegramId: number, factor: number) =>
    request<{ ok: boolean; global_return_factor: number }>(
      `/api/admin/settings/global-return-factor?telegram_id=${telegramId}`,
      { method: "POST", body: JSON.stringify({ factor }) },
    ),
  setCaseLuck: (telegramId: number, caseId: string, luck: number) =>
    request<{ ok: boolean }>(
      `/api/admin/cases/${encodeURIComponent(caseId)}/luck?telegram_id=${telegramId}`,
      { method: "POST", body: JSON.stringify({ luck }) },
    ),
};
