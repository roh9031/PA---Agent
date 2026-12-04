# Nurse review UI: design system

Practical rules for anyone (person or model) adding to `ui/`. Tokens live in `app/globals.css`;
change a value there, never inline. If a screen needs something this file does not cover, extend
the system here first.

## 1. Who this is for and what they do
A prior-authorization nurse works a queue of cases the agent has prepared. For each one they must
decide, quickly and defensibly, whether the drafted letter is true to the chart, then approve it
for submission, send it back, ask the clinic for more, or pass it to a physician reviewer. They are
expert, repetitive users on a desktop monitor, reading dense clinical text for hours.

The product's one promise is **every claim can be checked against its source in one click**.
Everything on the review screen serves that. The interface should feel like a well-kept chart room:
quiet, exact, nothing decorative, nothing that looks like a consumer app or an analytics dashboard.

Tasks, in order of importance:
1. Check each citation in the letter against the source note (the core loop).
2. Decide: approve, return, request information, escalate. Always with a name, usually with a reason.
3. See what the agent concluded and why (gates, criteria C1 to C10, flags), without it dominating.
4. Triage the queue: what needs me now, what is waiting on someone else, what the payer said.

Assumptions (change here if they change): desktop first, 1280 px and up is the design width;
there is no login yet, so the reviewer types their name once and it is kept in the browser;
the letter is plain text with `[F#]` tags; demo cases are marked as such and never look like
agent output.

## 2. Direction: paper and ink
Chosen over two alternatives: a dark "ops console" (wrong mood for hours of prose reading, and
highlighted quotes read worse on dark) and a card-and-badge SaaS dashboard (it would turn a reading
task into a tile grid). Paper and ink fits because the nurse is comparing two documents.

- Warm paper background, white document surfaces, near-black ink. One accent, a deep ink teal,
  for the primary action, links and the selected citation. Colour otherwise means status only.
- The **highlighter** is the signature element: the quote behind the selected citation is marked
  in highlighter yellow in the source note. Yellow is used for nothing else.
- Hairline borders separate regions. No shadows except under the two sticky bars. Corners are
  2 px: these are documents and forms, not bubbles.
- No icon set. Status is a word with a small square of colour beside it. No pills, no gradients,
  no illustration, no emoji.
- Motion: the source pane scrolls the quote into view and the highlight fades in over 150 ms.
  Nothing else moves.

## 3. Typography (IBM Plex, one family in three roles)
| Role | Face | Where |
|---|---|---|
| Interface | IBM Plex Sans 400 / 500 / 600 | chrome, tables, forms, labels |
| Letter | IBM Plex Serif 400 / 600 | the drafted letter: it is correspondence, and serif sets it apart from the source at a glance |
| Source | IBM Plex Mono 400 | clinical notes and all identifiers: notes are fixed-width text with aligned fields, and offsets must not shift |

Scale (px / line height): 12/16 caption and table meta · 13/18 interface default · 14/20 body and
controls · 15/24 letter · 13/20 source · 18/24 page title · 22/28 case title. Weights: 400 body,
500 labels and table headers, 600 titles and the primary action. Uppercase is used only for the
12 px section labels, with 0.04em tracking. Numbers in tables use tabular figures.

## 4. Colour tokens
| Token | Value | Use |
|---|---|---|
| `--paper` | `#F6F4EF` | page background |
| `--surface` | `#FFFFFF` | documents, tables, bars |
| `--sunken` | `#EFECE5` | table header, inactive tab, code-like chips |
| `--ink` | `#1B1A17` | text |
| `--ink-2` | `#55514A` | secondary text |
| `--ink-3` | `#85807A` | meta, placeholders (never for essential text) |
| `--rule` | `#DDD8CE` | hairlines |
| `--rule-strong` | `#BDB6A8` | input borders, table header rule |
| `--accent` | `#0E5A5A` | primary button, links, selected citation |
| `--accent-weak` | `#E2EEEC` | selected row or citation background |
| `--mark` | `#FFE27A` | the highlighted quote (only) |
| `--mark-weak` | `#FBF3CF` | other cited passages in the same note |
| `--ok` / `--ok-weak` | `#2C6B3F` / `#E4F0E6` | MET, approved, verified |
| `--no` / `--no-weak` | `#9A2B1E` / `#F6E3DF` | NOT MET, denied, blocked, errors |
| `--wait` / `--wait-weak` | `#8A5A00` / `#F8ECD2` | insufficient evidence, needs info, pended |
| `--info` / `--info-weak` | `#3D5A80` / `#E3EAF3` | with payer, neutral notices |

All text pairs meet WCAG AA on their backgrounds. Status is never colour alone: there is always a word.

## 5. Space, size, layout
- Spacing steps: 4, 8, 12, 16, 24, 32, 48 (`--s-1` to `--s-7`). Nothing in between.
- Controls are 32 px high (28 px in table rows and the citation chips are 18 px).
- Top bar 48 px. Page gutter 24 px. Queue content max width 1280 px.
- **Review screen** fills the viewport: case header, then two panes side by side that scroll
  independently (letter 44%, source 56% by default, split by a draggable rule: drag it, arrow keys
  when focused, double-click or Enter to reset; 25-70%, kept in the browser), then a sticky
  decision bar.
  Inside the source pane a second, flat rule splits the document list from the note (Up / Down
  keys; the list takes 8-60% of the pane, 25% by default). Below
  1024 px the panes become two tabs; below 640 px the queue table becomes stacked rows.
- Radius `--r: 2px`. Border `1px solid var(--rule)`. Focus ring: 2 px `--accent` outline, 2 px offset,
  on every interactive element, never removed.

## 6. Components (in `components/`)
| Component | Rules |
|---|---|
| `Button` | `primary` (accent fill, one per view), `default` (white, strong rule), `quiet` (text only), `danger` (text in `--no`). 32 px, 500 weight, no icons. Disabled is 45% opacity and says why nearby. |
| `Status` | 8 px square of the status colour + the word. Used for case status, payer status, agent decision. Not a pill. |
| `Field` | label above (12 px, 500), input 32 px with `--rule-strong` border, error text below in `--no`. |
| `Tabs` | text tabs with a 2 px accent underline for the current one; counts in `--ink-3`. |
| `Notice` | a left 3 px rule in the status colour, weak tint behind, plain sentence. For blocked cases, errors and demo marking. Not dismissible unless it is a transient error. |
| `Citation` | the `[F#]` tag as an 18 px chip with the number, mono. States: default (sunken), viewed (rule outline, ink-3), selected (accent fill, white), broken (no-weak, strikes nothing, says why on focus). Tags are one fact per tag (`[F2][F3]`); a bracket that names a fact any other way (`[F2, F3]`) is not a chip: it is shown as typed in mono on `--no-weak` (`.cite-raw`) and the letter cannot be approved until it is rewritten. The rule lives in `lib/letter.ts` and is tested against `tests/fixtures/citation_tags.json`, the same cases as the API. |
| `CriteriaStrip` | gates and C1 to C10 as one row of equal cells, each a label and a one-word result with its colour square. The decided row is not bigger; the reason list sits underneath, collapsed by default. One row whatever the number of gates (`--cells`); gate keys are shown by their label (`G2_orderer` and `orderer` both read "Orderer", `lib/status.ts` `GATES`). |
| `SourcePane` | document list (date, title, author, cited count) then the note in mono with marks. A citation to structured chart data (a lab, a vital: no note behind it) opens a **structured record** block above the note: the rendered text in mono with the highlighter, the record id and element, and one plain sentence saying what was and was not checked. |
| `DecisionBar` | sticky bottom bar: left, what has been checked; right, the four actions. Choosing an action other than a plain approval opens the reason field in place. |

## 7. Screens
- **Top bar**: a 3 px accent rule along the top edge, the `PA` mark (the one solid accent block in the
  chrome), the product name and the plan line.
- **Queue summary**: above the tabs, one row of four counts over the open cases (not yet closed by
  the payer: the total, and the agent's three recommendations among them), so it counts down as
  cases are finished, each with a 3 px top rule in its status colour; 2 x 2
  below 640 px. Counts only: not a chart. The plan line in the top bar is hidden below 1024 px.
- **Verdict panel**: on the review screen the agent's recommendation sits on the weak tint of its
  status colour with a 3 px left rule, and the decision is 18 px.
- **Queue (`/`)**: a table, not cards. Tabs: To review, Waiting, With payer, Closed, All. Columns:
  case, service, member, ordered by, agent says, status, updated. The whole row is the link.
  Empty state names what would appear there. If the API is down, say so and how to start it.
- **Review (`/cases/[id]`)**: header (service, member, orderer, diagnosis, agent recommendation,
  criteria strip), letter pane, source pane, decision bar. After approval the bar becomes the
  submission state (send, payer status, poll). Reasoning and history open from two quiet buttons
  beside the case status and push the panes down (the panes keep at least 440 px: the review area
  scrolls, with the decision bar pinned, rather than squeezing them); they are closed by default so the panes keep
  their height. N and P step through the citations. A decision is sent with the packet revision
  on screen; if the agent delivered a newer packet meanwhile, nothing is recorded, the new letter
  replaces the old one, the checked count starts over and the decision bar says what happened.
  What the agent could not check (integrity warnings) is a `wait` notice in the header.
- **Checked at** 1440, 768 and 375 px wide. Below 1024 the criteria strip wraps to two rows, the
  decision bar stacks, and the keyboard hint is hidden; below 640 the case header stacks and the
  strip is four across.

## 8. Writing
Plain sentences, no exclamation marks, no "AI". Say "The agent recommends" and "Not a
determination". Buttons are verbs: Approve for submission, Return to agent, Request information,
Escalate to physician. Errors say what happened and what to do next.
