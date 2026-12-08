# COMFY-NATIVE-COMPAT-001 — native-совместимость закрытого ComfyUI-маршрута

## Назначение пакета

Тестовый сайт `izo-test.asa-lab.ru` и школьный ИИ-сервер (RTX3060) уже прошли
закрытый маршрут: proxy-задача дала PNG (issue #285, job
`19347ffe-5406-4bcc-9550-d3184177180d`). Но школьный ComfyUI — **native**:
он не реализует legacy-маршруты кастомного узла FluxKleinOneNode
(`/flux_klein/models`, `/flux_klein/config`, `/flux_klein/workflow_t2i`),
а в истории отдаёт дополнительную metadata в записи изображения. Тестовая
конфигурация на стенде это обходила вручную; этот пакет закрепляет
совместимость в исходниках без ослабления default-deny.

Task Contract: [`tasks/COMFY-NATIVE-COMPAT-001.toml`](../../tasks/COMFY-NATIVE-COMPAT-001.toml).

## Изменения

1. `ops/docker/dev/comfyui_proxy.py`
   - Legacy-каталожные маршруты при **404 от upstream** получают
     source-owned fallback: фиксированный одобренный каталог
     (`flux-2-klein-4b-fp8` / `qwen_3_4b` / `flux2-vae`, `loras: []`),
     пустой config и фиксированный T2I-шаблон из одобренного GRAPH.
   - Fallback публикуется только после подтверждения через
     `/object_info` upstream всех обязательных native-узлов T2I-топологии
     **и точного наличия каждого одобренного файла модели/энкодера/VAE в
     input-enum своего loader'а** (`unet_name`/`clip_name`/`vae_name`, форма
     `[choices, properties]`); отсутствие узла, отсутствие/некорректность
     enum или отсутствие одобренного файла — `502
     COMFY_NATIVE_UNSUPPORTED` (default deny сохраняется). Это parity с
     asset-aware staging runtime: каталог не рекламирует файл, которого
     upstream не имеет.
   - Любой не-404 ответ upstream на legacy-маршрутах оставляет прежнее
     поведение `502 COMFY_UPSTREAM_STATUS`; новые маршруты не добавлены.
   - Запись изображения в `/history/{id}` допускает дополнительные metadata-
     ключи native ComfyUI: в ответ уходят только проверенные
     `filename/subfolder/type`, metadata отбрасывается и не раскрывается.
   - Ограничения имени файла, подпапки/неймспейса, типа `output`, одного
     изображения, топологии POST `/prompt`, `client_id` и неймспейса не
     изменены.
2. `backend/app/integrations/comfyui_client.py`
   - `comfyui_flux_klein_available` принимает полный набор native-узлов
     T2I-топологии (`NATIVE_T2I_NODES`) как альтернативу FluxKleinOneNode;
     неполный набор по-прежнему `False`, контракт non-raising сохранён.

## Проверки (локальные, без GPU/провайдеров/секретов)

- `python -m pytest tools/test_comfyui_native_compat.py tools/test_comfyui_proxy_policy.py -q` — PASS
  (107 кейсов, включая asset-контракт: red-before/green-after на 777d278).
- `python -m pytest backend/test_integrations_comfyui_client.py -q` — PASS.
- `tools/agent.ps1 verify` (scope enforce) — см. отчёт пакета.

## Приёмка Studio на izo-test.asa-lab.ru (действие владельца)

Proxy-PNG сам по себе не приёмка. Быстрый точный сценарий «Текст →
Изображение» в существующей Studio:

1. Войти авторизованной учётной записью тестовой копии (админ-логин
   владельца тестового стенна; пароль агенту не передаётся и не нужен).
2. Открыть Studio → режим «Текст → Изображение», модель «ИЗО Base»
   (каталог `/api/models` должен показывать `ok=true`).
3. Задать короткий промпт, разрешение 1024×1024 (или меньше), шаги 4,
   нажать Create.
4. Дождаться статуса Job `completed` (без облачного провайдера: маршрут
   идёт только через закрытый proxy на 192.168.1.112:8188).
5. Открыть Галерею: тот же Job и то же изображение (тот же PNG, что вернул
   ComfyUI) должны присутствовать в галерее этого пользователя.
6. Зафиксировать: модель в карточке Job — локальная; в логах backend нет
   вызова OpenRouter для этой задачи.

Если тестовый логин отсутствует, минимальное действие владельца: создать
одну обычную учётную запись на тестовой копии штатной регистрацией/админ-
инструментом и выполнить шаги 2–6; никаких паролей, ключей или
изменений production это не требует.

## Границы

- Пакет не деплоит и не перезапускает тестовый стенд; перенос изменения на
  стенд — отдельное owner-разрешение (release-ops).
- Пакет не расширяет топологию на edit/inpaint/outpaint/faceswap и не
  трогает guard/compose/network-конфигурацию.
- Пайденые/долгие реальные инференс-запросы не выполняются.