/* Live updates: the bell's badge, a toast per new notification, and a fresh
   review queue — over Server-Sent Events, falling back to a 60-second poll.

   Events never carry HTML. "notification" brings the recipient's own message,
   link and unread count, placed with textContent; "queue" carries nothing and
   just fires `pt:queue` on <body>, which the queue page's HTMX form listens for
   and refetches through its normal, permission-checked view.

   The URLs come from data attributes on <body>, which only signed-in pages set.
   (architecture.md §5.5.1) */
(function () {
  "use strict";

  var body = document.body;
  var streamUrl = body.getAttribute("data-live-url");
  var pollUrl = body.getAttribute("data-poll-url");
  if (!streamUrl || !pollUrl) { return; }

  var POLL_MS = 60000;
  var MAX_FAILURES = 3;
  var pollTimer = null;
  var lastQueue = null;

  function setUnread(count) {
    var bell = document.querySelector("header .bell");
    if (!bell || typeof count !== "number") { return; }
    var badge = bell.querySelector(".badge");
    if (count > 0) {
      if (!badge) {
        badge = document.createElement("span");
        badge.className = "badge";
        badge.setAttribute("aria-hidden", "true");
        bell.appendChild(badge);
      }
      badge.textContent = count > 99 ? "99+" : String(count);
      bell.setAttribute("aria-label", "Notifications, " + count + " unread");
    } else {
      if (badge) { badge.remove(); }
      bell.removeAttribute("aria-label");
    }
  }

  function isLocal(path) {
    return typeof path === "string" && path.charAt(0) === "/" && path.charAt(1) !== "/" &&
      path.charAt(1) !== "\\";
  }

  function toast(message, link) {
    var holder = document.querySelector(".toasts");
    if (!holder || !message) { return; }
    var box = document.createElement("div");
    box.className = "alert toast info";
    box.setAttribute("role", "status");
    box.setAttribute("x-data", "toast");
    box.setAttribute("x-show", "open");

    var text = document.createElement("span");
    if (isLocal(link)) {
      var anchor = document.createElement("a");
      anchor.href = link;
      anchor.textContent = message;
      text.appendChild(anchor);
    } else {
      text.textContent = message;
    }
    var close = document.createElement("button");
    close.type = "button";
    close.className = "linkbtn toast-close";
    close.setAttribute("x-on:click", "dismiss");
    close.setAttribute("aria-label", "Dismiss");
    close.textContent = "×";

    box.appendChild(text);
    box.appendChild(close);
    holder.appendChild(box); // Alpine initialises it, including the auto-dismiss
  }

  function queueChanged() {
    body.dispatchEvent(new CustomEvent("pt:queue"));
  }

  function poll() {
    fetch(pollUrl, { credentials: "same-origin", headers: { Accept: "application/json" } })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (data) {
        if (!data) { return; }
        setUnread(data.unread);
        if (data.queue !== null && lastQueue !== null && data.queue !== lastQueue) {
          queueChanged();
        }
        lastQueue = data.queue;
      })
      .catch(function () { /* offline: try again next tick */ });
  }

  function startPolling() {
    if (pollTimer) { return; }
    poll();
    pollTimer = setInterval(poll, POLL_MS);
  }

  function connect() {
    if (!window.EventSource) { startPolling(); return; }

    var source = new EventSource(streamUrl);
    var failures = 0;
    var connectedBefore = false;

    source.addEventListener("hello", function (event) {
      failures = 0;
      setUnread(JSON.parse(event.data).unread);
      // After a reconnect, anything may have changed while we were away.
      if (connectedBefore) { queueChanged(); }
      connectedBefore = true;
    });
    source.addEventListener("notification", function (event) {
      var data = JSON.parse(event.data);
      setUnread(data.unread);
      toast(data.message, data.link);
    });
    source.addEventListener("queue", queueChanged);

    source.onerror = function () {
      failures += 1;
      // CLOSED: the server said no (204 under runserver, 403 when signed out).
      // Otherwise EventSource retries by itself — unless it keeps failing.
      if (source.readyState === EventSource.CLOSED || failures >= MAX_FAILURES) {
        source.close();
        startPolling();
      }
    };
  }

  connect();
})();
