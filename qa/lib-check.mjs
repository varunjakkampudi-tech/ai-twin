#!/usr/bin/env node
/* Behavioural check for assets/lib.js pure helpers (audit #2 item 14).
   Loads lib.js in a vm context exactly as a classic script would define
   its const bindings, then exercises esc/nl2br/uid/nowISO/fmtDate.
   Run: node qa/lib-check.mjs   (exit 1 on any failure) */
import { readFileSync } from 'node:fs';
import vm from 'node:vm';

const src = readFileSync(new URL('../assets/lib.js', import.meta.url), 'utf8');
const ctx = vm.createContext({});
vm.runInContext(src + '\n;globalThis.__lib = { esc, nl2br, uid, nowISO, fmtDate };', ctx);
const { esc, nl2br, uid, nowISO, fmtDate } = ctx.__lib;

let pass = 0, fail = 0;
const check = (name, cond) => { console.log(`${cond ? 'PASS' : 'FAIL'}  ${name}`); cond ? pass++ : fail++; };

check('esc escapes angle brackets', esc('<script>') === '&lt;script&gt;');
check('esc escapes quotes', esc('"a\'b"') === '&quot;a&#39;b&quot;');
check('esc escapes ampersand first', esc('&lt;') === '&amp;lt;');
check('esc null/undefined -> empty', esc(null) === '' && esc(undefined) === '');
check('esc numbers stringified', esc(42) === '42');
check('nl2br escapes then breaks', nl2br('<b>\nx') === '&lt;b&gt;<br>x');
check('uid non-empty and unique-ish', uid().length >= 8 && uid() !== uid());
check('nowISO parses as date', !Number.isNaN(Date.parse(nowISO())));
check('fmtDate empty -> empty', fmtDate('') === '' && fmtDate(null) === '');
check('fmtDate invalid -> escaped raw', fmtDate('<x>') === '&lt;x&gt;');
check('fmtDate valid -> formatted', fmtDate('2026-12-27T10:00:00.000Z').includes('2026'));

console.log(`${pass}/${pass + fail} lib checks passed`);
process.exit(fail ? 1 : 0);
