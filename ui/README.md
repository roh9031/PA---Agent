# ui

Nurse review app (Next.js, TypeScript, plain CSS). One job: let a nurse check every claim in the
drafted letter against its source note in one click, then decide.

```bash
uvicorn mock_payer.app:app --port 8090        # the payer
uvicorn api.app:app --port 8000               # the nurse API
python scripts/load_demo_cases.py             # 16 dev cases into the queue (demo packets, not agent output)

cd ui && npm install
npm run dev                                   # http://localhost:3000
```
`NEXT_PUBLIC_API_URL` points the UI at the API (default `http://localhost:8000`).

| Screen | |
|---|---|
| Queue (`/`) | a worklist table with tabs: To review, Waiting, With payer, Closed, All |
| Review (`/cases/[id]`) | order facts and the agent's recommendation (gates and C1 to C10 in one strip), the letter beside the source notes, and a decision bar |

On the review screen, click a citation in the letter (or press **N** / **P**) and the source pane
opens the note it quotes, scrolls to the passage and marks it. Clicking a marked passage selects its
citation. The bar counts how many citations have been checked. Approving asks for confirmation, and
for a reason when the agent did not recommend approval; the other three actions always need one.
The letter can be edited before approval: tags are checked as you type, and the approval covers the
edited text exactly. After approval the bar sends the request to the payer and polls its status.

**Design rules are in `DESIGN_SYSTEM.md`. Read it before adding a screen or a component**; tokens
are in `app/globals.css` and values are never written inline.

| Path | |
|---|---|
| `app/` | `layout.tsx` (fonts, top bar), `page.tsx` (queue), `cases/[id]/page.tsx` (review), `globals.css` (tokens and primitives), `review.css` |
| `components/` | `CriteriaStrip`, `LetterPane`, `SourcePane`, `DecisionBar`, `AuditTrail`, `Status`, `Notice`, `TopBar` |
| `lib/` | `api.ts` (typed client), `letter.ts` and `marks.ts` (pure: tags, and cutting a note into marked segments), `status.ts` (the words and tones for every status), `format.ts` |

```bash
npm run typecheck     # tsc --noEmit
npm test              # node --test on lib/*.test.ts (Node 24 runs TypeScript directly; no test framework)
npm run build
```

Not done yet: a login (the reviewer's name is typed once and kept in the browser), live updates
(reload to see new cases), and the facts the letter does not cite (only cited passages are marked).
