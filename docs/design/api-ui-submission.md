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
2. the API's integrity check on delivery and on approval: every quote must be the exact cited span,
   every `[F#]` tag must name a verified fact, or the case is `blocked`;
3. the Submission service's gate: a nurse's approval bound to the letter by SHA-256.

## The UI
`ui/` is the nurse's screen over this API. Its design rules are in `ui/DESIGN_SYSTEM.md`. What it
assumes about the data: the letter is plain text with `[F#]` tags; each document's `text` is the
exact string the facts' offsets index; a fact the letter cites and that passed the API's check is
marked in its note, and clicking a tag opens that passage.

## Contracts
- **`schemas/review_packet.schema.json`**: what the orchestrator hands the API. Patient, coverage,
  order and orderer (EHR ids); `recommendation` (decision, gates, criteria results, flags,
  rationale); `letter.text` with `[F#]` tags; `facts` (as `schemas/fact.schema.json`); `documents`
  with the exact text the offsets index into; optional `verification`.
- **`schemas/submission_request.schema.json`**: what the API (or the orchestrator, through the MCP
  tool) hands the Submission service after approval.

## Open points
- **[orchestrator]** Does the orchestrator PUT the packet to the API, or should the API pull it from
  shared state (Postgres)? The API assumes a PUT. A `returned` case expects a revised packet on the
  same case id; the nurse's comment is in `review.comment`. What should `/intake` call to start a run?
- **[drafter]** The letter is plain text with `[F#]` tags, one fact id per tag. If the drafter wants
  sections or structured claims, the UI can render them, but the tag format should stay.
- **[verifier]** `verification.deterministic.checks[]` and `verification.llm` are shown to the nurse
  as reported. Tell me the check names and whether the verifier LLM returns per-claim findings; the
  UI could then mark individual sentences.
- **[EHR]** `documents[].text` must be the same string the extractor's offsets index into (no
  newline or whitespace normalisation between the EHR MCP, the extractor and this packet).
  Structured (FHIR-only) evidence has no character span: the extractor design proposes
  `source.kind: "resource"`; the packet and the integrity check will need that case once it lands.
- **Storage.** Cases are in memory today. The Postgres store needs a migration (cases, reviews,
  audit) and replaces `api/store.py` behind the same four methods.
- **Auth.** No authentication or roles yet. `reviewer` must come from a login before any use beyond
  a demo; the audit trail already records it on every event.
- **Payer.** The mock pends then certifies on polling. `Claim/$inquire`, subscriptions and
  cancellations are not implemented.
