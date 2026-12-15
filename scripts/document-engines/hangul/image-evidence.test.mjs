import { deepEqual, notDeepEqual, throws } from 'node:assert/strict'
import { test } from 'node:test'
import { imageEvidence } from './image-evidence.mjs'

const seal = '<image x="12" y="24" width="40" height="40" href="data:image/png;base64,c2VhbA=="/>'
const blank = seal.replace('c2VhbA==', 'd2hpdGU=')

test('tracks rendered picture bytes, order and geometry independently of text', () => {
  deepEqual(imageEvidence('<svg>' + seal + '</svg>'), imageEvidence(seal))
  notDeepEqual(imageEvidence(seal), imageEvidence(blank))
  notDeepEqual(imageEvidence(seal + blank), imageEvidence(blank + seal))
  notDeepEqual(imageEvidence(seal), imageEvidence(seal.replace('12', '24')))
  notDeepEqual(imageEvidence(seal), imageEvidence('<svg/>'))
  throws(() => imageEvidence('<image href="missing.png"/>'), /Unverifiable image/)
})
