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
- Copy printed coordinates exactly as printed, and leave the numeric map position (`lat`/`lon`) and the catalogue id empty; they are filled by later steps. Record a catalogue URL only if the report prints one.
- Keep a notes file listing the pages read and every field where two codings were considered and which was chosen (handles and page numbers only).

No extraction prompt existed when the drafts were made, and no drafting agent saw one.

## Checks run on the drafts

- All 60 forms load through `ExcavationRecord`.
- Every quote is a substring of its cited page after collapsing whitespace: 659 of 659 in draft A, 616 of 616 in draft B.
- The agents reported 168 fields (draft A) and 131 fields (draft B) as a choice between two codings. These are the agents' own totals; the notes files use different formats per batch and were not recounted.

## Independence: what went wrong and what was checked

The instructions kept each draft's output directory separate, but did not assign a working folder. For every one of the five batches, the draft A agent and the draft B agent chose the same scratch folder name ("b" plus the batch number) for their page-text dumps and their build scripts. In batches 1 and 2 the two agents worked in that folder at the same time; in batches 3 to 5 the draft A agent came after the draft B agent had finished. The later writer overwrote the earlier build script, so draft B's helper scripts for batches 2 to 5 no longer exist and those builds cannot be re-run. The forms themselves were already written and are unaffected.

A build script contains the coded values, so a shared folder is a real path for one draft to leak into the other. What was checked:

- The recorded tool calls of all ten agents were scanned for reads of the other draft's output directory, of the form-freeze forms, and of any script or JSON file in the shared folders. None was found: the only files read there were page-text dumps, and the only operations on build scripts were writes and in-place edits by the agent that then ran them. This scan is pattern-based and could miss a read phrased in a way it does not recognise.
- No pair of forms for the same report has the same summary text (0 of 30).
- Between 11% and 40% of the distinct quotes in a batch are identical in both drafts. The two batches where the drafts agree most on list items (2 and 5, 91% and 93%) do not stand out on shared quotes (40% and 11%), which is what copying would produce.

Conclusion: no sign that either draft used the other, but the separation was weaker than intended. The next drafting run assigns each agent its own working folder.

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

List items are compared on the keys `docs/record-form.md` defines for matching: the technique, the period, structure type with period, find category with period. The percentage is the items found in both drafts divided by the items found in either. Structures and finds are where the drafts differ most, and where the human check will spend most of its time. Agreement is not accuracy: two drafts can share an error, which is what the full check of 10 reports measures.

## Known limits

- One operator session dispatched both drafts, and both models come from the same family, so shared blind spots are likely.
- The repository's municipality was wrong for one report (both drafts coded the municipality the text states).
- No catalogue item and no map position were proposed at drafting time, although the design had the drafting agents propose both. The catalogue item waits for the catalogue client; the map position is proposed in the checking step from the printed coordinates or address the drafts did record.
- Some of draft B's notes files name sites, against the instruction. They are git-ignored and must be cleaned before anything from them is published.
- The checkout was on a branch that differed from `main` only in a plan document and a test while the first batches ran; the form and its rules were identical.
- Nothing here has been checked by a person yet.
