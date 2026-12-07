# northboundhosting

Northbound Hosting: game servers and cloud VMs on our own hardware.

| Folder | What it is |
|--------|------------|
| [`mesh/`](mesh/) | **nbmesh**, the agent that links every server: membership, health, RPC, placement and replicated backups over mutual TLS. See [mesh/README.md](mesh/README.md). |
| [`website/`](website/) | The public website (plain HTML and CSS, Hallmark Dusk theme). |

## Run the website locally

```bash
node dev.mjs
```

Then open http://localhost:3000. This serves `website/` and runs the
`website/api/` functions the way Vercel does. To try checkout with Stripe's
test mode, start it with a test key in the environment:

```bash
STRIPE_SECRET_KEY=sk_test_... SITE_URL=http://localhost:3000 node dev.mjs
```

## Payments and email

Orders go through **Stripe** Checkout and order emails through **Resend**.
Both run as Vercel functions in [`website/api/`](website/api/):

| File | What it does |
|------|--------------|
| `checkout.js` | Order form → Stripe Checkout page for the chosen plan. |
| `stripe-webhook.js` | Stripe calls it when a checkout is paid; it emails the customer a confirmation and the team a new-order alert. |

Set these in Vercel → Settings → Environment Variables, then redeploy:

| Variable | Example | From |
|----------|---------|------|
| `STRIPE_SECRET_KEY` | `sk_test_…` / `sk_live_…` | Stripe → Developers → API keys |
| `STRIPE_WEBHOOK_SECRET` | `whsec_…` | Stripe → Developers → Webhooks, after adding the endpoint below |
| `RESEND_API_KEY` | `re_…` | Resend → API Keys |
| `EMAIL_FROM` | `Northbound Hosting <orders@northboundhosting.com>` | any address on a domain verified in Resend |
| `ORDER_NOTIFY_EMAIL` | `you@…, dylan@…` | who gets new-order alerts |
| `EMAIL_REPLY_TO` | `support@northboundhosting.com` | optional |
| `SITE_URL` | `https://www.northboundhosting.com` | optional; the default |

One-time setup:

1. Create the seven plans: `STRIPE_SECRET_KEY=sk_test_… node scripts/stripe-setup.mjs`
   (again with the live key and `--live` when going live).
2. Stripe → Developers → Webhooks → add endpoint
   `https://www.northboundhosting.com/api/stripe-webhook`, event
   `checkout.session.completed`. Copy its signing secret into `STRIPE_WEBHOOK_SECRET`.
3. Resend → Domains → add `northboundhosting.com` and put the DNS records it
   shows into Cloudflare (DNS only, no proxy).

To test the webhook locally, run the dev server with all the variables above,
then forward Stripe's events to it with the Stripe CLI; `stripe listen` prints
the `whsec_…` to use as `STRIPE_WEBHOOK_SECRET`:

```bash
stripe listen --forward-to localhost:3001/api/stripe-webhook --events checkout.session.completed
```

## Run the mesh tests

```bash
cd mesh && python3 -m unittest discover -s tests -v
```

## Never commit

The cluster CA key (`ca.key`) and any node's `node.key`. They are ignored in `.gitignore`; the CA lives offline on the NAS.
