# Evaluation

**Rule: the held-out handles in `eval/key/split.json` must never be read by any agent or
person building or tuning extraction. Only the scoring step reads them.**

Development work (prompt design, form changes, debugging) uses the `dev` list only.

- `eval/key/split.json` — the answer-key split: seed, date, province, `dev` and `heldout` handles. Handles only.
- `eval/key/form-freeze-handles.txt` — the ten reports that shaped the record form; excluded from the key.
- Regenerate with `estratos key-split --province Córdoba` (refuses to overwrite without `--force`; the split is chosen once).
