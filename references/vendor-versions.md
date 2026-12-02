# Vendored front-end files

Copied into `static/vendor/` and committed. No CDN at runtime (CSP stays `'self'`), no Node,
no package manager. Upgrading = download the new file, check its version string and hash,
replace the file, update this table.

| File | Package | Version | Source | SHA-256 |
|---|---|---|---|---|
| `htmx-2.0.4.min.js` | htmx.org | 2.0.4 | `https://cdn.jsdelivr.net/npm/htmx.org@2.0.4/dist/htmx.min.js` | `e209dda5c8235479f3166defc7750e1dbcd5a5c1808b7792fc2e6733768fb447` |
| `alpine-csp-3.14.8.min.js` | @alpinejs/csp | 3.14.8 | `https://cdn.jsdelivr.net/npm/@alpinejs/csp@3.14.8/dist/cdn.min.js` | `c98f46291087f0f93c9cdefb682d120fe1d2b3dcb649de83cfc1ad5b1fac58e4` |
| `easymde-2.18.0.min.js` | easymde | 2.18.0 (MIT) | `https://cdn.jsdelivr.net/npm/easymde@2.18.0/dist/easymde.min.js` | `42c578c29ae613807f43c292e23365f2f676071450a8f09314668a27720ccee3` |
| `easymde-2.18.0.min.css` | easymde | 2.18.0 (MIT) | `https://cdn.jsdelivr.net/npm/easymde@2.18.0/dist/easymde.min.css` | `8a148c947f7e63250d8fb8d97e030b6fef6e02480ea08c0acfacb11618ac11f6` |

Downloaded 2026-11-20; version strings checked inside each file (`version:"2.0.4"`, `"3.14.8"`).

## Why these builds

- **Alpine CSP build**, not the standard one: the standard build evaluates attribute strings with
  `new Function`, which needs `'unsafe-eval'`. The CSP build only runs components registered with
  `Alpine.data()` in our own static JS (`static/js/components.js`) — so `x-data="..."` names a
  component, it never contains code.
- **HTMX** is configured by a `<meta name="htmx-config">` tag to not inject its indicator
  `<style>` (`includeIndicatorStyles: false`) and to refuse `hx-on` script attributes
  (`allowEval: false`). Indicator styling lives in `static/css/app.css`.

- **EasyMDE** has two features that would load from a CDN — FontAwesome icons and spell-check
  dictionaries. Both are switched off in `static/js/editor.js` (`autoDownloadFontAwesome: false`,
  `spellChecker: false`); toolbar buttons use text labels instead. Its preview pane is rendered by
  the server's sanitizer (`tasks:markdown_preview`), not EasyMDE's own client-side parser. It
  loads only on pages with a Markdown field (`partials/_editor_assets.html`).

## Not vendored (yet)

- htmx SSE extension — **decided against** in Phase 8: `static/js/live.js` uses the browser's own
  `EventSource` (events carry no HTML), which also owns the polling fallback. See
  architecture.md §5.5.1, "As built".
