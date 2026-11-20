/*
 * Light / dark theme toggle.
 *
 * Loaded in <head> without `defer` so the saved theme is applied before the
 * first paint — otherwise a dark-mode user sees a flash of the light page.
 * An external file, not an inline script, so the Phase 10 CSP
 * (script-src 'self', no inline) needs no exception for it.
 *
 * With nothing saved, data-theme stays unset and the OS preference applies
 * (see the prefers-color-scheme block in static/css/app.css).
 */
(function () {
  "use strict";

  var KEY = "progresstrack-theme";
  var OLD_KEY = "epp-theme"; // before the rename; read once, then moved
  var root = document.documentElement;

  function saved() {
    try {
      var value = localStorage.getItem(KEY);
      if (value === null && localStorage.getItem(OLD_KEY) !== null) {
        value = localStorage.getItem(OLD_KEY);
        localStorage.setItem(KEY, value);
        localStorage.removeItem(OLD_KEY);
      }
      return value;
    } catch (e) { return null; }
  }

  function save(theme) {
    try { localStorage.setItem(KEY, theme); } catch (e) { /* private mode: session only */ }
  }

  function effective() {
    var chosen = root.getAttribute("data-theme");
    if (chosen) return chosen;
    return window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
  }

  var initial = saved();
  if (initial === "light" || initial === "dark") root.setAttribute("data-theme", initial);

  document.addEventListener("DOMContentLoaded", function () {
    var button = document.getElementById("theme-toggle");
    if (!button) return;

    function render() {
      var dark = effective() === "dark";
      button.textContent = dark ? "☀ Light" : "☾ Dark";
      button.setAttribute("aria-label", dark ? "Switch to light theme" : "Switch to dark theme");
      button.setAttribute("aria-pressed", dark ? "true" : "false");
    }

    button.hidden = false; // only shown once there is a script to make it work
    render();
    button.addEventListener("click", function () {
      var next = effective() === "dark" ? "light" : "dark";
      root.setAttribute("data-theme", next);
      save(next);
      render();
    });
  });
})();
