import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { api } from "../api";
import type { SellResult } from "../api";
import { chanceOf, paybackChance, rtpOf, type CaseDef, type Prize } from "../data/cases";
import { fmt, fmtChance, rarityOf } from "../lib/format";
import { tg } from "../telegram";
import { Ton } from "../ui/Icons";
import QuickScroll from "../ui/QuickScroll";

export function PrizeArt({ prize, size = 64 }: { prize: Prize; size?: number }) {
  const [failed, setFailed] = useState(false);
  const r = rarityOf(prize.value);
  // Проигрышный исход «Ничего» — красный крест, не подарок.
  if (prize.kind === "nothing") {
    return (
      <span className="prize-art prize-art-nothing" data-r="common" style={{ width: size, height: size }} aria-label="Ничего">
        <span className="prize-cross" style={{ fontSize: size * 0.7 }}>✕</span>
      </span>
    );
  }
  return (
    <span className="prize-art" data-r={r} style={{ width: size, height: size }}>
      {failed ? (
        <span style={{ fontSize: size * 0.34 }}>🎁</span>
      ) : (
        <img src={`/prizes/${prize.image}`} alt="" draggable={false} onError={() => setFailed(true)} />
      )}
    </span>
  );
}

// Размер карточки и отступ должны совпадать с CSS; лента движется сверху вниз.
const ITEM_W = 168;
const ITEM_H = 112;
const GAP = 8;
const STEP = ITEM_H + GAP;
const REEL_LEN = 46;
const WIN_AT = 12;
const SPIN_START_AT = 38;
const ACTIVE_AT = 2;
const SPIN_MS = 3600;
const BULK_SPIN_MS = 3200;
const BULK_REEL_LEN = 23;
const BULK_WIN_AT = 19;
const BULK_ITEM_H = 64;
const BULK_GAP = 6;
const BULK_STEP = BULK_ITEM_H + BULK_GAP;

type Phase = "idle" | "spinning" | "done";

type OpenCaseResponse = {
  prize: Prize;
  bet_stars: number;
  prize_stars: number;
  sell_value_stars: number;
  inventory_added?: boolean;
  inventory_id: number | null;
  balance_stars: number;
  balance_ton: number;
};

function BulkReel({ prize, sorted, reelIndex }: { prize: Prize; sorted: Prize[]; reelIndex: number }) {
  const items = useMemo(() => Array.from({ length: BULK_REEL_LEN }, (_, index) =>
    index === BULK_WIN_AT ? prize : sorted[(index * 7 + reelIndex * 11) % sorted.length],
  ), [prize, reelIndex, sorted]);
  return (
    <div className="bulk-reel" data-r={rarityOf(prize.value)}>
      <div className="bulk-reel-window">
        <div className="bulk-reel-track" style={{ ["--bulk-reel-end" as string]: `${-(BULK_WIN_AT * BULK_STEP - 8)}px` }}>
          {items.map((item, index) => (
            <div className="bulk-reel-item" key={`${item.id}-${index}`} style={{ height: BULK_ITEM_H, marginBottom: BULK_GAP }}>
              <PrizeArt prize={item} size={42} />
              <b>{item.name}</b>
              <small>{item.kind === "nothing" ? "—" : `${fmt(item.value)} TON`}</small>
            </div>
          ))}
        </div>
        <span className="bulk-reel-marker" aria-hidden="true" />
      </div>
    </div>
  );
}

function BulkReelPlaceholders({ count }: { count: number }) {
  return <div className="bulk-reels is-loading" aria-label={`Подготавливаем ${count} рулетки`}>
    {Array.from({ length: count }, (_, index) => <div key={index} className="bulk-reel-placeholder"><span>🎁</span><small>Открываем</small></div>)}
  </div>;
}

function displayedPrizeChance(prize: Prize, prizes: Prize[], returnFactor: number): number {
  if (returnFactor >= 1) return chanceOf(prize);
  const maxValue = Math.max(...prizes.map((item) => item.value), 1);
  const weights = prizes.map((item) => item.weight * (returnFactor ** (item.value / maxValue)));
  const index = prizes.findIndex((item) => item.id === prize.id);
  const total = weights.reduce((sum, weight) => sum + weight, 0);
  return total > 0 && index >= 0 ? (weights[index] / total) * 100 : 0;
}

export default function CaseModal({
  caseDef: def,
  telegramId,
  balance,
  starsPerTon,
  globalReturnFactor,
  onClose,
  onDeposit,
  onCredited,
  onInventoryUpdate,
}: {
  caseDef: CaseDef;
  telegramId: number;
  balance: number;
  starsPerTon: number;
  globalReturnFactor: number;
  onClose: () => void;
  onDeposit: () => void;
  onCredited: () => void;
  onInventoryUpdate?: () => void;
}) {
  const tonRate = starsPerTon > 0 ? starsPerTon : 100;
  const sorted = useMemo(() => [...def.prizes].sort((a, b) => b.value - a.value), [def]);
  const viewport = useRef<HTMLDivElement>(null);
  const screen = useRef<HTMLElement>(null);

  // Лента строится окном вокруг выбранного приза: он всегда стоит в позиции
  // ACTIVE_AT, поэтому его легко подсветить и отцентрировать.
  const makeReel = (start: number) =>
    Array.from(
      { length: REEL_LEN },
      (_, i) => sorted[(start + i - ACTIVE_AT + sorted.length * 4) % sorted.length],
    );

  const idleReel = useMemo(() => makeReel(0), [sorted]);
  const [reel, setReel] = useState<Prize[]>(idleReel);
  const [x, setX] = useState(0);
  const [animating, setAnimating] = useState(false);
  const [phase, setPhase] = useState<Phase>("idle");
  const [prize, setPrize] = useState<Prize | null>(null);
  const [prizeStars, setPrizeStars] = useState(0);
  const [needDeposit, setNeedDeposit] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [selected, setSelected] = useState(0);
  const [activeSlot, setActiveSlot] = useState(ACTIVE_AT);
  // Мульти-открытие: до 5 кейсов за раз.
  const [qty, setQty] = useState(1);
  const [bulk, setBulk] = useState<Prize[]>([]);
  const [bulkSpinning, setBulkSpinning] = useState(false);
  const [openedInventoryId, setOpenedInventoryId] = useState<number | null>(null);
  const [sellValueStars, setSellValueStars] = useState(0);
  const [soldTon, setSoldTon] = useState<number | null>(null);
  // sellValueStars хранится для обратной совместимости с API, интерфейс показывает TON
  const [prizeAction, setPrizeAction] = useState<"pending" | "kept" | "sold">("pending");
  const [sellPrizeBusy, setSellPrizeBusy] = useState(false);
  // Обязательная подписка на каналы (бесплатный кейс).
  const [subsChannels, setSubsChannels] = useState<
    { username: string; url: string; subscribed: boolean }[]
  >([]);
  const [subsChecked, setSubsChecked] = useState(false);
  const [usedToday, setUsedToday] = useState(false);

  const isFree = Boolean(def.free || def.price <= 0);
  const subsReady = !isFree || subsChecked;

  const loadSubscriptions = useCallback(() => {
    if (!isFree) return;
    api.getCaseSubscriptions(telegramId)
      .then((res) => { setSubsChannels(res.channels); setSubsChecked(true); })
      .catch(() => setSubsChecked(true));
  }, [isFree, telegramId]);

  useEffect(() => { loadSubscriptions(); }, [loadSubscriptions]);

  useEffect(() => {
    if (!isFree) return;
    api.getFreeCaseStatus(telegramId)
      .then((res) => setUsedToday(Boolean(res.cases?.[def.id])))
      .catch(() => {});
  }, [isFree, telegramId, def.id]);

  const centerOffset = (i: number) => i * STEP + ITEM_H / 2 - (viewport.current?.clientHeight ?? 280) / 2;

  function selectPrize(next: number) {
    if (phase === "spinning") return;
    const index = (next + sorted.length) % sorted.length;
    setSelected(index);
    setActiveSlot(ACTIVE_AT);
    setAnimating(false);
    setReel(makeReel(index));
    setX(centerOffset(ACTIVE_AT));
  }

  // До первой отрисовки центрируем ленту, чтобы не было рывка с левого края.
  useLayoutEffect(() => {
    setX(centerOffset(ACTIVE_AT));
  }, []);

  // Живые цены из /api/cases приходят после открытия: обновляем ленту,
  // если она ещё не крутится.
  useEffect(() => {
    if (phase !== "spinning") {
      setReel(idleReel);
      setX(centerOffset(ACTIVE_AT));
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [idleReel]);

  // Esc закрывает экран, если рулетка не крутится.
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape" && phase !== "spinning") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose, phase]);

  async function open() {
    if (phase === "spinning" || busy) return;
    if (isFree && subsReady && subsChannels.some((c) => !c.subscribed)) {
      loadSubscriptions();
      return;
    }
    if (!isFree && balance < def.price) {
      setNeedDeposit(true);
      return;
    }
    setNeedDeposit(false);
    setError(null);
    setBusy(true);
    setBulk([]);
    setOpenedInventoryId(null);
    setSoldTon(null);
    setPrizeAction("pending");

    // Результат считает сервер: он же списывает ставку и кладёт предмет
    // в инвентарь. Клиент не может подделать приз через консоль.
    let result: OpenCaseResponse;
    try {
      result = await api.openCase(telegramId, def.id);
    } catch (err) {
      setBusy(false);
      setError(err instanceof Error ? err.message : "Не удалось открыть кейс");
      return;
    }

    const won = result.prize;
    setOpenedInventoryId(result.inventory_id);
    setSellValueStars(result.sell_value_stars);
    // Прогрессивно считаем TON из stars, чтобы sofort показывать сумму.
    // starsPerTon придет из App.tsx.
    const next = Array.from({ length: REEL_LEN }, (_, i) =>
      i === WIN_AT ? won : sorted[Math.floor(Math.random() * sorted.length)],
    );
    setPrize(null);
    setPhase("spinning");
    setActiveSlot(WIN_AT);
    tg?.HapticFeedback?.impactOccurred("medium");
    // сброс в начало без анимации, затем запуск
    setAnimating(false);
    setReel(next);
    setX(centerOffset(SPIN_START_AT));
    // Небольшой сдвиг, чтобы остановка выглядела естественно, но выигрышный
    // предмет всё равно оставался в центре витрины.
    const jitter = (Math.random() - 0.5) * ITEM_H * 0.3;
    requestAnimationFrame(() =>
      requestAnimationFrame(() => {
        setAnimating(true);
        setX(centerOffset(WIN_AT) + jitter);
      }),
    );
    window.setTimeout(() => {
      setPrize(won);
      setPrizeStars(won.value);
      setPhase("done");
      setBusy(false);
      const wonIndex = sorted.findIndex((item) => item.id === won.id);
      setSelected(wonIndex);
      setActiveSlot(ACTIVE_AT);
        setAnimating(false);
        setReel(makeReel(wonIndex));
        setX(centerOffset(ACTIVE_AT));
      // Обновляем баланс и историю в родителе.
      void onCredited();
      void onInventoryUpdate?.();
      if (isFree) setUsedToday(true);
      tg?.HapticFeedback?.notificationOccurred(
        won.kind === "nothing" ? "error" : won.value >= def.price ? "success" : "warning",
      );
    }, SPIN_MS + 150);
  }

  // Открытие сразу нескольких кейсов одним атомарным запросом (open-many).
  async function openMany() {
    if (phase === "spinning" || busy) return;
    if (isFree && subsReady && subsChannels.some((c) => !c.subscribed)) {
      loadSubscriptions();
      return;
    }
    if (isFree) {
      setError("Бесплатный кейс открывается только по одному");
      return;
    }
    if (!isFree && balance < def.price * qty) {
      setNeedDeposit(true);
      return;
    }
    setNeedDeposit(false);
    setError(null);
    setBusy(true);
    setPhase("spinning");
    setPrize(null);
    setBulk([]);
    setBulkSpinning(false);
    const got: Prize[] = [];
    const animateResults = (results: Prize[]) => {
      setBulk(results);
      setBulkSpinning(true);
      window.setTimeout(() => {
        setBulkSpinning(false);
        setPhase("done");
        setBusy(false);
        tg?.HapticFeedback?.notificationOccurred("success");
        void onCredited();
        void onInventoryUpdate?.();
        if (isFree) setUsedToday(true);
      }, BULK_SPIN_MS + 100);
    };
    try {
      // Один атомарный запрос на всю пачку: сервер списывает сумму целиком
      // и открывает все кейсы в одной транзакции.
      const res = await api.openCasesMany(telegramId, def.id, qty);
      got.push(...res.results.map((r) => r.prize));
      tg?.HapticFeedback?.impactOccurred("medium");
      animateResults(got);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Не удалось открыть кейсы");
      if (got.length) animateResults(got);
      else { setPhase("idle"); setBusy(false); }
    }
  }

  function handleBuy() {
    if (qty > 1) void openMany();
    else void open();
  }

  async function sellOpenedPrize() {
    if (openedInventoryId === null || sellPrizeBusy) return;
    setSellPrizeBusy(true);
    setError(null);
    try {
      const result: SellResult = await api.sellInventoryItem(telegramId, openedInventoryId);
      setSoldTon(result.sold_ton);
      setPrizeAction("sold");
      void onCredited();
      void onInventoryUpdate?.();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Не удалось продать подарок");
    } finally {
      setSellPrizeBusy(false);
    }
  }

  const spinning = phase === "spinning";
  const qtyWord = qty === 1 ? "кейс" : qty >= 5 ? "кейсов" : "кейса";
  const bulkWord = bulk.length === 1 ? "предмет" : bulk.length >= 5 ? "предметов" : "предмета";
  const diff = prize ? prize.value - def.price : 0;
  const total = sorted.length;
  const topIndex = (selected % total) + 1;
  const bottomIndex = ((selected + 2) % total) + 1;
  const showBulkLoading = qty > 1 && busy && bulk.length === 0;

  return (
    <section className="case-screen" aria-label={def.title} ref={screen}>
      <QuickScroll containerRef={screen} />
      <header className="case-screen-head">
        <button className="case-back" onClick={onClose} disabled={spinning} aria-label="Назад">‹</button>
        <span>КЕЙСЫ</span>
        <div className="wallet case-wallet"><Ton size={18} /><b>{fmt(balance)}</b><button onClick={onDeposit} aria-label="Пополнить">＋</button></div>
      </header>
      <h1 className="case-screen-title">
        {def.title === "Снежный кейс" ? "Тёмная материя" : def.title}
      </h1>
      {error && <p className="notice bad">{error}</p>}

      {bulk.length === 0 && !showBulkLoading && (
      <div className={`case-showcase${spinning ? " is-spinning" : ""}${phase === "done" ? " is-done" : ""}`} ref={viewport}>
        <span className="showcase-index top">{String(topIndex).padStart(2, "0")}</span>
        <span className="showcase-index bottom">{String(bottomIndex).padStart(2, "0")}</span>
        <div
          className="showcase-track"
          aria-hidden={phase === "done"}
          style={{
            transform: `translate3d(0,${-x}px,0)`,
            transition: animating ? `transform ${SPIN_MS}ms cubic-bezier(0.1, 0.72, 0.12, 1)` : "none",
            visibility: phase === "done" ? "hidden" : "visible",
          }}
        >
          {reel.map((p, i) => (
            <div
              key={`${p.id}-${i}`}
              className={`showcase-item${i === activeSlot ? " active" : ""}`}
              data-r={rarityOf(p.value)}
              style={{ width: ITEM_W, height: ITEM_H, marginBottom: GAP }}
            >
              <PrizeArt prize={p} size={60} />
              <b>{p.name}</b><small>{p.kind === "nothing" ? "—" : `${fmt(p.value)} TON`}</small>
            </div>
          ))}
        </div>
        {phase === "done" && prize && (
          <div className="showcase-result-item" aria-label={`Результат: ${prize.name}`}>
            <PrizeArt prize={prize} size={64} />
            <b>{prize.name}</b>
            <small>{prize.kind === "nothing" ? "—" : `${fmt(prize.value)} TON`}</small>
          </div>
        )}
        <button
          className="showcase-arrow left"
          onClick={() => selectPrize(selected - 1)}
          disabled={spinning}
          aria-label="Предыдущий предмет"
        >
          →
        </button>
        <button
          className="showcase-arrow right"
          onClick={() => selectPrize(selected + 1)}
          disabled={spinning}
          aria-label="Следующий предмет"
        >
          ←
        </button>
      </div>
      )}

      {showBulkLoading && <BulkReelPlaceholders count={qty} />}

      {bulk.length > 0 && bulkSpinning && (
        <div className="bulk-opening" aria-live="polite">
          <strong>Открываем {bulk.length} кейсов</strong>
          <div className="bulk-reels">
            {bulk.map((p, i) => <BulkReel key={`${p.id}-${i}`} prize={p} sorted={sorted} reelIndex={i} />)}
          </div>
        </div>
      )}

      {bulk.length > 0 && !bulkSpinning && (
        <div className="bulk-results" aria-live="polite">
          {bulk.map((p, i) => (
            <div key={`${p.id}-${i}`} className="bulk-item" data-r={rarityOf(p.value)}>
              <PrizeArt prize={p} size={56} />
              <b>{p.name}</b>
              <small>{p.kind === "nothing" ? "—" : `${fmt(p.value)} TON`}</small>
            </div>
          ))}
        </div>
      )}

      <div className="drop-result" aria-live="polite">
        {showBulkLoading ? (
          <strong>Готовим {qty} рулетки…</strong>
        ) : bulk.length > 0 && bulkSpinning ? (
          <strong>Каждый кейс открывается…</strong>
        ) : bulk.length > 0 ? (
          <>
            <strong>Выпало {bulk.length} {bulkWord}</strong>
            <small>
              {bulk.every((p) => p.kind === "nothing")
                ? "На этот раз ничего не выпало — попробуй ещё раз."
                : `Итого выпало на ${fmt(bulk.reduce((sum, p) => sum + p.value, 0))} TON при ставке ${fmt(def.price * bulk.length)} TON. Предметы в инвентаре — продать или вывести можно в профиле.`}
            </small>
          </>
        ) : prize ? (
          prize.kind === "nothing" ? (
            <>
              <strong className="drop-nothing">Ничего не выпало</strong>
              <span className="minus">Ставка не возвращается</span>
              <small>Попробуй открыть кейс ещё раз — удача обязательно придет.</small>
            </>
          ) : (
            <>
              <strong>{prize.name}</strong>
              <span className={diff >= 0 ? "plus" : "minus"}>
                {diff >= 0 ? "В плюсе на " : "В минусе на "}
                {fmt(Math.abs(diff))}
              </span>
              <small>
                {prizeAction === "sold"
                  ? `Продано за ${fmt(soldTon ?? sellValueStars / tonRate)} TON. Баланс обновлён.`
                  : prizeAction === "kept"
                    ? `≈ ${fmt(Math.round(prizeStars / tonRate))} TON. Подарок оставлен в инвентаре.`
                    : `≈ ${fmt(Math.round(prizeStars / tonRate))} TON. Выбери: оставить подарок или продать сразу.`}
              </small>
            </>
          )
        ) : (
          <span className="muted">
            {spinning ? "Открываем кейс…" : def.prizes.some((p) => p.kind === "nothing")
              ? "Один кейс — либо подарок, либо ничего."
              : "Один кейс. Один новый предмет."}
          </span>
        )}
      </div>

      {prize && openedInventoryId !== null && prizeAction === "pending" && (
        <div className="case-prize-actions">
          <button className="case-prize-action keep" onClick={() => setPrizeAction("kept")} disabled={sellPrizeBusy}>
            Оставить в инвентаре
          </button>
          <button className="case-prize-action sell" onClick={sellOpenedPrize} disabled={sellPrizeBusy}>
            {sellPrizeBusy ? "Продаём…" : `Продать за ${fmt(sellValueStars / tonRate)} TON`}
          </button>
        </div>
      )}

      <div className="case-qty" role="group" aria-label="Сколько кейсов открыть за раз">
        <span>За раз</span>
        {[1, 2, 3, 5, 10].map((n) => (
          <button
            key={n}
            type="button"
            className={`qty-chip${qty === n ? " active" : ""}`}
            onClick={() => setQty(n)}
            disabled={spinning || busy || (isFree && n > 1)}
          >
            ×{n}
          </button>
        ))}
      </div>

      {isFree && subsReady && subsChannels.length > 0 && (
        <div className="case-subscribe">
          <p className="case-subscribe-title">Подпишись на каналы проекта, чтобы открывать кейс бесплатно:</p>
          <div className="case-subscribe-list">
            {subsChannels.map((ch) => (
              <button
                key={ch.username}
                type="button"
                className={`case-subscribe-row${ch.subscribed ? " done" : ""}`}
                onClick={() => tg?.openTelegramLink?.(ch.url)}
              >
                <span className="case-subscribe-ico">{ch.subscribed ? "✓" : "→"}</span>
                <span>@{ch.username}</span>
                <small>{ch.subscribed ? "вы подписаны" : "подписаться"}</small>
              </button>
            ))}
          </div>
          <button className="btn outline wide small" onClick={loadSubscriptions} disabled={spinning || busy}>
            Проверить подписку
          </button>
        </div>
      )}

      {needDeposit ? (
        <button className="case-buy wide" onClick={onDeposit}>
          Пополнить баланс
        </button>
      ) : (
        <button
          className="case-buy wide"
          onClick={handleBuy}
          disabled={spinning || busy || usedToday || (isFree && subsReady && !subsChannels.every((c) => c.subscribed))}
        >
          {busy && qty > 1
            ? `Открываем ${qty}…`
            : spinning
              ? "Открываем…"
              : isFree
                ? usedToday
                  ? "Уже открывал сегодня — завтра снова"
                  : (qty === 1 ? "Открыть бесплатно" : `Открыть ${qty} ${qtyWord} бесплатно`)
                : qty === 1
                  ? phase === "done" && bulk.length === 0
                    ? "Открыть ещё раз за"
                    : "Открыть кейс за"
                  : `Открыть ${qty} ${qtyWord} за`}
          {!isFree && !spinning && !(busy && qty > 1) && (
            <>
              <Ton size={16} />
              {fmt(def.price * qty)}
            </>
          )}
        </button>
      )}

      <p className="case-inventory-note">
        {isFree
          ? `ⓘ Бесплатный кейс — один раз в сутки${usedToday ? " · сегодня уже открыт" : ""}`
          : def.prizes.some((p) => p.kind === "nothing")
            ? "ⓘ Если выпадет «Ничего» — приз не начисляется"
            : "ⓘ Предмет появится в инвентаре"}
      </p>
      <h3 className="sub-title case-prizes-title">Что может выпасть</h3>
      <div className="prize-grid">
        {sorted.map((p) => (
          <div
            key={p.id}
            className={`prize-tile${prize?.id === p.id && phase === "done" ? " hit" : ""}`}
            data-r={rarityOf(p.value)}
          >
            <span className="prize-tile-val">
              {p.kind === "nothing" ? (
                <span className="prize-cross-tile">✕</span>
              ) : (
                <><Ton size={11} />{fmt(p.value)}</>
              )}
            </span>
            <PrizeArt prize={p} size={52} />
            <span className="prize-tile-chance">{fmtChance(displayedPrizeChance(p, def.prizes, globalReturnFactor))}%</span>
          </div>
        ))}
      </div>
    </section>
  );
}
