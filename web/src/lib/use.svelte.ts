import { untrack } from 'svelte';
import { get, troubleOf } from './api';
import type { Trouble } from './types';

/** What each page showed last, so going back is instant while the new answer comes. */
const last = new Map<string, unknown>();

/** GET a page's own data, again when the address changes, when the page is looked at again, and `every` so many
 * seconds. One request is under way at a time, so a slow server is never cut off by the next one; only a new address
 * drops it. A failed one leaves what is shown and is asked again. `again` asks once more, quietly. */
export function remote<T>(url: () => string | null, every: () => number = () => 0) {
  let value = $state<T | null>(null);
  let error = $state<Trouble | null>(null);
  let path: string | null = null;
  let running: AbortController | null = null;
  let later: number | undefined;
  /** Counts what was put in from outside: an answer asked for before that is older, and is dropped. */
  let written = 0;
  /** Who waits for an answer asked for from now on. */
  let waiting: (() => void)[] = [];

  function ask() {
    clearTimeout(later);
    if (path === null || running) return;
    const mine = path;
    const at = written;
    const served = waiting;
    waiting = [];
    const abort = (running = new AbortController());
    void get<T>(mine, abort.signal)
      .then(
        (data) => {
          if (abort.signal.aborted || written !== at) return;
          last.set(mine, data);
          value = data;
          error = null;
        },
        (refused: unknown) => {
          if (abort.signal.aborted || written !== at) return;
          error = troubleOf(refused);
          if (!every()) later = window.setTimeout(ask, 5000);
        },
      )
      .finally(() => {
        for (const done of served) done();
        if (running !== abort) return;
        running = null;
        if (waiting.length) ask();
      });
  }

  $effect(() => {
    const next = url();
    untrack(() => {
      if (next === path) return;
      clearTimeout(later);
      running?.abort();
      running = null;
      path = next;
      if (next === null) return;
      value = (last.get(next) as T | undefined) ?? null;
      error = null;
      ask();
    });
  });
  $effect(() => {
    const seconds = every();
    const look = () => !document.hidden && ask();
    const timer = seconds ? setInterval(look, seconds * 1000) : undefined;
    document.addEventListener('visibilitychange', look);
    return () => {
      clearInterval(timer);
      document.removeEventListener('visibilitychange', look);
    };
  });
  $effect(() => () => {
    clearTimeout(later);
    path = null; // nothing is asked for a page that is gone
    const last = running;
    running = null;
    last?.abort();
    for (const done of waiting.splice(0)) done();
  });

  return {
    get data() {
      return value;
    },
    /** What a change answered with: newer than anything asked for before it. */
    set data(next: T | null) {
      written++;
      value = next;
      if (path !== null) last.set(path, next);
    },
    get error() {
      return error;
    },
    /** Asks anew; settles once an answer asked for from now on has come. */
    again: () =>
      new Promise<void>((done) => {
        if (path === null) return done();
        waiting.push(done);
        ask();
      }),
  };
}

let line: Promise<unknown> = Promise.resolve();
/** Changes to the settings go to the server one after the other, in the order he made them. */
export function inTurn<T>(change: () => Promise<T>): Promise<T> {
  const mine = line.then(change);
  line = mine.catch(() => undefined);
  return mine;
}

/** A value he can set again before the server has answered: what he picked shows at once, and once his newest change has
 * been answered the saved value shows again, which after a refusal is the old one, with the reason. */
export function wished<T>(saved: () => T, send: (to: T) => Promise<unknown>) {
  let wish = $state.raw<{ to: T } | null>(null);
  let failed = $state('');
  return {
    get value() {
      return wish ? wish.to : saved();
    },
    get busy() {
      return !!wish;
    },
    get failed() {
      return failed;
    },
    async set(to: T) {
      const mine = (wish = { to });
      failed = '';
      try {
        await send(to);
      } catch (error) {
        failed = troubleOf(error).text;
      }
      if (wish === mine) wish = null;
    },
  };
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
