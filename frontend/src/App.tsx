import { useCallback, useEffect, useMemo, useState, Suspense, lazy } from "react";
import { api, type FavoriteCase, type SellResult, type Wallet, type BestDrop } from "./api";
import { fmt } from "./lib/format";
import { getTelegramId, tg } from "./telegram";
import { Glyph, NavIcon, Ton } from "./ui/Icons";
import CasesPage from "./pages/CasesPage";
import GamesPage from "./pages/GamesPage";
import FriendsPage from "./pages/FriendsPage";
import ProfilePage from "./pages/ProfilePage";
import type { Transaction } from "./modals/InfoModal";
import BrandIntro from "./ui/BrandIntro";
import Snowfall from "./ui/Snowfall";
import AccessDenied from "./ui/AccessDenied";

// Lazy load games & modals — не тащить их в стартовый бандл:
// модалки открываются по действию пользователя, игры — по табу.
const CaseModal = lazy(() => import("./modals/CaseModal"));
const DepositModal = lazy(() => import("./modals/DepositModal"));
const AdminModal = lazy(() => import("./modals/AdminModal"));
const InfoModal = lazy(() => import("./modals/InfoModal"));
const PromoModal = lazy(() => import("./modals/PromoModal"));
const UpgradeGame = lazy(() => import("./games/UpgradeGame"));
const CraftGame = lazy(() => import("./games/CraftGame"));
const RocketGame = lazy(() => import("./games/RocketGame"));
const MinesGame = lazy(() => import("./games/MinesGame"));
const CaseBattleGame = lazy(() => import("./games/CaseBattleGame"));

type Tab = "cases" | "games" | "friends" | "profile";

function initialTab(): Tab {
  const requested = new URLSearchParams(window.location.search).get("tab");
  return requested === "games" || requested === "friends" || requested === "profile" ? requested : "cases";
}

const DEFAULT_REF_LINK = "https://t.me/PresentKleinbot?start=8472";
const TABS: { id: Tab; label: string }[] = [
  { id: "cases", label: "Кейсы" },
  { id: "games", label: "Игры" },
  { id: "friends", label: "Друзья" },
  { id: "profile", label: "Профиль" },
];

const KIND_LABEL: Record<string, string> = {
  welcome: "Приветственный баланс",
  bet: "Ставка",
  win: "Выигрыш",
  deposit_stars: "Пополнение Stars",
  deposit_ton: "Пополнение TON",
  referral: "Реферальный бонус",
  promo: "Промокод",
};

function txDate(raw: string): string {
  const date = new Date(raw);
  if (Number.isNaN(date.getTime())) return "Недавно";
  return date.toLocaleString("ru-RU", {
    day: "2-digit",
    month: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
  });
}

function TopAvatar({ photoUrl, initial }: { photoUrl: string | null; initial: string }) {
  const [failed, setFailed] = useState(false);
  if (photoUrl && !failed) {
    return (
      <span className="avatar">
        <img src={photoUrl} alt="" onError={() => setFailed(true)} />
      </span>
    );
  }
  return <span className="avatar">{initial}</span>;
}

export default function App() {
  // Deep-link в битву: t.me/<bot>?start=battle_<id> — сразу открываем игру
  // и присоединяемся к комнате после загрузки.
  const startParam = (tg?.initDataUnsafe as { start_param?: string } | undefined)?.start_param;
  const pendingBattleId = startParam?.startsWith("battle_") ? startParam.slice("battle_".length) : null;
  const [pendingBattle, setPendingBattle] = useState<string | null>(pendingBattleId || null);
  const [tab, setTab] = useState<Tab>(initialTab);
  const [depositOpen, setDepositOpen] = useState(false);
  const [caseId, setCaseId] = useState<string | null>(null);
  const [game, setGame] = useState<string | null>(pendingBattleId ? "Битва кейсов" : null);
  const [info, setInfo] = useState<string | null>(null);
  const [promoOpen, setPromoOpen] = useState(false);
  const [adminOpen, setAdminOpen] = useState(false);
  const [accessDenied, setAccessDenied] = useState(false);
  // Баланс хранится на сервере в звёздах, в интерфейсе показываем TON
  // по курсу starsPerTon. Это один и тот же баланс, а не две валюты.
  const [balance, setBalance] = useState(0);
  const [starsPerTon, setStarsPerTon] = useState(100);
  // balanceStars kept only for internal API compatibility; UI shows TON only
  const [tonEnabled, setTonEnabled] = useState(false);
  const [isAdmin, setIsAdmin] = useState(false);
  const [activityCount, setActivityCount] = useState(0);
  const [bestDrop, setBestDrop] = useState<BestDrop | null>(null);
  const [favoriteCase, setFavoriteCase] = useState<FavoriteCase | null>(null);
  const [transactions, setTransactions] = useState<Transaction[]>([]);
  const [toast, setToast] = useState("");
  const [musicPlaying, setMusicPlaying] = useState(false);
  const [globalReturnFactor, setGlobalReturnFactor] = useState(0.8);
  const [refLink, setRefLink] = useState<string>(DEFAULT_REF_LINK);

  const tgUser = tg?.initDataUnsafe?.user;
  const fullName = [tgUser?.first_name, tgUser?.last_name].filter(Boolean).join(" ").trim();
  const name = fullName || tgUser?.username || "Игрок";
  const initial = name.slice(0, 1).toUpperCase();
  const played = activityCount;
  const level = 1 + Math.floor(played / 5);
  const levelProgress = ((played % 5) / 5) * 100;

  const link = useMemo(() => refLink, [refLink]);

  const applyWallet = useCallback((wallet: Wallet) => {
    setBalance(wallet.balance_ton);
    setStarsPerTon(wallet.stars_per_ton);
    setTonEnabled(wallet.ton_deposit_enabled);
    setIsAdmin(Boolean(wallet.is_admin));
    setActivityCount(wallet.activity_count ?? wallet.transactions.filter((t) => t.amount_stars < 0).length);
    setBestDrop(wallet.best_drop ?? null);
    setFavoriteCase(wallet.favorite_case ?? null);
    if (wallet.ref_link) setRefLink(wallet.ref_link);
    // История тоже живёт на сервере: после перезагрузки она не пропадёт.
    setTransactions(
      wallet.transactions.map((t) => ({
        id: t.id,
        label: t.label ?? KIND_LABEL[t.kind] ?? "Операция",
        amount: t.amount_ton,
        date: txDate(t.created_at),
      })),
    );
  }, []);

  const refreshWallet = useCallback(async () => {
    const telegramId = getTelegramId();
    try {
      const wallet = await api.getWallet(telegramId);
      applyWallet(wallet);
      setAccessDenied(false); // доступ есть — сбрасываем флаг
    } catch (err) {
      // 403 — доступ запрещён (не в белом списке)
      if (err instanceof Error && err.message.includes("403")) {
        setAccessDenied(true);
        return;
      }
      // Нового игрока ещё нет в базе — регистрируем и выдаём стартовый подарок.
      try {
        await api.register(telegramId, tgUser?.username ?? null);
        const wallet = await api.getWallet(telegramId);
        applyWallet(wallet);
        setAccessDenied(false);
      } catch (err2) {
        if (err2 instanceof Error && err2.message.includes("403")) {
          setAccessDenied(true);
          return;
        }
        setToast(err2 instanceof Error ? err2.message : "Не удалось загрузить баланс");
      }
    }
  }, [applyWallet, tgUser?.username]);

  const handleSold = useCallback(
    (result: SellResult) => {
      // Мгновенно показываем новый баланс, не дожидаясь ответа кошелька.
      setBalance(result.balance_ton);
      setToast(`+${fmt(result.sold_ton)} TON за проданный предмет`);
      tg?.HapticFeedback?.notificationOccurred("success");
      // Историю операций подтягиваем следом.
      void refreshWallet();
    },
    [refreshWallet],
  );

  const handleReward = useCallback(
    (balanceTon: number, message: string) => {
      setBalance(balanceTon);
      setToast(message);
      tg?.HapticFeedback?.notificationOccurred("success");
      void refreshWallet();
    },
    [refreshWallet],
  );

  useEffect(() => {
    void refreshWallet();
  }, [refreshWallet]);

  useEffect(() => {
    void api.getGameSettings()
      .then((settings) => setGlobalReturnFactor(settings.global_return_factor))
      .catch(() => setGlobalReturnFactor(0.8));
  }, []);

  useEffect(() => {
    if (!toast) return;
    const t = window.setTimeout(() => setToast(""), 2200);
    return () => window.clearTimeout(t);
  }, [toast]);

  const applyGameBalance = useCallback((stars: number, ton: number) => {
    // stars оставляем для внутренней совместимости, интерфейс показывает TON
    setBalance(ton);
  }, []);

  async function copyLink() {
    try {
      await navigator.clipboard.writeText(link);
      setToast("Ссылка скопирована");
    } catch {
      setToast(`Ссылка: ${link.replace("https://", "")}`);
    }
  }
  async function invite() {
    if (navigator.share) {
      try {
        await navigator.share({ title: "PresentKlein", text: "Заходи в PresentKlein", url: link });
      } catch {
        /* отменено */
      }
      return;
    }
    copyLink();
  }

  function go(next: Tab) {
    setTab(next);
    window.scrollTo({ top: 0, behavior: "smooth" });
    tg?.HapticFeedback?.impactOccurred("light");
  }

  const closeGame = () => setGame(null);

  function toggleSecretMusic() {
    const audio = document.getElementById("secret-track") as HTMLAudioElement | null;
    if (!audio) return;
    if (audio.paused) {
      void audio.play().then(() => {
        setMusicPlaying(true);
        setToast("Голда на Голду 🎵");
      }).catch(() => setToast("Не удалось включить музыку"));
    } else {
      audio.pause();
      setMusicPlaying(false);
      setToast("Музыка на паузе");
    }
    tg?.HapticFeedback?.impactOccurred("light");
  }

  return (
    <div className={`app${game ? " app--game" : ""}`}>
      {accessDenied && (
        <AccessDenied onRetry={refreshWallet} />
      )}
      <BrandIntro />
      <Snowfall />
      <div className="edge-glow" aria-hidden="true" />
      <header className="topbar">
        <button className="who" onClick={() => go("profile")} aria-label="Профиль">
          <TopAvatar photoUrl={tgUser?.photo_url ?? null} initial={initial} />
          <span className="who-text">
            <b>{name}</b>
            <span className="lvl">
              <small>Ур. {level}</small>
              <i>
                <u style={{ width: `${levelProgress}%` }} />
              </i>
            </span>
          </span>
        </button>
        <div className="wallet" title="{fmt(balance)} TON">
          <Ton size={18} />
          <b>{fmt(balance)}</b>
          <button className="wallet-plus" onClick={() => setDepositOpen(true)} aria-label="Пополнить баланс">
            <Glyph name="plus" size={16} />
          </button>
        </div>
      </header>

      <main>
        {tab === "cases" && <CasesPage onOpen={setCaseId} />}
        {tab === "games" && <GamesPage onPlay={setGame} />}
        {tab === "friends" && (
    <FriendsPage link={link} telegramId={getTelegramId()} onCopy={copyLink} onInvite={invite} />
  )}
        {tab === "profile" && (
          <ProfilePage
            name={name}
            initial={initial}
            photoUrl={tgUser?.photo_url ?? null}
            balance={balance}
            telegramId={getTelegramId()}
            starsPerTon={starsPerTon}
            bestDrop={bestDrop}
            favoriteCase={favoriteCase}
            isAdmin={isAdmin}
            onBack={() => go("cases")}
            onDeposit={() => setDepositOpen(true)}
            onAdmin={() => setAdminOpen(true)}
            onSold={handleSold}
            onReward={handleReward}
            onMenu={(l) =>
              l === "Друзья"
                ? go("friends")
                : l === "Промокод"
                  ? setPromoOpen(true)
                  : setInfo(l)
            }
          />
        )}
      </main>

      <nav className="dock" aria-label="Разделы">
        {TABS.map((t) => (
          <button key={t.id} className="dock-item" aria-current={tab === t.id ? "page" : undefined} onClick={() => go(t.id)}>
            <NavIcon name={t.id} />
            <span>{t.label}</span>
          </button>
        ))}
        <button
          className={`dock-music${musicPlaying ? " playing" : ""}`}
          onClick={toggleSecretMusic}
          aria-label={musicPlaying ? "Поставить песню на паузу" : "Включить секретную песню"}
          aria-pressed={musicPlaying}
          title="🎵"
        >
          <svg viewBox="0 0 24 24" aria-hidden="true">
            <path d="M9 18V5l12-2v13" />
            <circle cx="6" cy="18" r="3" />
            <circle cx="18" cy="16" r="3" />
          </svg>
        </button>
      </nav>

      <audio id="secret-track" src="/golda-na-goldu.mp3" preload="none" onEnded={() => setMusicPlaying(false)} />

      {game && (
        <div className="play">
          <header className="play-head">
            <button className="icon-btn" onClick={closeGame} aria-label="Назад">
              <Glyph name="back" />
            </button>
            <h2>{game}</h2>
            <div className="wallet small">
              <Ton size={15} />
              <b>{fmt(balance)}</b>
            </div>
          </header>
          <div className="play-body">
            <Suspense fallback={<div className="game-loader">Загрузка игры…</div>}>
              {game === "Апгрейд" && <UpgradeGame starsPerTon={starsPerTon} />}
              {game === "Крафт" && (
                <CraftGame
                  telegramId={getTelegramId()}
                  starsPerTon={starsPerTon}
                  onChanged={refreshWallet}
                />
              )}
              {game === "Ракетка" && <RocketGame balance={balance} starsPerTon={starsPerTon} telegramId={getTelegramId()} onDeposit={() => setDepositOpen(true)} onBalance={applyGameBalance} onChanged={refreshWallet} />}
              {game === "Мины" && <MinesGame balance={balance} starsPerTon={starsPerTon} telegramId={getTelegramId()} onDeposit={() => setDepositOpen(true)} onBalance={applyGameBalance} onChanged={refreshWallet} />}
              {game === "Битва кейсов" && (
                <CaseBattleGame
                  telegramId={getTelegramId()}
                  starsPerTon={starsPerTon}
                  onDeposit={() => setDepositOpen(true)}
                  onChanged={refreshWallet}
                  initialBattleId={pendingBattle}
                  onInitialBattleHandled={() => setPendingBattle(null)}
                />
              )}
            </Suspense>
          </div>
        </div>
      )}

      {caseId && (
        <Suspense fallback={null}>
          <CaseModal
            caseId={caseId}
            telegramId={getTelegramId()}
            balance={balance}
            starsPerTon={starsPerTon}
            globalReturnFactor={globalReturnFactor}
            onClose={() => setCaseId(null)}
            onDeposit={() => (setCaseId(null), setDepositOpen(true))}
            onCredited={refreshWallet}
          />
        </Suspense>
      )}
      {depositOpen && (
        <Suspense fallback={null}>
          <DepositModal
            telegramId={getTelegramId()}
            starsPerTon={starsPerTon}
            tonEnabled={tonEnabled}
            onClose={() => setDepositOpen(false)}
            onCredited={applyWallet}
          />
        </Suspense>
      )}
      {adminOpen && (
        <Suspense fallback={null}>
          <AdminModal
            telegramId={getTelegramId()}
            starsPerTon={starsPerTon}
            onClose={() => setAdminOpen(false)}
            onChanged={refreshWallet}
          />
        </Suspense>
      )}
      {promoOpen && (
        <Suspense fallback={null}>
          <PromoModal
            telegramId={getTelegramId()}
            starsPerTon={starsPerTon}
            onClose={() => setPromoOpen(false)}
            onActivated={refreshWallet}
          />
        </Suspense>
      )}
      {info && (
        <Suspense fallback={null}>
          <InfoModal title={info} onClose={() => setInfo(null)} transactions={transactions} />
        </Suspense>
      )}
      {toast && <div className="toast">{toast}</div>}
    </div>
  );
}
