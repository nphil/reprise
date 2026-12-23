import { get, troubleOf } from './api';
import type { Trouble } from './types';

/** What each page showed last, so going back is instant while the new answer comes. */
const last = new Map<string, unknown>();

/** GET a page's own data, again when the address changes, when the page is looked at again, and `every` so many
 * seconds. `again` asks once more, quietly. */
export function remote<T>(url: () => string | null, every: () => number = () => 0) {
  let turn = $state(0);
  const state = $state({ data: null as T | null, error: null as Trouble | null, again: () => void turn++ });
  let shown = '';
  $effect(() => {
    const path = url();
    void turn;
    if (path === null) return;
    const abort = new AbortController();
    if (shown !== path) Object.assign(state, { data: last.get(path) ?? null, error: null });
    shown = path;
    get<T>(path, abort.signal).then(
      (data) => {
        last.set(path, data);
        Object.assign(state, { data, error: null });
      },
      (error: unknown) => !abort.signal.aborted && (state.error = troubleOf(error)),
    );
    return () => abort.abort();
  });
  $effect(() => {
    const seconds = every();
    const look = () => !document.hidden && turn++;
    const timer = seconds ? setInterval(look, seconds * 1000) : undefined;
    document.addEventListener('visibilitychange', look);
    return () => {
      clearInterval(timer);
      document.removeEventListener('visibilitychange', look);
    };
  });
  return state;
}

/** One thing that is being asked of the server: whether it is under way, and why it was refused. */
export function task() {
  const state = $state({ busy: '', failed: '' });
  return Object.assign(state, {
    async run(name: string, work: () => Promise<unknown>): Promise<boolean> {
      if (state.busy) return false;
      state.busy = name;
      state.failed = '';
      try {
        await work();
        return true;
      } catch (error) {
        state.failed = troubleOf(error).text;
        return false;
      } finally {
        state.busy = '';
      }
    },
  });
}
