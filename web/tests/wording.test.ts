import assert from 'node:assert/strict'
import test from 'node:test'
import { refusal } from '../src/api.ts'
import { exportDocs, parseSite } from '../src/site.ts'
import { groupingLabel, levelList, moduleLabel, privacy, retention, softwareLabel, stepLabel } from '../src/wording.ts'

test('levels read in words with the APB name kept beside them', () => {
  assert.equal(levelList(['protein'], 'or'), 'the protein level')
  assert.equal(levelList(['peptidoform_ion', 'peptide', 'protein'], 'and'), 'the precursor (peptidoform_ion), peptide and protein levels')
})

test('modules, software, steps and groupings read in words', () => {
  assert.equal(moduleLabel('dia_aif'), 'ProteoBench DIA, all-ion fragmentation')
  assert.equal(moduleLabel('PXD003881'), 'PRIDE PXD003881')
  assert.equal(moduleLabel('unknown_module'), 'unknown_module')
  assert.equal(softwareLabel('pb_custom'), 'pb_custom (ProteoBench custom table)')
  assert.equal(softwareLabel('DIA-NN'), 'DIA-NN')
  assert.equal(stepLabel('package'), 'Prepare the downloads')
  assert.equal(stepLabel('verify-peptides'), 'Check peptides against the FASTA')
  assert.equal(groupingLabel('factor_value_spiked_compound'), 'spiked compound')
  assert.equal(groupingLabel('condition'), 'condition')
})

test('how long jobs stay, and who keeps them', () => {
  assert.equal(retention(24), 'a day')
  assert.equal(retention(720), '30 days')
  assert.equal(retention(6), '6 hours')
  assert.match(privacy('apps-dev.bfabric.org', 24), /^The Functional Genomics Center Zurich \(FGCZ\) runs this service\./)
  assert.match(privacy('localhost', 720), /runs on your computer: .* for 30 days/)
})

test('a refused upload reads the same whether this server or a proxy answered', () => {
  assert.equal(refusal(400, 'Bad Request', '{"detail": "upload a vendor result or choose an example"}'), 'upload a vendor result or choose an example')
  assert.equal(refusal(413, '', '<html><body><h1>413 Request Entity Too Large</h1></body></html>'), 'the files are larger than the server accepts (HTTP 413)')
  assert.equal(refusal(502, 'Bad Gateway', '<html>nginx</html>'), 'the server answered HTTP 502 Bad Gateway; try again later')
  assert.equal(refusal(0, '', ''), 'the connection to the server was lost; try again')
})

test('site.json links are relative or http(s); none without the file', () => {
  assert.deepEqual(parseSite(null), [])
  assert.deepEqual(parseSite({ links: [{ label: 'ProteoBridge', href: '../' }] }), [{ label: 'ProteoBridge', href: '../' }])
  assert.throws(() => parseSite({ links: [{ label: 'x', href: 'javascript:alert(1)' }] }), /relative or http\(s\)/)
  assert.throws(() => parseSite({ links: 'nope' }), /expected an array/)
})

test('apb-export documentation matches the installed release', () => {
  assert.equal(exportDocs('0.2.3'), 'https://github.com/anndata-omics-bridge/apb-export/blob/v0.2.3/docs/targets.md')
  assert.equal(exportDocs(undefined), 'https://anndata-omics-bridge.github.io/apb-export/targets/')
})
