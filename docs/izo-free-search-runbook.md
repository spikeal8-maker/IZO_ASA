# ИЗО: бесплатный поиск ASA — изолированный sidecar `izo-search`

Пакет [IZO-ASA-SEARCH-SIDECAR-001](../tasks/IZO-ASA-SEARCH-SIDECAR-001.toml)
переносит проверенный бесплатный поиск ASA Lab в ИЗО как отдельный опциональный
sidecar: основа поиска без платных провайдеров, независимая от Qwen и
OpenRouter. Код готов, но **не развернут**: запуск на хосте — отдельная
разрешённая владельцем операция. Платные запросы не выполняются и не
предполагаются.

## Донор, ревизия и владение

- Донор: `spikeal8-maker/asa-lab`, коммит
  `0d79d0eca005443ee4e5e627d9b6606ba97564ca`, каталог `infra/search/`.
  Пять файлов импортированы байт-в-байт и сверены через GitHub contents API
  (blob SHA = SHA импортированных байт):

  | Файл | Git blob SHA |
  | --- | --- |
  | [Dockerfile](../infra/search/Dockerfile) | `61c61c25ed802175fa867999f2fd668d22af467f` |
  | [settings.json](../infra/search/settings.json) | `bfdbbede65c0c21b00750072f74b3045b4da4c19` |
  | [start.py](../infra/search/start.py) | `05e78eccf58bd8a8fbd7473573dc0033669e4776` |
  | [asa_search_app.py](../infra/search/asa_search_app.py) | `df68e8d6d953634052428ddc302def6e5b5012c2` |
  | [LICENSE](../infra/search/LICENSE) | `dba13ed2ddf783ee8118c6a581dbf75305f816a3` |

- Апстрим: SearXNG `2026.10.25-54ca1d9cf`, закреплён по digest
  `sha256:23482d8ecf7ddf66029479468ea04c1bb11d2b65785a17a7e629e2ffd13296ca`;
  upstream-коммит `54ca1d9cfb08674f66261d7f351b063558dfcc62` записан в OCI
  метках образа. Это тот же дизайн, что уже работает в ASA, а не новый движок
  и не скрейпинг.
- Лицензия: AGPL-3.0-or-later, полный текст — [LICENSE](../infra/search/LICENSE).
  Атрибуция сохранена; сервис не выдаётся за продукт SearXNG, Bing,
  DuckDuckGo или Wikimedia. Владение исходниками `infra/search/` в ИЗО —
  пакет IZO-ASA-SEARCH-SIDECAR-001; любое изменение донорских байт — отдельный
  пакет с явным решением владельца и повторной сверкой SHA.
- Проверка байт-идентичности закреплена тестом
  [test_izo_search_sidecar.py](../backend/test_izo_search_sidecar.py).

## Что внутри

- Закрытый список бесплатных движков: Bing, DuckDuckGo, Wikipedia и картинки
  Bing/DuckDuckGo. Платные API не подключаются, ключи провайдеров и учётные
  записи не нужны.
- Русский язык (`ru-RU`) и SafeSearch=2 по умолчанию; только формат JSON;
  autocomplete, внешний image proxy, метрики, все плагины и HTTP access log
  отключены; запросы и секреты не логируются.
- Блокировки, CAPTCHA и лимиты внешних поисковиков не обходятся. Бесплатный
  метапоиск не имеет SLA: `healthy` доказывает только локальную живость, а не
  успешный поиск во внешнем интернете; пустой успешный JSON не объявляется
  качественным ответом.

## Изоляция и границы

- [compose.izo-search.yml](../ops/docker/dev/compose.izo-search.yml) —
  отдельный файл, никогда не включается в живой `compose.yml`; стартует только
  с явным профилем `izo-search` (по умолчанию выключен).
- Своя приватная Docker-сеть `izo-search-egress`; никаких host-портов
  (`ports`/`expose` отсутствуют), нет подключения к живой сети ASA или к
  production-сетям ИЗО. Связка приложения ИЗО через сузившийся приватный
  маршрут — следующий отдельный пакет.
- Нет томов: никаких БД, медиа, загруженного контента, секретов или учётных
  данных ИЗО. Единственная запись — tmpfs `/tmp` для эфемерных настроек.
- Сборка образа не входит в Compose: корневой `.dockerignore` этого репозитория
  пропускает только `backend/`, поэтому донорский Dockerfile собирается
  однократной командой из минимального staging-контекста (см. ниже), а Compose
  использует готовый локальный образ с `pull_policy: never`.

## Секрет

`ASA_SEARCH_SECRET` — локальный ключ подписи SearXNG (64 hex-символа), **не
ключ платного API**. Оператор генерирует его однократно для ИЗО в
закрытом env-файле хоста (вне Git); в репозитории есть только плейсхолдер
`${ASA_SEARCH_SECRET:?...}`. Живые токены в файлах, тестах и логах запрещены.
`start.py` проверяет формат, пишет настройки с правами 0600 в tmpfs и удаляет
секрет из окружения до запуска движков; невалидное значение — остановка с
кодом 78 без секретов в выводе. Ротация — отдельное действие владельца.
Значение ИЗО не должно совпадать с ключом установки ASA.

## Усиление и лимиты

| Параметр | Значение |
| --- | --- |
| Пользователь | `977:977` (nonroot, как в донорском образе) |
| Файловая система | `read_only: true` + tmpfs `/tmp` (64m, mode 1777) |
| Возможности | `cap_drop: [ALL]`, `no-new-privileges:true` |
| Ресурсы | 1 CPU, лимит 512 MiB, резерв 128 MiB, 128 pids |
| Сеть | только `izo-search-egress`, без опубликованных портов |

Это изоляционные ограничения, а не доказательство пропускной способности.

## Сборка и запуск (отдельно разрешённая операция)

Докер-хост: Docker Linux/amd64 (включая Docker Desktop/WSL2 на Windows); для
других архитектур готовность не заявлена. Однократная сборка образа из
корня checkout ИЗО (минимальный staging-контекст обходит корневой
`.dockerignore`, не изменяя репозиторий):

```bash
stage=$(mktemp -d) && mkdir -p "$stage/infra" && cp -r infra/search "$stage/infra/search"
docker build -t "$IZO_SEARCH_IMAGE" \
  --build-arg ASA_BUILD_REVISION=0d79d0eca005443ee4e5e627d9b6606ba97564ca \
  -f "$stage/infra/search/Dockerfile" "$stage"
rm -rf "$stage"
```

Сборка один раз тянет закреплённый публичный базовый образ с docker.io;
это не платный API. Во время работы контейнеру нужен только исходящий HTTPS
к пяти бесплатным движкам.

Запуск и проверка конфигурации (переменные задаются в закрытом env-файле
вместе с `ASA_SEARCH_SECRET`; в репозитории их нет):

```bash
docker compose -f ops/docker/dev/compose.izo-search.yml config -q
docker compose -f ops/docker/dev/compose.izo-search.yml --profile izo-search up -d --wait
docker compose -f ops/docker/dev/compose.izo-search.yml --profile izo-search ps
```

Доступность — только из контейнеров сети `izo-search-egress` по адресу
`http://search:8080` (сервис `search`, порт 8080 внутри сети). Снаружи
хоста и из других сетей sidecar недостижим; публикация маршрута — предмет
отдельного пакета. Остановка: `docker compose ... --profile izo-search down`;
данных для сохранения нет.

## Проверки пакета

```text
python -m pytest backend/test_izo_search_sidecar.py
python -m tools.file_hygiene --base <BASE_40HEX> --head <HEAD_40HEX>
```

Тесты детерминированы и офлайн: сверяют blob SHA донора, закрытый список
движков, приватность настроек, nonroot/pin в Dockerfile, контракт секрета
`start.py` и все ограничения Compose. Они не заменяют изолированную
контейнерную приёмку (health и фактически зарегистрированные движки), которую
выполняют отдельно в разрешённой среде.

## Откат

Откат — удаление файлов пакета (`infra/search/`,
`compose.izo-search.yml`, тест, этот runbook): активное приложение ИЗО и его
данные не изменялись и не изменяются.

## Ссылки

- [Донорский коммит ASA Lab](https://github.com/spikeal8-maker/asa-lab/tree/0d79d0eca005443ee4e5e627d9b6606ba97564ca)
- [Upstream SearXNG (pinned commit)](https://github.com/searxng/searxng/tree/54ca1d9cfb08674f66261d7f351b063558dfcc62)
- [Официальная установка SearXNG](https://docs.searxng.org/admin/installation-docker.html) · [Search API](https://docs.searxng.org/dev/search_api.html)
Docker base image declares two implicit volumes at `/etc/searxng` and
`/var/cache/searxng`. The Compose profile replaces both with private bounded
tmpfs mounts (UID 977) so no anonymous persistent volumes are created.
