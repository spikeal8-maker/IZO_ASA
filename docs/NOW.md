---
status: canonical
status_role: current-status-aggregator
backlog_role: program-router
updated: 2027-01-01
source_main_at_status_update: 1c2065482a4f1f283265444dfce77418ea938c36
last_verified_main: 1c2065482a4f1f283265444dfce77418ea938c36
production_release_sha: 1c2065482a4f1f283265444dfce77418ea938c36
production_release_verified_at: 2026-12-30T14:30:19+00:00
completed_package: IZO-POLZA-VIDEO-019
active_package: IZO-STUDIO-READS-020
active_task_contract: tasks/IZO-STUDIO-READS-020.toml
baseline_source_sha: ecb02bf84ae21a46711c9b38b61784147fb9fc0a
baseline_status: completed-point-A-accepted
next_candidate: STAB-DATA-RECOVERY-001
---
# IZO_ASA — NOW

Порядок чтения: `AI_START_HERE.md`; NOW — компактный current-status router.

## 1. Перед работой

Сверить repository root, origin, clean status, HEAD/origin-main и worktrees.
Source/release SHA — выше; production подтверждается installed runtime evidence.

Модели и проверка подключений ИЗО: [краткий runbook](izo-model-settings-runbook.md).

## 2. Загрузка моделей и истории

Completed: `IZO-POLZA-VIDEO-019` (#473).
Active: `IZO-STUDIO-READS-020`.
Next: `STAB-DATA-RECOVERY-001`.
Contract: `tasks/IZO-STUDIO-READS-020.toml`.

Последняя сверка сайта и исходников относится к #473. Подтверждены предложения
Mini и подготовка запросов с текстом и кадром. Платная выдача MP4 не проверялась.
Ветка Linux OpenRouter вошла в #280. Для действующего каталога Polza начинайте
с `backend/app/services/polza_catalog.py`, затем проверяйте `polza_studio.py`
и `polza_text_route.py` в той же папке. Тарифы и цены перепроверяются после
ответа обработчика и при приёме задания. Между этими этапами кэш недопустим.

В #441 была предложена история по разделам. Сверяйте её с текущей реализацией
и `backend/test_polza_studio_reads.py`. После слияния этого пакета переходите
к проверке восстановления (#118, сначала сверить #263 и #442) на синтетических
данных. Далее по зависимостям плана идут состояние обработчиков (#119) и
измерения производительности (#120). Статус выпуска проверяется отдельно.

Required test-health floor: warnings 0; cleanup exceptions 0;
hidden outbound external = 0 required; pytest rerun observability active;
process leak gate active.

## 3. Frozen baseline — completed point A

Frozen source remains immutable:
```text
ecb02bf84ae21a46711c9b38b61784147fb9fc0a
```
Accepted point-A summary: 3 cases, 0 correct, 28 tool calls, 1 file opened,
84,968 input tokens and 1,996 output tokens. The failures are intentional baseline
evidence: broad scans and incorrect routing must not be repaired retroactively.

Post-pilot #107 comparison: A improved false -> partial and B false -> true;
combined input tokens fell from 63,241 to 3,643 and broad tool calls from 21 to 0.
No repository/product/provider/deploy action was part of the evaluation evidence.

Credential-isolation stop-the-line repair #139 and `AI-SYMBOL-CONTEXT-001` (#108)
are completed.

## 4. Context и generated evidence

Доступные context cards (11 canonical domains):
- `docs/context/3d.md`;
- `docs/context/admin-control-center.md`;
- `docs/context/admin-models.md`;
- `docs/context/audio.md`;
- `docs/context/backend-auth-bots.md`;
- `docs/context/billing-payments.md`;
- `docs/context/chat.md`;
- `docs/context/frontend-studio.md`;
- `docs/context/image-generation.md`;
- `docs/context/release-ops.md`;
- `docs/context/video-gallery-feed.md`.

Для отсутствующей domain card использовать bounded discovery, не broad scan.
Generated evidence:
```text
docs/generated/frontend-map.md
docs/generated/architecture-inventory.md
docs/generated/context-index.md
docs/generated/context-index.json
docs/generated/product-flow-map.md
backend/SYMBOL_MAP.md
```
Большие JSON/maps/monoliths читать точечно.

## 5. Главные незакрытые capabilities

- coupling/ownership health;
- supply-chain + test-health floor;
- isolated dev environment + affected-test router;
- Docker DEV/TEST;
- frontend/backend hotspot decomposition;
- restore/data-integrity + runtime/performance floor;
- contract graph/drift automation;
- final cold eval.

## 6. Self-audit cadence

1. После каждого implementation package — Package Health Gate.
2. После каждых трёх merged implementation packages — Architecture Checkpoint.
3. После каждой фазы — Phase Acceptance Gate + bounded cold-agent case.

Protected hotspots не растут. После extraction budget снижается в том же package.
Security/dependency/data/recovery regressions также могут остановить feature flow.

## 7. Program lanes

- stabilization master: `docs/stabilization-optimization-master-spec.md`;
- historical dependency amendment: `docs/agent-tasks/AI-EVAL-BASELINE-DEFER-001.md`;
- agent development: `docs/agent-control-plane.md`;
- chat: `docs/chat-system.md`;
- phone: `docs/phone-platform-master-plan-20260824.md`;
- production release: `docs/production-release-runbook.md`;
- backup/restore: `docs/backup-restore-runbook-20260713.md`,
  `docs/yandex-disk-backup-runbook-20260716.md`.
Historical phase/engineering documents are evidence, not active backlog.

## 8. Когда обновлять NOW

Обновлять только при смене completed/active/next package, blocker, canonical map,
verified source/release state или program routing. Не добавлять длинные логи,
implementation detail или package receipts.
