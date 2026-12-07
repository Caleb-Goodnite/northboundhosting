// Local dev server: serves website/ like Vercel does, including the /api functions.
//   node dev.mjs            -> http://localhost:3000
//   PORT=4000 node dev.mjs
// To try real checkout locally, start it with a Stripe *test* key in the environment:
//   STRIPE_SECRET_KEY=sk_test_... SITE_URL=http://localhost:3000 node dev.mjs
// Without one, the order form answers "checkout is not set up yet" (HTTP 503).
import http from 'node:http';
import fs from 'node:fs';
import path from 'node:path';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';

const root = path.join(path.dirname(fileURLToPath(import.meta.url)), 'website');
const require = createRequire(import.meta.url);
const port = Number(process.env.PORT) || 3000;
const types = {
  '.html': 'text/html; charset=utf-8', '.css': 'text/css', '.js': 'text/javascript',
  '.svg': 'image/svg+xml', '.json': 'application/json', '.png': 'image/png',
  '.jpg': 'image/jpeg', '.webp': 'image/webp', '.ico': 'image/x-icon',
};

http.createServer(async (req, res) => {
  const url = new URL(req.url, 'http://localhost');
  const rel = path.normalize(decodeURIComponent(url.pathname)).replace(/^(\.\.[/\\])+/, '');
  console.log(req.method, url.pathname);

  // /api/<name> -> website/api/<name>.js, reloaded on every request so edits show up.
  if (rel.startsWith('/api/')) {
    const file = path.join(root, rel.replace(/\.js$/, '') + '.js');
    if (!file.startsWith(path.join(root, 'api')) || !fs.existsSync(file)) {
      res.statusCode = 404; return res.end('no such function');
    }
    delete require.cache[file];
    try { return await require(file)(req, res); }
    catch (e) { console.error(e); res.statusCode = 500; return res.end('function crashed'); }
  }

  let file = path.join(root, rel);
  if (!file.startsWith(root)) { res.statusCode = 403; return res.end(); }
  if (fs.existsSync(file) && fs.statSync(file).isDirectory()) file = path.join(file, 'index.html');
  if (req.method !== 'GET' && req.method !== 'HEAD') { res.statusCode = 405; return res.end(); }
  fs.readFile(file, (err, data) => {
    if (err) { res.statusCode = 404; return res.end('not found'); }
    res.setHeader('Content-Type', types[path.extname(file)] || 'application/octet-stream');
    res.setHeader('Cache-Control', 'no-store'); // always show the latest edit
    res.end(req.method === 'HEAD' ? undefined : data);
  });
}).listen(port, () => console.log(`Northbound dev server: http://localhost:${port}`));
