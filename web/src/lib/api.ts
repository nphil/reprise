import type { Trouble } from './types';

/** A refused or failed request. `trouble.text` is a sentence for the screen. */
export class Failed extends Error {
  trouble: Trouble;
  constructor(trouble: Trouble) {
    super(trouble.text);
    this.trouble = trouble;
  }
}

/** A 401 anywhere leads to the sign-in screen. The address stays, so he lands where he was. */
export const on401 = { run: () => {} };
const csrf = () => document.querySelector<HTMLMetaElement>('meta[name=csrf-token]')?.content ?? '';
/** A server that says nothing for this long will not answer any more. */
const TOO_LONG_MS = 120_000;

export async function api<T = void>(method: 'GET' | 'POST' | 'PUT' | 'PATCH' | 'DELETE', path: string, body?: unknown, signal?: AbortSignal): Promise<T> {
  let response: Response;
  let value: unknown;
  const limit = new AbortController();
  const stop = () => limit.abort();
  const timer = setTimeout(stop, TOO_LONG_MS);
  signal?.addEventListener('abort', stop);
  try {
    const headers: Record<string, string> = method === 'GET' ? {} : { 'content-type': 'application/json', 'x-csrftoken': csrf() };
    response = await fetch(path, { method, signal: limit.signal, headers, body: body === undefined ? undefined : JSON.stringify(body) });
    const text = await response.text();
    try {
      value = text ? JSON.parse(text) : undefined;
    } catch (error) {
      if (response.ok) throw error; // half an answer is none; a refusal in another form still has its status
    }
  } catch (error) {
    if (signal?.aborted) throw error;
    throw new Failed({ text: 'Reprise did not answer.', status: 0 });
  } finally {
    clearTimeout(timer);
  }
  if (response.ok) return value as T;
  if (response.status === 401) on401.run();
  const said = value as { message?: string; error?: string; ask?: string } | undefined;
  throw new Failed({ text: said?.message ?? said?.error ?? 'That did not work.', status: response.status, ask: said?.ask, code: said?.error });
}

export const get = <T>(path: string, signal?: AbortSignal) => api<T>('GET', path, undefined, signal);
export const post = <T = void>(path: string, body: unknown = {}) => api<T>('POST', path, body);
export const troubleOf = (error: unknown): Trouble => (error instanceof Failed ? error.trouble : { text: 'That did not work.', status: -1 });
export const patch = <T>(path: string, body: unknown) => api<T>('PATCH', path, body);
