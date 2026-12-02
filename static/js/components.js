/*
 * Alpine components. The CSP build of Alpine cannot evaluate expressions
 * written in HTML attributes, so every bit of behaviour lives here and the
 * templates only *name* it:  x-data="toast"  @click="dismiss"  x-show="open".
 *
 * Loaded (deferred) before Alpine itself, so `alpine:init` has a listener by
 * the time Alpine starts.
 */
document.addEventListener("alpine:init", function () {
  "use strict";

  var reduceMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;

  /* A flash message that leaves on its own, or when dismissed. Errors stay put
     until dismissed: someone may still be reading what went wrong. */
  Alpine.data("toast", function () {
    return {
      open: true,
      init: function () {
        var self = this;
        if (!this.$el.classList.contains("error")) {
          setTimeout(function () { self.open = false; }, reduceMotion ? 9000 : 6000);
        }
      },
      dismiss: function () { this.open = false; },
    };
  });

  /* A dialog. Opens on the `open-modal` window event carrying its id, closes
     on Escape, the backdrop, or the close button, and returns focus to
     whatever opened it. HTMX fills its body (hx-target) before it opens. */
  Alpine.data("modal", function () {
    return {
      open: false,
      opener: null,
      show: function (event) {
        if (event.detail && event.detail.id && event.detail.id !== this.$el.id) return;
        this.opener = document.activeElement;
        this.open = true;
        var panel = this.$refs.panel;
        this.$nextTick(function () {
          var first = panel.querySelector("input, select, textarea, button, a[href]");
          (first || panel).focus();
        });
      },
      close: function () {
        this.open = false;
        if (this.opener && this.opener.focus) this.opener.focus();
      },
      closeOnBackdrop: function (event) {
        if (event.target === this.$el.querySelector(".modal-backdrop")) this.close();
      },
      /* Keep Tab inside the dialog while it is open (WAI-ARIA dialog pattern). */
      trapFocus: function (event) {
        if (!this.open || event.key !== "Tab") return;
        var focusable = this.$refs.panel.querySelectorAll(
          'a[href], button:not([disabled]), input:not([disabled]), select, textarea, [tabindex]:not([tabindex="-1"])'
        );
        if (!focusable.length) return;
        var first = focusable[0];
        var last = focusable[focusable.length - 1];
        if (event.shiftKey && document.activeElement === first) {
          event.preventDefault();
          last.focus();
        } else if (!event.shiftKey && document.activeElement === last) {
          event.preventDefault();
          first.focus();
        }
      },
    };
  });

  /* Screenshot lightbox. Thumbnails are ordinary links to the full image (so
     it works without JS); with JS a click shows it over the page instead. */
  Alpine.data("lightbox", function () {
    return {
      open: false,
      src: "",
      caption: "",
      show: function (event) {
        var link = event.currentTarget;
        event.preventDefault();
        this.src = link.getAttribute("href");
        this.caption = link.getAttribute("data-caption") || "";
        this.open = true;
      },
      hide: function () {
        this.open = false;
      },
    };
  });

  /* Drag-and-drop screenshots onto the attach form. The <input type=file
     multiple> underneath is the real control (and the no-JS fallback); this
     only lets you drop files on it and shows what will be uploaded. */
  Alpine.data("dropzone", function () {
    return {
      over: false,
      chosen: "",
      get zoneClass() { return this.over ? "dropzone is-over" : "dropzone"; },
      enter: function (event) { event.preventDefault(); this.over = true; },
      leave: function () { this.over = false; },
      drop: function (event) {
        event.preventDefault();
        this.over = false;
        var input = this.$refs.input;
        input.files = event.dataTransfer.files;
        this.describe();
      },
      describe: function () {
        var names = Array.prototype.map.call(this.$refs.input.files, function (f) {
          return f.name + " (" + Math.ceil(f.size / 1024) + " KB)";
        });
        this.chosen = names.length ? names.join(", ") : "";
      },
    };
  });

  /* The button that opens a modal: dispatches open-modal with the target id
     once HTMX has swapped the content in (or straight away if it has none). */
  Alpine.data("modalTrigger", function () {
    return {
      openTarget: function () {
        var id = this.$el.getAttribute("data-modal");
        window.dispatchEvent(new CustomEvent("open-modal", { detail: { id: id } }));
      },
    };
  });
});

/* After an HTMX swap into a modal body, open that modal. Kept outside Alpine:
   it reacts to an HTMX event, not to a component's own state. */
document.addEventListener("htmx:afterSwap", function (event) {
  var modal = event.target.closest("[data-modal-root]");
  if (modal) {
    window.dispatchEvent(new CustomEvent("open-modal", { detail: { id: modal.id } }));
  }
});
