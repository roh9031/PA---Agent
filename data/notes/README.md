# data/notes

Generated clinical notes (synthetic only), one folder per case, written by
`data/generators/note_writer.py` and checked by `data/generators/auto_check.py`.

- `<case_id>/note-N.txt`: the note text, for slot N of the built bundle (`<case_id>:note-N`).
- `<case_id>/note-N.evidence.json`: the slot (type, date, author, setting), the patient context the
  writer was given, the facts (MUST / MAY), the **evidence map** `[{fact, quote, start, end}]` (each quote
  is an exact substring of the note at those offsets; these are the gold evidence labels the agent is
  graded against), the declared typos `[{typo, correct}]` and the provenance (provider, model, model
  version, prompt version, prompt SHA-256, attempts, token usage, time). Notes written in a Claude Code
  session (`note_writer --drafts-dir`) have provider `claude-code-session` and no token usage.
- `.rejected/` (gitignored): drafts that failed the auto-check, kept for debugging only.

Notes are not reproducible, so they are committed and never regenerated unless `note_writer --force`
is passed. After a rebuild of the bundle, rerun `note_writer <case_id>` (no `--force`) to embed the
saved text again.

_Status: mri-0001..0007 written in a Claude Code session (claude-opus-5-5; prompt note-writer-5,
except mri-0001 notes 0-2 and 4, written under note-writer-4); mri-0001 reviewed and approved,
mri-0002..0007 awaiting review; mri-0101..0108 not started._
