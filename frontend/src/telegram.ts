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

const DEBUG_ID = Number(import.meta.env.VITE_DEBUG_TELEGRAM_ID ?? 123456789);

export function initTelegram(): void {
  if (!tg) return;
  tg.ready();
  tg.expand();
  tg.setHeaderColor?.("#050507");
  tg.setBackgroundColor?.("#050507");
}

/** В Telegram берём реальный id, в обычном браузере — тестовый. */
export function getTelegramId(): number {
  return tg?.initDataUnsafe?.user?.id ?? DEBUG_ID;
}
