# POLZA-CATALOG-RUB-001 — нормализация RUB-каталога Polza по фактической схеме

Task Contract: [`tasks/POLZA-CATALOG-RUB-001.toml`](../../tasks/POLZA-CATALOG-RUB-001.toml).

**Жёсткая зависимость:** пакет содержит cherry-pick единственного коммита
#284 POLZA-TRANSPORT-001 (`8bae566`, ветка `agent/polza-transport-001`, не
слита) byte-identical как зависимый кандидат. Мержить только после #284 и
только с review/CI. Ветки #286/#288/#290/#292/#293/#294 не затрагиваются.

## Установленная схема (факты, не догадки)

Из официальной документации polza-ai/docs (локально не живёт; источники —
`gaidy/models.mdx`, `api-reference/models/list.mdx`,
`api-reference/models/catalog.mdx`, состояние на дату пакета):

- Фактический ответ `GET /v1/models` (JSON-примеры в документации): цены
  лежат в **`top_provider.pricing`** — `prompt_per_million` /
  `completion_per_million` строками, **RUB за 1М токенов**,
  `currency: "RUB"`; `context_length` и `max_completion_tokens` — внутри
  `top_provider`.
- Разделение кеша **задокументировано**: `input_cache_read_per_million` /
  `input_cache_write_per_million` (RUB за 1М токенов) наряду с
  `internal_reasoning_per_million`, `image_input_per_million`,
  `per_request` и другими.
- Сводная таблица в `api-reference/models/list.mdx` показывает упрощённые
  поля `prompt`/`completion`/`input_cache_read`/`input_cache_write` «в рублях
  за токен» без JSON-примера и без вложенности — противоречит явным примерам;
  канон accepted по явным примерам (`top_provider.pricing.*_per_million`).
  Единичные поля `prompt`/`completion` (за токен) документированы только в
  этой таблице и в примерах отсутствуют → не нормализуются, чтобы не
  выдумывать единицы.
- Верхний уровень `pricing` в фактических примерах документации не встречается;
  он существует только в фикстурах #284 → сохранён как явный fallback.

## Изменения (только недостающая нормализация, без второго клиента)

`backend/app/integrations/polza.py` (единственный production-файл):

- `_selected_rub_pricing()`: выбирает единственный достоверный RUB-блок цен —
  кандидат только при явной валюте RUB/RUR и обеих валидных конечных
  неотрицательных ценах; порядок источников: `top_provider.pricing`
  (документированное место), затем верхний уровень (fallback #284). Если
  несколько блоков дают валидные, но **разные** цены — fail closed
  (`pricingVerified=False`), а не молчаливый выбор.
- `_optional_cache_prices_rub()`: документированные read/write цены кеша —
  отдельные необязательные поля `inputCacheReadPerMillionRub` /
  `inputCacheWritePerMillionRub`; отсутствие/невалидность → `null`, явный
  ноль сохраняется.
- `parse_polza_models()`: `context_length` с fallback на
  `top_provider.context_length`; строки каталога расширяются двумя
  additive-полями кеша, существующие поля и весь transport #284 не изменены.

RUB-контракт display (проверяется тестами): неизвестное никогда не становится
нулём; явный ноль сохраняется; отрицательные, не конечные (NaN/Infinity),
булевы и неверные типы отвергаются в unknown; USD-блок никогда не
представляется RUB и не «спасает» строку; transport, egress, ключи и
списания не troнуты.

## Проверки (локально, офлайн, без ключей и live-запросов)

- `python -m pytest test_polza_catalog_rub.py test_integrations_polza_module.py -q`
  — **32 passed**: 12 новых кейсов (документированные примеры gpt-4o и
  claude-sonnet-4.6 дословно, legacy fallback, конфликт fail-closed, согласие,
  USD-отказ, невалиды, явный ноль, read/write кеш, null-кеш у unpriced,
  контекст, mocked fetch без сети) + все перенесённые тесты #284 без изменений.
- `tools/agent.ps1 verify` и `tools/file_hygiene` — см. отчёт пакета.

## Границы и зависимости

- Не админка/таблицы (#286), не egress (#288), не billing/OpenRouter, не
  npm audit (#290). Live-вызовов Polza не было и тестами не разрешено.
- Поля `prompt`/`completion` «за токен» и media-SKU (image/video/audio) не
  нормализуются: единицы в единственном документе не подтверждены примерами —
  это осознанный документируемый блокер для будущего пакета, а не пробел.
- Мерж: только после #284, exact-head review/CI; деплой — отдельно.