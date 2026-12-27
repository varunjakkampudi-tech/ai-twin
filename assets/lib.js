'use strict';
/* Viswatra AI Twin — pure helpers extracted from app.js (audit #2, item 14).
   Move-don't-rewrite: bodies are byte-identical to the originals in app.js.
   Loaded as a classic script before assets/app.js (see index.html), so these
   top-level const bindings are in scope for app.js. No DOM, no storage, no
   network access in this file — pure functions only, unit-checked by
   qa/lib-check.mjs. Further modularisation plan: docs/AUDIT2-2026-12-27.md. */

/* ---------- Safe rendering ---------- */
const esc = (value) => String(value ?? '')
  .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
  .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
const nl2br = (value) => esc(value).replace(/\n/g, '<br>');

const uid = () => Date.now().toString(36) + Math.random().toString(36).slice(2, 8);
const nowISO = () => new Date().toISOString();
const fmtDate = (iso) => {
  if (!iso) return '';
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? esc(iso)
    : d.toLocaleString('en-IN', { day: 'numeric', month: 'short', year: 'numeric', hour: 'numeric', minute: '2-digit' });
};
