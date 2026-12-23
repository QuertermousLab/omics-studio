// Links between the Workbench pages: a folder (and the server that sees it) handed over in the address.

import { $ } from './common';

const href = (page: string, name: string, path: string, server?: string) =>
  `/workbench/${page}/?${new URLSearchParams({ [name]: path, ...(server ? { server } : {}) })}`;
export const bclLink = (run: string, server?: string) => href('bcl', 'run', run, server);
export const bulkLink = (fastq: string, server?: string) => href('bulk', 'fastq', fastq, server);
export const singleCellLink = (fastq: string, server?: string) => href('single-cell', 'fastq', fastq, server);

/** Put a folder given in the address into its field, as text, and choose its server. True when there was one. */
export function fromLink(root: HTMLElement, name: string, panel: { select(id: string, remember?: boolean): void }) {
  const query = new URLSearchParams(location.search);
  const path = query.get(name) ?? '', server = query.get('server') ?? '';
  if (!path.startsWith('/')) return false;
  if (/^[a-z0-9_.-]{1,64}$/i.test(server)) panel.select(server, false);
  $<HTMLInputElement>(`[name="${name}"]`, root).value = path;
  return true;
}
