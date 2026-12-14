import { readFileSync } from 'node:fs'
import assert from 'node:assert/strict'
import ts from 'typescript'

const source = readFileSync(new URL('./src/adminAnalytics.tsx', import.meta.url), 'utf8')
const formatter = source.match(/const polzaReceiptRub = [\s\S]*?(?=\nfunction PolzaImageSpend)/)?.[0]
assert.ok(formatter, 'extract the exact native RUB formatter')
const js = ts.transpileModule(formatter + '\nreturn polzaReceiptRub;', { compilerOptions: { target: ts.ScriptTarget.ES2022 } }).outputText
const format = new Function(js)()
assert.equal(format(null), '\u2014')
assert.equal(format('0'), '0,00 \u20bd')
assert.equal(format('1.62000000'), '1,62 \u20bd')
assert.equal(format('0.00000001'), '<0,01 \u20bd')
assert.match(source, /Object\.hasOwn\(item, 'polza_video_supplier_cost_rub'\)/)
assert.match(source, /economics\.polza_video_supplier_receipt_count/)
assert.equal((source.match(/<PolzaVideoSpend economics=/g) || []).length, 2)
assert.equal((source.match(/<PolzaImageSpend economics=/g) || []).length, 2)
console.log('POLZA_VIDEO_RECEIPT_UI_FORMAT_PASS')
