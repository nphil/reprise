import type { Kind, Question } from './types';

/** The questions still open. One he just answered stays away while the server catches up. */
export const asked = $state({ list: [] as Question[] });
const answered = new Map<string, number>();
const key = (id: string, kind: Kind) => `${id}/${kind}`;

export function keep(list: Question[]) {
  asked.list = list.filter((q) => !(answered.get(key(q.episode.id, q.kind))! > Date.now() - 120000));
}
export function answer(id: string, kind: Kind) {
  answered.set(key(id, kind), Date.now());
  keep(asked.list);
}
export const unanswer = (id: string, kind: Kind) => answered.delete(key(id, kind));
