# Decision audit (Stage 1 draft)

Status key: TESTED = covered by `tests/test_decision_rules.py`; TODO = to examine in Stage 3.

| # | Rule (src/fullness.py) | Verdict | Evidence / change planned |
|---|---|---|---|
| 1 | Full = every row 1-60 filled | KEEP, add confidence | TESTED: a gap at row 37 is not full. Hard-coded 60 -> `total_moves` from preset (Stage 2). |
| 2 | Full + shorter partner on same page => continuation | KEEP | TESTED. Both-full is correctly left undecided. TODO: report "continuation missing" if next page absent. |
| 3 | Equal last move below 60 settles markings | KEEP, one exception | Logic confirmed by the user: equal and not full means no forward continuation. DONE: pairs ending at move 5 or fewer (`NEARLY_EMPTY_MAX_MOVE`) are no longer settled silently; they get the nearly-empty confirmation. Grid-quality failures were already excluded by the status/low_quality checks. |
| 4 | A non-full two-sheet page right after another non-full page stands alone | KEEP as firm rule, loosened | Logic confirmed: previous page has nothing to continue from, this page has nothing to continue onto. DONE: next page no longer required. Confirmed board numbers already override it: `rcf_group_model.py` ignores `standalone_board` on a sheet with a confirmed pin, covered by `test_manual_numbering_overrides_automatic_standalone_page_hint` (B09 R1 case). Stage 3 added confidence gating. |
| 5 | Grouping solver (board_groups.py) | TODO | Needs 300-board timing + guard; LIMIT=6 becomes config. |
| 6 | Tie-break between valid groupings | TODO | Surface "N equally valid groupings" in UI. |
| 7 | Board number vs pairing range/direction | TODO | |
| 8 | Lone short sheet is not Single | VERIFIED | `segment_pdf` already gives a one-sheet group with no evidence a high cost and the issue 'possible missing player sheet'; only an explicit Single mark makes a one-sheet board. |
| 9 | Orientation ambiguity | TODO | Require score margin, else 4-way review. |
| 10 | Cache invalidation by input hash | TODO | |

## Baseline (Stage 1)
- 184 existing tests pass (Python 3.14, PySide6 6.12 since 6.8.3 has no 3.14 wheel).
- Fullness measurement is slow: ~270 ms (full sheet) to ~480 ms (30-move sheet) per sheet on synthetic input. This is the first speed target for Stage 2/4.

## Stage 3 findings
- Automatic decisions (`paired_page_move_gap`, `equal_page_moves`, `three_nonfull_pages`) now store `automatic_rule`, `automatic_confidence` and `automatic_reasons` on the sheet. Confidence = how far the closest row's ink density is from the filled/empty threshold (`src/auto_decisions.py`).
- A rule is not applied when its confidence is below `AUTO_MIN_CONFIDENCE` (0.25); that sheet stays in review. Explicit user edits clear the stored decision.
- FINDING: rule 3 (equal last move) rarely changes anything on the normal path. A sheet counts as full only when all 60 rows are filled, so a sheet ending below 60 is already auto-reviewed as "not full". The rule only matters for sheets that are not otherwise auto-reviewed (for example low-quality ones). Kept, but do not expect it to cut reviews.
- Not done in Stage 3: tie reporting in the UI, board-number range check against the pairing list (the pairing check exists in `desktop_review.py`, unverified for every path), bulk "accept above X%" and grid number entry (these are UI work, planned with the web frontend).
- `scripts/review_stats.py <run folder>` prints unreviewed sheets and prompts per 100 sheets plus the automatic-decision split. No real run is in the repo, so no before/after numbers yet.

## Board numbers read from the board cell (2026-12-22)

- Rule: the board reader (`src/board_reader`, `src/board_readings.py`) never sets or changes a board number. Its
  reading is compared with the board the app expects (`board_guess.board_overview`). `agrees` (sure, same number)
  needs nothing; `differs` (sure, another number), `unsure` (below `SURE` = 0.8) and `unread` (no number found)
  make the sheet count as needing the person until the board is confirmed. Without pairings the reading is shown only.
- Covered by `tests/test_board_reader.py`, `tests/test_board_readings.py`, the boards check in `tests/test_web_ops.py`
  and `frontend/src/api.test.ts`.
- `SURE` was chosen on build cells (WACC O2000 and W2000, AACC crops): at 0.8 the most sheets skip the review while
  readings that agree with a board one or two off stayed at 1 of 575. Held-out result: see the README.

## The board-number box found by the sheet-type wizard (2026-12-22)

- Rule: the wizard proposes a box; the person always sees it and can draw another. `src/board_reader/find_cell.py`
  scores every closed printed box above the first move row by its readings on 6 to 24 sheets: share of sheets with a
  sure number from 1 to 999, times the mean of "steps of 0 to 3 from one sheet to the next" and "1 - share of the most
  common number". A number on more than 60% of the sheets scores 0 (round, result). Sure = best score at least 0.25
  and at least 1.5 times the second.
- Chosen on WACC O2000 R3 and W2000 R2/R3 only. Held-out result (7 other WACC PDFs): see the README.
- Known weak point, not yet fixed: it needs the PDF to be roughly in board order; scans in random order lose the
  "steps" half of the score. In O1700 R3 the box found reached over two cells (y 231 to 329); why the line between them was not seen is not checked.
- Covered by `tests/test_find_cell.py` and the wizard-message tests in `frontend/src/api.test.ts`. Tried once in the app
  on WACC W2300 R2: table and board box found by themselves, the test step showed the board number in the box.

## Board numbers written outside a box (2026-12-22)

- `src/board_reader/find_spot.py`: on each sheet the handwritten words above the first move row (taller than 18 px,
  at least 60 ink pixels, the 4 with the most ink) are read; sure numbers 1 to 999 are kept. A 300 x 120 px window
  slides over the header; in each, one number per sheet is chosen so that the numbers form the longest run that stays
  the same (at most 2 sheets apart) or moves 1 to 3 per sheet, all up or all down, at about the same height. The run
  is scored with `find_cell.score`, which now also accepts numbers going down (scans in reverse board order).
- `wizard.combine_board_finds`: both finders on the same place = sure; a sure written place elsewhere makes a sure
  box "not sure"; a place found only from writing is never sure.
- Chosen on WACC O2000 R3, W2000 R2/R3 and ASCC R3 G7 (the ASCC board numbers of R1 G17 were seen while writing
  the held-out answers down, before the "going down" change: that PDF is not fully held out).
- Held-out once (`board-reader-work/finder2/heldout2.py`, outside the repo): see the README table. On ASCC the
  chosen windows read 9 again and again in G17 (where 91 is written), 1 and 3 in B15, mostly 10 in B7; which writing
  they held there was not checked, and why it fails on these photos is not proven. Decision: a written-only place is never sure, and board areas wider than 500 or higher than
  120 px are not read at all (`board_readings.BIG_AREA`, `READER_VERSION` 2 so old readings are made again).
- The AACC 2026 form: `wizard.find_table_quads` returned the whole photo, so the grid was not found; not looked into.
