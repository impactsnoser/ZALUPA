import { useCallback, useEffect, useState } from "react";
import { api, type GiveawayChannel, type GiveawayStatus } from "../api";
import { giftArtworkPath } from "../data/giftArtwork";
import { fmt } from "../lib/format";
import { tg } from "../telegram";

function GiveawayArt({
  title,
  imageUrl,
}: {
  title: string;
  imageUrl: string | null;
}) {
  const [failed, setFailed] = useState(false);
  const src = imageUrl && !failed ? imageUrl : giftArtworkPath(title);
  if (!src) return <span className="giveaway-art-fallback">🎁</span>;
  return (
    <img
      className="giveaway-art-img"
      src={src}
      alt={title}
      loading="lazy"
      onError={() => setFailed(true)}
    />
  );
}

function dateLabel(value: string | null): string {
  if (!value) return "";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "";
  return date.toLocaleString("ru-RU", {
    day: "2-digit",
    month: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
  });
}

function openChannel(channel: GiveawayChannel) {
  if (tg?.openTelegramLink) {
    tg.openTelegramLink(channel.url);
    return;
  }
  window.open(channel.url, "_blank", "noopener,noreferrer");
}

export default function GiveawayPage({
  telegramId,
  onDeposit,
  onFriends,
}: {
  telegramId: number;
  onDeposit: () => void;
  onFriends: () => void;
}) {
  const [status, setStatus] = useState<GiveawayStatus | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [note, setNote] = useState("");

  const load = useCallback(async () => {
    setBusy(true);
    setError("");
    try {
      setStatus(await api.getGiveawayStatus(telegramId));
    } catch (err) {
      setError(err instanceof Error ? err.message : "Не удалось загрузить розыгрыш");
    } finally {
      setBusy(false);
    }
  }, [telegramId]);

  useEffect(() => {
    void load();
  }, [load]);

  useEffect(() => {
    const refresh = () => {
      if (document.visibilityState !== "hidden") void load();
    };
    window.addEventListener("focus", refresh);
    document.addEventListener("visibilitychange", refresh);
    return () => {
      window.removeEventListener("focus", refresh);
      document.removeEventListener("visibilitychange", refresh);
    };
  }, [load]);

  async function join() {
    setBusy(true);
    setError("");
    setNote("");
    try {
      const result = await api.joinGiveaway(telegramId);
      setStatus({
        active: result.active,
        last: result.last,
        me: result.me,
        channels: result.channels,
        all_subscribed: result.all_subscribed,
      });
      setNote(
        result.already_joined
          ? "Ты уже участвуешь в этом розыгрыше"
          : "Билет за участие получен!",
      );
      tg?.HapticFeedback?.notificationOccurred("success");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Не удалось получить билет");
      tg?.HapticFeedback?.notificationOccurred("error");
    } finally {
      setBusy(false);
    }
  }

  const active = status?.active ?? null;
  const me = status?.me;
  const channels = status?.channels ?? [];
  const allSubscribed = status?.all_subscribed ?? false;
  const last = status?.last ?? null;
  const joined = me?.joined ?? false;
  const myTickets = me?.tickets;
  const canJoin = Boolean(active?.accepting) && !joined && allSubscribed;

  return (
    <section className="page giveaway-page">
      <div className="page-title-row">
        <h1 className="page-title">Розыгрыш</h1>
        <button
          type="button"
          className="btn outline small"
          onClick={() => void load()}
          disabled={busy}
        >
          {busy ? "…" : "Обновить"}
        </button>
      </div>

      {error && <p className="notice bad">{error}</p>}
      {note && <p className="notice good">{note}</p>}

      {!status && busy && <p className="empty">Загружаем розыгрыш…</p>}

      {status && !active && (
        <div className="giveaway-card giveaway-empty">
          <b>Сейчас активного розыгрыша нет</b>
          <p className="fine">
            Новый розыгрыш запускают в админ-панели. Заглядывай позже — билеты
            за участие, друзей и пополнения начисляются только во время
            активного розыгрыша.
          </p>
        </div>
      )}

      {active && (
        <>
          <div className="giveaway-card">
            <span className={`giveaway-badge${active.accepting ? " live" : ""}`}>
              {active.accepting ? "Идёт приём билетов" : "Приём билетов завершён"}
            </span>
            <h2 className="giveaway-name">{active.title}</h2>
            {active.description && (
              <p className="giveaway-desc">{active.description}</p>
            )}
            <div className="giveaway-meta">
              {active.ends_at && (
                <span>До {dateLabel(active.ends_at)}</span>
              )}
              <span>
                Участников: {active.participants} · билетов: {active.tickets_total}
                {" "}· призовых мест: {active.places}
              </span>
            </div>
          </div>

          <h3 className="sub-title">
            Призы · мест: {active.places}
          </h3>
          <p className="fine">
            Каждый победитель получит случайный NFT-подарок из списка. Подарок
            закрепляется в профиле — без инвентаря и вывода.
          </p>
          <div className="giveaway-prizes">
            {active.prizes.map((prize) => (
              <div className="giveaway-prize gift" key={prize.id}>
                <span className="giveaway-art">
                  <GiveawayArt title={prize.title} imageUrl={prize.image_url} />
                </span>
                <span className="giveaway-prize-text">
                  <b>{prize.title}</b>
                  <small>NFT-подарок · {fmt(prize.amount_ton)} TON</small>
                </span>
              </div>
            ))}
          </div>

          <h3 className="sub-title">Твои билеты</h3>
          <div className="giveaway-tickets">
            <div className="giveaway-ticket-total">
              <small>Всего</small>
              <b>{myTickets?.total ?? 0}</b>
            </div>
            <div>
              <small>Участие</small>
              <b>{myTickets?.participation ?? 0}</b>
            </div>
            <div>
              <small>Друзья</small>
              <b>{myTickets?.friend ?? 0}</b>
            </div>
            <div>
              <small>Пополнения</small>
              <b>{myTickets?.deposit ?? 0}</b>
            </div>
          </div>

          <div className="giveaway-rules">
            <p>
              <b>1 билет</b> — за кнопку «Участвовать».
            </p>
            <p>
              <b>+1 билет</b> — за каждого приглашённого друга, который впервые
              откроет кейс или пополнит баланс.
            </p>
            <p>
              <b>+1 билет</b> — за каждое пополнение от 3 TON (TON или
              Telegram Stars). Количество пополнений не ограничено.
            </p>
          </div>

          {channels.length > 0 && (
            <div className="case-subscribe">
              <p className="case-subscribe-title">
                Обязательные подписки — как для бесплатного кейса. Билеты
                начисляются только после подписки на все каналы:
              </p>
              <div className="case-subscribe-list">
                {channels.map((channel) => (
                  <button
                    key={channel.username}
                    type="button"
                    className={`case-subscribe-row${channel.subscribed ? " done" : ""}`}
                    onClick={() => openChannel(channel)}
                  >
                    <span className="case-subscribe-ico">
                      {channel.subscribed ? "✓" : "→"}
                    </span>
                    <span>@{channel.username}</span>
                    <small>
                      {channel.subscribed ? "вы подписаны" : "подписаться"}
                    </small>
                  </button>
                ))}
              </div>
            </div>
          )}

          {!allSubscribed && channels.length > 0 && (
            <button
              type="button"
              className="btn secondary wide"
              onClick={() => void load()}
              disabled={busy}
            >
              Я подписался — проверить
            </button>
          )}

          <div className="giveaway-actions">
            <button
              type="button"
              className={`btn wide ${joined ? "secondary" : "primary"}`}
              onClick={() => void join()}
              disabled={busy || !canJoin}
            >
              {joined
                ? "Вы участвуете ✓"
                : !active.accepting
                  ? "Приём билетов завершён"
                  : !allSubscribed
                    ? "Сначала подпишись на каналы"
                    : "Участвовать · +1 билет"}
            </button>
            <div className="giveaway-actions-row">
              <button
                type="button"
                className="btn outline wide"
                onClick={onDeposit}
              >
                Пополнить от 3 TON
              </button>
              <button
                type="button"
                className="btn outline wide"
                onClick={onFriends}
              >
                Пригласить друзей
              </button>
            </div>
          </div>

          {!active.accepting && (
            <p className="fine">
              Розыгрыш уже закрыт для новых билетов. Победителей выберет
              администратор — результаты появятся на этой странице.
            </p>
          )}
        </>
      )}

      {last && (
        <>
          <h3 className="sub-title">Победители прошлого розыгрыша</h3>
          <div className="giveaway-card">
            <b>{last.title}</b>
            <small className="muted">
              {last.finished_at ? `Завершён ${dateLabel(last.finished_at)}` : "Завершён"}
            </small>
            {last.winners && last.winners.length > 0 ? (
              <div className="giveaway-winners">
                {last.winners.map((winner) => (
                  <div className="giveaway-winner" key={winner.place}>
                    <span className="giveaway-place">{winner.place}</span>
                    <span className="giveaway-winner-art">
                      <GiveawayArt title={winner.title} imageUrl={winner.image_url} />
                    </span>
                    <span className="giveaway-winner-text">
                      <b>
                        {winner.username ? `@${winner.username}` : "Игрок"} —{" "}
                        {winner.title}
                      </b>
                      <small>
                        {winner.tickets_count} бил. · NFT-подарок закреплён в
                        профиле
                      </small>
                    </span>
                  </div>
                ))}
              </div>
            ) : (
              <p className="fine">Победители не выбраны.</p>
            )}
          </div>
        </>
      )}
    </section>
  );
}
