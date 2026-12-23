// Pictures of the screens: MOCK_DATA=<folder> node check/pictures.mjs <folder> [part of a name]
import { mkdir, writeFile } from 'node:fs/promises';
import { sleep, start } from './browser.mjs';
import { SCREENS, SIZES } from './screens.mjs';

const [out = 'pictures', only = ''] = process.argv.slice(2);
await mkdir(out, { recursive: true });
const b = await start();
for (const [name, path, options = {}] of SCREENS)
  for (const [size, w, h, scale] of SIZES) {
    const shot = `${name}-${size}`;
    if (!shot.includes(only)) continue;
    await b.size(w, h, scale, w < 1100);
    await b.open(path, options);
    await sleep(700);
    await writeFile(`${out}/${shot}.png`, await b.picture());
  }
if (b.errors.length) { console.log(b.errors.join('\n')); process.exitCode = 1; }
await b.stop();
process.exit();
