// Run: node videoPresentation.test.ts (Node >= 22.18 / 24 strips TS types natively)
import assert from 'node:assert/strict'
import { aspectPreviewWidth, aspectStyle, formatElapsed, secondsLabel, statusLabel } from './src/studio/videoPresentation.ts'

let passed = 0
function test(name: string, run: () => void) {
  run(); passed += 1; console.log('  ok -', name)
}

test('statusLabel maps every known status and falls back for unknown ones', () => {
  assert.equal(statusLabel('completed'), 'Готово')
  assert.equal(statusLabel('failed'), 'Не завершено')
  assert.equal(statusLabel('cancelled'), 'Не завершено')
  assert.equal(statusLabel('expired'), 'Не завершено')
  assert.equal(statusLabel('submitting'), 'Запускаем видео')
  assert.equal(statusLabel('in_progress'), 'Создаём видео')
  assert.equal(statusLabel('saving'), 'Сохраняем видео')
  assert.equal(statusLabel('finalizing'), 'Сохраняем видео')
  assert.equal(statusLabel('queued'), 'Подготавливаем модель')
  assert.equal(statusLabel('pending'), 'Подготавливаем модель')
  assert.equal(statusLabel('weird-status'), 'Подготовка')
  assert.equal(statusLabel(''), 'Подготовка')
})

test('secondsLabel pluralizes Russian seconds and clamps invalid input', () => {
  assert.equal(secondsLabel(1), '1 секунда')
  assert.equal(secondsLabel(2), '2 секунды')
  assert.equal(secondsLabel(4), '4 секунды')
  assert.equal(secondsLabel(5), '5 секунд')
  assert.equal(secondsLabel(11), '11 секунд')
  assert.equal(secondsLabel(14), '14 секунд')
  assert.equal(secondsLabel(21), '21 секунда')
  assert.equal(secondsLabel(0), '0 секунд')
  assert.equal(secondsLabel(7.4), '7 секунд')
  assert.equal(secondsLabel(-3), '0 секунд')
  assert.equal(secondsLabel(Number.NaN), '0 секунд')
})

test('formatElapsed renders seconds, minutes and rejects invalid dates', () => {
  assert.equal(formatElapsed('2026-01-01T12:00:00Z', '2026-01-01T12:00:42Z'), '42 секунды')
  assert.equal(formatElapsed('2026-01-01T12:00:00Z', '2026-01-01T12:00:05Z'), '5 секунд')
  assert.equal(formatElapsed('2026-01-01T12:00:00Z', '2026-01-01T12:02:07Z'), '2 мин. 7 секунд')
  assert.equal(formatElapsed('2026-01-01T12:00:00Z', null, Date.parse('2026-01-01T12:01:30Z')), '1 мин. 30 секунд')
  assert.equal(formatElapsed('не дата', '2026-01-01T12:00:00Z'), '')
  assert.equal(formatElapsed('', '2026-01-01T12:00:00Z'), '')
  assert.equal(formatElapsed('2026-01-01T12:00:00Z', null, Date.parse('2026-01-01T12:00:00Z')), '0 секунд')
  assert.equal(formatElapsed('2026-01-01T12:00:00Z', '2025-12-31T12:00:00Z'), '')
})

test('aspectStyle defaults to 16:9 and falls back per missing component', () => {
  assert.equal(aspectStyle('16:9'), '16 / 9')
  assert.equal(aspectStyle('9:16'), '9 / 16')
  assert.equal(aspectStyle('1:1'), '1 / 1')
  assert.equal(aspectStyle(undefined), '16 / 9')
  assert.equal(aspectStyle(''), '16 / 9')
  assert.equal(aspectStyle(':9'), '16 / 9')
  assert.equal(aspectStyle('16:'), '16 / 9')
})

test('aspectPreviewWidth clamps between 14px and 40px with a 16/9 default', () => {
  assert.equal(aspectPreviewWidth('16:9'), '40px')
  assert.equal(aspectPreviewWidth('9:16'), '14px')
  assert.equal(aspectPreviewWidth('1:1'), '23px')
  assert.equal(aspectPreviewWidth('3:4'), '17px')
  assert.equal(aspectPreviewWidth('21:9'), '40px')
  assert.equal(aspectPreviewWidth('1:21'), '14px')
  assert.equal(aspectPreviewWidth('garbage'), '40px')
})

console.log(`\n${passed} video presentation tests passed`)
