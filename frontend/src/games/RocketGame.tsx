import { useEffect, useRef, useState } from "react";
import { api, type RocketRound, type RocketRoundStatus } from "../api";
import { fmt } from "../lib/format";
import { Ton } from "../ui/Icons";
import RocketAnimation from "./RocketAnimation";

type GameProps = {
  balance: number;
  starsPerTon: number;
  telegramId: number;
  onBalance: (stars: number, ton: number) => void;
  onChanged: () => void;
  onDeposit: () => void;
};

/** Коэффициент роста — должен совпадать с ROCKET_GROWTH на бэкенде. */
const ROCKET_GROWTH = 0.044445;

/** Кривая множителя: 6·e^(growth·t) − 5 (та же формула, что на сервере). */
function multFromElapsed(elapsed: number): number {
  if (elapsed <= 0) return 1;
  return Math.max(1, 6 * Math.exp(ROCKET_GROWTH * elapsed) - 5);
}

function clamp(value: number, min: number, max: number): number {
  return value < min ? min : value > max ? max : value;
}

type NumberRef = { current: number };
type NullableNumberRef = { current: number | null };
type TextRef = { current: HTMLSpanElement | null };
type StringRef = { current: string };
type ClockRef = { current: { elapsed: number; receivedAtMs: number } | null };

/**
 * Анимация ракеты — GIF (RocketAnimation). Этот компонент только обновляет
 * текст множителя и сумму выигрыша по серверным часам, без canvas.
 * Статусы waiting/countdown держат множитель на единице, finished — на точке краша.
 */
function RocketMeter({
  statusRef,
  clockRef,
  frozenRef,
  multRef,
  cashRef,
  betRef,
  resetRef,
  shownRef,
}: {
  statusRef: StringRef;
  clockRef: ClockRef;
  frozenRef: NullableNumberRef;
  multRef: TextRef;
  cashRef: TextRef;
  betRef: NumberRef;
  resetRef: NumberRef;
  shownRef: NumberRef;
}) {
  useEffect(() => {
    let raf = 0;
    let shown = 1;
    let lastReset = resetRef.current;

    const render = () => {
      if (resetRef.current !== lastReset) {
        lastReset = resetRef.current;
        shown = 1;
      }

      const status = statusRef.current;
      const frozen = frozenRef.current;
      let target: number;
      if (status === "finished" && frozen !== null) {
        target = frozen;
      } else if (status === "flying") {
        const clock = clockRef.current;
        const elapsed = clock ? clock.elapsed + (Date.now() - clock.receivedAtMs) / 1000 : 0;
        target = multFromElapsed(elapsed);
      } else {
        target = 1;
      }

      shown += (target - shown) * 0.4;
      shownRef.current = shown;

      if (multRef.current) {
        const text = `X${shown.toFixed(2).replace(".", ",")}`;
        if (multRef.current.textContent !== text) multRef.current.textContent = text;
      }
      if (cashRef.current) {
        const text = fmt(betRef.current * shown);
        if (cashRef.current.textContent !== text) cashRef.current.textContent = text;
      }

      raf = requestAnimationFrame(render);
    };
    raf = requestAnimationFrame(render);
    return () => cancelAnimationFrame(raf);
  }, [statusRef, clockRef, frozenRef, multRef, cashRef, betRef, resetRef, shownRef]);

  return null;
}

const STATUS_LABEL: Record<RocketRoundStatus, string> = {
  waiting: "Приём ставок",
  countdown: "Старт",
  flying: "В полёте",
  finished: "Раунд завершён",
};

function initialOf(name: string): string {
  const clean = name.replace(/^@/, "").trim();
  return clean ? clean.slice(0, 1).toUpperCase() : "?";
}

export default function RocketGame({ balance, starsPerTon, telegramId, onBalance, onChanged, onDeposit }: GameProps) {
  const [bet, setBet] = useState(1);
  const [betInput, setBetInput] = useState("1");
  const [round, setRound] = useState<RocketRound | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [history, setHistory] = useState<number[]>([]);

  const polling = useRef(false);
  const multRef = useRef<HTMLSpanElement>(null);
  const cashRef = useRef<HTMLSpanElement>(null);
  const betRef = useRef(1);
  const statusRef = useRef<string>("waiting");
  const clockRef = useRef<{ elapsed: number; receivedAtMs: number } | null>(null);
  const frozenRef = useRef<number | null>(null);
  const resetRef = useRef(0);
  const shownRef = useRef(1);
  const roundIdRef = useRef(0);
  const lastBalanceRef = useRef<number | null>(null);
  const prevStatusRef = useRef<string>("");

  const status = round?.status ?? "waiting";
  const myBet = round?.my_bet ?? null;
  const perTon = starsPerTon > 0 ? starsPerTon : 1;
  const canPlaceBet = (status === "waiting" || status === "countdown") && !myBet;
  const myBetTon = myBet ? myBet.bet_stars / perTon : 0;
  betRef.current = myBetTon;

  // История завершённых раундов.
  function loadHistory() {
    void api
      .rocketHistory()
      .then((res) => setHistory(res.items ?? []))
      .catch(() => undefined);
  }

  useEffect(() => {
    loadHistory();
  }, []);

  // Опрос общего раунда. Анимация локальная, поэтому даже 300 мс не дают рывков.
  useEffect(() => {
    let stopped = false;

    const tick = () => {
      if (polling.current || stopped) return;
      polling.current = true;
      void api
        .rocketRound(telegramId)
        .then((result) => {
          if (stopped) return;

          // Новый раунд — сбрасываем анимацию с единицы.
          if (result.round_id !== roundIdRef.current) {
            roundIdRef.current = result.round_id;
            resetRef.current += 1;
            frozenRef.current = null;
          }

          statusRef.current = result.status;

          if (result.status === "flying") {
            if (typeof result.elapsed === "number") {
              clockRef.current = { elapsed: result.elapsed, receivedAtMs: Date.now() };
            }
            frozenRef.current = null;
          } else if (result.status === "finished") {
            frozenRef.current = result.crash_multiplier ?? result.multiplier;
            clockRef.current = null;
          } else {
            clockRef.current = null;
            frozenRef.current = null;
          }

          // Баланс меняется только после ставки/выкупа — не дёргаем родителя зря.
          if (lastBalanceRef.current !== result.balance_stars) {
            lastBalanceRef.current = result.balance_stars;
            onBalance(result.balance_stars, result.balance_ton);
          }

          // Раунд завершился — обновляем историю множителей.
          if (result.status !== prevStatusRef.current) {
            if (result.status === "finished") loadHistory();
            prevStatusRef.current = result.status;
          }

          setRound(result);
        })
        .catch(() => undefined)
        .finally(() => {
          polling.current = false;
        });
    };

    tick();
    const timer = window.setInterval(tick, 300);
    return () => {
      stopped = true;
      window.clearInterval(timer);
    };
  }, [telegramId, onBalance]);

  async function placeBet() {
    if (busy || !Number.isFinite(bet) || bet < 0.01) return;
    if (balance < bet) return onDeposit();
    setBusy(true);
    setError("");
    try {
      const result = await api.rocketBet(telegramId, Math.max(1, Math.round(bet * starsPerTon)));
      lastBalanceRef.current = result.balance_stars;
      onBalance(result.balance_stars, result.balance_ton);
      onChanged();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Не удалось сделать ставку");
    } finally {
      setBusy(false);
    }
  }

  async function cashout() {
    if (busy || !round || myBet?.status !== "active") return;
    setBusy(true);
    setError("");
    // Замораживаем число на клике: во время запроса оно не должно расти.
    frozenRef.current = shownRef.current;
    try {
      const result = await api.rocketCashout(telegramId, round.round_id);
      if (result.my_bet?.status === "won" && result.my_bet.payout_stars > 0) {
        lastBalanceRef.current = result.balance_stars;
        onBalance(result.balance_stars, result.balance_ton);
        onChanged();
      }
      setRound((prev) => (prev ? { ...prev, ...result } : result));
    } catch (err) {
      setError(err instanceof Error ? err.message : "Не удалось забрать выигрыш");
    } finally {
      setBusy(false);
    }
  }

  function updateBet(next: number) {
    const rounded = Number(Math.min(100_000, Math.max(0.01, next)).toFixed(2));
    setBet(rounded);
    setBetInput(String(rounded));
  }

  function editBet(value: string) {
    const normalized = value.replace(",", ".").replace(/[^\d.]/g, "");
    setBetInput(normalized);
    setBet(Number(normalized) || 0);
  }

  const countdown = round?.countdown_seconds ?? 0;
  const waitingLeft = round?.waiting_seconds ?? 0;
  const crashMult = round?.crash_multiplier ?? null;
  const cashedOut = myBet?.status === "won";
  const lost = myBet?.status === "lost";
  const cashoutMult = myBet?.cashout_milli ? myBet.cashout_milli / 1000 : null;

  return (
    <div className="stack">
      <div className={`rk-stage ${status}`}>
        <div className="rk-grid" aria-hidden="true" />
        <div className="rk-stars" aria-hidden="true" />

        <div className="rk-top">
          <span className="rk-top-item">
            ВСЕГО <Ton size={12} /> <b>{fmt(balance)}</b>
          </span>
          <span className="rk-top-item rk-status">{STATUS_LABEL[status]}</span>
        </div>

        <b className="rk-mult">
          <span ref={multRef} />
        </b>

        <RocketMeter
          statusRef={statusRef}
          clockRef={clockRef}
          frozenRef={frozenRef}
          multRef={multRef}
          cashRef={cashRef}
          betRef={betRef}
          resetRef={resetRef}
          shownRef={shownRef}
        />

        {/* Новая GIF-анимация вместо старой canvas-ракеты: полёт — всегда,
            при finished переключается на взрыв. */}
        <RocketAnimation crashed={status === "finished"} className="rk-animation" />

        {status === "waiting" && (
          <div className="rk-overlay-count">
            <span>Раунд начнётся через</span>
            <b>{Math.max(0, Math.ceil(waitingLeft))}</b>
          </div>
        )}
        {status === "countdown" && (
          <div className="rk-overlay-count go">
            <span>Поехали!</span>
            <b>{countdown || 3}</b>
          </div>
        )}

        {status === "finished" && (
          <p className="rk-msg bad">Улетела на {crashMult !== null ? fmt(crashMult) : "?"}×</p>
        )}
        {cashedOut && !lost && (
          <p className={`rk-msg good${status === "finished" ? " stacked" : ""}`}>
            Забрал {fmt(myBet?.payout_stars ? myBet.payout_stars / perTon : 0)} TON · ×{cashoutMult ? fmt(cashoutMult) : "—"}
          </p>
        )}
      </div>

      {/* Ставки игроков в текущем раунде */}
      <div className="rk-live">
        <div className="rk-live-head">
          <span>Ставки в раунде</span>
          <small>
            {round?.bets.length ?? 0} {round?.bets.length === 1 ? "игрок" : "игроков"}
          </small>
        </div>
        <div className="rk-live-row">
          {(round?.bets.length ?? 0) === 0 && <span className="rk-live-empty">Пока никто не поставил — будь первым</span>}
          {round?.bets.map((b) => (
            <span key={b.user_id} className={`rk-live-chip ${b.status}`}>
              <i>{initialOf(b.name)}</i>
              <span>{b.name}</span>
              <b>{fmt(b.bet_stars / perTon)}</b>
            </span>
          ))}
        </div>
      </div>

      {history.length > 0 && (
        <div className="rk-history" aria-label="История множителей">
          {history.map((value, i) => (
            <span key={`${value}-${i}`} className="rk-chip" data-tier={tierOf(value)}>
              ×{value.toFixed(2).replace(".", ",")}
            </span>
          ))}
        </div>
      )}

      {error && <p className="notice bad">{error}</p>}

      {/* Управление ставкой */}
      {canPlaceBet && (
        <>
          <div className="rocket-bet-field">
            <span className="rocket-bet-caption">ТВОЯ СТАВКА · TON</span>
            <div className="stepper bet-control rocket-bet-stepper">
              <button onClick={() => updateBet(bet - 0.5)} disabled={busy} aria-label="Меньше ставка">
                −
              </button>
              <label className="bet-value" aria-label="Ставка в TON">
                <Ton size={16} />
                <input
                  type="text"
                  inputMode="decimal"
                  aria-label="Введите сумму ставки в TON"
                  value={betInput}
                  onChange={(event) => editBet(event.target.value)}
                />
              </label>
              <button onClick={() => updateBet(bet + 0.5)} disabled={busy} aria-label="Больше ставка">
                +
              </button>
            </div>
            <span className="rocket-bet-hint">Ставка принимается до старта раунда</span>
          </div>
          <button className="btn primary wide" onClick={() => void placeBet()} disabled={busy || !Number.isFinite(bet) || bet < 0.01}>
            {busy ? "Ставим…" : "Сделать ставку"}
          </button>
        </>
      )}

      {myBet?.status === "active" && status === "flying" && (
        <button className="btn gold wide" onClick={() => void cashout()} disabled={busy}>
          {busy ? "Забираем…" : <>Забрать <b ref={cashRef} /> TON</>}
        </button>
      )}

      {myBet?.status === "active" && (status === "waiting" || status === "countdown") && (
        <div className="rk-wait-note">
          Ставка {fmt(myBetTon)} TON принята · ждём старт
        </div>
      )}

      {!myBet && !canPlaceBet && (
        <div className="rk-wait-note">
          {status === "finished"
            ? "Раунд завершён — следующий стартует через пару секунд"
            : "Раунд уже идёт. Следующая ставка — через пару секунд."}
        </div>
      )}

      {cashedOut && (
        <div className="rk-wait-note good">Выигрыш {fmt(myBet?.payout_stars ? myBet.payout_stars / perTon : 0)} TON зачислен</div>
      )}
      {lost && <div className="rk-wait-note bad">В этом раунде не успел забрать</div>}
    </div>
  );
}

function tierOf(value: number): number {
  if (value >= 10) return 4;
  if (value >= 3) return 3;
  if (value >= 1.5) return 2;
  return 1;
}
