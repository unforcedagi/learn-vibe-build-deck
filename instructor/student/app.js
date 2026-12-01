// Learn, Vibe, Build — one student, for the instructor.
//
// Session-gated like /instructor/: GET /instructor/student?id= returns 401 (no
// session), 403 (not the instructor) or 404 (no such student). The payload is
// never cached (no-store) and holds only this student's work and AI read.

import { API_BASE } from '../../account/config.js';
import { whenLabel } from '../../assets/weeks.js';
import { renderFiles, bodyWithoutUploads, isCanvasFileLink } from '../files.js?v=1';

const $ = (id) => document.getElementById(id);
const show = (el) => el && el.classList.remove('hidden');
const hide = (el) => el && el.classList.add('hidden');
const el = (tag, cls, text) => {
  const n = document.createElement(tag);
  if (cls) n.className = cls;
  if (text != null) n.textContent = text;
  return n;
};

const STATUS = {
  on_time: { mark: '✓', label: 'on time' },
  late: { mark: 'L', label: 'late' },
  missing: { mark: '✗', label: 'missing' },
  not_due: { mark: '○', label: 'not due yet' },
};

async function boot() {
  const id = new URLSearchParams(location.search).get('id') || '';
  let res;
  try {
    res = await fetch(`${API_BASE}/instructor/student?id=${encodeURIComponent(id)}`, { credentials: 'include' });
  } catch {
    hide($('loading')); show($('signedout'));
    return;
  }
  hide($('loading'));
  if (res.status === 401) { show($('signedout')); return; }
  if (res.status === 403) { show($('denied')); return; }
  if (!res.ok) { show($('notfound')); return; }
  render(await res.json());
  show($('main'));
}

boot();

function render(d) {
  const s = d.student;
  document.title = `${s.name} — Instructor — Learn, Vibe, Build`;
  $('s-name').textContent = s.name;

  const meta = $('s-meta');
  const bits = [d.pod ? `${d.pod.name} (${d.pod.set_name})` : 'no current pod',
    d.last_submission_at ? `last submitted ${whenLabel(d.last_submission_at)}` : 'nothing submitted yet',
    s.signed_in ? 'has signed in' : 'never signed in'];
  bits.forEach((b, i) => {
    if (i) meta.appendChild(el('span', 'sep', '·'));
    meta.appendChild(document.createTextNode(b));
  });

  const strip = $('s-strip');
  const counts = {};
  for (const w of d.strip) {
    const st = STATUS[w.status];
    counts[w.status] = (counts[w.status] || 0) + 1;
    const cell = el('a', `wg ${w.status}`, st.mark);
    cell.href = `#week-${w.week}`;
    cell.title = `Week ${w.week} — ${w.title}: ${st.label}`;
    cell.setAttribute('aria-label', cell.title);
    const n = el('span', 'wn', String(w.week));
    cell.prepend(n);
    strip.appendChild(cell);
  }
  $('s-strip-key').textContent = ['on_time', 'late', 'missing', 'not_due']
    .filter((k) => counts[k]).map((k) => `${counts[k]} ${STATUS[k].label}`).join(' · ');

  $('s-journey').href = `../../account/journey/?as=${encodeURIComponent(s.id)}`;

  renderSignin(s, d.signin_attempts || []);
  renderVideos(d.gift, d.showcase);
  renderRead(d.read);
  renderSubmissions(d);
  renderPosts(d.posts);
}

// Sign-in: recent links (emailed or made here) and a button that makes a
// one-time, 30-minute link to hand over in person when the email never comes.
const HOW = { email: 'emailed (Canvas address)', alias: 'emailed (sign-in alias)', in_person: 'made here' };

function renderSignin(s, attempts) {
  $('s-signin-lead').textContent = s.signed_in
    ? 'If their sign-in email doesn\'t arrive, make a link here and give it to them. It works once, for 30 minutes.'
    : 'They have never signed in. Make a link here and give it to them: it works once, for 30 minutes.';
  const body = $('s-attempts').querySelector('tbody');
  const row = (a) => {
    const tr = document.createElement('tr');
    const expired = !a.used_at && Date.parse(a.expires_at) <= Date.now();
    const used = a.used_at ? `used ${whenLabel(a.used_at)}` : (expired ? 'never used' : 'not used yet');
    const status = el('td', null, a.send_status || 'not recorded');
    if (a.send_message_id) status.title = `Message id ${a.send_message_id}`;
    tr.append(el('td', null, whenLabel(a.created_at)), el('td', null, HOW[a.sent_to] || 'emailed'), status,
      el('td', expired ? 'status-missing' : null, used));
    return tr;
  };
  const empty = () => {
    const tr = document.createElement('tr');
    const td = el('td', 'empty', 'No sign-in links yet.');
    td.colSpan = 4;
    tr.appendChild(td);
    return tr;
  };
  body.replaceChildren(...(attempts.length ? attempts.map(row) : [empty()]));

  const btn = $('s-mint');
  btn.onclick = async () => {
    btn.disabled = true;
    try {
      const res = await fetch(`${API_BASE}/instructor/signin-link`, {
        method: 'POST',
        credentials: 'include',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ student_id: s.id }),
      });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const d = await res.json();
      $('s-link-text').value = d.link;
      show($('s-link-row'));
      $('s-link-note').textContent = `Works once, until ${whenLabel(d.expires_at)}. Only for ${s.name}: ` +
        'don\'t open it yourself, it would sign this browser in as them and use it up.';
      show($('s-link'));
      attempts = [{ created_at: d.created_at, expires_at: d.expires_at, used_at: null,
        sent_to: 'in_person', send_status: 'shown to instructor' },
        // the server ended any earlier unused in-person link
        ...attempts.map((a) => (a.sent_to === 'in_person' && !a.used_at && Date.parse(a.expires_at) > Date.now()
          ? { ...a, expires_at: d.created_at } : a))].slice(0, 10);
      body.replaceChildren(...attempts.map(row));
    } catch (err) {
      $('s-link-text').value = '';
      hide($('s-link-row'));
      $('s-link-note').textContent = `Couldn't make a link (${err.message}). Try again.`;
      show($('s-link'));
    } finally {
      btn.disabled = false;
    }
  };
  $('s-copy').onclick = async () => {
    const input = $('s-link-text');
    try {
      if (!navigator.clipboard) throw new Error('no clipboard');
      await navigator.clipboard.writeText(input.value);
      $('s-copy').textContent = 'Copied ✓';
    } catch {
      // No clipboard API: select the text so it can be copied by hand.
      input.select();
      $('s-copy').textContent = 'Selected: now copy it';
    }
    setTimeout(() => { $('s-copy').textContent = 'Copy'; }, 2000);
  };
}

// Their gift and showcase videos, as they see them on their account page. Nothing when there's none.
function renderVideo(id, heading, info) {
  if (!info || !info.url) return null;
  const box = el('section', 'card gift');
  box.id = id;
  box.appendChild(el('h3', null, heading));
  const video = document.createElement('video');
  video.controls = true;
  video.preload = 'metadata';
  video.playsInline = true;
  video.src = API_BASE + info.url;
  video.style.cssText = 'display:block;width:100%;max-height:70vh;border-radius:4px;background:#000';
  box.appendChild(video);
  return box;
}

function renderVideos(gift, showcase) {
  const day = showcaseDay(showcase && showcase.day);
  const boxes = [renderVideo('s-gift', 'Gift video', gift),
    renderVideo('s-showcase', day ? `Showcase · ${day}` : 'Showcase', showcase)].filter(Boolean);
  if (boxes.length) document.querySelector('#main .page-head').after(...boxes);
}

// "2026-12-04" -> "Dec 4" (no Date: a date-only string would shift a day west of UTC).
function showcaseDay(iso) {
  const m = /^\d{4}-(\d{2})-(\d{2})$/.exec(iso || '');
  const months = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
  return m && months[Number(m[1]) - 1] ? `${months[Number(m[1]) - 1]} ${Number(m[2])}` : null;
}

function renderRead(read) {
  const box = $('s-read');
  if (!read) {
    box.appendChild(el('p', 'empty',
      'No read yet. worker/student_reads.py writes one on uni after their first submission (daily at 6 AM and Mondays at noon).'));
    return;
  }
  const card = el('div', 'card read student-read');
  const meta = el('div', 'meta');
  meta.appendChild(el('span', 'badge private-badge', 'private to you'));
  meta.appendChild(el('span', 'date', `updated ${whenLabel(read.generated_at)}`));
  const b = read.based_on;
  if (b) {
    const weeks = (b.weeks || []).length ? `weeks ${b.weeks.join(', ')}` : 'no submissions';
    const posts = b.posts ? ` and ${b.posts} board post${b.posts === 1 ? '' : 's'}` : '';
    meta.appendChild(el('span', 'date', `based on ${weeks}${posts}`));
  }
  if (read.model) meta.appendChild(el('span', 'date', read.model));
  card.appendChild(meta);
  card.appendChild(markdownBody(read.body));
  card.appendChild(el('p', 'hint',
    'Written by Claude from this student\'s own submissions and posts only. Check it against their work below before acting on it.'));
  box.appendChild(card);
}

function renderSubmissions(d) {
  const box = $('s-subs');
  $('s-subs-heading').textContent = `Submissions (${d.submissions.length})`;
  if (!d.submissions.length) { box.appendChild(el('p', 'empty', 'No submissions yet.')); return; }
  const title = (n) => (d.weeks.find((w) => w.week === n) || {}).title || '';
  for (const sub of d.submissions) {
    const card = el('div', 'card timeline-item');
    card.id = `week-${sub.week}`;
    const meta = el('div', 'meta');
    meta.appendChild(el('span', 'title', `Week ${sub.week} — ${title(sub.week)}`));
    if (sub.submitted_at) meta.appendChild(el('span', 'date', whenLabel(sub.submitted_at)));
    if (sub.late) meta.appendChild(el('span', 'badge late', 'late'));
    card.appendChild(meta);
    const files = sub.files || [];
    // A Canvas upload's link is only the download: the file card below holds
    // the content and keeps that link as "Original on Canvas".
    if (sub.link_url && !isCanvasFileLink(sub.link_url, files)) {
      const p = el('p', 'link');
      const a = el('a', null, sub.link_url);
      a.href = sub.link_url; a.target = '_blank'; a.rel = 'noopener noreferrer';
      p.appendChild(a);
      card.appendChild(p);
    }
    if (files.length) {
      const writing = bodyWithoutUploads(sub.body);
      if (writing) card.appendChild(markdownBody(writing));
      card.appendChild(renderFiles(files, { markdownBody }));
      box.appendChild(card);
      continue;
    }
    for (const part of splitAttachments(sub.body)) {
      if (part.attachment) {
        const det = el('details', 'attachment');
        det.appendChild(el('summary', null, `Attachment: ${part.name} (extracted text)`));
        det.appendChild(markdownBody(part.text));
        card.appendChild(det);
      } else {
        card.appendChild(markdownBody(part.text));
      }
    }
    box.appendChild(card);
  }
}

// worker/resync.py writes a Canvas submission as body, then one
// "**Uploaded: [name](url)**\n\n<extracted text>" block per attachment,
// separated by "\n\n---\n\n". Attachment blocks collapse; the rest shows.
function splitAttachments(body) {
  const out = [];
  for (const block of String(body || '').split(/\n\n---\n\n/)) {
    const m = block.match(/^\*\*Uploaded(?: build)?: \[([^\]]*)\]\([^)]*\)\*\*/);
    if (m && block.length > m[0].length + 2) out.push({ attachment: true, name: m[1], text: block });
    else if (block.trim()) out.push({ attachment: false, text: block });
  }
  return out;
}

function renderPosts(posts) {
  const box = $('s-posts');
  $('s-posts-heading').textContent = `Class board posts (${posts.length})`;
  if (!posts.length) { box.appendChild(el('p', 'empty', 'No board posts.')); return; }
  for (const p of posts) {
    const card = el('div', 'card timeline-item');
    const meta = el('div', 'meta');
    meta.appendChild(el('span', 'badge', p.kind));
    meta.appendChild(el('span', 'title', p.title));
    meta.appendChild(el('span', 'date', `${whenLabel(p.created_at)} · ${p.pod_name ? `to ${p.pod_name}` : 'to the class'}`));
    card.appendChild(meta);
    if (p.link_url) {
      const lp = el('p', 'link');
      const a = el('a', null, p.link_url);
      a.href = p.link_url; a.target = '_blank'; a.rel = 'noopener noreferrer';
      lp.appendChild(a);
      card.appendChild(lp);
    }
    if (p.body) card.appendChild(markdownBody(p.body));
    box.appendChild(card);
  }
}

// Same contract as /instructor/: marked -> DOMPurify, never raw HTML.
function markdownBody(md) {
  const div = el('div', 'body md');
  if (window.marked && window.DOMPurify) {
    const html = window.marked.parse(md || '', { async: false });
    div.innerHTML = window.DOMPurify.sanitize(html, { USE_PROFILES: { html: true } });
  } else {
    for (const para of (md || '').split(/\n\s*\n/)) {
      if (para.trim()) div.appendChild(el('p', null, para.trim()));
    }
  }
  return div;
}
