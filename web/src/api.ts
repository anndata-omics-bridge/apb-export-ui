// The server's files and the one upload route. Every response is a file a job or the
// server's startup wrote; nothing here asks the server to compute.

import { anndataSidecars, validatedRepresentation } from './representation.ts'
import type { ResultStructure } from './representation.ts'

export interface OutputLink {
  label: string
  url: string
}

export interface About {
  group: 'tool' | 'apb2'
  title: string
  file: string
  what: string
  open: string
  version: string | null
  links: OutputLink[]
  // The app that opens this output from its URL, a key of Options.viewers.
  viewer?: string
}

export interface Output {
  id: string
  label: string
  command: 'apb-export' | 'apb2'
  name: string
  extension: string
  annotation: boolean
  // Whether a FASTA changes the result: msmu's contaminant flags, APB2's peptide check.
  fasta: boolean
  // The APB2 levels an apb-export target reads, any of which it needs; empty for an APB2
  // format, which writes whichever levels the result has.
  levels: string[]
  about: About
}

export interface Export {
  rules: string[]
  versions: string
  result: string[]
  params: string | null
  kinds: string[]
  labels: string[]
  note: string | null
}

export interface Hint {
  exports: Export[]
  params_required?: boolean
  sources?: string[]
}

export interface Options {
  software: string[]
  hints: { source: string, annotation: string, software: Record<string, Hint> }
  outputs: Output[]
  max_upload_bytes: number
  // How long the server keeps a finished job, its uploads and results.
  ttl_hours: number
  // Each viewer app by name, opened with a result's URL as ?data=: { "exploreDE": "https://..." }.
  viewers: Record<string, string>
  // Installed package versions, for the About dialog: { "apb-export": "0.1.0", ... }.
  versions: Record<string, string>
}

export interface Example {
  id: string
  label: string
  software: string
  version: string | null
  module: string
  data: string[]
  stored_data: string[]
  folder: boolean
  // The files inside a folder result, each previewable; empty for a file result.
  folder_files: string[]
  // Every parameter file the tool wrote; quantms writes two. Empty without one.
  params: string[]
  stored_params: string[]
  annotation: string | null
  // The FASTA the example's module prescribes, sent when the user keeps it ticked.
  fasta: string | null
  export: Export | null
  bytes: number
  // The levels APB2 finds in its result; null when APB2 cannot read it.
  levels: string[] | null
}

export type State = 'queued' | 'running' | 'done' | 'failed'

export interface Step {
  name: string
  state: State
  seconds: number | null
  // Epoch seconds when the step began; absent in jobs written before it was recorded.
  started?: number | null
}

export interface DownloadFile {
  name: string
  bytes: number
}

export interface Status {
  id: string
  state: State
  steps: Step[]
  error: string | null
  files: DownloadFile[]
  // What the job converts, as the page that submitted it said; absent in older jobs.
  description?: string | null
}

export interface SampleCount {
  name: string
  group: string | null
  detected: number
  missing_fraction: number | null
}

export interface CvSeries {
  group: string
  samples: number
  features: number
  median: number | null
  counts: number[]
}

export interface QcMatrix {
  file: string
  level: string
  layer: string
  features: number
  samples: SampleCount[]
  density: { x: number[], series: Array<{ sample: string, y: number[] }> }
  cv: { grouping: string, x: number[], series: CvSeries[] }
}

export interface Qc {
  matrices: QcMatrix[]
}

// The first lines of an example file, written by the server at startup; a Parquet file's
// first rows come as tab-separated text.
export interface Head {
  name: string
  bytes: number
  format: 'text' | 'parquet'
  lines: string[]
  complete: boolean
}

async function json<T> (url: string): Promise<T> {
  const response = await fetch(url, { cache: 'no-store' })
  if (!response.ok) throw new Error(`${url}: ${response.status} ${response.statusText}`)
  return await response.json() as T
}

export const loadOptions = async (): Promise<Options> => await json<Options>('api/options.json')
export const loadExamples = async (): Promise<Example[]> =>
  (await json<{ examples: Example[] }>('api/examples.json')).examples
export const exampleFileUrl = (id: string, name: string): string =>
  `api/examples/${id}/${encodeURIComponent(name)}`
export const loadHead = async (id: string, name: string): Promise<Head> =>
  await json<Head>(`api/examples/${id}/head/${encodeURIComponent(name)}`)
export const loadStatus = async (id: string): Promise<Status> => await json<Status>(`api/jobs/${id}/status.json`)
export const loadQc = async (id: string): Promise<Qc> => await json<Qc>(`api/jobs/${id}/qc.json`)
export const logUrl = (id: string): string => `api/jobs/${id}/job.log`
export const reportUrl = (id: string): string => `api/jobs/${id}/report`
export const fileUrl = (id: string, name: string): string =>
  `api/jobs/${id}/files/${encodeURIComponent(name)}`
// The APB2 sidecar of each AnnData download, which the job ships beside its result.
export const loadStructures = async (id: string, files: DownloadFile[]): Promise<ResultStructure[]> =>
  await Promise.all(anndataSidecars(files.map(({ name }) => name)).map(async file =>
    ({ file, representation: validatedRepresentation(await json<unknown>(fileUrl(id, file))) })))
// A viewer app with a job file's absolute URL; the app downloads it itself.
export const viewerUrl = (app: string, id: string, name: string, page: string): string =>
  `${app}?data=${encodeURIComponent(new URL(fileUrl(id, name), page).href)}`

// Why the server refused a request, readable whatever answered: this server's JSON detail, or
// a proxy's HTML error page, which says nothing worth showing beyond its status. Status 0 is a
// request that got no answer.
export function refusal (status: number, statusText: string, text: string): string {
  let body: unknown = null
  try {
    body = JSON.parse(text)
  } catch {
    // Not this server's answer; the status says what happened.
  }
  const detail = body !== null && typeof body === 'object' && 'detail' in body ? body.detail : undefined
  if (detail !== undefined) return typeof detail === 'string' ? detail : JSON.stringify(detail)
  if (status === 413) return 'the files are larger than the server accepts (HTTP 413)'
  if (status === 0) return 'the connection to the server was lost; try again'
  return `the server answered HTTP ${status}${statusText ? ` ${statusText}` : ''}; try again later`
}

export interface UploadProgress {
  loaded: number
  total: number
}

// XMLHttpRequest rather than fetch, since only it reports how much of an upload was sent.
export async function submitJob (form: FormData, progress: (sent: UploadProgress) => void = () => {}): Promise<string> {
  return await new Promise((resolve, reject) => {
    const request = new XMLHttpRequest()
    request.open('POST', 'api/jobs')
    request.upload.addEventListener('progress', event => {
      if (event.lengthComputable) progress({ loaded: event.loaded, total: event.total })
    })
    request.addEventListener('load', () => {
      let id: unknown
      try {
        id = (JSON.parse(request.responseText) as { id?: unknown }).id
      } catch {
        id = undefined
      }
      if (request.status === 200 && typeof id === 'string') resolve(id)
      else reject(new Error(`upload refused: ${refusal(request.status, request.statusText, request.responseText)}`))
    })
    request.addEventListener('error', () => { reject(new Error(`upload failed: ${refusal(0, '', '')}`)) })
    request.send(form)
  })
}

export async function deleteJob (id: string): Promise<void> {
  const response = await fetch(`api/jobs/${id}`, { method: 'DELETE' })
  if (!response.ok) throw new Error(`delete refused: ${refusal(response.status, response.statusText, await response.text())}`)
}
