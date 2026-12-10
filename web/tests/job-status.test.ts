import assert from 'node:assert/strict'
import test from 'node:test'
import { render } from '@lit-labs/ssr'
import { ApbJobStatus } from '../src/job-status.ts'

test('submission has progress before the server assigns a job', () => {
  const progress = new ApbJobStatus()
  progress.submitting = true
  const markup = Array.from(render(progress.render())).join('')
  assert.match(markup, /Submitting conversion/)
  assert.doesNotMatch(markup, /Job log/)
})

test('a rejected submission keeps its error visible without a job', () => {
  const progress = new ApbJobStatus()
  progress.error = 'upload refused: Result file is empty'
  const markup = Array.from(render(progress.render())).join('')
  assert.match(markup, /upload refused: Result file is empty/)
  assert.doesNotMatch(markup, /Submitting conversion|Job log/)
})

function markup (progress: ApbJobStatus): string {
  return Array.from(render(progress.render())).join('')
}

test('a running step shows a moving bar and how long it has run', () => {
  const progress = new ApbJobStatus()
  progress.now = 1_000_000_000
  progress.status = {
    id: 'job123', state: 'running', error: null, files: [],
    steps: [{ name: 'convert', state: 'running', seconds: null, started: 1_000_000 - 134 }]
  }
  const content = markup(progress)
  assert.match(content, /running · 2 min 14 s/)
  assert.match(content, /<progress aria-label="Convert running"/)
  assert.doesNotMatch(content, /Delete now/, 'a running job cannot be deleted')
})

test('finished steps keep their duration and no bar', () => {
  const progress = new ApbJobStatus()
  progress.status = {
    id: 'job123', state: 'done', error: null, files: [],
    steps: [{ name: 'convert', state: 'done', seconds: 1.5, started: 1_000_000 }]
  }
  const content = markup(progress)
  assert.match(content, /done · 1.5 s/)
  assert.doesNotMatch(content, /<progress/)
})

test('steps read as plain words, and a finished job can be deleted', () => {
  const progress = new ApbJobStatus()
  progress.status = {
    id: 'job123', state: 'done', error: null, files: [],
    steps: ['convert', 'qc', 'package'].map(name => ({ name, state: 'done' as const, seconds: 1 }))
  }
  const content = markup(progress).replace(/<!--[^>]*-->/g, '')
  assert.match(content, /Quality control<span>/)
  assert.match(content, /Prepare the downloads<span>/)
  assert.match(content, /Delete now/)
})

test('an upload shows how much the browser has sent', () => {
  const progress = new ApbJobStatus()
  progress.submitting = true
  progress.uploaded = { loaded: 1_200_000, total: 3_400_000 }
  const content = markup(progress).replace(/<!--[^>]*-->/g, '')
  assert.match(content, /Uploading 1.2\u00a0MB of 3.4\u00a0MB/)
  assert.match(content, /<progress class="upload-progress" aria-label="Upload" value="1200000" max="3400000"/)
})
