# Scoresheet Organizer

A web app that runs on your own computer and sorts scanned chess scoresheets. It takes the scanned PDFs of a
tournament, finds each sheet, groups the sheets into boards, adds the players' names from the pairings on chess-results.com, and exports
one named file per player and board.

(in chess tournament each player has to document their moves on a scoresheet issued by the organizers; arbiters have to then scan these sheets and upload them to this webapp, and export them as notarized PNGs so they can later be uploaded to each player's page on the tournament website)

## Screenshots

(!) The players' names and signatures are blurred in these pictures.

**Import:** the category and round are read from the file name and the sheet type is recognised automatically.

![Import screen](images/import.png)

**Review:** every page with its sheets. A sheet filled to the last row is marked "has continuation" and left for a check.

![Review screen](images/review.png)

**Board numbers:** only the board-number cell of each sheet, next to the board number the app expects.

![Board-number view](images/board-numbers.png)

**Full scan:** an right side up scan with the sheets the app found. The thumbnails on the left are already turned upright.

![Full scan of an upside-down page](images/full-scan.png)

**Match & export:** each player's file with its board number and the names from the pairings.

![Match and export screen](images/match.png)

## How it works

1. **Reading the PDFs.** PyMuPDF renders each page to an image at 150 DPI. The category and round (for example
   `O1700`, round 1) are read from the file name with regular expressions. Detection runs in a separate worker
   process, and its progress is sent to the browser with Server-Sent Events.
2. **Finding the printed grid.** OpenCV turns the page to grayscale and applies an adaptive Gaussian threshold to get
   the ink. Morphological opening with long horizontal and vertical line kernels (tried at a few small angles)
   keeps only the printed table lines and removes the handwriting.
3. **Finding each sheet.** `findContours` finds each connected line network and its convex hull is filled, so a table
   with a broken border still counts. `minAreaRect` gives a first four-corner box. The four borders are then fitted
   again with `HoughLinesP` and `fitLine`, and the corners are their intersections. The header check looks for the
   sheet type's number of evenly spaced move rows (found from a projection of the horizontal lines) and its column
   separators.
   - The Asian Youth form is found by its notched outline: `approxPolyDP` must give a 6- or 8-corner stepped rectangle.
   - The FIDE World Amateur form is also found by its three solid black column titles (Otsu threshold and morphology).
4. **Which way is up.** The sheet's logo is searched for with `matchTemplate` (normalized correlation) at several
   sizes in all four 90° turns. The RCF knight logo is matched on red and blue colour masks made in HSV. If the logo
   and the printed header disagree, the sheet is left for review instead of guessed.
5. **Straightening.** `getPerspectiveTransform` and `warpPerspective` turn every sheet into an upright 1000 x 1400
   image, so all positions on a sheet type are stored in one fixed frame.
6. **How full a sheet is.** The move table is warped into a regular grid, the printed lines are removed (line
   openings and `HoughLinesP`), and small specks are dropped with `connectedComponentsWithStats`. The ink left in each
   move row decides whether the row is filled. Blurry scans (low variance of the Laplacian) are flagged. The moves
   and names themselves are never read: there is no OCR.
7. **Automatic decisions.** Simple rules decide most pages, for example "one sheet is full and the other sheet on the
   same page ends earlier, so the shorter one continues the full one". Each decision has a confidence: how far each
   row's ink is from the threshold. Unsure pages go to the review.
8. **Grouping into boards.** A memoized search (dynamic programming) splits each PDF's sheets, in page order, into
   consecutive groups, one per board of the pairing list (at most 6 sheets per board). The sheets of one page stay
   together, and the marks made in the review (continuation, single sheet, board number) are fixed rules. Ties are
   kept so the review can show them.
9. **Board numbers and names.** The board numbers are counted through the pairing list from the first board of each
   PDF. The pairings come from chess-results.com: `requests` downloads the pages and BeautifulSoup reads the pairing
   tables. One pasted link is enough, because neighbouring tournament numbers are checked in parallel for the other
   categories of the same event. A CSV file also works offline.
10. **Export.** Each player's sheets of a board become one file, named
    `category_round_board_white_vs_black`: a multipage PDF made with PyMuPDF, or a PNG for a single sheet. Pillow
    encodes the images in grayscale or full colour.
11. **Sheet types.** A sheet type (`presets/`) is a JSON file plus a logo image, with every position stored as a
    fraction of the upright sheet. The "Add a new sheet type" wizard learns a new form from one scanned page: it finds
    the table and the board-number box by itself, and the user marks the logo and checks what was found. To find the
    box it reads every printed box above the moves on the sheets of the next pages and keeps the one whose numbers
    change from sheet to sheet and mostly go up (the round and the date stay the same). A second search reads every
    handwritten number above the moves, also outside any box, for forms where the number is just written at the top;
    when both point at the same box it is called sure, when they disagree "not sure". A place found only from written
    numbers is never called sure: on three ASCC 2026 PDFs (Russian federation form, phone photos) it did not find the
    board numbers, so there the area is drawn by hand and the board number is not read.
12. **Reading the board number.** A small convolutional network written in NumPy (`src/board_reader`, trained on
    MNIST and UCI pen digits) reads the handwritten number in each sheet's board cell. First the printed marks are
    removed: all board cells of one PDF are lined up with `matchTemplate` and what they share (the label, the box
    lines) is taken away. The reading never changes a board number; it is shown next to the expected board, and a sheet
    whose reading is unsure or differs goes to the review.

## Built with

| Part | Tools |
|---|---|
| Image processing | OpenCV, NumPy |
| PDF reading and writing | PyMuPDF, Pillow |
| Pairings | requests, BeautifulSoup |
| Backend | Python, FastAPI, Uvicorn |
| Interface | React, TypeScript, Vite |
| File picker | Windows' own file window (tkinter) |

## How to run (Windows)

Needs Python 3.12 or newer and Node.js. Double-click `run.bat`. The first start creates `.venv`, installs
`requirements.txt` and builds the interface, so it needs the internet and takes a few minutes. The app then opens at
`http://127.0.0.1:8000`.

By hand:

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
cd frontend; npm install; npm run build; cd ..
.venv\Scripts\python run.py
```

How to use the app: [docs/USER_GUIDE.md](docs/USER_GUIDE.md). Adding a sheet type:
[docs/ADDING_A_SHEET_TYPE.md](docs/ADDING_A_SHEET_TYPE.md). The decision rules: [docs/DECISION_AUDIT.md](docs/DECISION_AUDIT.md).

## Folders

| Folder | What is in it |
|---|---|
| `src/` | Backend: sheet detection, grouping, review, pairings and export. `src/web` is the FastAPI server. |
| `frontend/` | The interface (React and TypeScript). |
| `presets/` | The built-in sheet types. |
| `docs/` | User guide, adding a sheet type, and the decision rules. |
| `images/` | The screenshots above. |

## Limits

- Names come from the pairings. Notation and player names are never read; of the handwriting only the board number
  is read, and only to check the order.
- Whether a sheet is full is measured from the ink in each move row, not from the chess moves. Borderline sheets are left for you.
- New sheet types must be rectangular, table-anchored forms with equal-length move columns.
- A board area wider than 500 or higher than 120 px (a number written anywhere at the top instead of in a box) is
  not read. On the AACC 2026 form (phone photos) the wizard did not find the move table by itself; its corners must be
  placed by hand.
- One sheet type per detection run.
- Undo history lasts for the open review (up to 20 steps).
