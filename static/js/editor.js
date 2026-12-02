/*
 * The Markdown editor and draft autosave (Phase 6 step 4).
 *
 *   <textarea data-markdown-editor data-preview-url="...">   → EasyMDE
 *   <form data-autosave-url="...">                            → saved every 30 s
 *
 * Without JS both degrade to what they are underneath: a plain <textarea> in
 * an ordinary form. Nothing here is required for the page to work.
 *
 * EasyMDE is configured to stay inside this site: no FontAwesome or spell-check
 * dictionaries from a CDN (toolbar buttons use text), and its preview is
 * rendered by the server's sanitizer rather than its own client-side parser.
 */
(function () {
  "use strict";

  var AUTOSAVE_MS = 30000;

  function csrfToken(form) {
    var field = form && form.querySelector("input[name=csrfmiddlewaretoken]");
    return field ? field.value : "";
  }

  function post(url, body, token) {
    return fetch(url, {
      method: "POST",
      body: body,
      credentials: "same-origin",
      headers: { "X-CSRFToken": token, "X-Requested-With": "fetch" },
    });
  }

  /* ---- Editor -------------------------------------------------------- */

  function button(name, text, title, action) {
    return { name: name, text: text, title: title, action: action, className: "md-btn" };
  }

  function mountEditor(textarea) {
    if (typeof window.EasyMDE !== "function") return null;
    var form = textarea.form;
    var previewUrl = textarea.getAttribute("data-preview-url");
    var lastSource = null;
    var lastHtml = "";

    var editor = new window.EasyMDE({
      element: textarea,
      autoDownloadFontAwesome: false,
      spellChecker: false,
      nativeSpellcheck: true,
      forceSync: true, // the <textarea> always holds the text, so forms just work
      status: ["words"],
      previewClass: ["editor-preview", "prose"],
      minHeight: "12rem",
      toolbar: [
        button("bold", "B", "Bold", window.EasyMDE.toggleBold),
        button("italic", "I", "Italic", window.EasyMDE.toggleItalic),
        button("heading", "H", "Heading", window.EasyMDE.toggleHeadingSmaller),
        "|",
        button("unordered-list", "• List", "Bulleted list", window.EasyMDE.toggleUnorderedList),
        button("ordered-list", "1. List", "Numbered list", window.EasyMDE.toggleOrderedList),
        button("code", "Code", "Code", window.EasyMDE.toggleCodeBlock),
        button("quote", "Quote", "Quote", window.EasyMDE.toggleBlockquote),
        button("link", "Link", "Link", window.EasyMDE.drawLink),
        "|",
        button("preview", "Preview", "Preview", window.EasyMDE.togglePreview),
        button("side-by-side", "Side by side", "Side-by-side preview", window.EasyMDE.toggleSideBySide),
      ],
      previewRender: function (source, preview) {
        if (!previewUrl) return "";
        if (source === lastSource) return lastHtml;
        lastSource = source;
        var body = new FormData();
        body.append("text", source);
        post(previewUrl, body, csrfToken(form))
          .then(function (r) { return r.ok ? r.text() : "<p>Preview unavailable.</p>"; })
          .then(function (html) {
            // Server output from apps/core/markdown.py — the same sanitized HTML
            // the page will store. Nothing client-side renders Markdown.
            lastHtml = html;
            if (source === lastSource) preview.innerHTML = html;
          });
        return lastHtml || "<p class=\"muted\">Rendering…</p>";
      },
    });
    return editor;
  }

  /* ---- Autosave ------------------------------------------------------ */

  function mountAutosave(form, editors) {
    var url = form.getAttribute("data-autosave-url");
    var status = form.querySelector("[data-autosave-status]");
    var dirty = false;
    var saving = false;

    function markDirty() { dirty = true; }
    form.addEventListener("input", markDirty);
    form.addEventListener("change", markDirty);
    editors.forEach(function (e) { e.codemirror.on("change", markDirty); });

    // Submitting the form itself is not an unsaved change to warn about.
    form.addEventListener("submit", function () { dirty = false; });
    window.addEventListener("beforeunload", function (event) {
      if (dirty) { event.preventDefault(); event.returnValue = ""; }
    });

    function save() {
      if (!dirty || saving) return;
      saving = true;
      dirty = false;
      var body = new FormData(form);
      body.set("intent", "draft");
      post(url, body, csrfToken(form))
        .then(function (r) { return r.json().then(function (data) { return { ok: r.ok, data: data }; }); })
        .then(function (result) {
          if (result.ok && result.data.saved) {
            if (status) status.textContent = "Draft saved " + result.data.at;
            // The first autosave creates the draft: from here on, post to it.
            if (result.data.edit_url && window.location.pathname !== result.data.edit_url) {
              form.setAttribute("action", result.data.edit_url);
              window.history.replaceState(null, "", result.data.edit_url);
            }
          } else {
            dirty = true;
            if (status) status.textContent = "Not saved yet — check the fields below.";
          }
        })
        .catch(function () {
          dirty = true;
          if (status) status.textContent = "Offline — will try again.";
        })
        .then(function () { saving = false; });
    }

    window.setInterval(save, AUTOSAVE_MS);
  }

  document.addEventListener("DOMContentLoaded", function () {
    var editors = [];
    document.querySelectorAll("textarea[data-markdown-editor]").forEach(function (textarea) {
      var editor = mountEditor(textarea);
      if (editor) editors.push(editor);
    });
    document.querySelectorAll("form[data-autosave-url]").forEach(function (form) {
      mountAutosave(form, editors.filter(function (e) { return e.element.form === form; }));
    });
  });
})();
