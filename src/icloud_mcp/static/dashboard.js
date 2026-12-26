// Live updates and actions without reloading for the icloud-mcp dashboard. Served from the server itself (CSP script-src 'self').
// Every page works without this file; it only makes them quicker:
//   - every 15 seconds while the page is visible it asks /dashboard/state.json what is waiting; when that changed, it updates
//     the counts, and on Overview and Approvals loads the page's own address (<main data-live>) again in the background and
//     swaps in its content. A request that left is crossed out at once, its buttons off. It never reloads or re-requests the
//     address a form was posted to.
//   - Send posts the request at once and shows the result above the list
//   - Discard waits 5 seconds with Undo before it is sent, and as long as Undo has focus or the pointer is on it; hiding or
//     leaving the page sends it right away
//   - results, errors and newly arrived requests are spoken through two live regions that exist from the start (one polite,
//     one for errors), and focus is never left on nothing after the content is swapped
//   - it registers a service worker (sw.js, caches nothing) so the dashboard can be installed as an app
(function () {
  "use strict";
  var POLL = 15000, UNDO = 5000, HANDS_OFF = 4000, ACT = "/dashboard/approvals/act";
  var wrap = document.querySelector(".wrap[data-v]");
  var version = wrap ? wrap.getAttribute("data-v") : null;     // what the page was rendered with
  var lastOk = 0, online = true, timer = null, busyRetry = false, flushed = false, lastPointer = 0;
  var notice = null, noticeAt = 0;  // the result of the last action, kept across content swaps for a minute
  var retry = null;              // a refresh put off because the page was in use
  var pending = null;            // a discard waiting for its 5 seconds: {data, row, timer}

  if ("serviceWorker" in navigator) {
    navigator.serviceWorker.register("/dashboard/sw.js", { scope: "/dashboard" }).catch(function () {});  // optional: the pages work without it
  }

  function $(sel, root) { return (root || document).querySelector(sel); }

  // -- what a screen reader hears ------------------------------------------------------------------------------------
  // The regions are in the page before anything is said, or screen readers miss the first message.
  function region(attrs) {
    var el = document.createElement("div");
    el.className = "sr-only";
    Object.keys(attrs).forEach(function (k) { el.setAttribute(k, attrs[k]); });
    document.body.appendChild(el);
    return el;
  }
  var polite = region({ "aria-live": "polite", "aria-atomic": "true" });
  var urgent = region({ "aria-live": "assertive", "aria-atomic": "true" });
  function announce(text, bad) {
    var el = bad ? urgent : polite;
    el.textContent = "";                                  // the same sentence twice is still spoken twice
    setTimeout(function () { el.textContent = text; }, 50);
  }
  function $$(sel, root) { return Array.prototype.slice.call((root || document).querySelectorAll(sel)); }
  // The page's own address, from a fixed list of paths: the data-live attribute only chooses among them, and its
  // optional item is re-encoded, so nothing read from the page is ever used as a URL.
  var PAGES = { "/dashboard": "/dashboard", "/dashboard/approvals": "/dashboard/approvals" };
  function home() {
    var m = $("main[data-live]");
    var u;
    try { u = new URL((m && m.getAttribute("data-live")) || "/dashboard", location.origin); } catch (e) { return "/dashboard"; }
    var path = Object.prototype.hasOwnProperty.call(PAGES, u.pathname) ? PAGES[u.pathname] : "/dashboard";
    var item = u.searchParams.get("item");
    return path + (item ? "?item=" + encodeURIComponent(item) : "");
  }

  // -- “Live · updated just now” -----------------------------------------------------------------------------------
  function ago(t) {
    var s = Math.round((Date.now() - t) / 1000);
    if (s < 60) return "just now";
    var m = Math.round(s / 60);
    return m < 60 ? m + " min ago" : new Date(t).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  }

  function showStatus() {
    var el = $("[data-live-status]");
    if (!el || !lastOk) return;
    el.hidden = false;
    el.textContent = (online ? "Live · updated " : "Offline · last updated ") + ago(lastOk);
    el.classList.toggle("off", !online);
  }

  // -- counts on every page ------------------------------------------------------------------------------------------
  function badge(holder, cls, n) {
    if (!holder) return;
    var b = $("." + cls, holder);
    if (!n) { if (b) b.remove(); return; }
    if (!b) { b = document.createElement("span"); b.className = cls; holder.appendChild(b); }
    b.textContent = String(n);
    b.setAttribute("aria-hidden", "true");
  }

  function spokenCount(link, n) {        // the visible number is hidden from screen readers; the link says it in words
    if (!link) return;
    var w = $(".waiting", link);
    if (!n) { if (w) w.remove(); return; }
    if (!w) { w = document.createElement("span"); w.className = "sr-only waiting"; link.appendChild(w); }
    w.textContent = ", " + n + " waiting";
  }

  function setCount(n) {
    badge($('aside.side a[href="/dashboard/approvals"]'), "num", n);
    badge($('nav.tabs a[href="/dashboard/approvals"] .ico'), "count", n);
    spokenCount($('aside.side a[href="/dashboard/approvals"]'), n);
    spokenCount($('nav.tabs a[href="/dashboard/approvals"]'), n);
    document.title = (n ? "(" + n + ") " : "") + document.title.replace(/^\(\d+\) /, "");
  }

  // -- refreshing Overview and Approvals -----------------------------------------------------------------------------
  // Not while the owner is typing, has a discard waiting, ticked “still send”, or has just pointed at the page:
  // a request moving under the cursor could be sent by mistake.
  function busy(force) {
    var a = document.activeElement, main = $("main");
    if (pending) return true;
    if (a && main && main.contains(a) && /^(INPUT|TEXTAREA|SELECT)$/.test(a.tagName) && a.type !== "submit") return true;
    if ($("main [data-key]:not(.gone) input[name=override]:checked")) return true;
    return !force && Date.now() - lastPointer < HANDS_OFF;
  }
  ["pointermove", "pointerdown", "touchstart", "wheel"].forEach(function (t) {
    document.addEventListener(t, function (e) { if (e.target && e.target.closest && e.target.closest("main")) lastPointer = Date.now(); }, { passive: true });
  });

  function keys(root) { return $$("[data-key]", root).map(function (n) { return n.getAttribute("data-key"); }); }

  function focusMark() {                 // which control had focus, by its request and its role, to put focus back after a swap
    var a = document.activeElement, holder = a && a.closest && a.closest("main [data-key]");
    if (!holder) return null;
    return { key: holder.getAttribute("data-key"),
             sel: a.tagName === "SUMMARY" ? "summary" : a.tagName === "BUTTON" ? 'button[value="' + a.value + '"]' : a.tagName === "A" ? "a" : null };
  }

  // Where focus goes when what had it is gone: the open request, else the heading of the list it was in, else the page title.
  function focusTarget(root) {
    var list = $(".waits", root), card = list && list.closest(".card");
    var t = $("#request", root) || (card && $("h2", card)) || $("h1", root);
    if (t && !t.hasAttribute("tabindex")) t.setAttribute("tabindex", "-1");
    return t;
  }

  function newcomers(main, before) {    // "New request waiting: Lunch." for requests that were not on the page before
    var seen = {}, names = [];
    $$("[data-key]", main).forEach(function (n) {
      var k = n.getAttribute("data-key");
      if (before.indexOf(k) >= 0 || seen[k] || n.tagName === "FORM") return;
      seen[k] = true;
      var b = $("b", n);
      names.push(b ? b.firstChild && b.firstChild.nodeType === 3 ? b.firstChild.nodeValue : b.textContent : "");
    });
    if (!names.length) return;
    var end = /[.?!…]$/.test(names[names.length - 1]) ? "" : ".";
    announce(names.length === 1 ? "New request waiting: " + names[0] + end : names.length + " new requests waiting: " + names.join(", ") + end);
  }

  function swap(doc, settle) {
    var main = $("main"), next = $("main", doc);
    if (!main || !next || !main.hasAttribute("data-live")) return;
    var active = document.activeElement, hadFocus = !!(active && active !== document.body && main.contains(active));
    var lost = !active || active === document.body;
    var before = keys(main), mark = focusMark(), open = $$("details[open]", main).map(function (d) {
      var row = d.closest("[data-key]");
      return row && row.getAttribute("data-key");
    });
    main.replaceWith(next);
    var restored = false;
    $$("[data-key]", next).forEach(function (n) {
      var k = n.getAttribute("data-key");
      if (before.indexOf(k) < 0 && n.tagName !== "FORM") {
        n.classList.add("fresh");
        var b = $("b", n);
        if (b && !$(".new", b)) { var tag = document.createElement("span"); tag.className = "new"; tag.textContent = "New"; b.appendChild(tag); }
      }
      if (open.indexOf(k) >= 0) { var d = $("details", n); if (d) d.open = true; }
      if (mark && mark.sel && k === mark.key && !restored) { var f = n.matches(mark.sel) ? n : $(mark.sel, n); if (f) { f.focus(); restored = true; } }
    });
    // focus was in what was replaced (or was dropped by the owner's own action): put it somewhere that makes sense
    if (!restored && (hadFocus || (settle && lost))) { var t = focusTarget(next); if (t) t.focus({ preventScroll: true }); }
    newcomers(next, before);
    putNotice();
    if (settle) {                        // after the owner's own action the next request moves up: no Send by the same tap
      var fresh = $$("button[value=approve]", next);
      fresh.forEach(function (b) { b.disabled = true; });
      setTimeout(function () { fresh.forEach(function (b) { if (!b.closest(".gone")) b.disabled = false; }); }, 1500);
    }
    if (window.InstallHint) $$("[data-install-hint]", next).forEach(function (n) { window.InstallHint.mount(n); });
  }

  function refresh(force) {
    if (!$("main[data-live]")) return Promise.resolve();
    clearTimeout(retry);
    if (busy(force)) { busyRetry = true; retry = setTimeout(refresh, 1000); return Promise.resolve(); }
    busyRetry = false;
    return fetch(home(), { headers: { "x-live": "1" }, credentials: "same-origin", cache: "no-store" }).then(function (r) {
      if (r.redirected || r.status === 401 || r.status === 403) { location.assign(home()); return; }   // signed out: let the server show sign-in
      if (!r.ok) throw new Error(String(r.status));
      return r.text().then(function (html) {
        var doc = new DOMParser().parseFromString(html, "text/html");
        swap(doc, force);
        document.title = doc.title;
      });
    }).catch(function () { online = false; busyRetry = true; showStatus(); });
  }

  function poll() {
    if (document.visibilityState !== "visible") return;
    fetch("/dashboard/state.json", { headers: { "x-live": "1" }, credentials: "same-origin", cache: "no-store" }).then(function (r) {
      if (r.status === 401) { stop(); location.assign(home()); return; }
      if (!r.ok) throw new Error(String(r.status));
      return r.json().then(function (s) {
        lastOk = Date.now(); online = true;
        var changed = s.v !== version;
        version = s.v;
        showStatus();
        if (changed) setCount(s.waiting);
        // nothing moves under the pointer, but what was dealt with elsewhere can no longer be sent from here
        keys($("main")).forEach(function (k) { if (s.ids.indexOf(k) < 0) setGone(k, true); });
        if (changed || busyRetry || flushed) { var f = flushed; flushed = false; return refresh(f); }
      });
    }).catch(function () { online = false; showStatus(); });
  }

  function start() { if (!timer) { poll(); timer = setInterval(poll, POLL); } }
  function stop() { clearInterval(timer); timer = null; }

  document.addEventListener("visibilitychange", function () {
    if (document.visibilityState === "visible") start(); else { stop(); flushDiscard(); }
  });
  window.addEventListener("pagehide", flushDiscard);
  window.addEventListener("online", poll);
  setInterval(showStatus, 30000);

  // -- results of an action ------------------------------------------------------------------------------------------
  function putNotice() {
    var stack = $("main .stack");
    if (!notice || !stack || Date.now() - noticeAt > 60000) return;
    var old = $("main .stack > .banner");
    if (old && old !== notice) old.remove();
    stack.insertBefore(notice, stack.firstChild);
  }

  function say(text, bad) {
    notice = document.createElement("p"); noticeAt = Date.now();
    notice.className = "banner " + (bad ? "bad" : "ok");
    var t = document.createElement("span"); t.textContent = text; notice.appendChild(t);
    var w = document.createElement("span"); w.className = "when num";
    w.textContent = new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
    notice.appendChild(w);
    putNotice();
    announce(text, bad);
  }

  // Resolves to the server's JSON answer, or to null when the server refused the form before acting on it (signed out,
  // expired form): then nothing was done, the owner is told so and the page is loaded again.
  function post(data, keepalive) {
    return fetch(ACT, { method: "POST", body: new URLSearchParams(data), credentials: "same-origin", keepalive: !!keepalive,
                        headers: { "accept": "application/json" } }).then(function (r) {
      if ((r.headers.get("content-type") || "").indexOf("application/json") >= 0) return r.json();
      if (keepalive) return null;
      if (r.redirected || r.status === 403) {                 // signed out or an expired form: refused before anything was done
        say("Nothing was done: this page has expired. Loading it again…", true);
        setTimeout(function () { location.assign(home()); }, 2500);
        return null;
      }
      throw new Error(String(r.status));                     // a proxy or server error: the outcome is unknown
    });
  }

  // -- Discard with Undo --------------------------------------------------------------------------------------------
  var toast = null;

  // Discard puts focus on Undo, so Enter undoes. The 5 seconds pause while the owner has moved to Undo themselves (Tab
  // or the pointer), not because the page put focus there: a screen reader keeps focus where it was put, and the
  // discard would then never happen. Moving on starts the 5 seconds again.
  var held = { focus: false, hover: false };
  var placing = false;                   // true while the page itself moves focus to Undo

  function arm() {                       // (re)start the 5 seconds, unless Undo is being held
    if (!pending) return;
    clearTimeout(pending.timer);
    var bar = $(".toast-bar i", toast);
    bar.style.transition = "none"; bar.style.width = "100%";
    void bar.offsetWidth;                                    // restart the bar's animation
    if (held.focus || held.hover) return;
    bar.style.transition = "width " + UNDO + "ms linear"; bar.style.width = "0%";
    pending.timer = setTimeout(function () { commitDiscard(false); }, UNDO);
  }

  function showToast(title) {
    if (!toast) {
      toast = document.createElement("div");
      toast.className = "toast";
      toast.innerHTML = '<div class="toast-row"><p></p><button type="button">Undo</button></div><div class="toast-bar" aria-hidden="true"><i></i></div>';
      $("button", toast).addEventListener("click", undo);
      toast.addEventListener("focusin", function () { if (placing) return; held.focus = true; arm(); });
      toast.addEventListener("focusout", function (e) { if (!toast.contains(e.relatedTarget)) { held.focus = false; arm(); } });
      toast.addEventListener("pointerenter", function () { held.hover = true; arm(); });
      toast.addEventListener("pointerleave", function () { held.hover = false; arm(); });
      document.body.appendChild(toast);
    }
    var text = "Discarded “" + title + "”. Nothing was sent.";
    $("p", toast).textContent = text;
    toast.hidden = false;
    announce(text + " Undo for 5 seconds.");
    held.focus = false;
    placing = true;
    $("button", toast).focus({ preventScroll: true });       // the Discard button just went away with its request
    placing = false;
    arm();
  }

  function hideToast() {
    if (!toast) return;
    var had = toast.contains(document.activeElement);
    toast.hidden = true;
    held.focus = held.hover = false;
    return had;
  }

  function undo() {
    if (!pending) return;
    clearTimeout(pending.timer);
    var row = pending.row;
    setGone(row, false);
    pending = null;
    hideToast();
    announce("Undone. It is still waiting.");
    $$("[data-key]").some(function (n) {                    // back to the Discard button it came from
      var b = n.getAttribute("data-key") === row && $('button[value="discard"]', n);
      if (b && b.offsetParent) { b.focus(); return true; }
      return false;
    });
  }

  function leave(key) {                  // after acting on the request open on Approvals, show the list, not “no longer waiting”
    var m = $("main[data-live]");
    if (!m || !$('form.card[data-key="' + key + '"]', m)) return;
    m.setAttribute("data-live", "/dashboard/approvals");
    if (history.replaceState) history.replaceState(null, "", "/dashboard/approvals");
  }

  function setGone(key, gone) {          // the row on the Overview, or the list entry and the open request on Approvals
    $$("[data-key]").forEach(function (n) {
      if (n.getAttribute("data-key") !== key) return;
      n.classList.toggle("gone", gone);
      $$("button", n).forEach(function (b) { b.disabled = gone; });
    });
  }

  function commitDiscard(keepalive) {
    var p = pending;
    if (!p) return;
    clearTimeout(p.timer);
    pending = null;
    if (hideToast() && !keepalive) { var t = focusTarget(document); if (t) t.focus({ preventScroll: true }); }
    var sent = post(p.data, keepalive);
    if (keepalive) { flushed = true; sent.catch(function () {}); return; }   // the next poll shows what the server did with it
    sent.then(function (res) {
      if (res && !res.ok) { setGone(p.row, false); say(res.error, true); }
      if (res && res.ok) leave(p.row);
      if (res) refresh(true);
    }, function () { setGone(p.row, false); say("The server did not answer. The list below shows whether it is still waiting.", true); refresh(true); });
  }

  function flushDiscard() { if (pending) commitDiscard(true); }

  // -- the forms -----------------------------------------------------------------------------------------------------
  document.addEventListener("submit", function (e) {
    var form = e.target;
    if (!form || form.getAttribute("action") !== ACT || !window.fetch || !window.URLSearchParams) return;
    var btn = e.submitter, action = btn && btn.value;
    if (action !== "approve" && action !== "discard") return;
    e.preventDefault();
    var data = new FormData(form);
    data.set("action", action);
    var holder = form.closest("[data-key]"), row = holder ? holder.getAttribute("data-key") : "", title = form.getAttribute("data-title") || "";
    if (action === "discard") {
      if (pending) commitDiscard(false);                     // one Undo at a time; the earlier one goes through now
      setGone(row, true);
      pending = { data: data, row: row, timer: null };
      showToast(title);
      return;
    }
    var buttons = $$("button", form), label = btn.textContent, tick = $("input[name=override]", form);
    function again() {                   // not sent: the page is loaded again, which a ticked box would hold back; it may have a new warning
      buttons.forEach(function (b) { b.disabled = false; });
      btn.textContent = label;
      if (tick) tick.checked = false;
    }
    buttons.forEach(function (b) { b.disabled = true; });
    btn.textContent = "Sending…";
    post(data).then(function (res) {
      if (!res) return;
      if (res.ok) { say(res.note, false); setGone(row, true); leave(row); } else { again(); say(res.error, true); }
      refresh(true);
    }, function () {
      again();
      say("Could not reach the server. It may or may not have been sent: check Activity before you try again.", true);
      refresh(true);
    });
  }, true);

  if (location.hash === "#request") { var r = $("#request"); if (r) r.focus(); }

  // a result drawn by the server (a form posted without scripts) is in the page from the start, where a status role is
  // not spoken: say it once through the live region
  var drawn = $("main .stack > .banner");
  if (drawn) setTimeout(function () { announce(drawn.textContent, drawn.classList.contains("bad")); }, 400);

  start();
})();
