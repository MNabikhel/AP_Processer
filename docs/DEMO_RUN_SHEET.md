# Demo run sheet: five minutes

One path on made-up invoices: add, read, check, correct, approve, export to Excel, then the time it took. Once set up
it runs on this computer alone: no internet, no LM Studio, no sign-in, nothing to type before you start.

## Before (once, then a minute on the day)

1. Close any AP Coder window. Double-click **`scripts\demo.bat`** (Mac or Linux: `scripts/demo.command`). The first
   start on a computer needs the internet and takes a few minutes to set up. If its window mentions LM Studio, ignore it: the demo asks no model.
2. The browser opens on **Add invoices**. Give the demo once yourself, then press **Start the demo again** (at the foot
   of the menu): it is back at its beginning in seconds.
3. On the day: plugged in, notifications off, **Start the demo again** once more, so the invoices carry this week's dates.

## The demo

| | Click | Say |
|---|---|---|
| 1 | **Add the sample invoices** | "Eight PDF invoices from made-up suppliers, from Vancouver to Halifax. It is reading them now, on this laptop." |
| 2 | **Go to the review queue** | "Six are ready. Two need a person, and it says why: a line with no account." |
| 3 | Open **Pacific Office Supply**, PO-77120: its lines are on the screen, the tax check just below | "The invoice on the left, what was read on the right. Every tax is worked out again: *All adds up*. Toner and paper have an account, from how this supplier's past invoices were coded. The monitor is new, so it asks instead of guessing." |
| 4 | Click **Line 2: no GL account yet**, type **6010**, press Enter, then **Approve & teach** | "I pick the account. My approval teaches it." (The next invoice in line opens by itself: leave it.) |
| 5 | **Queue** (top left) → **Add invoices** → **Add its next invoice** → **Go to the review queue** → open **PO-77311** (the last row) | "The same supplier's next invoice. The monitor already has 6010, learned a minute ago." Then **Approve & teach**. |
| 6 | **Exports** → **Export 2 invoices** → open the file | "Approved invoices, their accounts and a summary, in Excel. Nothing is exported without a person's approval." |
| 7 | Back in the browser: **See the time saved** | "The time with AP Coder was measured just now: the reading, and each invoice on the screen. The time by hand is an estimate, from low to high; nobody was timed. The low end is typing alone, at published speeds; every assumption is below, and you can change it." |

**If asked what is real:** the reading, the checks and the learning are the app's own, done live. The companies, the
amounts and the 33 lines of past coding it starts from are made up, and the dates are moved to this week. The PDFs
are clean ones, and you know them: the time measured is a demonstration, not a forecast. A poor scan takes longer and
needs more checking.

## If someone says "try this one"

**Add invoices** → **Choose files**: a PDF, a scan, a phone photo or a saved email. A Word file: save it as a PDF first.

- **The wait:** a PDF made by a computer takes a second or two; a scan or a photo often 10 to 30 seconds a page, and the
  page says so. **Start the demo again** can be pressed once it is read.
- **It will need a person:** the supplier is new, so there is no past coding to suggest accounts from, and approving takes
  **Approve anyway** with a reason. That is the control working, not a fault.
- **A statement, a quote, a locked or damaged file, the same invoice twice:** the page says so.
- **Their file stays on this computer**, in `APCoder-demo` and its backups, even after **Start the demo again**. If it is a
  real invoice, close AP Coder and delete the `APCoder-demo` folder after the meeting.

## If something fails

- **Anything looks wrong:** **Start the demo again** and go on from step 1.
- **An invoice's lines are off the screen:** the menu was unfolded there once. Fold it with the button at its top.
- **The page doesn't open:** go to http://127.0.0.1:8501. Still nothing: close the black window, double-click `demo.bat` again.
- **It opens with other invoices, or a longer menu:** an earlier demo's folder. Close the window, delete `APCoder-demo` in your
  user folder, and start it again.

Your own AP Coder and its data are never touched: the demo keeps to its `APCoder-demo` folder.
