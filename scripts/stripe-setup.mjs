// Creates the seven Northbound plans in Stripe: one product and one monthly
// price each, with the lookup key website/api/checkout.js asks for.
// Safe to run again: a plan whose lookup key already exists is skipped.
//
//   STRIPE_SECRET_KEY=sk_test_... node scripts/stripe-setup.mjs
//
// Test keys only, unless you add --live on purpose.
// Amounts match the website (placeholder prices); change both together.

const PLANS = [
  { key: 'game',       name: 'Game',       cents: 800,  desc: 'Game server, 4 GB RAM' },
  { key: 'game-plus',  name: 'Game Plus',  cents: 1600, desc: 'Game server, 8 GB RAM' },
  { key: 'game-pro',   name: 'Game Pro',   cents: 3000, desc: 'Game server, 16 GB RAM' },
  { key: 'cloud',      name: 'Cloud',      cents: 1200, desc: 'Cloud VM, 4 GB RAM' },
  { key: 'cloud-plus', name: 'Cloud Plus', cents: 2400, desc: 'Cloud VM, 8 GB RAM' },
  { key: 'cloud-pro',  name: 'Cloud Pro',  cents: 4800, desc: 'Cloud VM, 16 GB RAM' },
  { key: 'enterprise', name: 'Enterprise', cents: 12000, desc: 'Cloud VM, 64 GB RAM, 16 vCPU' },
];

const key = process.env.STRIPE_SECRET_KEY || '';
const live = process.argv.includes('--live');
if (!key) { console.error('Set STRIPE_SECRET_KEY first.'); process.exit(1); }
if (!key.startsWith('sk_test_') && !live) {
  console.error('That is not a test key (sk_test_...). Add --live if you really mean live mode.');
  process.exit(1);
}

async function stripe(path, form) {
  const r = await fetch('https://api.stripe.com/v1' + path, {
    method: form ? 'POST' : 'GET',
    headers: { Authorization: 'Bearer ' + key,
      ...(form ? { 'Content-Type': 'application/x-www-form-urlencoded' } : {}) },
    body: form ? new URLSearchParams(form).toString() : undefined,
  });
  const data = await r.json();
  if (!r.ok) throw new Error(data.error?.message || 'Stripe HTTP ' + r.status);
  return data;
}

for (const p of PLANS) {
  const found = await stripe('/prices?active=true&limit=1&lookup_keys[]=' + encodeURIComponent(p.key));
  if (found.data.length) { console.log(`skip    ${p.key.padEnd(11)} already exists (${found.data[0].id})`); continue; }
  const product = await stripe('/products', { name: p.name, description: p.desc, 'metadata[plan]': p.key });
  const price = await stripe('/prices', {
    product: product.id,
    currency: 'usd',
    unit_amount: String(p.cents),
    'recurring[interval]': 'month',
    lookup_key: p.key,
    transfer_lookup_key: 'true',
    'metadata[plan]': p.key,
  });
  console.log(`created ${p.key.padEnd(11)} $${(p.cents / 100).toFixed(2)}/mo  ${price.id}`);
}
console.log(`Done (${key.startsWith('sk_test_') ? 'test' : 'LIVE'} mode).`);
