interface TelegramWebApp {
  initData: string;
  initDataUnsafe: { user?: { id: number; username?: string; first_name?: string; last_name?: string; photo_url?: string } };
  ready(): void;
  expand(): void;
  openInvoice?(url: string, callback?: (status: "paid" | "cancelled" | "failed" | "pending") => void): void;
  openTelegramLink?(url: string): void;
  setHeaderColor?(color: string): void;
  setBackgroundColor?(color: string): void;
  HapticFeedback?: {
    impactOccurred(style: "light" | "medium" | "heavy" | "rigid" | "soft"): void;
    notificationOccurred(type: "error" | "success" | "warning"): void;
  };
}

declare global {
  interface Window {
    Telegram?: { WebApp: TelegramWebApp };
  }
}

export const tg = window.Telegram?.WebApp;

// Отладочный ID допустим только в dev-сборке и только при явной настройке.
// В продакшене вне Telegram возвращаем 0: бэкенд отклонит запрос без подписи.
const DEBUG_ID =
  import.meta.env.DEV && import.meta.env.VITE_DEBUG_TELEGRAM_ID
    ? Number(import.meta.env.VITE_DEBUG_TELEGRAM_ID)
    : 0;

export function initTelegram(): void {
  if (!tg) return;
  tg.ready();
  tg.expand();
  tg.setHeaderColor?.("#050507");
  tg.setBackgroundColor?.("#050507");
}

/** В Telegram берём реальный id; вне Telegram — 0 (или dev- ID при явной настройке). */
export function getTelegramId(): number {
  const id = Number(tg?.initDataUnsafe?.user?.id);
  if (Number.isInteger(id) && id > 0) return id;
  return Number.isInteger(DEBUG_ID) && DEBUG_ID > 0 ? DEBUG_ID : 0;
}
