// notes-bridge — the checklist state of Apple Notes, which the scripting interface cannot see.
//
// Notes stores a note's text as styled paragraphs in its private data model (the NotesShared
// framework). A checklist is not in the note's body HTML at all: the Notes app renders a checklist
// as a plain <ul> there, so a scripted read cannot tell a checklist from a bulleted list, and no
// markup can create one. The state lives on each paragraph's ICTTParagraphStyle: style 103 with an
// ICTTTodo (a stable UUID and a done flag). This program reads and writes exactly that, through the
// private framework, the same way reminders-eventkit writes the Reminders URL attachment through
// ReminderKit: every private call is guarded, and anything unexpected is an error, never a guess.
//
// It links against the real Notes store (NoteStore.sqlite in the group.com.apple.notes container),
// which is why install.sh signs it with the application-groups entitlement for that group: without
// the entitlement the container does not resolve and no note is found. It opens a FRESH
// ICNoteContext rather than the shared one: the shared context never finishes setting up outside
// the Notes app (its managedObjectContext stays nil), while a fresh context connects to the store
// through the XPC store service. A note is addressed by the same id the scripting interface uses:
// that id IS the note's Core Data URI (x-coredata://<store>/ICNote/p<pk>).
//
// Usage: notes-bridge <operation> '<json arguments>'
// One JSON object on stdout; a failure is one line on stderr and exit 1. Nothing else is printed.
//
// Operations:
//   note_paragraphs    {"id"}                                   -> {"paragraphs": [...], "has_checklist": bool}
//   note_checklist_apply {"id", "items": [{"text", "done"}]}
//        Turn paragraphs into checklist items (or fix their done state, keeping the item's todo
//        UUID). Items are matched to paragraphs by their text, in order, skipping the title
//        paragraph; if any item matches no paragraph, nothing is changed.
//   note_checklist_set {"id", "items": [{"todo", "done"}]}
//        Set the done state of existing checklist items, found by their todo UUID. Nothing else
//        about the note is touched.
//
// A paragraph entry is {"text": "...", "checklist": false} or, for a checklist item,
// {"text": "...", "checklist": true, "done": bool, "todo": "<uuid>"}. Paragraphs are in document
// order and include the title paragraph (index 0); a paragraph's text has no trailing newline.

import Foundation
import ObjectiveC
import Darwin

func fail(_ message: String) -> Never {
    FileHandle.standardError.write(("notes-bridge: " + message + "\n").data(using: .utf8)!)
    exit(1)
}

// MARK: - Guarded private-framework calls
//
// Scalar-returning methods are always called through their IMP with a @convention(c) cast:
// NSObject.perform cannot return a scalar (it hands back a garbage pointer and the process
// crashes), which is how the probes read style/done/save results. Object-returning calls go
// through perform, which is safe for them. Every helper returns nil when the object does not
// respond, so a changed private API degrades to an error instead of a crash.

let notesShared = dlopen("/System/Library/PrivateFrameworks/NotesShared.framework/NotesShared", RTLD_NOW | RTLD_LAZY)

func privateClass(_ name: String) -> AnyClass? { objc_getClass(name) as? AnyClass }

func callObj(_ obj: NSObject, _ sel: String) -> NSObject? {
    let s = NSSelectorFromString(sel)
    guard obj.responds(to: s) else { return nil }
    return obj.perform(s)?.takeUnretainedValue() as? NSObject
}

typealias IntFn = @convention(c) (AnyObject, Selector) -> Int
typealias BoolFn = @convention(c) (AnyObject, Selector) -> Bool
typealias VoidIntFn = @convention(c) (AnyObject, Selector, Int) -> Void
typealias VoidObjFn = @convention(c) (AnyObject, Selector, AnyObject) -> Void

func intCall(_ obj: NSObject, _ name: String) -> Int? {
    let sel = NSSelectorFromString(name)
    guard obj.responds(to: sel), let m = class_getInstanceMethod(type(of: obj), sel) else { return nil }
    return unsafeBitCast(method_getImplementation(m), to: IntFn.self)(obj as AnyObject, sel)
}

func boolCall(_ obj: NSObject, _ name: String) -> Bool? {
    let sel = NSSelectorFromString(name)
    guard obj.responds(to: sel), let m = class_getInstanceMethod(type(of: obj), sel) else { return nil }
    return unsafeBitCast(method_getImplementation(m), to: BoolFn.self)(obj as AnyObject, sel)
}

func voidIntCall(_ obj: NSObject, _ name: String, _ v: Int) {
    let sel = NSSelectorFromString(name)
    guard obj.responds(to: sel), let m = class_getInstanceMethod(type(of: obj), sel) else { return }
    unsafeBitCast(method_getImplementation(m), to: VoidIntFn.self)(obj as AnyObject, sel, v)
}

func voidObjCall(_ obj: NSObject, _ name: String, _ v: NSObject) {
    let sel = NSSelectorFromString(name)
    guard obj.responds(to: sel), let m = class_getInstanceMethod(type(of: obj), sel) else { return }
    unsafeBitCast(method_getImplementation(m), to: VoidObjFn.self)(obj as AnyObject, sel, v as AnyObject)
}

func isKind(_ obj: NSObject, _ name: String) -> Bool {
    guard let c = privateClass(name) else { return false }
    let sel = NSSelectorFromString("isKindOfClass:")
    typealias KindFn = @convention(c) (AnyObject, Selector, AnyClass) -> Bool
    guard let m = class_getInstanceMethod(type(of: obj), sel) else { return false }
    return unsafeBitCast(method_getImplementation(m), to: KindFn.self)(obj as AnyObject, sel, c)
}

// MARK: - Opening the store and finding the note

var theContext: NSObject?
var theMOC: NSObject?

func openStore() {
    guard notesShared != nil else { fail("the Notes framework could not be loaded") }
    guard let ctxClass = privateClass("ICNoteContext") else { fail("the Notes framework has no ICNoteContext") }
    let initSel = NSSelectorFromString("initWithOptions:")
    typealias InitFn = @convention(c) (AnyObject, Selector, UInt) -> NSObject?
    guard let m = class_getInstanceMethod(ctxClass, initSel) else { fail("ICNoteContext has no initWithOptions:") }
    guard let uninit = (ctxClass as AnyObject).perform(NSSelectorFromString("alloc"))?.takeUnretainedValue() as? NSObject,
          let context = unsafeBitCast(method_getImplementation(m), to: InitFn.self)(uninit as AnyObject, initSel, 0)
    else { fail("a Notes context could not be created") }
    theContext = context
    // The context connects to the store asynchronously; spin the run loop until its
    // managedObjectContext appears (a second or two), like the probes did.
    for _ in 0..<40 {
        if let moc = callObj(context, "managedObjectContext") { theMOC = moc; return }
        RunLoop.current.run(mode: .default, before: Date().addingTimeInterval(0.25))
    }
    fail("the Notes data store did not open")
}

func onMOC(_ body: @escaping () -> Void) {
    guard let moc = theMOC else { fail("the Notes data store is not open") }
    let sel = NSSelectorFromString("performBlockAndWait:")
    typealias PBF = @convention(c) (AnyObject, Selector, AnyObject) -> Void
    guard let m = class_getInstanceMethod(type(of: moc), sel) else { fail("the Notes context cannot run a block") }
    let block: @convention(block) () -> Void = body
    unsafeBitCast(method_getImplementation(m), to: PBF.self)(moc as AnyObject, sel, block as AnyObject)
}

// Resolve the note inside the MOC's queue. Returns nil when the id does not resolve to a note
// (yet — the Notes app may not have committed a just-created note, so callers retry).
func findNote(_ id: String) -> NSObject? {
    guard let moc = theMOC, let psc = callObj(moc, "persistentStoreCoordinator"), let url = NSURL(string: id) else { return nil }
    guard let oid = (psc as AnyObject).perform(NSSelectorFromString("managedObjectIDForURIRepresentation:"), with: url as AnyObject)?.takeUnretainedValue() as? NSObject else { return nil }
    // existingObjectWithID:error: returns nil for a missing object; objectWithID: would hand back
    // a fault that raises when touched.
    let sel = NSSelectorFromString("existingObjectWithID:error:")
    typealias ExistingFn = @convention(c) (AnyObject, Selector, AnyObject, UnsafeMutablePointer<NSError?>) -> AnyObject?
    if let m = class_getInstanceMethod(type(of: moc), sel) {
        var err: NSError?
        guard let note = unsafeBitCast(method_getImplementation(m), to: ExistingFn.self)(moc as AnyObject, sel, oid as AnyObject, &err) as? NSObject else { return nil }
        return isKind(note, "ICNote") ? note : nil
    }
    guard let note = (moc as AnyObject).perform(NSSelectorFromString("objectWithID:"), with: oid)?.takeUnretainedValue() as? NSObject else { return nil }
    return isKind(note, "ICNote") ? note : nil
}

func openNote(_ id: String) -> NSObject {
    var found: NSObject?
    for attempt in 0..<6 {
        onMOC { found = findNote(id) }
        if let note = found {
            if boolCall(note, "isLocked") == true { fail("the note is locked") }
            return note
        }
        if attempt < 5 { Thread.sleep(forTimeInterval: 0.3) }
    }
    fail("note not found: \(id)")
}

// MARK: - Paragraphs

struct Para {
    var range: NSRange          // includes the trailing newline, except perhaps on the last paragraph
    var text: String            // without the newline
    var style: NSObject?        // the paragraph's ICTTParagraphStyle, if any
    var isChecklist: Bool
    var done: Bool?
    var todoUUID: String        // "" when the paragraph has no todo
}

// The note's paragraphs from its mergeable attributed string. The snapshot returned by
// attributedString is what the probes read: the mergeable string's own string accessor does not
// answer outside the app, the snapshot's does.
func readParagraphs(_ note: NSObject) -> (mergeable: NSObject, paras: [Para])? {
    guard let ms = callObj(note, "mergeableString"), let snap = callObj(ms, "attributedString"),
          let s = callObj(snap, "string") as? NSString else { return nil }
    let ns = s as NSString
    var ranges: [NSRange] = []
    var start = 0
    var i = 0
    while i < ns.length {
        if ns.character(at: i) == 10 { ranges.append(NSRange(location: start, length: i - start + 1)); start = i + 1 }
        i += 1
    }
    if start < ns.length { ranges.append(NSRange(location: start, length: ns.length - start)) }
    let attrSel = NSSelectorFromString("attribute:atIndex:effectiveRange:")
    typealias AttrFn = @convention(c) (AnyObject, Selector, AnyObject, Int, UnsafeMutablePointer<NSRange>) -> AnyObject?
    let attrImp: AttrFn? = class_getInstanceMethod(type(of: snap), attrSel).map { unsafeBitCast(method_getImplementation($0), to: AttrFn.self) }
    var paras: [Para] = []
    for r in ranges {
        var textLength = r.length
        if textLength > 0 && ns.character(at: r.location + textLength - 1) == 10 { textLength -= 1 }
        let text = ns.substring(with: NSRange(location: r.location, length: textLength))
        var style: NSObject?
        var isChecklist = false
        var done: Bool?
        var todoUUID = ""
        if ns.length > 0, let attrImp = attrImp {
            var eff = NSRange(location: NSNotFound, length: 0)
            let at = min(r.location, ns.length - 1)
            if let v = attrImp(snap as AnyObject, attrSel, "TTStyle" as NSString, at, &eff) as? NSObject {
                style = v
                isChecklist = boolCall(v, "isChecklist") ?? false
                if let todo = callObj(v, "todo") {
                    done = boolCall(todo, "done")
                    if let u = callObj(todo, "uuid") as? NSUUID { todoUUID = u.uuidString }
                }
            }
        }
        paras.append(Para(range: r, text: text, style: style, isChecklist: isChecklist, done: done, todoUUID: todoUUID))
    }
    return (ms, paras)
}

func paragraphJSON(_ paras: [Para]) -> [String: Any] {
    let list: [[String: Any]] = paras.map { p in
        if p.isChecklist { return ["text": p.text, "checklist": true, "done": p.done ?? false, "todo": p.todoUUID] }
        return ["text": p.text, "checklist": false]
    }
    return ["paragraphs": list, "has_checklist": paras.contains { $0.isChecklist }]
}

// MARK: - Writing checklist state

// Turn one paragraph into a checklist item with the given done state, keeping its todo UUID when
// it already is one (a re-created todo with the same UUID is what the probes verified: mutating
// the todo in place would not mark the mergeable string changed). The style is a mutable copy of
// the paragraph's current style, so its indent and other formatting survive.
func applyChecklist(_ ms: NSObject, _ para: Para, done: Bool) {
    guard let current = para.style else { fail("a paragraph has no style to convert") }
    guard let copy = (current as AnyObject).perform(NSSelectorFromString("mutableCopy"))?.takeUnretainedValue() as? NSObject
    else { fail("a paragraph style could not be copied") }
    guard let todoClass = privateClass("ICTTTodo") else { fail("the Notes framework has no ICTTTodo") }
    let uuid = para.todoUUID.isEmpty ? NSUUID() : (NSUUID(uuidString: para.todoUUID) ?? NSUUID())
    let initSel = NSSelectorFromString("initWithIdentifier:done:")
    typealias TodoInitFn = @convention(c) (AnyObject, Selector, NSUUID, Bool) -> NSObject?
    guard let tm = class_getInstanceMethod(todoClass, initSel),
          let uninit = (todoClass as AnyObject).perform(NSSelectorFromString("alloc"))?.takeUnretainedValue() as? NSObject,
          let todo = unsafeBitCast(method_getImplementation(tm), to: TodoInitFn.self)(uninit as AnyObject, initSel, uuid, done)
    else { fail("a checklist item could not be created") }
    voidIntCall(copy, "setStyle:", 103)   // 103 is the checklist paragraph style (verified against app-made checklists)
    voidObjCall(copy, "setTodo:", todo)
    // The style is applied RUN BY RUN, each time with that run's own full attribute set:
    // character formatting lives in per-run attributes (ICTTFont and friends), and applying one
    // attribute dictionary over the whole paragraph — setAttributes or addAttributes alike —
    // made the mergeable string flatten the paragraph into a single run (first the formatting
    // vanished entirely; then the whole paragraph took the first run's font). Both verified
    // live against a bold checklist item. Per-run setAttributes keeps every run exactly as it
    // was, with only its paragraph style swapped.
    typealias AttrsFn = @convention(c) (AnyObject, Selector, NSDictionary, NSRange) -> Void
    let setSel = NSSelectorFromString("setAttributes:range:")
    guard let sm = class_getInstanceMethod(type(of: ms), setSel) else { fail("the note text cannot be restyled") }
    let setFn = unsafeBitCast(method_getImplementation(sm), to: AttrsFn.self)
    var runs: [(NSDictionary, NSRange)] = []
    if let snap = callObj(ms, "attributedString") {
        let allSel = NSSelectorFromString("attributesAtIndex:effectiveRange:")
        typealias AllFn = @convention(c) (AnyObject, Selector, Int, UnsafeMutablePointer<NSRange>) -> NSDictionary?
        if let m = class_getInstanceMethod(type(of: snap), allSel) {
            let allFn = unsafeBitCast(method_getImplementation(m), to: AllFn.self)
            var i = para.range.location
            let end = para.range.location + para.range.length
            while i < end {
                var eff = NSRange(location: NSNotFound, length: 0)
                guard let d = allFn(snap as AnyObject, allSel, i, &eff), eff.location != NSNotFound, eff.length > 0 else { break }
                let r = NSIntersectionRange(eff, para.range)
                if r.length > 0 { runs.append((d, r)) }
                i = eff.location + eff.length
            }
        }
    }
    if runs.isEmpty { runs = [(["TTStyle": copy] as NSDictionary, para.range)] }
    for (attrs, range) in runs {
        let merged = NSMutableDictionary(dictionary: attrs)
        merged["TTStyle"] = copy
        setFn(ms as AnyObject, setSel, merged, range)
    }
}

func save(_ note: NSObject) {
    // saveNoteData returns a BOOL, so it goes through the IMP like every scalar (perform crashed
    // the probes here). The context save persists what saveNoteData wrote into the object.
    guard boolCall(note, "saveNoteData") == true else { fail("the note could not be saved") }
    guard let moc = theMOC else { fail("the Notes data store is not open") }
    let sel = NSSelectorFromString("save:")
    typealias SaveFn = @convention(c) (AnyObject, Selector, UnsafeMutablePointer<NSError?>) -> Bool
    guard let m = class_getInstanceMethod(type(of: moc), sel) else { fail("the Notes context cannot save") }
    var err: NSError?
    guard unsafeBitCast(method_getImplementation(m), to: SaveFn.self)(moc as AnyObject, sel, &err)
    else { fail("the note could not be saved: \(err?.localizedDescription ?? "unknown error")") }
}

// MARK: - Operations

func emit(_ value: [String: Any]) {
    guard let data = try? JSONSerialization.data(withJSONObject: value),
          let text = String(data: data, encoding: .utf8) else { fail("the result could not be encoded") }
    print(text)
}

func opParagraphs(id: String) -> [String: Any] {
    var result: [String: Any]?
    onMOC {
        let note = openNote(id)
        guard let read = readParagraphs(note) else { fail("the note's text could not be read") }
        result = paragraphJSON(read.paras)
    }
    return result!
}

func opApply(id: String, items: [[String: Any]]) -> [String: Any] {
    var result: [String: Any]?
    onMOC {
        let note = openNote(id)
        guard let read = readParagraphs(note) else { fail("the note's text could not be read") }
        // Match every item to a paragraph before changing anything: a mismatch means nothing
        // is applied. Paragraph 0 is the title, which is never a checklist item.
        var targets: [(Para, Bool)] = []
        var at = 1
        for item in items {
            guard let text = item["text"] as? String, let done = item["done"] as? Bool
            else { fail("each checklist item needs a text and a done state") }
            var found: Para?
            while at < read.paras.count {
                let para = read.paras[at]
                at += 1
                if para.text.trimmingCharacters(in: .whitespaces) == text.trimmingCharacters(in: .whitespaces) { found = para; break }
            }
            guard let para = found else { fail("the checklist item '\(text)' was not found in the note; nothing was changed") }
            targets.append((para, done))
        }
        for (para, done) in targets { applyChecklist(read.mergeable, para, done: done) }
        if !targets.isEmpty { save(note) }
        guard let after = readParagraphs(note) else { fail("the note's text could not be read back") }
        result = paragraphJSON(after.paras)
    }
    return result!
}

func opSet(id: String, items: [[String: Any]]) -> [String: Any] {
    var result: [String: Any]?
    onMOC {
        let note = openNote(id)
        guard let read = readParagraphs(note) else { fail("the note's text could not be read") }
        var targets: [(Para, Bool)] = []
        for item in items {
            guard let todo = item["todo"] as? String, let done = item["done"] as? Bool
            else { fail("each checklist change needs a todo id and a done state") }
            guard let para = read.paras.first(where: { $0.isChecklist && $0.todoUUID.caseInsensitiveCompare(todo) == .orderedSame })
            else { fail("checklist item \(todo) was not found; nothing was changed") }
            targets.append((para, done))
        }
        for (para, done) in targets { applyChecklist(read.mergeable, para, done: done) }
        if !targets.isEmpty { save(note) }
        guard let after = readParagraphs(note) else { fail("the note's text could not be read back") }
        result = paragraphJSON(after.paras)
    }
    return result!
}

// MARK: - Main

let args = CommandLine.arguments
guard args.count == 3 else { fail("usage: notes-bridge <operation> '<json arguments>'") }
guard let data = args[2].data(using: .utf8),
      let parsed = try? JSONSerialization.jsonObject(with: data),
      let a = parsed as? [String: Any] else { fail("the arguments are not a JSON object") }
guard let id = a["id"] as? String, !id.isEmpty else { fail("a note id is required") }

openStore()
switch args[1] {
case "note_paragraphs":
    emit(opParagraphs(id: id))
case "note_checklist_apply":
    guard let items = a["items"] as? [[String: Any]] else { fail("items are required") }
    emit(opApply(id: id, items: items))
case "note_checklist_set":
    guard let items = a["items"] as? [[String: Any]] else { fail("items are required") }
    emit(opSet(id: id, items: items))
default:
    fail("unknown operation '\(args[1])'")
}
