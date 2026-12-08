# LOCAL-TEXT-LLAMACPP-001 — OpenAI-compatible граница локального llama.cpp

## Назначение пакета

Школьный ИИ-сервер держит модель Qwen 35B XL под llama.cpp с
OpenAI-совместимым API (`/v1/models`, `/v1/chat/completions`). В backend уже
есть адаптеры Ollama (локальный чат) и OpenRouter (облако); OpenAI-
совместимой границы для локального llama.cpp нет, поэтому модель нельзя
предложить controlled-путём без риска для существующих провайдеров.

Пакет добавляет **только** import-safe HTTP-границу с mock-проверками.
Чат-роутинг, биллинг, egress и конфигурация не изменяются — подключение
модели к `/chat` будет отдельным срезом поверх этой границы.

Task Contract: [`tasks/LOCAL-TEXT-LLAMACPP-001.toml`](../../tasks/LOCAL-TEXT-LLAMACPP-001.toml).

## Изменения

1. `backend/app/integrations/llama_cpp.py` (новый модуль, по образцу `ollama.py`):
   - `llama_cpp_base_url` — origin из `LLAMA_CPP_BASE_URL`, по умолчанию
     loopback `http://127.0.0.1:8080`; никаких новых конфигурационных файлов.
   - `parse_llama_cpp_models` / `fetch_llama_cpp_models_status` — каталог
     `GET /v1/models` в форме OpenAI `data[]`; неизвестные ключи отбрасываются,
     строки ограничены `MAX_CATALOG_MODELS`, размер — `MAX_CATALOG_BYTES`;
     любой сбой деградирует к `{"ok": False, ..., "error": <тип>}` без деталей.
   - `request_llama_cpp_chat_message` — буферизованный
     `POST /v1/chat/completions`; `stream` принудительно `False`; HTTP-ошибка
     — только статус-код, тело ответа никогда не раскрывается.
   - `stream_llama_cpp_chat_message` — SSE-поток того же эндпоинта; `stream`
     принудительно `True`; выдаются только текстовые инкременты
     `choices[0].delta.content`; обязательное завершение `data: [DONE]`;
     лимиты байтов/фрагментов; повреждённый фрагмент, чужой Content-Type и
     отсутствие `[DONE]` — ошибка без раскрытия содержимого.
2. `backend/app/integrations/__init__.py` — только экспорт новых символов.

Модуль ниоткуда не импортируется приложением: ни роуты, ни сервисы, ни
`backend/main.py` его не используют (проверяется scope enforce).

## Проверки (локально, mock-loopback, без реальных серверов и ключей)

- `python -m pytest backend/test_integrations_llama_cpp_module.py -q` —
  27 passed: каталог (позитив + границы + деградации), буферизованный чат
  (позитив, ошибки статуса без утечки тела, битые payload, лимиты),
  SSE-стрим (инкременты, `[DONE]`, битые фрагменты, лимиты, Content-Type).
- `python -m pytest backend/test_integrations_ollama_module.py -q` — 21 passed
  (регрессия смежного адаптера; два теста зависят от переменной окружения
  `OLLAMA_KEEP_ALIVE`, вне этой зависимости проходят на base тоже).
- `tools/agent.ps1 verify` (scope enforce) и `tools/file_hygiene` — см. отчёт.

## Live-проверка (отдельное действие, не выполнено пакетом)

Реальный llama.cpp школьного сервера не опрашивался. Когда появится
авторизованный изолированный тестовый доступ, минимальная проверка:
`GET {LLAMA_CPP_BASE_URL}/v1/models` возвращает каталог с моделью школы и
один короткой буферизованный `/v1/chat/completions` запрос даёт текст.
До этого момента пакет остаётся VERIFIED только на уровне unit/contract.

## Границы

- Не деплоится и ничего не перезапускает.
- Не меняет egress/guard/compose/production; базовый URL по умолчанию loopback.
- Не дублирует и не правит ветви Polza (#284/#286/#288/#290).
- Реальный инференс и пайденые провайдеры не использовались.