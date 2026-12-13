# Estratos: a structured, cited record of Andalusian excavations (Córdoba first)

Date: 2026-12-13. Status: awaiting Guille's approval. "Estratos" is a working name.

Items marked **(call)** were decided by Claude. Guille reviewed the calls from the design review on 2026-12-13 and accepted them; the rest of the calls are for him to check while reading. Everything unmarked he decided in conversation.

## Intent and why

The Junta de Andalucía publishes thirty years of excavation reports (Anuario Arqueológico de Andalucía, AAA) as one PDF per report in its Tabula repository. Answering "what has been excavated near here, and what was found?" means reading PDFs one by one. Estratos reads the reports and publishes a structured, searchable, mapped record in which every fact links to the page it came from.

Why this project:

1. It takes on a common, hard engineering problem end to end: turning thousands of messy documents into trustworthy structured data. It must show Python, Claude doing real work at scale, accuracy measured against real answers, cost numbers, and an MCP server.
2. The test for the project is that the problem is unsolved and valuable to someone. Research on 2026-12-13 found no structured dataset derived from the AAA and no AI extraction project on it; international work is early-stage research.
3. Personal tie: Guille's Baena tribute project is built on Torreparedones, which is in this corpus.

## Facts established (verified 2026-12-13)

- Tabula exposes OAI-PMH at `https://www.juntadeandalucia.es/cultura/tabula/oai/request`. The AAA set is `com_20.500.11947_102`, with 13,907 records.
- Each record has Dublin Core metadata: title, authors, a short summary, year of the campaign, publication year, an `AAA_<year>_<n>` identifier, a handle URL, and `dc:coverage`, which holds a place name and the campaign year.
- The `xoai` metadata format separates province (`dc.coverage.spatial`), municipality (`dc.coverage`) and campaign year (`dc.coverage.temporal`), and lists each PDF's URL, size and MD5. Province is therefore a metadata filter. AAA collections are organised by year; the province-named sets belong to other collections (municipal archaeological maps).
- A first count through the flattened `oai_dc` format found 1,002 records whose first place value is "Córdoba". Whether that is the province or the city is unconfirmed; the harvest in plan 1 gives the real province count.
- Córdoba-city records by campaign year: about 10 a year until 2003, then 84 (2004), 60, 83, 56, 50, tapering to 20–50 a year through 2023. Most of the corpus is therefore modern, text-based PDF.
- PDFs are served at `…/tabula/bitstream/<handle>/1/<file>.pdf`. A sampled 1998 PDF yields clean text with `pdftotext`. 1980s volumes show OCR errors.
- Licence: 13,881 of 13,907 records are CC BY-NC-ND 4.0.
- The official heritage catalogue (IAPH, Guía Digital del Patrimonio Cultural de Andalucía, over 100,000 items) offers an API that requires a free account, and per-item JSON-LD. Not all items are georeferenced. The API has not been tested.

## Goals

- G1. Every AAA report for Córdoba province is harvested, and its extracted record is published.
- G2. Each extracted fact carries the page number it came from and a link to the report's handle URL.
- G3. Published accuracy: per-field precision and recall on a checked answer key, the share of citations that really support their fact, and cost per report.
- G4. A public website: a map and search over the excavations.
- G5. An MCP server over the same data, so Claude can answer research questions with citations.
- G6. A written comparison of a plain pipeline against an agent for location and catalogue matching, with numbers. The agent version is built regardless of how the pipeline scores, so this comparison always exists. **(call, accepted)**

## Non-goals

- Other provinces in the first version. The design must make them a re-run, not a rewrite.
- The other Tabula collections (scientific reports, municipal archaeological maps).
- A chat interface on the website. The MCP server is the conversational surface.
- Any commercial use.
- Contacting institutions before a demo exists. After the demo, Guille shows it to one archaeologist or the Tabula team and records the feedback.

## Anti-goals (these make it a failure even if it works)

- A fact shown without a source page.
- Republishing report text or PDFs. The licence forbids derivatives.
- An accuracy number that was not measured on reports held out from development, or a number the model produced about itself.
- A wrong location shown with false confidence. Location carries an explicit precision level.

## Constraints

- **Who builds:** agents write all the code. Guille is the architect: he decides, reviews and checks, and does not write code himself.
- **Time:** no deadline. Guille's own time is the scarce resource, so the design keeps his hands-on work small (about 3 hours on the answer key, plus reviews).
- **Cut order if scope must shrink (call, accepted):** the English version of the site goes first, then coverage shrinks from the province to Córdoba city. The measurements and the MCP server are never cut.
- Python. **(call)** `uv` for packaging, strict typing with `pyright`, `pytest`, TDD.
- Claude via the Anthropic API. Model choice, batch processing and caching details must be checked against current API documentation at planning time, not recalled from memory.
- **Spend:** a 20-report pilot measures cost per report before any full run. Guille sets a spend cap for the full Córdoba run after seeing the pilot number.
- **Polite harvesting (call):** metadata over OAI-PMH; PDFs from the repository's own bitstream URLs, discovered through an OAI metadata format that lists files or, failing that, the handle page. Rate-limited, with a generic client name. PDFs are cached locally and never committed or published.
- Human remains appear in reports; record them as finds, without images.

## Licence line (call, accepted)

- Published: extracted field values (facts), page numbers, handle links, and a short summary the model writes from the extracted fields.
- Never published, in the repo, the site, the dataset or MCP responses: report text, supporting quotes, PDFs, page images, or Tabula's own `dc:description` summaries (link to them instead).
- The answer key holds field values only, so it can be public. Test fixtures built from real report pages stay local and git-ignored; committed fixtures are synthetic.

## Approaches considered

1. **Straight pipeline.** One Claude call per report fills a fixed form with page numbers. Cheap, fast, easy to measure. Weak on pinning locations and matching sites to the official catalogue.
2. **Agent per report.** An agent with tools (catalogue lookup, geocoding, page re-read) plus a second agent that checks each fact. More accurate on the hard fields, several times the cost, harder to debug.
3. **Pipeline first, agents where the numbers say so.** Build 1, measure it, then add agents for the steps that score badly, expected to be location, catalogue matching and fact checking.

**Guille picked 3.** It ships early and produces G6, the measured comparison.

## Design

### Stages

Each stage reads the previous stage's stored output and can be re-run alone. **(call)**

1. **Harvest.** Pull AAA records, keep those in Córdoba province, download PDFs to a local cache. The first task is to work out how province membership is expressed (sets versus a municipality list) and count the province properly.
2. **Text.** Extract text per page, keeping page numbers. Flag reports whose text quality is poor (old scans) so they are handled or excluded explicitly; the count of excluded reports is published.
3. **Extract.** One Claude call per report returns the record below as structured output. Every field carries a page number and a short supporting quote, kept private and used only for checking.
4. **Check citations.** A separate pass confirms that the quote appears on the cited page and supports the field. Fields that fail are removed from the published record, not shown as "unverified". **(call, accepted)**
5. **Locate and link.** Resolve the location and match the site to an IAPH catalogue item. Built twice: as rules plus one model call, and as an agent with tools (catalogue search, geocoder, page re-read). Both are scored; the better one, weighed against its cost, feeds the published data.
6. **Publish.** Build the dataset file, the website and the MCP server from the checked records.

### The record

One record per excavation (intervention). A report normally yields one. A survey report covering many sites yields one record that lists the site names and is located at municipality level. Grouping several reports of the same site into one site page is done through the shared catalogue link, and only where that link exists. **(call, accepted)**

Fields **(call, to be refined against 10 real reports before the form is frozen)**:

- Identity: AAA identifier, handle URL, title, authors, campaign year, publication year (from metadata, not extracted).
- Site name or names; municipality; address or plot when urban.
- Techniques (a list: excavation, survey, monitoring, building analysis, other) and modality (preventive, urgent, systematic, other) are separate fields, with the stated cause. Outcome (positive, negative, mixed, not stated) is the report's own verdict on whether remains were documented; `mixed` only when the report itself gives both results for different zones. Techniques are cited one by one. (revised 2026-12-13 after the form freeze)
- Periods present, from a fixed list (Prehistoric, Protohistoric/Iberian, Roman, Late Antique, Islamic, Medieval Christian, Modern, Contemporary), each with any dates the report gives and whether the period is evidenced by occupation or by finds only. (revised 2026-12-13 after the form freeze)
- Fieldwork years: the years the report prints for the fieldwork, cited; they can differ from the repository's campaign year. (revised 2026-12-13 after the form freeze)
- Structures found (type, period, short description).
- Finds, by category (ceramics, coins, inscriptions, human remains, and so on) with period.
- Location: coordinates when the report prints them; otherwise geocoded from the address; otherwise the municipality centre. A precision level says which.
- Catalogue link: the matching IAPH item, or none.
- A two-sentence neutral summary written from the extracted fields.

Language **(call, accepted)**: free-text values stay in Spanish, the source language. Fixed lists (periods, intervention types, find categories) have Spanish and English labels. Nothing is translated at extraction time.

### Measuring accuracy

**The answer key.** 30 Córdoba reports, stratified by decade and by urban versus rural **(call)**: 10 for development, 20 held out. Only the held-out 20 produce published numbers, and they are kept away from the agents that build and tune the pipeline.

How the key is made (Guille's decision: agents draft, he checks):

1. Two separate agents each fill in the full form for all 30 reports, without seeing each other's work or the pipeline's prompts. **(call)** They should differ in model or instructions so that their mistakes are less likely to coincide.
2. Guille resolves every field where the two disagree.
3. Guille checks 10 randomly chosen reports in full, to catch mistakes both agents share. If that check finds shared errors in more than a small share of fields **(call: 5%)**, the key is not trusted and he checks the remaining reports for the affected fields.
4. For location, the key holds a map pin; for the catalogue link, the IAPH item. Both are drafted by the agents and confirmed by Guille in the checking tool, which therefore needs a map and a catalogue lookup. The IAPH account is needed at this point, not at stage 5.

About 3 hours of Guille's time. The method and its weakness (errors shared by both drafting agents) are stated wherever the numbers are published.

**Citation support.** Guille judges a random sample of about 100 published facts from the held-out reports: does the cited page support the fact? The model's own check (stage 4) is never the source of this number. **(call, accepted)**

**Scoring rules (call).**
- Single-value fields: exact match after normalisation.
- List fields (periods, structures, finds): an item matches when its type or category and its period match; descriptions are not scored. Precision and recall are computed over items.
- Location: distance in metres between the pin and the result, reported with the precision level.
- Catalogue link: correct, wrong, or wrongly none.
- Free checks on every report: extracted municipality and year against Tabula metadata.
- Numbers are published both before and after the citation check.
- Cost and time per report, per stage.

Models are compared on the development 10, smallest capable model first. The comparison table is a deliverable.

### What gets published

- **Dataset.** **(call)** One SQLite file with full-text search, plus CSV/Parquet exports.
- **Website.** **(call)** A static site (no server to run): a map, filters by period, intervention type and year, text search, and a page per excavation listing each fact with its source page and handle link. Spanish first, English if scope allows. Accuracy numbers and method are on the site.
- **MCP server.** **(call)** Python, read-only, runnable locally with `uvx`. Tools along the lines of: search excavations, get one excavation with citations, find excavations near a point. Remote hosting is left for later.
- **Repository.** **(call)** Public on GitHub under Guille's account, English README written like a client engagement report: problem, method, numbers, failures, cost. Creating the public repo needs Guille's go-ahead when the time comes.

### Order of work **(call)**

1. Harvest and count the province; freeze the record form against 10 reports.
2. Checking tool; two-agent draft of the answer key; Guille's checks.
3. Straight pipeline end to end on the development 10; first numbers; cost pilot on 20 reports.
4. Citation check; location and linking, both versions; scores for each.
5. Full Córdoba run within the agreed spend cap; held-out numbers; Guille's citation sample.
6. Website, MCP server, README with the pipeline-versus-agent comparison.
7. Show it to one archaeologist or the Tabula team; record the feedback.

## Left to the builder

- Library choices for PDF text, geocoding, the map and the static site.
- The exact structured-output schema and prompt wording.
- Storage between stages.
- How the MCP tools are named and shaped.
- Test strategy per stage, following TDD.

## Open items for Guille

- Set the spend cap after the cost pilot.
- Create a free account on the Andalusian open-data platform for the IAPH API before the answer key is drafted.
- Confirm or replace the name "Estratos".
