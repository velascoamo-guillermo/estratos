# How the two answer-key drafts were made

Date: 2026-12-13. This file records the procedure so the answer key can be audited. The drafts themselves are not in the repository: they contain quotes from the reports, which the reports' licence (CC BY-NC-ND 4.0) does not let us republish. They live in the git-ignored `data/key-drafts/a/` and `data/key-drafts/b/`.

## What was drafted

The 30 reports in `eval/key/split.json` (10 development, 20 held-out). For each report, each draft is one filled record form (`src/estratos/record.py`, rules in `docs/record-form.md`), with a page number and a supporting quote on every extracted field.

## Who drafted

| Draft | Model | Agents |
|---|---|---|
| A | Claude Fable 5.2 | 5 agents, 6 reports each |
| B | Claude Opus 5.5 | 5 agents, 6 reports each |

The same five batches of six reports were used for both drafts. Each agent started with no context beyond its instructions.

## Instructions given to every agent

- Read the form's code and `docs/record-form.md` first; the coding rules are binding.
- Read only the assigned reports, every page in order, from the local page-text database (read-only).
- Write one form per report to the draft's own directory; never open the other draft's directory or the form-freeze forms.
- Every extracted field carries its page and a quote copied verbatim from that page.
- Do not infer beyond the coding rules; leave optional fields empty or use the list's escape value when the report does not state something.
- Leave coordinates as numbers (`lat`/`lon`) and the catalogue id empty; they are filled by later steps. Record a catalogue URL only if the report prints one.
- Keep a notes file listing every field where two codings were considered and which was chosen (handles and page numbers only).

No extraction prompt existed when the drafts were made, and no drafting agent saw one.

## Checks run on the drafts

- All 60 forms load through `ExcavationRecord`.
- Every quote is a substring of its cited page after collapsing whitespace: 659 of 659 in draft A, 616 of 616 in draft B.
- Independence: three pairs of agents happened to use the same scratch folder name for their working files. The tool calls of the later agent in each pair were inspected; none read the other draft's forms, notes or build script.
- The agents flagged 168 fields (draft A) and 131 fields (draft B) as a choice between two codings.

## Agreement between the drafts (before any human check)

| Field | Agreement |
|---|---|
| Modality | 30 of 30 records |
| Fieldwork years | 30 of 30 |
| Municipality | 29 of 30 |
| Location precision | 29 of 30 |
| Outcome | 28 of 30 |
| Techniques | 42 items in both, 1 in one draft only (98%) |
| Periods | 96 in both, 7 in one draft only (93%) |
| Structures (type and period) | 122 in both, 35 in one draft only (78%) |
| Finds (category and period) | 96 in both, 21 in one draft only (82%) |

List items are compared on the same keys the scoring uses. Structures and finds are where the drafts differ most, and where the human check will spend most of its time. Agreement is not accuracy: two drafts can share an error, which is what the full check of 10 reports measures.

## Known limits

- One operator session dispatched both drafts, and both models come from the same family, so shared blind spots are likely.
- The repository's municipality was wrong for one report (both drafts coded the municipality the text states).
- No catalogue item was proposed at drafting time; that happens in the checking step once the catalogue client exists.
- Nothing here has been checked by a person yet.
