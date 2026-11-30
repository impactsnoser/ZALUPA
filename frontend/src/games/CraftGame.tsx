import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api, type CraftResult, type CraftSettings, type InventoryItem } from "../api";
import { giftArtworkPath } from "../data/giftArtwork";
import { fmt } from "../lib/format";
import { tg } from "../telegram";

const FALLBACK_CRAFT: CraftSettings = {
  min_items: 3,
  max_items: 10,
  min_multiplier: 0.2,
  max_multiplier: 2,
  tiers: [],
};

function itemsWord(count: number): string {
  const mod10 = count % 10;
  const mod100 = count % 100;
  if (mod10 === 1 && mod100 !== 11) return "предмет";
  if (mod10 >= 2 && mod10 <= 4 && (mod100 < 12 || mod100 > 14)) return "предмета";
  return "предметов";
}

function Artwork({ item, className }: { item: InventoryItem; className: string }) {
  const [fallback, setFallback] = useState(!item.image_url);
  const [missing, setMissing] = useState(false);
  const src = fallback ? giftArtworkPath(item.name) : item.image_url;
  if (src && !missing) {
    return (
      <img
        className={className}
        src={src}
        alt=""
        loading="lazy"
        onError={() => (fallback ? setMissing(true) : setFallback(true))}
      />
    );
  }
  return <span className={className}>{item.emoji ?? "🎁"}</span>;
}

export default function CraftGame({
  telegramId,
  starsPerTon,
  onChanged,
}: {
  telegramId: number;
  starsPerTon: number;
  onChanged: () => void;
}) {
  const [items, setItems] = useState<InventoryItem[]>([]);
  const [settings, setSettings] = useState<CraftSettings>(FALLBACK_CRAFT);
  const [selected, setSelected] = useState<number[]>([]);
  const [query, setQuery] = useState("");
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState("");
  const [phase, setPhase] = useState<"idle" | "crafting" | "done">("idle");
  const [result, setResult] = useState<CraftResult | null>(null);
  const [error, setError] = useState("");
  const loadedRef = useRef(false);

  const load = useCallback(async () => {
    setLoadError("");
    // Полная «загрузка» показывается только на первом входе: после крафта
    // инвентарь обновляем молча, иначе результат пропал бы с экрана.
    if (!loadedRef.current) setLoading(true);
    try {
      const data = await api.getInventory(telegramId);
      setItems(data.items ?? []);
      loadedRef.current = true;
    } catch (err) {
      setLoadError(err instanceof Error ? err.message : "Не удалось загрузить инвентарь");
    } finally {
      setLoading(false);
    }
  }, [telegramId]);

  useEffect(() => {
    void load();
  }, [load]);

  useEffect(() => {
    void api
      .getGameSettings()
      .then((s) => setSettings(s.craft ?? FALLBACK_CRAFT))
      .catch(() => setSettings(FALLBACK_CRAFT));
  }, []);

  const selectedItems = useMemo(
    () => items.filter((item) => selected.includes(item.inventory_id)),
    [items, selected],
  );

  const totalStars = selectedItems.reduce((sum, item) => sum + item.price_stars, 0);
  const totalTon = starsPerTon > 0 ? totalStars / starsPerTon : totalStars / 100;
  const minTon = totalTon * settings.min_multiplier;
  const maxTon = totalTon * settings.max_multiplier;

  const maxItems = settings.max_items;
  const minItems = settings.min_items;
  const canCraft =
    phase !== "crafting" && selected.length >= minItems && selected.length <= maxItems;

  const visible = useMemo(() => {
    const needle = query.trim().toLocaleLowerCase("ru-RU");
    if (!needle) return items;
    return items.filter((item) => item.name.toLocaleLowerCase("ru-RU").includes(needle));
  }, [items, query]);

  function toggle(id: number) {
    setResult(null);
    setError("");
    setSelected((current) => {
      if (current.includes(id)) return current.filter((v) => v !== id);
      if (current.length >= maxItems) return current;
      return [...current, id];
    });
  }

  async function craft() {
    if (!canCraft) return;
    setPhase("crafting");
    setError("");
    tg?.HapticFeedback?.impactOccurred("medium");
    try {
      const res = await api.craft(telegramId, selected);
      // Небольшая пауза, чтобы «варение» было видным.
      await new Promise((resolve) => window.setTimeout(resolve, 900));
      setResult(res);
      setPhase("done");
      setSelected([]);
      setItems((current) => current.filter((item) => !selected.includes(item.inventory_id)));
      const better = res.better;
      tg?.HapticFeedback?.notificationOccurred(better ? "success" : "error");
      await load();
      onChanged();
    } catch (err) {
      setPhase("idle");
      setError(err instanceof Error ? err.message : "Не удалось скрафтить");
    }
  }

  if (loading) {
    return <p className="empty">Загружаем инвентарь…</p>;
  }

  if (loadError) {
    return (
      <div className="stack center">
        <p className="lead">{loadError}</p>
        <button className="btn primary" onClick={() => load()}>
          Повторить
        </button>
      </div>
    );
  }

  const hint =
    selected.length === 0
      ? `Выбери от ${minItems} до ${maxItems} ${itemsWord(minItems)}`
      : selected.length < minItems
        ? `Добавь ещё ${minItems - selected.length} ${itemsWord(minItems - selected.length)}`
        : "Готово — жми «Скрафтить»";

  return (
    <div className="craft">
      <div className={`craft-hero${phase === "crafting" ? " crafting" : ""}`}>
        <span className="craft-cauldron" aria-hidden="true">
          {phase === "crafting" ? "⚗️" : "⚗️"}
        </span>
        <div className="craft-hero-text">
          <small>Сумма выбранного</small>
          <b>{fmt(totalTon)} TON</b>
        </div>
        <span className="craft-slots">
          {selected.length}/{maxItems}
        </span>
      </div>

      <div className="craft-range">
        <div className="craft-range-row">
          <span>Может выпасть</span>
          <b>
            {selected.length > 0 ? `от ${fmt(minTon)} до ${fmt(maxTon)} TON` : "—"}
          </b>
        </div>
        <div className="craft-range-bar" aria-hidden="true">
          <i className="craft-range-low" style={{ width: "10%" }} />
          <i className="craft-range-mid" style={{ width: "80%" }} />
          <i className="craft-range-high" style={{ width: "10%" }} />
        </div>
        <small className="muted">{hint}</small>
      </div>

      {error && <p className="notice bad">{error}</p>}

      {result && phase === "done" && (
        <div
          className={`craft-result${
            result.better ? " better" : result.same ? " even" : " worse"
          }`}
        >
          <small className="craft-result-tag">
            {result.better ? "ЛУЧШЕ" : result.same ? "РАВНО" : "ХУЖЕ"}
          </small>
          <span className="craft-result-art">{result.result.emoji ?? "🎁"}</span>
          <b>{result.result.name}</b>
          <em>
            {fmt(result.result.price_ton)} TON · ×{String(result.multiplier).replace(".", ",")}
          </em>
          <small className="muted">
            Было {fmt(result.total_ton)} TON — стало {fmt(result.result.price_ton)} TON
          </small>
          <button className="btn primary wide craft-again" onClick={() => setResult(null)}>
            Скрафтить ещё
          </button>
        </div>
      )}

      {items.length === 0 ? (
        <div className="notice">
          <p>Инвентарь пуст — крафтить нечего. Открой кейс, чтобы получить предметы.</p>
        </div>
      ) : (
        <>
          <div className="pick-tools">
            <input
              className="pick-search"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder="Поиск предмета…"
              inputMode="search"
            />
            {query && (
              <button className="pick-clear" type="button" onClick={() => setQuery("")} aria-label="Очистить">
                ×
              </button>
            )}
          </div>
          {visible.length === 0 ? (
            <p className="empty">Ничего не найдено</p>
          ) : (
            <div className="craft-grid">
              {visible.map((item) => {
                const isSelected = selected.includes(item.inventory_id);
                const disabled = !isSelected && selected.length >= maxItems;
                return (
                  <button
                    key={item.inventory_id}
                    className={`craft-item${isSelected ? " selected" : ""}`}
                    onClick={() => toggle(item.inventory_id)}
                    disabled={disabled || phase === "crafting"}
                  >
                    <Artwork item={item} className="craft-item-art" />
                    <b className="craft-item-name">{item.name}</b>
                    <em className="craft-item-val">
                      {fmt(starsPerTon > 0 ? item.price_stars / starsPerTon : item.price_stars / 100)} TON
                    </em>
                    {isSelected && <span className="craft-check">✓</span>}
                  </button>
                );
              })}
            </div>
          )}
        </>
      )}

      {selected.length > 0 && (
        <button className="link-btn craft-clear" onClick={() => { setSelected([]); setResult(null); }}>
          Снять выделение
        </button>
      )}

      <div className="craft-cta-wrap">
        <button className="btn gold wide craft-cta" onClick={craft} disabled={!canCraft}>
          {phase === "crafting"
            ? "Крафтим…"
            : canCraft
              ? `Скрафтить · ${selected.length} ${itemsWord(selected.length)}`
              : hint}
        </button>
      </div>
    </div>
  );
}