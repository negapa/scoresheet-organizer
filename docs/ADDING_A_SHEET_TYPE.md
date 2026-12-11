# Adding a new scoresheet type

Every tournament can print a different scoresheet. The app learns a sheet from one scanned page,
no code changes needed. What it learns is stored as a **sheet preset** (a small folder with
`preset.json` and the logo image).

## In the app

1. Open **Sheet types → Add a new sheet type**.
2. **Sample page:** give a PDF and a page number with a clear sheet on it, then turn the page until the header is at the top.
3. **The move table:** click *Find it automatically* (or click the table's four corners). The app guesses the
   number of rows, columns of moves and header lines. The red and green lines drawn on the sheet must sit on the
   printed lines; fix a number if they do not.
4. **Which way is up:** tick the box and draw a rectangle around a printed mark that is identical on every sheet
   (logo, form title). The app shows how strongly it recognises the mark upright versus turned. No logo? untick the
   box and the header line pattern is used.
5. **Board number:** say whether it is above the table or inside a table cell and draw a box around it.
6. **Test and save:** run the test on other pages of the same PDF. Every sheet must be found upright; the board
   number picture and the move count must look right. Then name it and save.

From then on, adding PDFs of this type is recognised automatically. If the app is unsure it shows
"not sure — please check this" and lets you pick; if nothing fits it offers *Add a new sheet type*.

## Moving presets between computers

**Sheet types** lists each preset with *Export* (a `.sspreset` file) and *Import from a file*. Deleting moves a
preset to a `trash` folder; built-in types cannot be deleted. Editing keeps the old revision number history:
each detection run remembers the preset id it used.

## What a preset describes

| Field | Meaning |
|---|---|
| `grid` | Columns of moves and rows per column. Total moves = columns × rows. |
| `orientation` | How "up" is found: a printed template (with where to look for it) or the header pattern. |
| `board_number` | A box above the table (sheet coordinates) or inside it (table coordinates). |
| `engine_params` | Header position, accepted table shape, paper edges relative to the table. |

## Known limits

- Presets describe rectangular, table-anchored sheets (like the RCF form). Notched forms such as Asian Youth stay
  built in; new notched designs are not supported by the wizard.
- Each move column must have the same number of rows (10 to 60), and the table shows 3 printed columns per move column.
- One sheet type per detection run.
- A box drawn on the sample is only as good as that sample; always run the test step on several pages.
