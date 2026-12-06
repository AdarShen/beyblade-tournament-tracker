/** @type {import('tailwindcss').Config} */
module.exports = {
  content: [
    "./app/templates/**/*.html",
    "./app/routers/**/*.py",
    "./app/static/tournament.js",
    "./app/core.py"
  ],
  theme: {
    extend: {
      fontFamily: {
        sans: ['var(--font-sans)'],
        mono: ['var(--font-mono)'],
      },
      colors: {
        th: {
          bg: 'var(--bg)',
          surface: 'var(--surface)',
          surface2: 'var(--surface-2)',
          surface3: 'var(--surface-3)',
          hover: 'var(--hover)',
          border: 'var(--border)',
          border2: 'var(--border-2)',
          text: 'var(--text)',
          muted: 'var(--muted)',
          dim: 'var(--dim)',
          accent: 'var(--accent)',
          'accent-hover': 'var(--accent-hover)',
          'accent-fg': 'var(--accent-fg)',
          pos: 'var(--pos)',
          neg: 'var(--neg)',
          'neg-bg': 'var(--neg-bg)',
          'neg-border': 'var(--neg-border)',
          win: 'var(--win)',
          'win-hover': 'var(--win-hover)',
          loss: 'var(--loss)',
          'loss-hover': 'var(--loss-hover)',
          warn: 'var(--warn)',
        }
      }
    }
  },
  plugins: [],
};
