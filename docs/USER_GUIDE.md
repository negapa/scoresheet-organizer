# User guide

## How to use it

1. **PDFs.** Press *Choose PDF files…* or *Choose a folder…*: Windows' own file window opens, on any drive. A folder adds
   every PDF inside it, subfolders included; you can add more than once. (Typing or pasting paths also works.) The app reads the category and round from the file names and works out
   the sheet type by itself; it only asks when it is unsure. Paste **one chess-results link** from the tournament and
   the app finds the link of every category. Press *Find the sheets*. Earlier sessions are listed under *Recent sessions*:
   *Resume review* continues it, and *Files & settings* shows the session's PDFs and lets you set the board each PDF
   starts at without opening the review.
2. **Review.** The left list shows every page and which ones need you; *Next to review* jumps to the next. For each
   sheet mark *Has continuation* (the game goes on another sheet), *Single* (this one sheet is the whole board) or
   *Looks correct*, and enter the printed board number when asked. Most pages need nothing. The *Page tools* menu adds a
   missed sheet, fixes a sheet's edges, inserts an empty page for a missing one, moves or removes a page. Everything can be undone.
3. **Match & export.** Confirm the first board of each PDF, download the pairings (or load a CSV), check the names, and
   export. Changing one board number renumbers the sheets after it automatically. Boards that are not ready are skipped
   and listed in the export report, and the boards that exist are still exported. Under *Choose the files* tick the
   files you want; only ticked files are written.

| Shortcut | Action |
|---|---|
| Alt+C / Alt+S | Has continuation / Single |
| Ctrl+Enter | Looks correct |
| Alt+B | Edit the board number |
| Alt+N | Next page that needs you |
| Alt+↑ / Alt+↓ | Previous / next page |
| Alt+Shift+↑ / ↓ | Move the page earlier / later |
| Alt+A / Alt+I | Add a missed sheet / insert an empty page |
| Alt+F | Fit the sheet |
| Ctrl+Z / Ctrl+Y | Undo / redo |

## A different scoresheet

Every tournament can print its own sheet. Open **Sheet types → Add a new sheet type** and show the app one scanned page
(the table, which way is up, where the board number is). See [ADDING_A_SHEET_TYPE.md](ADDING_A_SHEET_TYPE.md).

## Where things are

| What | Where |
|---|---|
| Detection runs | The folder you chose under "Where to save working files" (suggested: `output_dir` in `settings.json`) |
| Exported files | The folder you chose on the last screen, in `category / round` folders |
| Your sheet types | `presets` inside `data_dir` |
| Problems log | `server.log` inside `data_dir` |

`data_dir` and `output_dir` come from `settings.json` next to `run.py` (copy `settings.example.json`). Without it the
app uses `%USERPROFILE%\.scoresheet-organizer`. Use forward slashes in the paths, e.g. `D:/ScoresheetOrganizer/data`.

## If something goes wrong

Every error shows a sentence saying what failed. If it says *Something went wrong inside the app*, the details are in
`server.log` (the message names the error number). Common causes: a PDF that is locked or damaged, a folder the app
cannot write to, or no internet when downloading pairings (CSV pairings work offline).

## Saving disk space on C:

Put the working files and exports on another drive with `settings.json`. The Python environment can live there too:
create it with `python -m venv D:\ScoresheetOrganizer\venv`, install `requirements.txt` into it, then link it with
`mklink /J .venv D:\ScoresheetOrganizer\venv` (the same trick works for `frontend\node_modules`).
