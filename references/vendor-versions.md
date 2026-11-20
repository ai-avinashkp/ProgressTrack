# Vendored front-end files

Copied into `static/vendor/` and committed. No CDN at runtime (CSP stays `'self'`), no Node,
no package manager. Upgrading = download the new file, check its version string and hash,
replace the file, update this table.

| File | Package | Version | Source | SHA-256 |
|---|---|---|---|---|
| `htmx-2.0.4.min.js` | htmx.org | 2.0.4 | `https://cdn.jsdelivr.net/npm/htmx.org@2.0.4/dist/htmx.min.js` | `e209dda5c8235479f3166defc7750e1dbcd5a5c1808b7792fc2e6733768fb447` |
| `alpine-csp-3.14.8.min.js` | @alpinejs/csp | 3.14.8 | `https://cdn.jsdelivr.net/npm/@alpinejs/csp@3.14.8/dist/cdn.min.js` | `c98f46291087f0f93c9cdefb682d120fe1d2b3dcb649de83cfc1ad5b1fac58e4` |

Downloaded 2026-11-20; version strings checked inside each file (`version:"2.0.4"`, `"3.14.8"`).

## Why these builds

- **Alpine CSP build**, not the standard one: the standard build evaluates attribute strings with
  `new Function`, which needs `'unsafe-eval'`. The CSP build only runs components registered with
  `Alpine.data()` in our own static JS (`static/js/components.js`) — so `x-data="..."` names a
  component, it never contains code.
- **HTMX** is configured by a `<meta name="htmx-config">` tag to not inject its indicator
  `<style>` (`includeIndicatorStyles: false`) and to refuse `hx-on` script attributes
  (`allowEval: false`). Indicator styling lives in `static/css/app.css`.

## Not vendored (yet)

- EasyMDE — Phase 6 (Markdown editor).
- htmx SSE extension — Phase 8 (live delivery, architecture.md §5.5.1).
