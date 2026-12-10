// Pure projections from qc.json to Plotly traces and display strings; no DOM.

import type { QcMatrix } from './api.ts'
import { levelLabel } from './wording.ts'

export interface LineTrace {
  type: 'scatter'
  mode: 'lines'
  name: string
  x: number[]
  y: number[]
  line: { width: number }
}

export interface BarTrace {
  type: 'bar'
  name: string
  x: number[]
  y: number[]
  opacity: number
}

export function densityTraces (matrix: QcMatrix): LineTrace[] {
  return matrix.density.series.map(({ sample, y }) => ({
    type: 'scatter',
    mode: 'lines',
    name: sample,
    x: matrix.density.x,
    y,
    line: { width: 1.5 }
  }))
}

export function cvTraces (matrix: QcMatrix): BarTrace[] {
  return matrix.cv.series
    .filter(({ features }) => features > 0)
    .map(({ group, median, counts }) => ({
      type: 'bar',
      name: median === null ? group : `${group} (median ${median.toFixed(1)}%)`,
      x: matrix.cv.x,
      y: counts,
      opacity: matrix.cv.series.length > 1 ? 0.55 : 0.9
    }))
}

// A QC matrix by its file, where that is one of the downloads, its level and its quantity; an
// AnnData's single matrix is level "X", which says nothing.
export function matrixLabel (matrix: QcMatrix, downloads: string[] = []): string {
  const parts = [
    ...(downloads.includes(matrix.file) ? [matrix.file] : []),
    ...(matrix.level === 'X' ? [] : [levelLabel(matrix.level)]),
    matrix.layer
  ]
  return parts.join(' · ')
}

// "2.3 MB" with a no-break space, so a number never wraps away from its unit.
export function formatBytes (bytes: number): string {
  const units = ['B', 'kB', 'MB', 'GB']
  let value = bytes
  let unit = 0
  while (value >= 1000 && unit < units.length - 1) {
    value /= 1000
    unit += 1
  }
  return `${unit === 0 ? value : value.toFixed(1)}\u00a0${units[unit]}`
}

export function formatPercent (fraction: number | null): string {
  return fraction === null ? '–' : `${(100 * fraction).toFixed(1)}%`
}
