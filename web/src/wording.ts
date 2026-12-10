// Plain words for the identifiers the page shows: APB levels, ProteoBench modules, job steps,
// annotation columns and how long jobs stay. The identifier stays beside a plain name where a
// reader may need it to find the column or level in the file.

const PLAIN_LEVELS: Record<string, string> = { peptidoform_ion: 'precursor', psm: 'PSM' }

// "precursor (peptidoform_ion)"; a level whose name is already plain stays as it is.
export function levelLabel (level: string): string {
  const plain = PLAIN_LEVELS[level]
  return plain === undefined ? level : `${plain} (${level})`
}

// "the protein level", "the peptide or protein levels".
export function levelList (levels: string[], conjunction: 'and' | 'or'): string {
  const labels = levels.map(levelLabel)
  const listed = labels.length > 1 ? `${labels.slice(0, -1).join(', ')} ${conjunction} ${labels[labels.length - 1]}` : labels.join('')
  return `the ${listed} level${levels.length > 1 ? 's' : ''}`
}

const MODULES: Record<string, string> = {
  dda_qexactive: 'ProteoBench DDA, Q Exactive',
  dda_astral: 'ProteoBench DDA, Astral',
  dia_aif: 'ProteoBench DIA, all-ion fragmentation',
  dia_astral: 'ProteoBench DIA, Astral',
  dia_diapasef: 'ProteoBench DIA, diaPASEF',
  dia_singlecell: 'ProteoBench DIA, single cell',
  dia_zenotof: 'ProteoBench DIA, ZenoTOF'
}

// Where an example comes from: a ProteoBench module by its name, a PRIDE dataset by accession.
export function moduleLabel (module: string): string {
  if (/^PXD\d+$/.test(module)) return `PRIDE ${module}`
  return MODULES[module] ?? module
}

const SOFTWARE: Record<string, string> = { pb_custom: 'pb_custom (ProteoBench custom table)' }

// A software name as the page lists it; ProteoBench's own format says what it is.
export function softwareLabel (software: string): string {
  return SOFTWARE[software] ?? software
}

const STEPS: Record<string, string> = {
  convert: 'Convert',
  annotate: 'Add the sample annotation',
  'verify-peptides': 'Check peptides against the FASTA',
  pmultiqc: 'Make the pMultiQC report',
  qc: 'Quality control',
  package: 'Prepare the downloads'
}

export function stepLabel (step: string): string {
  return STEPS[step] ?? step
}

// The groups a CV is computed within, without the SDRF's column prefix:
// factor_value_spiked_compound reads "spiked compound".
export function groupingLabel (grouping: string): string {
  const factor = /^factor_value_(.+)$/.exec(grouping)
  return factor === null ? grouping : factor[1].replaceAll('_', ' ')
}

// "a day", "30 days", "6 hours".
export function retention (hours: number): string {
  if (hours === 24) return 'a day'
  if (hours % 24 === 0) return `${hours / 24} days`
  return hours === 1 ? 'an hour' : `${hours} hours`
}

// Whether the page comes from this computer, as the desktop app's does.
export function local (hostname: string): boolean {
  return ['localhost', '127.0.0.1', '[::1]', '::1'].includes(hostname) || hostname.endsWith('.localhost')
}

// Who keeps the files, for how long, and who else can see them.
export function privacy (hostname: string, ttlHours: number): string {
  const kept = retention(ttlHours)
  if (local(hostname)) {
    return `This app runs on your computer: files and results stay in its job folder for ${kept}, or until you delete the job.`
  }
  return 'The Functional Genomics Center Zurich (FGCZ) runs this service. ' +
    `Uploads and results stay on its server for ${kept}, or until you delete the job. ` +
    'Anyone with the job link can see and download the results.'
}
