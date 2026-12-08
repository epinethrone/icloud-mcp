// Create a note. Arguments: title, body, folder (name; "Notes" if omitted), format ("plain" or "markdown").
// Notes stores HTML, so text is escaped, never trusted as markup. With format=markdown the body is
// Markdown (headings, lists, tables, bold/italic/strikethrough, code, links); checklists are refused,
// because Notes stores them in its private data model, not in the note body, so no markup can create one.
function esc(s) { return String(s).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;"); }

// ---- Markdown -> Notes HTML. Shared block: keep identical in note_create.js and note_update.js. ----
var CHECKLIST_RE = /^(\s*)[-*]\s+\[[ xX]\](\s|$)/;

function mdInline(s) {
  // Escape first: raw HTML in the input is never passed through. The inline
  // patterns below only match * ` [ ] ( ) ~, none of which escaping touches.
  s = esc(String(s));
  var code = [];
  s = s.replace(/`([^`\n]+)`/g, function (m, c) { code.push("<code>" + c + "</code>"); return "\u0000" + (code.length - 1) + "\u0000"; });
  s = s.replace(/\[([^\]\n]+)\]\(([^)\s]+)\)/g, function (m, text, url) {
    if (!/^(https?:\/\/|mailto:)[^\s"'<>]+$/.test(url)) return m;
    return "<a href=\"" + esc(url) + "\">" + mdInlineInner(text) + "</a>";
  });
  s = mdInlineInner(s);
  s = s.replace(/\u0000(\d+)\u0000/g, function (m, i) { return code[+i]; });
  return s;
}
function mdInlineInner(s) {
  s = String(s).replace(/\*\*([^*]+)\*\*/g, "<b>$1</b>");
  s = s.replace(/~~([^~]+)~~/g, "<strike>$1</strike>");
  s = s.replace(/(^|[^\w*])\*([^*]+)\*/g, "$1<i>$2</i>");
  return s;
}

function isTableSep(line) {
  var cells = line.trim().replace(/^\||\|$/g, "").split("|");
  return cells.length > 0 && cells.every(function (c) { return /^:?-{1,}:?$/.test(c.trim()); });
}
function splitRow(line) {
  return line.trim().replace(/^\||\|$/g, "").split("|").map(function (c) { return c.trim(); });
}

function markdownToHtml(text) {
  var lines = String(text).split("\n");
  var i, line;
  for (i = 0; i < lines.length; i++) {
    if (CHECKLIST_RE.test(lines[i])) {
      throw new Error("checklists are not supported: Notes stores them in its private data model, not in the note body, so no markup can create one. Nothing was changed.");
    }
  }
  var out = [];
  var n = lines.length;
  var needSep = false; // a list or table block just ended: separate it from the next list/table block
  var listStack = []; // {ol, indent, items:[]}
  function popLevel() {
    var top = listStack.pop();
    var html = (top.ol ? "<ol>" : "<ul>") + top.items.join("") + (top.ol ? "</ol>" : "</ul>");
    var parent = listStack[listStack.length - 1];
    if (parent) parent.items[parent.items.length - 1] += html;
    else { out.push(html); needSep = true; }
  }
  function closeLists() { while (listStack.length) popLevel(); }
  function sepIfNeeded(nextIsListOrTable) {
    if (needSep && nextIsListOrTable) out.push("<div><br></div>");
    needSep = false;
  }
  function listItem(ol, indent, html) {
    while (listStack.length && listStack[listStack.length - 1].indent > indent) popLevel();
    var top = listStack[listStack.length - 1];
    if (!top || top.indent < indent) { listStack.push({ ol: ol, indent: indent, items: [] }); top = listStack[listStack.length - 1]; }
    else if (top.indent === indent && top.ol !== ol) {
      popLevel(); // the other kind at this level ends here; needSep is set by popLevel
      sepIfNeeded(true);
      listStack.push({ ol: ol, indent: indent, items: [] }); top = listStack[listStack.length - 1];
    }
    top.items.push("<li>" + html + "</li>");
  }
  var inFence = false, fenceLines = [];
  function emitFence() {
    fenceLines.forEach(function (l) { out.push("<div><font face=\"Courier\"><tt>" + esc(l) + "</tt></font></div>"); });
    fenceLines = [];
  }
  var pendingTable = null; // {rows: [line, ...]}
  function emitTable(t) {
    var html = "<table>" + t.rows.map(function (line) {
      return "<tr>" + splitRow(line).map(function (c) { return "<td><div>" + mdInline(c) + "</div></td>"; }).join("") + "</tr>";
    }).join("") + "</table>";
    out.push(html);
    needSep = true;
  }
  for (i = 0; i < n; i++) {
    line = lines[i];
    if (inFence) {
      if (/^```\s*$/.test(line)) { inFence = false; emitFence(); }
      else fenceLines.push(line);
      continue;
    }
    var fence = line.match(/^```(\w*)\s*$/);
    if (fence) { closeLists(); sepIfNeeded(false); inFence = true; fenceLines = []; continue; }
    if (/^\s*$/.test(line)) {
      closeLists();
      if (pendingTable) { emitTable(pendingTable); pendingTable = null; }
      continue;
    }
    var h = line.match(/^(#{1,6})\s+(.*)$/);
    if (h) {
      closeLists(); if (pendingTable) { emitTable(pendingTable); pendingTable = null; }
      sepIfNeeded(false);
      var level = Math.min(h[1].length, 3);
      out.push("<h" + level + ">" + mdInline(h[2].trim()) + "</h" + level + ">");
      continue;
    }
    if (/^(\*\*\*|---|___)\s*$/.test(line)) { closeLists(); if (pendingTable) { emitTable(pendingTable); pendingTable = null; } sepIfNeeded(false); out.push("<hr>"); continue; }
    var ul = line.match(/^(\s*)[-*]\s+(.*)$/);
    var ol = line.match(/^(\s*)\d+[.)]\s+(.*)$/);
    if (ul || ol) {
      if (pendingTable) { emitTable(pendingTable); pendingTable = null; }
      sepIfNeeded(true);
      var indent = Math.floor((ul ? ul[1] : ol[1]).replace(/\t/g, "  ").length / 2);
      listItem(!!ol, indent, mdInline((ul ? ul[2] : ol[2]).trim()));
      continue;
    }
    if (/^\|/.test(line.trim())) {
      closeLists();
      if (!pendingTable) {
        if (i + 1 < n && isTableSep(lines[i + 1])) {
          sepIfNeeded(true);
          pendingTable = { rows: [line] };
          i++; // skip the separator row
          continue;
        }
        sepIfNeeded(false);
        out.push("<div>" + mdInline(line.trim()) + "</div>");
        continue;
      }
      pendingTable.rows.push(line);
      continue;
    }
    if (pendingTable) { emitTable(pendingTable); pendingTable = null; }
    closeLists();
    sepIfNeeded(false);
    out.push("<div>" + mdInline(line.trim()) + "</div>");
  }
  if (inFence) { emitFence(); }
  if (pendingTable) { emitTable(pendingTable); }
  closeLists();
  return out.join("");
}
// ---- end of shared Markdown -> Notes HTML block ----

function run(argv) {
  var a = JSON.parse(argv[0]);
  var format = a.format || "plain";
  if (format !== "plain" && format !== "markdown") throw new Error("format must be 'plain' or 'markdown'. Nothing was created.");
  var app = Application('Notes');
  var folder = app.folders.byName(a.folder || "Notes");
  var folderName = folder.name();                                     // throws "not found" for an unknown folder
  var html = "<h1>" + esc(a.title) + "</h1>";
  if (a.body) html += format === "markdown" ? markdownToHtml(a.body)
    : "<div>" + String(a.body).split("\n").map(esc).join("<br>") + "</div>";
  var n = app.Note({ body: html });
  folder.notes.push(n);
  return JSON.stringify({ id: n.id(), title: n.name(), folder: folderName });
}
