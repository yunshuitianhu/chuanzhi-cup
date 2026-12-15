import test from 'node:test'
import assert from 'node:assert/strict'
import {riverStepForHash} from '../src/utils/riverHash.js'

const steps = [
  {id: 'river-parameters', state: 'init'},
  {id: 'river-hydrodynamics', state: 'hydro'},
  {id: 'river-pollution', state: 'pollution'},
]
test('参考线 hash 映射到污染情景步骤以渲染配准面板', () => {
  assert.deepEqual(riverStepForHash('#river-alignment', steps), steps[2])
  assert.deepEqual(riverStepForHash('#river-hydrodynamics', steps), steps[1])
  assert.equal(riverStepForHash('#river-unknown', steps), null)
  assert.equal(riverStepForHash('', steps), null)
  assert.equal(riverStepForHash('#river-alignment', []), null)
})
