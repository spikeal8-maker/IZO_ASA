# Обязательная проверка после замены backend основного ИЗО

`model-provider-bridge` делит сетевое пространство с контейнером backend. После замены backend он может остаться в пространстве старого контейнера: сайт открывается, но ИЗОчат и локальные изображения не работают. Для релиза только веб-интерфейса ничего не пересоздавайте, если проверка проходит.

В терминале 1Panel на хосте основного ИЗО откройте каталог Compose проекта `izo-asa-production-rehearsal`. Подставьте **полный локальный ID Docker-образа backend** (`sha256:…`) из проверенной поставки, не тег, не SHA коммита и не значение, прочитанное из текущего контейнера. Выполните блок в отдельном shell: он только читает выбранные поля Docker, не читает переменные окружения, не выводит данные контейнеров и ничего не меняет.

```bash
(
  set -eu
  project=izo-asa-production-rehearsal
  expected='sha256:ВСТАВЬТЕ_64_HEX_ИЗ_ПРОВЕРЕННОЙ_ПОСТАВКИ'
  fail() { printf '%s\n' "$1" >&2; exit 1; }
  printf '%s\n' "$expected" | grep -Eq '^sha256:[0-9a-f]{64}$' || fail EXPECTED_IMAGE_REQUIRED

  backend=$(docker compose -p "$project" -f docker-compose.yml ps --all -q backend)
  bridge=$(docker compose -p "$project" -f docker-compose.yml ps --all -q model-provider-bridge)
  for id in "$backend" "$bridge"; do
    case "$id" in ''|*[!0-9a-f]*) fail CONTAINER_MISSING_OR_AMBIGUOUS;; esac
    printf '%s\n' "$id" | grep -Eq '^[0-9a-f]{12,64}$' || fail CONTAINER_ID_INVALID
  done

  b=$(docker inspect --type container --format '{{.Id}}|{{.Image}}|{{.State.Running}}|{{index .Config.Labels "com.docker.compose.project"}}|{{index .Config.Labels "com.docker.compose.service"}}' "$backend")
  g=$(docker inspect --type container --format '{{.Id}}|{{.HostConfig.NetworkMode}}|{{.State.Running}}|{{index .Config.Labels "com.docker.compose.project"}}|{{index .Config.Labels "com.docker.compose.service"}}' "$bridge")
  backend_id="${b%%|*}"
  bridge_id="${g%%|*}"
  for id in "$backend_id" "$bridge_id"; do
    printf '%s\n' "$id" | grep -Eq '^[0-9a-f]{64}$' || fail CONTAINER_ID_INVALID
  done
  [ "$b" = "$backend_id|$expected|true|$project|backend" ] || fail BACKEND_IDENTITY_OR_IMAGE_MISMATCH
  case "$g" in
    "$bridge_id|container:$backend_id|true|$project|model-provider-bridge") ;;
    "$bridge_id|container:"*"|true|$project|model-provider-bridge") fail STALE_BRIDGE_NAMESPACE ;;
    *) fail BRIDGE_IDENTITY_OR_STATE_MISMATCH ;;
  esac
  printf '%s\n' IZO_BRIDGE_ACCEPTANCE_METADATA_OK
)
```

- При `STALE_BRIDGE_NAMESPACE` не отмечайте запуск принятым. После сверки действующей конфигурации (`network_mode: service:backend`, прежний образ и монтирования bridge), при наличии разрешения на выпуск, пересоздайте **только** bridge: `docker compose -p izo-asa-production-rehearsal -f docker-compose.yml up -d --no-deps --force-recreate --no-build --pull never model-provider-bridge`. Повторите проверку, убедитесь, что ID backend и web не изменились. При других ошибках не применяйте это восстановление наугад.
- После успеха из сетевого пространства backend отдельно проверьте HTTP 200 на Qwen `http://127.0.0.1:18189/v1/models` и ComfyUI `http://127.0.0.1:18188/system_stats` без публикации тел ответов. Затем проверьте новый ответ ИЗОчата и сохранённое локальное изображение через основной сайт. Успех проверки Docker не заменяет эти два пользовательских теста. Проверка не требует платного запроса.
