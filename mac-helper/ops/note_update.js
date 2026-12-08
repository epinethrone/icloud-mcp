// Change the text of one note: append text to it, or replace its text. Arguments: id, title (the note's current title),
// expected_hash (content_hash from note_read, so a note that changed since it was read is never overwritten), text, mode
// ("append" or "replace"), format ("plain" or "markdown"). Refuses locked notes, notes with attachments (rewriting their
// body could drop the attachments) and notes in Recently Deleted. One exception: a table is an attachment in Notes' data
// model, and in markdown mode a table round-trips, so a note whose attachments are all tables may be rewritten. Before any change the old HTML is saved to
// ~/Library/Application Support/icloud-mac-helper/note-backups/.
// Text is escaped, never trusted as markup. "append" keeps the existing formatting; "replace" keeps the title as the heading
// and turns the rest into the new text. With format=markdown the text is Markdown (headings, lists, tables, bold/italic,
// links, code); checklists are refused. In markdown mode the content_hash is over the stored HTML (note_read's markdown
// hash), and a note with a table may be rewritten because the table round-trips through Markdown; in plain mode the hash is
// over the plain text and tables are still refused, since plain text cannot carry one.
var RECENTLY_DELETED = ["recently deleted", "onlangs verwijderd", "zuletzt gelöscht", "récemment supprimées", "eliminadas recientemente"];
function norm(s) { return String(s || "").replace(/\s+/g, " ").trim().toLowerCase(); }
function esc(s) { return String(s).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;"); }

// FNV-1a: the same function note_read uses for content_hash.
function contentHash(text) {
  var h = 0x811c9dc5;
  for (var i = 0; i < text.length; i++) { h ^= text.charCodeAt(i); h = (h + ((h << 1) + (h << 4) + (h << 7) + (h << 8) + (h << 24))) >>> 0; }
  return ("00000000" + h.toString(16)).slice(-8);
}

function textHtml(text) { return "<div>" + String(text).split("\n").map(function (l) { return l ? esc(l) : "<br>"; }).join("</div><div>") + "</div>"; }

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

function findNote(app, id) {
  var n = app.notes.byId(id);
  try { n.id(); return n; } catch (e) {}
  var folders = app.folders();
  for (var i = 0; i < folders.length; i++) {
    var c = folders[i].notes.byId(id);
    try { c.id(); return c; } catch (e2) {}
  }
  throw new Error("note not found (-1728)");
}

function backup(id, html, env) {
  var dir = env.home + "/Library/Application Support/icloud-mac-helper/note-backups";
  var name = dir + "/" + String(id).replace(/[^A-Za-z0-9]+/g, "_").slice(-60) + "-" + env.stamp + ".html";
  return env.write(dir, name, html) ? name : null;
}

function update(app, a, env) {
  if (a.mode !== "append" && a.mode !== "replace") throw new Error("mode must be 'append' or 'replace'. Nothing was changed.");
  if (!a.text) throw new Error("text is empty. Nothing was changed.");
  var format = a.format || "plain";
  if (format !== "plain" && format !== "markdown") throw new Error("format must be 'plain' or 'markdown'. Nothing was changed.");
  var n = findNote(app, a.id);
  var title = n.name();
  if (norm(title) !== norm(a.title)) throw new Error("title does not match: this id belongs to a note titled '" + title + "'. Nothing was changed.");
  var locked;
  try { locked = n.passwordProtected() === true; } catch (e) { throw new Error("could not check whether the note is locked. Nothing was changed."); }
  if (locked) throw new Error("the note is locked, so it is never changed. Nothing was changed.");
  var folder = null;
  try { folder = n.container().name(); } catch (e2) {}
  if (folder !== null && RECENTLY_DELETED.indexOf(norm(folder)) >= 0) throw new Error("the note is in Recently Deleted. Nothing was changed.");
  var attachments;
  try { attachments = n.attachments().length; } catch (e3) { throw new Error("could not check the note for attachments. Nothing was changed."); }
  if (attachments > 0) {
    // A table counts as an attachment in Notes' data model. In markdown mode a table
    // round-trips, so a note whose attachments are all tables may still be rewritten.
    var tables = format === "markdown" ? (String(n.body() || "").match(/<table[\s>]/gi) || []).length : 0;
    if (attachments > tables) throw new Error("the note has " + attachments + " attachment(s); rewriting it could lose them, so it is not changed. Nothing was changed.");
  }
  var old = String(n.body() || "");
  var current = format === "markdown" ? contentHash(old) : contentHash(String(n.plaintext() || ""));
  if (current !== a.expected_hash) throw new Error("the note changed since it was read (content_hash " + a.expected_hash + " is now " + current + "). Read it again first. Nothing was changed.");
  if (format === "plain" && /<table[\s>]/i.test(old)) throw new Error("the note contains a table, which plain text cannot carry, so it is not changed. Read it as markdown to edit it. Nothing was changed.");
  var saved = backup(n.id(), old, env);
  if (!saved) throw new Error("could not save a backup of the note first. Nothing was changed.");
  var html;
  if (format === "markdown") {
    html = a.mode === "append" ? old + "<div><br></div>" + markdownToHtml(a.text)
      : "<h1>" + esc(title) + "</h1>" + markdownToHtml(a.text);
  } else {
    html = a.mode === "append" ? old + textHtml(a.text) : "<h1>" + esc(title) + "</h1>" + textHtml(a.text);
  }
  n.body = html;
  var afterText = String(n.plaintext() || "");
  var afterHash = format === "markdown" ? contentHash(String(n.body() || "")) : contentHash(afterText);
  return { id: n.id(), title: n.name(), folder: folder, mode: a.mode, content_hash: afterHash, backup: saved,
           chars: afterText.length };
}

function run(argv) {
  var a = JSON.parse(argv[0]);
  ObjC.import("Foundation");
  var env = {
    home: ObjC.unwrap($.NSHomeDirectory()),
    stamp: new Date().toISOString().replace(/[-:]/g, "").replace(/\..*/, ""),
    write: function (dir, path, text) {
      $.NSFileManager.defaultManager.createDirectoryAtPathWithIntermediateDirectoriesAttributesError(dir, true, $({ NSFilePosixPermissions: 448 }), null);
      return $.NSString.alloc.initWithUTF8String(text).writeToFileAtomicallyEncodingError(path, true, $.NSUTF8StringEncoding, null);
    }
  };
  return JSON.stringify(update(Application('Notes'), a, env));
}
