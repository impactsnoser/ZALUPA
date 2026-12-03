import { useCallback, useEffect, useState } from "react";
import { api, type InventoryItem, type SellResult, type WithdrawalInfo } from "../api";
import { giftArtworkPath } from "../data/giftArtwork";
import { fmt } from "../lib/format";
import { Glyph, Ton } from "../ui/Icons";
import Sheet from "../ui/Sheet";

function InventoryArtwork({ item }: { item: InventoryItem }) {
  const [failed, setFailed] = useState(false);
  if (!item.image_url || failed) {
    const fallbackImage = giftArtworkPath(item.name);
    if (fallbackImage) return <img src={fallbackImage} alt={item.name} className="inventory-card-img" loading="lazy" />;
    return <span className="inventory-card-emoji">{item.emoji ?? "🎁"}</span>;
  }
  return <img src={item.image_url} alt={item.name} className="inventory-card-img" loading="lazy" onError={() => setFailed(true)} />;
}

export default function ProfilePage({
  name,
  handle,
  initial,
  balance,
  stars,
  telegramId,
  games,
  isAdmin,
  onDeposit,
  onAdmin,
  onSold,
  onMenu,
}: {
  name: string;
  handle: string;
  initial: string;
  balance: number;
  stars: number;
  telegramId: number;
  games: number;
  isAdmin: boolean;
  onDeposit: () => void;
  onAdmin: () => void;
  onSold: (result: SellResult) => void;
  onMenu: (label: string) => void;
}) {
  const [inventory, setInventory] = useState<InventoryItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [sellBusy, setSellBusy] = useState<Set<number>>(new Set());
  const [sellAllBusy, setSellAllBusy] = useState(false);
  const [withdrawBusy, setWithdrawBusy] = useState<Set<number>>(new Set());
  const [withdrawals, setWithdrawals] = useState<Record<number, WithdrawalInfo>>({});
  const [bankReady, setBankReady] = useState<boolean | null>(null);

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

  if (loading) {
    return (
      <section className="page">
        <div className="profile-head">
          <span className="avatar big">{initial}</span>
          <div>
            <h1 className="page-title tight">{name}</h1>
            <small className="muted">{handle}</small>
          </div>
        </div>
        <p className="empty">Загружаем инвентарь…</p>
      </section>
    );
  }

  return (
    <section className="page">
      <div className="profile-head">
        <span className="avatar big">{initial}</span>
        <div>
          <h1 className="page-title tight">{name}</h1>
          <small className="muted">{handle}</small>
        </div>
      </div>
      <div className="balance-card">
        <small>Баланс</small>
        <b>
          <Ton size={26} />
          {fmt(balance)}
        </b>
        <small className="balance-sub">
          {stars} ⭐ — общий баланс Stars и TON
        </small>
        <button className="btn primary" onClick={onDeposit}>
          Пополнить
        </button>
      </div>
      <div className="stats two">
        <div>
          <small>Открыто кейсов и игр</small>
          <b>{games}</b>
        </div>
        <div>
          <small>Подарков в инвентаре</small>
          <b>{inventory.length}</b>
        </div>
      </div>
      <div className="inventory-section">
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
        <div className="inventory-section-head">
          <h3 className="menu-section-title">Инвентарь</h3>
          {inventory.length > 0 && (
            <button className="inventory-sell-all" onClick={handleSellAll} disabled={sellAllBusy || sellBusy.size > 0 || withdrawBusy.size > 0}>
              {sellAllBusy ? "Продаём…" : "Продать всё"}
            </button>
          )}
        </div>
        {inventory.length === 0 ? (
          <p className="empty">Инвентарь пуст. Открой кейсы, чтобы получить предметы.</p>
        ) : (
          <div className="inventory-grid">
            {inventory.map((item) => {
              const withdrawal = withdrawals[item.inventory_id];
              const queued =
                withdrawal?.status === "queued" || withdrawal?.status === "processing";
              return (
              <article key={item.inventory_id} className={`inventory-card ${item.kind === "prize" ? "case-prize" : "catalog-gift"}`}>
                <div className="inventory-card-art">
                  <InventoryArtwork item={item} />
                  {item.is_nft && <span className="inventory-nft">NFT</span>}
                </div>
                <div className="inventory-card-info">
                  <div className="inventory-name" title={item.name}>{item.name}</div>
                  <div className="inventory-value">{item.price_stars} ⭐</div>
                  {queued && <span className="inventory-queue">В очереди на вывод</span>}
                  {withdrawal?.status === "failed" && (
                    <span className="inventory-queue bad">Ошибка вывода: {withdrawal.detail ?? "попробуйте снова"}</span>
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
                </div>
              </article>
              );
            })}
          </div>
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
              disabled={isAdmin && !isAdmin}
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
