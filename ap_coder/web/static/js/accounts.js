/* GL accounts & tax: ask before deleting ticked codes, and show a tax's GL account only when it has its own. */

const list = document.getElementById("accounts-form");
if (list) {
  list.addEventListener("change", () => {
    const n = list.querySelectorAll('input[name="delete"]:checked').length;
    const noun = list.dataset.noun || "code";
    // app.js asks this question before it sends the form (data-confirm).
    if (n) list.dataset.confirm = `Delete ${n} ${n === 1 ? noun : noun + "s"} and save the list?`;
    else delete list.dataset.confirm;
  });
}

// The list's filter (a search and a category): it only hides rows, so every row is still posted on Save (B-655).
// The blank new rows always show; every row shows again as Save is clicked, before the browser checks the boxes (a
// hidden row's emptied code would otherwise stop the save with nothing on screen).
const filter = document.getElementById("accounts-filter");
if (list && filter) {
  const search = document.getElementById("accounts-search");
  const category = document.getElementById("accounts-category");
  const shown = document.getElementById("accounts-shown");
  const rows = [...list.querySelectorAll("tbody tr:not(.new)")];
  const value = (row, name) => (row.querySelector(`input[name="${name}"]`)?.value || "").trim();
  const apply = () => {
    const words = search.value.trim().toLowerCase();
    const cat = category.value;
    let n = 0;
    for (const row of rows) {
      const rowCat = value(row, "category") || "Uncategorised";
      const text = `${value(row, "code")} ${value(row, "description")} ${rowCat}`.toLowerCase();
      const hit = (!cat || rowCat === cat) && (!words || text.includes(words));
      row.hidden = !hit;
      n += hit;
    }
    shown.textContent = `Showing ${n} of ${rows.length}`;
  };
  search.addEventListener("input", apply);
  category.addEventListener("change", apply);
  list.addEventListener("click", (event) => {
    if (!event.target.closest('button[type="submit"]')) return;
    search.value = "";
    category.value = "";
    apply();
  });
  filter.hidden = false;
}

// An import with "Replace my current list" ticked asks first: the codes not in the file are removed.
for (const form of document.querySelectorAll("form[data-replace-confirm]")) {
  form.addEventListener("change", () => {
    if (form.querySelector('input[name="replace"]:checked')) form.dataset.confirm = form.dataset.replaceConfirm;
    else delete form.dataset.confirm;
  });
}

const tax = document.getElementById("tax-form");
if (tax) {
  tax.addEventListener("change", (event) => {
    const type = event.target.dataset.treatment;
    if (!type) return;
    const perLine = event.target.value === "expense_to_line";
    tax.querySelector(`[data-gl="${type}"]`).hidden = perLine;
    tax.querySelector(`.per-line[data-for="${type}"]`).hidden = !perLine;
  });
}
