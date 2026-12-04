"""AP Coder's dashboard as a local web app (FastAPI + Jinja templates + a little plain JavaScript), the way CloseDesk
does it. Start it with ``python -m ap_coder serve`` (``web/server.py``): on a laptop it listens on 127.0.0.1 and
opens the browser; as the company's server (``AP_SERVER_MODE``, D-97) it serves HTTPS to people who log in, in
several web workers beside one background process (D-111). Nothing is loaded from the internet: fonts, icons,
styles and scripts are all in this package.

Layout
------
* ``app.py``: ``create_app(settings=None, store=None)``, the middleware in order, /healthz, /readyz, /shutdown,
  /jobs/<name>;
  ``EnvSettings`` (the .env read again when it changes).
* ``server.py``: ``serve`` (uvicorn, the server file the launcher reads), the server's workers and background process.
* ``core.py``: what pages share: ``render``, ``get_store`` / ``get_settings``, the rail, messages after an action
  (``done`` / ``message`` / ``refuse``), ``reviewer`` / ``login``, ``can`` (what the role may do), ``money``, the
  ``ui`` helpers in templates.
* ``security.py``: only this computer's (or the server's) names; only AP Coder's own pages may POST; the security
  headers, request sizes and access log of the server.
* ``identity.py``: who is asking (a colleague on the office network, a logged-in account); ``roles.py``: what each
  route needs (``RULES``); ``access.py``: ``is_admin`` and whose drafts.
* ``jobs.py``: long work in a background thread, polled by the page (``Job.start``, ``GET /jobs/<name>``).
* ``files.py``: downloads (``download``) and spreadsheets uploaded to be imported; ``errors.py``: the page for an
  error no page expected; ``document.py``: an invoice's page pictures and words; ``charts.py``: SVG charts;
  ``minimd.py``: a little Markdown for AP Coder's own texts.
* ``invoice_view.py``: what the review screen shows (``analyse``), put together from one module a subject (D-223):
  ``invoice_form.py`` (the form's fields, ``Draft``), ``invoice_grid.py`` (the line and tax grids, the actions on the
  lines), ``invoice_reading.py`` (what was read, OvisOCR2 and the AI reviewer), ``invoice_findings.py`` (the checks as
  the screen says them, ``FIELD_FLAGS``, ``HARD_CODES``, what keeps Approve closed), ``invoice_fields.py`` (the notes
  under the invoice details, dates and currency typed), ``invoice_totals.py`` (the summary, the Tax check, the GL
  posting) and ``invoice_coding.py`` (why these codes, suggestions, the PO, what approving teaches). Its routes:
  ``pages/invoice.py`` (the screen) and ``pages/invoice_<subject>.py``, on one router (listed in ``pages/invoice.py``).
* ``maintenance.py``: what every web worker answers while a backup is restored on the company server;
  ``refresh.py``: the settled answers its background process works out again; ``qrcodegen.py``: QR codes (the
  authenticator's, at sign-in), a library kept here.
* ``pages/__init__.py``: ``PAGES``, the one list of pages, in rail order. ``pages/<name>.py``: one module per page.
* ``templates/``: ``base.html`` (rail, header, messages), one template per page, ``_*.html`` partials.
* ``static/``: ``app.css`` (the Ledger look of ap_coder/core/ui.py), ``js/app.js`` (POSTs, messages, jobs), page
  scripts.

Adding a page
-------------
1. Write ``ap_coder/web/pages/<name>.py`` with an ``APIRouter`` called ``router``::

       from fastapi import Request
       from fastapi.responses import HTMLResponse, JSONResponse

       from ap_coder.web.core import done, get_store, page_router, render, reviewer

       router = page_router()  # each plain handler's store calls share one connection a request

       @router.get("/vendors", response_class=HTMLResponse)
       def vendors_page(request: Request) -> HTMLResponse:
           return render(request, "vendors.html", "vendors", vendors=get_store(request).vendor_summaries())

       @router.post("/vendors/{key}/remove")
       def remove_vendor(request: Request, key: str) -> JSONResponse:
           get_store(request).delete_vendors([key], actor=reviewer())
           return done(request, "/vendors", "Vendor removed.")

2. Write ``templates/<name>.html``::

       {% extends "base.html" %}
       {% block content %}
       <section class="card">
         <h4>Vendors</h4>
         {% for v in vendors %}<div>{{ v.vendor_name }} {{ ui.pill("Touchless", "ok") }}</div>{% endfor %}
         <form method="post" action="/vendors/abc/remove"><button class="btn">Remove</button></form>
       </section>
       {% endblock %}

   The header (breadcrumb, title, the subtitle from ``PAGES``) comes from base.html; override the blocks
   ``heading``, ``subtitle`` or ``aside`` (right of the title) when needed, and ``scripts`` for a page script.
3. In ``pages/__init__.py`` set ``module="<name>"`` on the page's entry: the rail lists it.
4. Give each new route its rule in ``roles.py`` (``RULES``: the permission it needs, such as ``VIEW`` for the page
   and ``SETUP`` for removing a vendor). In server mode a route with no rule needs everything an Admin may do, and
   tests/web/test_roles.py fails until it has one.

Rules
-----
* GET never changes anything. Every change is a ``<form method="post">``: ``static/js/app.js`` sends it with the
  header ``X-AP-Coder: 1`` (the server refuses a POST without it) and follows the JSON answer of ``done`` (go to a
  page, with a message), ``message`` (stay, toast) or ``refuse`` (stay, show the problem). Add ``data-confirm`` to
  ask first. A page's own fetch calls use ``post(url, formData)`` from ``app.js``.
* Text from invoices and files is escaped (Jinja autoescape). Never use ``|safe`` or ``Markup`` on it; the ``ui``
  helpers (``{{ ui.pill(...) }}``, ``ui.status``, ``ui.step``, ``ui.empty_note``...) escape what they are given.
* Work that takes more than a few seconds runs as a job: ``jobs(request).get("name").start(work)``, and the page
  polls its status (``pollJob`` in app.js). Today, by name: ``process`` (reading invoices), ``settings-doctor``,
  ``azure-test``, ``jde-api`` (vouchers sent through JD Edwards' API), ``jde-sync`` and ``spend-data`` (Spend's
  workbook on the company server). On the company server the long downloads are made by its background process
  (``pages/downloads.py``); backups and the other downloads run inside the request.
* Tests: ``TestClient(create_app(settings, store), base_url="http://localhost")`` (the Host check refuses the
  default "testserver"), and ``headers={"X-AP-Coder": "1"}`` on POSTs. See tests/web/test_web_*.py.
"""
