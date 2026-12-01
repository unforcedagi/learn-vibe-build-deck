// Showcase videos: each student's recorded final showcase talk, next to the gift film. Same access as
// the gift: only that student (or an instructor) may fetch it, a classmate gets 403 before the bucket
// is read, and /me and the instructor views carry it (with its night) only when one exists.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { DatabaseSync } from 'node:sqlite';
import { readFileSync } from 'node:fs';
import { createHash } from 'node:crypto';

const here = new URL('.', import.meta.url);
const worker = (await import(new URL('../src/index.js', here))).default;
const schema = readFileSync(new URL('../schema.sql', here), 'utf8');

function fakeD1() {
  const db = new DatabaseSync(':memory:');
  db.exec(schema);
  const stmt = (sql, args = []) => ({
    bind: (...a) => stmt(sql, a),
    first: async () => db.prepare(sql).get(...args) ?? null,
    all: async () => ({ results: db.prepare(sql).all(...args) }),
    run: async () => { const r = db.prepare(sql).run(...args); return { meta: { changes: r.changes } }; },
  });
  return { db, prepare: (sql) => stmt(sql) };
}

// objects: key -> { bytes, meta } (meta is R2 customMetadata).
function fakeR2(objects) {
  const sliceOf = (bytes, r) => {
    if (!r) return [0, bytes.length];
    if (r.suffix !== undefined) return [bytes.length - r.suffix, r.suffix];
    return [r.offset, r.length ?? bytes.length - r.offset];
  };
  return {
    gets: [],
    async get(key, opts) {
      this.gets.push(key);
      const o = objects[key];
      if (!o) return null;
      const [start, len] = sliceOf(o.bytes, opts?.range);
      return { size: o.bytes.length, range: opts?.range, customMetadata: o.meta, body: o.bytes.slice(start, start + len) };
    },
    async head(key) { const o = objects[key]; return o ? { size: o.bytes.length, customMetadata: o.meta } : null; },
    async list({ prefix, include }) {
      return {
        objects: Object.keys(objects).filter((k) => k.startsWith(prefix)).map((key) => ({
          key, ...(include?.includes('customMetadata') ? { customMetadata: objects[key].meta } : {}),
        })),
        truncated: false,
      };
    },
  };
}

const enc = (s) => new TextEncoder().encode(s);
const tok = (t) => createHash('sha256').update(t).digest('hex');
function setup() {
  const DB = fakeD1();
  const add = DB.db.prepare('INSERT INTO students (id, canvas_id, name, email, is_instructor) VALUES (?, ?, ?, ?, ?)');
  add.run(1, '101', 'Ana Example', 'ana@example.invalid', 0);
  add.run(2, '102', 'Bo Example', 'bo@example.invalid', 0);
  add.run(3, null, 'Teacher Example', 'teach@example.invalid', 1);
  add.run(4, '104', 'Cy Example', 'cy@example.invalid', 0);
  const ses = DB.db.prepare('INSERT INTO sessions (token_hash, student_id, expires_at) VALUES (?, ?, ?)');
  for (const [t, id] of [['tok-ana', 1], ['tok-bo', 2], ['tok-teach', 3], ['tok-cy', 4]]) ses.run(tok(t), id, '2099-01-01T00:00:00.000Z');
  // Ana has both videos (showcase on Nov 30); Bo has neither; Cy has a showcase with no day.
  const GIFTS = fakeR2({
    'gift/1.mp4': { bytes: enc('GIFT-gift-gift-gift!') },
    'showcase/1.mp4': { bytes: enc('0123456789abcdefghij'), meta: { day: '2026-11-30' } },
    'showcase/4.mp4': { bytes: enc('cy-showcase'), meta: {} },
  });
  return { DB, GIFTS, SITE_ORIGIN: 'https://cu.learnvibe.build' };
}

const get = (env, token, path, headers = {}) => worker.fetch(new Request('https://api.learnvibe.build' + path, {
  headers: { ...(token ? { Cookie: `lvb_session=${token}` } : {}), ...headers },
}), env);

test('the owner gets their own showcase, whole and by range', async () => {
  const env = setup();
  const res = await get(env, 'tok-ana', '/showcase-video/1');
  assert.equal(res.status, 200);
  assert.equal(res.headers.get('Content-Type'), 'video/mp4');
  assert.equal(res.headers.get('Cache-Control'), 'private, no-store');
  assert.equal(res.headers.get('Accept-Ranges'), 'bytes');
  assert.equal(await res.text(), '0123456789abcdefghij');
  const part = await get(env, 'tok-ana', '/showcase-video/1', { Range: 'bytes=2-5' });
  assert.equal(part.status, 206);
  assert.equal(part.headers.get('Content-Range'), 'bytes 2-5/20');
  assert.equal(part.headers.get('Content-Length'), '4');
  assert.equal(await part.text(), '2345');
  const tail = await get(env, 'tok-ana', '/showcase-video/1', { Range: 'bytes=15-' });
  assert.equal(tail.status, 206);
  assert.equal(tail.headers.get('Content-Range'), 'bytes 15-19/20');
  assert.equal(await tail.text(), 'fghij');
  assert.deepEqual(env.GIFTS.gets, ['showcase/1.mp4', 'showcase/1.mp4', 'showcase/1.mp4']);
});

test('signed out gets 401 and never touches the bucket', async () => {
  const env = setup();
  assert.equal((await get(env, null, '/showcase-video/1')).status, 401);
  assert.equal((await get(env, 'tok-nobody', '/showcase-video/1')).status, 401);
  assert.deepEqual(env.GIFTS.gets, []);
});

test("a classmate gets 403 for someone else's showcase, before the bucket is read", async () => {
  const env = setup();
  assert.equal((await get(env, 'tok-bo', '/showcase-video/1')).status, 403);
  assert.equal((await get(env, 'tok-bo', '/showcase-video/1', { Range: 'bytes=0-9' })).status, 403);
  // Same answer for an id with no video, so 403 vs 404 leaks nothing.
  assert.equal((await get(env, 'tok-ana', '/showcase-video/2')).status, 403);
  assert.deepEqual(env.GIFTS.gets, []);
});

test('an instructor can watch any student’s showcase', async () => {
  const env = setup();
  assert.equal((await get(env, 'tok-teach', '/showcase-video/1')).status, 200);
  assert.equal((await get(env, 'tok-teach', '/showcase-video/1', { Range: 'bytes=0-3' })).status, 206);
  assert.equal((await get(env, 'tok-teach', '/showcase-video/2')).status, 404);
});

test('the two routes read only their own keys, and path tricks reach nothing else', async () => {
  const env = setup();
  assert.equal(await (await get(env, 'tok-ana', '/gift/1')).text(), 'GIFT-gift-gift-gift!');
  assert.equal(await (await get(env, 'tok-ana', '/showcase-video/1')).text(), '0123456789abcdefghij');
  for (const p of ['/showcase-video/1.mp4', '/showcase-video/../1', '/showcase-video/1%2F..%2F2',
    '/showcase-video/-1', '/showcase-video/01x', '/showcase/1', '/showcase-video/', '/showcase-video/gift/1']) {
    assert.equal((await get(env, 'tok-ana', p)).status, 404, p);
  }
  assert.deepEqual(env.GIFTS.gets, ['gift/1.mp4', 'showcase/1.mp4']);
});

test('/me carries the showcase and its night only for a student who has one', async () => {
  const env = setup();
  const ana = await (await get(env, 'tok-ana', '/me')).json();
  assert.deepEqual(ana.showcase, { url: '/showcase-video/1', day: '2026-11-30' });
  assert.deepEqual(ana.gift, { url: '/gift/1' }, 'the gift is unchanged');
  const bo = await (await get(env, 'tok-bo', '/me')).json();
  assert.equal(bo.showcase, null);
  const cy = await (await get(env, 'tok-cy', '/me')).json();
  assert.deepEqual(cy.showcase, { url: '/showcase-video/4', day: null });
  // The instructor viewing as a student sees that student's, read-only.
  const asAna = await (await get(env, 'tok-teach', '/me?as=1')).json();
  assert.deepEqual(asAna.showcase, { url: '/showcase-video/1', day: '2026-11-30' });
});

test('a day that is not a plain date is left out', async () => {
  const env = setup();
  env.GIFTS = fakeR2({ 'showcase/1.mp4': { bytes: enc('x'), meta: { day: '<b>Nov 30</b>' } } });
  assert.deepEqual((await (await get(env, 'tok-ana', '/me')).json()).showcase, { url: '/showcase-video/1', day: null });
});

test('the instructor roster and student page say who has a showcase', async () => {
  const env = setup();
  const data = await (await get(env, 'tok-teach', '/instructor/data')).json();
  const byId = new Map(data.roster.map((s) => [s.id, s]));
  assert.deepEqual(byId.get(1).showcase, { url: '/showcase-video/1', day: '2026-11-30' });
  assert.deepEqual(byId.get(1).gift, { url: '/gift/1' });
  assert.equal(byId.get(2).showcase, null);
  assert.deepEqual(byId.get(4).showcase, { url: '/showcase-video/4', day: null });
  assert.equal(byId.get(4).gift, null);
  const page = await (await get(env, 'tok-teach', '/instructor/student?id=1')).json();
  assert.deepEqual(page.showcase, { url: '/showcase-video/1', day: '2026-11-30' });
  assert.equal((await (await get(env, 'tok-teach', '/instructor/student?id=2')).json()).showcase, null);
});

test('without the bucket, or with R2 down, nothing breaks', async () => {
  const env = setup();
  env.GIFTS.head = async () => { throw new Error('r2 down'); };
  env.GIFTS.list = async () => { throw new Error('r2 down'); };
  const me = await get(env, 'tok-ana', '/me');
  assert.equal(me.status, 200);
  assert.equal((await me.json()).showcase, null);
  const data = await get(env, 'tok-teach', '/instructor/data');
  assert.equal(data.status, 200);
  assert.ok((await data.json()).roster.every((s) => s.showcase === null));
  delete env.GIFTS;
  assert.equal((await (await get(env, 'tok-ana', '/me')).json()).showcase, null);
  assert.equal((await get(env, 'tok-ana', '/showcase-video/1')).status, 503);
});
