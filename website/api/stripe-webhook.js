// POST /api/stripe-webhook   (Stripe calls this; nobody else should)
//
// When a checkout completes, emails the customer an order confirmation and
// emails the team that there is a server to set up. Email goes through Resend.
//
// Vercel environment variables:
//   STRIPE_WEBHOOK_SECRET  whsec_... from Stripe > Developers > Webhooks (or `stripe listen`)
//   RESEND_API_KEY         re_... from Resend > API Keys
//   EMAIL_FROM             e.g. Northbound Hosting <orders@northboundhosting.com>
//                          (its domain must be verified in Resend)
//   ORDER_NOTIFY_EMAIL     where new-order alerts go, comma-separated for several
//   EMAIL_REPLY_TO         optional, where customer replies go
//
// Stripe retries a webhook until it gets a 2xx. Each email carries an
// idempotency key built from the event id, so a retry never sends it twice.

const crypto = require('crypto');

const PLAN_NAMES = {
  game: 'Game', 'game-plus': 'Game Plus', 'game-pro': 'Game Pro',
  cloud: 'Cloud', 'cloud-plus': 'Cloud Plus', 'cloud-pro': 'Cloud Pro', enterprise: 'Enterprise',
};
const TOLERANCE_S = 300;

function send(res, status, body) {
  res.statusCode = status;
  res.setHeader('Content-Type', 'application/json');
  res.end(JSON.stringify(body));
}

async function rawBody(req) {
  // The signature covers the exact bytes Stripe sent, so read the stream
  // ourselves and never touch req.body (Vercel parses that lazily).
  const chunks = [];
  let size = 0;
  for await (const c of req) {
    size += c.length;
    if (size > 512 * 1024) throw new Error('body too large');
    chunks.push(Buffer.from(c));
  }
  return Buffer.concat(chunks).toString('utf8');
}

function verify(payload, header, secret, now = Math.floor(Date.now() / 1000)) {
  if (!header) return false;
  let t = null;
  const sigs = [];
  for (const part of header.split(',')) {
    const [k, v] = part.split('=');
    if (k === 't') t = Number(v);
    if (k === 'v1' && v) sigs.push(v);
  }
  if (!t || !sigs.length || Math.abs(now - t) > TOLERANCE_S) return false;
  const want = Buffer.from(
    crypto.createHmac('sha256', secret).update(`${t}.${payload}`).digest('hex'));
  return sigs.some((s) => {
    const got = Buffer.from(s);
    return got.length === want.length && crypto.timingSafeEqual(got, want);
  });
}

function esc(s) {
  return String(s).replace(/[&<>"']/g, (c) =>
    ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}

function money(cents, currency) {
  if (typeof cents !== 'number') return '';
  return new Intl.NumberFormat('en-US', { style: 'currency', currency: (currency || 'usd').toUpperCase() })
    .format(cents / 100);
}

async function resend(email, idempotencyKey) {
  const r = await fetch('https://api.resend.com/emails', {
    method: 'POST',
    headers: {
      Authorization: 'Bearer ' + process.env.RESEND_API_KEY,
      'Content-Type': 'application/json',
      'Idempotency-Key': idempotencyKey,
    },
    body: JSON.stringify(email),
  });
  if (!r.ok) {
    const data = await r.json().catch(() => ({}));
    throw new Error('Resend HTTP ' + r.status + ': ' + (data.message || data.name || ''));
  }
}

function customerEmail(o) {
  const lines = [
    `Thanks for your order${o.customerName ? ', ' + o.customerName : ''}.`,
    '',
    `Server name: ${o.serverName}`,
    `Plan: ${o.planName}${o.total ? `, ${o.total} a month` : ''}`,
    '',
    'Payment went through Stripe, which sends the receipt separately.',
    'We will email again with your server\'s address and login once it is set up.',
    '',
    'Reply to this email if anything looks wrong.',
    '',
    'Northbound Hosting',
  ];
  return {
    subject: `Order received: ${o.serverName}`,
    text: lines.join('\n'),
    html: lines.map((l) => (l ? `<p style="margin:0 0 4px">${esc(l)}</p>` : '<br>')).join('\n'),
  };
}

function teamEmail(o) {
  const lines = [
    `New order: ${o.planName} "${o.serverName}"`,
    '',
    `Customer: ${o.customerName || '(no name)'} <${o.email || 'no email'}>`,
    `Plan: ${o.plan}${o.total ? ` (${o.total}/mo)` : ''}`,
    `Server name: ${o.serverName}`,
    `Checkout session: ${o.sessionId}`,
    `Subscription: ${o.subscription || '(none)'}`,
    `Mode: ${o.livemode ? 'LIVE' : 'test'}`,
  ];
  return {
    subject: `${o.livemode ? '' : '[test] '}New order: ${o.planName}, ${o.serverName}`,
    text: lines.join('\n'),
  };
}

async function handler(req, res) {
  if (req.method !== 'POST') {
    res.setHeader('Allow', 'POST');
    return send(res, 405, { error: 'POST only' });
  }
  const secret = process.env.STRIPE_WEBHOOK_SECRET;
  if (!secret) return send(res, 503, { error: 'webhook not configured' });

  let payload;
  try { payload = await rawBody(req); } catch { return send(res, 400, { error: 'bad body' }); }
  if (!verify(payload, req.headers['stripe-signature'], secret)) {
    return send(res, 400, { error: 'bad signature' });
  }

  let event;
  try { event = JSON.parse(payload); } catch { return send(res, 400, { error: 'bad JSON' }); }

  // Only paid checkouts matter here; acknowledge everything else so Stripe stops retrying.
  if (event.type !== 'checkout.session.completed') return send(res, 200, { ignored: event.type });
  const s = event.data && event.data.object || {};
  if (s.payment_status !== 'paid' && s.payment_status !== 'no_payment_required') {
    return send(res, 200, { ignored: 'unpaid' });
  }

  const meta = s.metadata || {};
  const cd = s.customer_details || {};
  const o = {
    plan: meta.plan || '?',
    planName: PLAN_NAMES[meta.plan] || meta.plan || 'Unknown plan',
    serverName: meta.server_name || '(unnamed)',
    email: cd.email || s.customer_email || '',
    customerName: (cd.name || '').split(' ')[0],
    total: money(s.amount_total, s.currency),
    sessionId: s.id,
    subscription: typeof s.subscription === 'string' ? s.subscription : s.subscription && s.subscription.id,
    livemode: !!event.livemode,
  };

  if (!process.env.RESEND_API_KEY || !process.env.EMAIL_FROM) {
    console.error('stripe-webhook: RESEND_API_KEY or EMAIL_FROM not set; order', o.sessionId, 'not emailed');
    return send(res, 500, { error: 'email not configured' }); // Stripe will retry later
  }
  const from = process.env.EMAIL_FROM;
  const replyTo = process.env.EMAIL_REPLY_TO || undefined;
  const team = (process.env.ORDER_NOTIFY_EMAIL || '').split(',').map((x) => x.trim()).filter(Boolean);

  try {
    if (o.email) {
      await resend({ from, to: [o.email], reply_to: replyTo, ...customerEmail(o) }, `${event.id}-customer`);
    }
    if (team.length) {
      await resend({ from, to: team, reply_to: o.email || undefined, ...teamEmail(o) }, `${event.id}-team`);
    }
  } catch (e) {
    console.error('stripe-webhook:', e.message);
    return send(res, 502, { error: 'email failed' }); // Stripe will retry; idempotency keys stop duplicates
  }
  return send(res, 200, { emailed: true });
}

module.exports = handler;
module.exports.verify = verify;
