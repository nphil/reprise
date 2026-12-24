export interface Theme {
  id: string;
  name: string;
  light: boolean;
}

export const THEMES: Theme[] = 'lucent-dark|Lucent|d,rose-pine|Rosé Pine|d,rose-pine-moon|Rosé Pine Moon|d,catppuccin-mocha|Catppuccin Mocha|d,catppuccin-macchiato|Catppuccin Macchiato|d,catppuccin-frappe|Catppuccin Frappé|d,tokyo-night|Tokyo Night|d,tokyo-night-storm|Tokyo Night Storm|d,dracula|Dracula|d,nord|Nord|d,gruvbox-dark|Gruvbox Dark|d,everforest-dark|Everforest Dark|d,solarized-dark|Solarized Dark|d,one-dark|One Dark|d,monokai|Monokai|d,night-owl|Night Owl|d,ayu-mirage|Ayu Mirage|d,github-dark|GitHub Dark|d,kanagawa-wave|Kanagawa Wave|d,nightfox|Nightfox|d,material-palenight|Material Palenight|d,lucent-light|Lucent|l,rose-pine-dawn|Rosé Pine Dawn|l,catppuccin-latte|Catppuccin Latte|l,tokyo-night-day|Tokyo Night Day|l,alucard|Alucard|l,gruvbox-light|Gruvbox Light|l,everforest-light|Everforest Light|l,solarized-light|Solarized Light|l,one-light|One Light|l,night-owl-light|Night Owl Light|l,ayu-light|Ayu Light|l,github-light|GitHub Light|l,kanagawa-lotus|Kanagawa Lotus|l,dayfox|Dayfox|l,dawnfox|Dawnfox|l,material-lighter|Material Lighter|l,oxocarbon-light|Oxocarbon Light|l,flexoki-light|Flexoki Light|l,modus-operandi|Modus Operandi|l,papercolor-light|PaperColor Light|l,selenized-light|Selenized Light|l'
  .split(',')
  .map((entry) => {
    const [id = '', name = '', scheme] = entry.split('|');
    return { id, name, light: scheme === 'l' };
  });

/** The light partner of each dark theme, for the sun and moon button. */
const PAIR: Record<string, string> = { 'lucent-dark': 'lucent-light', 'rose-pine': 'rose-pine-dawn', 'rose-pine-moon': 'rose-pine-dawn', 'catppuccin-mocha': 'catppuccin-latte', 'catppuccin-macchiato': 'catppuccin-latte', 'catppuccin-frappe': 'catppuccin-latte', 'tokyo-night': 'tokyo-night-day', 'tokyo-night-storm': 'tokyo-night-day', dracula: 'alucard', 'gruvbox-dark': 'gruvbox-light', 'everforest-dark': 'everforest-light', 'solarized-dark': 'solarized-light', 'one-dark': 'one-light', 'night-owl': 'night-owl-light', 'ayu-mirage': 'ayu-light', 'github-dark': 'github-light', 'kanagawa-wave': 'kanagawa-lotus', nightfox: 'dayfox', 'material-palenight': 'material-lighter' };

export const isLight = (id: string) => !!THEMES.find((t) => t.id === id)?.light;
const system = () => matchMedia('(prefers-color-scheme: light)');

function saved(): string {
  try {
    return localStorage.getItem('reprise.theme') ?? 'auto';
  } catch {
    return 'auto';
  }
}

/** `choice` is what was picked, `shown` the theme on screen. */
export const theme = $state({ choice: saved(), shown: document.documentElement.dataset.theme ?? 'lucent-dark' });

function show(id: string) {
  theme.shown = id === 'auto' ? (system().matches ? 'lucent-light' : 'lucent-dark') : id;
  const root = document.documentElement;
  root.dataset.theme = theme.shown;
  root.dataset.scheme = isLight(theme.shown) ? 'light' : 'dark';
  document.querySelector('meta[name=theme-color]')?.setAttribute('content', getComputedStyle(root).backgroundColor);
}

export function setTheme(id: string) {
  theme.choice = id;
  try {
    localStorage.setItem('reprise.theme', id);
  } catch {
    /* private window */
  }
  show(id);
}

export function setMode(mode: 'auto' | 'light' | 'dark') {
  if (mode === 'auto') return setTheme('auto');
  if (isLight(theme.shown) === (mode === 'light')) return setTheme(theme.shown);
  setTheme(mode === 'light' ? 'lucent-light' : 'lucent-dark');
}

export function flip() {
  const cur = theme.shown;
  setTheme(isLight(cur) ? (Object.keys(PAIR).find((k) => PAIR[k] === cur) ?? 'lucent-dark') : (PAIR[cur] ?? 'lucent-light'));
}

system().addEventListener('change', () => {
  if (theme.choice === 'auto') show('auto');
});
