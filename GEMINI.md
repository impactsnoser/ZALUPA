# PresentKlein — карта проекта (контекст для Gemini CLI)

## Общее

Мини-апп Telegram (WebApp) для кейсов и мини-игр. Бренд: **PresentKlein** (ранее NEXORA — везде заменено).

- **Корень:** `C:\Deploy\ZALUPA` (Windows; ранее Linux — `/home/payments/Projects/ZALUPA`)
- **Git:** `https://github.com/impactsnoser/ZALUPA.git`, ветка `main`
- **Бот:** `t.me/PresentKleinbot`
- **Обязательные каналы:** `t.me/qvizsorry`, `t.me/PresentKlein`, `t.me/ceonihilist`
- **Язык интерфейса:** русский
- **Валюта:** внутренняя — звёзды (целые), отображение и цены — TON. Курс `STARS_PER_TON` (по умолчанию 100). Один баланс, не две валюты.

## Структура

```
ZALUPA/
├── backend/                 # FastAPI, Python 3.14, SQLAlchemy (async)
│   ├── main.py              # точка входа, lifespan: init_db + seed_db + configure_webhook
│   ├── config.py            # ВСЕ настройки из env; читаются один раз при старте
│   ├── database.py          # модели БД, движок, init_db(), seed_db(), миграции
│   ├── games.py             # кейсы, битвы, мины, ракетка; ВСЯ случайность на сервере
│   ├── cases_data.py        # КАТАЛОГ КЕЙСОВ (источник истины для весов/призов)
│   ├── gifts.py             # каталог NFT-подарков (id, name, value в TON, image)
│   ├── craft_data.py, craft_pool.py  # крафт: множители и веса
│   ├── game_settings.py     # глобальный return_factor (из AppSetting в БД)
│   ├── wallet.py            # кошелёк, пополнение Stars/TON, продажа, история
│   ├── admin.py             # админка: права, удача, шансы кейсов, RTP, банк
│   ├── telegram_auth.py     # проверка initData подписи Telegram
│   ├── telegram_bot.py      # Bot API: счета, webhook, getChatMember, подарки
│   ├── live_feed.py         # лента выигрышей + счётчик онлайна (heartbeat)
│   ├── analytics.py         # RTP: оборот, выплаты, факт против плана
│   ├── daily_digest.py      # дневная сводка экономики админу в бота
│   ├── gift_vault.py        # банк подарков: резерв, transferGift, очередь, ретраи
│   ├── gift_userbot.py      # Telethon userbot (MTProto) для передачи NFT
│   ├── manage.py            # CLI: python -m backend.manage reset-users
│   ├── reset_users.py       # полный сброс пользовательских данных
│   ├── userbot_login.py     # одноразовая генерация TELEGRAM_USER_SESSION
│   └── tests/test_gift_vault.py
├── frontend/                # React 19 + Vite 8 + Tailwind v4 (figma-make scaffold)
│   ├── src/
│   │   ├── App.tsx          # корневой компонент, табы, состояние кошелька
│   │   ├── api.ts           # ВСЕ вызовы API + типы; request() шлёт X-Telegram-Init-Data
│   │   ├── telegram.ts      # tg, getTelegramId(), initTelegram()
│   │   ├── data/
│   │   │   ├── cases_data.ts    # ЗЕРКАЛО catalog кейсов (менять синхронно с backend!)
│   │   │   ├── cases.ts         # chanceOf, rtpOf, drawPrize, TOTAL_WEIGHT=10000
│   │   │   ├── gifts.ts         # зеркало каталога подарков
│   │   │   └── giftArtwork.ts   # локальные арты подарков
│   │   ├── pages/           # CasesPage, GamesPage, FriendsPage, ProfilePage
│   │   ├── modals/          # CaseModal (рулетка), DepositModal, AdminModal, InfoModal
│   │   ├── games/           # UpgradeGame, CraftGame, RocketGame, MinesGame, CaseBattleGame
│   │   │                    # (lazy-loaded через React.lazy в App.tsx)
│   │   ├── ui/              # GiftBox, Icons (Ton = /ton.png), Sheet, BrandIntro, QuickScroll
│   │   └── index.css        # ВСЯ стилистика ( Tailwind + кастомные классы)
│   ├── public/
│   │   ├── prizes/          # картинки призов (PNG, cross.svg, classic-*.png)
│   │   └── ton.png          # логотип TON
│   ├── vite.config.ts       # прокси /api -> Railway backend, alias @ -> src
│   ├── serve.mjs            # прод-сервер (Node), раздаёт dist + прокси /api
│   └── index.html
└── GEMINI.md                # этот файл
```

## Ключевые правила (ОБЯЗАТЕЛЬНО соблюдать)

1. **Каталог кейсов живёт в двух местах:** `backend/cases_data.py` и `frontend/src/data/cases_data.ts`. При любом изменении шансов/призов править **оба**, иначе клиент и сервер разойдутся.
2. **Сумма весов в каждом кейсе = 10 000** (1 вес = 0.01%). Приз с `weight: 0` — только в превью, выпасть не может (рандомайзеры в `backend/games.py:_draw_prize` и `frontend/src/data/cases.ts:drawPrize` это обеспечивают).
3. **Вся случайность и начисления — на сервере.** Клиент шлёт только действие (`caseId`, `betStars`). Клиентский `drawPrize` — только демо для анимации.
4. **Никогда не доверять `telegram_id` из тела запроса** — всегда `verify_telegram_id(id, init_data)` с проверкой подписи.
5. **Порядок кейсов:** бесплатные первыми, дальше строго по возрастанию цены (обеспечивается порядком в `CASES`).
6. **Бесплатные кейсы** (`free: true`, цена 0): требуют подписки на `@qvizsorry`, `@PresentKlein` и `@ceonihilist` + лимит один раз в сутки (UTC, таблица `FreeCaseOpen`).
7. **Бот не может передавать NFT через Bot API.** Для этого используется userbot (Telethon/MTProto) в `gift_vault.py` / `gift_userbot.py`. Если подарка нет в банке — он всё равно остаётся в инвентаре, позже уйдёт через очередь.
8. **RTP:** кейсы ~65–75% (Легендарный 92%, Бедный шейх 44%), ракетка `ROCKET_RTP=0.65`, мины 0.95. Глобальный `return_factor` (admin) дополнительно снижает выплаты. Экономику в минус не уводить.
9. **Никаких `⭐` в UI** — только TON (происходит в бэкенде из звёзд).

## Кейсы (порядок, цена, RTP)

| Кейс | id | Цена | RTP | Особенность |
|---|---|---|---|---|
| Ежедневный | `daily` | 0 | — | бесплатный, подписка + раз в сутки, 1 NFT 0.01% |
| Бесплатный | `freebie` | 0 | — | бесплатный, подписка + раз в сутки, 1 NFT 0.02% |
| ФАРМ | `farm` | 0.1 | 65.7% | 2 исхода: «Ничего» 98.6% / Vice Cream 1.4% |
| Бедный шейх | `poor-sheikh` | 0.35 | 44.4% | минималка 0.05 TON (1%) |
| Старт | `start` | 1 | 72.4% | |
| КОЛЛЕКЦИОННЫЙ | `surprise` | 6 | 83.3% | 49 призов, экспоненциальные веса |
| Новогодний | `newyear` | 12 | 65.0% | не трогать по просьбе владельца |
| НАЧАЛО ПАМПА | `collect` | 33 | 66.8% | Swiss Watch 0.05% |
| Стальной | `steel` | 90 | 65.0% | |
| Эксклюзив | `exclusive` | 140 | 66.4% | |
| Космос | `space` | 250 | 65.1% | |
| Легендарный | `legend` | 2300 | 92.0% | |

## Игры

- **Кейсы** — `backend/games.py:open_case`, рулетка `frontend/src/modals/CaseModal.tsx`
- **Битва кейсов** — 1v1, `/api/battles/*`, ставка с обоих, победитель забирает оба приза
- **Апгрейд** — обмен подарков на более дорогой, шанс = `fromValue/toValue × MARGIN × returnFactor`
- **Крафт** — 3–10 предметов → приз по множителю, `/api/craft/quote` и `/api/craft`
- **Ракетка** — серверный краш `crash = ROCKET_RTP × return_factor / (1 - roll)`, множитель `6·e^(0.044445·t) − 5` (одинаково на клиенте и сервере)
- **Мины** — 25 клеток, множители по числу открытых/мин

## Переменные окружения (Railway → Variables, сервис **backend**)

```
TELEGRAM_BOT_TOKEN          # токен @PresentKleinbot (Bot API)
TELEGRAM_WEBHOOK_SECRET
PUBLIC_BASE_URL
STARS_PER_TON=100
ADMIN_IDS
REQUIRED_SUBSCRIPTION_CHANNELS=qvizsorry,PresentKlein,ceonihilist
TELEGRAM_VAULT_OWNER_ID
TELEGRAM_API_ID / TELEGRAM_API_HASH / TELEGRAM_USER_SESSION   # userbot (MTProto)
TON_DEPOSIT_ADDRESS / TONCENTER_BASE / TONCENTER_API_KEY
GIFT_ASSET_API_KEY / GIFT_ASSET_SYNC_INTERVAL_SECONDS   # live floor-цены подарков (getgems, mrkt, portals, tonnel)
VAULT_RESERVE_REQUIRED=1
TELEGRAM_WEBHOOK_DISABLED
DAILY_DIGEST_ENABLED=1
DAILY_DIGEST_HOUR_UTC=9
DIGEST_CHAT_IDS          # по умолчанию ADMIN_IDS
```

Для **frontend**: `VITE_API_URL` (или `window.__PRESENTKLEIN_API_URL__`). В проде `/api` проксируется через `serve.mjs` // `vite.config.ts`.

## Команды

```bash
# Backend (из корня)
python -m py_compile backend/*.py                    # проверка синтаксиса
python -m backend.manage reset-users                 # полный сброс данных (с подтверждением)

# Frontend (из frontend/)
npx pnpm@10.20.0 exec tsc --noEmit                   # проверка типов
npx pnpm@10.20.0 build                              # сборка в dist/
npx pnpm@10.20.0 dev --port 8443                    # dev-сервер
```

Dev-сервер уже запущен на `$PORT` (по умолчанию 8443). Горячая перезагрузка включена.

## БД

Модели в `backend/database.py`: `User` (telegram_id, username, balance_stars, is_admin, luck_multiplier, ref_code, referred_by), `Gift`, `InventoryItem`, `VaultGift`, `GiftWithdrawal`, `TelegramBusinessConnection`, `WalletTransaction`, `Payment`, `LiveWin`, `Upgrade`, `AppSetting`, `RocketRound`, `RocketBet`, `MinesSession`, `CaseBattle`, `FreeCaseOpen`.

`init_db()` делает `create_all` + идемпотентные миграции (SQLite/PostgreSQL). `DATABASE_URL` — PostgreSQL на Railway, локально fallback на SQLite (`backend/app.db`).

## Реферальная система

`ref_code` генерируется при регистрации, ссылка: `https://t.me/PresentKleinbot?start=<ref_code>`. `start_param` из initData разбирается в `backend/main.py:register`, проставляет `referred_by`. Возвращается в `/api/wallet` и `/api/user/{id}`.

## Частые задачи

- **Изменить шансы кейса** → править `backend/cases_data.py` + `frontend/src/data/cases_data.ts`, сумма весов = 10 000, проверить `py_compile` и `vite build`.
- **Добавить кейс** → добавить в оба каталога и сохранить порядок (free → ascending price).
- **Изменить RTP ракетки** → `ROCKET_RTP` в `backend/games.py` (клиентскую кривую менять не нужно).
- **Сбросить статистику перед релизом** → SQL в консоли БД: `DELETE FROM wallet_transactions; DELETE FROM inventory; ... DELETE FROM users;` (сохранить `gifts` и `app_settings`) или `python -m backend.manage reset-users`.
- **Подключить банк подарков** → переменные userbot в Railway + `python backend/userbot_login.py` один раз, сессию в `TELEGRAM_USER_SESSION`. Бот должен быть участником/админом всех обязательных каналов для проверки подписки.
