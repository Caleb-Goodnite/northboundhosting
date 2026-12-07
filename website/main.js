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

// Order form. Posts {plan, server_name} to data-endpoint (api/checkout.js),
// which answers with a Stripe Checkout URL. Without an endpoint it says
// plainly that nothing was charged.
const form = document.querySelector('.order__form');
form.addEventListener('submit', async (e) => {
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
  if (btn.getAttribute('aria-busy') === 'true') return;
  btn.setAttribute('aria-busy', 'true');
  help.textContent = 'Opening Stripe checkout…';
  try {
    const r = await fetch(form.dataset.endpoint, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ plan: planSelect.value, server_name: name.value.trim() }),
    });
    const data = await r.json().catch(() => ({}));
    if (r.ok && data.url) { location.assign(data.url); return; }
    help.textContent = r.status === 503
      ? 'Nothing was charged: ' + (data.error || 'checkout is not set up yet.')
      : 'Checkout did not open. Nothing was charged; try again in a minute.';
  } catch {
    help.textContent = 'Checkout did not open. Nothing was charged; try again in a minute.';
  }
  btn.removeAttribute('aria-busy');
});

// Back from Stripe (or the back button): clear the busy state.
window.addEventListener('pageshow', () => {
  form.querySelector('button[type="submit"]').removeAttribute('aria-busy');
});
