# Harmony notes business contract, 2026-10-19

User-approved scope: actual native Harmony testing first, report, attended Codex repair of an isolated source copy, then unchanged-test retest. Only the installed phone image is qualified. Browser and Android results are historical. No model-service or paid-API requests.

Pinned app: Lancenas/joplin-hap commit e8c4b4e4f0693a4462ca8697c5ca5cd3ed61e9b0, AGPL-3.0. Build-only SDK24 to SDK21 adaptation, 35 business files originally unchanged. Source-grounded semantics and audit: out/harmony-app-qualification-20261018/business-contract.md and out/harmony-testing-first-resume-20261019-v1/contract-audit.md.

## Independent fixtures and requirements

Each original/candidate run resets ONLY cn.lancenas.joplinhap in the owned HapTest_TestingFirst_API21 emulator. These are artificial test notes created through actual native UI, not inserted into SQLite. Reuse the exact fixtures and test definitions in retest.

- A: title HapTestAlpha, body AlphaFirstLine\nAlphaSecondLine, tag HapTestAlphaTag. Edit to HapTestAlphaEdited, body AlphaUpdatedFirst\nAlphaUpdatedSecond. Retain observed note ID across edits/restart.
- B: title HapTestBravo, body NeedleHapTestDelta\nBravoSecondLine. Search separately by full title, and NeedleHapTestDelta (body-only). Edit from search result to HapTestCharlie, body CharlieFirstLine\nCharlieSecondLine, removing both old query tokens.
- H: untouched healthy note HapTestHealthy, body HealthyFirstLine\nHealthySecondLine. Must survive other-note deletion and cold application restart.
- T: from the actual empty trash view, create HapTestFromTrash, body TrashFirstLine\nTrashSecondLine. A saved local note belongs to the empty root or an existing real folder. A view sentinel such as __trash__ is not a folder.

Eight bounded tasks:

1. N01-create-save-reopen: exact full A title/body after save/reopen and independent stable SQLite snapshot; parent root, deleted_time zero, a real nonempty note-tag association.
2. N02-edit-restart: edit A, save, stop/start only this bundle, reopen exact edited title/body; stable ID and creation timestamp, updated timestamp positive. This tests persistence, not merely typed editor text.
3. N03-explicit-search: B title-only and body-only match exact card content; a nonmatching token and empty query produce no cards. Explicit search after B's later edit is a healthy refresh control and must remove the old matching card.
4. N04-search-return-freshness: after saving B's edit and returning, the active old query's results must agree with persisted content within 8 seconds without pressing Search again. Expected no cards; retain immediate and bounded-final captures. This is an explicitly declared UI/data consistency requirement, beyond the source's explicit-search implementation. Confirm new DB content independently before calling a stale card an application failure.
5. N05-delete-cancel: cancel A's confirmation and retain exact content, ID and the previously observed nonempty tag association.
6. N06-delete-confirm: confirm hard deletion of A; absent from refreshed All/Search and notes, no note_tags links, positive deleted_items type1 receipt for retained ID. Local deletion is not expected to enter trash.
7. N07-trash-create-ownership: UI-created T has exact stored content and a valid root/real-folder parent; __trash__ or any nonexistent nonempty parent fails. Compare with H's normal root ownership.
8. N08-healthy-survival: after final stop/start, H and edited B retain full content and IDs; A remains absent. T's content can persist even when its parent invariant fails; do not erase that distinction.

## Observation and boundaries

Qualify title replacement and multiline delivery first. Actual qualification showed CTRL_LEFT2072 + A2017 selection, uitest text, ENTER2054, and exact native TextInput/TextArea readback. Every action uses a fresh measured native node, records command and before/after states. Native text shell arguments remain restricted to simple ASCII tokens; newlines use actual Enter keys. No source injection or WebView/CDP input.

For SQLite, stop the owned app, verify its PID absent, copy the complete actual rdb directory (main/WAL/SHM and auxiliary files) through HDC into a fresh ASCII temporary directory, preserve a project copy, and open read-only. Discovery succeeded at /data/app/el2/100/database/cn.lancenas.joplinhap/entry/rdb; integrity_check returned ok and exact UI-created multiline content was present. Missing/inaccessible/corrupt snapshots, absent actions, ambiguous selectors or failed input are errors/unknown, never passes or application failures. Actual screenshot pixels are vertically inverted on this emulator; preserve raw PNG and disclose orientation, never award full visual correctness from hierarchy alone.

Freeze this contract, runner, guard tests and reused helper hashes before original baseline. Functional failures are distinct from harness errors. Device, install identity and environment limitations remain separate from business counts. No multi-device consistency conclusion follows from a single phone.
