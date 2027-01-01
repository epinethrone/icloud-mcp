# Changelog

What changed in each release, newest first. The GitHub release notes carry the full detail and the upgrade steps.
Update the Mac helper before the server whenever its version changes.

## Unreleased

- **Changing a draft that waits for a file keeps it waiting.** With `DRAFT_WHILE_WAITING` on, `mail_update_draft` on the draft of such a
  mail made a version that could be approved without the file, or lost a file that was already added. It now keeps waiting, the
  upload link stays good, and an added file stays in.
- **A reply no longer quotes stray zero-width spaces.** They were copied from the received mail into the quote. The approval page then
  warned about hidden characters the agent did not write, and Apple Mail showed the quote in pieces, each behind its own "See More"
  link. Emoji, direction marks and the zero-width spaces that Khmer, Thai, Lao and Burmese use stay as they are.

## 0.15.0

- **A tool refuses an argument it does not have** and names the nearest one, instead of ignoring it. `calendar_update_event` with a
  misspelled `occurrence_start` changed the whole series, and `mail_send_message` with `is_draft` sent the mail. The same goes for
  the fields of a postal address. An app that sent extra arguments without noticing now gets an error.
- **`MAIL_PLAIN_TEXT_ONLY` (off by default) keeps HTML out of outgoing mail and drafts**, so there is only one text to approve. HTML from
  an agent is refused, an HTML message is forwarded as text, and changing a draft that has HTML leaves only its text. A message with
  HTML that was queued before you turned it on is not sent. An HTML file that is attached still goes out as a file. Also, with or
  without the setting, one odd message no longer closes the approval pages: `<ol start>` without a number in its HTML, or a character
  set such as `idna`, made them fail for as long as the message waited, and a received message like that could not be read. Its bare
  words are shown now.
- **A mail can wait for a file.** An attachment with only a `filename` and no `content_base64` makes the mail wait for that
  file, also with `SEND_REQUIRES_APPROVAL=false`. The tool result gives the owner a link to `/dashboard/attach/<id>`, where
  they drop or choose the file and send the mail, and gives the agent an `upload_url` per file, so an agent with a shell can
  send the raw bytes with `curl -T`. The file goes into the stored message, which gets a new hash: the owner approves what
  actually goes out. `PUT /files/<token>` sits outside `/dashboard`, so a sign-in proxy in front of the server has to let
  that path through; the token is its only key. Needs the dashboard. A client that opens links itself (URL elicitation,
  MCP 2026-07-28) shows the owner the attach page directly; its retry gets the first answer and queues nothing twice. Until
  the mail goes out, the owner can replace an added file there or remove it, which puts the empty slot back and locks Send
  again. The agent's upload link stays used up, so only the owner adds the next file.
  `FILE_TOKEN_PREFIX` starts every upload link with a name of your choice (`/files/<prefix>.<token>`), so one proxy in
  front of several of these servers can send each upload to the right one by its path.
- **Attach a file without copying it through the model.** An attachment can name its source: `drive_path` for a file in iCloud Drive,
  `from_mail` (`folder`, `uid`, `index`, `uidvalidity`) for an attachment of a received mail. It works only while `drive_get_file` or
  `mail_get_attachment` is on, and limits, approval and the log of reads stay the same.
  A misspelled field in an attachment is now refused, instead of sending the mail without its file. The limit on one request to `/mcp`
  follows `MAX_ATTACHMENT_BYTES`, so a file within that limit is no longer refused for its base64 size.
- **A forwarded email attachment goes out as the mail it is.** When a message you forward carries an attached email, it is
  now sent with its original bytes and headers untouched, so signatures such as DKIM still verify; before, it was written
  in a form no reader could take apart again, and reading it back failed. An attached mail nested more than 20 levels deep
  is refused with a clear error instead of failing. A mail file you attach yourself still goes out as a file, exactly as given.
- **Changing a draft keeps the emails attached to it.** `mail_update_draft` left an attached email empty when it changed anything else
  in the draft. It now stays byte for byte, and a text file keeps its character set, also when it is forwarded.
- **The approval page names everyone a message goes to.** A crafted address header in a saved draft could read differently once the
  message was stored, so approving it also sent it to an address the page had not shown. The recipients now come from the stored
  message, and one that waits with other recipients than the page named is not sent.
- **A reply to all no longer goes to your own other addresses.** Replies left out only the From address. They now leave out every
  address that is yours: the Apple ID, the mail logins and `OWNER_ADDRESSES`. `name@icloud.com`, `name@me.com` and `name@mac.com`
  count as one person, also for invitations, and `mail_find_correspondent` no longer lists you under another address. One you name
  in `cc` yourself is kept.
- **Replies can come from the address that received the message.** With `SENDER_ADDRESSES` (off when empty) you list the iCloud
  aliases and custom-domain addresses you send from. A reply then comes from the one your mail server says the message was
  delivered to. To and Cc count only when it does not say, because a sender can write any address there. `from_address` on
  `mail_send_message`, `mail_forward_message` and `mail_update_draft` picks one for other mail, and the result names the address
  that was used. While the setting lists an address, mail from any other one is refused, when it is queued and again when you
  approve it. If you empty the setting, that check is off: a message that already waits from another address can still be
  approved, and the approval page shows that address. An entry that is not a plain address stops the server.
- **The sender list and bulk clean-up work on more than one message again.** Since 0.13.0, with imapclient 4.0 or later (the Docker
  image has 4.3.0), `mail_list_senders`, `mail_run_bulk_action` and `mail_undo_bulk_action` stopped with "invalid literal for int()"
  as soon as two messages were involved. They stopped before anything was moved or marked, so no mail was changed.
- **A line separator in a name or subject no longer breaks the activity log.** A text with U+2028, U+2029 or U+0085 in it split its
  line in two when the log was read: the entry was missing on the Activity page, which said the log had been changed.
- **Repeat calendar reads ask one question instead of one per calendar.** Events read are kept in memory for up to 10 minutes and
  used only when the server, asked on that same call, reports that the calendar has not changed. `CALDAV_CACHE_SECONDS=0` turns it
  off. `calendar_export_events` now reads calendars in parallel. Numbers in docs/PERFORMANCE.md.
- **The activity log can also record what agents read.** `AUDIT_READS=true` (off by default) writes one line for each tool call that
  only reads: the app, the tool, where it looked, what it asked for and the subjects of the messages it opened, never their text.
  What it asked for can be search words, an address, an iMessage chat, a person or place in Photos, a Drive path, or which health
  figures and dates. For Maps the line does not say which place, and the clock and the two diagnostics are left out. These lines go to
  `DATA_DIR/reads.jsonl`, are kept for `AUDIT_KEEP_DAYS` and have their own filter on the Activity page; the other lists and the
  Overview do not change.
- **Old activity entries go on time.** They were dropped only when a new one was written, so on a quiet server, or with
  `AUDIT_LOG=false`, they stayed longer than `AUDIT_KEEP_DAYS`. The server now looks every hour.
- **The Activity page opens faster when the log is long.** It checks the entries added since the last look, and all of them again
  when an older one was changed.
- **A send that broke off is no longer offered for a second approval.** When the connection was lost after the message had been
  handed to the mail server, it went back in the queue as "not sent", and approving it again could deliver it twice. It now
  leaves the queue, a copy goes to Drafts, and the approval pages say for three days that it may or may not have gone out, also
  when the server itself stopped in the middle of a send. Only a clear refusal, or a connection that never opened, puts it back.
  An agent that sends directly gets the same answer instead of the advice to look in Sent.
- **The approval page names a recipient the mail server refused** instead of listing everyone as sent to.
- **A queue that cannot be saved stays as it was**, so a full disk no longer loses or resends a message, and a damaged
  `outbox.json` is kept as `outbox.damaged` instead of being overwritten.
- **`DRAFT_WHILE_WAITING` (off by default) also saves mail that waits for approval in Drafts**, so you can read, change or send it
  in your mail app. Approving or discarding it moves the draft to Trash, `mail_update_draft` on that draft replaces the waiting
  message, and a draft you sent, edited or deleted cancels it. The server looks for that by itself while such a message waits, every
  minute at first and then ever less often, and when you open the dashboard. A draft that is missing in the first half minute may
  only be slow to show up, so it cancels nothing yet.
- **A saved draft that waits for approval (`mail_send_draft`) is checked just before it is sent**, with or without the setting: if
  you sent, edited or deleted it in the meantime, the waiting copy is cancelled instead of going out as well.
- **Both also notice a message you sent from a mail app that left the draft behind**: the server looks at what was added to Sent since
  the message was queued (at most the newest 200) for the same subject, people, text and attachments. The same subject and people
  with other text or attachments is a warning that needs a tick before it is sent. This is best effort: a message your mail app did
  not save in Sent is not noticed.
- **An agent cannot cancel a waiting message through its draft or through Sent.** Moving or deleting that draft is refused, also in
  the moment the message is being queued, and so is moving mail into Sent while a message with a draft waits. What was in Sent
  before the message was queued never counts.
  `mail_update_draft` on a draft queued with `mail_send_draft` now replaces the waiting message; the old text used to stay in the
  queue.
- **A misspelt safety setting stops the server instead of turning the protection off.** `SEND_REQUIRES_APPROVAL=ture` was read as
  false, so mail went out without approval; the same went for every other switch, for `IMAP_SECURITY` and `SMTP_SECURITY` (an
  unknown value signed in without encryption) and for `DASHBOARD_SETTINGS`. The server now names the setting and does not start.
  **Before upgrading**, check that your switches are true, yes, on or 1, or false, no, off or 0, and that `CALDAV_AUTH`, if you set
  it, is `auto` or `basic`: any other value was read as `auto`, and now stops the server too. New and off by default:
  `APPROVAL_LOCKED=true` refuses to start unless mail approval is on and the dashboard cannot turn it off.
- **Hardening.** Web pages refuse a request body over 256 KB before reading it; app registrations are limited in size, and a flood of
  them no longer blocks a new one (the oldest unanswered make room); a result from the Mac helper is dropped from memory once
  delivered; more ways of hiding text in HTML mail are recognised, and messages spelled in invisible variation selectors are removed.
- **python-multipart 0.0.37 in the Docker image, for CVE-2026-149228**, about form bodies that take very long to parse. It is fixed
  in 0.0.35, which is now the oldest version pip and uvx install with this server.
- **A client can hear that you approved or discarded a request.** With the MCP events extension (beta), a client polls for `approval.decided` and gets the `outbox_id`, the kind and the decision, so an agent learns your decision without asking you. Approved does not mean delivered, and a request that expires is not reported. An event never holds a text, subject, name or address. There is nothing to set up, and nothing changes for clients without events.

## 0.14.1

- **The server.json description fits the MCP Registry again.** The 0.14.0 description named every area and ran to 130 characters, over the registry's 100-character limit, so the registry refused the 0.14.0 publish and kept 0.13.0 as its latest. The description now names the same areas within the limit. Nothing else changes: 0.14.1 is 0.14.0 with this fix.

## 0.14.0

- **Calendar speaks .ics both ways.** `calendar_export_events` writes one or all calendars in a date range to a single iCalendar document, the events as stored (a series stays a series, with its rule and exceptions). `calendar_import_events` brings an .ics file in the way this repo handles anything that cannot be undone: the first call only previews — every event, which are already on the target calendar under the same uid (skipped, so a second import of the same file adds nothing), and how many guests each event would lose — and the import happens on a second, confirming call. Guests and the organizer are never carried over, so importing never sends an invitation.

- **Photos can write now — behind a switch that is off by default.** With `ENABLE_PHOTOS_WRITE=true` (on top of `ENABLE_PHOTOS`) the server registers five more tools: `photos_set_favorite`, `photos_create_album`, `photos_add_to_album`, `photos_remove_from_album` and `photos_trash_photo`. Trashing follows the two-call pattern of every permanent delete here: a preview, then a confirm token bound to the photo's file name and date; the photo lands in Recently Deleted. Without the switch nothing that changes the library is registered, and `READ_ONLY` removes the write tools like any other write. The PhotoKit program already held read-write authorization; the new operations need helper 0.9.11.

- **Workouts survive the full Health export.** Importing the Health app's own export (`health.py import`) used to throw its Workout elements away; it now keeps each one — activity, start, duration, energy burned and distance — in the store on the Mac, and the new `health_list_workouts` tool lists them, filtered by date range and activity. The Shortcut's daily exports never carried workouts, so the list is empty until a full export has been imported. Mac helper 0.9.11.

- **The direct-send tradeoff is now stated where the settings live.** The README security section, the settings table and .env.example say plainly that turning off send approval (mail, iMessage or calendar invites) means a prompt-injected agent can send in a single call with no human check (injection = send), and that safety screening is advisory only: it warns, it never blocks.
- **The Docker build now installs exactly what was reviewed.** Runtime and passkey dependencies are pinned with hashes in requirements.lock (generated by pip-compile from pyproject.toml), the Dockerfile installs them with --require-hashes from a base image pinned by digest, the compose file pins the cloudflared image by digest, and CI runs pip-audit against the lockfile.

- Hardening batch from the security audit: the publish workflow verifies the mcp-publisher tarball against the checksum published with the release instead of piping a download into tar; mail attachments and the helper's note and reminder attachment paths refuse an oversized base64 string on its length before decoding anything; the Photos helper asks PhotoKit for a preview-sized rendition and streams full originals to a file with a running byte count, so an oversized original is never held in memory in full; mail and calendar extraction caps how many events and JSON-LD nodes it walks, and how deep, before it starts; the server's own access log is off, so pending ids in query strings are never written to a log; reminder attachment file names that are exactly "." or ".." are refused, since they would stage outside the helper's private directory.
- **READ_ONLY now means it everywhere.** health_refresh_data was annotated as a read, but it runs a
  command on the Mac and stores the export that comes back, so a read-only server could still make the
  Mac do work and write files. It is annotated as the write it is and, like the other writes, is not
  registered under READ_ONLY; the instructions no longer point at it there either. The dashboard
  settings pages also escaped READ_ONLY: they now render view-only under it, saving, resetting and
  restarting to apply settings are refused, whatever DASHBOARD_SETTINGS says.
- **A stranger guessing the owner password can no longer lock the owner out.** Failed password sign-ins
  were counted in one global budget across the connect page, the outbox and the dashboard, so ten wrong
  guesses from anywhere refused the owner's own correct password everywhere for 15 minutes. Failures are
  now counted per source address (the tunnel's client header when there is one, else the peer address):
  a locked-out source locks only itself out, and the correct password from anywhere else still works.
  Passkey sign-in was never counted and is unchanged.

- **Deleting one thing now takes the same two calls as deleting a folder or a list.** `reminders_delete_reminder`,
  `reminders_delete_smart_list`, `reminders_delete_template`, `contacts_delete_contact` and `calendar_delete_event`
  used to delete on the first call. Each now previews first: the call deletes nothing and returns what would go,
  with a `confirm_token` bound to it (the reminder's title, the contact's name and version, the event's summary);
  the delete only happens on a second call carrying that token, and anything changed since the preview refuses
  it. Mac helper 0.9.10: `reminder_delete` learned the preview itself (and re-checks the title as it deletes),
  because no existing operation could read one reminder back by id.

- **One-click unsubscribe can no longer be DNS-rebound into the local network.** The List-Unsubscribe POST
  resolves the hostname once, checks that every answer is a public address, and pins the connection to a
  checked address (TLS still verifies the original hostname), so a sender whose DNS answers differently for
  the connection cannot steer the request at a private or link-local target.

- **The privacy check is now a gate that reads images and knows personal data.** It scans text and images
  (embedded text plus OCR; an image it cannot OCR fails rather than being skipped), refuses IBANs, mail
  addresses and Dutch mobile numbers that pass their reality checks, and matches a personal-data denylist that
  never lives in this repository — CI reads it from the `PRIVACY_DENYLIST` secret, local runs from the
  gitignored `dev/privacy-denylist.local.txt`. The same check runs as a pre-push hook (`dev/hooks/pre-push`),
  `--self-test` proves it still catches a planted fake canary in a text file and in an image, and CONTRIBUTING
  now states the synthetic-fixtures rule: generated demo data only, never a screenshot or export of a real app
  or library.

- **README accuracy pass, extended after the helper 0.9.6 to 0.9.9 landings.** Every claim audited against the
  merged code, with the tool counts taken from the server itself under each configuration: 126 tools at most
  (50 with no Mac helper areas, 123 with every helper area on including Photos, 2 more for allowlisted
  Shortcuts, and 1 more when iMessage sending is turned on). Reminders has 29 tools and Notes 20; Photos is
  described with its `ENABLE_PHOTOS` gate, its read-only nature and its two stated limits (people's names are
  not exposed to any program, and `keyword` matches file names); Messages has 3 tools by default, sending a
  fourth that is registered only when it is turned on; `TOOLS=essential` is a core of 21 and `TOOLS` accepts
  `photos` as an area; the prompts list includes Catch up on my messages; the test count says over 900; the
  Limits section agrees with the `IMAP_POOL_SIZE` default of 3 and names Photos among the areas that need the
  Mac; the troubleshooting table covers the Photos permission; the `/outbox` note describes the redirect to
  the dashboard that 0.13 made; and the version summary mentions 0.13.

- **Mac helper 0.9.9: Photos, read-only.** Four new tools behind `ENABLE_PHOTOS`: `photos_search_photos` (by date range,
  place, file name, favorites or media type, newest first, optionally inside one album), `photos_list_albums` (the owner's
  albums, the smart albums Photos keeps and folders, each with its count), `photos_get_photo` (one photo's metadata: date,
  place, dimensions, file type and size, the albums holding it) and `photos_get_photo_data` (the image itself,
  base64-encoded, as the original file up to 7 MiB or a `preview` JPEG at most 1024 px on its long side; a larger original
  is refused with its size, never cut short). A new helper program (`bin/photos-cli`, built by the installer from
  `mac-helper/photos/`) does the work through PhotoKit, with an embedded `NSPhotoLibraryUsageDescription` and the bundle id
  `local.icloud-mac-helper.photos`, so the first use asks for Photos access like the Reminders program does; a limited
  grant works too. Read-only means read-only: the program only ever fetches, and neither the helper's nor the server's
  operation table has a Photos write. Two limits are stated rather than hidden: PhotoKit on macOS exposes neither people's
  names nor the keywords typed in the Photos app to any program, so `keyword` matches file names and a `person` search is
  refused with that explanation; and place search reverse-geocodes each located photo's coordinates on the Mac, capped at
  300 photos per search.

- **Mac helper 0.9.8: the rest of Reminders — flagged and Urgent reminders, pinned and Groceries lists, smart
  lists, templates and attachments.** New tools `reminders_update_flagged` and `reminders_update_urgent`
  (the flag and the macOS 26 Urgent state; `reminders_list_reminders` now shows both), `reminders_update_list_pinned`
  and `reminders_update_list_groceries` (a Groceries list files new items under category sections by itself;
  `reminders_list_lists` now shows `pinned`, `groceries` and `grocery_locale`), `reminders_list_smart_lists`,
  `reminders_create_smart_list` (tag, priority and flagged filters, all/any) and `reminders_delete_smart_list`,
  `reminders_list_templates`, `reminders_create_template`, `reminders_create_list_from_template` and
  `reminders_delete_template`, and `reminders_list_attachments` plus `reminders_create_image_attachment` and
  `reminders_create_file_attachment` (an image is stored with its dimensions and shows as a photo; any other
  file — a PDF, a text file, an archive — is stored as a file attachment, typed from its name's extension,
  and the read side lists image, file and audio attachments alike). None of this exists in EventKit, so the writes
  go through the same private ReminderKit bridge as sections (the flagged, urgent-alarm, grocery and attachment
  change-item contexts of a save request; account-level change items for smart lists and templates), guarded so
  an unavailable private API fails the call instead of half-applying it. The state ReminderKit has no fetch for
  (flagged/urgent, pinned/groceries, the smart lists and templates themselves, saved attachments) is read,
  read-only, from Reminders' own store database, the way section memberships already were; a store that cannot
  be opened makes those reads report themselves unavailable, never invented. The routes were cross-checked
  against RemCTL (viticci, MIT), which reaches the same contexts and store columns.

- **Mac helper 0.9.7: reminders lists have sections, and reminders have subtasks.** New tools
  `reminders_list_sections` (each section with the ids of its reminders), `reminders_create_section`,
  `reminders_move_reminder_to_section` (or `section_id`/`section_name` on `reminders_create_reminder`),
  `reminders_list_subtasks` and `reminders_create_subtask`; `reminders_list_reminders` now shows a subtask's
  `parent_id` and, when the Mac can read them, a reminder's `section` and `section_id`. EventKit exposes neither
  feature, so both go through the private ReminderKit bridge the URL field already uses (REMSaveRequest for
  section creation, section membership and subtask creation; the parent's subtask context for reading subtasks),
  guarded so an unavailable private API fails the call with a clear message instead of half-applying it. Saved
  section memberships have no ReminderKit read at all (the change item's memberships are a write-only delta), so
  they are read, read-only, from the membership JSON ReminderKit itself stores on the list's record; when that
  store cannot be opened the sections still list, with `memberships_available: false` and no section shown on
  reminders. A subtask is an ordinary reminder once created, so `reminders_complete_reminder`,
  `reminders_update_reminder` and `reminders_delete_reminder` work on its id unchanged. Sections and subtasks
  were previously documented here as having no API behind them; that was true of EventKit only.
- **Mac helper 0.9.6: notes gain pinning, tags, smart folders and section edits, and a file can be attached.**
  Nine new tools. `notes_create_attachment` attaches a file (up to 7 MiB, its type taken from the filename or
  passed as a UTI) through the notes bridge operation that already existed for the self-test. `notes_update_pin`
  pins or unpins a note, and every `notes_read_note` now also returns `is_pinned` and `tags`, because neither is
  in a note's body and the scripting interface cannot see them. Tags are Notes' hashtags: `notes_append_tag`
  and `notes_delete_tag` add and remove one on a note (creating the tag when it is new), `notes_list_tags`
  lists the library's tags, and `notes_list_notes_by_tag` lists the notes carrying one. A tag lives in a note's
  text as a hashtag attachment in Notes' private data model, so the notes bridge gained operations for all of
  this (`note_meta`, `note_set_pinned`, `note_tag_add`, `note_tag_remove`, `note_tags`, `notes_by_tag`), each
  verified against Notes' own derived tag list before it is reported — including the two awkward cases the
  live tests found: a hashtag Notes has marked for deletion (an unused tag on its way out) does not count as
  the tag, and a body rewrite, whose HTML cannot carry a hashtag, leaves the tag's attachment behind, which
  removal now also clears. `notes_list_smart_folders` lists smart folders with the tags each collects, and
  `notes_create_smart_folder` creates one with the query Notes itself writes for a tag folder
  (`note_smart_folders`, `note_smart_folder_create`). `notes_update_note_section` rewrites or appends to the
  body under one heading only: the note's body is split into its top-level blocks and every block outside the
  section — the heading's own included — is written back byte for byte, so a section edit cannot reformat the
  rest of the note; checklists and attachments inside the section are kept the same way a full Markdown
  rewrite keeps them. The write self-test gained a pin/tag/section round trip.


- **Mac helper 0.9.5: place search returns opening hours.** `maps_search_places` places (and the resolved places in
  `maps_get_travel_time`) now carry `opening_hours` and `open_now` when Apple Maps knows the hours: all seven days,
  Monday first, each with `opens`/`closes` intervals in the place's local time, and `open_now` worked out in the
  place's own time zone. MapKit exposes no public hours property (checked on the macOS 27 SDK), so the Maps program
  reads the hours Apple Maps itself shows from the map item's underlying place data through runtime introspection,
  validates the whole week (seven weekdays, whole-minute intervals within the day, no overlaps) and omits both
  fields entirely when the data is missing or malformed: hours are never guessed, and no other data source is used.

- **Mac helper 0.9.4: note attachments can be read, and edits keep them.** Two new tools: `notes_list_attachments`
  lists a note's attachments in document order (id, name, file name, UTI type, kind — image, pdf, table, gallery,
  drawing, audio, url or file — and size; a gallery's photos are listed under the gallery, each with its own id), and
  `notes_get_attachment` returns one attachment's bytes base64-encoded (up to 7 MiB; a larger one is refused with its
  size). Attachment bytes are not in a note's body and the scripting interface cannot return them, so the helper's
  notes bridge gained three operations for them (`note_attachments`, `note_attachment_data`, and an internal
  `note_attachment_add` the write self-test uses to build its fixture). `notes_append_to_note` and
  `notes_update_note` no longer refuse a note that has attachments: an append keeps the old body verbatim, a
  Markdown rewrite puts each attachment's body block back where the text's `[attachment]` line stands (attachments
  the text does not mention go at the end, as they all do in plain mode), the blocks are counted again in the new
  body with the old body restored when the count falls short, and the helper compares Notes' own attachment list
  before and after — a rewrite that would lose an attachment is undone and reported as not made. An attachment
  embedded inside other content (not on its own line in a Markdown read) still refuses, as does a text with more
  `[attachment]` lines than the note has attachments. The write self-test gained an attachments round trip (add a
  photo and a PDF, list and fetch them, rewrite the body, fetch them again byte for byte).

- **Mac helper 0.9.3: notes have real checklists.** In Markdown mode, checklist lines (`- [ ]` / `- [x]`) now become
  real Notes checklist items instead of being refused, a Markdown read returns their states, and an update that only
  ticks or unticks items changes nothing else in the note. Checklist state lives in Notes' private data model, not in
  the note body, so the helper gains a second small program, `bin/notes-bridge` (built by the installer from `notes/`,
  like the Reminders program), which reads and writes that state through the private NotesShared framework, signed
  with the application-groups entitlement for the Notes store. The Markdown `content_hash` covers the checklist state
  as well as the stored HTML, so a ticked item is a change like any other; plain mode now refuses a note that contains
  a checklist, as it already refused tables, because plain text cannot carry one. A rewrite (a text change, or an
  append) has its checklist items put back by the bridge, and if that fails the old body is restored and the change
  reported as not made. The write self-test gained a checklist round trip.

- **Mac helper 0.9.2: notes take Markdown.** `notes_create_note`, `notes_append_to_note` and `notes_update_note` take
  `format` (`"plain"` by default, unchanged, or `"markdown"`): headings, bulleted and numbered lists, tables, bold,
  italic, strikethrough, code and links become real Notes formatting, and `notes_read_note` with `format="markdown"`
  returns the note as Markdown, without the title line. Checklists are refused: Notes stores them in its private data
  model, not in the note body, and nine HTML markups tried on the Mac all came back as plain lists or text, so no markup
  can create one. In markdown mode the `content_hash` is over the stored HTML, and a note with a table can be rewritten
  because the table round-trips through Markdown; plain mode still refuses tables. Raw HTML in Markdown input is
  escaped, never passed through.

- **Mac helper 0.9.0: reminders can carry a link, tags and a location.** `reminder_create` and `reminder_update` take
  `url` (an http(s) link shown on the reminder; `""` clears it on update), `tags` (single words, stored as #hashtags in
  the notes, which the Reminders app indexes) and a location alarm (`location_latitude` and `location_longitude`,
  `location_title`, `location_radius_meters`, `location_proximity` arrive/leave; `clear_location` removes it on
  update). The list view shows the URL and the location alarm in alerts. Subtasks, flags, assigning a reminder to a
  person and image attachments have no EventKit API behind them, so they are not offered: `EKReminder` has no
  parent/child, flagged, assignee or attachment property, and `EKCalendarItem.attendees` is read-only.

- **Mac helper 0.9.1: the URL field the Reminders app shows now works.** EKCalendarItem.url is not displayed by
  the Mac app (confirmed Apple limitation), so the helper now also writes the URL as a REMURLAttachment through the
  private ReminderKit framework (port of go-eventkit's bridge), guarded so it falls back to EKCalendarItem.url when the
  private API is unavailable. The list view prefers the attachment URL. A diagnostic `reminder_url_attachment`
  operation reads the attachment directly.

- **Review fixes on the 0.9.0 change.** An empty URL is accepted as "clear" and never validated as an address;
  tag dedupe splits on any whitespace, not only spaces; the location radius is clamped to the system maximum.

- **The dashboard works better with a screen reader.** The row arrows are no longer read out, the Overview table has a
  caption and headers, the waiting count is said in words, results and newly arrived requests are announced, focus stays
  in place through live updates, a request chosen on Approvals is scrolled to and focused, and Undo goes away after its
  5 seconds even when a screen reader keeps focus on it.

## 0.13.0

- **Connecting an app works again with the dashboard on.** The styled connect page's `form-action` now lists the
  requesting client's callback origin, so the browser follows the approval redirect instead of silently blocking it
  (clients showed "Request expired"). Only the pending request's own redirect origin is added; an invalid one adds nothing.
- **Mac helper: iMessage works on macOS 14.** The reader no longer fails with `no such column: m.associated_message_emoji`: it checks
  which columns `chat.db` has and reads the emoji column as empty where macOS 14 lacks it (custom-emoji reactions arrived in macOS 15).
- **Mac helper installs on macOS 14.** `install.sh` no longer stops when the Maps program cannot be built (the macOS 14 SDK has no
  `.cycling`; cycling is offered only on macOS 15 and later) and carries on with Reminders, Notes and Drive, and it creates
  `~/Library/LaunchAgents` when it is missing on a fresh account.
- **One interface for the owner.** With the dashboard on (the default) every `/outbox` address redirects to
  `/dashboard/approvals`, and tools return that page as `approve_at`. Approving now always follows the dashboard's sign-in
  rules: with `OWNER_PASSWORD_LOGIN=false` the owner password no longer releases messages on `/outbox`. The page that
  approves a new app connection uses the dashboard's look, and the site root links the dashboard. With `DASHBOARD=false`
  `/outbox` and the old pages stay as they were.
- **Mac helper 0.8.1: iMessage to a conversation Messages no longer shows.** Messages scripts only the conversations it
  currently shows, while chat.db keeps all of them, so a send to an older 1:1 conversation (and
  `--selftest-imessage-send` to your own address) failed with 'Messages does not know that conversation or handle'. For
  a 1:1 conversation the helper now falls back to its one participant over iMessage; a group never does.
- **SMS-only conversations are refused before they are queued.** `imessage_send_message` used to queue a message to a
  conversation that exists only as SMS, and the Mac refused it only after the owner approved it. Now the tool refuses at
  once and names the same person's 1:1 iMessage conversation that the allowlist permits, so the agent can send there.
- **A refresh sent twice keeps the app signed in.** A client that sends the same refresh token again within
  `REFRESH_TOKEN_GRACE_SECONDS` (default 60, 0 = off) gets the pair it was just exchanged for instead of `invalid_grant`,
  only while that pair is valid. Parallel refreshes and retries after a lost response no longer sign an app out. Kept in
  memory only.
- **The owner's dashboard.** `/dashboard` shows what is waiting for approval, what agents changed, the connected apps and
  whether each service answers, on a phone or a computer. It signs in with a passkey (WebAuthn, optional extra `[passkey]`,
  in the Docker image) or the owner password, which `OWNER_PASSWORD_LOGIN=false` turns off once a passkey exists. Sessions
  are stored as hashes; every form carries a CSRF token and must come from the server's own address. `/outbox` still works.
- **Activity log.** Writes by agents, approvals, sign-ins, connected and signed-out apps are recorded in
  `DATA_DIR/audit.jsonl` (names, addresses and subjects, no message bodies, hash-chained, `AUDIT_KEEP_DAYS`, `AUDIT_LOG`).
- **Calendar invitations can wait for approval.** `ALLOW_CALENDAR_INVITES=approve` holds every calendar change that would
  make iCloud email other people on the dashboard. Approving writes exactly the held object with `If-Match` (or
  `If-None-Match` for a new event), so an event changed in the meantime is never overwritten.

- **The dashboard updates itself and installs as an app.** Overview and Approvals pick up new requests within 15 seconds;
  Send and Discard work without reloading, a request can be opened and approved on the Overview, and a discard can be undone
  for 5 seconds; the Overview's separate "Open Approvals" button is gone. Polling does not extend the session. A manifest and a service worker that caches nothing make it
  installable; the stylesheet moved to `static/dashboard.css`.

- **Sign-in noise: summarized, and the owner's passkey sign-in stays.** Failed sign-ins held back by the lock are counted
  and written as one summary line when the ten-minute window ends, even if nothing follows. Sign-in tickets are signed with
  a per-process key instead of being stored, count as used only after a sign-in with the passkey succeeds, and are voided by
  a restart, so challenge floods cannot fill anything or evict the owner's sign-in.

- **Settings in the browser.** The dashboard lists every setting with where its value comes from and can change what the
  server does (areas, mail, invitations, contacts, the Mac helper, read-only, the dashboard). Values go to
  `DATA_DIR/settings.json`, are checked before saving and apply after a restart; weakening protection asks for the owner again.
  Addresses, ports, OAuth redirect hosts, tokens and connections stay in the environment. `DASHBOARD_SETTINGS=view|off`.

## 0.12.1

- **Agents are told which tool is for which job.** The server's instructions now open with a short WHICH TOOL map: one line
  per goal (find mail, write mail, file mail, people, calendar, reminders, notes, files, messages, health...) naming the tool
  for each step. It is built from the tools actually registered, so `TOOLS=essential`, a read-only server or an area that is
  off never points an agent at a tool it does not have. Tests check that every tool is in the map and that the instructions
  name only real tools. Three routing hints the map now covers were shortened in the rules.

## 0.12.0

- **Breaking: tool names.** Every tool is now `<area>_<verb>_<noun>`. The 36 names that had a verb alone are renamed below.
  `TOOLS` still accepts the old names (with a warning). Clients see the new names after reconnecting; update any prompt,
  allow list or deny list that names a tool.

  | Old | New | Old | New |
  |---|---|---|---|
  | `mail_search` | `mail_search_messages` | `reminders_list` | `reminders_list_reminders` |
  | `mail_send` | `mail_send_message` | `reminders_create` | `reminders_create_reminder` |
  | `mail_reply` | `mail_reply_to_message` | `reminders_update` | `reminders_update_reminder` |
  | `mail_forward` | `mail_forward_message` | `reminders_complete` | `reminders_complete_reminder` |
  | `mail_mark` | `mail_mark_messages` | `reminders_move` | `reminders_move_reminder` |
  | `mail_move` | `mail_move_messages` | `reminders_delete` | `reminders_delete_reminder` |
  | `mail_delete` | `mail_delete_messages` | `notes_list` | `notes_list_notes` |
  | `mail_unsubscribe` | `mail_unsubscribe_from_list` | `notes_read` | `notes_read_note` |
  | `calendar_rsvp` | `calendar_respond_to_event` | `notes_create` | `notes_create_note` |
  | `contacts_search` | `contacts_search_contacts` | `notes_update` | `notes_update_note` |
  | `contacts_get` | `contacts_get_contact` | `notes_append` | `notes_append_to_note` |
  | `contacts_create` | `contacts_create_contact` | `notes_move` | `notes_move_note` |
  | `contacts_update` | `contacts_update_contact` | `notes_delete` | `notes_delete_note` |
  | `contacts_delete` | `contacts_delete_contact` | `drive_list` | `drive_list_folder` |
  | `shortcuts_list` | `shortcuts_list_shortcuts` | `drive_search` | `drive_search_files` |
  | `shortcuts_run` | `shortcuts_run_shortcut` | `drive_read` | `drive_read_file` |
  | `drive_move` | `drive_move_item` | `drive_write` | `drive_write_file` |
  | `drive_trash` | `drive_trash_item` | `health_refresh` | `health_refresh_data` |

  Mac helper operation names are unchanged.
- **Apple Health** (`ENABLE_HEALTH`, off by default; Mac helper 0.7.0): daily figures, one day in detail, and freshness from
  exports the owner's iPhone writes with a Shortcut, kept in a private store on the Mac, plus a one-off import of the Health
  app's full export. Overlapping exports never count twice; a day without data is reported as missing, not as zero.
- **ChatGPT can sign in by default:** `OAUTH_ALLOWED_REDIRECT_HOSTS` now also lists `chatgpt.com` and `chat.openai.com`, and
  their origins are accepted, next to Claude and local clients such as Codex. Every sign-in still needs the owner password;
  a deployment that sets the variable itself keeps its own list.
- **Hidden text in mail:** Outlook's styling no longer sets off the warning; it appears only when the hidden part reads like
  instructions to an assistant. `mail_get_message(show_hidden=true)` shows what was hidden, marked as untrusted.

## 0.11.0

- **Injection hardening** (#71): an invitation allowlist and attendee cap (`INVITE_ALLOWLIST`, `MAX_ATTENDEES`); text hidden
  in HTML mail removed with a warning; subjects, display names and listings screened, not only bodies; an optional
  classifier of your own (`SAFETY_SCREEN=command:<path>`); agent-added contact addresses journaled and marked
  (`CONTACTS_ALLOW_EMAIL_CHANGES`); `MAIL_MAX_AGE_DAYS`; the agent cannot rewrite its own notes file in iCloud Drive.
- **iCloud MCP Control**, a menu bar app for the Mac (`menubar/`): status, health, pause, restart and stop, owner passcode,
  iCloud app-specific password, and the connected apps (which ones, when each was last used, sign out one or all).
- Admin API for it, off unless `ADMIN_PORT` is set: loopback only, on its own port, token in `DATA_DIR/admin-token`.
- Pause: while `DATA_DIR/paused` exists every tool except the diagnostics answers that the server is paused.
- A passcode or app-specific password changed through the admin API is stored in `DATA_DIR/overrides.json` and takes
  precedence over the environment.
- The approval page has a "Discard all" button per queue. It clears only the messages shown on the page, so one queued later
  stays. An exact repeat of a waiting message is queued once, and a full queue tells the agent not to retry.
- Safety warnings on a stranger's text in more places: unsubscribe results, the sample in a bulk-action preview, and the
  subjects shown before deleting a mail folder.
- A calendar event with an unreadable date (a malformed invitation) is left out of listings instead of failing them. The booking
  extractor keeps the other events of an attachment when one is broken.
- Fuzz tests for the parsers that read other people's data: contact cards, invitations and repeat rules, booking data,
  List-Unsubscribe headers and the Messages decoder.

## 0.10.0

- Apple Maps (`ENABLE_MAPS`, Mac helper 0.6.0): `maps_get_travel_time` (walking, cycling, driving, public transport; for a
  departure or arrival time) and `maps_search_places`. With Maps on, calendar travel time uses a measured value first, else a
  labelled Apple Maps estimate.
- iMessage (`ENABLE_IMESSAGE`): `imessage_list_chats`, `imessage_read_chat`, `imessage_search_messages` over your own Messages
  history (the whole history unless `IMESSAGE_MAX_AGE_DAYS` limits it; `IMESSAGE_HIDDEN_CHATS` hides chats; service senders
  such as banks and one-time codes are hidden unless `IMESSAGE_HIDE_SHORT_CODES=false`; handles match however they are
  written), and a "Catch up on my messages" prompt.
- iMessage sending (`imessage_send_message`), off by default: owner approval on `/outbox` by default (independent of mail),
  an allowlist that starts empty, and a never-send list on the server and on the Mac itself. iMessage only; each send confirmed.

## 0.9.0

- Saved drafts: `mail_send_draft` sends a draft exactly as saved (same checks and approval as `mail_send`; the draft then goes to
  Trash), `mail_update_draft` changes one without losing it.
- Mail folders: `mail_update_folder` renames, `mail_delete_folder` deletes; a folder's mail always goes to Trash first, after a
  confirm step. The mailbox's own folders are refused.
- Calendars: `calendar_create_calendar`, `calendar_update_calendar` (rename), `calendar_delete_calendar` (never the default
  calendar; one with events only after a preview and its token).
- Contact groups, in the format the Contacts app uses: list, read, create, rename, add and remove members, delete (only the
  group, never its members). A contact shows the groups it is in. Fixed: a group card was listed as if it were a person.
- Reminders (Mac helper 0.5.0): repeating reminders, extra alerts, listing completed reminders with when they were done, and
  creating, renaming and deleting lists (deleting a list with reminders needs a preview and its token: Reminders has no trash).
- A server call that needs a newer Mac helper says so and asks for the update, instead of failing with "unknown operation".

## 0.8.0

- **Calendar reads cannot be stalled by a stranger's invitation:** a series that would repeat more than 48 times a day
  (every second or minute, or an hourly or daily rule multiplied up with BYMINUTE / BYSECOND lists) is no longer expanded.
  The calendar library expanded such rules before our guard saw them, so one invitation could hang a read until the tool
  timed out. Only the series' dated exceptions come through; the result counts the skipped series in `series_not_expanded`
  and never repeats their text. New and updated events refuse such rules too.
- **Stale message numbers are always caught on destructive mail actions:** `uidvalidity` is now required on `mail_delete`,
  `mail_move` and `mail_mark`. Breaking: a call without it is refused, and the agent retries with the value every search,
  thread and changes result carries.
- **Forwarded state is back:** mail results say `forwarded` again (lost in 0.6.0 when results became leaner).
- The Mac's hostname is no longer shown by `icloud_get_helper_status`.
- Mac helper 0.4.2: note backups older than 30 days move to the Trash once a day (never deleted outright).
- The sign-in and outbox pages follow the system light or dark mode.
- A failing integration test now fails the build; `CHANGELOG.md` and `CONTRIBUTING.md` added.

## 0.7.0

- Every tool name follows `area_verb_noun`; eleven tools renamed (`mail_changes` became `mail_list_changes`, `icloud_now`
  became `icloud_get_time`, and so on). `TOOLS` still accepts the old names.
- `mail_send` and `mail_reply` explain attachments; the instructions say which areas need the Mac helper.
- Mac helper 0.4.1.

## 0.6.0

- Calendar about four times faster on real iCloud (warm connections, all calendars read at once); mail reads fetch text
  only; sign-in at start (`WARMUP_ON_START`).
- Instructions built from the enabled tools; your own rules with `AGENT_NOTES_FILE`; `icloud_get_time` (then `icloud_now`),
  replies owed, clash and duplicate checks, invitations still to answer.
- One safe retry on a dropped connection, never after a write; timeouts name the slow step. Mac helper 0.4.0.

## 0.5.0

- Security hardening from a full audit (read-only mode, IMAP search text, invitations on recurring events, no duplicate
  events on retry, contact card fields, scrubbed errors). `reminders_move`.

## 0.4.2

- Privacy release.

## 0.4.1

- `calendar_move_event`; a privacy check on every pull request.

## 0.4.0

- Reused mail connections, what-changed tokens, newsletter radar, safe bulk clean-up with undo, safe unsubscribe, exact
  bookings, editable notes, search inside Drive files, birthdays, Shortcuts.

## 0.3.0

- One-click Claude Desktop bundle, free time, RSVP, single dates of a series, invitation delivery reports, all-folder
  search, the health check.

## 0.2.0

- Local mode for Claude Desktop and Claude Code, postal addresses, reading many messages at once, PyPI.
