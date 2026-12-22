import { useCallback, useEffect, useMemo, useState, type CSSProperties } from "react";
import { api, type LiveWin } from "../api";
import type { CaseDef } from "../data/cases";
import { fmt, rarityOf } from "../lib/format";
import { PALETTES } from "../ui/GiftBox";
import { Ton } from "../ui/Icons";

function DropChip({ win }: { win: LiveWin }) {
  const image = win.kind === "game" ? null : win.image_url;
  return (
    <span className="drop" data-r={rarityOf(win.value_stars / 100)}>
      <i />
      <b>{win.user}</b>
      {image ? (
        <img className="drop-art" src={image} alt="" loading="lazy" draggable={false} />
      ) : (
        <span className="drop-emoji">{win.emoji ?? "🎁"}</span>
      )}
      {win.item}
      <Ton size={12} />
      {fmt(win.value_ton)}
    </span>
  );
}

function OnlineBadge() {
  const [online, setOnline] = useState<number | null>(null);
  const load = useCallback(() => {
    api.getOnline()
      .then((stats) => setOnline(stats.online))
      .catch(() => {});
  }, []);
  useEffect(() => {
    load();
    const timer = window.setInterval(load, 15_000);
    return () => window.clearInterval(timer);
  }, [load]);

  return (
    <div className="online-badge" title="Игроков в игре прямо сейчас">
      <span className="online-dot" aria-hidden="true" />
      <small>Онлайн</small>
      <b>{online === null ? "…" : online}</b>
    </div>
  );
}

function LiveTicker() {
  const [wins, setWins] = useState<LiveWin[]>([]);

  useEffect(() => {
    let alive = true;
    const load = () => {
      api.getLiveFeed(18)
        .then(({ wins: rows }) => { if (alive) setWins(rows); })
        .catch(() => {});
    };
    load();
    const timer = window.setInterval(load, 15_000);
    return () => { alive = false; window.clearInterval(timer); };
  }, []);

  const row = useMemo(
    () => (suffix: string) =>
      wins.map((win) => <DropChip key={win.id + suffix} win={win} />),
    [wins],
  );

  return (
    <div className="ticker" aria-label="Последние выигрыши">
      <div className="ticker-track">
        {wins.length === 0 ? (
          <span className="drop"><i /><b>PresentKlein</b>Ждём первых выигрышей<Ton size={12} />0</span>
        ) : (
          <>
            {row("a")}
            <span aria-hidden="true" className="ticker-gap" />
            {row("b")}
          </>
        )}
      </div>
    </div>
  );
}

export default function CasesPage({ onOpen, cases }: { onOpen: (caseId: string) => void; cases: CaseDef[] }) {
  const freeCases = cases.filter((c) => c.free);
  const paidCases = cases.filter((c) => !c.free);

  const renderCase = (c: CaseDef) => {
    const pal = PALETTES[c.box] ?? PALETTES.ice;
    const featured = [...c.prizes]
      .sort((a, b) => b.value - a.value)
      .slice(0, 3);
    return (
      <button
        key={c.id}
        className="case-card"
        style={{ "--glow": pal.glow } as CSSProperties}
        onClick={() => onOpen(c.id)}
        aria-label={`${c.title}, цена ${fmt(c.price)} TON`}
      >
        <span className="case-name">{c.title}</span>
        <span className="case-highlights" aria-hidden="true">
          {featured.map((prize, index) => (
            <span className={`case-highlight case-highlight-${index + 1}`} key={prize.id}>
              <img src={`/prizes/${prize.image}`} alt="" loading="lazy" draggable={false} />
            </span>
          ))}
        </span>
        <span className="case-meta">
          <span className="price-tag">
            {c.free ? "Бесплатно" : <><Ton size={15} />{fmt(c.price)}</>}
          </span>
        </span>
      </button>
    );
  };

  return (
    <section className="page">
      <LiveTicker />
      <div className="page-title-row">
        <h1 className="page-title">Кейсы</h1>
        <OnlineBadge />
      </div>
      {freeCases.length > 0 && (
        <div className="case-free-frame">
          <span className="case-free-label">Бесплатные</span>
          <div className="case-grid case-free-grid">
            {freeCases.map(renderCase)}
          </div>
        </div>
      )}
      <div className="case-grid">
        {paidCases.map(renderCase)}
      </div>
      <p className="fine">
        Лента показывает реальные выигрыши игроков: ник из Telegram, приз и его стоимость.
      </p>
    </section>
  );
}