// POST /api/checkout  {plan, server_name}  ->  {url} of a Stripe Checkout page.
//
// Runs as a Vercel serverless function (Node 18+, no dependencies).
// Needs, in Vercel > Settings > Environment Variables:
//   STRIPE_SECRET_KEY  sk_test_... while testing, sk_live_... when you go live
//   SITE_URL           optional, defaults to https://www.northboundhosting.com
// Each plan is a recurring Stripe Price whose lookup key is the plan slug below.
// The amount charged comes from Stripe, never from the browser.

const PLANS = new Set(['game', 'game-plus', 'game-pro', 'cloud', 'cloud-plus', 'cloud-pro', 'enterprise']);
const NAME = /^[A-Za-z0-9][A-Za-z0-9 _-]{1,39}$/;
const STRIPE = 'https://api.stripe.com/v1';

function send(res, status, body) {
  res.statusCode = status;
  res.setHeader('Content-Type', 'application/json');
  res.setHeader('Cache-Control', 'no-store');
  res.end(JSON.stringify(body));
}

async function stripe(path, key, form) {
  const r = await fetch(STRIPE + path, {
    method: form ? 'POST' : 'GET',
    headers: {
      Authorization: 'Bearer ' + key,
      ...(form ? { 'Content-Type': 'application/x-www-form-urlencoded' } : {}),
    },
    body: form ? new URLSearchParams(form).toString() : undefined,
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) {
    const err = new Error((data.error && data.error.message) || 'Stripe HTTP ' + r.status);
    err.stripe = true;
    throw err;
  }
  return data;
}

async function readBody(req) {
  if (req.body && typeof req.body === 'object') return req.body;
  if (typeof req.body === 'string') return JSON.parse(req.body || '{}');
  let raw = '';
  for await (const chunk of req) {
    raw += chunk;
    if (raw.length > 4096) throw new Error('body too large');
  }
  return JSON.parse(raw || '{}');
}

module.exports = async function handler(req, res) {
  if (req.method !== 'POST') {
    res.setHeader('Allow', 'POST');
    return send(res, 405, { error: 'POST only' });
  }

  let body;
  try { body = await readBody(req); } catch { return send(res, 400, { error: 'Send JSON.' }); }

  const plan = String(body.plan || '');
  const name = String(body.server_name || '').trim();
  if (!PLANS.has(plan)) return send(res, 400, { error: 'Unknown plan.' });
  if (!NAME.test(name)) return send(res, 400, { error: 'Bad server name.' });

  const key = process.env.STRIPE_SECRET_KEY;
  if (!key) return send(res, 503, { error: 'checkout is not set up yet.' });
  const site = (process.env.SITE_URL || 'https://www.northboundhosting.com').replace(/\/+$/, '');

  try {
    const prices = await stripe(
      '/prices?active=true&limit=1&lookup_keys[]=' + encodeURIComponent(plan), key);
    const price = prices.data && prices.data[0];
    if (!price) {
      console.error('checkout: no active Stripe price with lookup key', plan);
      return send(res, 503, { error: 'this plan is not on sale yet.' });
    }

    const session = await stripe('/checkout/sessions', key, {
      mode: 'subscription',
      'line_items[0][price]': price.id,
      'line_items[0][quantity]': '1',
      success_url: site + '/thanks.html?session_id={CHECKOUT_SESSION_ID}',
      cancel_url: site + '/#order',
      billing_address_collection: 'auto',
      'metadata[plan]': plan,
      'metadata[server_name]': name,
      'subscription_data[metadata][plan]': plan,
      'subscription_data[metadata][server_name]': name,
    });
    return send(res, 200, { url: session.url });
  } catch (e) {
    console.error('checkout:', e.message);
    return send(res, 502, { error: 'Checkout did not open.' });
  }
};
