// Partner Hub · hosted backend (Cloudflare Worker + one SQLite-backed Durable Object).
// The Durable Object is the single source of truth: accounts, sessions, documents, files and the audit log.
// Every read and write is checked against the caller's role on the server.
import { DurableObject } from 'cloudflare:workers';
import puppeteer from '@cloudflare/puppeteer';

const JSON_HEADERS = { 'content-type': 'application/json; charset=utf-8', 'cache-control': 'no-store' };
const SECURITY_HEADERS = { 'x-frame-options': 'DENY', 'referrer-policy': 'same-origin', 'x-content-type-options': 'nosniff' };
const json = (obj, status = 200, headers = {}) => new Response(JSON.stringify(obj), { status, headers: { ...JSON_HEADERS, ...SECURITY_HEADERS, ...headers } });
const fail = (code, message, status = 400) => json({ code, message }, status);
const ACCEPTED_TYPES = new Set(['image/png', 'image/jpeg', 'image/webp', 'image/gif', 'application/pdf', 'application/json', 'text/csv', 'text/plain', 'text/markdown']);
const CHUNK = 1024 * 1024;
const MAX_FILE = 20 * 1024 * 1024;
const PBKDF2_ITER = 100000;
const SESSION_DAYS = 30;
const enc = new TextEncoder();

// Agency-internal working files (the raw creator list behind a masterfile import): never served to customers. Mirrors agencyOnlyFile in src/core.js.
const agencyOnlyFile = f => !!f && (f.folder === 'Masterfile Imports' || f.kind === 'masterfile');
const LAZY = new Set(['filetext']); // large collections fetched on demand, not pushed in sync
function csp(host) {
  return ["default-src 'self'", "script-src 'self' 'unsafe-inline' https://cdnjs.cloudflare.com", "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com",
    "font-src https://fonts.gstatic.com", "img-src 'self' data: blob:", "connect-src 'self' wss://" + host + ' ws://' + host, "worker-src 'self' blob:",
    "frame-ancestors 'none'", "base-uri 'self'", "form-action 'self'", "object-src 'none'"].join('; ');
}

export default {
  async fetch(req, env) {
    const url = new URL(req.url);
    if (url.pathname.startsWith('/api/') || url.pathname.startsWith('/_blob/') || url.pathname === '/ws') {
      const stub = env.WORKSPACE.get(env.WORKSPACE.idFromName('main'));
      return stub.fetch(req);
    }
    const res = await env.ASSETS.fetch(req);
    const out = new Response(res.body, res);
    for (const [k, v] of Object.entries(SECURITY_HEADERS)) out.headers.set(k, v);
    if ((out.headers.get('content-type') || '').includes('text/html')) {
      out.headers.set('content-security-policy', csp(url.host));
      out.headers.set('cache-control', 'no-cache');
      out.headers.set('permissions-policy', 'camera=(), microphone=(), geolocation=()');
    }
    if (url.protocol === 'https:') out.headers.set('strict-transport-security', 'max-age=31536000');
    return out;
  },
};

/* ---------------- helpers ---------------- */
const b64e = u8 => { let s = ''; for (let i = 0; i < u8.length; i += 0x8000) s += String.fromCharCode.apply(null, u8.subarray(i, i + 0x8000)); return btoa(s); };
const b64d = s => { const bin = atob(s); const u = new Uint8Array(bin.length); for (let i = 0; i < bin.length; i++) u[i] = bin.charCodeAt(i); return u; };
const hex = buf => Array.from(new Uint8Array(buf)).map(b => b.toString(16).padStart(2, '0')).join('');
const sha256 = async data => hex(await crypto.subtle.digest('SHA-256', typeof data === 'string' ? enc.encode(data) : data));
// A short, safe message from a provider error body (never echoes request data).
const upstreamMsg = (r, label) => { const b = r.body || {}; const e = b.error || {}; const m = (typeof e === 'string' ? e : e.message) || b.message || r.error || ''; return label + (r.status ? ' ' + r.status : '') + (m ? ': ' + String(m).slice(0, 240) : ''); };
const rid = (n = 12) => { const a = 'abcdefghijklmnopqrstuvwxyz0123456789'; const r = crypto.getRandomValues(new Uint8Array(n)); let s = ''; for (const x of r) s += a[x % 36]; return s; };
const nowIso = () => new Date().toISOString();
const clone = v => v === undefined ? undefined : JSON.parse(JSON.stringify(v));
// Storage details of an audit event (hash, container, asset, file version) are agency-internal (same keys as eventMeta in core.js).
const AGENCY_META = ['sha256', 'container', 'assetId', 'verified'];
// A creator reaches the customer once it was sent for review (state past draft, or a submitted round, or content
// already assigned). A removed creator stays only while one of its pieces is live (results keep counting).
function customerSeesCreator(d) {
  const asg = Object.values(d.assignments || {}).filter(a => a && !a.removed);
  if (d.removed) return asg.some(a => a.publish && a.publish.status === 'live');
  return !!((d.state && d.state !== 'draft') || d.submittedRound || asg.length);
}
function customerEvent(e) {
  if (!e.meta || typeof e.meta !== 'object') return e;
  const m = Object.assign({}, e.meta); for (const k of AGENCY_META) delete m[k]; if (/^file\./.test(e.act || '')) delete m.version;
  const c = Object.assign({}, e); if (Object.keys(m).length) c.meta = m; else delete c.meta; return c;
}
const normEmail = e => String(e || '').trim().toLowerCase();
const normCode = c => String(c || '').toUpperCase().replace(/[^A-Z0-9]/g, '');
// Only the values in this write are checked, so older stored values never block an unrelated update.
function erValuesOk(data) {
  for (const x of Object.values((data && data.platforms) || {})) {
    if (!x || typeof x !== 'object' || x.er === undefined || x.er === null) continue;
    if (typeof x.er !== 'number' || !isFinite(x.er) || x.er < 0 || x.er > 100) return false;
  }
  return true;
}
const MEMBER_SELF_KEYS = ['name', 'updatedAt'];
const onlyKeys = (obj, keys) => obj && typeof obj === 'object' && !Array.isArray(obj) && Object.keys(obj).every(k => keys.includes(k));
const PATH_RE = /^[A-Za-z0-9_\-.~:@+]{1,200}(\/[A-Za-z0-9_\-.~:@+]{1,200}){1,15}$/;
// Post links (same rules as postKey/isLoginLink in src/core.js): one key per post, sign-in pages are not posts.
function postKey(u) {
  let x; try { x = new URL(String(u || '').trim()); } catch (e) { return ''; }
  return x.hostname.toLowerCase().replace(/^(www|m)\./, '') + x.pathname.toLowerCase().replace(/\/reels\//, '/reel/').replace(/\/+$/, '');
}
const isLoginLink = u => /^(instagram\.com\/(accounts|challenge)(\/|$)|tiktok\.com\/login(\/|$))/.test(postKey(u));
// A creator's live pieces in one project (one influencer doc) never share a post link; a newly written link is never a sign-in page.
function postLinkError(written, next) {
  const as = (next && next.assignments) || {};
  for (const [aid, w] of Object.entries((written && written.assignments) || {})) {
    const url = w && w.publish && w.publish.url; if (!url) continue;
    if (isLoginLink(url)) return 'That is a sign-in page, not a post link.';
    const k = postKey(url); const a = as[aid];
    if (!k || !a || a.removed || !a.publish || a.publish.status !== 'live') continue;
    for (const [oid, o] of Object.entries(as)) if (oid !== aid && o && !o.removed && o.publish && o.publish.status === 'live' && postKey(o.publish.url) === k) return 'This post link is already saved for another piece of this creator.';
  }
  return '';
}
function deepMerge(a, b) {
  const out = Object.assign({}, a);
  for (const k of Object.keys(b)) {
    const v = b[k];
    if (v && typeof v === 'object' && !Array.isArray(v) && out[k] && typeof out[k] === 'object' && !Array.isArray(out[k])) out[k] = deepMerge(out[k], v);
    else out[k] = clone(v);
  }
  return out;
}
async function hashPassword(pw, saltB64) {
  const key = await crypto.subtle.importKey('raw', enc.encode(pw), 'PBKDF2', false, ['deriveBits']);
  const bits = await crypto.subtle.deriveBits({ name: 'PBKDF2', hash: 'SHA-256', salt: b64d(saltB64), iterations: PBKDF2_ITER }, key, 256);
  return b64e(new Uint8Array(bits));
}
function safeEqual(a, b) { if (a.length !== b.length) return false; let r = 0; for (let i = 0; i < a.length; i++) r |= a.charCodeAt(i) ^ b.charCodeAt(i); return r === 0; }
function cookieOf(req, name) { const c = req.headers.get('cookie') || ''; for (const part of c.split(/;\s*/)) { const i = part.indexOf('='); if (i > 0 && part.slice(0, i) === name) return decodeURIComponent(part.slice(i + 1)); } return null; }
// Audit log writes by everyone but the agency owner and admins (PH-074): only day-shard documents
// (audit/<yyyymmdd>_<NN>, a day from the last 30 up to tomorrow), only the shard fields, a few small events per write,
// each dated on that day. Customer events must name one of their own partnerships and be one of the things a
// customer does in the app (approvals, comments, final approval, downloads, exports, managing their own members).
const AUDIT_DOC_RE = /^(\d{4})(\d{2})(\d{2})_(\d{2})$/;
const AUDIT_EVENT_KEYS = ['id', 'at', 'by', 'role', 'act', 'text', 'pid', 'prid', 'ref', 'refName', 'scope', 'meta'];
const AUDIT_EVENT_MAX = 2048;
const CUSTOMER_ACTS = new Set(['influencer.approve', 'influencer.comment', 'influencer.request_change', 'influencer.resolve',
  'preview.approve', 'preview.comment', 'preview.request_change', 'preview.resolve', 'masterfile.final_approve',
  'file.download', 'dashboard.export', 'member.invite', 'member.invite_sent', 'member.code', 'member.role', 'member.revoke',
  'member.reinstate', 'member.join']);
function auditWriteOk(acc, op, id, data) {
  const m = AUDIT_DOC_RE.exec(String(id || '')); if (!m) return false;
  const day = m[1] + '-' + m[2] + '-' + m[3]; const t = Date.parse(day + 'T00:00:00Z');
  if (!(t >= Date.now() - 31 * 86400000 && t <= Date.now() + 86400000)) return false;
  if (op === 'set') { if (!onlyKeys(data, ['date', 'shard', 'createdAt', 'events']) || data.date !== day || data.shard !== +m[4]) return false; }
  else if (!onlyKeys(data, ['events'])) return false;
  const evs = data.events; if (!evs || typeof evs !== 'object' || Array.isArray(evs)) return false;
  const list = Object.values(evs); if (!list.length || list.length > 20) return false;
  for (const e of list) {
    if (!e || typeof e !== 'object' || Array.isArray(e) || !onlyKeys(e, AUDIT_EVENT_KEYS)) return false;
    if (typeof e.act !== 'string' || typeof e.at !== 'string' || e.at.slice(0, 10) !== day) return false;
    if (JSON.stringify(e).length > AUDIT_EVENT_MAX) return false;
    if (acc.type === 'customer' && (typeof e.pid !== 'string' || !acc.accounts[e.pid] || e.scope === 'agency' || !CUSTOMER_ACTS.has(e.act) || e.act.startsWith('finance.'))) return false;
  }
  return true;
}
const decidedOk = (d, uid) => onlyKeys(d, ['by', 'role', 'at']) && d.by === uid;
// Customers may add their own comments and mark existing ones resolved, never rewrite someone else's text.
function commentsOk(next, cur, uid) {
  if (!next || typeof next !== 'object' || Array.isArray(next)) return false;
  for (const [id, c] of Object.entries(next)) {
    if (!c || typeof c !== 'object') return false;
    if (cur && cur[id]) { if (!onlyKeys(c, ['resolved', 'resolvedBy', 'resolvedAt']) || (c.resolvedBy && c.resolvedBy !== uid)) return false; }
    else if (!onlyKeys(c, ['text', 'kind', 'resolved', 'round', 'version', 'by', 'role', 'at']) || c.by !== uid || typeof c.text !== 'string' || c.text.length > 5000) return false;
  }
  return true;
}
// Customers never choose who, as what or when: new comments, resolutions and decisions carry the caller, 'customer'
// and the server's time, whatever the request says (PH-076). Runs after canWrite, on the request body only.
function stampCustomerWrite(data, cur, uid) {
  const at = nowIso(); const who = { by: uid, role: 'customer', at };
  const comments = (next, old) => { for (const [id, c] of Object.entries(next || {})) { if (old && old[id]) { if (c.resolved === true) { c.resolvedBy = uid; c.resolvedAt = at; } } else Object.assign(c, who); } };
  if (data.decided) data.decided = Object.assign({}, who);
  comments(data.comments, cur.comments);
  for (const [aid, a] of Object.entries(data.assignments || {})) {
    const rv = a && a.review; if (!rv) continue; const crv = (((cur.assignments || {})[aid] || {}).review) || {};
    if (rv.decided) rv.decided = Object.assign({}, who);
    comments(rv.comments, crv.comments);
  }
}
const num = (...vals) => { for (const v of vals) { if (v === null || v === undefined || v === '') continue; const n = Number(v); if (isFinite(n)) return n; } return null; };

/* ---------------- the workspace ---------------- */
export class Workspace extends DurableObject {
  constructor(ctx, env) {
    super(ctx, env);
    this.sql = ctx.storage.sql;
    this.env = env;
    try { ctx.setWebSocketAutoResponse(new WebSocketRequestResponsePair('ping', 'pong')); } catch (e) { }
    ctx.blockConcurrencyWhile(async () => { this.migrate(); await this.seed(); });
  }
  q(sql, ...args) { return this.sql.exec(sql, ...args).toArray(); }
  one(sql, ...args) { const r = this.q(sql, ...args); return r.length ? r[0] : null; }
  migrate() {
    this.sql.exec(`CREATE TABLE IF NOT EXISTS users(id TEXT PRIMARY KEY, email TEXT UNIQUE, name TEXT, pw TEXT, salt TEXT, is_owner INTEGER DEFAULT 0, created_at TEXT, disabled INTEGER DEFAULT 0);
      CREATE TABLE IF NOT EXISTS sessions(tok TEXT PRIMARY KEY, user_id TEXT, expires INTEGER, created_at TEXT);
      CREATE TABLE IF NOT EXISTS docs(path TEXT PRIMARY KEY, col TEXT, data TEXT, version INTEGER, seq INTEGER, deleted INTEGER DEFAULT 0);
      CREATE INDEX IF NOT EXISTS docs_seq ON docs(seq);
      CREATE TABLE IF NOT EXISTS blobs(id TEXT, idx INTEGER, data BLOB, PRIMARY KEY(id, idx));
      CREATE TABLE IF NOT EXISTS blob_meta(id TEXT PRIMARY KEY, type TEXT, size INTEGER, created_at TEXT, created_by TEXT);
      CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT);
      CREATE TABLE IF NOT EXISTS throttle(k TEXT PRIMARY KEY, n INTEGER, until INTEGER);`);
  }
  async seed() {
    if (this.one('SELECT id FROM users LIMIT 1')) return;
    let seed = null;
    try { seed = JSON.parse(this.env.SEED || 'null'); } catch (e) { seed = null; }
    if (!seed || !seed.owner) return;
    const ownerId = 'u_' + rid(22), custId = 'u_' + rid(22), pid = rid(), invId = rid();
    this.sql.exec('INSERT INTO users(id,email,name,pw,salt,is_owner,created_at) VALUES(?,?,?,?,?,1,?)', ownerId, normEmail(seed.owner.email), seed.owner.name, seed.owner.hash, seed.owner.salt, nowIso());
    this.putDoc('settings/workspace', { agencyName: seed.agencyName || 'Games Medya', ownerId, createdAt: nowIso() });
    if (seed.customer) {
      this.sql.exec('INSERT INTO users(id,email,name,pw,salt,is_owner,created_at) VALUES(?,?,?,?,?,0,?)', custId, normEmail(seed.customer.email), seed.customer.name, seed.customer.hash, seed.customer.salt, nowIso());
      this.putDoc('partnerships/' + pid, { name: seed.customerCompany || 'Unilever', status: 'active', msas: {}, summary: null, createdAt: nowIso(), createdBy: ownerId });
      this.putDoc('invites/' + invId, { email: normEmail(seed.customer.email), accountType: 'customer', accountId: pid, role: 'admin', status: 'accepted', codeHash: '', invitedBy: ownerId, createdAt: nowIso(), acceptedBy: custId, acceptedAt: nowIso(), verifiedVia: 'seed' });
      this.putDoc('members/' + custId, { inviteIds: { [invId]: true }, email: normEmail(seed.customer.email), joinedAt: nowIso() });
    }
    this.audit({ by: ownerId, role: 'agency:owner', act: 'workspace.create', scope: 'agency', text: 'Workspace created with the agency owner account' + (seed.customer ? ' and the ' + (seed.customerCompany || 'Unilever') + ' customer account' : '') });
  }

  /* ---------- documents ---------- */
  nextSeq() { const r = this.one("SELECT v FROM meta WHERE k='seq'"); const n = (r ? +r.v : 0) + 1; this.sql.exec("INSERT INTO meta(k,v) VALUES('seq',?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", String(n)); return n; }
  getDoc(path) { const r = this.one('SELECT data, version, deleted FROM docs WHERE path=?', path); if (!r || r.deleted) return null; return { data: JSON.parse(r.data), version: r.version }; }
  putDoc(path, data) {
    const seq = this.nextSeq(); const col = path.split('/').slice(0, -1).join('/');
    const cur = this.one('SELECT version, data, deleted FROM docs WHERE path=?', path); const version = (cur ? cur.version : 0) + 1;
    const prev = col === 'projects' && cur && !cur.deleted ? JSON.parse(cur.data) : null;
    this.sql.exec('INSERT INTO docs(path,col,data,version,seq,deleted) VALUES(?,?,?,?,?,0) ON CONFLICT(path) DO UPDATE SET data=excluded.data, version=excluded.version, seq=excluded.seq, deleted=0', path, col, JSON.stringify(data), version, seq);
    this.dirty = true; this.lastWrite = true; this.trashCache = null;
    this.sql.exec("INSERT INTO meta(k,v) VALUES('lastWrite',?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", nowIso());
    // A project moving into or out of the trash changes what customers may read of its creators and files:
    // re-stamp them (same version, new seq) so open customer sessions drop or regain them on the next sync.
    if (col === 'projects' && (prev && prev.status === 'trashed') !== (data && data.status === 'trashed')) {
      this.sql.exec("UPDATE docs SET seq=? WHERE col IN ('influencers','files') AND deleted=0 AND json_extract(data,'$.projectId')=?", this.nextSeq(), path.split('/').pop());
    }
    return { version, seq };
  }
  delDoc(path) { const seq = this.nextSeq(); this.sql.exec("UPDATE docs SET deleted=1, data='null', seq=?, version=version+1 WHERE path=?", seq, path); this.dirty = true; this.trashCache = null; return { seq }; }
  // Ids of projects in the trash (cached until the next write).
  trashedProjects() {
    if (!this.trashCache) this.trashCache = new Set(this.q("SELECT path FROM docs WHERE col='projects' AND deleted=0 AND json_extract(data,'$.status')='trashed'").map(r => r.path.split('/').pop()));
    return this.trashCache;
  }
  // The trash is agency-only: a trashed project, its creators, its files (and their text) and trashed files never reach customers.
  inTrash(col, id, data) {
    const T = this.trashedProjects();
    if (col === 'projects') return data.status === 'trashed' || T.has(id);
    if (col === 'influencers') return T.has(data.projectId);
    if (col === 'files') return data.status === 'trashed' || T.has(data.projectId);
    if (col === 'filetext') { const f = this.getDoc('files/' + (data.fileId || id)); return !!f && this.inTrash('files', f.data.id, f.data); }
    return false;
  }
  broadcast() {
    if (!this.dirty) return; this.dirty = false;
    const msg = JSON.stringify({ t: 'chg', at: Date.now() });
    for (const ws of this.ctx.getWebSockets()) { try { ws.send(msg); } catch (e) { } }
  }
  audit(ev) {
    const at = nowIso(); const day = at.slice(0, 10).replace(/-/g, '');
    const e = Object.assign({ at }, ev); const id = Date.now().toString(36) + rid(5);
    for (let shard = 0; shard < 50; shard++) {
      const path = 'audit/' + day + '_' + String(shard).padStart(2, '0');
      const cur = this.getDoc(path);
      if (!cur) { this.putDoc(path, { date: at.slice(0, 10), shard, createdAt: at, events: { [id]: e } }); return; }
      if (Object.keys(cur.data.events || {}).length < 600) { cur.data.events = Object.assign(cur.data.events || {}, { [id]: e }); this.putDoc(path, cur.data); return; }
    }
  }

  /* ---------- identity & access ---------- */
  async sessionUser(req) {
    const tok = cookieOf(req, 'ph_session'); if (!tok) return null;
    const row = this.one('SELECT s.user_id, s.expires, u.id, u.email, u.name, u.is_owner, u.disabled FROM sessions s JOIN users u ON u.id = s.user_id WHERE s.tok = ?', await sha256(tok));
    if (!row || row.expires < Date.now() || row.disabled) return null;
    return { id: row.id, email: row.email, name: row.name, is_owner: !!row.is_owner };
  }
  // Roles: agency owner | admin | member (edit or view); customer per account: admin | edit | view.
  // Legacy customer roles: approver = edit, viewer = view.
  access(user) {
    if (!user) return { type: null, accounts: {} };
    if (user.is_owner) return { type: 'agency', role: 'owner', perm: 'edit', accounts: {} };
    const mem = this.getDoc('members/' + user.id);
    const ids = mem ? Object.keys(mem.data.inviteIds || {}) : [];
    let agency = null; const accounts = {};
    const rank = { view: 1, edit: 2, admin: 3 };
    for (const id of ids) {
      const inv = this.getDoc('invites/' + id); if (!inv) continue; const i = inv.data;
      if (i.status !== 'accepted' || i.acceptedBy !== user.id) continue;
      const lvl = i.role === 'admin' ? 'admin' : i.role === 'viewer' ? 'view' : i.role === 'approver' ? 'edit' : (i.access === 'view' ? 'view' : 'edit');
      if (i.accountType === 'agency') { if (!agency || rank[lvl] > rank[agency]) agency = lvl; }
      else { const p = this.getDoc('partnerships/' + i.accountId); if (p && (p.data.status || 'active') === 'active' && (!accounts[i.accountId] || rank[lvl] > rank[accounts[i.accountId]])) accounts[i.accountId] = lvl; }
    }
    if (agency) return { type: 'agency', role: agency === 'admin' ? 'admin' : 'member', perm: agency === 'view' ? 'view' : 'edit', accounts: {} };
    if (Object.keys(accounts).length) return { type: 'customer', accounts };
    return { type: null, accounts: {} };
  }
  agencyAdmin(acc) { return acc.type === 'agency' && (acc.role === 'owner' || acc.role === 'admin'); }
  agencyEdit(acc) { return acc.type === 'agency' && (acc.role === 'owner' || acc.role === 'admin' || acc.perm === 'edit'); }
  readFilter(acc, user, path, data) {
    const [col, id] = path.split('/');
    if (col === 'finance') return this.agencyAdmin(acc) ? data : undefined;
    if (acc.type === 'agency') {
      if (this.agencyAdmin(acc)) return data;
      // Agency members: no invitation code hashes, no budget lines from the brief summary.
      if (col === 'invites') { const c = Object.assign({}, data); delete c.codeHash; return c; }
      if (col === 'partnerships' && data.summary && data.summary.data && data.summary.data.budget) { const c = clone(data); c.summary.data.budget = ''; return c; }
      return data;
    }
    if (col === 'settings') { const c = Object.assign({}, data); return c; }
    if (col === 'members') return id === user.id ? data : undefined;
    if (col === 'invites') {
      const mine = data.email === user.email;
      const acct = acc.type === 'customer' && data.accountType === 'customer' && acc.accounts[data.accountId];
      if (!mine && !acct) return undefined;
      const c = Object.assign({}, data); delete c.codeHash;
      if (mine && data.accountType === 'customer') { const pd = this.getDoc('partnerships/' + data.accountId); if (pd) c.accountName = pd.data.name; }
      return c;
    }
    if (acc.type !== 'customer') return undefined;
    if (this.inTrash(col, id, data)) return undefined;
    if (col === 'audit') { const T = this.trashedProjects(); data = Object.assign({}, data, { events: Object.fromEntries(Object.entries(data.events || {}).filter(([, e]) => !(e && e.prid && T.has(e.prid)))) }); }
    const A = acc.accounts;
    // Agency-internal working files, their text index and their upload events never reach customers.
    if (col === 'files' && agencyOnlyFile(data)) return undefined;
    // Failed and unfinished uploads are the agency's to retry; customers see a file once it is stored (PH-071).
    if (col === 'files' && (data.status === 'failed' || data.status === 'uploading')) return undefined;
    if (col === 'filetext') { const fd = (this.getDoc('files/' + (data.fileId || id)) || {}).data; if (agencyOnlyFile(fd) || (fd && (fd.status === 'failed' || fd.status === 'uploading'))) return undefined; }
    if (col === 'audit') data = Object.assign({}, data, { events: Object.fromEntries(Object.entries(data.events || {}).filter(([, e]) => !(e && agencyOnlyFile(e.meta)))) });
    if (col === 'partnerships') { if (!A[id]) return undefined; const c = clone(data); if (c.summary && c.summary.data) c.summary.data.budget = ''; return c; }
    if (col === 'influencers') {
      if (!A[data.partnershipId]) return undefined;
      // Creators the agency never sent for review, and removed creators without live results, stay agency-internal.
      if (!customerSeesCreator(data)) return undefined;
      // Where a number came from (fetched or typed by the agency) is agency-internal.
      const c = clone(data);
      for (const k of Object.keys(c.platforms || {})) { const x = c.platforms[k]; if (x && typeof x === 'object') { delete x.fetched; delete x.fSource; delete x.erSource; } }
      return c;
    }
    if (col === 'projects' || col === 'files' || col === 'filetext') return A[data.partnershipId] ? data : undefined;
    if (col === 'audit') { const ev = {}; for (const [k, e] of Object.entries(data.events || {})) if (e && e.pid && A[e.pid] && e.scope !== 'agency' && e.act !== 'file.upload_failed') ev[k] = customerEvent(e); return Object.assign({}, data, { events: ev }); }
    return undefined;
  }
  canWrite(acc, user, op, path, data, cur) {
    const [col, id] = path.split('/');
    const isAg = acc.type === 'agency', owner = isAg && acc.role === 'owner', admin = this.agencyAdmin(acc);
    if (col === 'finance') return admin;
    if (col === 'audit') {
      if (op === 'delete') return false;
      if (!acc.type) return false;
      if (op === 'set' && cur) return admin;
      if (!admin && !auditWriteOk(acc, op, id, data)) return false;
      for (const [k, e] of Object.entries((data && data.events) || {})) {
        if (!e || typeof e !== 'object') return false;
        if (cur && cur.data.events && cur.data.events[k] && !admin) return false;
        if (acc.type === 'customer' && e.pid && !acc.accounts[e.pid]) return false;
      }
      return op !== 'update' || onlyKeys(data, ['events']);
    }
    // Members: the owner manages any record; everyone else may only update a display name on their own. Invitations
    // (inviteIds), email and join dates are written by the server's accept flow only (PH-061).
    if (col === 'members') return owner || (id === user.id && op === 'update' && !!cur && onlyKeys(data, MEMBER_SELF_KEYS) && (data.name === undefined || (typeof data.name === 'string' && data.name.length <= 120)));
    if (col === 'settings') return admin;
    if (col === 'invites') {
      if (admin) return true;
      if (acc.type === 'customer' && op !== 'delete') { const t = Object.assign({}, cur ? cur.data : {}, data); return t.accountType === 'customer' && acc.accounts[t.accountId] === 'admin' && (!data.status || ['pending', 'revoked', 'accepted'].includes(data.status)) && (!data.acceptedBy || (cur && cur.data.acceptedBy === data.acceptedBy)); }
      return false;
    }
    if (isAg) return this.agencyEdit(acc);
    if (acc.type !== 'customer' || op !== 'update' || !cur) return false;
    const r = acc.accounts[cur.data.partnershipId];
    if (r !== 'admin' && r !== 'edit') return false;
    if (col === 'projects') return onlyKeys(data, ['masterfile', 'updatedAt']) && onlyKeys(data.masterfile || {}, ['status', 'approvedAt', 'approvedBy', 'approvedRole']) && (!data.masterfile || !data.masterfile.status || data.masterfile.status === 'approved') && (cur.data.masterfile || {}).status === 'in_review';
    if (col === 'influencers') {
      if (!onlyKeys(data, ['state', 'decided', 'comments', 'assignments', 'updatedAt'])) return false;
      const mf = ((this.getDoc('projects/' + cur.data.projectId) || { data: {} }).data.masterfile) || {};
      if (data.state) { if (!['approved', 'commented'].includes(data.state) || mf.status !== 'in_review' || cur.data.state === 'draft') return false; }
      if (data.decided && !decidedOk(data.decided, user.id)) return false;
      if (data.comments && !commentsOk(data.comments, cur.data.comments, user.id)) return false;
      // A new change request on a creator only while the masterfile is in review; resolving stays allowed (PH-053).
      if (data.comments && mf.status !== 'in_review' && Object.entries(data.comments).some(([k, c]) => !(cur.data.comments || {})[k] && c.kind !== 'note')) return false;
      for (const [aid, a] of Object.entries(data.assignments || {})) {
        const ca = (cur.data.assignments || {})[aid]; if (!ca || ca.removed) return false;
        if (!onlyKeys(a, ['review'])) return false;
        const rv = a.review || {}; const crv = ca.review || {};
        if (!onlyKeys(rv, ['status', 'decided', 'comments'])) return false;
        if (rv.status && (!['approved', 'changes'].includes(rv.status) || crv.status !== 'submitted')) return false;
        if (rv.decided && !decidedOk(rv.decided, user.id)) return false;
        if (rv.comments && !commentsOk(rv.comments, crv.comments, user.id)) return false;
      }
      return true;
    }
    return false;
  }

  /* ---------- request router ---------- */
  async fetch(req) {
    const url = new URL(req.url); const p = url.pathname; const m = req.method;
    try {
      if (m !== 'GET' && m !== 'HEAD' && p !== '/ws') {
        const origin = req.headers.get('origin');
        if (origin && origin !== url.origin) return fail('forbidden', 'Cross-site request refused.', 403);
      }
      if (p === '/api/login' && m === 'POST') return await this.login(req);
      if (p === '/api/register' && m === 'POST') return await this.register(req);
      if (p === '/api/health') return this.health();
      const user = await this.sessionUser(req);
      if (!user) return fail('unauthenticated', 'Sign in to continue.', 401);
      if (p === '/ws') {
        if (req.headers.get('upgrade') !== 'websocket') return fail('bad_request', 'Expected a WebSocket.', 426);
        const pair = new WebSocketPair(); this.ctx.acceptWebSocket(pair[1], [user.id]);
        return new Response(null, { status: 101, webSocket: pair[0] });
      }
      if (p === '/api/logout' && m === 'POST') { const tok = cookieOf(req, 'ph_session'); if (tok) this.sql.exec('DELETE FROM sessions WHERE tok=?', await sha256(tok)); return json({ ok: true }, 200, { 'set-cookie': 'ph_session=; Path=/; HttpOnly; Secure; SameSite=Lax; Max-Age=0' }); }
      if (p === '/api/me') return json({ id: user.id, name: user.name, email: user.email, isOwner: user.is_owner, access: this.access(user), features: this.features() });
      if (p === '/api/password' && m === 'POST') return await this.changePassword(req, user);
      if (p === '/api/profiles' && m === 'POST') return await this.profiles(req, user);
      if (p === '/api/db/sync') return this.sync(user, +url.searchParams.get('since') || 0);
      if (p === '/api/db/doc') return this.readDoc(user, url.searchParams.get('path'));
      if (p === '/api/db/list') return this.listCol(user, url.searchParams.get('col'));
      if (p === '/api/db/op' && m === 'POST') { const r = await this.op(req, user); this.broadcast(); return r; }
      if (p === '/api/invites/redeem' && m === 'POST') { const r = await this.redeem(req, user); this.broadcast(); return r; }
      if (p === '/api/invites/accept' && m === 'POST') { const r = await this.acceptById(req, user); this.broadcast(); return r; }
      if (p === '/api/assets' && m === 'POST') return await this.upload(req, user);
      if (p === '/api/assets' && m === 'GET') return this.listAssets(user);
      if (p.startsWith('/api/assets/') && m === 'DELETE') return this.deleteAsset(user, p.slice(12));
      if (p.startsWith('/_blob/')) return this.serveBlob(user, p.slice(7));
      if (p === '/api/claude' && m === 'POST') return await this.claude(req, user);
      if (p === '/api/social/profile' && m === 'POST') return await this.socialProfile(req, user);
      if (p === '/api/social/profiles' && m === 'POST') return await this.socialProfiles(req, user);
      if (p === '/api/test/fault' && m === 'POST' && this.env.STUB_PROVIDERS === '1' && user.is_owner) { const b = await req.json().catch(() => ({})); this.faults = this.faults || {}; this.faults[String(b.provider)] = (Array.isArray(b.queue) ? b.queue : []).slice(0, 20); return json({ ok: true }); }
      if (p === '/api/test/last-email' && m === 'GET' && this.env.STUB_PROVIDERS === '1' && user.is_owner) return json(this.lastEmail || null);
      if (p === '/api/social/post' && m === 'POST') return await this.socialPost(req, user);
      if (p === '/api/social/capture' && m === 'POST') return await this.capture(req, user);
      if (p === '/api/email' && m === 'POST') { const r = await this.email(req, user); this.broadcast(); return r; }
      return fail('not_found', 'Unknown endpoint.', 404);
    } catch (e) {
      console.error(e && e.stack || e);
      this.noteError(p, e);
      return fail('unavailable', 'Server error: ' + (e && e.message || e), 500);
    }
  }
  health() {
    const last = this.one("SELECT v FROM meta WHERE k='lastWrite'");
    const err = this.one("SELECT v FROM meta WHERE k='errors'");
    let errors = []; try { errors = JSON.parse(err ? err.v : '[]'); } catch (e) { }
    const day = Date.now() - 86400000;
    const blob = this.one('SELECT COUNT(*) AS n, COALESCE(SUM(size),0) AS b FROM blob_meta');
    return json({
      ok: true, version: this.env.APP_VERSION || 'dev', time: nowIso(),
      seeded: !!this.one('SELECT id FROM users LIMIT 1'),
      features: this.features(),
      lastWriteAt: last ? last.v : null,
      errors24h: errors.filter(e => Date.parse(e.at) > day).length,
      lastError: errors.length ? { at: errors[errors.length - 1].at, where: errors[errors.length - 1].where } : null,
      storage: { files: blob.n, mb: Math.round(blob.b / 104857.6) / 10 },
      counts: Object.fromEntries(this.q("SELECT col, COUNT(*) AS n FROM docs WHERE deleted=0 AND col IN ('partnerships','projects','influencers','files','invites') GROUP BY col").map(r => [r.col, r.n]).concat([['users', this.one('SELECT COUNT(*) AS n FROM users').n]])),
      pending: { masterfileReviews: this.q("SELECT COUNT(*) AS n FROM docs WHERE col='projects' AND deleted=0 AND json_extract(data,'$.masterfile.status')='in_review'")[0].n },
      sockets: this.ctx.getWebSockets().length,
      providers: this.providerStats(),
    }, 200, { 'access-control-allow-origin': '*' });
  }
  noteError(where, e) {
    try {
      const r = this.one("SELECT v FROM meta WHERE k='errors'"); let list = []; try { list = JSON.parse(r ? r.v : '[]'); } catch (x) { }
      list.push({ at: nowIso(), where, msg: String((e && e.message) || e).slice(0, 300) }); list = list.slice(-50);
      this.sql.exec("INSERT INTO meta(k,v) VALUES('errors',?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", JSON.stringify(list));
    } catch (x) { }
  }
  /* ---------- provider calls: retries, timeouts, counters ---------- */
  // Retries transient failures (network, 429, 5xx incl. Claude's 529 overloaded; timeouts only when retryTimeout)
  // with exponential backoff + jitter, honouring Retry-After. A spending-cap 429 is never retried.
  async withRetry(name, o, fn) {
    const STUB = this.env.STUB_PROVIDERS === '1'; const tries = o.tries || 2; const t0 = Date.now(); let r;
    for (let a = 1; a <= tries; a++) {
      try {
        const f = STUB ? this.takeFault(name) : null;
        if (f === 'timeout') { const e = new Error('The operation timed out'); e.name = 'TimeoutError'; throw e; }
        if (f === 'network') throw new TypeError('Network connection lost.');
        r = f ? { status: +f, body: { error: { type: 'injected', message: 'Injected ' + f } } } : await fn();
      } catch (e) {
        const to = !!e && (e.name === 'TimeoutError' || e.name === 'AbortError');
        r = { status: 0, timeout: to, error: to ? 'timed out' : String((e && e.message) || e).slice(0, 200) };
      }
      r.ok = r.status >= 200 && r.status < 300; r.attempts = a;
      if (r.ok || a === tries) break;
      const spendCap = /spend_limit|credit balance|usage limit/i.test(JSON.stringify(r.body || ''));
      const transient = r.status === 0 ? (!r.timeout || !!o.retryTimeout) : (r.status === 429 || r.status >= 500);
      if (!transient || spendCap) break;
      const wait = Math.min(r.retryAfter ? r.retryAfter * 1000 : (o.base || 1000) * 2 ** (a - 1), o.maxWait || 15000) + Math.floor(Math.random() * 400);
      await new Promise(res => setTimeout(res, STUB ? 20 : wait));
    }
    r.ms = Date.now() - t0;
    this.recordCall(name, r);
    return r;
  }
  async upstream(name, url, init, o = {}) {
    return this.withRetry(name, o, async () => {
      if (this.env.STUB_PROVIDERS === '1') return { status: 200, body: o.stub ? o.stub() : {} };
      const res = await fetch(url, Object.assign({}, init, { signal: AbortSignal.timeout(o.timeout || 60000) }));
      const txt = await res.text(); let body = null; try { body = txt ? JSON.parse(txt) : null; } catch (e) { body = { error: { message: txt.slice(0, 200) } }; }
      return { status: res.status, body, retryAfter: Math.min(+res.headers.get('retry-after') || 0, 30) };
    });
  }
  takeFault(name) { const q = this.faults && this.faults[name]; return q && q.length ? q.shift() : null; }
  recordCall(name, r) {
    try {
      const row = this.one("SELECT v FROM meta WHERE k='calls'"); let m = {}; try { m = JSON.parse(row ? row.v : '{}'); } catch (e) { }
      const list = m[name] || []; list.push([Date.now(), r.ok ? 1 : 0, r.ms, r.attempts, r.status || 0]); m[name] = list.slice(-200);
      this.sql.exec("INSERT INTO meta(k,v) VALUES('calls',?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", JSON.stringify(m));
    } catch (e) { }
  }
  providerStats() {
    let m = {}; try { const row = this.one("SELECT v FROM meta WHERE k='calls'"); m = JSON.parse(row ? row.v : '{}'); } catch (e) { }
    const day = Date.now() - 86400000; const out = {};
    for (const [k, list] of Object.entries(m)) {
      const d = list.filter(x => x[0] > day); const ms = d.map(x => x[2]).sort((a, b) => a - b);
      const pct = q => ms.length ? ms[Math.min(ms.length - 1, Math.floor(q * ms.length))] : null;
      const last = list[list.length - 1] || null;
      out[k] = { calls24h: d.length, failed24h: d.filter(x => !x[1]).length, retried24h: d.filter(x => x[3] > 1).length, p50ms: pct(0.5), p95ms: pct(0.95), lastAt: last ? new Date(last[0]).toISOString() : null, lastOk: last ? !!last[1] : null, lastStatus: last ? last[4] : null };
    }
    return out;
  }
  webSocketMessage(ws, msg) { if (msg === 'ping') { try { ws.send('pong'); } catch (e) { } } }
  webSocketClose(ws) { try { ws.close(); } catch (e) { } }
  features() { const e = this.env; return { claude: !!e.ANTHROPIC_API_KEY || e.STUB_PROVIDERS === '1', apify: !!e.APIFY_TOKEN || e.STUB_PROVIDERS === '1', screenshots: !!e.BROWSER || e.STUB_PROVIDERS === '1', email: !!e.RESEND_API_KEY || e.STUB_PROVIDERS === '1' }; }

  /* ---------- auth ---------- */
  throttle(key, max, windowMs) {
    const now = Date.now(); const r = this.one('SELECT n, until FROM throttle WHERE k=?', key);
    if (r && r.until > now && r.n >= max) return false;
    if (!r || r.until <= now) this.sql.exec('INSERT INTO throttle(k,n,until) VALUES(?,1,?) ON CONFLICT(k) DO UPDATE SET n=1, until=excluded.until', key, now + windowMs);
    else this.sql.exec('UPDATE throttle SET n=n+1 WHERE k=?', key);
    return true;
  }
  async startSession(userId) {
    const tok = b64e(crypto.getRandomValues(new Uint8Array(32))).replace(/[^A-Za-z0-9]/g, '');
    this.sql.exec('INSERT INTO sessions(tok,user_id,expires,created_at) VALUES(?,?,?,?)', await sha256(tok), userId, Date.now() + SESSION_DAYS * 86400000, nowIso());
    this.sql.exec('DELETE FROM sessions WHERE expires < ?', Date.now());
    return 'ph_session=' + encodeURIComponent(tok) + '; Path=/; HttpOnly; Secure; SameSite=Lax; Max-Age=' + SESSION_DAYS * 86400;
  }
  async login(req) {
    const b = await req.json().catch(() => ({}));
    const email = normEmail(b.email); const ip = req.headers.get('cf-connecting-ip') || 'local';
    if (!this.throttle('login:' + email, 8, 15 * 60000) || !this.throttle('ip:' + ip, 40, 15 * 60000)) return fail('rate_limited', 'Too many attempts. Wait 15 minutes and try again.', 429);
    const u = this.one('SELECT * FROM users WHERE email=?', email);
    const computed = await hashPassword(String(b.password || ''), u ? u.salt : 'AAAAAAAAAAAAAAAAAAAAAA==');
    const ok = u && !u.disabled && safeEqual(computed, u.pw);
    if (!ok) return fail('invalid_credentials', 'Email or password is not correct.', 401);
    this.sql.exec('DELETE FROM throttle WHERE k=?', 'login:' + email);
    const cookie = await this.startSession(u.id);
    this.audit({ by: u.id, role: u.is_owner ? 'agency:owner' : 'account', act: 'auth.login', scope: 'agency', text: 'Signed in' }); this.broadcast();
    return json({ ok: true }, 200, { 'set-cookie': cookie });
  }
  async register(req) {
    const b = await req.json().catch(() => ({}));
    const email = normEmail(b.email), code = normCode(b.code), name = String(b.name || '').trim().slice(0, 80), pw = String(b.password || '');
    const ip = req.headers.get('cf-connecting-ip') || 'local';
    if (!this.throttle('reg:' + ip, 15, 15 * 60000)) return fail('rate_limited', 'Too many attempts. Wait 15 minutes and try again.', 429);
    if (!email || code.length < 8 || !name || pw.length < 10) return fail('bad_request', 'Enter your invited email, the invitation code, your name and a password of at least 10 characters.');
    if (this.one('SELECT id FROM users WHERE email=?', email)) return fail('exists', 'An account with this email already exists. Sign in instead, then enter the code.', 409);
    const inv = await this.findInvite(code, email);
    if (!inv) return fail('invalid_code', 'This code does not match an open invitation for this email address.', 400);
    const id = 'u_' + rid(22); const salt = b64e(crypto.getRandomValues(new Uint8Array(16)));
    this.sql.exec('INSERT INTO users(id,email,name,pw,salt,is_owner,created_at) VALUES(?,?,?,?,?,0,?)', id, email, name, await hashPassword(pw, salt), salt, nowIso());
    this.acceptInvite(inv, { id, email, name }, 'code');
    const cookie = await this.startSession(id); this.broadcast();
    return json({ ok: true }, 200, { 'set-cookie': cookie });
  }
  async findInvite(code, email) {
    const rows = this.q("SELECT path, data FROM docs WHERE col='invites' AND deleted=0");
    for (const r of rows) {
      const d = JSON.parse(r.data); const id = r.path.split('/')[1];
      if (d.status !== 'pending' || d.email !== email || !d.codeHash) continue;
      if ((await sha256(id + ':' + code)) === d.codeHash) return { id, data: d };
    }
    return null;
  }
  acceptInvite(inv, user, via) {
    const cur = this.getDoc('members/' + user.id);
    const inviteIds = Object.assign({}, cur ? cur.data.inviteIds : {}, { [inv.id]: true });
    this.putDoc('members/' + user.id, { inviteIds, email: user.email, joinedAt: cur ? cur.data.joinedAt : nowIso(), updatedAt: nowIso() });
    this.putDoc('invites/' + inv.id, Object.assign({}, inv.data, { status: 'accepted', acceptedBy: user.id, acceptedAt: nowIso(), verifiedVia: via, acceptedEmail: user.email }));
    const acct = inv.data.accountType === 'agency' ? 'the agency team' : ((this.getDoc('partnerships/' + inv.data.accountId) || { data: {} }).data.name || 'a customer account');
    this.audit({ by: user.id, role: inv.data.accountType === 'agency' ? 'agency:' + inv.data.role : 'customer', act: 'member.join', pid: inv.data.accountType === 'customer' ? inv.data.accountId : undefined, scope: inv.data.accountType === 'agency' ? 'agency' : undefined, ref: inv.id, refName: user.email, text: (user.name || user.email) + ' joined ' + acct + ' (email verified with the invitation code)' });
  }
  async redeem(req, user) {
    const b = await req.json().catch(() => ({}));
    if (!this.throttle('redeem:' + user.id, 10, 15 * 60000)) return fail('rate_limited', 'Too many attempts. Wait 15 minutes and try again.', 429);
    const inv = await this.findInvite(normCode(b.code), user.email);
    if (!inv) return fail('invalid_code', 'This code does not match an open invitation for ' + user.email + '.', 400);
    this.acceptInvite(inv, user, 'code');
    return json({ ok: true, invite: inv.id });
  }
  async acceptById(req, user) {
    const b = await req.json().catch(() => ({}));
    const cur = this.getDoc('invites/' + String(b.id || ''));
    if (!cur || cur.data.email !== user.email || !(cur.data.status === 'pending' || (cur.data.status === 'accepted' && cur.data.acceptedBy === user.id))) return fail('invalid_argument', 'This invitation is not open for your account.', 400);
    this.acceptInvite({ id: b.id, data: cur.data }, user, 'email');
    return json({ ok: true });
  }
  async changePassword(req, user) {
    const b = await req.json().catch(() => ({}));
    const u = this.one('SELECT * FROM users WHERE id=?', user.id);
    if (!safeEqual(await hashPassword(String(b.current || ''), u.salt), u.pw)) return fail('invalid_credentials', 'Your current password is not correct.', 400);
    if (String(b.next || '').length < 10) return fail('bad_request', 'Choose a password of at least 10 characters.');
    const salt = b64e(crypto.getRandomValues(new Uint8Array(16)));
    this.sql.exec('UPDATE users SET pw=?, salt=? WHERE id=?', await hashPassword(String(b.next), salt), salt, user.id);
    const tok = cookieOf(req, 'ph_session'); const keep = tok ? await sha256(tok) : '';
    this.sql.exec('DELETE FROM sessions WHERE user_id=? AND tok<>?', user.id, keep);
    this.audit({ by: user.id, role: 'account', act: 'auth.password', scope: 'agency', text: 'Changed password' }); this.broadcast();
    return json({ ok: true });
  }
  async profiles(req, user) {
    const b = await req.json().catch(() => ({}));
    const acc = this.access(user); const out = {};
    for (const id of (Array.isArray(b.ids) ? b.ids : []).slice(0, 200)) {
      const u = this.one('SELECT id, name, email FROM users WHERE id=?', String(id));
      out[id] = { id, name: u ? u.name : '', email: u && (acc.type === 'agency' || u.id === user.id) ? u.email : null, guest: false, isMe: id === user.id };
    }
    return json(out);
  }

  /* ---------- data ---------- */
  sync(user, since) {
    const acc = this.access(user);
    const rows = this.q('SELECT path, col, data, version, seq, deleted FROM docs WHERE seq > ? ORDER BY seq', since);
    const seqRow = this.one("SELECT v FROM meta WHERE k='seq'");
    const docs = [];
    for (const r of rows) {
      if (LAZY.has(r.col)) continue;
      if (r.deleted) { if (since) docs.push({ path: r.path, deleted: true, version: r.version }); continue; }
      const d = this.readFilter(acc, user, r.path, JSON.parse(r.data));
      if (d === undefined) { if (since) docs.push({ path: r.path, deleted: true }); continue; }
      docs.push({ path: r.path, data: d, version: r.version });
    }
    return json({ seq: seqRow ? +seqRow.v : 0, docs, access: acc });
  }
  readDoc(user, path) {
    if (!PATH_RE.test(String(path || ''))) return fail('invalid_argument', 'Malformed path.');
    const cur = this.getDoc(path); if (!cur) return json({ exists: false });
    const d = this.readFilter(this.access(user), user, path, cur.data);
    return json(d === undefined ? { exists: false } : { exists: true, data: d, version: cur.version });
  }
  listCol(user, col) {
    if (!/^[A-Za-z0-9_\-]{1,60}$/.test(String(col || ''))) return fail('invalid_argument', 'Malformed collection.');
    const acc = this.access(user); const out = [];
    for (const r of this.q('SELECT path, data, version FROM docs WHERE col=? AND deleted=0 ORDER BY path LIMIT 5000', col)) {
      const d = this.readFilter(acc, user, r.path, JSON.parse(r.data)); if (d !== undefined) out.push({ path: r.path, data: d, version: r.version });
    }
    return json({ docs: out });
  }
  async op(req, user) {
    const b = await req.json().catch(() => null);
    if (!b || !['set', 'update', 'delete'].includes(b.op) || !PATH_RE.test(String(b.path || '')) || String(b.path).split('/').length % 2) return fail('invalid_argument', 'Malformed write.');
    if (b.op !== 'delete' && (!b.data || typeof b.data !== 'object' || Array.isArray(b.data))) return fail('invalid_argument', 'Document body must be an object.');
    const acc = this.access(user); const cur = this.getDoc(b.path);
    if (b.op === 'update' && !cur) return fail('invalid_argument', 'Document does not exist.', 404);
    if (!this.canWrite(acc, user, b.op, b.path, b.data, cur)) return fail('invalid_argument', 'Write refused for your role.', 403);
    if (b.op !== 'delete' && b.path.startsWith('influencers/') && !erValuesOk(b.data)) return fail('invalid_argument', 'Engagement rate must be a number between 0 and 100.', 400);
    if (b.op === 'delete') { if (cur) this.delDoc(b.path); return json({ ok: true }); }
    const isAudit = b.path.startsWith('audit/');
    if (isAudit && !(acc.type === 'agency' && ['owner', 'admin'].includes(acc.role))) for (const e of Object.values(b.data.events || {})) { e.by = user.id; if (acc.type === 'customer') e.role = 'customer'; }
    if (acc.type === 'customer' && b.path.startsWith('influencers/') && cur) stampCustomerWrite(b.data, cur.data, user.id);
    const next = b.op === 'set' ? b.data : deepMerge(cur.data, b.data);
    if (b.path.startsWith('influencers/')) { const e = postLinkError(b.data, next); if (e) return fail('invalid_argument', e, 409); }
    const size = JSON.stringify(next).length; if (size > (isAudit ? 1000 : 256) * 1024) return fail('invalid_argument', 'Document over the size limit.', 413);
    const r = this.putDoc(b.path, next);
    return json({ ok: true, version: r.version, seq: r.seq, data: this.readFilter(acc, user, b.path, next) });
  }

  /* ---------- files ---------- */
  async upload(req, user) {
    const acc = this.access(user); if (!this.agencyEdit(acc)) return fail('not_granted', 'Only agency members with edit access can upload files.', 403);
    const type = String(req.headers.get('x-content-type') || '').toLowerCase();
    if (!ACCEPTED_TYPES.has(type)) return fail('unsupported_type', 'This file type cannot be stored.', 415);
    const buf = await req.arrayBuffer();
    if (!buf.byteLength) return fail('invalid_request', 'Empty file.');
    if (buf.byteLength > MAX_FILE) return fail('too_large', 'Files are limited to 20 MB.', 413);
    const id = hex(crypto.getRandomValues(new Uint8Array(16)));
    for (let i = 0, k = 0; i < buf.byteLength; i += CHUNK, k++) this.sql.exec('INSERT INTO blobs(id,idx,data) VALUES(?,?,?)', id, k, buf.slice(i, i + CHUNK));
    this.sql.exec('INSERT INTO blob_meta(id,type,size,created_at,created_by) VALUES(?,?,?,?,?)', id, type, buf.byteLength, nowIso(), user.id);
    return json({ id, url: '/_blob/' + id, sizeBytes: buf.byteLength, contentType: type });
  }
  listAssets(user) {
    const acc = this.access(user); if (acc.type !== 'agency') return fail('not_granted', 'Only the agency can list storage.', 403);
    const rows = this.q('SELECT id, type, size, created_at FROM blob_meta ORDER BY created_at');
    const assets = rows.map(r => ({ id: r.id, url: '/_blob/' + r.id, contentType: r.type, sizeBytes: r.size, createdAt: r.created_at }));
    return json({ assets, usage: { files: assets.length, bytes: assets.reduce((t, a) => t + a.sizeBytes, 0), maxFiles: 20000, maxBytes: 1024 * 1024 * 1024 } });
  }
  deleteAsset(user, id) {
    const acc = this.access(user); if (!this.agencyEdit(acc)) return fail('not_granted', 'Only agency members with edit access can delete files.', 403);
    const had = this.one('SELECT id FROM blob_meta WHERE id=?', id);
    this.sql.exec('DELETE FROM blobs WHERE id=?', id); this.sql.exec('DELETE FROM blob_meta WHERE id=?', id);
    return json({ deleted: !!had });
  }
  serveBlob(user, id) {
    if (!/^[a-f0-9]{32}$/.test(id)) return fail('not_found', 'No such file.', 404);
    const meta = this.one('SELECT type, size FROM blob_meta WHERE id=?', id); if (!meta) return fail('not_found', 'No such file.', 404);
    const acc = this.access(user);
    // Files of a trashed project (or trashed files) are not served to customers.
    if (acc.type !== 'agency' && this.q("SELECT data FROM docs WHERE col='files' AND deleted=0 AND json_extract(data,'$.assetId')=?", id).every(r => this.inTrash('files', null, JSON.parse(r.data)))) return fail('not_found', 'No such file.', 404);
    if (acc.type !== 'agency') {
      const ref = this.q("SELECT data FROM docs WHERE col='files' AND deleted=0 AND json_extract(data,'$.assetId')=?", id);
      if (!ref.some(r => { const d = JSON.parse(r.data); return acc.accounts[d.partnershipId] && !agencyOnlyFile(d); })) return fail('not_found', 'No such file.', 404);
    }
    const chunks = this.q('SELECT data FROM blobs WHERE id=? ORDER BY idx', id);
    const out = new Uint8Array(meta.size); let o = 0;
    for (const c of chunks) { const u = new Uint8Array(c.data); out.set(u, o); o += u.length; }
    return new Response(out, { headers: { 'content-type': meta.type, 'cache-control': 'private, max-age=3600', ...SECURITY_HEADERS } });
  }

  /* ---------- Claude ---------- */
  async claude(req, user) {
    const acc = this.access(user); if (!this.agencyEdit(acc)) return fail('not_granted', 'Claude features are for agency members with edit access.', 403);
    const b = await req.json().catch(() => ({}));
    const prompt = String(b.prompt || ''); if (!prompt) return fail('invalid_request', 'Empty prompt.');
    if (!this.throttle('claude:' + user.id, 120, 60 * 60000)) return fail('rate_limited', 'Claude limit reached for this hour.', 429);
    const STUB = this.env.STUB_PROVIDERS === '1';
    if (!STUB && !this.env.ANTHROPIC_API_KEY) return fail('sampling_disabled', 'Add the ANTHROPIC_API_KEY secret to enable Claude.', 501);
    const content = [];
    for (const im of (b.images || []).slice(0, 5)) if (im && im.data && /^image\/(png|jpeg|webp|gif)$/.test(im.media_type)) content.push({ type: 'image', source: { type: 'base64', media_type: im.media_type, data: im.data } });
    content.push({ type: 'text', text: prompt + (b.json ? '\n\nReply with the JSON only.' : '') });
    const nImg = content.filter(c => c.type === 'image').length;
    // Long documents can take a few minutes; overloaded (529), rate-limited (429) and 5xx answers are retried with backoff.
    const r = await this.upstream('claude', 'https://api.anthropic.com/v1/messages',
      { method: 'POST', headers: Object.assign({ 'x-api-key': this.env.ANTHROPIC_API_KEY, 'anthropic-version': '2023-06-01', 'content-type': 'application/json' }, this.env.ANTHROPIC_WORKSPACE_ID ? { 'anthropic-workspace-id': this.env.ANTHROPIC_WORKSPACE_ID } : {}), body: JSON.stringify({ model: this.env.CLAUDE_MODEL || 'claude-sonnet-5-5', max_tokens: 6000, messages: [{ role: 'user', content }] }) },
      { tries: 3, timeout: 240000, base: 2000, stub: () => ({ content: [{ type: 'text', text: stubClaude(prompt, nImg) }], model: 'stub', stop_reason: 'end_turn' }) });
    if (!r.ok) {
      const msg = r.timeout ? 'Claude did not answer within 4 minutes. Try again, or summarise fewer documents at once.' : upstreamMsg(r, 'Claude API error');
      this.noteError('claude', msg);
      return fail(r.status === 429 ? 'rate_limited' : 'upstream_error', msg, r.status === 429 ? 429 : r.timeout ? 504 : 502);
    }
    const j = r.body || {};
    return json({ text: (j.content || []).filter(c => c.type === 'text').map(c => c.text).join(''), model: j.model, truncated: j.stop_reason === 'max_tokens', attempts: r.attempts });
  }

  /* ---------- social data (Apify) ---------- */
  // run-sync waits for the run (HTTP limit 300 s). The token goes in the Authorization header, never in the URL.
  async apify(actor, input, runSecs) {
    runSecs = runSecs || 120;
    const r = await this.upstream('apify', 'https://api.apify.com/v2/acts/' + actor + '/run-sync-get-dataset-items?timeout=' + runSecs,
      { method: 'POST', headers: { 'content-type': 'application/json', authorization: 'Bearer ' + this.env.APIFY_TOKEN }, body: JSON.stringify(input) },
      { tries: 2, timeout: (runSecs + 40) * 1000, base: 3000, stub: () => [] });
    if (!r.ok) {
      const msg = r.timeout || r.status === 408 ? 'The lookup took longer than ' + runSecs + ' s. Try again in a minute.' : upstreamMsg(r, 'Apify error');
      this.noteError('apify:' + actor, msg); throw { code: r.status === 429 ? 'rate_limited' : 'upstream_error', message: msg };
    }
    return Array.isArray(r.body) ? r.body : [];
  }
  parseInstagramProfile(it, handle) {
    const followers = num(it.followersCount, it.followers);
    const posts = (it.latestPosts || []).slice(0, 12);
    const engs = posts.map(x => (num(x.likesCount, x.likes) || 0) + (num(x.commentsCount, x.comments) || 0)).filter(n => n >= 0);
    const er = followers && engs.length ? (engs.reduce((t, n) => t + n, 0) / engs.length) / followers * 100 : null;
    return { platform: 'instagram', handle, followers, er: er === null ? null : Math.round(er * 100) / 100, posts: num(it.postsCount), fullName: it.fullName || '', private: !!it.private, sample: posts.length, source: 'apify:instagram-profile-scraper' };
  }
  parseTiktokProfile(items, handle) {
    const first = items.find(x => x && x.authorMeta) || items.find(x => x && !x.error) || null;
    if (!first) return null;
    const am = first.authorMeta || first.author || first;
    const followers = num(am.fans, am.followers, am.followerCount, (am.stats || {}).followerCount);
    const vids = items.filter(x => x && (x.playCount !== undefined || x.diggCount !== undefined)).slice(0, 12);
    const engs = vids.map(x => (num(x.diggCount) || 0) + (num(x.commentCount) || 0) + (num(x.shareCount) || 0));
    const er = followers && engs.length ? (engs.reduce((t, n) => t + n, 0) / engs.length) / followers * 100 : null;
    return { platform: 'tiktok', handle, followers, er: er === null ? null : Math.round(er * 100) / 100, posts: num(am.video), fullName: am.nickName || am.name || '', sample: vids.length, source: 'apify:tiktok-profile-scraper' };
  }
  // Usernames we look up: Instagram/TikTok characters only, and never a path word of a post, reel or story link.
  validHandle(h) { return /^[A-Za-z0-9._]{1,40}$/.test(h) && !['reel', 'reels', 'p', 'tv', 'stories', 'explore'].includes(h.toLowerCase()); }
  // Many creators in one Apify run (Fetch all): one run per platform per batch instead of one run per creator.
  async socialProfiles(req, user) {
    const acc = this.access(user); if (!this.agencyEdit(acc)) return fail('not_granted', 'Agency members with edit access only.', 403);
    const b = await req.json().catch(() => ({}));
    const platform = b.platform === 'tiktok' ? 'tiktok' : 'instagram';
    const handles = Array.from(new Set((Array.isArray(b.handles) ? b.handles : []).map(h => String(h || '').replace(/^@/, '').trim()).filter(h => this.validHandle(h))));
    if (!handles.length) return fail('bad_request', 'No valid usernames.');
    if (handles.length > 25) return fail('bad_request', 'At most 25 usernames per request.');
    const STUB = this.env.STUB_PROVIDERS === '1';
    if (!STUB && !this.env.APIFY_TOKEN) return fail('not_configured', 'Add the APIFY_TOKEN secret to fetch followers automatically.', 501);
    if (!this.throttle('apify:' + user.id, 300, 60 * 60000)) return fail('rate_limited', 'Lookup limit reached for this hour.', 429);
    const results = {};
    try {
      if (platform === 'instagram') {
        const items = await this.apify('apify~instagram-profile-scraper', { usernames: handles }, 240);
        for (const h of handles) {
          if (STUB) { results[h] = stubProfile(platform, h); continue; }
          const it = items.find(x => x && String(x.username || x.inputUrl || '').toLowerCase().replace(/^.*instagram\.com\//, '').replace(/\/$/, '') === h.toLowerCase());
          results[h] = !it || it.error ? { error: 'not_found', message: 'Instagram profile @' + h + ' was not found or is private.' } : this.parseInstagramProfile(it, h);
        }
      } else {
        const items = await this.apify('clockworks~tiktok-profile-scraper', { profiles: handles, resultsPerPage: 12, shouldDownloadVideos: false, shouldDownloadCovers: false, shouldDownloadSubtitles: false }, 240);
        for (const h of handles) {
          if (STUB) { results[h] = stubProfile(platform, h); continue; }
          const mine = items.filter(x => x && String(((x.authorMeta || x.author || {}).name) || x.input || '').toLowerCase() === h.toLowerCase());
          const pr = mine.length ? this.parseTiktokProfile(mine, h) : null;
          results[h] = pr || { error: 'not_found', message: 'TikTok profile @' + h + ' was not found or has no public videos.' };
        }
      }
    } catch (e) { return fail(e.code || 'upstream_error', 'Could not fetch the profiles: ' + (e.message || e), e.code === 'rate_limited' ? 429 : 502); }
    return json({ platform, results });
  }
  async socialProfile(req, user) {
    const acc = this.access(user); if (!this.agencyEdit(acc)) return fail('not_granted', 'Agency members with edit access only.', 403);
    const b = await req.json().catch(() => ({}));
    const platform = b.platform === 'tiktok' ? 'tiktok' : 'instagram'; const handle = String(b.handle || '').replace(/^@/, '').trim();
    if (!this.validHandle(handle)) return fail('bad_request', 'Enter a valid username, not a post link.');
    const STUB = this.env.STUB_PROVIDERS === '1';
    if (!STUB && !this.env.APIFY_TOKEN) return fail('not_configured', 'Add the APIFY_TOKEN secret to fetch followers automatically.', 501);
    if (!this.throttle('apify:' + user.id, 300, 60 * 60000)) return fail('rate_limited', 'Lookup limit reached for this hour.', 429);
    try {
      if (platform === 'instagram') {
        const items = await this.apify('apify~instagram-profile-scraper', { usernames: [handle] });
        if (STUB) return json(stubProfile(platform, handle));
        const it = items[0]; if (!it || it.error) return fail('not_found', 'Instagram profile @' + handle + ' was not found or is private.', 404);
        return json(this.parseInstagramProfile(it, handle));
      }
      const items = await this.apify('clockworks~tiktok-profile-scraper', { profiles: [handle], resultsPerPage: 12, shouldDownloadVideos: false, shouldDownloadCovers: false, shouldDownloadSubtitles: false });
      if (STUB) return json(stubProfile(platform, handle));
      const pr = this.parseTiktokProfile(items, handle);
      if (!pr) return fail('not_found', 'TikTok profile @' + handle + ' was not found or has no public videos.', 404);
      return json(pr);
    } catch (e) { return fail(e.code || 'upstream_error', 'Could not fetch the profile: ' + (e.message || e), e.code === 'rate_limited' ? 429 : 502); }
  }
  async socialPost(req, user) {
    const acc = this.access(user); if (!this.agencyEdit(acc)) return fail('not_granted', 'Agency members with edit access only.', 403);
    const b = await req.json().catch(() => ({}));
    let u; try { u = new URL(String(b.url || '')); } catch (e) { return fail('bad_request', 'Enter the post link.'); }
    const platform = /tiktok\.com$/i.test(u.hostname) ? 'tiktok' : /instagram\.com$/i.test(u.hostname) ? 'instagram' : null;
    if (!platform) return fail('bad_request', 'Only Instagram and TikTok links are supported.');
    const STUB = this.env.STUB_PROVIDERS === '1';
    if (!STUB && !this.env.APIFY_TOKEN) return fail('not_configured', 'Add the APIFY_TOKEN secret to read post metrics automatically.', 501);
    if (!this.throttle('apify:' + user.id, 300, 60 * 60000)) return fail('rate_limited', 'Lookup limit reached for this hour.', 429);
    try {
      if (platform === 'instagram') {
        const items = await this.apify('apify~instagram-scraper', { directUrls: [u.href], resultsType: 'posts', resultsLimit: 1, addParentData: false });
        const it = STUB ? Object.assign({ timestamp: nowIso() }, STUB_IG_POST) : items[0]; if (!it || it.error) return fail('not_found', 'The post could not be read (it may be private or removed).', 404);
        // Apify added sharesCount in Oct 2026; reshareCount is deprecated (always empty) and not read. Missing stays null ("—").
        return json({ platform, metrics: { views: num(it.videoPlayCount, it.videoViewCount, it.igPlayCount), likes: num(it.likesCount), comments: num(it.commentsCount), shares: num(it.sharesCount), saves: null }, postedAt: it.timestamp || null, owner: it.ownerUsername || '', source: STUB ? 'stub' : 'apify:instagram-scraper' });
      }
      const items = await this.apify('clockworks~tiktok-scraper', { postURLs: [u.href], resultsPerPage: 1, shouldDownloadVideos: false, shouldDownloadCovers: false, shouldDownloadSubtitles: false });
      if (STUB) return json(stubPost(platform));
      const it = items[0]; if (!it) return fail('not_found', 'The video could not be read (it may be private or removed).', 404);
      return json({ platform, metrics: { views: num(it.playCount), likes: num(it.diggCount), comments: num(it.commentCount), shares: num(it.shareCount), saves: num(it.collectCount) }, postedAt: it.createTimeISO || null, owner: (it.authorMeta || {}).name || '', source: 'apify:tiktok-scraper' });
    } catch (e) { return fail(e.code || 'upstream_error', 'Could not read the post: ' + (e.message || e), e.code === 'rate_limited' ? 429 : 502); }
  }
  async capture(req, user) {
    const acc = this.access(user); if (!this.agencyEdit(acc)) return fail('not_granted', 'Agency members with edit access only.', 403);
    const b = await req.json().catch(() => ({}));
    let u; try { u = new URL(String(b.url || '')); } catch (e) { return fail('bad_request', 'Enter the post link.'); }
    if (!/(^|\.)(instagram|tiktok)\.com$/i.test(u.hostname)) return fail('bad_request', 'Only Instagram and TikTok links can be captured.');
    const STUB = this.env.STUB_PROVIDERS === '1';
    if (!STUB && !this.env.BROWSER) return fail('not_configured', 'Screenshots need the Browser Rendering binding.', 501);
    if (!this.throttle('cap:' + user.id, 30, 60 * 60000)) return fail('rate_limited', 'Screenshot limit reached for this hour.', 429);
    let browser;
    // Starting a browser fails when the account's concurrent-browser or daily-time limit is hit; wait and try once more.
    const launch = await this.withRetry('screenshot', { tries: 2, base: 4000 }, async () => { if (!STUB) browser = await puppeteer.launch(this.env.BROWSER); return { status: 200 }; });
    if (!launch.ok) { const msg = launch.error || upstreamMsg(launch, 'Browser error'); this.noteError('capture', msg); return fail(/limit|429/i.test(msg) ? 'rate_limited' : 'upstream_error', 'The screenshot service is busy or over its limit (' + msg + '). Try again in a minute, or upload a screenshot yourself.', 503); }
    if (STUB) return new Response(b64d(STUB_PNG), { headers: { 'content-type': 'image/png', ...SECURITY_HEADERS } });
    try {
      const page = await browser.newPage();
      await page.setViewport({ width: 1200, height: 1500, deviceScaleFactor: 1 });
      await page.setUserAgent('Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0 Safari/537.36');
      await page.goto(u.href, { waitUntil: 'networkidle2', timeout: 30000 }).catch(() => { });
      await new Promise(r => setTimeout(r, 2500));
      await page.keyboard.press('Escape').catch(() => { });
      await page.evaluate(() => {
        for (const sel of ['[role="dialog"]', 'div[class*="LoginModal"]', 'div[id*="login"]', 'div[class*="DivModalContainer"]']) document.querySelectorAll(sel).forEach(e => e.remove());
        document.querySelectorAll('div').forEach(e => { const s = getComputedStyle(e); if (s.position === 'fixed' && +s.zIndex > 10 && e.offsetHeight > window.innerHeight * 0.5) e.remove(); });
        document.documentElement.style.overflow = 'auto'; document.body.style.overflow = 'auto';
      }).catch(() => { });
      const img = await page.screenshot({ type: 'png', fullPage: false });
      return new Response(img, { headers: { 'content-type': 'image/png', 'x-captured-at': nowIso(), ...SECURITY_HEADERS } });
    } catch (e) { this.noteError('capture', e); return fail('upstream_error', 'The page could not be captured: ' + (e.message || e), 502); }
    finally { if (browser) { try { await browser.close(); } catch (e) { } } }
  }

  /* ---------- email (Resend) ---------- */
  // Only invitation emails are sent. The client names the invitation and proves it holds the code; subject and body
  // come from the fixed template below, so nothing the caller writes reaches the recipient (PH-075).
  async email(req, user) {
    const acc = this.access(user);
    const b = await req.json().catch(() => ({}));
    const id = String(b.invite || ''), code = normCode(b.code);
    if (!/^[A-Za-z0-9_-]{1,64}$/.test(id) || code.length !== 10) return fail('bad_request', 'Choose an invitation to email.');
    const cur = this.getDoc('invites/' + id); const inv = cur && cur.data;
    if (!inv) return fail('not_found', 'This invitation no longer exists.', 404);
    const admin = this.agencyAdmin(acc);
    const custAdmin = acc.type === 'customer' && inv.accountType === 'customer' && acc.accounts[inv.accountId] === 'admin';
    if (!admin && !custAdmin) return fail('not_granted', 'Only admins can send invitations.', 403);
    if (inv.status !== 'pending' || !inv.codeHash || !normEmail(inv.email)) return fail('invalid_argument', 'Only open invitations can be emailed.', 400);
    if ((await sha256(id + ':' + code)) !== inv.codeHash) return fail('invalid_code', 'This code does not belong to the invitation. Copy the invitation and send it yourself.', 400);
    if (!this.throttle('email-inv:' + id, 3, 60 * 60000)) return fail('rate_limited', 'This invitation was emailed 3 times in the last hour. Try again later.', 429);
    if (!this.throttle('email-user:' + user.id, 20, 60 * 60000)) return fail('rate_limited', 'Email limit reached for this hour.', 429);
    const STUB = this.env.STUB_PROVIDERS === '1';
    if (!STUB && !this.env.RESEND_API_KEY) return fail('not_configured', 'Add the RESEND_API_KEY secret to send email. Until then, copy the invitation and send it yourself.', 501);
    const mail = this.invitationMail(id, inv, code, new URL(req.url).origin);
    const r = await this.upstream('email', 'https://api.resend.com/emails',
      { method: 'POST', headers: { authorization: 'Bearer ' + this.env.RESEND_API_KEY, 'content-type': 'application/json' }, body: JSON.stringify({ from: this.env.MAIL_FROM || 'Partner Hub <onboarding@resend.dev>', to: [mail.to], subject: mail.subject, text: mail.text }) },
      { tries: 3, timeout: 15000, retryTimeout: true, base: 1200, stub: () => ({ id: 'stub' }) });
    if (!r.ok) { const msg = r.timeout ? 'The email service did not answer in time.' : upstreamMsg(r, 'Email service error'); this.noteError('email', msg); return fail('tool_error', msg, 502); }
    if (STUB) { this.lastEmail = { to: [mail.to], subject: mail.subject, body: mail.text }; return json({ ok: true, id: 'stub', stub: true }); }
    return json({ ok: true, id: (r.body || {}).id });
  }
  // Mirrors invitationText()/invitationSubject() in src/core.js (hosted branch). Names are plain text, one line, capped.
  invitationMail(id, inv, code, origin) {
    const clean = v => String(v || '').replace(/[\u0000-\u001f\u007f]+/g, ' ').trim().slice(0, 120);
    const ws = this.getDoc('settings/workspace');
    const agency = clean(ws && ws.data.agencyName) || 'Games Medya';
    const cust = inv.accountType === 'customer';
    const pd = cust ? this.getDoc('partnerships/' + inv.accountId) : null;
    const pname = cust ? (clean(pd && pd.data.name) || 'Customer account') : '';
    const role = inv.role === 'owner' || inv.role === 'admin' ? inv.role : 'member';
    const access = inv.role === 'viewer' || (inv.role === 'member' && inv.access === 'view') ? 'view' : 'edit';
    const roleName = role === 'owner' ? 'Owner' : role === 'admin' ? 'Admin' : 'Member (' + access + ')';
    const to = normEmail(inv.email);
    const shown = code.slice(0, 5) + '-' + code.slice(5);
    const text = 'You are invited to ' + agency + ' Partner Hub as ' + roleName + (cust ? ' for ' + pname : '') + '.\n\n'
      + 'Create your account: ' + origin + '/login?code=' + encodeURIComponent(shown) + '&email=' + encodeURIComponent(to) + '\n\n'
      + 'Or open ' + origin + '/login, choose "Create account" and enter:\n  Email: ' + to + '\n  Invitation code: ' + shown + '\n\n'
      + 'Already have a Partner Hub account? Sign in and enter the code on the welcome screen.\nThe code works once and only for this invitation.';
    return { to, subject: 'Your invitation to ' + agency + ' Partner Hub' + (cust ? ' (' + pname + ')' : ''), text };
  }
}

/* ---------------- stubs for local testing ---------------- */
const STUB_PNG = 'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==';
function stubProfile(platform, handle) { return { platform, handle, followers: platform === 'tiktok' ? 23400 : 48200, er: 4.37, posts: 312, fullName: 'Stub ' + handle, sample: 12, source: 'stub' }; }
function stubPost(platform) { return { platform, metrics: { views: 88000, likes: 4100, comments: 120, shares: 60, saves: 90 }, postedAt: nowIso(), owner: 'stub', source: 'stub' }; }
const STUB_IG_POST = { videoPlayCount: 88000, likesCount: 4100, commentsCount: 120, sharesCount: 35, reshareCount: null, ownerUsername: 'stub' };
function stubClaude(prompt, images) {
  if (/=== PROJECT PROTOCOL ===/.test(prompt)) return JSON.stringify({ summary: 'Stub project summary written from the protocol (test mode). Protocol marker: ' + (prompt.includes('PROTOCOL-MARKER') ? 'seen' : 'missing') + '.', objective: 'Drive trial of the summer range', deliverables: ['3 Instagram Reels'], timeline: 'June–August', kpis: ['2M views'], mandatories: ['#reklam'] });
  if (/summarize the partnership/.test(prompt)) return JSON.stringify({ headline: 'Stub summary of the partnership', overview: 'Generated without calling Claude (test mode). Images read: ' + (images || 0) + '. Text marker: ' + (prompt.includes('DEBRIEF-MARKER') ? 'seen' : 'missing') + '.', objectives: ['Awareness'], audience: '', key_messages: [], deliverables: [], timeline: '', kpis: [], budget: 'Stub budget line', mandatories: [], restrictions: [], open_questions: [], documents: [] });
  if (/performance reports/.test(prompt)) { const ids = Array.from(prompt.matchAll(/- id ([a-z0-9]+) \|/g)).map(m => m[1]); return JSON.stringify({ items: ids.map(id => ({ assignmentId: id, views: 50000, reach: 40000, likes: 2000, comments: 80, shares: 20, saves: 40, er: null, note: 'stub' })) }); }
  return '{}';
}
