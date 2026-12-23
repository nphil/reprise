import { get, troubleOf } from './api';
import type { Trouble } from './types';

/** GET a page's own data, again when the address changes. `refresh` changing reloads quietly. */
export function remote<T>(url: () => string | null, refresh: () => unknown = () => null) {
  const state = $state({ data: null as T | null, error: null as Trouble | null, loading: true, url: '' });
  $effect(() => {
    const path = url();
    refresh();
    if (path === null) return;
    const abort = new AbortController();
    if (state.url !== path) Object.assign(state, { data: null, error: null, loading: true, url: path });
    get<T>(path, abort.signal).then(
      (data) => Object.assign(state, { data, error: null, loading: false }),
      (error: unknown) => !abort.signal.aborted && Object.assign(state, { error: troubleOf(error), loading: false }),
    );
    return () => abort.abort();
  });
  return state;
}
