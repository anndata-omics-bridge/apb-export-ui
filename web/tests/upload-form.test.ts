import assert from 'node:assert/strict'
import test from 'node:test'
import { render } from '@lit-labs/ssr'
import { ApbUploadForm, lacking } from '../src/upload-form.ts'
import type { Example, Options, Output } from '../src/api.ts'

function output (title: string, levels: string[]): Output {
  return {
    id: `apb-export:${title}`, label: title, command: 'apb-export', name: title, extension: '.txt',
    annotation: true, fasta: true, levels,
    about: { title, file: '.txt', what: '', open: '', version: null, links: [], group: 'tool' }
  }
}

test('an example without the protein level cannot give a protein-level output', () => {
  assert.equal(
    lacking(output('Perseus', ['protein']), ['peptidoform_ion']),
    'Perseus reads the protein level; this example holds the precursor (peptidoform_ion) level.'
  )
})

test('one level the output reads is enough', () => {
  assert.equal(lacking(output('QFeatures', ['peptidoform_ion', 'peptide', 'protein']), ['peptidoform_ion']), null)
})

test('APB2 formats and unread examples are never refused', () => {
  assert.equal(lacking(output('Parquet', []), ['peptidoform_ion']), null)
  assert.equal(lacking(output('Perseus', ['protein']), null), null)
})

const example: Example = {
  id: 'ex1', label: 'Tool', software: 'Tool', version: null, module: 'module', data: ['report.tsv'],
  stored_data: ['report.tsv'], folder: false, folder_files: [], params: ['params.json'], stored_params: ['params.json'],
  annotation: null, fasta: null, export: null, bytes: 10, levels: ['peptidoform_ion']
}

function form (): ApbUploadForm {
  const component = new ApbUploadForm()
  component.options = {
    software: ['Tool'],
    hints: { source: '', annotation: '', software: { Tool: { exports: [], params_required: true } } },
    outputs: [output('Perseus', ['protein'])],
    max_upload_bytes: 1,
    ttl_hours: 24,
    viewers: {},
    versions: { 'apb-export': '0.2.3' }
  }
  component.examples = [example]
  component.software = 'Tool'
  component.example = example
  return component
}

test('a greyed-out output says why on the tile, not only on hover', () => {
  const markup = Array.from(render(form().render())).join('')
  assert.match(markup, /class="tile-reason">(?:<!--[^>]*-->)*Perseus reads the protein level; this example holds the precursor \(peptidoform_ion\) level\./)
})

test('a greyed-out example variant says why beside its buttons', () => {
  const markup = Array.from(render(form().render())).join('')
  assert.match(markup, /class="note reason">(?:<!--[^>]*-->)*Result file only: Tool needs its parameter file/)
  assert.match(markup, /class="note reason">(?:<!--[^>]*-->)*\+ parameters \+ annotation: this example has no sample annotation/)
})

// The rendered text without Lit's template markers.
function text (component: ApbUploadForm): string {
  return Array.from(render(component.render())).join('').replace(/<!--[^>]*-->/g, '')
}

test('example buttons announce which one is chosen', () => {
  const component = form()
  component.exampleFiles = 'data,params'
  const markup = text(component)
  assert.match(markup, /aria-pressed="true"[^>]*>\s*\+ parameter file/)
  assert.match(markup, /aria-pressed="false"[^>]*>\s*Result file only/)
})

test('an example names its ProteoBench module in words', () => {
  const component = form()
  component.examples = [{ ...example, module: 'dda_astral' }]
  component.example = component.examples[0] ?? null
  assert.match(text(component), /ProteoBench DDA, Astral/)
  assert.doesNotMatch(text(component), /dda_astral/)
})

test('uploads over the server limit are refused before they are sent', () => {
  const component = form()
  component.example = null
  component.hasData = true
  component.hasParams = true
  component.sizes = { data: 2_000_000, params: 500 }
  component.options = { ...(component.options as Options), max_upload_bytes: 1_000_000 }
  const markup = text(component)
  assert.match(markup, /Your files total 2.0\u00a0MB; this server takes up to 1.0\u00a0MB\./)
  assert.match(markup, /<button type="submit" disabled/)
})

test('the upload step says who keeps the files, how long, and who can see the results', () => {
  const component = form()
  component.hostname = 'apps.example'
  assert.match(text(component), /FGCZ\) runs this service\. Uploads and results stay on its server for a day, or until you delete the job\. Anyone with the job link can see and download the results\./)
  component.hostname = '127.0.0.1'
  assert.match(text(component), /This app runs on your computer/)
})

test('the chosen output names the apb-export release and links its own target reference', () => {
  const markup = text(form())
  assert.match(markup, /apb-export 0\.2\.3 · <a href="https:\/\/github\.com\/anndata-omics-bridge\/apb-export\/blob\/v0\.2\.3\/docs\/targets\.md"/)
})
