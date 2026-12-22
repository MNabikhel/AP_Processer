# Ten hard questions about the demo

Short, true answers for the person giving the [demo](DEMO_RUN_SHEET.md), checked against the code on 22 December 2026.
Where the answer is "we don't know yet", say so.

1. **What happens to our invoices? Does anything leave this computer?**
   No. The demo reads and checks everything on this laptop and sends nothing out. Only its first setup uses the
   internet, to download programs, before any invoice is added. An invoice you give us to try stays in the
   `APCoder-demo` folder until that is deleted; an Excel file we export is also in the browser's Downloads folder.
2. **What if it is wrong?**
   A line it has no good basis for is left empty, and approval stays closed until a person fills it. Every tax and
   total is worked out again, and a difference is shown. But the checks cannot tell a valid account from the right
   one: if a person picks a wrong account, it is accepted and learned. An approval, or an export, can be undone.
3. **Does it approve by itself?**
   Not here: a person approves every invoice. "Approve 6" in the queue is also a person's click, for invoices with no
   error or warning. The full app has a setting to approve without a person for suppliers with a proven record. It is
   off until somebody turns it on.
4. **How accurate is it?**
   On your invoices, we don't know yet: that needs a trial on them. On 8,438 lines of made-up test invoices it filled
   in an account on 95 of 100 lines, and 99.5% of those were right. On a supplier's first invoice it filled in 62 of
   100. We made that test ourselves, so expect less of real invoices.
5. **What was made up, and what was real?**
   Made up: the companies, the amounts, and the 33 lines of past coding it starts from. The dates are moved to this
   week, and the PDFs are clean ones. Real, and done as you watched: the reading, the tax check, the suggested accounts
   and what it learned from the approval.
6. **Is the time saved real?**
   The AP Coder side was measured, on two easy invoices, by somebody who knows them. The side by hand is an estimate;
   nobody was timed. Opening files, moving between invoices and exporting are in neither. How much time you would save,
   we don't know yet.
7. **Is this AI? Does it train on our data?**
   In this demo no AI chat model is asked: written rules read the PDF, and accounts come from past coding and
   approvals. (A scan's letters are recognised by a small model on this laptop.) What it learns is a list of approved
   lines, kept in the same folder. The full app can also ask AI models that run on your own computers, and an
   administrator can switch on your company's own Azure service to read invoices: those would then leave the computer.
8. **Does it work with our accounting system?**
   We don't know yet. The demo gives an Excel file; the full app also writes CSV files. A connection to JD Edwards is
   built, but it has never been tried on a real one. Loading the file into your system would have to be tested.
9. **What does it cost?**
   We don't know yet: no price is set, for the program, its setup or its support. This demo uses no paid online service,
   so nothing is charged per invoice. One part it is built on, PyMuPDF, is free only under the AGPL licence's terms and
   is otherwise paid for: that has to be settled before a company uses it.
10. **What would our IT department say?**
    They have not been asked: no company's IT security has reviewed it. The demo answers only to this laptop, and has no
    sign-in, so whoever can use the laptop can open it. It does not encrypt its folder: use the disk's own encryption. A
    version for a team, with sign-in and roles, is built but not running at any company yet.
