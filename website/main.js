// Plans switcher: Game servers / Compute. Without this script both tables show.
const tabs = [...document.querySelectorAll('.tabs [role="tab"]')];
function select(tab, focus) {
  for (const t of tabs) {
    const on = t === tab;
    t.setAttribute('aria-selected', String(on));
    t.tabIndex = on ? 0 : -1;
    document.getElementById(t.getAttribute('aria-controls')).hidden = !on;
  }
  if (focus) tab.focus();
}
tabs.forEach((t, i) => {
  t.addEventListener('click', () => select(t));
  t.addEventListener('keydown', (e) => {
    const step = e.key === 'ArrowRight' ? 1 : e.key === 'ArrowLeft' ? -1 : 0;
    if (step) { e.preventDefault(); select(tabs[(i + step + tabs.length) % tabs.length], true); }
  });
});
if (tabs.length) select(tabs[0]);

// "Order Game 8" links preselect that plan in the order form.
const planSelect = document.getElementById('plan');
document.querySelectorAll('a[data-plan]').forEach((a) => {
  a.addEventListener('click', () => { planSelect.value = a.dataset.plan; });
});

// Order form. Checkout is not connected yet (Stripe or Polar, to be decided):
// set data-endpoint to the checkout URL and it will POST there. Until then it
// says plainly that nothing was charged.
const form = document.querySelector('.order__form');
form.addEventListener('submit', (e) => {
  e.preventDefault();
  const name = form.querySelector('#server-name');
  const help = form.querySelector('.order__help');
  const ok = name.checkValidity();
  name.toggleAttribute('aria-invalid', !ok);
  if (!ok) {
    name.setAttribute('aria-describedby', help.id);
    help.textContent = 'Give the server a name of 2 to 40 letters, numbers, spaces, dashes or underscores.';
    name.focus();
    return;
  }
  name.removeAttribute('aria-describedby');
  if (!form.dataset.endpoint) {
    help.textContent = 'Nothing was charged: checkout is not connected yet.';
    return;
  }
  const btn = form.querySelector('button[type="submit"]');
  btn.setAttribute('aria-busy', 'true');
  fetch(form.dataset.endpoint, { method: 'POST', body: new FormData(form) })
    .then((r) => r.ok ? r.json() : Promise.reject(r))
    .then((data) => { if (data && data.url) location.assign(data.url); else throw new Error('no checkout url'); })
    .catch(() => { help.textContent = 'Checkout did not open. Try again in a minute.'; })
    .finally(() => btn.removeAttribute('aria-busy'));
});
