# LOCAL-QWEN-CHAT-002 — видимый локальный Qwen-чат в обычном чате ИЗО

Пакет заменяет закрытый LOCAL-QWEN-CHAT-001: тот же срез, но манифест
-001 был зарегистрирован с заниженным LOC-бюджетом (900 против фактических
~1250 строк с учётом cherry-pick адаптера), а манифест после `start`
неизменяем by design. Состав изменений идентичен.

## Назначение пакета

После LOCAL-TEXT-LLAMACPP-001 (PR #292, head `7127dad`) в backend существует
OpenAI-совместимая граница локального llama.cpp, но её никуда не wires-ит:
модель Qwen 35B XL не видна пользователю и через неё нельзя отправить
сообщение. Пакет делает путь реальным и наблюдаемым: вошедший пользователь
видит локальную Qwen в списке моделей чата, отправляет одно сообщение,
получает собранный из SSE-потока ответ и видит тот же текст после
перезагрузки сохранённого диалога — с нулевой стоимостью и без участия
платных провайдеров.

Task Contract: [`tasks/LOCAL-QWEN-CHAT-002.toml`](../../tasks/LOCAL-QWEN-CHAT-002.toml).
Адаптер `backend/app/integrations/llama_cpp.py` и его модульные тесты
перенесены из #292 cherry-pick-ом byte-identical (зависимый кандидат, не
конкурирующая реализация; мержить после #292).

## Изменения

1. `backend/app/api/routers/phone_chat.py` (+99 строк, только добавления):
   - `_llama_cpp_chat_enabled()` — opt-in по `LLAMA_CPP_CHAT_ENABLED`;
     назначение фиксировано окружением развёртывания (`LLAMA_CPP_BASE_URL`,
     по умолчанию loopback) и никогда не берётся из запроса/заголовка/URL.
   - Каталог `GET /api/phone/chat/models`: при включённом транспорте один
     живой `fetch_llama_cpp_models_status()` добавляет для каждого `/v1/models`
     id запись `llama:<id>` с `provider: "local"`, `tokenCost: 0`,
     `tokenKind: "free"` (фронтенд уже поддерживает `provider: 'local'` —
     изменений frontend нет); сбой каталога молча опускает записи, не ломая
     эндпоинт.
   - `_resolve_phone_chat_model`: ветка `llama:` → provider `llama-cpp`,
     стоимость 0.0, kind `free`; выключенный транспорт → 400.
   - Chat handler: для `llama:`-модели точный id сверяется с одним живым
     `/v1/models` до `lifecycle.begin` (неизвестная модель → 400 без claim).
   - `phone_chat_llama_cpp()`: system prompt + ограниченная история +
     OpenAI image parts; `toolChoice != "auto"` отклоняется явно;
     `stream_llama_cpp_chat_message` собирает ответ; пустой ответ → 502;
     payload без usage. Ошибки идут в существующий 502 + `lifecycle.fail`:
     без fallback на Ollama/OpenRouter и без ложной записи «завершено».
   - `route_phone_chat`: одна dispatch-ветка + `llamaCppModel` в
     `selected_config`. Ветви local/api не изменены.
2. `backend/test_phone_chat_llama_cpp.py` (новый E2E, ≤500 строк/24 КиБ):
   детерминированный loopback-фикстур (`/v1/models` + SSE
   `/v1/chat/completions` с режимами ok/partial/error и счётчиками вызовов)
   плюс реальный роутер, реальный SQLite lifecycle/history через FastAPI
   TestClient. Платные коллбэки — счётчики, которые на этом пути не дёргаются.

## Проверки (локально, без реальных серверов, ключей и сети, кроме loopback)

Из каталога `backend/`, интерпретатор `$env:TEMP\opencode\izo-test-venv`:

- `python -m pytest test_phone_chat_llama_cpp.py test_phone_chat_idempotency.py
  test_integrations_llama_cpp_module.py -q` — 46 passed: каталог виден при
  включённом транспорте и отсутствует при выключенном (ноль вызовов);
  сквозной ответ «Привет! Я локальный Qwen 35B XL.» + идентичный текст после
  перечитывания истории; ровно один `/v1/models` и один
  `/v1/chat/completions`, `chargedTokens: 0`; 401 без вызовов; неизвестная
  модель 400 без chat-вызова и без записи в `phone_chat_requests`; partial-
  поток и 500 апстрима → 502, состояние `failed`, ни одной записи assistant,
  нулевая сумма ledger.
- Регрессия: `python -m pytest test_chat_billing.py test_database_modules.py
  test_phone_chat_history.py test_phone_chat_model_catalog.py
  test_phone_chat_tools.py test_prompt_improvement.py -q` — 109 passed.
- `tools/agent.ps1 verify` и `tools/file_hygiene` — см. отчёт пакета.

## Live-проверка (отдельное действие, НЕ выполнено пакетом)

Реальный llama.cpp школьного сервера не опрашивался; браузерные шаги,
реальный инференс и деплой — действия владельца. После авторизованного
доступа: выставить `LLAMA_CPP_CHAT_ENABLED=1` и `LLAMA_CPP_BASE_URL` в
изолированном окружении, войти в аккаунт, выбрать модель `llama:<id>` в чате,
отправить сообщение и проверить сохранение после перезагрузки.

## Границы

- Не деплоится, ничего не перезапускает; сеть/egress/guard/compose не меняются.
- Поведение Ollama/OpenRouter по умолчанию не изменено; платные вызовы — ноль.
- Ветки #291/#284/#286/#288/#290 не затрагиваются.
- Мержится только после #292 и только с review/CI.