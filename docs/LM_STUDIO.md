# LM Studio: the models AP Coder uses, and sharing them with CloseDesk

AP Coder is offline: every model it uses runs in LM Studio on this computer. CloseDesk (the inbox app, same team)
uses the **same LM Studio** on the pilot tester's Mac, often at the same time. This page says what AP Coder uses each
model for, the limits it keeps (the same as CloseDesk's, so the two apps share one copy of each model), and what to
do when something is wrong.

## The setup on the pilot tester's Mac

| Model in LM Studio | AP Coder uses it for | CloseDesk uses it for |
| --- | --- | --- |
| **Gemma 4 12B** or **Qwen 3.5 9B** (chat, can see; one of them) | Suggests a GL account for an invoice line nothing was learned for, and reads each invoice's header from the page images (after OvisOCR2, in the background) as one more independent reader. It is also the **AI reviewer**: it checks each whole invoice against its pages, thinking first, until it is sure (Settings → Reading). Optional: without it those lines are left for AP, the other readers read the header, and invoices wait for a person instead of the reviewer. | Files mail, answers questions, reads scans when OvisOCR2 can't. |
| **OvisOCR2** (0.85B document reader, `ATH-MaaS_OvisOCR2-GGUF` Q8_0, about 1 GB) | The page reader: reads every page of every invoice in the background (`ap_coder/ai/page_reader.py`). | Reads scanned pages. |
| **Qwen embedding model** | **Not used by AP Coder.** It is never picked as the chat model or page reader, not listed in *Settings → Reading*, and never loaded or unloaded. | Search by meaning. |

AP Coder finds both models on its own (no names to type), however LM Studio spells them: `google/gemma-4-12b`,
`gemma-4-12b-it-qat`, `lmstudio-community/gemma-4-12B-it-QAT-GGUF`, `gemma4:12b`; `qwen/qwen3.5-9b`,
`qwen3.5-9b-mlx`, `lmstudio-community/Qwen3.5-9B-GGUF`, `qwen3.5-9b@q4_k_m`; `ath-maas_ovisocr2`, `ovis-ocr2`,
`OvisOCR2-GGUF` (`local_llm.team_chat_rank`, `local_llm.is_chat_model`, `page_reader.document_reader`). Whichever
chat model is **loaded** is the one used, so switching between Gemma and Qwen is only a matter of which one you load.

## Limits AP Coder follows (aligned with CloseDesk)

| | CloseDesk (`controller_inbox`) | AP Coder |
| --- | --- | --- |
| Which chat model | `CONTROLLER_INBOX_LLM_MODEL` if set; else the chat model loaded now; else the one it last saw loaded. Never the first on LM Studio's list, never OvisOCR2 (`local_llm._pick_model`). | `AP_LLM_MODEL` if set; else the chat model loaded now (whichever app loaded it); else Gemma 4 12B if downloaded, else Qwen 3.5 9B; else none. Never the first on the list, never OvisOCR2 or an embedding model (`local_llm.pick_model`). |
| Chat context | Loads/reloads its chat model with **16,384** tokens (`min_context_tokens`), or the model's maximum if less (`ensure_context`, `use_chat_model`). | Never reloads a loaded model. *Settings → Reading → Load* loads a chat model with **16,384** tokens, or its maximum if less (`page_reader.load_model`). |
| Page reader context | Loads OvisOCR2 with **20,480** tokens before reading; a shorter instance is replaced, the chat model left alone (`load_for_reading`). | The same: **20,480**, reloaded only when shorter, failures not retried for 30 min, with **Flash Attention on** (B-1413: 1.8 GB reading a page instead of 8.9) (`page_reader.load_reader`). |
| Page image | OvisOCR2: **200 DPI, long side ≤ 2,048 px** (LM Studio shrinks larger ones anyway). General model: 100 DPI, ≤ 1,600 px. | OvisOCR2: the same 200 DPI / 2,048 px (`page_reader.OVIS`, `_render`). A general model only if a developer names one: 150 DPI / 1,600 px. The chat model (coding, its header reading, the AI reviewer): 150 DPI, **at most a million pixels** (`imaging.MAX_PIXELS`): Gemma 4 takes each picture in one batch, 512 tokens in LM Studio, and a larger one stops its model server (B-1414). |
| Page reading tokens | OvisOCR2 **12,288**; a general model 8,192. Greedy (temperature 0); one retry with Qwen's sampling when it loops. | The same (`page_reader.transcribe`). |
| Pages | ≤ 20 per request, one page at a time. | ≤ 5 per invoice (`AP_PAGE_READER_MAX_PAGES`), **one page at a time** per process (`page_reader.READ_LOCK`). |
| Chat reply tokens | 450 (filing), 500 (chat); 2,048 when the model thinks. | 4,096 (`AP_LLM_MAX_TOKENS`); the accounts reply is about 60 tokens a line. |
| Prompt size | Filing packet ≤ 6,000 characters; chat sized to the loaded context. | Invoice text ≤ 24,000 characters, start and end kept (`AP_LLM_MAX_PROMPT_CHARS`): with the chart and the reply it fits 16,384 tokens. |
| Temperature | 0 (filing), 0.2 (chat). | 0 (`AP_LLM_TEMPERATURE`). |
| Thinking | Off: `reasoning_effort` "none" (or "low") as LM Studio 0.4.8+ reports the model takes; answers also read from `reasoning_content` and `<think>`. | Off: `reasoning_effort: "none"` and `chat_template_kwargs.enable_thinking: false`, dropped one by one if a server refuses them; answers also read from the reasoning and `<think>` (`local_llm.THINKING_OFF`). Qwen 3.5 has no `/no_think` switch. The AI reviewer is the one call that asks for thinking **on** (`reasoning_effort: "high"`, `enable_thinking: true`, with 12,000 tokens of room: `local_llm.THINKING_ON`), the same fields dropped if refused; set to answer at once (*Settings → Reading → AI reviewer → For IT*, D-414), it is asked as every other call. In LM Studio Gemma 4's own reasoning setting is on/off, **on by default**: what each request sends decides (below); a thought channel (`<|channel>thought … <channel|>`) is never read as the answer. |
| Timeouts | Filing 90 s; chat and thinking 300 s; a page 900 s; loading a model ≥ 120 s; model list 2 s. | Chat 600 s (`AP_LLM_TIMEOUT_SECONDS`); a page 1,200 s for each word (`AP_PAGE_READER_TIMEOUT_SECONDS`); loading 300 s; model list 1.5–3 s. |
| Retries | Never sends a timed-out request again by itself; stops after two timeouts or three failures in a row. | **Never sends a request again by itself** (`max_retries=0` for chat and pages); a page that failed is read later. The AI reviewer pauses itself after three reviews in a row get no answer, until Try again on *Settings → Reading* (D-413). |
| Parallel requests | One reading job at a time; no parallel filing. | **One chat request at a time** per process, whatever `--workers` says (`local_llm.CHAT_LOCK`), and one page at a time. The chat model and OvisOCR2 may answer at once: they are different models. |
| Unloading | Only its own chat model when you switch it in Setup; never OvisOCR2 or the embedding model. | **Never unloads the chat or embedding model.** Only an OvisOCR2 instance loaded shorter than a page needs, once the 20,480-token one is in (as CloseDesk does). |
| Model missing | Setup says what to load; OCR alone meanwhile. | *Settings → Reading* says what to load; invoices are read by OCR and wait for a person; lines are left for AP. |

### What the model servers do with what AP Coder sends

Read on 7 December 2026. LM Studio's own words are its documentation and changelog; a measurement by another project
is called that.

- **`reasoning_effort` "high" on Gemma 4** (the AI reviewer's): LM Studio lists Gemma 4's reasoning options as "off"
  and "on", default "on" (its `GET /api/v1/models` documentation, lmstudio.ai/docs/developer/rest/list), and takes
  `reasoning_effort` on `/v1/chat/completions` since 0.4.8 (its changelog). Measured by others, a graded value it
  doesn't list is answered, with a log warning, and thinking on: "Reasoning setting 'medium' is not supported by model
  'google/gemma-4-12b'. Supported settings: 'on', 'off'. Falling back to reasoning setting 'on'." (openclaw issue
  #181888, LM Studio 0.4.26); "low" and "xhigh" fell back to "on", "none" gave no reasoning at all, and the literal
  "on" and "off" were refused with HTTP 400 (llmtui pull request #222, Gemma 4 E4B). "high" itself was measured by
  neither. Thinking on is what the reviewer asks for, so the warning is harmless and the request is not changed; the
  other calls' "none" works.
- **`chat_template_kwargs.enable_thinking`** is ignored by LM Studio: its bug tracker #1990 (open; LM Studio 0.4.15,
  Qwen 3.5 9B, a comment saying Gemma 4 too), and llmtui #222 measured Gemma 4 still thinking with it false. It is
  sent for the servers that read it (llama.cpp's server, vLLM).
- **A request AP Coder gives up on at its time-out:** LM Studio's server logs "Client disconnected. Stopping
  generation... (If the model is busy processing the prompt, it will finish first.)", quoted from its log in its bug
  tracker #1143 (open) and #2594 (LM Studio 0.4.28, a non-streamed `/v1/chat/completions`): users' reports, not its
  documentation. And it runs several requests at once ("By default, Max Concurrent Predictions is set to 4", processed
  "in parallel, instead of queued": lmstudio.ai/docs/app/advanced/parallel-requests). So a try sent at once after a
  time-out shares the graphics card with the prompt it abandoned: why each review's tries wait a minute apart, and why
  the reviewer pauses after three reviews in a row get no answer (D-413).
- **What a page picture costs:** Gemma 4 turns each picture into a number of tokens set by its resolution, with
  budgets of 70 to 1,120, and advises the higher budgets for "OCR, document parsing, or reading small text" (Google's
  model card, huggingface.co/google/gemma-4-12B-it). AP Coder sends at most a million pixels a page, about 440
  tokens (`imaging.MAX_PIXELS`, B-1414), three pages at most, against up to 12,000 tokens of thinking room
  (`inference.THINKING_TOKENS`): smaller pictures would save little time and cost what the reviewer can read, so
  they are not offered. On a computer too slow for the reviewer, set it to answer at once (D-414).

### Trying the AI reviewer's instructions on this laptop

Whether three things in the reviewer's instructions earn their cost (the sentence "Think it through step by step",
the paragraph asking it to check the arithmetic and tax, and its three rounds) is known only from a run against this
laptop's chat model. Close AP Coder first (its black window) and keep it closed until the run ends, so the trial has
LM Studio to itself; leave LM Studio running with the chat model loaded, and the laptop plugged in with its lid open.
Then double-click `scripts\terminal.bat` in AP Coder's folder (a plain command prompt's `python` is not AP Coder's)
and type `python -m ap_coder.bench reviewer-trial`. It makes 43 made-up invoices (33 with one planted error, 10 clean)
and has the reviewer check all of them four times, as shipped and then without each of the three: 172 reviews of up
to 5 minutes each, so up to about 15 hours when every review answers on its first try; each try again adds up to
about 6 minutes. Start it at the end of a day; the laptop is kept from going to sleep while it runs. A review that
gets no answer is tried again a minute later, three tries at most, as the app does; after three reviews in a row get
none (or only replies that think until their token limit), the trial stops and says why: if LM Studio had stopped,
start it with the chat model loaded and run the trial again; a chat model out of time or only thinking cannot be
tried here with thinking on. That stop is the trial's own: the app's reviewer pauses sooner for answers out of time,
counting each try, after as many reviews whose replies only think, and never for a stopped LM Studio (D-413). To
check the kit first, `python -m ap_coder.bench reviewer-trial --quick --stand-in` runs 13 invoices against a
stand-in model in under a minute, whose numbers prove only that the kit works; `--quick` without `--stand-in` asks
the chat model: 52 reviews, up to about 4.5 hours. Nothing in the app changes. The trial asks as the app does at its
defaults (thinking on, 3 rounds, 5 minutes an invoice): if Settings → Reading has the reviewer answer at once
(D-414), the think sentence is never sent on this laptop and its line does not apply here.

Each run is kept in a new folder of its own in AP Coder's folder, named for it: `bench_reviewer\seed-1`, then
`bench_reviewer\seed-2` (`seed-1-quick-stand-in` for the kit's check; a run again with the same seed gets `-2` after
the name), so a later run never writes over an earlier one. The window names the run's `report.md` as it starts and
as it ends, and shows each review as it ends. Open that `report.md` with Notepad (right-click, Open with). It is
written again as each variant ends (each review is kept in `reviews.jsonl` beside it), so a run stopped with Ctrl+C
or a closed window keeps the variants it finished; a stopped run is started again from the beginning.

Under its table, a line per variant ends in yes when that variant caught as many planted errors (as many of those
printed on the page too) and raised no more false alarms (clean invoices it did not agree on, which the app holds for
a person) than the shipped instructions. One run can say yes by chance: once it ends, run it again with `--seed 2`
(another set), AP Coder still closed; a yes in both runs is a reason to change the instructions, a no in either is a
reason to keep them. A run against the stand-in, a `--quick` run, or one where the shipped instructions caught
nothing, got no usable answer on some invoices and then held a clean one or missed a planted error, or held every
clean invoice gives no yes or no, and says why. Send `report.md` and `report.json` of both runs' folders to whoever
looks after AP Coder: the invoices in them are made up, and besides them they hold only the chat model's name, the
address AP Coder asks it at (`http://127.0.0.1:1234/v1` when LM Studio runs on this laptop), what it said and its
server's error messages.

## Settings in LM Studio for both apps

1. **Developer → Start server** (`http://127.0.0.1:1234`). LM Studio 0.4.8 or newer (it honours "thinking off").
2. **My Models → the chat model (Gemma 4 12B or Qwen 3.5 9B) → Context Length 16384**, and **OvisOCR2 → Context
   Length 20480, Flash Attention on** (without it, reading one page took OvisOCR2's server to 8.9 GB, kept while it
   is loaded; with it 1.8 GB). Then a model LM
   Studio loads on its own when a request names it (just-in-time loading) gets the same size the apps ask for, and
   neither app has to reload it.
3. Leave **Just-in-Time model loading** on, but turn off the server setting that keeps only the last model loaded
   just in time (*auto-evict*): both apps use the chat model and OvisOCR2 side by side, and that setting would
   unload one to load the other.
4. Pick one build of each model (GGUF or MLX) and keep it. LM Studio treats `qwen3.5-9b` (GGUF) and
   `qwen3.5-9b-mlx` as two models: if one app ends up loading the other, both sit in memory. AP Coder uses
   whichever is loaded. OvisOCR2 is a GGUF model.

**Memory.** Gemma 4 12B (QAT Q4_0) is about 7.0 GB plus its 0.18 GB vision file; Qwen 3.5 9B at Q4_K_M is about 5.6 GB plus its 0.9 GB vision file; OvisOCR2 at Q8_0 about 1 GB, an
embedding model under 1 GB, plus the context of each (16,384 and 20,480 tokens). Measured (LM Studio's headless
server, on a CPU): Gemma 4 12B 8.8 GB loaded, 9.8 GB once it has answered; OvisOCR2 1.3 GB loaded, 1.8 GB reading
with Flash Attention on, 8.9 GB with it off (kept while loaded). A 16 GB Mac holds all three with Flash Attention on
for OvisOCR2 (AP Coder loads it so; CloseDesk's copy needs the setting in step 2); on
8 GB, keep only OvisOCR2 loaded (AP Coder codes from AP's history without the chat model). AP Coder and CloseDesk
then share these copies; neither loads a second one.

## Using Gemma 4 12B instead of Qwen 3.5 9B (Windows laptop)

Gemma 4 12B (Google, Apache 2.0) does the same two jobs as Qwen 3.5 9B: it suggests GL accounts and reads the
invoice header from page images. Nothing in AP Coder needs changing: it uses whichever chat model is loaded. The
page reader stays OvisOCR2.

1. **LM Studio itself**, not *Bionic*: <https://lmstudio.ai/download/latest/win32/x64> (0.4.8 or newer).
2. **Download the two Gemma files** (in a browser if LM Studio's *Discover* can't reach the internet):
   * model, 6.98 GB: <https://huggingface.co/lmstudio-community/gemma-4-12B-it-QAT-GGUF/resolve/main/gemma-4-12B-it-QAT-Q4_0.gguf?download=true>
   * vision file, 175 MB: <https://huggingface.co/lmstudio-community/gemma-4-12B-it-QAT-GGUF/resolve/main/mmproj-gemma-4-12B-it-QAT-BF16.gguf?download=true>

   QAT is Google's own 4-bit build, trained to keep its quality at 4 bits. And OvisOCR2, if it isn't there yet:
   * <https://huggingface.co/bartowski/ATH-MaaS_OvisOCR2-GGUF/resolve/main/ATH-MaaS_OvisOCR2-Q8_0.gguf?download=true>
   * <https://huggingface.co/bartowski/ATH-MaaS_OvisOCR2-GGUF/resolve/main/mmproj-ATH-MaaS_OvisOCR2-f16.gguf?download=true>
3. **Put each model's two files in its own folder** in LM Studio's models folder (*My Models* shows where; usually
   `C:\Users\<you>\.lmstudio\models`), the vision file next to its model:
   `lmstudio-community\gemma-4-12B-it-QAT-GGUF\` and `bartowski\ATH-MaaS_OvisOCR2-GGUF\`. Restart LM Studio.
4. **My Models → Gemma 4 12B → Context Length 16384**, GPU offload at the maximum; **OvisOCR2 → 20480, Flash
   Attention on**, left unloaded (AP Coder loads it, with Flash Attention).
5. **Developer → Start server**; Just-in-Time loading on, auto-evict off (above).
6. **Load Gemma 4 12B, and unload Qwen** if it is loaded: keep one chat model loaded. With two, AP Coder uses
   one of them, and the double-click's summary names it and says to unload the other. Leave Gemma's *Thinking* as it
   is (on, LM Studio's default for it): each request says whether it thinks, and only the AI reviewer asks it to.
7. **Double-click APProcessor.** Its summary says *Chat model: …gemma-4-12B… loaded in LM Studio (can see pages)*
   and *Chat model test passed*; *Settings → Reading* shows the chat model as Gemma and OvisOCR2's self-test once
   it has run. Nothing else to check.

On an 8 GB graphics card Gemma and OvisOCR2 together (about 8.2 GB) spill a little into the computer's memory:
slightly slower, nothing else. To go back to Qwen, load Qwen and unload Gemma.

## LM Studio's log holds invoice content

LM Studio's server log (`~/.lmstudio/server-logs`; on Windows `%USERPROFILE%\.lmstudio\server-logs`) keeps each
model answer in full and the start and end of each request: an invoice's text, its vendor's name, its amounts. So any
computer that runs the models holds invoice content, as AP Coder's data folder does: keep its disk encrypted
(BitLocker on Windows, FileVault on a Mac), a model machine as physically secure as AP Coder's server, and the logs a
short time. LM Studio's documentation names no setting for how long it keeps them (checked 9 Nov 2026): delete them on
a schedule ([SERVER.md](SERVER.md) section 8, point 7, with a Task Scheduler task; on a Mac, section 14's launchd
job).

LM Studio's system requirements list Windows, macOS and Linux, not Windows Server. AP Coder's release check
(`.github/workflows/release.yml`) runs LM Studio's headless server (llmster) on GitHub's Windows Server machines for
each pilot release, on the processor.

## Troubleshooting

| What you see | What to do |
| --- | --- |
| *Settings → Reading*: "no model is loaded" | Load Gemma 4 12B (or Qwen 3.5 9B) in LM Studio (or *Models in LM Studio → Load*). AP Coder no longer picks some other downloaded model by itself. |
| "LM Studio couldn't load OvisOCR2 … not enough memory" | Close other apps or unload a model you don't need. AP Coder asks again in half an hour, or when Settings are saved. |
| AP Coder uses Qwen although Gemma is loaded (or the other way round) | Both are loaded: unload the one you don't want. |
| Two copies of Qwen in LM Studio's loaded list | One app loaded a different build or context. Unload one; set the per-model Context Length (step 2). |
| CloseDesk is slow while AP Coder reads pages | Expected on a laptop CPU: they share it. AP Coder sends one page at a time; *Add invoices* never waits for the page reader. |
| "The model spent its answer thinking" | Update LM Studio (0.4.8+), or set the model's Thinking off in LM Studio. |
| A request times out | LM Studio may be loading a model or busy with CloseDesk. Try again, or raise `AP_LLM_TIMEOUT_SECONDS` / `AP_PAGE_READER_TIMEOUT_SECONDS`. |
| The embedding model shows up somewhere | It shouldn't: AP Coder ignores it. Report it. |
