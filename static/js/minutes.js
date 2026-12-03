/* Committee meetings: the meeting page's helpers. Each part works alone
   and the page works without any of them.

   1. Autosave. Every form marked data-autosave is posted to its own
      address a moment after the typing stops, and says "Saved 14:03:21"
      beside its Save button. Two things could lose words, so both are
      covered: pressing another button on the page (add an action, move an
      item) reloads it, so unsaved items are saved first and then the
      button goes ahead; leaving the page sends what is unsaved on the way
      out.
   2. Boxes that grow with what is typed.
   3. @-tags. In any field marked data-mention, typing @ and a letter or
      two offers the matching members; Enter, Tab or a click writes the
      name. The names come from the page's <datalist id="people">.
   4. "Open all / Fold all" for the agenda items. */
(function () {
  "use strict";
  var each = function (list, fn) { Array.prototype.forEach.call(list, fn); };

  // --- 1. autosave -------------------------------------------------------------
  var forms = Array.prototype.slice.call(document.querySelectorAll("form[data-autosave]"));
  var WAIT = 1200;
  var states = (window.fetch && window.FormData) ? forms.map(function (form) {
    var state = { form: form, dirty: false, timer: null, running: null };
    var note = form.querySelector("[data-save-status]");
    var card = form.closest("details");

    function say(text, bad) {
      if (!note) return;
      note.textContent = text;
      note.classList.toggle("bad", !!bad);
    }

    state.save = function () {
      clearTimeout(state.timer);
      if (state.running) return state.running.then(function () { return state.dirty ? state.save() : null; });
      if (!state.dirty) return Promise.resolve();
      state.dirty = false;
      say("Saving…");
      state.running = fetch(form.action, {
        method: "POST", body: new FormData(form), credentials: "same-origin",
        headers: { "X-Requested-With": "fetch" }
      }).then(function (response) {
        return response.json().then(function (answer) {
          if (response.ok && answer.ok) say("Saved " + answer.saved_at);
          else say("Not saved: " + (answer.error || "please press Save"), true);
        });
      }).catch(function () {
        state.dirty = true;
        say("Not saved yet: no connection. Keep this page open and press Save.", true);
      }).then(function () { state.running = null; });
      return state.running;
    };

    form.addEventListener("input", function (event) {
      state.dirty = true;
      say("Typing…");
      clearTimeout(state.timer);
      state.timer = setTimeout(state.save, WAIT);
      var name = event.target.name || "";
      // Keep the item's heading and its padlock in step with the form.
      if (/-title$/.test(name) && card) {
        var heading = card.querySelector("[data-title-of]");
        if (heading) heading.textContent = event.target.value;
      }
      if (/-confidential$/.test(name) && card) {
        card.classList.toggle("mm-confidential", event.target.checked);
        var lock = card.querySelector(".mm-lock");
        if (lock) lock.hidden = !event.target.checked;
      }
    });
    form.addEventListener("change", function () { if (state.dirty) state.save(); });
    form.addEventListener("submit", function () { state.dirty = false; clearTimeout(state.timer); });
    return state;
  }) : [];

  function unsaved() { return states.filter(function (state) { return state.dirty || state.running; }); }

  // Another form on the page is about to reload it: save the items first.
  document.addEventListener("submit", function (event) {
    var form = event.target;
    if (form.hasAttribute("data-autosave") || form.dataset.flushed || !unsaved().length) return;
    event.preventDefault();
    event.stopImmediatePropagation();
    var submitter = event.submitter || null;
    Promise.all(unsaved().map(function (state) { return state.save(); })).then(function () {
      form.dataset.flushed = "1";
      if (form.requestSubmit) form.requestSubmit(submitter); else form.submit();
      delete form.dataset.flushed;
    });
  }, true);

  // Leaving by a link or closing the tab: send what is unsaved on the way out.
  window.addEventListener("pagehide", function () {
    states.forEach(function (state) {
      if (state.dirty && navigator.sendBeacon) {
        navigator.sendBeacon(state.form.action, new FormData(state.form));
        state.dirty = false;
      }
    });
  });

  // --- 2. boxes as tall as their words -------------------------------------------
  function fit(area) {
    if (!area.offsetParent) return;  // folded away: nothing to measure yet
    area.style.height = "auto";
    area.style.height = (area.scrollHeight + 2) + "px";
  }
  each(document.querySelectorAll(".mm-form textarea"), function (area) {
    fit(area);
    area.addEventListener("input", function () { fit(area); });
  });
  document.addEventListener("toggle", function (event) {
    if (event.target.open) each(event.target.querySelectorAll(".mm-form textarea"), fit);
  }, true);

  // --- 3. @-tags -----------------------------------------------------------------
  var names = [];
  each(document.querySelectorAll("#people option"), function (option) {
    names.push(option.value.replace(/\s*\([^()]*\)\s*$/, ""));
  });
  var menu = document.createElement("ul");
  menu.className = "mm-mention";
  menu.setAttribute("role", "listbox");
  menu.hidden = true;
  document.body.appendChild(menu);
  var target = null, tagStart = -1, choice = 0, offered = [];
  var richCaret = null;  // in a formatted-text box: the text node and offset of the caret

  function close() { menu.hidden = true; target = null; offered = []; }

  // The words before the caret: in a text field, or in the text node the
  // caret sits in inside a formatted-text box (rich-editor.js).
  function textBefore(field) {
    if (!field.isContentEditable) return field.value.slice(0, field.selectionStart);
    var sel = window.getSelection();
    if (!sel || !sel.rangeCount || !sel.isCollapsed) return "";
    var range = sel.getRangeAt(0), node = range.startContainer;
    if (node.nodeType !== 3 || !field.contains(node)) return "";
    richCaret = { node: node, offset: range.startOffset, rect: range.getBoundingClientRect() };
    return node.data.slice(0, range.startOffset);
  }

  function choose(name) {
    if (!target) return;
    if (target.isContentEditable) {
      var editable = target, at = richCaret;
      close();
      editable.focus();
      var range = document.createRange();
      range.setStart(at.node, tagStart);
      range.setEnd(at.node, at.offset);
      var sel = window.getSelection();
      sel.removeAllRanges();
      sel.addRange(range);
      document.execCommand("insertText", false, "@" + name + " ");  // the box hears the change
      return;
    }
    var field = target, caret = field.selectionStart;
    field.value = field.value.slice(0, tagStart) + "@" + name + " " + field.value.slice(caret);
    var end = tagStart + name.length + 2;
    close();
    field.focus();
    field.setSelectionRange(end, end);
    field.dispatchEvent(new Event("input", { bubbles: true }));
  }

  function draw() {
    menu.textContent = "";
    offered.forEach(function (name, index) {
      var row = document.createElement("li");
      row.textContent = name;
      row.setAttribute("role", "option");
      if (index === choice) row.className = "on";
      row.addEventListener("mousedown", function (event) { event.preventDefault(); choose(name); });
      menu.appendChild(row);
    });
    var box = target.getBoundingClientRect();
    var caret = target.isContentEditable && richCaret && richCaret.rect;
    var left = caret && caret.height ? caret.left : box.left;
    var below = caret && caret.height ? caret.bottom : box.bottom;
    menu.style.left = (left + window.scrollX) + "px";
    menu.style.top = (below + window.scrollY + 2) + "px";
    menu.style.minWidth = Math.min(box.width, 280) + "px";
    menu.hidden = false;
  }

  function look(field) {
    var before = textBefore(field);
    var found = /(^|[^\w@])@([^\s@][^@\n]{0,29})?$/.exec(before);
    if (!found || !names.length) return close();
    var typed = (found[2] || "").toLowerCase();
    var matches = names.filter(function (name) {
      var lower = name.toLowerCase();
      return lower.indexOf(typed) === 0 || lower.split(" ").some(function (part) { return part.indexOf(typed) === 0; });
    }).slice(0, 6);
    if (!matches.length) return close();
    target = field;
    tagStart = before.length - (found[2] || "").length - 1;
    offered = matches;
    choice = 0;
    draw();
  }

  document.addEventListener("input", function (event) {
    if (event.target.hasAttribute && event.target.hasAttribute("data-mention")) look(event.target);
  });
  document.addEventListener("keydown", function (event) {
    if (menu.hidden || event.target !== target) return;
    if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      choice = (choice + (event.key === "ArrowDown" ? 1 : offered.length - 1)) % offered.length;
      event.preventDefault();
      draw();
    } else if (event.key === "Enter" || event.key === "Tab") {
      event.preventDefault();
      choose(offered[choice]);
    } else if (event.key === "Escape") {
      close();
    }
  }, true);
  document.addEventListener("focusout", function () { setTimeout(function () { if (document.activeElement !== target) close(); }, 150); });

  // --- 4. open all / fold all ------------------------------------------------------
  var toggle = document.querySelector("[data-fold-all]");
  var cards = document.querySelectorAll("details.mm-item");
  if (toggle && cards.length) {
    var anyShut = function () { return Array.prototype.some.call(cards, function (card) { return !card.open; }); };
    var label = function () { toggle.textContent = anyShut() ? "Open all" : "Fold all"; };
    toggle.hidden = false;
    label();
    toggle.addEventListener("click", function () {
      var open = anyShut();
      each(cards, function (card) { card.open = open; });
      label();
    });
    document.addEventListener("toggle", label, true);
  }
})();
