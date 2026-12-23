/* A button pressed before the page's scripts have loaded (a double click on Approve lands on the next page): nothing is
   sent, the page stays, the button works a moment later. Sent by the browser itself the form would be refused (the
   server takes a POST only with app.js's header) and leave a white page with one line (B-4300). A classic script in
   the head, there before any button; app.js sends the forms after it. */
document.addEventListener("submit", function (event) {
  if ((event.target.method || "").toLowerCase() === "post") event.preventDefault();
});
