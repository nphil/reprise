// Every screen, and what to tap to get to its other states. `as` is the pretend server's situation.
export const SIZES = [['phone', 390, 844, 2], ['desktop', 1440, 900, 1]];
const tap = (text) => `[...document.querySelectorAll('button,a')].find((b) => b.innerText.trim() === ${JSON.stringify(text)})?.click()`;
export const SCREENS = [
  ['home', '/?as=well'], ['home-asks', '/?as=asks'], ['home-trouble', '/?as=trouble'], ['home-empty', '/?as=empty'], ['home-unconnected', '/?as=unconnected'], ['home-down', '/?as=down'],
  ['skip-intro', '/skip/harbour-lights-1-3?kind=intro&as=well'], ['skip-credits', '/skip/harbour-lights-1-3?kind=credits&as=well'], ['skip-none', '/skip/winter-allotment-1-2?as=well'], ['skip-film', '/skip/film-moss?as=well'],
  ['skip-moved', '/skip/harbour-lights-1-3?kind=intro&as=well', { then: `document.querySelectorAll('.nudge button')[2].click()` }],
  ['skip-saved', '/skip/harbour-lights-1-4?kind=intro&as=well', { then: `document.querySelectorAll('.nudge button')[2].click(); setTimeout(() => { ${tap('Save')} }, 100)`, wait: 900 }],
  ['skip-story-asks', '/skip/winter-allotment-1-2?kind=intro&as=well', { then: `setTimeout(() => { ${tap('Add one')} }, 0); setTimeout(() => { ${tap('Save')} }, 400)`, wait: 1300 }],
  ['skip-story-saved', '/skip/winter-allotment-1-2?kind=intro&as=well', { then: `setTimeout(() => { ${tap('Add one')} }, 0); setTimeout(() => { ${tap('Save')} }, 500); setTimeout(() => { ${tap('Skip it anyway')} }, 1500)`, wait: 2600 }],
  ['skip-undone', '/skip/harbour-lights-1-4?kind=intro&as=well', { then: `document.querySelectorAll('.nudge button')[2].click(); setTimeout(() => { ${tap('Save')} }, 0); setTimeout(() => { ${tap('Undo')} }, 400)`, wait: 1500 }],
  ['skip-play', '/skip/harbour-lights-1-3?kind=intro&as=well', { then: tap('Play') }],
  ['question-credits', '/skip/the-long-orbit-1-6?kind=credits&as=asks'], ['question-change', '/skip/paper-foxes-1-2?kind=intro&as=asks'],
  ['library', '/library?as=well'], ['films', '/library?films=1&as=well'], ['show', '/library/Harbour%20Lights?as=well'],
  ['activity', '/activity?as=well'], ['activity-trouble', '/activity?as=trouble'], ['activity-empty', '/activity?as=empty'],
  ['settings', '/settings?as=well'], ['settings-skips', '/settings/skips'],
  ['settings-plex', '/settings/plex'], ['settings-folders', '/settings/plex?part=folders'], ['settings-sources', '/settings/plex?part=sources'], ['settings-addresses', '/settings/plex?part=sources', { then: tap('Show the addresses') }], ['settings-connect', '/settings/plex?as=unconnected'],
  ['settings-times', '/settings/times?as=well'], ['settings-alerts', '/settings/alerts'],
  ['settings-colours', '/settings/app'], ['settings-account', '/settings/app?part=account'], ['settings-keys', '/settings/app?part=keys'],
  ['expert-work', '/settings/expert'], ['expert-limits', '/settings/expert?part=limits'], ['expert-abilities', '/settings/expert?part=abilities'], ['expert-log', '/settings/expert?part=log'], ['expert-backups', '/settings/expert?part=backups'], ['expert-restore', '/settings/expert?part=backups', { then: tap('Put back') }], ['expert-messages', '/settings/expert?part=messages'],
  ['sign-in', '/?as=signin'], ['account', '/?as=account'], ['first-1', '/?as=first'],
  ['first-2', '/?as=first', { then: `${tap('Sign in at Plex')}; setTimeout(() => 0, 2500)`, wait: 2600 }],
  ['first-3', '/?as=first', { then: `${tap('Sign in at Plex')}; setTimeout(() => [...document.querySelectorAll('.opts button')][0]?.click(), 2600)`, wait: 3200 }],
];
