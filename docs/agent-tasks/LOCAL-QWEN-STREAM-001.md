# LOCAL-QWEN-STREAM-001 — инкрементальный видимый стриминг локального Qwen

Task Contract: [`tasks/LOCAL-QWEN-STREAM-001.toml`](../../tasks/LOCAL-QWEN-STREAM-001.toml).

Зависимый кандидат: содержит cherry-pick-наследие #292 (`7127dad`) и #293
(`e22a31b`) byte-identical; мержить строго после обоих PR и только с
review/CI. npm audit (#290) блокирует мержи отдельно и здесь не повторялся.

## Назначение пакета

После #293 локальная модель `llama:<id>` отвечает в обычном чате, но целиком:
роутер собирает все SSE-части апстрима в один JSON, а desktop-чат показывает
готовый ответ разом. Пакет делает ответ видимым по частям: отдельный
llama-only эндпоинт `POST /api/phone/chat/stream` отдаёт собственный SSE-поток
(`delta`/`done`/`error`), а desktop-чат рендерит текст инкрементально.
JSON-поведение Ollama/OpenRouter не изменено; generic-прокси нет — назначение
апстрима по-прежнему фиксировано окружением (`LLAMA_CPP_BASE_URL`), opt-in по
`LLAMA_CPP_CHAT_ENABLED`, ни ключей, ни произвольных адресов из запроса.

## Изменения

1. `backend/app/api/routers/phone_chat.py` (+198 строк, только добавления):
   - `POST /api/phone/chat/stream`: не-llama модель, выключенный транспорт и
     модель вне живого `/v1/models` → 400 до `lifecycle.begin`; принудительный
     инструмент → 400; чужой/несуществующий трэд — существующие 404/409.
   - События: `event: delta` на каждую не-пустую часть апстрима; терминальный
     `event: done` с сохранённым ответом — только после успешного
     `lifecycle.complete` (ответ и результат replay надёжно записаны);
     `event: error` + `lifecycle.fail` при пустом ответе, role-only+[DONE],
     преждевременном EOF, ошибке апстрима; обрыв соединения клиента →
     `lifecycle.fail(499, client_abort)` в finally-ветке отмены.
   - Повторный `requestId`: один `done` с идентичным сохранённым ответом,
     вторая инференция не запускается; конфликт fingerprint — 409.
   - Хелперы `_sse_frame`/`_single_event`/`_stream_response`; ветви JSON-чата,
     каталог и dispatch #293 не тронуты.
2. `frontend/src/phone/features/chat/api.ts`: `streamChatMessage()` — fetch +
   ReadableStream-разбор собственных SSE-кадров, колбэк `onDelta`, `error` →
   `PhoneTransportError`; `credentials: 'include'`, тот же requestId-контракт.
3. `frontend/src/desktopChat/DesktopChatWorkspace.tsx`: одна ветка в `submit()`
   для `modelId.startsWith('llama:')` — pending-сообщение дополняется дельтами
   на месте, после `done` заменяется сохранённым ответом; рендер pending:
   пустой → индикатор «печатает», непустой → накопленный текст (единственное
   изменение общего рендера, регрессия подтверждена).
4. Тесты и harness:
   - `backend/test_phone_chat_stream.py` (12 кейсов): реальный uvicorn на
     loopback (TestClient буферизует тело и ломает тайминги), фикстур с двумя
     частями и задержкой; порядок/тайминг delta-before-terminal, replay без
     второй инференции, 409, 400-отказы до claim (ноль chat-вызовов, пустые
     ledger/messages), 401 без вызовов, empty/role/EOF/error → `error` +
     `failed` + ноль списаний; платные коллбэки-счётчики не дёргаются.
   - `backend/test_phone_chat_stream_support.py`: локальный harness (реальный
     роутер + lifecycle + temp SQLite + фикстур-апстрим с задержкой + stub
     auth-эндпоинты) — только для браузерного сценария, не деплоится.
   - `frontend/e2e-desktop-chat-stream.mjs`: Playwright chromium, изолированная
     аутентифицированная desktop-сессия, реальный vite dev + реальный
     `/api`-прокси на harness.

## Проверки (локально; loopback, без реальных серверов/ключей/платных вызовов)

- `python -m pytest test_phone_chat_stream.py -q` — 12 passed: первая часть
  замечена до второй с замеренной задержкой, `done` после persistence; идентичный
  текст в истории ровно один раз; replay = один `done`, `chat_calls == 1`.
- Регрессия: `pytest test_phone_chat_idempotency.py
  test_phone_chat_model_catalog.py test_phone_chat_tools.py
  test_integrations_ollama_module.py test_integrations_llama_cpp_module.py
  test_phone_chat_llama_cpp.py -q` — 112 passed.
- Браузерная приёмка `node e2e-desktop-chat-stream.mjs` — 2/2 прогона
  `STREAM_E2E_OK ... EXIT=0` (~11 с): первая часть видима в DOM до второй и до
  терминала; после reload сохранённый ответ ровно один раз; обрыв второго
  сообщения посреди стрима оставил `failed` без завершённой записи; ровно 2
  апстрим-вызова, ноль page errors. Область видимости: изолированный браузер +
  фикстур-апстрим — НЕ реальный reverse proxy и НЕ школьный Qwen.
- Регрессия существующей приёмки: `npm run build` (с локальной
  `FRONTEND_BUILD_LABEL`) + `E2E_BASE_URL=http://localhost:4178 node
  e2e-desktop-chat.mjs` — `DESKTOP_CHAT_E2E_OK` EXIT=0; `tsc --noEmit` — 0.
- `tools/agent.ps1 verify`, `tools/file_hygiene` — см. отчёт пакета.

## Границы

- Не деплоится; ничего не перезапускает; сеть/egress/guard не меняются.
- Ollama/OpenRouter идут прежним JSON-путём; платные вызовы — ноль; стоимость
  и дневные лимиты локального пути не менялись (0 токенов, `free`).
- Реальный llama.cpp школьного сервера, реальный прокси и деплой — отдельные
  действия владельца; из GitHub состояние развёртывания не выводится.