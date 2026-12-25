import { useCallback, useEffect, useState } from "react";
import {
  api,
  type AdminActionEntry,
  type AdminCaseSetting,
  type AdminPromo,
  type AdminUser,
  type Gift,
  type GiveawayInfo,
  type RtpReport,
  type VaultStatus,
} from "../api";

function accessLabel(hasAccess: boolean) {
  return hasAccess ? "Доступ есть ✅" : "Доступ закрыт 🔒";
}
import { fmt } from "../lib/format";
import Sheet from "../ui/Sheet";

/** Готовые ступени удачи. Сервер всё равно ограничивает значение MAX_LUCK. */
const LUCK_STEPS = [1, 1.5, 2, 3, 5];
const RETURN_STEPS = [1, 0.9, 0.8, 0.7, 0.6, 0.5];

function luckLabel(value: number) {
  return value > 1 ? `×${fmt(value)}` : "обычные";
}

const ACTION_LABELS: Record<string, string> = {
  admin: "Права админа",
  access: "Доступ к боту",
  user_luck: "Удача игрока",
  balance: "Баланс",
  return_factor: "Return factor",
  case_luck: "Удача кейса",
  vault_run: "Очередь вывода",
  vault_sync: "Синхронизация банка",
  vault_reconcile: "Сверка банка",
  promo_create: "Создал промокод",
  promo_delete: "Удалил промокод",
  giveaway_create: "Создал розыгрыш",
  giveaway_draw: "Провёл розыгрыш",
  giveaway_cancel: "Отменил розыгрыш",
  reset_users: "Сброс данных игроков",
};

const GIVEAWAY_STATUS_LABELS: Record<GiveawayInfo["status"], string> = {
  active: "активен",
  finished: "завершён",
  cancelled: "отменён",
};

function actionTime(value: string | null) {
  if (!value) return "";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "";
  return date.toLocaleString("ru-RU", {
    day: "2-digit",
    month: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
  });
}

export default function AdminModal({
  telegramId,
  starsPerTon,
  onClose,
  onChanged,
}: {
  telegramId: number;
  starsPerTon?: number;
  onClose: () => void;
  onChanged: () => void;
}) {
  const [query, setQuery] = useState("");
  const [users, setUsers] = useState<AdminUser[]>([]);
  const [cases, setCases] = useState<AdminCaseSetting[]>([]);
  const [maxLuck, setMaxLuck] = useState(5);
  const [returnFactor, setReturnFactor] = useState(1);
  const [amounts, setAmounts] = useState<Record<number, string>>({});
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [note, setNote] = useState("");
  const [userPriceFilter, setUserPriceFilter] = useState<number | null>(null);
  const [vault, setVault] = useState<VaultStatus | null>(null);
  const [vaultError, setVaultError] = useState("");
  const [promos, setPromos] = useState<AdminPromo[] | null>(null);
  const [promosError, setPromosError] = useState("");
  const [promoCode, setPromoCode] = useState("");
  const [promoTon, setPromoTon] = useState("");
  const [promoUses, setPromoUses] = useState("");
  const [promoHours, setPromoHours] = useState("");
  const [promoBusy, setPromoBusy] = useState(false);
  const [actions, setActions] = useState<AdminActionEntry[] | null>(null);
  const [logBusy, setLogBusy] = useState(false);
  const [rtp, setRtp] = useState<RtpReport | null>(null);
  const [rtpBusy, setRtpBusy] = useState(false);
  const [resetBusy, setResetBusy] = useState(false);
  const [giveaways, setGiveaways] = useState<GiveawayInfo[] | null>(null);
  const [giveawaysError, setGiveawaysError] = useState("");
  const [giveawayBusy, setGiveawayBusy] = useState(false);
  const [gwTitle, setGwTitle] = useState("");
  const [gwDescription, setGwDescription] = useState("");
  const [gwEndsAt, setGwEndsAt] = useState("");
  const [gwPlaces, setGwPlaces] = useState("30");
  const [gwGifts, setGwGifts] = useState<Gift[] | null>(null);
  const [gwGiftsError, setGwGiftsError] = useState("");
  const [gwGiftIds, setGwGiftIds] = useState<number[]>([]);
  const tonRate = starsPerTon ?? 100;

  const load = useCallback(async () => {
    setBusy(true);
    setError("");
    try {
      const [found, settings] = await Promise.all([
        api.adminUsers(telegramId, ""),
        api.adminSettings(telegramId),
      ]);
      setUsers(found.users);
      setCases(settings.cases);
      setMaxLuck(settings.max_luck);
      setReturnFactor(settings.global_return_factor);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Не удалось открыть админ-панель");
    } finally {
      setBusy(false);
    }
  }, [telegramId]);

  useEffect(() => {
    void load();
  }, [load]);

  const loadVault = useCallback(async () => {
    try {
      setVault(await api.getVaultStatus(telegramId));
      setVaultError("");
    } catch (err) {
      // Не смешиваем ошибку с загрузкой: иначе «Загружаем состояние банка…»
      // висит вечно и причину не видно.
      setVault(null);
      setVaultError(
        err instanceof Error ? err.message : "Не удалось загрузить состояние банка",
      );
      console.warn("vault status unavailable", err);
    }
  }, [telegramId]);

  useEffect(() => {
    void loadVault();
  }, [loadVault]);

  const loadPromos = useCallback(async () => {
    try {
      const result = await api.adminPromos(telegramId);
      setPromos(result.promos);
      setPromosError("");
    } catch (err) {
      setPromos(null);
      setPromosError(
        err instanceof Error ? err.message : "Не удалось загрузить промокоды",
      );
    }
  }, [telegramId]);

  useEffect(() => {
    void loadPromos();
  }, [loadPromos]);

  const loadGiveaways = useCallback(async () => {
    try {
      const result = await api.adminGiveaways(telegramId);
      setGiveaways(result.giveaways);
      setGiveawaysError("");
    } catch (err) {
      setGiveaways(null);
      setGiveawaysError(
        err instanceof Error ? err.message : "Не удалось загрузить розыгрыши",
      );
    }
  }, [telegramId]);

  useEffect(() => {
    void loadGiveaways();
  }, [loadGiveaways]);

  const loadGwGifts = useCallback(async () => {
    setGwGiftsError("");
    try {
      const list = await api.getGifts();
      setGwGifts(list.filter((gift) => gift.is_nft));
    } catch (err) {
      setGwGifts(null);
      setGwGiftsError(
        err instanceof Error ? err.message : "Не удалось загрузить NFT-подарки",
      );
    }
  }, []);

  useEffect(() => {
    void loadGwGifts();
  }, [loadGwGifts]);

  async function loadRtp(days: number) {
    setRtpBusy(true);
    setError("");
    try {
      setRtp(await api.adminRtp(telegramId, days));
    } catch (err) {
      setError(err instanceof Error ? err.message : "Не удалось посчитать экономику");
    } finally {
      setRtpBusy(false);
    }
  }

  async function toggleLog() {
    if (actions !== null) {
      setActions(null);
      return;
    }
    setLogBusy(true);
    setError("");
    try {
      const result = await api.adminActions(telegramId);
      setActions(result.actions);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Не удалось загрузить журнал");
    } finally {
      setLogBusy(false);
    }
  }

  async function runVaultNow() {
    setBusy(true);
    setError("");
    setNote("");
    try {
      const result = await api.runVault(telegramId);
      const processed = result.processed ?? {};
      setNote(
        `Очередь обработана: доставлено ${processed.delivered ?? 0}, ждёт ${processed.queued ?? 0}`,
      );
      setVault(result.status);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Не удалось обработать очередь");
    } finally {
      setBusy(false);
    }
  }

  async function syncVaultNow() {
    setBusy(true);
    setError("");
    setNote("");
    try {
      const result = await api.syncVault(telegramId);
      setVault(result.status);
      setVaultError("");
      setNote(
        result.error
          ? `Синхронизация не удалась: ${result.error}`
          : `Банк синхронизирован: обновлено подарков — ${result.synced}`,
      );
    } catch (err) {
      setError(err instanceof Error ? err.message : "Не удалось синхронизировать банк");
    } finally {
      setBusy(false);
    }
  }

  async function resetUsersNow() {
    const answer = window.prompt(
      "Это удалит ВСЕ данные игроков: балансы, инвентарь, историю игр, статистику профиля (лучший дроп, любимый кейс), платежи и активации промокодов.\n" +
        "Каталог подарков, настройки игр, промокоды и банк подарков не пострадают.\n\n" +
        "Введите RESET для подтверждения:",
    );
    if ((answer ?? "").trim().toUpperCase() !== "RESET") {
      setNote("Сброс отменён: подтверждение не введено.");
      return;
    }
    setResetBusy(true);
    setError("");
    setNote("");
    try {
      const result = await api.resetUsersData(telegramId);
      setNote(`Данные игроков сброшены: очищено таблиц — ${result.cleared.length}.`);
      setUsers([]);
      onChanged();
      void load();
      void loadVault();
      void loadPromos();
      void loadGiveaways();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Не удалось сбросить данные");
    } finally {
      setResetBusy(false);
    }
  }

  function toggleGwGift(giftId: number) {
    setGwGiftIds((cur) =>
      cur.includes(giftId)
        ? cur.filter((id) => id !== giftId)
        : [...cur, giftId],
    );
  }

  async function createGiveaway() {
    const title = gwTitle.trim();
    if (!title) {
      setError("Введите название розыгрыша");
      return;
    }
    const places = Number(gwPlaces);
    if (!Number.isInteger(places) || places < 1 || places > 200) {
      setError("Количество призовых мест — целое число от 1 до 200");
      return;
    }
    if (gwGiftIds.length === 0) {
      setError("Выберите хотя бы один NFT-подарок из списка");
      return;
    }
    let endsAt: string | null = null;
    if (gwEndsAt.trim()) {
      const date = new Date(gwEndsAt);
      if (Number.isNaN(date.getTime()) || date.getTime() <= Date.now()) {
        setError("Дата окончания должна быть в будущем");
        return;
      }
      endsAt = date.toISOString();
    }
    setGiveawayBusy(true);
    setError("");
    setNote("");
    try {
      const result = await api.createGiveaway(telegramId, {
        title,
        description: gwDescription.trim() || null,
        ends_at: endsAt,
        places,
        prizes: gwGiftIds.map((giftId) => ({ gift_id: giftId })),
      });
      setNote(
        `Розыгрыш «${result.giveaway.title}» запущен: ${result.giveaway.places} призовых мест, в списке ${result.giveaway.prizes.length} NFT-подарков`,
      );
      setGwTitle("");
      setGwDescription("");
      setGwEndsAt("");
      setGwPlaces("30");
      setGwGiftIds([]);
      void loadGiveaways();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Не удалось создать розыгрыш");
    } finally {
      setGiveawayBusy(false);
    }
  }

  async function drawGiveaway(row: GiveawayInfo) {
    if (
      !window.confirm(
        `Завершить розыгрыш «${row.title}» и выбрать победителей? Каждый победитель получит случайный NFT-подарок из списка; подарки закрепятся в профилях.`,
      )
    ) {
      return;
    }
    setGiveawayBusy(true);
    setError("");
    setNote("");
    try {
      const result = await api.drawGiveaway(telegramId, row.id);
      const winners = result.giveaway.winners ?? [];
      setGiveaways((cur) =>
        cur
          ? cur.map((item) =>
              item.id === result.giveaway.id ? result.giveaway : item,
            )
          : cur,
      );
      setNote(
        `Розыгрыш «${row.title}» завершён. Победителей: ${winners.length}` +
          (winners.length > 0
            ? ` (${winners
                .map(
                  (winner) =>
                    `${winner.place}. ${winner.username ? `@${winner.username}` : "игрок"} — ${winner.title}`,
                )
                .join(", ")})`
            : ""),
      );
      void loadGiveaways();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Не удалось провести розыгрыш");
    } finally {
      setGiveawayBusy(false);
    }
  }

  async function cancelGiveaway(row: GiveawayInfo) {
    if (!window.confirm(`Отменить розыгрыш «${row.title}» без выбора победителей?`)) {
      return;
    }
    setGiveawayBusy(true);
    setError("");
    setNote("");
    try {
      const result = await api.cancelGiveaway(telegramId, row.id);
      setGiveaways((cur) =>
        cur
          ? cur.map((item) =>
              item.id === result.giveaway.id ? result.giveaway : item,
            )
          : cur,
      );
      setNote(`Розыгрыш «${row.title}» отменён`);
      void loadGiveaways();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Не удалось отменить розыгрыш");
    } finally {
      setGiveawayBusy(false);
    }
  }

  async function createPromo() {
    const code = promoCode.trim().toUpperCase();
    const tonAmount = Number(promoTon.replace(",", "."));
    const uses = Math.round(Number(promoUses));
    const hoursRaw = promoHours.trim();
    const hours = hoursRaw === "" ? null : Math.round(Number(hoursRaw));
    if (!code) {
      setError("Введите код промокода");
      return;
    }
    if (!Number.isFinite(tonAmount) || tonAmount <= 0) {
      setError("Введите сумму промокода в TON больше 0");
      return;
    }
    if (!Number.isFinite(uses) || uses < 1) {
      setError("Введите количество активаций от 1");
      return;
    }
    if (hours !== null && (!Number.isFinite(hours) || hours < 1)) {
      setError("Срок действия — пусто (без срока) или число часов от 1");
      return;
    }
    setPromoBusy(true);
    setError("");
    setNote("");
    try {
      const amountStars = Math.round(tonAmount * tonRate);
      const result = await api.createPromo(telegramId, {
        code,
        amount_stars: amountStars,
        uses_total: uses,
        expires_in_hours: hours,
      });
      setNote(
        `Промокод ${result.promo.code} создан: ${fmt(tonAmount)} TON × ${uses} активаций`,
      );
      setPromoCode("");
      setPromoTon("");
      setPromoUses("");
      setPromoHours("");
      void loadPromos();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Не удалось создать промокод");
    } finally {
      setPromoBusy(false);
    }
  }

  async function deletePromo(promo: AdminPromo) {
    if (!window.confirm(`Удалить промокод ${promo.code}? Использован ${promo.used} из ${promo.uses_total}.`)) return;
    setPromoBusy(true);
    setError("");
    setNote("");
    try {
      const result = await api.deletePromo(telegramId, promo.code);
      setNote(
        `Промокод ${result.code} удалён (использовано ${result.used} из ${result.uses_total})`,
      );
      void loadPromos();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Не удалось удалить промокод");
    } finally {
      setPromoBusy(false);
    }
  }

  async function search() {
    setBusy(true);
    setError("");
    setNote("");
    try {
      const found = await api.adminUsers(telegramId, query);
      setUsers(found.users);
      if (found.users.length === 0) setNote("Игрок не найден. Проверьте ID или username.");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Поиск не удался");
    } finally {
      setBusy(false);
    }
  }

  function patchUser(updated: AdminUser) {
    setUsers((cur) =>
      cur.map((user) => (user.telegram_id === updated.telegram_id ? updated : user)),
    );
  }

  async function toggleAdmin(user: AdminUser) {
    setBusy(true);
    setError("");
    setNote("");
    try {
      const result = await api.setAdminRights(telegramId, user.telegram_id, !user.is_admin);
      patchUser(result.user);
      setNote(
        `${user.username ? `@${user.username}` : user.telegram_id}: ${
          result.user.is_admin ? "админка выдана" : "админка снята"
        }`,
      );
      if (user.telegram_id === telegramId) onChanged();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Не удалось изменить права");
    } finally {
      setBusy(false);
    }
  }

  async function toggleAccess(user: AdminUser) {
    setBusy(true);
    setError("");
    setNote("");
    try {
      const result = await api.setUserAccess(telegramId, user.telegram_id, !user.has_access);
      patchUser(result.user);
      setNote(
        `${user.username ? `@${user.username}` : user.telegram_id}: ${
          result.user.has_access ? "доступ открыт" : "доступ закрыт"
        }`,
      );
    } catch (err) {
      setError(err instanceof Error ? err.message : "Не удалось изменить доступ");
    } finally {
      setBusy(false);
    }
  }

  async function applyUserLuck(user: AdminUser, luck: number) {
    setBusy(true);
    setError("");
    setNote("");
    try {
      const result = await api.setUserLuck(telegramId, user.telegram_id, luck);
      patchUser(result.user);
      setNote(
        `${user.username ? `@${user.username}` : user.telegram_id}: удача ${luckLabel(luck)}`,
      );
      if (user.telegram_id === telegramId) onChanged();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Не удалось изменить удачу");
    } finally {
      setBusy(false);
    }
  }

  async function addBalance(user: AdminUser) {
    const raw = (amounts[user.telegram_id] ?? "").trim();
    const amount = Math.round(Number(raw));
    if (!Number.isFinite(amount) || amount < 1) {
      setError("Введите сумму больше 0");
      return;
    }
    setBusy(true);
    setError("");
    setNote("");
    try {
      const result = await api.addBalance(telegramId, user.telegram_id, amount);
      patchUser(result.user);
      setAmounts((cur) => ({ ...cur, [user.telegram_id]: "" }));
      const rate = starsPerTon ?? 100;
      setNote(
        `${user.username ? `@${user.username}` : user.telegram_id}: зачислено ${fmt(amount / rate)} TON`,
      );
      if (user.telegram_id === telegramId) onChanged();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Не удалось начислить баланс");
    } finally {
      setBusy(false);
    }
  }

  async function applyCaseLuck(item: AdminCaseSetting, luck: number) {
    setBusy(true);
    setError("");
    setNote("");
    try {
      await api.setCaseLuck(telegramId, item.id, luck);
      setCases((cur) =>
        cur.map((setting) =>
          setting.id === item.id ? { ...setting, luck_multiplier: luck } : setting,
        ),
      );
      setNote(`«${item.title}»: удача ${luckLabel(luck)}`);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Не удалось изменить шансы");
    } finally {
      setBusy(false);
    }
  }

  async function applyReturnFactor(factor: number) {
    setBusy(true);
    setError("");
    setNote("");
    try {
      const result = await api.setGlobalReturnFactor(telegramId, factor);
      setReturnFactor(result.global_return_factor);
      setNote(`Общий коэффициент выплат: ${Math.round(result.global_return_factor * 100)}%. Новые раунды используют это значение.`);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Не удалось изменить общий коэффициент");
    } finally {
      setBusy(false);
    }
  }

  const steps = LUCK_STEPS.filter((value) => value <= maxLuck);

  return (
    <Sheet title="Админ-панель" onClose={onClose} tall>
      {error && <p className="notice bad">{error}</p>}
      {note && <p className="notice good">{note}</p>}

      <section className="admin-block">
        <h3 className="admin-title">Банк подарков</h3>
        {vault ? (
          <>
            <div className="vault-grid">
              <div className={`vault-cell ${vault.ready ? "good" : "bad"}`}>
                <small>
                  Статус ·{" "}
                  {vault.backend === "userbot"
                    ? "userbot"
                    : vault.backend === "business"
                      ? "Business"
                      : "нет"}
                </small>
                <b>{vault.ready ? "работает" : vault.connected ? "нет прав" : "не подключён"}</b>
              </div>
              <div className="vault-cell">
                <small>Подарков в банке</small>
                <b>{vault.gifts_in_bank}</b>
              </div>
              {vault.bank_stars_balance != null && (
                <div className="vault-cell">
                  <small>Stars на банке</small>
                  <b>{vault.bank_stars_balance}</b>
                </div>
              )}
              <div className="vault-cell">
                <small>В очереди</small>
                <b>{vault.queue.pending}</b>
              </div>
              <div className="vault-cell">
                <small>Доставлено / ошибки</small>
                <b>
                  {vault.queue.delivered} / {vault.queue.failed}
                </b>
              </div>
            </div>
            {vault.backend === "none" && (
              <p className="vault-hint">
                Userbot не настроен. Не хватает:{" "}
                {[
                  !vault.userbot.api_id_set ? "TELEGRAM_API_ID" : "",
                  !vault.userbot.api_hash_set ? "TELEGRAM_API_HASH" : "",
                  !vault.userbot.session_set ? "TELEGRAM_USER_SESSION" : "",
                  !vault.userbot.available ? "пакет telethon" : "",
                ]
                  .filter(Boolean)
                  .join(", ") || "неизвестно"}
                . Сессию создаёт <code>backend/userbot_login.py</code> (инструкция —{" "}
                <code>backend/USERBOT_SETUP.md</code>).
                {vault.owner_configured
                  ? " Telegram Business подключён, но не готов выдавать подарки."
                  : ""}
              </p>
            )}
            {vault.backend === "userbot" && (
              <p className="vault-hint">
                Userbot:{" "}
                {vault.userbot.connected
                  ? "подключён"
                  : vault.userbot.configured
                    ? "настроен, соединение при первой передаче"
                    : "не настроен"}
                . Передаются только коллекционные (NFT) подарки.
              </p>
            )}
            {vault.backend === "business" && vault.connected && !vault.ready && (
              <p className="vault-hint">
                Не хватает прав:{" "}
                {[!vault.can_view_gifts ? "просмотр подарков" : "", !vault.can_transfer_gifts ? "передача подарков" : ""]
                  .filter(Boolean)
                  .join(", ")}
                . Включите их в настройках Telegram Business.
              </p>
            )}
            {vault.ready && vault.available_gifts.length > 0 && (
              <div className="vault-stock">
                {vault.available_gifts.map((gift) => (
                  <span key={gift.name} className="vault-chip">
                    {gift.name}
                    {gift.count > 1 ? ` ×${gift.count}` : ""}
                  </span>
                ))}
              </div>
            )}
            {vault.ready && vault.available_gifts.length === 0 && (
              <p className="vault-hint">В банке нет подарков, доступных для передачи.</p>
            )}
            {vault.missing_gifts && vault.missing_gifts.length > 0 && (
              <>
                <p className="vault-hint">🛒 Не хватает в банке под очередь:</p>
                <div className="vault-stock">
                  {vault.missing_gifts.map((gift) => (
                    <span key={gift.name} className="vault-chip">
                      {gift.name} · надо ещё {gift.shortfall} (в очереди {gift.pending}, доступно {gift.available})
                    </span>
                  ))}
                </div>
              </>
            )}
            <p className="vault-hint">
              Вывод полностью автоматический: очередь проверяется каждые {vault.poll_seconds} с.
              {vault.stock_error ? ` Ошибка чтения банка: ${vault.stock_error}` : ""}
            </p>
            <button className="btn primary wide" onClick={() => void runVaultNow()} disabled={busy}>
              {busy ? "Обрабатываем…" : "Обработать очередь сейчас"}
            </button>
            <button className="btn wide" onClick={() => void syncVaultNow()} disabled={busy}>
              {busy ? "…" : "Синхронизировать банк"}
            </button>
          </>
        ) : vaultError ? (
          <>
            <p className="notice bad">Не удалось загрузить состояние банка: {vaultError}</p>
            <button className="btn wide" onClick={() => void loadVault()}>
              Повторить
            </button>
          </>
        ) : (
          <p className="vault-hint">Загружаем состояние банка…</p>
        )}
      </section>

      <section className="admin-block">
        <h3 className="admin-title">Промокоды</h3>
        <p className="fine">
          Код активируется игроком в приложении один раз на человека. Срок —
          часы от создания; пусто — без срока. Те же коды видны боту:{" "}
          <code>/promos</code>, <code>/del_promo КОД</code>.
        </p>
        <div className="admin-search">
          <input
            className="admin-input"
            value={promoCode}
            onChange={(e) => setPromoCode(e.target.value)}
            placeholder="Код (напр. OPEN)"
            disabled={promoBusy}
          />
          <input
            className="admin-input small"
            value={promoTon}
            onChange={(e) => setPromoTon(e.target.value)}
            placeholder="Сумма, TON"
            inputMode="decimal"
            disabled={promoBusy}
          />
          <input
            className="admin-input small"
            value={promoUses}
            onChange={(e) => setPromoUses(e.target.value)}
            placeholder="Активаций"
            inputMode="numeric"
            disabled={promoBusy}
          />
          <input
            className="admin-input small"
            value={promoHours}
            onChange={(e) => setPromoHours(e.target.value)}
            placeholder="Срок, часов (пусто)"
            inputMode="numeric"
            disabled={promoBusy}
          />
          <button className="btn primary" onClick={() => void createPromo()} disabled={promoBusy}>
            {promoBusy ? "…" : "Создать"}
          </button>
        </div>
        {promosError ? (
          <>
            <p className="notice bad">Не удалось загрузить промокоды: {promosError}</p>
            <button className="btn wide" onClick={() => void loadPromos()}>
              Повторить
            </button>
          </>
        ) : promos === null ? (
          <p className="fine">Загружаем промокоды…</p>
        ) : promos.length === 0 ? (
          <p className="fine">Промокодов пока нет.</p>
        ) : (
          promos.map((promo) => (
            <div className="admin-case-row" key={promo.code}>
              <div>
                <b>{promo.code}</b>
                <small>
                  {" "}
                  · {fmt(promo.amount_stars / tonRate)} TON · использовано{" "}
                  {promo.used} из {promo.uses_total}
                  {promo.expires_at
                    ? ` · срок до ${actionTime(promo.expires_at)}`
                    : " · без срока"}
                </small>
              </div>
              <button
                className="btn small danger"
                onClick={() => void deletePromo(promo)}
                disabled={promoBusy}
              >
                Удалить
              </button>
            </div>
          ))
        )}
      </section>

      <section className="admin-block">
        <h3 className="admin-title">Розыгрыш</h3>
        <p className="fine">
          Один активный розыгрыш за раз. Билеты: 1 за кнопку «Участвовать»,
          +1 пригласившему за первое действие друга (кейс или пополнение),
          +1 за каждое пополнение от 3 TON в эквиваленте (TON или Stars).
          Билеты начисляются только после подписки на обязательные каналы
          проекта. Победителей — от 1 до 200 (по умолчанию 30): админ задаёт
          список NFT-подарков из каталога, каждый победитель получает случайный
          подарок из списка. Подарок закрепляется в профиле без инвентаря,
          продажи и вывода. Если участников меньше мест, подарки получат все
          участники.
        </p>

        {giveawaysError ? (
          <>
            <p className="notice bad">Не удалось загрузить розыгрыши: {giveawaysError}</p>
            <button className="btn wide" onClick={() => void loadGiveaways()}>
              Повторить
            </button>
          </>
        ) : giveaways === null ? (
          <p className="fine">Загружаем розыгрыши…</p>
        ) : giveaways.length === 0 ? (
          <p className="fine">Розыгрышей ещё не было.</p>
        ) : (
          <div className="admin-users">
            {giveaways.map((row) => (
              <div className="admin-user" key={row.id}>
                <div className="admin-user-head">
                  <b>{row.title}</b>
                  <span className="admin-tag">
                    {GIVEAWAY_STATUS_LABELS[row.status] ?? row.status}
                  </span>
                </div>
                <div className="admin-row">
                  <span className="admin-label">Билеты</span>
                  <span>
                    участников {row.participants} · всего {row.tickets_total}
                    {" "}(участие {row.tickets.participation}, друзья{" "}
                    {row.tickets.friend}, пополнения {row.tickets.deposit})
                  </span>
                </div>
                <div className="admin-row">
                  <span className="admin-label">Мест</span>
                  <span>{row.places}</span>
                </div>
                <div className="admin-row">
                  <span className="admin-label">Пул NFT</span>
                  <span>
                    {row.prizes
                      .map((prize) => `${prize.title} (${fmt(prize.amount_ton)} TON)`)
                      .join(", ")}
                  </span>
                </div>
                {row.ends_at && (
                  <div className="admin-row">
                    <span className="admin-label">До</span>
                    <span>{actionTime(row.ends_at)}</span>
                  </div>
                )}
                {row.finished_at && (
                  <div className="admin-row">
                    <span className="admin-label">Финиш</span>
                    <span>{actionTime(row.finished_at)}</span>
                  </div>
                )}
                {row.winners && row.winners.length > 0 && (
                  <div className="admin-row">
                    <span className="admin-label">Победители</span>
                    <span>
                      {row.winners
                        .map(
                          (winner) =>
                            `${winner.place}. ${
                              winner.username ? `@${winner.username}` : "игрок"
                            } — ${winner.title}`,
                        )
                        .join("; ")}
                    </span>
                  </div>
                )}
                {row.status === "active" && (
                  <div className="admin-giveaway-actions">
                    <button
                      type="button"
                      className="btn primary small"
                      onClick={() => void drawGiveaway(row)}
                      disabled={giveawayBusy || row.tickets_total === 0}
                    >
                      {giveawayBusy ? "…" : "Разыграть"}
                    </button>
                    <button
                      type="button"
                      className="btn danger small"
                      onClick={() => void cancelGiveaway(row)}
                      disabled={giveawayBusy}
                    >
                      Отменить
                    </button>
                  </div>
                )}
              </div>
            ))}
          </div>
        )}

        <h4 className="admin-subtitle">Новый розыгрыш</h4>
        <div className="admin-giveaway-form">
          <input
            className="admin-input"
            value={gwTitle}
            onChange={(event) => setGwTitle(event.target.value)}
            placeholder="Название (напр. «Розыгрыш недели»)"
            disabled={giveawayBusy}
          />
          <textarea
            className="admin-input admin-textarea"
            value={gwDescription}
            onChange={(event) => setGwDescription(event.target.value)}
            placeholder="Описание (необязательно)"
            disabled={giveawayBusy}
          />
          <label className="admin-field-label">
            <span>Приём билетов до (необязательно)</span>
            <input
              className="admin-input"
              type="datetime-local"
              value={gwEndsAt}
              onChange={(event) => setGwEndsAt(event.target.value)}
              disabled={giveawayBusy}
            />
          </label>

          <label className="admin-field-label">
            <span>Сколько победителей (призовых мест)</span>
            <input
              className="admin-input"
              type="number"
              min={1}
              max={200}
              step={1}
              value={gwPlaces}
              onChange={(event) => setGwPlaces(event.target.value)}
              inputMode="numeric"
              disabled={giveawayBusy}
            />
          </label>

          <div className="admin-gift-picker">
            <div className="admin-gift-head">
              <span className="admin-gift-summary">
                NFT-подарки в списке: {gwGiftIds.length}
                {gwGifts ? ` из ${gwGifts.length}` : ""}
              </span>
              <div className="admin-giveaway-actions">
                <button
                  type="button"
                  className="btn outline small"
                  onClick={() =>
                    setGwGiftIds((gwGifts ?? []).map((gift) => gift.id))
                  }
                  disabled={
                    giveawayBusy || !gwGifts || gwGifts.length === 0
                  }
                >
                  Выбрать все
                </button>
                <button
                  type="button"
                  className="btn outline small"
                  onClick={() => setGwGiftIds([])}
                  disabled={giveawayBusy || gwGiftIds.length === 0}
                >
                  Очистить
                </button>
              </div>
            </div>
            {gwGiftsError ? (
              <>
                <p className="notice bad">
                  Не удалось загрузить NFT-подарки: {gwGiftsError}
                </p>
                <button
                  type="button"
                  className="btn outline small"
                  onClick={() => void loadGwGifts()}
                >
                  Повторить
                </button>
              </>
            ) : gwGifts === null ? (
              <p className="fine">Загружаем каталог NFT-подарков…</p>
            ) : gwGifts.length === 0 ? (
              <p className="fine">В каталоге нет NFT-подарков.</p>
            ) : (
              <div className="admin-gift-list">
                {gwGifts.map((gift) => {
                  const checked = gwGiftIds.includes(gift.id);
                  return (
                    <label
                      key={gift.id}
                      className={`admin-gift-option${checked ? " on" : ""}`}
                    >
                      <input
                        type="checkbox"
                        checked={checked}
                        onChange={() => toggleGwGift(gift.id)}
                        disabled={giveawayBusy}
                      />
                      <span className="admin-gift-art" aria-hidden="true">
                        {gift.image_url ? (
                          <img
                            src={gift.image_url}
                            alt=""
                            loading="lazy"
                          />
                        ) : (
                          "🎁"
                        )}
                      </span>
                      <span className="admin-gift-name">
                        <b>{gift.name}</b>
                        <small>{fmt(gift.price_stars / tonRate)} TON</small>
                      </span>
                    </label>
                  );
                })}
              </div>
            )}
          </div>

          <div className="admin-giveaway-actions">
            <button
              type="button"
              className="btn primary small"
              onClick={() => void createGiveaway()}
              disabled={giveawayBusy || gwGiftIds.length === 0}
            >
              {giveawayBusy ? "…" : "Запустить розыгрыш"}
            </button>
          </div>
        </div>
      </section>

      <section className="admin-block">
        <h3 className="admin-title">Общий коэффициент выплат · {Math.round(returnFactor * 100)}%</h3>
        <p className="fine">
          Применяется ко всем кейсам, битвам, апгрейду, «Ракетке» и «Минам».
          Ниже 100% дорогие призы выпадают реже, а денежные выплаты уменьшаются.
          Это коэффициент распределения/выплаты, не процент шанса выиграть.
          Уже начатый раунд сохраняет коэффициент на момент старта.
        </p>
        <div className="admin-chips">
          {RETURN_STEPS.map((factor) => (
            <button
              key={factor}
              type="button"
              className={`admin-chip${returnFactor === factor ? " active" : ""}`}
              onClick={() => void applyReturnFactor(factor)}
              disabled={busy}
            >
              {Math.round(factor * 100)}%
            </button>
          ))}
        </div>
      </section>

      <section className="admin-block">
        <h3 className="admin-title">Игроки</h3>
        <form
          className="admin-search"
          onSubmit={(event) => {
            event.preventDefault();
            void search();
          }}
        >
          <input
            className="admin-input"
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            placeholder="Telegram ID или @username"
            inputMode="search"
            autoComplete="off"
          />
          <button className="btn primary" type="submit" disabled={busy}>
            Найти
          </button>
        </form>

        {users.length === 0 ? (
          <p className="empty">
            {busy ? "Загружаем игроков…" : "Никого не нашли. Введите Telegram ID."}
          </p>
        ) : (
          <div className="admin-users">
            {users.map((user) => {
              const isSelf = user.telegram_id === telegramId;
              const cannotRevoke = user.is_root || (isSelf && user.is_admin);
              return (
                <div key={user.telegram_id} className="admin-user">
                  <div className="admin-user-head">
                    <b>{user.username ? `@${user.username}` : "Без username"}</b>
                    <small>
                      ID {user.telegram_id} · {fmt(user.balance_stars / (starsPerTon ?? 100))} TON
                    </small>
                    {user.is_root && <span className="admin-tag">владелец</span>}
                    {user.is_admin && !user.is_root && <span className="admin-tag">админ</span>}
                  </div>

                  <div className="admin-row">
                    <span className="admin-label">Права</span>
                    <button
                      type="button"
                      className="btn outline small"
                      onClick={() => void toggleAdmin(user)}
                      disabled={busy || cannotRevoke}
                      title={
                        user.is_root
                          ? "Владелец задан в ADMIN_IDS — снимается только там"
                          : undefined
                      }
                    >
                      {user.is_admin ? "Снять админку" : "Выдать админку"}
                    </button>
                  </div>

                  <div className="admin-row">
                    <span className="admin-label">Доступ к боту</span>
                    <button
                      type="button"
                      className={`btn outline small ${user.has_access ? "good" : "bad"}`}
                      onClick={() => void toggleAccess(user)}
                      disabled={busy || user.is_root || (isSelf && user.has_access)}
                      title={
                        user.is_root
                          ? "Владелец задан в ADMIN_IDS — доступ всегда есть"
                          : isSelf && user.has_access
                          ? "Нельзя закрыть доступ самому себе"
                          : undefined
                      }
                    >
                      {user.has_access ? "Закрыть доступ" : "Открыть доступ"}
                    </button>
                  </div>

                  <div className="admin-row">
                    <span className="admin-label">Удача</span>
                    <div className="admin-chips">
                      {steps.map((value) => (
                        <button
                          key={value}
                          type="button"
                          className={`admin-chip${
                            user.luck_multiplier === value ? " active" : ""
                          }`}
                          onClick={() => void applyUserLuck(user, value)}
                          disabled={busy}
                        >
                          {luckLabel(value)}
                        </button>
                      ))}
                    </div>
                  </div>

                  <div className="admin-row">
                    <span className="admin-label">Множ. цены</span>
                    <div className="admin-chips">
                      {[2, 5, 10].map((multiplier) => (
                        <button
                          key={multiplier}
                          type="button"
                          className={`admin-chip${
                            userPriceFilter === multiplier ? " active" : ""
                          }`}
                          onClick={() => setUserPriceFilter(multiplier)}
                          disabled={busy}
                        >
                          ×{multiplier}
                        </button>
                      ))}
                    </div>
                  </div>

                  <div className="admin-row">
                    <span className="admin-label">Баланс</span>
                    <div className="admin-balance">
                      <input
                        className="admin-input small"
                        inputMode="numeric"
                        placeholder="Сумма TON"
                        value={amounts[user.telegram_id] ?? ""}
                        onChange={(event) =>
                          setAmounts((cur) => ({
                            ...cur,
                            [user.telegram_id]: event.target.value.replace(/[^\d]/g, ""),
                          }))
                        }
                      />
                      <div className="admin-chips">
                        {[100, 500, 1000].map((value) => (
                          <button
                            key={value}
                            type="button"
                            className="admin-chip"
                            onClick={() =>
                              setAmounts((cur) => ({
                                ...cur,
                                [user.telegram_id]: String(value),
                              }))
                            }
                            disabled={busy}
                          >
                            +{value}
                          </button>
                        ))}
                      </div>
                      <button
                        type="button"
                        className="btn primary small"
                        onClick={() => void addBalance(user)}
                        disabled={busy}
                      >
                        Начислить
                      </button>
                    </div>
                  </div>
                </div>
              );
            })}
          </div>
        )}

        <p className="fine">
          Свой Telegram ID впишите в переменную <b>ADMIN_IDS</b> (Railway → Variables,
          несколько ID через запятую) или в <b>backend/config.py</b>. Игрок должен хотя бы
          раз открыть приложение, чтобы появиться в базе.
        </p>
      </section>

      <section className="admin-block">
        <h3 className="admin-title">Шансы кейсов</h3>
        <p className="fine">
          Множитель повышает вероятность дорогих призов для всех игроков. Персональная
          удача складывается с общей.
        </p>
        {cases.length === 0 ? (
          <p className="empty">Кейсы не загрузились.</p>
        ) : (
          cases.map((item) => (
            <div key={item.id} className="admin-case">
              <div className="admin-user-head">
                <b>{item.title}</b>
                <small>{fmt(item.price)} ◆ за открытие</small>
                {item.luck_multiplier > 1 && (
                  <span className="admin-tag">×{fmt(item.luck_multiplier)}</span>
                )}
              </div>
              <div className="admin-chips">
                {steps.map((value) => (
                  <button
                    key={value}
                    type="button"
                    className={`admin-chip${
                      item.luck_multiplier === value ? " active" : ""
                    }`}
                    onClick={() => void applyCaseLuck(item, value)}
                    disabled={busy}
                  >
                    {luckLabel(value)}
                  </button>
                ))}
              </div>
            </div>
          ))
        )}
      </section>

      <p className="fine">
        Изменения применяются сразу: следующий открытый кейс уже использует новые шансы.
      </p>

      <section className="admin-block">
        <h3 className="admin-title">Журнал действий</h3>
        <p className="fine">
          Кто, кому и что изменил. Запись создаётся автоматически при каждом действии.
        </p>
        <button type="button" className="btn secondary" onClick={() => void toggleLog()} disabled={logBusy}>
          {logBusy ? "Загружаю…" : actions === null ? "Показать журнал" : "Скрыть журнал"}
        </button>
        {actions !== null &&
          (actions.length === 0 ? (
            <p className="empty">Пока пусто — действий ещё не было.</p>
          ) : (
            <div className="admin-users">
              {actions.map((entry) => (
                <div key={entry.id} className="admin-user">
                  <div className="admin-user-head">
                    <b>{ACTION_LABELS[entry.action] ?? entry.action}</b>
                    <small className="muted">{actionTime(entry.created_at)}</small>
                  </div>
                  <div className="admin-row">
                    <span className="admin-label">Админ</span>
                    <span>{entry.admin_telegram_id}</span>
                  </div>
                  {entry.target_telegram_id !== null && (
                    <div className="admin-row">
                      <span className="admin-label">Игрок</span>
                      <span>{entry.target_telegram_id}</span>
                    </div>
                  )}
                  {entry.detail && (
                    <div className="admin-row">
                      <span className="admin-label">Детали</span>
                      <span>{entry.detail}</span>
                    </div>
                  )}
                </div>
              ))}
            </div>
          ))}
      </section>

      <section className="admin-block">
        <h3 className="admin-title">Экономика</h3>
        <p className="fine">
          Фактический возврат против плана. Return factor берётся текущий; RTP кейсов
          считается по базовым шансам, без учёта фактора.
        </p>
        <div className="admin-chips">
          {[
            { days: 1, label: "24 часа" },
            { days: 7, label: "7 дней" },
            { days: 30, label: "30 дней" },
          ].map((period) => (
            <button
              key={period.days}
              type="button"
              className={`admin-chip${rtp?.days === period.days ? " active" : ""}`}
              onClick={() => void loadRtp(period.days)}
              disabled={rtpBusy}
            >
              {period.label}
            </button>
          ))}
        </div>
        {rtpBusy && <p className="fine">Считаю…</p>}
        {rtp && (
          <>
            <div className="admin-user">
              <div className="admin-user-head">
                <b>Итого</b>
                <span className="admin-tag">
                  {rtp.totals.rtp != null ? `${(rtp.totals.rtp * 100).toFixed(1)}%` : "—"}
                </span>
              </div>
              <div className="admin-row">
                <span className="admin-label">Оборот</span>
                <span>{fmt(rtp.totals.bets_stars / tonRate)} TON</span>
              </div>
              <div className="admin-row">
                <span className="admin-label">Выплаты</span>
                <span>{fmt(rtp.totals.payouts_stars / tonRate)} TON</span>
              </div>
              <div className="admin-row">
                <span className="admin-label">Профит</span>
                <span>{fmt(rtp.totals.house_stars / tonRate)} TON</span>
              </div>
              <div className="admin-row">
                <span className="admin-label">Return factor</span>
                <span>×{fmt(rtp.return_factor)}</span>
              </div>
            </div>
            <div className="admin-users">
              {rtp.games.map((game) => (
                <div key={game.id} className="admin-user">
                  <div className="admin-user-head">
                    <b>{game.title}</b>
                    <span className="admin-tag">
                      {game.rtp != null ? `${(game.rtp * 100).toFixed(1)}%` : "—"}
                    </span>
                  </div>
                  <div className="admin-row">
                    <span className="admin-label">Оборот</span>
                    <span>{fmt(game.bets_stars / tonRate)} TON</span>
                  </div>
                  <div className="admin-row">
                    <span className="admin-label">Выплаты</span>
                    <span>{fmt(game.payouts_stars / tonRate)} TON</span>
                  </div>
                  <div className="admin-row">
                    <span className="admin-label">План</span>
                    <span>
                      {game.plan_rtp != null
                        ? `${(game.plan_rtp * 100).toFixed(1)}%`
                        : game.plan_win_rate != null
                          ? `винрейт ${(game.plan_win_rate * 100).toFixed(1)}%`
                          : "—"}
                    </span>
                  </div>
                  {game.id === "upgrade" && game.win_rate != null && (
                    <div className="admin-row">
                      <span className="admin-label">Винрейт</span>
                      <span>{(game.win_rate * 100).toFixed(1)}%</span>
                    </div>
                  )}
                  <div className="admin-row">
                    <span className="admin-label">Раундов</span>
                    <span>{game.rounds}</span>
                  </div>
                </div>
              ))}
            </div>
          </>
        )}
      </section>

      <section className="admin-block">
        <h3 className="admin-title">Сброс данных перед запуском</h3>
        <p className="fine">
          Полностью удаляет игроков: балансы, инвентарь, историю игр, платежи,
          статистику профиля (лучший дроп, любимый кейс), активации промокодов
          и заявки на вывод. Каталог подарков, настройки игр, промокоды и банк
          подарков не трогаются. Доступно только владельцам (ADMIN_IDS); после
          сброса игроки заново регистрируются при первом входе.
        </p>
        <button
          className="btn wide danger"
          onClick={() => void resetUsersNow()}
          disabled={resetBusy || busy}
        >
          {resetBusy ? "Стираем…" : "Стереть данные игроков"}
        </button>
      </section>
    </Sheet>
  );
}
