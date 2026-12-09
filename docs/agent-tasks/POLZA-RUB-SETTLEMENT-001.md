# POLZA-RUB-SETTLEMENT-001 — RUB-стоимость запроса Polza AI без списаний

Task Contract: [`tasks/POLZA-RUB-SETTLEMENT-001.toml`](../../tasks/POLZA-RUB-SETTLEMENT-001.toml).

**База (provisional):** зависимости уже в main — #284 POLZA-TRANSPORT-001
(A+B) смёрджен, каталог #295 POLZA-CATALOG-RUB-001 — точный head `3e2ec5b`,
на котором стоит этот стек. Пакет **не продвигается, пока `3e2ec5b` не
станет принятым main**; после его мержа — merge фактического main и
перерегистрация baseSha (единственная строка) перед promotion.
Исходная head-ветка #296 `fe7c34d` сохранена merge-предком
(fast-forward-совместима); её pre-B транспорт **не переносится**. Ветки
#286/#288/#290/#292/#293/#294 не затрагиваются.

## Что уже существовало (сверка, без дублирования)

- main: `chat_billing.py` — OpenRouter USD-механика (quote/reservation/
  settlement, курс USD→RUB). Изолированного Polza RUB-расчёта в продукте нет.
- main (#284): `extract_polza_actual_cost_rub` — парсинг фактической
  стоимости (`cost_rub`/алиас `cost`), но расчёта по токенам и маркировки
  estimate нет.
- main (#295): нормализация каталога (верифицированные RUB-цены за 1М
  токенов, кеш read/write) — готовый источник цен для оценки.
- Документация polza-ai/docs `gaidy/chat-completions.mdx`: usage содержит
  только `prompt_tokens`, `completion_tokens`, `total_tokens`, `cost_rub`,
  `cost`. **Токенных счётчиков кеша в usage не задокументировано** — их
  учёт выдумывать нельзя.

## Изменение (один production-файл, чистая функция)

`backend/app/integrations/polza.py`: `polza_request_cost_rub(*, usage,
catalog_row=None) -> dict` — чистая, офлайн, без I/O и побочных эффектов:

- **actual**: `usage.cost_rub` приоритетна как фактическая стоимость; явный
  ноль валиден; алиас `cost` совместим с #284. Actual перекрывает любую
  оценку по токенам.
- **fail closed**: невалидная/конфликтующая стоимость → `status: unknown`,
  `reason: actual_invalid`, оценка поверх неоднозначного ответа не строится
  (никакого retry/fallback/второго запроса).
- **estimate**: без фактической стоимости только верифицированная RUB-цена
  из строки каталога (#295, `pricingVerified` + `currency: RUB`) даёт точный
  Decimal-расчёт по документированным `prompt_tokens`/`completion_tokens`
  (RUB за 1М токенов, деление на 10^6). Оценка помечена `status: estimate`,
  `charged: False` — никогда не списание; `basis` фиксирует токены и цены.
- **кеш не ноль**: счётчиков кеш-токенов в usage нет, поэтому стоимость
  кеша reported как `cacheCostIncluded: False` (не включена), а не
  вычисляется из неизвестных тарифов как ноль.
- Отсутствующие/невалидные входы → `unknown` с причиной
  (`usage_invalid`, `price_unverified`, `usage_tokens_missing`); неизвестное
  никогда не становится фактическим нулём; отрицательные, булевы,
  нецелые и строковые счётчики токенов отвергаются.
- Валюта везде явная `RUB`; курс нигде не выдумывается; ledger, тарифы и
  OpenRouter не трогаются.

## Проверки (локально, офлайн)

- `python -m pytest test_polza_rub_settlement.py test_polza_catalog_rub.py
  test_integrations_polza_module.py test_polza_client_response_bound.py -q`
  — **51 passed**: 12 новых кейсов
  (документированный пример usage 25/20/45 + cost_rub 0.15; валидный ноль;
  алиас; приоритет над estimate; точная оценка 0.0006375 и 0.01875 RUB;
  end-to-end из нормализованной строки; fail closed без fallback; неизвестный
  кеш ≠ ноль; невалиды токенов; отсутствие цены; явный RUB и `charged=False`
  во всех исходах) + 39 перенесённых тестов #284/#295 без изменений.
- `tools/agent.ps1 verify`, `tools/file_hygiene` — см. отчёт пакета.

## Что остаётся до обычного чата (одна связка, вне этого пакета)

Подключение Polza в чат — отдельный будущий пакет (lane B из #283,
POLZA-CHAT-BILLING): диспетчер провайдера до network call, quote/reservation
и settlement на основе этой функции в существующем lifecycle, тарифы/
публикация и browser-приёмка. Эта функция — узкая точка расширения для него;
лиджем/списаниями она не является и никуда не записывает.