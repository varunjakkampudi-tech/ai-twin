/* ESLint flat config — studio JS only (assets/ + qa/).
   The studio is dependency-free classic scripts loaded in order
   (lib -> content -> control -> import-validate -> app), so cross-file
   bindings are declared as readonly globals for app.js. No build step. */

const browserGlobals = {
  window: 'readonly', document: 'readonly', location: 'readonly',
  localStorage: 'readonly', sessionStorage: 'readonly',
  navigator: 'readonly', fetch: 'readonly', URL: 'readonly',
  Blob: 'readonly', AbortController: 'readonly', confirm: 'readonly',
  setTimeout: 'readonly', clearTimeout: 'readonly',
  setInterval: 'readonly', clearInterval: 'readonly',
  performance: 'readonly', console: 'readonly'
};

/* Bindings defined by the earlier classic scripts (see index.html). */
const studioGlobals = {
  esc: 'readonly', nl2br: 'readonly', uid: 'readonly',
  nowISO: 'readonly', fmtDate: 'readonly',
  KB_SEED: 'readonly', SCRIPT_TEMPLATES: 'readonly',
  avatarSVG: 'readonly', shieldSVG: 'readonly',
  PLATFORMS: 'readonly', MEETING_MODES: 'readonly',
  AGENCY_TEMPLATES: 'readonly', modeLabel: 'readonly',
  templateLabel: 'readonly', NOTE_TYPES: 'readonly',
  noteTypeLabel: 'readonly',
  CONTROL_ACTIONS: 'readonly', controlRequest: 'readonly',
  controlFallback: 'readonly', interpretControlAck: 'readonly',
  makeEmergencyStop: 'readonly', parseEmergencyStop: 'readonly',
  EXPORT_KEYS: 'readonly', IMPORT_LIMITS: 'readonly',
  validateImportData: 'readonly'
};

const rules = {
  'no-undef': 'error',
  'no-unused-vars': ['error', { args: 'after-used', caughtErrors: 'none' }],
  'no-var': 'error',
  'prefer-const': 'error',
  eqeqeq: ['error', 'smart']
  /* no-implicit-globals is intentionally off: these are classic scripts
     whose top-level bindings are the module interface (see index.html). */
};

export default [
  {
    files: ['assets/lib.js', 'assets/content.js', 'assets/control.js'],
    languageOptions: { ecmaVersion: 2022, sourceType: 'script', globals: {} },
    rules: { ...rules, 'no-unused-vars': 'off' }
  },
  {
    /* Reads PLATFORMS/NOTE_TYPES from content.js at call time. */
    files: ['assets/import-validate.js'],
    languageOptions: {
      ecmaVersion: 2022, sourceType: 'script',
      globals: { PLATFORMS: 'readonly', NOTE_TYPES: 'readonly' }
    },
    rules: { ...rules, 'no-unused-vars': 'off' }
  },
  {
    files: ['assets/app.js'],
    languageOptions: {
      ecmaVersion: 2022, sourceType: 'script',
      globals: { ...browserGlobals, ...studioGlobals }
    },
    rules
  },
  {
    files: ['qa/*.mjs', 'eslint.config.mjs'],
    languageOptions: {
      ecmaVersion: 2022, sourceType: 'module',
      globals: { console: 'readonly', process: 'readonly', URL: 'readonly' }
    },
    rules
  }
];
