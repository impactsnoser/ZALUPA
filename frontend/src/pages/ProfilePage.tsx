import { useCallback, useEffect, useMemo, useState } from "react";
import { api, type BestDrop, type FavoriteCase, type InventoryItem, type SellResult, type WinterStatus, type WithdrawalInfo } from "../api";
import { giftArtworkPath } from "../data/giftArtwork";
import { fmt } from "../lib/format";
import { Glyph, Ton } from "../ui/Icons";
import GiftBox, { PALETTES } from "../ui/GiftBox";

type InventoryFilter = "all" | "nft" | "gift";
type DropArt = { name: string; image_url: string | null; emoji: string | null };

function GiftGlyph({ size = 18 }: { size?: number }) {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="2"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      <rect x="3" y="8" width="18" height="4" rx="1" />
      <path d="M5 12v8a1 1 0 0 0 1 1h12a1 1 0 0 0 1-1v-8M12 8v13" />
      <path d="M12 8S10.5 3.5 8.2 3.5A2.2 2.2 0 0 0 8.2 8H12zM12 8s1.5-4.5 3.8-4.5A2.2 2.2 0 0 1 15.8 8H12z" />
    </svg>
  );
}

function FilterGlyph({ size = 18 }: { size?: number }) {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="2"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      <path d="M3 5h18l-7 8v6l-4 2v-8z" />
    </svg>
  );
}

function BoxGlyph({ size = 18 }: { size?: number }) {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="2"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      <path d="M12 2 3 7v10l9 5 9-5V7z" />
      <path d="M3 7l9 5 9-5M12 12v10" />
    </svg>
  );
}

function InventoryArtwork({ item }: { item: InventoryItem }) {
  const [failed, setFailed] = useState(false);
  if (!item.image_url || failed) {
    const fallbackImage = giftArtworkPath(item.name);
    if (fallbackImage) return <img src={fallbackImage} alt={item.name} className="inventory-card-img" loading="lazy" />;
    return <span className="inventory-card-emoji">{item.emoji ?? "🎁"}</span>;
  }
  return <img src={item.image_url} alt={item.name} className="inventory-card-img" loading="lazy" onError={() => setFailed(true)} />;
}

function BadgeArtwork({ item }: { item: DropArt | null }) {
  const [failed, setFailed] = useState(false);
  if (!item) return <img className="profile-badge-img" src="/prizes/classic-rose.png" alt="" />;
  if (!item.image_url || failed) {
    const fallbackImage = giftArtworkPath(item.name);
    if (fallbackImage) return <img className="profile-badge-img" src={fallbackImage} alt={item.name} />;
    return <span className="profile-badge-emoji">{item.emoji ?? "🎁"}</span>;
  }
  return (
    <img
      className="profile-badge-img"
      src={item.image_url}
      alt={item.name}
      loading="lazy"
      onError={() => setFailed(true)}
    />
  );
}

function ProfileAvatar({ photoUrl, initial, name }: { photoUrl: string | null; initial: string; name: string }) {
  const [failed, setFailed] = useState(false);
  if (photoUrl && !failed) {
    return <img src={photoUrl} alt={name} onError={() => setFailed(true)} />;
  }
  return <span>{initial}</span>;
}

export default function ProfilePage({
  name,
  initial,
  photoUrl,
  balance,
  telegramId,
  starsPerTon,
  bestDrop,
  favoriteCase,
  isAdmin,
  onBack,
  onDeposit,
  onAdmin,
  onSold,
  onReward,
  onMenu,
  refLoadInventory,
}: {
  name: string;
  initial: string;
  photoUrl: string | null;
  balance: number;
  telegramId: number;
  starsPerTon: number;
  bestDrop: BestDrop | null;
  favoriteCase: FavoriteCase | null;
  isAdmin: boolean;
  onBack: () => void;
  onDeposit: () => void;
  onAdmin: () => void;
  onSold: (result: SellResult) => void;
  onReward?: (balanceTon: number, message: string) => void;
  onMenu: (label: string) => void;
  refLoadInventory?: React.MutableRefObject<() => void>;
}) {
  const [inventory, setInventory] = useState<InventoryItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [sellBusy, setSellBusy] = useState<Set<number>>(new Set());
  const [sellAllBusy, setSellAllBusy] = useState(false);
  const [withdrawBusy, setWithdrawBusy] = useState<Set<number>>(new Set());
  const [cancelBusy, setCancelBusy] = useState<Set<number>>(new Set());
  const [withdrawals, setWithdrawals] = useState<Record<number, WithdrawalInfo>>({});
  const [winter, setWinter] = useState<WinterStatus | null>(null);
  const [winterBusy, setWinterBusy] = useState(false);
  const [winterAmount, setWinterAmount] = useState("");
  const [bankReady, setBankReady] = useState<boolean | null>(null);
  const [inventoryOpen, setInventoryOpen] = useState(true);
  const [filterOpen, setFilterOpen] = useState(false);
  const [filter, setFilter] = useState<InventoryFilter>("all");
  const [invSearch, setInvSearch] = useState("");
  const [invSort, setInvSort] = useState<"default" | "expensive" | "cheap">("default");

  const loadInventory = useCallback(async () => {
    try {
      const data = await api.getInventory(telegramId);
      setInventory(data.items ?? []);
    } catch {
      setInventory([]);
    } finally {
      setLoading(false);
    }
  }, [telegramId]);

  // Регистрируем loadInventory в рефе, чтобы CaseModal мог его вызвать
  useEffect(() => {
    if (refLoadInventory) {
      refLoadInventory.current = loadInventory;
    }
    return () => {
      if (refLoadInventory) {
        refLoadInventory.current = () => {};
      }
    };
  }, [loadInventory, refLoadInventory]);

  const loadWithdrawals = useCallback(async () => {
    try {
      const data = await api.getWithdrawals(telegramId);
      setBankReady(data.bank_ready);
      const map: Record<number, WithdrawalInfo> = {};
      for (const row of data.withdrawals) map[row.inventory_id] = row;
      setWithdrawals(map);
      // Доставленный подарок исчезает из инвентаря — уберём и локально.
      setInventory((cur) => cur.filter((item) => map[item.inventory_id]?.status !== "delivered"));
    } catch {
      /* банк может быть не настроен — это не ошибка экрана */
    }
  }, [telegramId]);

  const loadWinter = useCallback(async () => {
    try {
      setWinter(await api.winterStatus(telegramId));
    } catch {
      setWinter(null);
    }
  }, [telegramId]);

  useEffect(() => {
    void loadWinter();
  }, [loadWinter]);

  const handleWinterExchange = async () => {
    if (winterBusy || !winter) return;
    const amount = Math.round(Number(winterAmount));
    if (!Number.isFinite(amount) || amount < winter.min_exchange) {
      alert(`Минимум для обмена — ${winter.min_exchange} снежинок`);
      return;
    }
    if (amount > winter.snowflakes) {
      alert("Снежинок не хватает");
      return;
    }
    setWinterBusy(true);
    try {
      const result = await api.winterExchange(telegramId, amount);
      setWinter(result);
      setWinterAmount("");
      const message = `+${fmt(result.reward_ton)} TON · обмен ${result.exchanged} снежинок ❄`;
      if (onReward) onReward(result.balance_ton, message);
      else alert(message);
    } catch (err) {
      alert(err instanceof Error ? err.message : "Не удалось обменять снежинки");
      void loadWinter();
    } finally {
      setWinterBusy(false);
    }
  };

  useEffect(() => {
    void loadInventory();
  }, [loadInventory]);

  useEffect(() => {
    void loadWithdrawals();
  }, [loadWithdrawals]);

  // Пока в очереди есть заявки — обновляем статусы, чтобы игрок видел,
  // когда подарок уйдёт из банка автоматически.
  const pendingCount = Object.values(withdrawals).filter(
    (row) => row.status === "queued" || row.status === "processing",
  ).length;
  useEffect(() => {
    if (pendingCount === 0) return;
    const timer = window.setInterval(() => void loadWithdrawals(), 5000);
    return () => window.clearInterval(timer);
  }, [pendingCount, loadWithdrawals]);

  const inventoryBest = useMemo(() => {
    if (inventory.length === 0) return null;
    return inventory.reduce((best, item) => (item.price_stars > best.price_stars ? item : best), inventory[0]);
  }, [inventory]);

  // Лучший дроп берём из истории побед, а если её ещё нет — из инвентаря.
  const drop = bestDrop ?? inventoryBest;
  const tonRate = starsPerTon > 0 ? starsPerTon : 100;
  const dropTon = bestDrop ? bestDrop.value_ton : inventoryBest ? inventoryBest.price_stars / tonRate : null;
  const favPalette = favoriteCase ? PALETTES[favoriteCase.box] ?? PALETTES.ice : PALETTES.ice;

  const visibleInventory = useMemo(() => {
    let items = inventory;
    if (filter === "nft") items = items.filter((item) => item.is_nft);
    if (filter === "gift") items = items.filter((item) => !item.is_nft);
    const needle = invSearch.trim().toLocaleLowerCase();
    if (needle) items = items.filter((item) => item.name.toLocaleLowerCase().includes(needle));
    if (invSort === "expensive") items = [...items].sort((a, b) => b.price_stars - a.price_stars);
    if (invSort === "cheap") items = [...items].sort((a, b) => a.price_stars - b.price_stars);
    return items;
  }, [filter, inventory, invSearch, invSort]);

  const handleSell = async (item: InventoryItem) => {
    setSellBusy((cur) => new Set([...cur, item.inventory_id]));
    try {
      const result = await api.sellInventoryItem(telegramId, item.inventory_id);
      setInventory((cur) => cur.filter((i) => i.inventory_id !== item.inventory_id));
      // Сразу обновляем баланс в App — без ожидания перезагрузки кошелька.
      onSold(result);
    } catch (err) {
      alert(err instanceof Error ? err.message : "Не удалось продать предмет");
    } finally {
      setSellBusy((cur) => {
        const next = new Set(cur);
        next.delete(item.inventory_id);
        return next;
      });
    }
  };

  const handleSellAll = async () => {
    if (sellAllBusy || inventory.length === 0) return;
    if (!window.confirm(`Продать все ${inventory.length} предметов из инвентаря?`)) return;
    setSellAllBusy(true);
    try {
      const result = await api.sellAllInventory(telegramId);
      setInventory([]);
      onSold(result);
    } catch (err) {
      alert(err instanceof Error ? err.message : "Не удалось продать инвентарь");
    } finally {
      setSellAllBusy(false);
    }
  };

  const handleWithdraw = async (item: InventoryItem) => {
    setWithdrawBusy((cur) => new Set([...cur, item.inventory_id]));
    try {
      const result = await api.withdrawInventoryItem(telegramId, item.inventory_id);
      if (result.item_removed) {
        setInventory((cur) => cur.filter((i) => i.inventory_id !== item.inventory_id));
        setWithdrawals((cur) => {
          const next = { ...cur };
          delete next[item.inventory_id];
          return next;
        });
      } else {
        setWithdrawals((cur) => ({
          ...cur,
          [item.inventory_id]: {
            inventory_id: item.inventory_id,
            gift_name: result.gift_name,
            status: result.status,
            detail: null,
            attempts: 0,
            updated_at: null,
          },
        }));
      }
      alert(result.message);
      void loadWithdrawals();
      void loadInventory();
    } catch (err) {
      const message = err instanceof Error ? err.message : "Не удалось вывести предмет";
      alert(message);
      // Детализируем стандартные ситуации, чтобы не было непонятно.
      if (/TELEGRAM_VAULT_OWNER_ID|не подключ/.test(message)) setBankReady(false);
    } finally {
      setWithdrawBusy((cur) => {
        const next = new Set(cur);
        next.delete(item.inventory_id);
        return next;
      });
    }
  };

  const handleCancelWithdraw = async (item: InventoryItem, withdrawal: WithdrawalInfo) => {
    if (withdrawal.id == null) return;
    setCancelBusy((cur) => new Set([...cur, item.inventory_id]));
    try {
      const result = await api.cancelWithdrawal(telegramId, withdrawal.id);
      // Оптимистично разлочиваем предмет, затем сверяемся с сервером.
      setWithdrawals((cur) => ({
        ...cur,
        [item.inventory_id]: { ...withdrawal, status: result.status as WithdrawalInfo["status"] },
      }));
      alert(result.message);
      void loadWithdrawals();
    } catch (err) {
      alert(err instanceof Error ? err.message : "Не удалось отменить вывод");
      void loadWithdrawals();
    } finally {
      setCancelBusy((cur) => {
        const next = new Set(cur);
        next.delete(item.inventory_id);
        return next;
      });
    }
  };

  if (loading) {
    return (
      <section className="page profile-page">
        <div className="profile-topline">
          <button className="profile-back" onClick={onBack} aria-label="Назад">
            <Glyph name="back" size={17} />
          </button>
          <h2>Мой профиль</h2>
          <span />
        </div>
        <div className="profile-hero">
          <div className="profile-hero-grid">
            <div className="profile-badge">
              <span className="profile-badge-label">Лучший дроп</span>
              <span className="profile-badge-art">
                <BadgeArtwork item={null} />
              </span>
              <b>—</b>
            </div>
            <div className="profile-avatar">
              <ProfileAvatar photoUrl={photoUrl} initial={initial} name={name} />
            </div>
            <div className="profile-badge">
              <span className="profile-badge-label">Любимый кейс</span>
              <span className="profile-badge-art">
                <img className="profile-badge-img" src="/prizes/classic-gift.png" alt="" />
              </span>
              <b className="profile-badge-case">—</b>
            </div>
          </div>
          <h1 className="profile-name">{name}</h1>
          <small className="profile-id">User ID: {telegramId}</small>
        </div>
        <p className="empty">Загружаем инвентарь…</p>
      </section>
    );
  }

  return (
    <section className="page profile-page">
      <div className="profile-topline">
        <button className="profile-back" onClick={onBack} aria-label="Назад">
          <Glyph name="back" size={17} />
        </button>
        <h2>Мой профиль</h2>
        <span />
      </div>

      <div className="profile-hero">
        {photoUrl && (
          <div
            className="profile-hero-cover"
            style={{ backgroundImage: `url(${photoUrl})` }}
            aria-hidden="true"
          />
        )}
        <div className="profile-hero-grid">
          <div className="profile-badge">
            <span className="profile-badge-label">Лучший дроп</span>
            <span className="profile-badge-art">
              <BadgeArtwork item={drop} />
            </span>
            <b>
              {dropTon !== null ? (
                <>
                  {fmt(dropTon)} TON
                </>
              ) : (
                "—"
              )}
            </b>
          </div>

          <div className="profile-avatar">
            <ProfileAvatar photoUrl={photoUrl} initial={initial} name={name} />
          </div>

          <div className="profile-badge">
            <span className="profile-badge-label">Любимый кейс</span>
            <span className="profile-badge-art">
              {favoriteCase ? (
                <GiftBox palette={favPalette} className="profile-badge-box" />
              ) : (
                <img className="profile-badge-img" src="/prizes/classic-gift.png" alt="" />
              )}
            </span>
            <b className="profile-badge-case" title={favoriteCase?.title}>
              {favoriteCase ? favoriteCase.title : "—"}
            </b>
          </div>
        </div>

        <h1 className="profile-name">{name}</h1>
        <small className="profile-id">User ID: {telegramId}</small>
        <button className="profile-promo" onClick={() => onMenu("Промокод")}>
          <GiftGlyph size={19} />
          Промокод
        </button>
      </div>

      <div className="profile-wallet">
        <div>
          <small>Баланс</small>
          <b>
            <Ton size={18} />
            {fmt(balance)}
          </b>
        </div>
        <button className="profile-deposit" onClick={onDeposit}>
          Пополнить
        </button>
      </div>

      {winter && (
        <div className="winter-card">
          <div className="winter-card-text">
            <small>Зимний ивент ❄</small>
            <b>Снежинок: {winter.snowflakes}</b>
            <span>
              Капают за ставки в играх · обмен: {winter.min_exchange} снежинок ={" "}
              {fmt((winter.min_exchange * winter.rate_stars_per_flake) / tonRate)} TON
            </span>
          </div>
          <div className="winter-exchange-row">
            <input
              className="winter-amount"
              type="number"
              inputMode="numeric"
              min={winter.min_exchange}
              step="10"
              placeholder={`от ${winter.min_exchange}`}
              value={winterAmount}
              disabled={winterBusy}
              onChange={(e) => setWinterAmount(e.target.value)}
              aria-label="Сколько снежинок обменять"
            />
            <button
              className="btn primary winter-exchange-btn"
              onClick={() => void handleWinterExchange()}
              disabled={winterBusy || winter.snowflakes < winter.min_exchange}
            >
              {winterBusy ? "…" : "Обменять"}
            </button>
          </div>
        </div>
      )}

      <div className="profile-inventory">
        <div className="inventory-toolbar">
          <button
            className={`inventory-switch${inventoryOpen ? " open" : ""}`}
            onClick={() => setInventoryOpen((v) => !v)}
            aria-expanded={inventoryOpen}
          >
            <span className="inventory-switch-icon">
              <BoxGlyph size={18} />
            </span>
            <span className="inventory-switch-label">Инвентарь</span>
            <span className="inventory-switch-count">{inventory.length}</span>
            <Glyph name="chevron" size={16} />
          </button>
          <button
            className={`inventory-filter${filterOpen || filter !== "all" ? " active" : ""}`}
            onClick={() => setFilterOpen((v) => !v)}
            aria-label="Фильтр инвентаря"
            aria-pressed={filterOpen}
          >
            <FilterGlyph size={19} />
          </button>
        </div>

        {filterOpen && (
          <div className="inventory-filters">
            <button className={`chip${filter === "all" ? " on" : ""}`} onClick={() => setFilter("all")}>
              Все
            </button>
            <button className={`chip${filter === "nft" ? " on" : ""}`} onClick={() => setFilter("nft")}>
              NFT
            </button>
            <button className={`chip${filter === "gift" ? " on" : ""}`} onClick={() => setFilter("gift")}>
              Обычные
            </button>
            <button className={`chip${invSort === "expensive" ? " on" : ""}`} onClick={() => setInvSort("expensive")}>
              Сначала дорогие
            </button>
            <button className={`chip${invSort === "cheap" ? " on" : ""}`} onClick={() => setInvSort("cheap")}>
              Сначала дешёвые
            </button>
            {invSort !== "default" && (
              <button className="chip" onClick={() => setInvSort("default")}>
                Сброс сортировки
              </button>
            )}
          </div>
        )}

        {inventoryOpen && (
          <div className="inv-search-row">
            <input
              className="inv-search"
              value={invSearch}
              onChange={(e) => setInvSearch(e.target.value)}
              placeholder="Поиск по названию…"
              inputMode="search"
              aria-label="Поиск по инвентарю"
            />
            {invSearch && (
              <button className="pick-clear" type="button" onClick={() => setInvSearch("")} aria-label="Очистить поиск">
                ×
              </button>
            )}
          </div>
        )}

        <button
          className="inventory-sell-all"
          onClick={handleSellAll}
          disabled={inventory.length === 0 || sellAllBusy || sellBusy.size > 0 || withdrawBusy.size > 0}
        >
          {sellAllBusy ? "Продаём…" : "Продать все"}
        </button>

        {inventoryOpen && (
          <>
            {bankReady === false && (
              <p className="notice">
                Банк подарков не подключён — вывод недоступен. Подключите аккаунт-банк в
                админ-панели.
              </p>
            )}
            {bankReady === true && pendingCount > 0 && (
              <p className="notice good">
                В очереди на вывод: {pendingCount} — подарки уходят автоматически.
              </p>
            )}

            {visibleInventory.length === 0 ? (
              <p className="empty">
                {inventory.length === 0
                  ? "Инвентарь пуст. Открой кейсы, чтобы получить предметы."
                  : invSearch.trim()
                    ? "По этому запросу ничего не найдено."
                    : "В этой категории пока ничего нет."}
              </p>
            ) : (
              <div className="inventory-grid">
                {visibleInventory.map((item) => {
                  const withdrawal = withdrawals[item.inventory_id];
                  const queued =
                    withdrawal?.status === "queued" || withdrawal?.status === "processing";
                  return (
                    <article
                      key={item.inventory_id}
                      className={`inventory-card ${item.kind === "prize" ? "case-prize" : "catalog-gift"}`}
                    >
                      <div className="inventory-card-art">
                        <InventoryArtwork item={item} />
                        {item.is_nft && <span className="inventory-nft">NFT</span>}
                      </div>
                      <div className="inventory-card-info">
                        <div className="inventory-name" title={item.name}>{item.name}</div>
                        <div className="inventory-value">{fmt(item.price_stars / tonRate)} TON</div>
                        {queued && <span className="inventory-queue">В очереди на вывод</span>}
                        {withdrawal?.status === "failed" && (
                          <span className="inventory-queue bad">Ошибка вывода: {withdrawal.detail ?? "попробуйте снова"}</span>
                        )}
                        {withdrawal?.status === "uncertain" && (
                          <span className="inventory-queue bad">Результат передачи неизвестен — сверяем с банком</span>
                        )}
                        {withdrawal?.status === "cancelled" && (
                          <span className="inventory-queue">Вывод отменён</span>
                        )}
                      </div>
                      <div className="inventory-card-actions">
                        <button
                          className="inventory-action sell"
                          onClick={() => handleSell(item)}
                          disabled={sellBusy.has(item.inventory_id) || queued}
                        >
                          {sellBusy.has(item.inventory_id) ? "…" : "Продать"}
                        </button>
                        {item.is_nft && (
                          <button
                            className="inventory-action withdraw"
                            onClick={() => handleWithdraw(item)}
                            disabled={withdrawBusy.has(item.inventory_id)}
                          >
                            {withdrawBusy.has(item.inventory_id)
                              ? "…"
                              : queued
                                ? "В очереди…"
                                : "Получить"}
                          </button>
                        )}
                        {withdrawal?.status === "queued" && withdrawal.id != null && (
                          <button
                            className="inventory-action sell"
                            onClick={() => handleCancelWithdraw(item, withdrawal)}
                            disabled={cancelBusy.has(item.inventory_id)}
                          >
                            {cancelBusy.has(item.inventory_id) ? "…" : "Отменить вывод"}
                          </button>
                        )}
                      </div>
                    </article>
                  );
                })}
              </div>
            )}
          </>
        )}
      </div>

      <div className="menu">
        <h3 className="menu-section-title">Разделы</h3>
        {["История операций", "Друзья", "Настройки", isAdmin ? "Админ-панель" : ""].filter((label) => label).map((label) => {
          const isAdminPanel = label === "Админ-панель";
          return (
            <button
              key={label}
              className="menu-row"
              onClick={() => isAdminPanel ? void onAdmin() : onMenu(label)}
            >
              <span className="menu-text">
                <b>{label}</b>
              </span>
              <Glyph name="chevron" size={16} />
            </button>
          );
        })}
      </div>
    </section>
  );
}
