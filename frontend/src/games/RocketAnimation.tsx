// Импорт через Vite, а не /assets/... из public: файлы получают хешированные
// имена (сброс immutable-кэша serve.mjs) и хранятся обычными blob'ами, не LFS —
// Railway-сборка LFS не подтягивает, в проде иначе лежат pointer-файлы.
import flightUrl from "../assets/rocket-flight.gif";
import crashUrl from "../assets/rocket-crash.gif";

export interface RocketAnimationProps {
  /** Переключает зацикленный полёт на анимацию взрыва. */
  crashed?: boolean;
  /** Необязательная доступная подпись. */
  label?: string;
  /** Дополнительный класс для позиционирования/размеров в игровом поле. */
  className?: string;
}

/**
 * Визуальная анимация ракеты: чистый визуал без множителей, ставок и таймингов.
 * GIF лежат в src/assets (rocket-flight.gif / rocket-crash.gif).
 */
export default function RocketAnimation({
  crashed = false,
  label = "Ракета в полёте",
  className = "",
}: RocketAnimationProps) {
  const src = crashed ? crashUrl : flightUrl;

  return (
    <div
      className={`rocket-animation ${className}`.trim()}
      role="img"
      aria-label={crashed ? "Взрыв ракеты" : label}
    >
      <img
        className="rocket-animation__image"
        src={src}
        alt=""
        draggable={false}
        loading="eager"
      />
    </div>
  );
}
