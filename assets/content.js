'use strict';
/* Viswatra AI Twin — static content extracted from app.js (move-don't-rewrite).
   Seed knowledge, script templates, avatar mark and option lists. Pure data
   only: no DOM, no storage, no network. Loaded as a classic script before
   assets/app.js (see index.html), so these const bindings are in scope there. */

/* ---------- Seed knowledge base (generic, no prices) ---------- */
const KB_SEED = [
  { q: 'What services does Viswatra offer?', a: 'Viswatra builds websites, web applications and AI products for businesses — from a professional online presence to customer-facing tools that help you get enquiries, bookings and repeat customers. Tell me about your business and I will note exactly what you need.', tags: 'services offer build website app product' },
  { q: 'Who are you? Are you a real person?', a: 'I am a disclosed AI representative of Viswatra Technologies. I am not a live person and I never pretend to be one. I can explain our services, answer questions from approved information, and record your requirements for the team to follow up.', tags: 'who ai real person human identity disclosed' },
  { q: 'How does the process work?', a: 'First we understand your requirement in a short discovery call. Then we share a clear plan — scope, timeline and next steps — in writing. Development happens in stages with regular updates, and you review before anything goes live.', tags: 'process how work steps start begin' },
  { q: 'How long will my project take?', a: 'Timelines depend on scope. A focused business website is usually faster than a full application with logins and payments. Share your requirement and the team will confirm a realistic timeline in writing before work begins.', tags: 'time long timeline duration weeks delivery' },
  { q: 'What do you need from us to start?', a: 'Three things help most: what your business does, who your customers are, and what result you want — more calls, bookings, orders or enquiries. Any existing logo, photos or content you already have is a bonus; we can guide you on the rest.', tags: 'need start requirements information logo content' },
  { q: 'Can you redesign our existing website?', a: 'Yes. We review your current site first — speed, mobile experience, search visibility and how easily customers can contact you — then rebuild what is holding it back while keeping what already works.', tags: 'redesign existing website improve revamp' },
  { q: 'Will our website work on mobile phones?', a: 'Yes. Every site is designed mobile-first and checked on phones, tablets and desktops, because most customers will first find you on a phone.', tags: 'mobile phone responsive tablet' },
  { q: 'Can customers book or order through the website?', a: 'Yes — booking forms, enquiry forms, WhatsApp contact, online ordering and payments can be built in, depending on what your business needs. I can record your exact requirement for the team.', tags: 'booking order payment enquiry whatsapp customers' },
  { q: 'Do you help after the website goes live?', a: 'Yes. Support, updates and improvements continue after launch, and we track whether the site is actually bringing enquiries — a website should work as a sales system, not just an online brochure.', tags: 'support after launch maintenance help updates' },
  { q: 'How do we contact the team directly?', a: 'Share your name, business and requirement here and I will save it as a follow-up note for the team. You can also reach Viswatra Technologies, Hitech City, Hyderabad through the contact details shared with your meeting invite.', tags: 'contact reach team call email follow up' }
];
/* ---------- Script templates ---------- */
const SCRIPT_TEMPLATES = [
  {
    id: 'intro', title: 'Introduction & disclosure',
    body: 'Hello, and thank you for your time. I am the disclosed AI representative of Viswatra Technologies — I am not a live person, and I will always be clear about that. I can explain what we build, answer your questions, and record your requirements carefully so the team can follow up with a clear plan. Shall we begin with a little about your business?'
  },
  {
    id: 'pitch', title: 'Services pitch',
    body: 'Viswatra builds websites and AI products that work as sales systems, not just online brochures. We focus on three outcomes: customers find you easily, customers can contact or book you in seconds, and customers come back. Everything is designed mobile-first, loads fast, and is checked on every screen size before it goes live.'
  },
  {
    id: 'discovery', title: 'Discovery questions',
    body: 'To understand your requirement, may I ask a few questions? What does your business do, and who are your customers? How do customers reach you today — calls, WhatsApp, walk-ins? What is the one result you want most from a website or app? And is there a date you are working towards? I will note everything for the team.'
  },
  {
    id: 'closing', title: 'Closing & next steps',
    body: 'Thank you — I have recorded your requirements and questions from this meeting. The next step is simple: the team will review these notes and share a clear written plan covering scope, timeline and next steps. If anything else comes to mind, please share it now and I will add it to the notes.'
  }
];

/* ---------- Avatar mark (abstract, premium) ---------- */
const avatarSVG = `
<svg viewBox="0 0 300 360" role="img" aria-label="Abstract disclosed AI avatar mark">
  <defs>
    <linearGradient id="twinGold" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0" stop-color="#e8bc4a"/><stop offset="1" stop-color="#b8860b"/>
    </linearGradient>
    <linearGradient id="twinNavy" x1="0" y1="0" x2="0" y2="1">
      <stop offset="0" stop-color="#123a7d"/><stop offset="1" stop-color="#071a3d"/>
    </linearGradient>
  </defs>
  <circle cx="150" cy="146" r="112" fill="none" stroke="url(#twinGold)" stroke-width="2.5"/>
  <circle cx="150" cy="146" r="94" fill="none" stroke="rgba(7,26,61,.18)" stroke-width="1.5"/>
  <circle cx="150" cy="146" r="80" fill="url(#twinNavy)"/>
  <path d="M104 96l46 102L196 96h-24l-22 52-22-52Z" fill="#ffffff"/>
  <path d="M178 96h17l-36 80-9-21Z" fill="url(#twinGold)"/>
  <path d="M52 322c30-28 62-42 98-42s68 14 98 42" stroke="#071a3d" stroke-width="9" fill="none" stroke-linecap="round" opacity=".85"/>
  <circle cx="150" cy="34" r="4" fill="#d4a020"/>
  <circle cx="262" cy="146" r="4" fill="#d4a020"/>
  <circle cx="38" cy="146" r="4" fill="#d4a020"/>
</svg>`;

const shieldSVG = '<svg viewBox="0 0 24 24" width="14" height="14" aria-hidden="true"><path d="M12 3l7 3v5c0 4.6-3 8.4-7 10-4-1.6-7-5.4-7-10V6Z" fill="none" stroke="currentColor" stroke-width="2" stroke-linejoin="round"/><path d="M9 12l2 2 4-4" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/></svg>';

const PLATFORMS = ['Zoom', 'Microsoft Teams', 'Google Meet'];
const MEETING_MODES = [
  { id: 'listen', label: 'Listen — capture only' },
  { id: 'participate', label: 'Participate — answer + capture' },
  { id: 'present', label: 'Present — script + Q&A' }
];
const AGENCY_TEMPLATES = [
  { id: 'web', label: 'Website / web app' },
  { id: 'ads', label: 'Ads / lead generation' },
  { id: 'branding', label: 'Branding / identity' },
  { id: 'support', label: 'Support / maintenance' }
];
const modeLabel = (id) => (MEETING_MODES.find((m) => m.id === id) || MEETING_MODES[1]).label;
const templateLabel = (id) => (AGENCY_TEMPLATES.find((t) => t.id === id) || AGENCY_TEMPLATES[0]).label;

const NOTE_TYPES = [
  { id: 'note', label: 'Note' },
  { id: 'requirement', label: 'Requirement' },
  { id: 'action', label: 'Action item' },
  { id: 'question', label: 'Open question' }
];
const noteTypeLabel = (id) => (NOTE_TYPES.find((t) => t.id === id) || NOTE_TYPES[0]).label;

