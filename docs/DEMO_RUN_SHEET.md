# Demo run sheet: five minutes

One path on made-up invoices: add, read, check, correct, approve, export to Excel, then the time it took. Once set up
it runs on this computer alone: no internet, no LM Studio, no sign-in, nothing to type before you start.

## Before (once, then a minute on the day)

1. Unzip AP Coder (right-click the ZIP, **Extract All**) into a short folder outside OneDrive, such as `C:\APCoder`. Close
   any AP Coder window, then double-click **`scripts\demo.bat`** (Mac or Linux: `scripts/demo.command`). The first start
   needs the internet and usually takes 2 to 10 minutes: leave its window open.
2. The browser opens on **Add invoices**. Give the demo once yourself, then press **Start the demo again** (at the foot
   of the menu) and **OK**: it is back at its beginning in seconds. Read [the ten hard questions](DEMO_QUESTIONS.md).
3. On the day: plugged in, notifications off, **Start the demo again** once more, so the invoices carry this week's dates.

## The demo

| | Click | Say |
|---|---|---|
| 1 | **Add the sample invoices** | "Eight PDF invoices from made-up suppliers, from Vancouver to Halifax. It is reading them now, on this laptop." |
| 2 | **Go to the review queue** | "Six are ready. Two need a person, and it says why: a line with no account." |
| 3 | Open **Pacific Office Supply**, PO-77120: its lines are on the screen; scroll a little to the tax check | "The invoice on the left, what was read on the right. Every tax is worked out again: *All adds up*. Toner and paper have an account, from how this supplier's past invoices were coded. The monitor is new, so it asks instead of guessing." |
| 4 | Click **Line 2: no GL account yet**, type **6010**, press Enter, wait for **Approve & teach** to turn blue, click it once | "I pick the account. My approval teaches it." (The next invoice in line opens by itself: leave it.) |
| 5 | **Queue** (top left) → **Add invoices** → **Add its next invoice** → once read, **Go to the review queue** → scroll down, open **PO-77311** (the last row) | "The same supplier's next invoice. The monitor already has 6010, learned a minute ago." Then **Approve & teach**. |
| 6 | **Queue** (top left) → **Exports** → **Export 2 invoices** → open the file | "Approved invoices, their lines by account and a summary, in Excel, with the same total on all three sheets. Here nothing is exported until a person approves it." |
| 7 | Back in the browser: **See the time saved** | "The time with AP Coder was measured just now: the reading, and each invoice on the screen. The time by hand is an estimate, from low to high; nobody was timed. The low end is typing alone, at published speeds; every assumption is below, and you can change it." |

**If asked what is real:** the reading, the checks and the learning are the app's own, done live. The companies, the
amounts and the 33 lines of past coding it starts from are made up, and the dates are moved to this week. The PDFs
are clean ones, and you know them: the time measured is a demonstration, not a forecast. The clock runs while you talk
with an invoice open, so talk from the queue.

## If someone says "try this one"

**Add invoices** → **Choose files**: a PDF, a scan, a phone photo or a saved email. A Word file: save it as a PDF first.

- **The wait:** a second or two for a PDF made by a computer, often 10 to 30 seconds a page for a scan or a photo.
- **No paper at hand?** After step 5, **Add invoices** → **Add two harder ones: a scan and a photo**: about half a minute,
  then the page says how many values it is sure of and which to check.
- **It will need a person:** a new supplier has no past coding, and approving it takes **Approve anyway** with a reason.
- **A statement, a quote, a locked or damaged file, the same invoice twice:** the page says so.
- **Their file stays on this computer**, even after **Start the demo again**. If it is a real invoice, close AP Coder and
  delete the `APCoder-demo` folder after the meeting.

## If something fails

- **Approved with the wrong account:** **Undo** (top right), click the wrong account on its line, type 6010, press Enter, approve again.
- **Anything looks wrong:** **Start the demo again**, **OK**, and go on from step 1. (On an invoice, **Queue** brings the menu back.)
- **The page doesn't open:** go to the address in the black window (usually http://127.0.0.1:8501). Still nothing: close the black window, double-click `demo.bat` again.
- **It opens with other invoices, or a longer menu:** an earlier demo's folder. Close the window, delete `APCoder-demo` in your
  user folder, and start it again.

Your own AP Coder and its data are never touched: the demo keeps to its `APCoder-demo` folder.
