/** @type {import('tailwindcss').Config} */
// luxcapital's Tailwind config, on luxtokens' colours. Every colour is a theme-pack variable
// (app/static/css/themes.css: 15 packs, each dark and light, held by tests/test_theme_packs.py),
// so the fleet macros follow the reader's pack and scheme. `brand` is the pack's accent, `surface`
// its background and panel, `neutral` the steps between its text and its background, and `fg`
// its text. Opacity modifiers (`bg-brand-300/10`) mix the variable with transparent.
//
// The fleet's macro library (app/templates/web/macros/library/) draws with twelve names
// (.luxarch.toml [color_tokens], docs/DESIGN.md §1): fg, fg-muted, surface, surface-2, border,
// accent, accent-fg, success, warning, danger, danger-fg and danger-text. It is made over
// Tailwind's reset, so preflight is on.

// A colour Tailwind can give an opacity: `expr` is any CSS colour (a variable, a color-mix).
const tone = (expr) => ({ opacityValue }) =>
  opacityValue === undefined
    ? expr
    : `color-mix(in srgb, ${expr} calc(${opacityValue} * 100%), transparent)`;

// `p` percent of the pack's text over its background: 100 is the text, 0 the background.
const ink = (p) => tone(`color-mix(in srgb, var(--text) ${p}%, var(--bg))`);
// A pack colour `v`, lightened toward the text (positive `p`) or darkened toward the background.
const shade = (v, p) =>
  tone(
    p === 0
      ? `var(${v})`
      : p > 0
        ? `color-mix(in srgb, var(${v}) ${100 - p}%, var(--text))`
        : `color-mix(in srgb, var(${v}) ${100 + p}%, var(--bg))`,
  );
// A Tailwind colour scale (50..950) on pack colour `v`: 300 and 400 are `v` itself, the lighter
// steps lean toward the text and the darker toward the background, so a macro's `text-red-400`
// or `bg-red-500/20` is the pack's own colour in either scheme.
const scale = (v) => ({
  50: shade(v, 85),
  100: shade(v, 70),
  200: shade(v, 35),
  300: shade(v, 0),
  400: shade(v, 0),
  500: shade(v, -10),
  600: shade(v, -25),
  700: shade(v, -45),
  800: shade(v, -65),
  900: shade(v, -80),
  950: shade(v, -90),
});
const accent = (p) => shade('--accent', p);

// A glow of pack colour `v` at `p` percent.
const mix = (v, p) => `color-mix(in srgb, var(${v}) ${p}%, transparent)`;
// The buttons' shadows by name: lift-<c> (a drop under a raised button), glow-<c>-sm, glow-<c>
// and glow-<c>-lg (around one), for c in accent, ok, warn and text; the macros' older names
// (glow-lg, glow-success-lg, glow-warning-lg, glow-error-lg) are the same glows.
const glows = () => {
  const out = {};
  for (const [c, v] of [['accent', '--accent'], ['ok', '--ok'], ['warn', '--warn'], ['text', '--text']]) {
    out[`lift-${c}`] = `0 4px 20px ${mix(v, 30)}`;
    out[`glow-${c}-sm`] = `0 0 25px ${mix(v, 30)}`;
    out[`glow-${c}`] = `0 0 30px ${mix(v, 40)}`;
    out[`glow-${c}-lg`] = `0 0 40px ${mix(v, 50)}`;
  }
  out['glow-lg'] = out['glow-accent-lg'];
  out['glow-success-lg'] = out['glow-ok-lg'];
  out['glow-warning-lg'] = out['glow-accent-lg'];
  out['glow-error-lg'] = out['glow-warn-lg'];
  return out;
};

module.exports = {
  darkMode: ['selector', '[data-scheme="dark"]'],
  content: [
    './app/templates/web/**/*.html',
    './app/static/js/*.js',
    './app/**/*.py',
  ],
  // `m-1`..`m-5` are luxtokens' model colours: the class a model's name, key and bar wear, and the
  // palette key the usage API sends the D1001 (app/schemas/usage_api_schema.py). Tailwind's margin
  // utilities of the same names would move every element wearing one.
  blocklist: ['m-1', 'm-2', 'm-3', 'm-4', 'm-5'],
  theme: {
    extend: {
      colors: {
        fg: {
          DEFAULT: tone('var(--color-fg)'),
          muted: tone('var(--color-fg-muted)'),
          subtle: tone('var(--dim)'),
        },
        border: tone('var(--color-border)'),
        accent: { DEFAULT: tone('var(--color-accent)'), fg: tone('var(--color-accent-fg)') },
        success: tone('var(--color-success)'),
        warning: tone('var(--color-warning)'),
        danger: { DEFAULT: tone('var(--color-danger)'), fg: tone('var(--color-danger-fg)'), text: tone('var(--color-danger-text)') },
        brand: {
          50: accent(85),
          100: accent(70),
          200: accent(35),
          300: accent(0),
          400: accent(-15),
          500: accent(-30),
          600: accent(-45),
          700: accent(-60),
          800: accent(-75),
          900: accent(-88),
        },
        surface: {
          DEFAULT: tone('var(--color-surface)'),
          2: tone('var(--color-surface-2)'),
          800: tone('var(--panel)'),
          850: tone('color-mix(in srgb, var(--panel) 50%, var(--bg))'),
          900: tone('var(--bg)'),
          950: tone('var(--bg)'),
        },
        neutral: {
          50: ink(97),
          100: ink(92),
          200: ink(84),
          300: ink(74),
          400: tone('var(--dim)'),
          500: ink(45),
          600: ink(33),
          700: tone('var(--line)'),
          800: ink(10),
          900: ink(5),
          950: ink(2),
        },
        // The fleet macros' meanings, on the pack: danger is the pack's warn, success its ok,
        // warning its accent; orange and purple, two of its other colours.
        red: scale('--warn'),
        emerald: scale('--ok'),
        green: scale('--ok'),
        amber: scale('--accent'),
        yellow: scale('--accent'),
        orange: scale('--accent-2'),
        purple: scale('--seg-3'),
        ok: tone('var(--ok)'),
        warn: tone('var(--warn)'),
        // The macros' "bright text" (`hover:text-white`) is the pack's text, readable on the pack's
        // fills in either scheme. Blue and gray are what the forms plugin draws a field with.
        white: tone('var(--text)'),
        // luxwx's card macros (macros/cards.html) draw their icon tiles in teal and rose: a second
        // series colour, and warn. Their neutrals are `neutral` (docs/DESIGN.md §1).
        teal: scale('--seg-2'),
        rose: scale('--warn'),
        blue: scale('--accent'),
        gray: {
          50: ink(97), 100: ink(92), 200: ink(84), 300: ink(74), 400: tone('var(--dim)'),
          500: tone('var(--dim)'), 600: ink(33), 700: tone('var(--line)'), 800: ink(10),
          900: ink(5), 950: ink(2),
        },
      },
      // A border with no colour of its own is the pack's line.
      borderColor: { DEFAULT: 'var(--line)' },
      // A focus ring's offset band is the page behind it; the default ring is the accent.
      ringOffsetColor: { DEFAULT: 'var(--bg)' },
      ringColor: { DEFAULT: tone('var(--accent)') },
      // Shadows are the pack's shadow colour (--shadow), as luxtokens' own cards are.
      boxShadow: {
        sm: '0 1px 2px 0 var(--shadow)',
        DEFAULT: '0 1px 3px 0 var(--shadow), 0 1px 2px -1px var(--shadow)',
        md: '0 4px 6px -1px var(--shadow), 0 2px 4px -2px var(--shadow)',
        lg: '0 10px 15px -3px var(--shadow), 0 4px 6px -4px var(--shadow)',
        xl: '0 20px 25px -5px var(--shadow), 0 8px 10px -6px var(--shadow)',
        // The buttons' glows (macros/buttons.html), named so a class reads as what it is: a
        // `lift` under a raised button, a `glow` around one, in the pack's accent, ok, warn or
        // text. Only things that act wear them (docs/DESIGN.md §4).
        ...glows(),
      },
      borderRadius: {
        DEFAULT: 'var(--radius)',
      },
      fontFamily: {
        sans: 'var(--sans)',
        mono: 'var(--mono)',
      },
    },
  },
  // No plugins: the forms plugin writes its own white into a field's style, and the fleet field
  // macros (macros/forms.html) carry every class a field needs.
  plugins: [],
};
