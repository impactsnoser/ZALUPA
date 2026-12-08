import { useEffect, useState } from "react";
import { tg } from "../telegram";

export default function AccessDenied({
  onRetry,
}: {
  onRetry: () => void;
}) {
  const [visible, setVisible] = useState(true);
  const [shake, setShake] = useState(false);

  useEffect(() => {
    // Вибрация при появлении
    tg?.HapticFeedback?.notificationOccurred("error");
    // Тряска
    setShake(true);
    setTimeout(() => setShake(false), 500);
  }, []);

  return (
    <div className={`access-denied ${shake ? "shake" : ""} ${visible ? "visible" : ""}`} role="alert">
      <div className="access-denied__inner">
        <img
          src="/no-access.gif"
          alt="Утка за забором — доступ запрещён"
          className="access-denied__gif"
          loading="eager"
        />
        <h1 className="access-denied__title">Доступ запрещён</h1>
        <p className="access-denied__text">
          У тебя пока нет доступа к боту.<br />
          Обратись к администратору, чтобы он открыл доступ в админ-панели.
        </p>
        <button
          className="btn primary access-denied__btn"
          onClick={onRetry}
          disabled={!navigator.onLine}
        >
          {navigator.onLine ? "Попробовать снова" : "Нет соединения…"}
        </button>
        <p className="access-denied__hint">
          Если считаешь, что это ошибка — напиши @admin в поддержку.
        </p>
      </div>
    </div>
  );
}