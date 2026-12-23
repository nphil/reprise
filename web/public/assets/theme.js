// Theme before the first paint, so nothing flashes. `?theme=` is for the checks and is not remembered.
(function () {
  var t = new URLSearchParams(location.search).get('theme');
  try { t = t || localStorage.getItem('reprise.theme'); } catch (e) { /* private window */ }
  t = t || 'auto';
  if (t === 'auto') t = matchMedia('(prefers-color-scheme: light)').matches ? 'lucent-light' : 'lucent-dark';
  document.documentElement.dataset.theme = t;
  document.documentElement.dataset.scheme = /light|latte|dawn|alucard|dayfox|lotus|day|operandi/.test(t) ? 'light' : 'dark';
})();
