import { useState } from "react";
import { api } from "../api";
import { fmt } from "../lib/format";
import Sheet from "../ui/Sheet";

export default function PromoModal({
  telegramId,
  starsPerTon,
  onClose,
  onActivated,
}: {
  telegramId: number;
  starsPerTon: number;
  onClose: () => void;
  onActivated: () => void;
}) {
  const [code, setCode] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [success, setSuccess] = useState("");

  async function submit() {
    const value = code.trim();
    if (!value || busy) return;
    setBusy(true);
    setError("");
    setSuccess("");
    try {
      const result = await api.activatePromo(telegramId, value);
      setSuccess(`+${fmt(result.amount_stars / (starsPerTon || 100))} TON зачислено`);
      setCode("");
      onActivated();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Не удалось активировать код");
    } finally {
      setBusy(false);
    }
  }

  return (
    <Sheet title="Промокод" onClose={onClose}>
      <div className="promo-sheet">
        <div className="promo-sheet-art" aria-hidden="true">
          🎁
        </div>
        <b>Активация промокода</b>
        <p className="fine">
          Введи код из Telegram-канала. Каждый код можно активировать один раз.
        </p>
        <div className="admin-balance">
          <input
            className="admin-input"
            value={code}
            onChange={(event) => setCode(event.target.value.toUpperCase())}
            placeholder="НАПРИМЕР OPEN_24H"
            autoCapitalize="characters"
            autoCorrect="off"
            spellCheck={false}
            maxLength={64}
            disabled={busy}
          />
          <button
            type="button"
            className="btn primary"
            onClick={() => void submit()}
            disabled={busy || code.trim().length < 2}
          >
            {busy ? "Активирую…" : "Активировать"}
          </button>
        </div>
        {success && <p className="notice good">{success}</p>}
        {error && <p className="notice bad">{error}</p>}
      </div>
    </Sheet>
  );
}
