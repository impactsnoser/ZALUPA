import { useState } from "react";
import { api, type StarsInvoice, type TonInvoice, type Wallet } from "../api";
import { fmt } from "../lib/format";
import { tg } from "../telegram";
import { Glyph, Ton } from "../ui/Icons";
import Sheet from "../ui/Sheet";
import { TonConnectUIProvider, useTonConnectUI, useTonWallet } from "@tonconnect/ui-react";

type Method = "stars" | "ton";

const STAR_AMOUNTS = [100, 250, 500, 1000, 2500];
const TON_AMOUNTS = [1, 2, 5, 10];

const delay = (ms: number) => new Promise((resolve) => window.setTimeout(resolve, ms));

function safeInvoiceLink(link: string | null | undefined): string | null {
  const value = (link || "").trim();
  if (value.length > 2048 || /[\s\u0000-\u001f]/.test(value)) return null;
  if (!value.startsWith("https://t.me/") && !value.startsWith("https://telegram.me/")) return null;
  return value;
}

type DepositModalProps = {
  telegramId: number;
  starsPerTon: number;
  tonEnabled: boolean;
  onClose: () => void;
  onCredited: (wallet: Wallet) => void;
};

function DepositModalInner({
  telegramId,
  starsPerTon,
  tonEnabled,
  onClose,
  onCredited,
}: DepositModalProps) {
  const [method, setMethod] = useState<Method | null>(null);
  const [amount, setAmount] = useState(500);
  const [amountInput, setAmountInput] = useState("500");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [note, setNote] = useState("");
  const [done, setDone] = useState<{ stars: number; ton: number } | null>(null);
  const [pendingStars, setPendingStars] = useState<StarsInvoice | null>(null);
  const [tonInvoice, setTonInvoice] = useState<TonInvoice | null>(null);
  const [tonConnectUI] = useTonConnectUI();
  const tonWallet = useTonWallet();
  const [depositId, setDepositId] = useState<string | null>(null);
  const [depositStars, setDepositStars] = useState(0);

  const tonRate = starsPerTon > 0 ? starsPerTon : 100;
  const pendingStarsLink = pendingStars ? safeInvoiceLink(pendingStars.invoice_link) : null;
  const amountValid = method === "stars"
    ? Number.isInteger(amount) && amount >= 1 && amount <= 10_000
    : amount >= 0.5 && amount <= 1000;

  function updateAmount(next: number) {
    setAmount(next);
    setAmountInput(String(next));
  }

  function updateAmountInput(value: string) {
    setAmountInput(value);
    const parsed = Number(value.replace(",", "."));
    setAmount(Number.isFinite(parsed) ? parsed : 0);
  }

  function choose(next: Method) {
    const initialAmount = next === "stars" ? 500 : 2;
    setMethod(next);
    updateAmount(initialAmount);
    setError("");
    setNote("");
    setDone(null);
    setPendingStars(null);
    setTonInvoice(null);
  }

  function success(wallet: Wallet, stars?: number, ton?: number) {
    onCredited(wallet);
    setDone({
      stars: stars ?? wallet.balance_stars,
      ton: ton ?? wallet.balance_ton,
    });
    setNote("");
    setPendingStars(null);
    tg?.HapticFeedback?.notificationOccurred("success");
  }

  async function copy(value: string, label: string) {
    try {
      await navigator.clipboard.writeText(value);
      setNote(`${label} скопирован`);
    } catch {
      setNote(value);
    }
  }

  /** После оплаты вебхук Telegram зачисляет звёзды с небольшой задержкой. */
  async function waitForStarsCredit(invoice: StarsInvoice) {
    setNote("Оплата принята, зачисляем на баланс…");
    for (let attempt = 0; attempt < 8; attempt += 1) {
      await delay(1500);
      try {
        const wallet = await api.getWallet(telegramId);
        onCredited(wallet);
        // Check if balance increased
        success(wallet, invoice.stars, invoice.amount_ton);
        return;
      } catch {
        /* сеть моргнула — попробуем ещё раз */
      }
    }
    setNote("Оплата прошла. Баланс обновится в течение минуты — закройте и откройте окно.");
  }

  async function payStars() {
    if (!amountValid) { setError("Введите целое число Stars от 1 до 10 000."); return; }
    setBusy(true);
    setError("");
    setNote("");
    try {
      const invoice = await api.depositStars(telegramId, amount);
      const invoiceLink = safeInvoiceLink(invoice.invoice_link);
      if (!invoiceLink) {
        setError("Сервер вернул некорректную ссылку на оплату.");
        return;
      }
      setPendingStars({ ...invoice, invoice_link: invoiceLink });
      if (tg?.openInvoice) {
        tg.openInvoice(invoiceLink, (status) => {
          if (status === "paid") void waitForStarsCredit(invoice);
          else if (status === "cancelled") setError("Оплата отменена.");
          else if (status === "failed") setError("Оплата не прошла. Попробуйте ещё раз.");
          else setNote("Ожидаем подтверждение от Telegram…");
        });
      } else {
        setNote("Откройте счёт по кнопке ниже — оплата доступна внутри Telegram.");
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "Не удалось создать счёт");
    } finally {
      setBusy(false);
    }
  }

  async function createTonInvoice() {
    if (!amountValid) { setError("Введите сумму от 0,5 до 1 000 TON."); return; }
    setBusy(true);
    setError("");
    setNote("");
    try {
      const invoice = await api.depositTon(telegramId, amount);
      setTonInvoice(invoice);
      setNote("Переведите точную сумму с комментарием, затем нажмите «Проверить оплату».");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Не удалось создать счёт");
    } finally {
      setBusy(false);
    }
  }

  async function createWalletDeposit() {
    if (!tonWallet) { await tonConnectUI.openModal(); return; }
    if (!amountValid) { setError("Введите сумму от 0,5 до 1 000 TON."); return; }
    setBusy(true); setError(""); setNote("");
    try {
      const deposit = await api.createDeposit(telegramId, amount);
      setDepositId(deposit.depositId); setDepositStars(deposit.amountStars);
      await tonConnectUI.sendTransaction(deposit.transaction);
      setNote("Ожидаем подтверждения в сети TON…");
      for (let attempt = 0; attempt < 40; attempt += 1) {
        await delay(5000);
        const status = await api.getDeposit(deposit.depositId, telegramId);
        if (status.status === "credited") {
          const wallet = await api.getWallet(telegramId);
          success(wallet, deposit.amountStars, amount); return;
        }
        if (status.status === "expired") { setError("Счёт истёк. Создайте новый депозит."); return; }
      }
      setNote("Ожидаем подтверждения. Нажмите «Проверить подтверждение», чтобы обновить статус.");
    } catch (err) { setError(err instanceof Error ? err.message : "Перевод не подтверждён в кошельке"); }
    finally { setBusy(false); }
  }

  async function refreshDepositStatus() {
    if (!depositId) return;
    setBusy(true);
    try {
      const status = await api.getDeposit(depositId, telegramId);
      if (status.status === "credited") success(await api.getWallet(telegramId), depositStars, amount);
      else setNote(status.status === "expired" ? "Счёт истёк." : "Ожидаем подтверждения в сети TON…");
    } catch (err) { setError(err instanceof Error ? err.message : "Не удалось проверить депозит"); }
    finally { setBusy(false); }
  }

  async function checkTon() {
    if (!tonInvoice) return;
    setBusy(true);
    setError("");
    setNote("Проверяем блокчейн…");
    try {
      const result = await api.checkTonDeposit(telegramId, tonInvoice.payment_id);
      if (result.status === "paid") {
        const wallet = await api.getWallet(telegramId);
        success(wallet, result.amount_stars ?? tonInvoice.amount_stars, result.amount_ton ?? tonInvoice.amount_ton);
      } else if (result.status === "expired") {
        setError("Счёт истёк. Создайте новый.");
      } else {
        setNote("Перевод пока не найден. Подождите 10–30 секунд и проверьте снова.");
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "Не удалось проверить оплату");
    } finally {
      setBusy(false);
    }
  }

  const title = done
    ? "Баланс пополнен"
    : method === "stars"
      ? "Telegram Stars"
      : method === "ton"
        ? "TON"
        : "Пополнение";

  return (
    <Sheet title={title} onClose={onClose}>
      {done ? (
        <div className="stack">
          <p className="lead">
            Зачислено <b>{fmt(done.ton)} TON</b> на единый баланс.
          </p>
          <button className="btn primary wide" onClick={onClose}>
            Вернуться
          </button>
        </div>
      ) : method ? (
        <div className="stack">
          <button className="link-btn" onClick={() => choose(method === "stars" ? "ton" : "stars")}>
            <Glyph name="back" size={16} /> Другой способ
          </button>

          {method === "stars" ? (
            <>
              <p className="lead">
                Оплата звёздами Telegram. Зачисление сразу. Курс: {tonRate} Stars = 1 TON.
                Баланс единый — пополнение в Stars конвертируется в TON.
              </p>
              <div className="chips">
                {STAR_AMOUNTS.map((v) => (
                  <button
                    key={v}
                    className={`chip${amount === v ? " on" : ""}`}
                    onClick={() => updateAmount(v)}
                    disabled={busy || Boolean(pendingStars)}
                  >
                    {fmt(v / tonRate)} TON
                  </button>
                ))}
              </div>
              <label className="deposit-custom-amount"><span>Своя сумма · 1–10 000 TON</span><span className="deposit-custom-value"><input type="text" inputMode="numeric" value={amountInput} onChange={(event) => updateAmountInput(event.target.value)} disabled={busy || Boolean(pendingStars)} aria-label="Сумма пополнения в TON" /><b>TON</b></span></label>
              <p className="muted small">
                К зачислению: <b>{fmt(amount / tonRate)} TON</b>
              </p>
              <button className="btn primary wide" onClick={payStars} disabled={busy || !amountValid}>
                {busy ? "Создаём счёт…" : `Пополнить на ${fmt(amount / tonRate)} TON`}
              </button>
              {pendingStars && !tg?.openInvoice && pendingStarsLink && (
                <a className="btn gold wide" href={pendingStarsLink} target="_blank" rel="noopener noreferrer">
                  Открыть счёт в Telegram
                </a>
              )}
            </>
          ) : (
            <>
              <p className="lead">
                Перевод TON на кошелёк проекта. Курс: {tonRate} Stars = 1 TON.
                Зачисляется на единый баланс.
              </p>
              <div className="chips">
                {TON_AMOUNTS.map((v) => (
                  <button
                    key={v}
                    className={`chip${amount === v ? " on" : ""}`}
                    onClick={() => updateAmount(v)}
                    disabled={busy || Boolean(tonInvoice)}
                  >
                    <Ton size={14} /> {v}
                  </button>
                ))}
              </div>
              <label className="deposit-custom-amount"><span>Своя сумма · 0,5–1 000 TON</span><span className="deposit-custom-value"><input type="text" inputMode="decimal" value={amountInput} onChange={(event) => updateAmountInput(event.target.value)} disabled={busy || Boolean(tonInvoice)} aria-label="Сумма пополнения в TON" /><Ton size={15} /></span></label>

              {tonInvoice ? (
                <div className="pay-details">
                  <div className="pay-row">
                    <small>Адрес</small>
                    <b className="mono">{tonInvoice.address}</b>
                    <button className="icon-btn" onClick={() => copy(tonInvoice.address, "Адрес")} aria-label="Скопировать адрес">
                      <Glyph name="copy" size={16} />
                    </button>
                  </div>
                  <div className="pay-row">
                    <small>Сумма</small>
                    <b>{fmt(tonInvoice.amount_ton)} ◆</b>
                  </div>
                  <div className="pay-row">
                    <small>Комментарий</small>
                    <b className="mono">{tonInvoice.comment}</b>
                    <button className="icon-btn" onClick={() => copy(tonInvoice.comment, "Комментарий")} aria-label="Скопировать комментарий">
                      <Glyph name="copy" size={16} />
                    </button>
                  </div>
                  <p className="muted small">
                    Без комментария платёж не будет найден. К зачислению: {fmt(tonInvoice.amount_stars / tonRate)} TON.
                  </p>
                  <button className="btn primary wide" onClick={checkTon} disabled={busy}>
                    {busy ? "Проверяем…" : "Проверить оплату"}
                  </button>
                </div>
              ) : (
                <>
                <button
                  className="btn primary wide"
                  onClick={createWalletDeposit}
                  disabled={busy || !tonEnabled || !amountValid}
                >
                  {busy ? "Ожидаем подтверждение…" : !tonEnabled ? "TON пока недоступен" : tonWallet ? `Перевести ${amount} TON` : "Подключить кошелёк"}
                </button>
                {depositId && <button className="btn outline wide" onClick={refreshDepositStatus} disabled={busy}>Проверить подтверждение</button>}
                </>
              )}
              {!tonEnabled && (
                <p className="notice">Пополнение TON ещё не настроено на сервере.</p>
              )}
            </>
          )}

          {error && <p className="notice bad">{error}</p>}
          {note && <p className="notice">{note}</p>}
        </div>
      ) : (
        <div className="stack">
          <p className="lead">
            Один баланс для Stars и TON. Пополняйте любым способом — Stars и TON
            пересчитываются по курсу {tonRate} Stars = 1 TON.
          </p>
          <div className="menu">
            <button className="menu-row" onClick={() => choose("stars")}>
              <span className="menu-ico pay-stars">★</span>
              <span className="menu-text">
                <b>Telegram Stars</b>
                <small>Оплата внутри Telegram, зачисление сразу</small>
              </span>
              <Glyph name="chevron" size={16} />
            </button>
            <button className="menu-row" onClick={() => choose("ton")}>
              <span className="menu-ico pay-crypto">
                <Ton size={22} />
              </span>
              <span className="menu-text">
                <b>Пополнить через криптокошелёк</b>
                <small>{tonEnabled ? "TON Connect · сеть TON" : "Скоро"}</small>
              </span>
              <Glyph name="chevron" size={16} />
            </button>
          </div>
        </div>
      )}
    </Sheet>
  );
}

// TonConnect-провайдер живёт внутри лениво загружаемой модалки, а не в main:
// тяжёлая библиотека кошелька не попадает в стартовый бандл приложения.
export default function DepositModal(props: DepositModalProps) {
  return (
    <TonConnectUIProvider
      manifestUrl={`${window.location.origin}/tonconnect-manifest.json`}
    >
      <DepositModalInner {...props} />
    </TonConnectUIProvider>
  );
}
