# PROJECT_CONTEXT — PresentKlein (контекст для Muse Ember)

Этот файл — полный контекст проекта. Muse Ember должна работать из него, а не из истории переписки. Документ не заменяет проверку реальных файлов: при сомнениях читай файлы по путям и именам, указанным ниже.

---

## Общая часть

### Назначение проекта

Telegram Mini App (WebApp) для кейсов и мини-игр: кейсы (рулетки), битвы кейсов, апгрейд подарков (баланс + выбор цели), крафт, мины, ракета, кошелёк (звёзды/TON), регистрация по Telegram (initData), рефералка, промокоды, банк подарков (Telegram Business / userbot), журнал действий администратора, мониторинг RTP, ежедневная экономическая сводка в боте. Бренд **PresentKlein** (ранее NEXORA).

### Основные функции и возможности

- **Каталог кейсов** — `backend/cases_data.py` (источник правды), зеркало `frontend/src/data/cases_data.ts`. Каждый кейс: id, цена, веса призов, free-кейсы, лимит бесплатных (раз в сутки), подписка на 3 обязательных канала.
- **Кошелёк**: пополнение Stars (Telegram Stars через webhook) и TON (инвойс/подключение, TONConnect), вывод звёзд (вывод подарков, queue), история операций, списание (только админы), ручное начисление (только админы).
- **Кейсы**: открытие (стартовый подарок, бесплатные), рулетка `backend/games.py:_draw_prize` с удачей, return factor, лимиты.
- **Битвы кейсов**: 1v1, ставка с обоих, победитель забирает оба приз, приз уходит в инвентарь.
- **Апгрейд**: обмен выбранных инвентарными подарков на более дорогой; штрих-график (needle) показывает **номинальный** процент (напр. 50%), а реальный бросок (`_display_upgrade_roll`) гарантирует: победа — стрелка внутри `[0, displayed−1.2%]`, проигрыш — стрелка после `+1.2%` от порога (стрелка никогда не попадает в зону выигрыша). Реальный шанс = `(from/to) × MARGIN_COEF(0.92) × return_factor(0.8)`; маржа/return_factor не показываются игроку. Балансовые ставки (`bet_stars`) поддержаны.
- **Крафт**: 3–10 предметов → приз по множителям; цена и множители задаются `craft_data.py`/`craft_pool.py`.
- **Мины**: серверный рандом, клетки/позиции, качание по открытым, касса.
- **Ракета**: серверный краш (`crash = ROCKET_RTP × factor / (1 − roll)`), мультипликативная кривая `6·e^(0.044445·t) − 5`; рендер — обычный белый canvas-ракета, без GIF (cockpit dome удалён). GIF/видео в проде — только если они реальные blobs (см. исправление LFS ниже).
- **Рефералка**: процент `REFERRAL_PERCENT` (по умолчанию 10, max 50) от **каждого** пополнения друга. Бонус — транзакция `kind="referral"` у пригласившего. Код при регистрации через `start_param`; `/api/referrals/{id}` отдаёт статистику (invited, earned_stars/earned_ton, percent, ref_code, ref_link).
- **Промокоды**: админ создаёт ботом: `/add_promo_КОД_СРОК_АКТИВАЦИИ_ТОН` (срок `24h`/`7d`), кодований ≤ 1 000 000, TON ≤ 100 000; в БД `promo_codes` (amount_stars, uses_total, uses_left, expires_at, created_by) и `promo_activations` (один пользователь — один активация на код, уникальный индекс `(promo_id, user_id)`). Игрок активирует через UI (сторка `PromoModal`) через `POST /api/promo/activate` — код проверяется на существование, не истёк, не исчерпан, не активирован; списывается активация, зачисляется звёзды (`kind="promo"`). Команды в боте: `/promos` (список), `/del_promo КОД` (удаление с историей использования), `/digest` (ежедневную сводку вручную). Парсер принимает слитный и пробелный варианты, суффикс `@Bot` в группах.
- **Админ-панель** (`AdminModal`): права (`is_admin`), доступ к боту (`has_access`), множитель удачи, ручные начисления, настройки кейсов, global return factor, банк подарков (run/sync/reconcile), журнал действий (`admin_actions`), экономика (RTP «факт vs план»).
- **Журнал действий** (`AdminAction`): кто, кому, что изменило; хранит telegram_id без FK, поэтому админы из ADMIN_IDS без User-строки тоже залогированы.
- **RTP / аналитика** (`backend/analytics.py`): `build_rtp_report(session, days)` — оборот, выплаты, фактический RTP по играм (кейсы, мины, ракета, апгрейд) и план (базовые RTP кейсов без return factor; мины 0.95×factor; ракета 0.65×factor; апгрейд — винрейт факт против среднего шанса). Эндпоинты: `GET /api/admin/rtp?telegram_id=..&days=..`.
- **Ежедневная сводка** (`backend/daily_digest.py`): фоновая задача, каждый день в `DAILY_DIGEST_HOUR_UTC` (по умолчанию 9 UTC = 12:00 МСК) собирает сводку за последние 24 ч (пополнения, выплаты, профит, рефералка, промокоды, новые игроки, баланс игроков, RTP по играм) и шлёт получателям `DIGEST_CHAT_IDS` (по умолчанию ADMIN_IDS). Команда `/digest` для ручного вызова. Конфиг: `DAILY_DIGEST_ENABLED=1`, `DAILY_DIGEST_HOUR_UTC=9`, `DIGEST_CHAT_IDS`.

### Текущая стадия разработки

P0 и P1 практически закрыты, все запушено в `main`, последний коммит `e3c4ca4 feat(admin): send a daily economy digest to the bot` (и после него `bbe8fb7`, `dad2346`, `3d50be2`, `b0206a9`, `7f1390a`, `4ef9033`, `477427a`, `6e8ee00`, `22ee8f0`, `facc324`, `6224ee5`, `3c46152`). **Незакоммичено**: правка в `backend/main.py` — `await gift_vault.start_worker()` вместо без `await` (фикс автозапуска воркера банка подарков). Работа после этого правки ещё не запушена.

## Архитектура

### Технологии

- **Backend**: Python 3.14 (локально 3.15; backend-зависимости не установлены локально), FastAPI + SQLAlchemy (async, asyncpg/SQLite), slowapi (rate limit), httpx, pydantic. Проверка: `python -m compileall -q backend` (полный pytest-фреймворк локально недоступен).
- **Frontend**: React 19 + Vite 8 + Tailwind v4 (`@tailwindcss/vite`). Сборка: `node node_modules/typescript/bin/tsc --noEmit`, `node node_modules/vite/bin/vite.js build`.
- **Deploy**: Railway (сервис backend, домен `https://zalupa-production-8e1dec14.up.railway.app`; фронт на `https://sublime-dream-production-94c24379.up.railway.app`). LFS не тянется: бинарные ассеты в git как plain blobs.
- **Auth**: Telegram initData подпись (`backend/telegram_auth.py`, `get_init_data`, `verify_telegram_id`, `get_user_with_access`). POST эндпоинты могут шлать `telegram_id`+`init_data` в теле (форма для upgrade/аттивации промокодов).
- Все запросы к данным идут через роутеры: `wallet_router` (префикс не задан?), `games_router` (prefix `/api`), `admin_router` (prefix `/api`), плюс `@app.*` в `main.py`.

### Структура папок и файлов

```
ZALUPA/
├── backend/
│   ├── main.py              # FastAPI entry, lifespan, /api/health, /api/register, inventory, upgrade, craft
│   ├── wallet.py            # кошелёк, пополнения Stars/TON, /wallet/spend, /wallet/credit (только админы), рефералка, промокоды, webhook, configure_webhook
│   ├── admin.py             # админ-панель: /api/admin/me|users|settings|vault|rtp|actions, mutation endpoints
│   ├── games.py             # кейсы, битвы, мины, ракета; _draw_prize
│   ├── analytics.py         # build_rtp_report (общий расчёт RTP, факт vs план)
│   ├── daily_digest.py      # daily сводка (build_digest, send_digest, worker_loop, start_worker/stop_worker)
│   ├── database.py          # модели + init_db (create_all + идемпотентные миграции) + seed_db
│   ├── config.py            # все env-настройки (STARS_PER_TON, ADMIN_IDS, REFERRAL_PERCENT, DAILY_DIGEST_*, MAX_LUCK, VAULT_SYNC_INTERVAL_SECONDS, ...)
│   ├── telegram_auth.py     # initData проверка
│   ├── telegram_bot.py      # Bot API обёртка (send_message, set_webhook, getChatMember...)
│   ├── live_feed.py        # лента выигрышей + онлайн-челленджеры
│   ├── gift_vault.py        # банк подарков, worker (run_pass, sync_vault_stock), queue
│   ├── gift_userbot.py      # Telethon userbot для передачи NFT
│   ├── game_settings.py     # get_global_return_factor
│   ├── craft_data.py, craft_pool.py
│   ├── cases_data.py, gifts.py
│   ├── deploy_services.py
│   ├── reset_users.py, manage.py (CLI)
│   └── tests/test_gift_vault.py
├── frontend/
│   ├── src/
│   │   ├── App.tsx         # корневой компонент, табы (cases, games, friends, profile), состояния
│   │   ├── api.ts          # ВСЕ вызовы API + типы (request, requestOnce, retry только для GET)
│   │   ├── telegram.ts
│   │   ├── pages/          # CasesPage, GamesPage, FriendsPage, ProfilePage
│   │   ├── modals/         # CaseModal, DepositModal, AdminModal, InfoModal, PromoModal
│   │   ├── games/          # UpgradeGame, CraftGame, RocketGame, MinesGame, CaseBattleGame
│   │   ├── ui/             # Sheet, Icons, GiftBox, BrandIntro, AccessDenied, QuickScroll
│   │   └── data/           # зеркала каталогов (cases_data.ts, cases.ts, gifts.ts, giftArtwork.ts, mock.ts)
│   └── public/             # призы, ton.png, brand-intro.mp4, brand-intro-poster.png (реальные blobs, не LFS)
├── GEMINI.md, upgrade_task_summary.md, PROJECT_CONTEXT.md
```

### Назначение ключевых компонентов и взаимодействия

- `main.py`: создаёт FastAPI app, мидлвари (CORS, online tracker), подключает роутеры, lifespan (init_db, seed_db, configure_webhook, запуск gift_vault.start_worker(), daily_digest.start_worker(); корректный `await` для обоих, `stop_worker` для обоих). Эндпоинты: `/api/health`, `/api/gifts`, `/api/user/{id}`, `/api/register`, inventory (get/sell-item/sell-all/withdraw-item/withdrawals), `/api/upgrade`, `/api/craft/quote|/api/craft`.
- `wallet.py`: эндпоинты: `/wallet/deposit-stars`? (точные пути: deposit via webhook и API — см. код), `/wallet/spend`, `/wallet/credit` (только `_require_admin`), `GET /api/wallet/{id}`, `GET /api/referrals/{id}`, `POST /api/promo/activate`. Вебхук `/telegram/webhook` обрабатывает message, successful_payment, pre_checkout_query, business_connection. Команды админа: `/add_promo_...`, `/promos`, `/del_promo КОД`, `/digest`. Рефералка начисляется в `_credit_referral` из `_credit_payment`.
- `admin.py`: `_load_admin` (auth admin), эндпоинты `/api/admin/me`, `/users`, mutations `{target}/admin|access|luck|balance`, `/settings`, `/vault`, `/vault/run|sync|reconcile`, `/settings/global-return-factor`, `/cases/{case_id}/luck`, `GET /api/admin/actions`, `GET /api/admin/rtp`. `_log_admin` пишет в `AdminAction` на каждое мутационное действие.
- `games.py`: кейсы/битвы/мины/ракета + public settings. Все случайные числа на сервере.
- `analytics.py`: `build_rtp_report(session, days)` — единый расчёт RTP; используется admin-эндпоинтом и daily digest.
- `daily_digest.py`: `build_digest(session)` (комбинирует build_rtp_report + deposit/referral/promo/balance счётчики), `send_digest()` шлёт по `DIGEST_CHAT_IDS`, `worker_loop()` — ждёт до следующего часа `DAILY_DIGEST_HOUR_UTC` и шлёт; `/digest` команда для ручного вызова.
- `database.py`: модели (User, AdminAction, PromoCode, PromoActivation, Gift, InventoryItem, TelegramBusinessConnection, VaultGift, GiftWithdrawal, LiveWin, Upgrade, WalletTransaction, AppSetting, Payment, MinesSession, RocketSession, RocketRound, RocketBet, FreeCaseOpen, CaseBattle). `init_db()` делает create_all + миграции (`_migrate_inventory`, `_migrate_users`, `_migrate_game_return_factor`, `_migrate_gift_withdrawals`, `_migrate_promo_codes` — добавляет колонку `promo_codes.expires_at`).
- `frontend/src/api.ts`: `request`/`requestOnce`; повтор GET-ы (attempts = GET ? 2 : 1); POST не ретраим; `includeTelegramInitData` опция; списание initData в теле для upgrade/promo activate (form без header).
- `frontend/src/App.tsx`: табы, состояние кошелька (applyWallet, refreshWallet), PromoModal при onMenu("Промокод"), friends с telegramId.
- `AdminModal.tsx`: секции: пользователи, кейсы, журнал действий, экономика (RTP блок с кнопками 24ч/7д/30д), банк подарков.
- `PromoModal.tsx`: сторка для активации промокода (input + кнопка, результат `+TON`, ошибка/успех).
- `FriendsPage.tsx`: статистика рефералки (invited, earned_ton), ссылка, invite.

## Что уже реализовано

(подробно, по коммитам, каждый отдельным коммитом+пуш)

1. `3c46152` — security: `/wallet/credit` и `/wallet/spend` только для админов (`_require_admin`).
2. `6224ee5` — upgrade: номинальные проценты + стрелка в своей зоне (wins `[0, displayed−1.2%]`, losses `(displayed+1.2%, 100%]`); raw серверный бросок больше не возвращается.
3. `facc324` — admin audit log: модель `AdminAction`, `_log_admin` в мутациях, `GET /api/admin/actions`, секция «Журнал действий» в AdminModal.
4. `22ee8f0` — RTP «факт против план»: `/api/admin/rtp?telegram_id&days`, блок «Экономика» в AdminModal (24ч/7д/30д).
5. `6e8ee00` — intro: `brand-intro.mp4` (121 282 б) и `brand-intro-poster.png` (47 107 б) как plain blobs, убран LFS-указатель из `.gitattributes`.
6. `477427a` — рефералка: 10% от каждого пополнения друга (`REFERRAL_PERCENT` env, default 10, max 50); бонус у пригласившего (`kind="referral"`); `GET /api/referrals/{id}`; FriendsPage показывает real-статистику (invited, earned).
7. `4ef9033` — промокоды: модели `PromoCode`, `PromoActivation`; команда `/add_promo_КОД_СРОК_АКТИВАЦИИ_ТОН` (парсер `_parse_promo_command`, `_parse_promo_duration`); активация `POST /api/promo/activate`; PromoModal; удалены мёртвые заглушки «Мои подарки» и старый промо-экран InfoModal.
8. `b0206a9` — промокоды: срок действия (`24h`/`7d`), колонка `promo_codes.expires_at` (миграция `_migrate_promo_codes`), проверка истечения при активации; формат: `/add_promo_OPEN_24h_10000_10`.
9. `dad2346` — `/promos` (список, с остатком активаций и сроком) и `/del_promo КОД` (удаление с подсчётом использованных из total).
10. `bbe8fb7` — парсеры промокод-команд принимают суффикс `@Bot`.
11. `3d50be2` — placeholder в PromoModal нейтрален («ВВЕДИ КОД»).
12. `e3c4ca4` — дневная сводка: новый `backend/analytics.py` (перенёс расчёт RTP из admin.py), новый `backend/daily_digest.py`, конфиг `DAILY_DIGEST_ENABLED`/`DAILY_DIGEST_HOUR_UTC`/`DIGEST_CHAT_IDS`, регистрация worker'а в lifespan; `/digest` команда; GEMINI.md дополнен.
13. **Незакоммичено (только правка в `backend/main.py`)**: `await gift_vault.start_worker()` — исправление запуска воркера банка (раньше без `await` фоновая задача не запускалась). Нужно закоммитить и запушить отдельным коммитом (порядок: отдельный коммит, отдельный push).

## Решения и почему

- **Номинальные vs реальный шанс апгрейда**: игрок видит шанс по номиналам (ставка/цель), сервер бросает в своей зоне; near-miss (gap = 0.012) — одна константа, если попросить.
- **Рефералка = 10% от каждого пополнения**: `REFERRAL_PERCENT` конфигурируется, bonus считается от `payment.amount_stars`, начисляется у пригласившего, идемпотентность обеспечивает `_credit_payment` (однократно).
- **Промокод: одна активация на игрока на код** (уникальный индекс `(promo_id, user_id)`), общее число активаций — из `uses_total`/`uses_left`.
- **Audit log хранит telegram_id без FK**, т.к. админы из ADMIN_IDS могут не иметь User-строки.
- **RTP кейсов считается вместе с бесплатными** (призы без ставок) — завышение RTP кейсов при малом обороте — известная оговорка, отмечена в docstring и в UI («RTP кейсов считается по базовым шансам, без учёта фактора»).
- **LFS не используется** — все бинарные файлы в индексе как plain blobs; `no-access.gif` уже был blob; intro-видео переведены в blob (121282 / 47107 байт).
- **Idempotency не входит в P0**: `api.ts` ретраит только GET; POST один раз.
- **Provably-fair не реализован** (решили не делать: проверка сида показала бы реальный шанс апгрейда ниже показанного и зависимость кейсов от return factor).
- **«Мои подарки» как отдельная вкладка удалена** — реальный инвентарь на месте (раздел «Инвентарь» в ProfilePage).
- **Ракета**: обратно на plain white canvas rocket, без GIF, без cockpit dome (история: несколько попыток с GIF).

## Ошибки и проблемы

- **ЛFS-указатели вместо бинарников** (intro.mp4/poster): Railway не тянул LFS; исправлено как plain blobs. Аналогично ракета (GIF) исторически ломалась, тоже исправлена.
- **`ALLOW_DEV_AUTH`**: в prod должен быть `0`/пусто, иначе initData не проверяется; проверено в prod (`/api/referrals/1` без подписи → 401).
- **`gift_vault.start_worker()` без `await`** (на момент последней проверки) — воркер банка подарков не запускался; сейчас исправлено (правка не закоммичена).
- **Локальная среда**: Python 3.15 без backend-зависимостей (no fastapi/sqlalchemy), поэтому backend-проверка ограничена `compileall` + AST-экстракцией функций; frontend проверяется через `node node_modules/typescript/bin/tsc --noEmit` и `node node_modules/vite/bin/vite.js build` из `frontend/`.
- Пустой `/api/health` в ранние попытках отдавал 422 (проблема недоступности, не код).
- Баг: раньше промокод-парсер не понимал формат с тремя числовыми токенами (`/add_promo_OPEN_24h_10000_10`) и код с `@Bot`.

## Правила разработки

- **Каталог кейсов живёт в двух местах** (`backend/cases_data.py`, `frontend/src/data/cases_data.ts`) — при изменении шансов/призов править оба.
- **Сумма весов в каждом кейсе = 10 000**.
- **Вся случайность и начисления — на сервере**.
- **Никогда не доверять `telegram_id` из тела** — проверять подпись initData (`get_user_with_access` уже умеет брать telegram_id/init_data из query/path/тела).
- **Ретраи только GET** в `api.ts`.
- **Каждая фича — отдельный коммит и отдельный push** (workflow пользователя: «P0 запушил закоммитил, P1 запушил закоммитил и тд»).
- **Не ломать**: upgrade-честность (стрелка в зоне), рендер ракеты (plain canvas, без GIF, без cockpit dome), каналы обязательны (`t.me/qvizsorry`, `t.me/PresentKlein`, `t.me/ceonihilist`), `ALLOW_DEV_AUTH=0` в prod.
- **Миграции БД** идемпотентные (create_all + ALTER-подобные шаги), таблицы промокодов создаются сами.
- Окружение: Windows, рабочее окружение `C:\Deploy\ZALUPA`; команды shell под PowerShell, некоторые команды (grep/rg) могут падать — использовать dedicated tools (grep/glob/read/edit) и `python -m compileall` для проверок.

## Текущие задачи

1. **Закоммитить и запушить правку `backend/main.py`** (await gift_vault.start_worker()) — отдельный коммит, отдельный push.
2. Проверить в prod после деплоя: воркер банка (queue_pending должен уменьшаться / банк выдаёт подарки), `/digest` от бота, `/promos`, `/del_promo`, активация промокода с истечением.
3. Провести тесты денежных сценариев (рефералка, промокоды) — плановая задача.
4. Вернуть provably-fair — только вместе с честным отображением реального шанса апгрейда и распределения кейсов (проваливание по решению: не делаем без этого).
5. Прод проверить: ALLOW_DEV_AUTH=0 (уже подтверждено 401 без подписи), intro-видео (уже подтверждено 121282 б), `/api/admin/rtp` без тела telegram_id → 422 (ожидается), с телом/подписью → работает.

## Что осталось доделать (P1)

- Промокоды: полный набор (создание через бота, активация в UI, истечение, список, удаление) — реализовано; тесты — нет.
- Рефералка: начисление реализовано; тесты — нет.
- «Мои подарки» — кнопка/заглушка удалены; инвентарь реален.
- Provably-fair — не начат (приймано решение).
- Дневная сводка — реализована (worker + /digest); нужно проверить в prod.

## Приоритеты следующих действий

1. **Выполнить незакоммиченный фикс `backend/main.py`** (`await gift_vault.start_worker()`), прогнать compileall, закоммитить и запушить отдельным коммитом.
2. **Проверить в prod** (Railway авто-разворачивает main): health, /api/admin/rtp (401 без telegram_id — ок), банк подарков (воркер теперь запущен), бот-команды /promos, /del_promo, /digest.
3. **Тесты денежных сценариев** (рефералка, промокоды): двойная активация, истёкший код, гонки запросов.
4. **Provably-fair** — только после решения показать честные реальные шансы.

## С чего Muse Ember должна начать работу

1. Прочитать `PROJECT_CONTEXT.md` (это файл), затем ключевые файлы: `backend/main.py` (lifespan), `backend/wallet.py` (промокоды, рефералка), `backend/analytics.py`, `backend/daily_digest.py`, `backend/admin.py`.
2. Закоммитить и запушить правку в `backend/main.py` (строка 68: `gift_vault.start_worker()` → `await gift_vault.start_worker()`).
3. Проверить прод через health endpoint; проверить бот-команды `/promos`, `/del_promo КОД`, `/digest`.
4. Затем приоритетные задачи: тесты рефералки/промокодов, потом provably-fair (с честным отображением реального шанса).

---

## Обновление 2026-12-15 (Muse Ember, коммиты после e3c4ca4)

Состояние на момент этого дополнения — всё в `main`, запушено, Railway деплоит сам:

- `10a1a24` — `await gift_vault.start_worker()` (фикс из п.13 выше, закрыт).
- Банк подарков: найден и исправлен краш `json.dumps(owned)` на Telethon-объекте `saved` в `_normalize_owned_gift` (`c79b8fd`) — из-за него `vault_gifts` в проде был пуст, а админка висела на «Загружаем…». После фикса синк работает (25 строк).
- Предметы из очереди вывода нельзя тратить в апгрейде/продаже/крафте: `gift_vault.locked_inventory_ids()` + гарды; `_deliver` сам отменяет заявку, если предмет исчез из инвентаря (`4d5eafd`).
- Отмена вывода игроком: `POST /api/inventory/withdrawals/{id}/cancel`, кнопка в профиле (`ca71e18`).
- Алерты админам в бота (`45b7c87`): мёртвая сессия userbot, зависшая очередь >30 мин, всплеск failed ≥5/час, пустой сток при живой очереди, низкий баланс Stars банка (`VAULT_LOW_STARS_THRESHOLD`, default 100). Троттлинг 1/час на тип, получатели `DIGEST_CHAT_IDS`.
- Промокоды из админ-панели: `GET/POST /api/admin/promos`, `DELETE /api/admin/promos/{code}` + секция в AdminModal (`eb73d5c`).
- Уведомления игрокам в DM (`1b3e1a9`): депозит зачислен, реферальный бонус, соперник присоединился к битве. Хелпер `telegram_bot.notify_user` (глотает ошибки).
- Приветствие на `/start` (`34595e4`): текст + кнопка WebApp (`WEBAPP_URL` env или первый http CORS origin), персональное обращение, реферальная строка.
- Баланс Stars банка в админке: `bank_stars_balance` в `vault_status` (`ffe1265`).
- Дейлик-стрик был сделан (`1d96cf7`) и **полностью удалён** по решению владельца (`b44dd47`). Не возвращать без запроса. Колонки `streak_*`/`last_daily_date` в проде остались пустыми (безвредно).
- Автовывод в минах и ракете: пресеты ×1.5–×10 и свой множитель, клиентский (`2b03871`).
- Ракета: фоновый тикер фаз каждые 250 мс (`start_rocket_ticker`, запуск в lifespan) + кламп экспоненты в `_rocket_multiplier` (`4480e06`, иначе застрявший раунд ронял `OverflowError` и все запросы 500). Клиентский рассинхрон часов со знаком был ошибкой — возвращён якорь «server elapsed + локальное время с ответа», сглаживание по времени (`230f3db`).
- Апгрейд: пресеты цели ×2/×3/×5/×10/×25 и свой % шанса, цель пересчитывается при смене ставки (`3633789`). Ставка — **только подарки или только баланс**: бэкенд отклоняет смесь 400, фронт — переключатель режима (`eef9d3d`).
- Миграция `_migrate_upgrades`: `from_gift_id DROP NOT NULL` — в проде колонка была NOT NULL от старой схемы, баланс-апгрейд падал с NotNullViolation (`982dfe6`).
- Новые кейсы (`3372f00`): Плюшевый 2.5, Сладкий 3, Всё или ничего 10 (96.96% «Ничего», джекпот Plush Pepe ×700, RTP ~40%), Цветочный 15, Океан 18, Джунгли 20, Крипто 45, Император 500. RTP остальных ~65% (дешёвые ~90% до глобального фактора, как у «Старта»). Веса суммируются в 10000, RTP проверяется скриптом по `cases_data.CASES`.
- Health: `version` (из `RAILWAY_GIT_COMMIT_SHA`), `worker` (жив ли воркер + возраст последнего прохода), `last_sync_seconds_ago` (`f73935e`).
- Фронт: модалки ленивые, TonConnect-провайдер перенесён внутрь DepositModal — стартовый бандл 752→240 КБ (`aebfd2b`). Зимний снегопад `ui/Snowfall.tsx` z-index 40 (`9743a72`).
- Sentry опционален: `_init_sentry()` в `main.py`, работает только при `SENTRY_DSN` (`5a12b19`).
- Поиск/сортировка в инвентаре профиля (`08ed802`), рематч битв `POST /battles/{id}/rematch` + кнопка (`14d2020`).
- Тесты: `backend/tests/` — gift_vault (резерв/отмена/locked/алерты/воркер), wallet money (рефералка/промо-парсер/приветствие), admin promos, rocket timing, upgrade balance guard, battle rematch. Всего 72 теста. Конфиг `backend/pytest.ini` (`asyncio_mode=auto`). Локально нужен venv: `backend/.venv` уже создан (Python 3.15 + requirements + pytest-asyncio), запуск `.\.venv\Scripts\python.exe -m pytest` из `backend/`. На свежей SQLite `init_db` падает на дубле индекса `ix_inventory_user_id` (колонка index=True + явный Index) — прод на Postgres это не затрагивает, таблицы там давно созданы.
- CI (`.github/workflows/ci.yml`): backend compileall+pytest, frontend pnpm tsc+build. Падал из-за сентинела `0.0` в троттлинге алертов: на свежем CI-раннере `time.monotonic() < 3600`, и «никогда не отправляли» считалось «только что отправляли» — починено (`b1a79d2`), CI снова зелёный. В воркфлоу оставлена диагностика: падения pytest зеркалятся в аннотации (`::error::`), которые видны через API без логина в UI.
- Сессия userbot в проде **отозвана повторно** (`AuthKeyDuplicatedError` в логах 2026-12-15): при передеплое старый и новый контейнеры одновременно используют одну сессию с разных IP. Миграцию на Telegram Business владелец **отклонил** («бизнес не делай»). Смягчение: воркер банка стартует с задержкой 60 сек (`VAULT_WORKER_START_DELAY_SECONDS`, `bb5d5ab`) — новый контейнер не коннектится, пока старый не умер. Плюс держать реплик = 1 и деплоить пачками. Перевыпуск сессии: `backend/.venv\Scripts\python.exe userbot_login.py` → новая строка в Railway `TELEGRAM_USER_SESSION`, использовать только одним процессом.
- Provably-fair: владелец подтвердил — **не делаем**, пока что.

Открытые хвосты: перевыпустить сессию userbot (руками владельца, строка только в Railway); дозадать env `WEBAPP_URL`/`SENTRY_DSN` по желанию; `PROJECT_CONTEXT.md` закоммичен этим дополнением.
