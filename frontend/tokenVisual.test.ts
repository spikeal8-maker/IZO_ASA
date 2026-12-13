import assert from 'node:assert/strict'
import { imageTokenVisualKind, tokenVisualClass, tokenVisualLabel, videoTokenVisualKind } from './src/tokenVisual.ts'

assert.equal(imageTokenVisualKind({ id: 'server:local_flux_klein', provider: 'comfyui' }), 'daily')
assert.equal(imageTokenVisualKind({ id: 'openai/gpt-image-1', provider: 'openrouter' }), 'main')
assert.equal(videoTokenVisualKind({ id: 'local/ltx-2.3-fast-q3', provider: 'local_ltx' }), 'daily')
assert.equal(videoTokenVisualKind({ id: 'openai/sora-2', provider: 'openrouter' }), 'main')
assert.equal(tokenVisualClass('daily'), 'token-cost token-cost--daily')
assert.equal(tokenVisualLabel('main'), 'Основные токены')

console.log('token visual tests passed')

const { profileModelRate } = await import('./src/tokenVisual.ts')
assert.equal(profileModelRate(7.24, true), 'от 7,2 ток.')
assert.equal(profileModelRate(7.26), '7,3 ток.')
assert.equal(profileModelRate(0), '0 ток.')
assert.equal(profileModelRate(0.01), '<0,1 ток.')
assert.equal(profileModelRate(0.08), '0,1 ток.')
for (const invalid of [null, undefined, -1, NaN, Infinity, '7']) assert.equal(profileModelRate(invalid), 'Цена не подтверждена')
