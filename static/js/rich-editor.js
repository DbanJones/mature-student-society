/* A small what-you-see editor for formatted text (the agenda and minutes
   boxes). Any textarea marked data-rich becomes a box you type into, with
   a toolbar: bold, italic, underline, a heading, lists, a link, a table
   (and, inside one, buttons to add and remove rows and columns), clearing
   the formatting, and "HTML" to edit the source itself. The box's HTML is
   copied into the textarea as you type, so the form posts HTML and saves
   as before.

   Pasting keeps the structure and drops the styling: a table copied from
   Excel, Word or Google Sheets arrives as a table, and tab-separated text
   becomes one. In a table, Tab moves to the next cell and adds a row at
   the end. The server cleans what is saved in the same way
   (minutes/html.py), so nothing here is trusted.

   Without JavaScript the textarea is used as it is: HTML, or plain text. */
(function () {
  "use strict";
  if (!document.execCommand || !window.DOMParser) return;

  var KEEP = {
    P: 1, BR: 1, HR: 1, H2: 1, H3: 1, H4: 1, UL: 1, OL: 1, LI: 1, BLOCKQUOTE: 1, PRE: 1,
    TABLE: 1, CAPTION: 1, THEAD: 1, TBODY: 1, TFOOT: 1, TR: 1, TH: 1, TD: 1,
    STRONG: 1, EM: 1, U: 1, S: 1, DEL: 1, SUB: 1, SUP: 1, CODE: 1, MARK: 1, A: 1
  };
  var RENAME = { B: "STRONG", I: "EM", H1: "H2", H5: "H4", H6: "H4", STRIKE: "S" };
  var DROP = {
    SCRIPT: 1, STYLE: 1, TITLE: 1, META: 1, LINK: 1, IMG: 1, PICTURE: 1, SVG: 1, IFRAME: 1, OBJECT: 1,
    EMBED: 1, VIDEO: 1, AUDIO: 1, COL: 1, COLGROUP: 1, XML: 1, BUTTON: 1, INPUT: 1, SELECT: 1, TEXTAREA: 1
  };
  var CONTAINERS = /^(DIV|SECTION|ARTICLE|HEADER|FOOTER|MAIN|ASIDE|CENTER|FORM|FIGURE)$/;

  function safeHref(href) {
    var value = (href || "").trim();
    if (/^(https?:|mailto:)/i.test(value) || /^[\/#]/.test(value)) return value;
    if (/^www\./i.test(value)) return "https://" + value;
    return "";
  }

  // Copy ``from``'s children into ``to``, keeping allowed elements and words only.
  function copyClean(from, to) {
    Array.prototype.forEach.call(from.childNodes, function (node) {
      if (node.nodeType === 3) { to.appendChild(document.createTextNode(node.nodeValue)); return; }
      if (node.nodeType !== 1) return;  // comments, such as Office's <!--StartFragment-->
      var tag = node.nodeName.toUpperCase();
      if (DROP[tag]) return;
      tag = RENAME[tag] || tag;
      var style = (node.getAttribute("style") || "").toLowerCase();
      // Google Docs wraps a whole paste in <b style="font-weight:normal">.
      if (tag === "STRONG" && /font-weight:\s*(normal|[1-4]00)/.test(style)) tag = "SPAN";
      if (KEEP[tag]) {
        if (tag === "A" && !safeHref(node.getAttribute("href"))) { copyClean(node, to); return; }
        var el = document.createElement(tag);
        if (tag === "A") el.setAttribute("href", safeHref(node.getAttribute("href")));
        if (tag === "TD" || tag === "TH") {
          ["colspan", "rowspan"].forEach(function (name) {
            var span = parseInt(node.getAttribute(name), 10);
            if (span > 1 && span <= 50) el.setAttribute(name, String(span));
          });
        }
        copyClean(node, el);
        to.appendChild(el);
        return;
      }
      if (CONTAINERS.test(tag)) {
        // A block of words is a paragraph, unless it holds blocks of its own.
        if (node.querySelector("p,div,table,ul,ol,h1,h2,h3,h4,h5,h6,blockquote,pre,section")) { copyClean(node, to); return; }
        var p = document.createElement("P");
        copyClean(node, p);
        if (p.textContent.trim() || p.querySelector("br")) to.appendChild(p);
        return;
      }
      // <span>, <font> and the rest: keep the words, and any bold, italic or
      // underline that came as styling (Word and Google Docs work that way).
      var inner = to;
      [[/font-weight:\s*(bold|[6-9]00)/, "STRONG"], [/font-style:\s*italic/, "EM"],
       [/text-decoration[^;]*underline/, "U"]].forEach(function (pair) {
        if (pair[0].test(style)) {
          var wrap = document.createElement(pair[1]);
          inner.appendChild(wrap);
          inner = wrap;
        }
      });
      copyClean(node, inner);
    });
  }

  function clean(html) {
    var doc = new DOMParser().parseFromString(html, "text/html");
    var out = document.createElement("div");
    copyClean(doc.body, out);
    // Word leaves empty paragraphs (<p>&nbsp;</p>) between the real ones.
    Array.prototype.forEach.call(out.querySelectorAll("p"), function (p) {
      if (!p.textContent.replace(/ /g, " ").trim() && !p.querySelector("br,table")) p.remove();
    });
    return out.innerHTML;
  }

  function escapeText(text) {
    var div = document.createElement("div");
    div.textContent = text;
    return div.innerHTML;
  }

  // Plain text to HTML: tab-separated lines (a range copied as text) make a
  // table; anything else, paragraphs.
  function textToHtml(text) {
    var lines = text.replace(/\r\n?/g, "\n").replace(/\n+$/, "").split("\n");
    var tabbed = lines.filter(function (line) { return line.indexOf("\t") >= 0; }).length;
    if (lines.length > 1 && tabbed >= lines.length / 2) {
      return "<table><tbody>" + lines.map(function (line) {
        return "<tr>" + line.split("\t").map(function (cell) {
          return "<td>" + (escapeText(cell) || "<br>") + "</td>";
        }).join("") + "</tr>";
      }).join("") + "</tbody></table><p><br></p>";
    }
    return text.replace(/\r\n?/g, "\n").split(/\n{2,}/).map(function (para) {
      return "<p>" + para.split("\n").map(escapeText).join("<br>") + "</p>";
    }).join("");
  }

  function blankTable(columns, rows) {
    var head = "<thead><tr>" + new Array(columns + 1).join("<th><br></th>") + "</tr></thead>";
    var row = "<tr>" + new Array(columns + 1).join("<td><br></td>") + "</tr>";
    return '<table data-new="1">' + head + "<tbody>" + new Array(rows + 1).join(row) + "</tbody></table><p><br></p>";
  }

  var boxes = [];

  function build(area) {
    var box = { area: area };
    var wrap = document.createElement("div");
    wrap.className = "rich";
    var bar = document.createElement("div");
    bar.className = "rich-bar";
    bar.setAttribute("role", "toolbar");
    var editable = document.createElement("div");
    editable.className = "rich-area";
    editable.contentEditable = "true";
    editable.setAttribute("role", "textbox");
    editable.setAttribute("aria-multiline", "true");
    editable.dataset.placeholder = area.getAttribute("placeholder") || "";
    editable.style.minHeight = (Math.max(parseInt(area.getAttribute("rows"), 10) || 3, 1) * 1.7 + 0.8) + "em";
    if (area.hasAttribute("data-mention")) editable.setAttribute("data-mention", "");
    var label = area.labels && area.labels[0];
    if (label) {
      editable.setAttribute("aria-label", label.textContent.replace(/:\s*$/, ""));
      label.addEventListener("click", function (event) { event.preventDefault(); editable.focus(); });
    }
    box.wrap = wrap; box.bar = bar; box.editable = editable;

    function button(text, title, action, extra) {
      var b = document.createElement("button");
      b.type = "button";
      b.className = "rich-btn" + (extra ? " " + extra : "");
      b.textContent = text;
      b.title = title;
      b.setAttribute("aria-label", title);
      // Keep the caret where it is: a click on the bar must not take focus.
      b.addEventListener("mousedown", function (event) { event.preventDefault(); });
      b.addEventListener("click", function () { action(); changed(box); });
      bar.appendChild(b);
      return b;
    }

    button("B", "Bold", function () { run(box, "bold"); }, "rich-b");
    button("I", "Italic", function () { run(box, "italic"); }, "rich-i");
    button("U", "Underline", function () { run(box, "underline"); }, "rich-u");
    button("Heading", "Heading", function () {
      var current = String(document.queryCommandValue("formatBlock") || "").toLowerCase();
      run(box, "formatBlock", current === "h3" ? "<p>" : "<h3>");
    });
    button("• List", "Bulleted list", function () { run(box, "insertUnorderedList"); });
    button("1. List", "Numbered list", function () { run(box, "insertOrderedList"); });
    button("Link", "Link", function () { addLink(box); });
    button("Table", "Insert a table", function () { insertTable(box); });
    box.tableButtons = [
      button("+ Row", "Add a row below", function () { addRow(box); }, "rich-table-only"),
      button("+ Column", "Add a column to the right", function () { addColumn(box); }, "rich-table-only"),
      button("− Row", "Delete this row", function () { deleteRow(box); }, "rich-table-only"),
      button("− Column", "Delete this column", function () { deleteColumn(box); }, "rich-table-only")
    ];
    button("Clear", "Clear the formatting", function () {
      run(box, "removeFormat");
      run(box, "formatBlock", "<p>");
    });
    box.sourceButton = button("HTML", "Edit the HTML", function () { toggleSource(box); }, "rich-source-btn");
    box.sourceButton.setAttribute("aria-pressed", "false");

    editable.innerHTML = clean(area.value || "");
    area.hidden = true;
    area.parentNode.insertBefore(wrap, area);
    wrap.appendChild(bar);
    wrap.appendChild(editable);
    wrap.appendChild(area);
    markEmpty(box);

    editable.addEventListener("input", function () { sync(box); });
    editable.addEventListener("paste", function (event) { paste(box, event); });
    editable.addEventListener("keydown", function (event) { tabInTable(box, event); });
    editable.addEventListener("click", function (event) {
      // A link is followed with Ctrl or Cmd held, as in word processors.
      var link = event.target.closest && event.target.closest("a");
      if (link && (event.ctrlKey || event.metaKey)) window.open(link.href, "_blank", "noopener");
    });
    boxes.push(box);
    showTableButtons(box, false);
  }

  function run(box, command, value) {
    if (box.source) return;
    box.editable.focus();
    document.execCommand(command, false, value);
  }

  function markEmpty(box) {
    var empty = !box.editable.textContent.trim() && !box.editable.querySelector("table,hr,li");
    box.editable.classList.toggle("is-empty", empty);
    return empty;
  }

  // The textarea is what the form sends.
  function sync(box) {
    if (box.source) return;
    box.area.value = markEmpty(box) ? "" : box.editable.innerHTML;
  }

  // After a change the browser didn't make itself, tell the page (autosave).
  function changed(box) {
    sync(box);
    var target = box.source ? box.area : box.editable;
    target.dispatchEvent(new Event("input", { bubbles: true }));
  }

  function addLink(box) {
    var typed = window.prompt("Link to (a web address, or an email address)", "https://");
    if (!typed || typed === "https://") return;
    var href = /^[^\s@\/]+@[^\s@\/]+\.[^\s@\/]+$/.test(typed.trim()) ? "mailto:" + typed.trim() : safeHref(typed);
    if (!href) { window.alert("That isn't a web address: it should start with https://"); return; }
    var sel = window.getSelection();
    if (sel && !sel.isCollapsed && box.editable.contains(sel.anchorNode)) {
      run(box, "createLink", href);
    } else {
      run(box, "insertHTML", '<a href="' + escapeText(href).replace(/"/g, "&quot;") + '">' + escapeText(typed.trim()) + "</a>&nbsp;");
    }
  }

  function insertTable(box) {
    var answer = window.prompt("How many columns, and how many rows under the headings? For example: 3 x 4", "3 x 3");
    if (!answer) return;
    var numbers = answer.match(/\d+/g) || [];
    var columns = Math.min(Math.max(parseInt(numbers[0], 10) || 3, 1), 12);
    var rows = Math.min(Math.max(parseInt(numbers[1], 10) || 3, 1), 60);
    run(box, "insertHTML", blankTable(columns, rows));
    var table = box.editable.querySelector("table[data-new]");
    if (table) {
      table.removeAttribute("data-new");
      placeCaret(table.querySelector("th,td"));
    }
  }

  function currentCell(box) {
    var sel = window.getSelection();
    if (!sel || !sel.rangeCount) return null;
    var node = sel.anchorNode;
    if (!node || !box.editable.contains(node)) return null;
    var el = node.nodeType === 1 ? node : node.parentNode;
    return el.closest ? el.closest("td,th") : null;
  }

  function placeCaret(cell) {
    var range = document.createRange();
    range.selectNodeContents(cell);
    range.collapse(true);
    var sel = window.getSelection();
    sel.removeAllRanges();
    sel.addRange(range);
  }

  function newCell(tag) {
    var cell = document.createElement(tag);
    cell.appendChild(document.createElement("br"));
    return cell;
  }

  function widest(table) {
    var most = 0;
    Array.prototype.forEach.call(table.rows, function (row) {
      var width = 0;
      Array.prototype.forEach.call(row.cells, function (cell) { width += cell.colSpan || 1; });
      most = Math.max(most, width);
    });
    return most || 1;
  }

  function addRow(box) {
    var cell = currentCell(box);
    if (!cell) return;
    var row = cell.parentNode, table = row.closest("table");
    var fresh = document.createElement("tr");
    for (var i = 0; i < widest(table); i++) fresh.appendChild(newCell("td"));
    if (row.parentNode.nodeName === "THEAD") {
      var body = table.tBodies[0] || table.appendChild(document.createElement("tbody"));
      body.insertBefore(fresh, body.firstChild);
    } else {
      row.parentNode.insertBefore(fresh, row.nextSibling);
    }
    placeCaret(fresh.cells[Math.min(cell.cellIndex, fresh.cells.length - 1)]);
  }

  function addColumn(box) {
    var cell = currentCell(box);
    if (!cell) return;
    var index = cell.cellIndex, table = cell.closest("table");
    Array.prototype.forEach.call(table.rows, function (row) {
      var tag = row.parentNode.nodeName === "THEAD" ? "th" : "td";
      var after = row.cells[Math.min(index, row.cells.length - 1)];
      row.insertBefore(newCell(tag), after ? after.nextSibling : null);
    });
    placeCaret(cell.parentNode.cells[index + 1] || cell);
  }

  function dropEmptyTable(table) {
    if (!table.rows.length || !table.rows[0].cells.length) table.remove();
  }

  function deleteRow(box) {
    var cell = currentCell(box);
    if (!cell) return;
    var row = cell.parentNode, table = row.closest("table");
    var next = row.nextElementSibling || row.previousElementSibling;
    row.remove();
    Array.prototype.forEach.call(table.querySelectorAll("thead,tbody,tfoot"), function (part) {
      if (!part.rows.length) part.remove();
    });
    dropEmptyTable(table);
    if (next && next.cells && next.cells.length && box.editable.contains(next)) placeCaret(next.cells[0]);
  }

  function deleteColumn(box) {
    var cell = currentCell(box);
    if (!cell) return;
    var index = cell.cellIndex, table = cell.closest("table");
    Array.prototype.forEach.call(Array.prototype.slice.call(table.rows), function (row) {
      if (row.cells[index]) row.deleteCell(index);
      if (!row.cells.length) row.remove();
    });
    dropEmptyTable(table);
    if (box.editable.contains(table) && table.rows[0]) {
      placeCaret(table.rows[0].cells[Math.min(index, table.rows[0].cells.length - 1)]);
    }
  }

  // Tab and Shift+Tab move between cells; Tab in the last cell adds a row.
  function tabInTable(box, event) {
    if (event.key !== "Tab" || event.defaultPrevented || event.altKey || event.ctrlKey || event.metaKey) return;
    var cell = currentCell(box);
    if (!cell) return;
    var table = cell.closest("table");
    var cells = Array.prototype.slice.call(table.querySelectorAll("th,td"));
    var at = cells.indexOf(cell);
    event.preventDefault();
    if (event.shiftKey) {
      if (at > 0) placeCaret(cells[at - 1]);
      return;
    }
    if (at < cells.length - 1) {
      placeCaret(cells[at + 1]);
    } else {
      addRow(box);
      changed(box);
    }
  }

  function paste(box, event) {
    var data = event.clipboardData;
    if (!data) return;
    var html = data.getData("text/html");
    var text = data.getData("text/plain");
    event.preventDefault();
    run(box, "insertHTML", html ? clean(html) : textToHtml(text || ""));
  }

  function toggleSource(box) {
    if (!box.source) {
      sync(box);
      box.source = true;
      box.editable.hidden = true;
      box.area.hidden = false;
      box.area.classList.add("rich-html");
      box.area.focus();
    } else {
      box.source = false;
      box.editable.innerHTML = clean(box.area.value || "");
      box.area.hidden = true;
      box.area.classList.remove("rich-html");
      box.editable.hidden = false;
      box.editable.focus();
    }
    box.sourceButton.setAttribute("aria-pressed", box.source ? "true" : "false");
    box.wrap.classList.toggle("is-source", box.source);
    Array.prototype.forEach.call(box.bar.querySelectorAll(".rich-btn"), function (b) {
      if (b !== box.sourceButton) b.disabled = box.source;
    });
    showTableButtons(box, false);
  }

  function showTableButtons(box, show) {
    box.tableButtons.forEach(function (b) { b.hidden = !show; });
  }

  // The row and column buttons show only while the caret is in a table.
  document.addEventListener("selectionchange", function () {
    boxes.forEach(function (box) {
      if (!box.source) showTableButtons(box, !!currentCell(box));
    });
  });

  Array.prototype.forEach.call(document.querySelectorAll("textarea[data-rich]"), build);
})();
