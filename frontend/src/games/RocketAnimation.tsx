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
 * Файлы лежат в public/assets (rocket-flight.gif / rocket-crash.gif).
 */
export default function RocketAnimation({
  crashed = false,
  label = "Ракета в полёте",
  className = "",
}: RocketAnimationProps) {
  const src = crashed ? "/assets/rocket-crash.gif" : "/assets/rocket-flight.gif";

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
