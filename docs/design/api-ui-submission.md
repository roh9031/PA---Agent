# Nurse API, UI and submission: design note

**Status:** built as a first vertical slice (mock payer, Submission MCP, nurse API, nurse UI) against
demo packets, ahead of the pipeline. Owner: Amiya (UI / API / Submission stream; secondary Cata and
Jaidev). The contracts below need agreement from the people who produce or consume them; open points
are marked **[orchestrator]**, **[drafter]**, **[verifier]**, **[EHR]**.

## The flow
```
clinic -> POST /intake -> (orchestrator runs the agent) -> PUT /cases/{id}/packet
       -> nurse reviews in the UI -> POST /cases/{id}/review (approve / return / request_info / escalate)
       -> POST /cases/{id}/submit -> Submission service -> payer (PAS) -> status polling
```
Three places enforce "the LLM never invents facts" on the way out, each independently:
1. the pipeline's own verifiers (not built yet);
2. the API's integrity check on delivery and on approval: every quote must be the exact cited span
   (a resource fact's quote the rendering of its value), every `[F#]` tag must name a verified fact
   and be written one fact per tag, or the case is `blocked`;
3. the Submission service's gate: a nurse's approval bound to the letter by SHA-256, read from the
   API's review record and never from the request itself.

Two more rules close gaps found in review (December 2026): a review names the packet `revision` it
is about and is refused if a newer packet has arrived, and the Submission service is built with a
lookup of the review record, so a caller that writes its own `approval` block is refused.

## The UI
`ui/` is the nurse's screen over this API. Its design rules are in `ui/DESIGN_SYSTEM.md`. What it
assumes about the data: the letter is plain text with `[F#]` tags; each document's `text` is the
exact string the facts' offsets index; a fact the letter cites and that passed the API's check is
marked in its note, and clicking a tag opens that passage.

## Contracts
- **`schemas/review_packet.schema.json`**: what the orchestrator hands the API. Patient, coverage,
  order and orderer (EHR ids); `recommendation` (decision, gates, criteria results, flags,
  rationale); `letter.text` with `[F#]` tags; `facts` (as `schemas/fact.schema.json`, note or
  resource); `documents` with the exact text the offsets index into and its `text_sha256` from the
  extractor's document index; `evidence_coverage` (the extractor result's `coverage` records, renamed
  because `coverage` is the member's insurance here); optional `verification`.
- **`schemas/submission_request.schema.json`**: what the API (or the orchestrator, through the MCP
  tool) hands the Submission service after approval.

## Open points
- **[orchestrator]** Does the orchestrator PUT the packet to the API, or should the API pull it from
  shared state (Postgres)? The API assumes a PUT. A `returned` case expects a revised packet on the
  same case id; the nurse's comment is in `review.comment`. What should `/intake` call to start a run?
- **[drafter]** The letter is plain text with `[F#]` tags, one fact id per tag (`[F2][F3]`, which
  is what the drafter writes). The deterministic verifier also reads `[F2, F3]`; the API and UI
  refuse that form instead of reading it, so the three agree on every letter that gets through. If
  the grouped form should be allowed, change `review.read_tags`, `ui/lib/letter.ts` and
  `tests/fixtures/citation_tags.json` together. If the drafter wants sections or structured claims,
  the UI can render them, but the tag format should stay.
- **[verifier]** `verification.deterministic.checks[]` and `verification.llm` are shown to the nurse
  as reported. Tell me the check names and whether the verifier LLM returns per-claim findings; the
  UI could then mark individual sentences.
- **[EHR]** `documents[].text` must be the same string the extractor's offsets index into (no
  newline or whitespace normalisation between the EHR MCP, the extractor and this packet).
- **[extractor] [verifier] Structured (FHIR-only) evidence.** The packet now takes resource facts
  (`source: {kind: "resource", resource_id, path}`), so a letter citing a lab can be delivered. The
  API checks what it can without the chart: the quote must be `structured.render(type, value)`.
  It does not check that the resource exists or that `value` is what the resource says
  (`verify_resource_fact` needs the chart), and the nurse sees the rendered quote and the resource
  id, not the record. To be agreed with the extractor and verifier owners: should the packet carry
  the cited resources (so the API can re-derive the value and the UI can show the record), or
  should the API fetch them from the EHR MCP by id?
- **Storage.** Cases are in memory today. The Postgres store needs a migration (cases, reviews,
  audit) and replaces `api/store.py` behind the same four methods.
- **Auth.** No authentication or roles yet. `reviewer` must come from a login before any use beyond
  a demo; the audit trail already records it on every event.
- **Payer.** The mock pends then certifies on polling. `Claim/$inquire`, subscriptions and
  cancellations are not implemented.
