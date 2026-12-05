# pha for historians — a step-by-step guide

**pha** (Personal Historical Archive) keeps scanned copies of manuscripts, old books and maps in a local archive on your computer and enables AI agents to answer your queries about them. Workflow:

1. You drop files into a folder (PDFs, JPEGs, PNGs).
2. An AI palaeographer reads each page and generates text files with the content.
3. Optionally, an AI editor transforms the result and performs editing tasks such as expanding abbreviations, modernizing names or translating from certain languages (for instance from Latin).
4. The resulting text is stored in a semantic index and everything becomes searchable by your AI assistant.

## What problem **pha** solves

### AI needs context to be smart

To understand what **pha** does, it helps to understand how AI deals with queries and the role of what is called "context".

"Context" is the information provided to the LLM to help it answer your queries. The AI has no memory of your conversations and no capacity to learn from its interactions with you. It knows what it learned during training, before being released into the world. Everything relevant to answering your query that is not part of its initial training must be provided as context, including the record of your past interactions.

You can attach a document and ask the LLM to answer a question about it. The information you provide, plus the record of past interactions, plus some generic instructions about how to answer, together make the so-called "context" of the query.

Moreover, in order to be able to answer queries with updated information, most AI interfaces first search the internet for the topics of the question, collect relevant information, put it in the context along with the record of previous conversations, and append your question. The question might have 10 words, but the LLM will receive substantially longer text on which to base its answer.

### Context is limited

But here is the catch: the amount of information that can be put into the context is limited. You cannot attach the 12 volumes of Documenta Indica and ask a question about its contents. Also, as time goes by, the record of your conversations might not fit in the context. Processing long context is computationally expensive, so AI providers need to limit its length, while trying to find new methods to deal with it efficiently. AI forgets things it remembered before. The size of files you can attach to a query is also strictly limited.

### Putting your documents in the context

But what if your relevant information is stored in dozens of documents on your computer, such as PDFs and digital images downloaded from digital libraries and archives or scanned by yourself? In that case, it is your local files and not the internet that needs to be searched to create the context that enables the LLM to answer your questions.

This is a common scenario in many organizations, and tools exist that search PDFs, word-processor documents, spreadsheets and databases to extract information and compose the context sent with queries to LLMs. The process is known as "RAG" (Retrieval-Augmented Generation), and RAG tools maintain and search repositories of documents, allowing AI agents to extract meaningful information for the context of queries.

RAG creates indexes by processing chunks of text into mathematical representations similar to those used internally by LLMs, in a process known as "embedding". This allows the tools to gather results that are semantically related to the question posed, and not just those that contain the exact words.

### Why is historical information special?

Historical documents on computers are special because they consist mainly of images of old books or manuscript documents, which cannot easily be searched to extract relevant context.

Unlike modern PDFs, which are generated from texts produced originally on computers, historical documents in PDF form are made by scanning or photographing texts. They may contain a layer of text produced by OCR (Optical Character Recognition). OCR attempts to reconstruct the text from images by identifying the form of characters and embeds the result into the PDF so it can be searched and copied.

The quality of OCR text varies with the clarity of the original printed text, the quality of the scan and the efficiency of the OCR software. Many of the digital copies of historical sources available in digital libraries and archives have poor-quality embedded text. Manuscripts and many books don't have any text layer at all.

Moreover, in historical contexts, spelling varies greatly and abbreviations are used heavily in writing. Even if good OCR is possible, the result is not ideal for RAG.

### The solution: read the sources, edit the result, store in a semantic index

The solution is to read the documents and the manuscripts using today's technology. OCR software has evolved and may produce more accurate readings than the one included in the documents. But the most relevant breakthrough brought by AI is that some modern LLMs have "vision" capabilities: they are able to generate text from images and can be asked to read old prints and manuscripts provided as context.

LLMs read by reasoning over the image. If adequately instructed, they can use background information about what they are reading to clarify dubious content. They operate more like a human reader than the pattern-matching OCR software.

Also, LLMs are able to analyse the result of the reading and perform operations like modernization of language, expansion of abbreviations, extraction of personal and geographic names, or other named entities, and translation from languages unfamiliar to the reader.

This implies a specific pipeline to create repositories of historical documents that play well with context generation for LLM inference.

The pipeline consists of:

1. Identify the best approach to generate text from the document. Options are: use the embedded OCR if adequate; redo the OCR with recent software; use vision-enabled models with specific reading prompts.
2. Edit the resulting text: modernizing orthography, extracting named entities (people, places, institutions), translating if relevant. This step may be skipped if the text is usable in its original embedded form.
3. Store the result in a semantic index, searchable by AI agents to provide context for queries to LLMs.

The workflow, left to right:

```mermaid
flowchart LR
    A["Documents<br/>(PDF, JPG)"] --> B["Palaeographer<br/>(reads each page)"]
    B --> C["Transcription<br/>(faithful reading)"]
    C --> D["Editor<br/>(optional)"]
    D --> E["Edited / translated text<br/>(modernization)"]
    C --> F["Global index<br/>(the searchable archive)"]
    E --> F
```

*pha* is a tool that makes it simple for AI agents to manage this workflow.
For a fuller, plain-language explanation of what each phase does and where its
settings live, see [PIPELINE.md](PIPELINE.md). If you keep your archive on a
laptop but the heavy work on a bigger computer, see
[MULTI_COMPUTER.md](MULTI_COMPUTER.md).

You do not need to touch the command line yourself, and you never need to
learn a command — you work through **your favourite AI agent**, for example
Claude, ChatGPT, DeepSeek (including
[DeepSeek Harness](https://www.deepseek.com/en/harness/)), Kimi, Cursor, Gemini
or Copilot. The steps below tell you what to ask, in ordinary language.
Wherever a technical step is needed there is a block like this one

```
… a message you copy into the chat …
```

and your agent does the rest. Everything in a block is for the agent, not
for you.

---

## Before you start

You need:

- A computer with **macOS or Windows**
- An AI assistant you trust with file operations. If you have not used an AI assistant before, or are unsure about it, check our suggestion [Setting up an AI harness in your machine](HARNESS_INTRODUCTION.md).
- **The AI models pha uses** — the models that read and transform your pages.
  There are two ways to get them, and you can use both side by side:
  - **Local models**, run on your own machine by **LM Studio** (free, from
    lmstudio.ai). Nothing ever leaves your computer, but your hardware limits
    which models can run and the speed at which they work.
  - **Remote models**, hosted by a provider (DeepSeek, MiniMax, OpenAI, Anthropic, OpenRouter, …)
    and reached over the internet. They are far more powerful, but you need an
    **API key** from the provider and the page images are sent there. See
    step 1c.

The archive itself always lives on **your** computer. Only the pages you
choose to process with a remote model leave it; local processing stays
entirely on your machine.

### Create the workspace folder first: it becomes your archive

Your archive lives in **one folder on your computer**, and that same folder
is the dedicated **project / workspace** you work in with your agent (a
project folder in Cursor or Claude Code; in Claude or ChatGPT, the folder a
"project" can give access to). Everything pha keeps — your documents
(`dropbox/`), the transcriptions (`library/`) and the configuration — lives
inside that one folder, so you grant your agent file access **once**, and
every prompt of this guide stays grouped in the same workspace for every
session.

Create the folder now, **empty**: in step 1b pha turns it into the archive,
and pha refuses to create an archive in a folder that already has files in
it. Your own prompts are added *after* that (see the end of this section).

```
Create a dedicated workspace folder for my personal historical archive,
for example "~/My historical archive":
1. Create the folder and open it as the project/workspace I work with you
   in. Leave it EMPTY for now — in the next step you will create my pha
   archive inside it (documents, transcriptions and configuration).
2. Give this workspace permission to access this folder and to run pha on
   this computer — and nothing else.
```

Work with your agent in that folder from now on. It is the one folder your
archive lives in, so the agent will already know where the archive is and
have the file access it needs. Once the archive exists (after step 1b), you
can also keep your own prompts inside it, grouped in one place (e.g. a
`prompts/` subfolder): the prompts of this guide you want to reuse, the
Model Helper and Encoder Helper prompts (the files
`prompts/model-helper.md` and `prompts/encoder-helper.md` in the pha
installation), and any prompts you write later for your own collections.

---

## How your pages can be read: the ladder

There are **four ways** to turn a page into text. Think of them as a ladder:
the simplest and cheapest rung at the bottom, the most capable — and most
expensive — at the top.

| Rung | Method | What it is | What it costs |
|------|--------|------------|---------------|
| 1 | **Builtin text** | The text already stored inside the PDF, reused as it is. | Free and instant; only when the file already has good text |
| 2 | **OCR text** | An OCR program recognises the shapes of printed letters. No AI model at all. | Free and instant; printed text only, no notes |
| 3 | **Local vision model** | An AI model on your own computer reads the page, with context and brief reading notes. | Free; needs a capable computer; nothing leaves it |
| 4 | **Remote vision model** | A very large AI model, reached over the internet, reads the page like a scholar. | Page images are sent to a provider; paid per page |

Start at the **lowest rung that does the job** for a given collection, and
climb only as far as you must:

1. **Builtin text — check this first.** Many PDFs already carry their own text
   (files created digitally, and scans a library has already processed). When
   that text is good there is nothing to compute. When it is the leftovers of
   an old, poor OCR pass it is worse than useless — so pha tests its quality
   page by page and quietly falls back to OCR when it fails.
   *Best for:* digital-born PDFs and well-made library scans of printed text.
2. **OCR text** — an OCR engine (Tesseract, or LiteParse which bundles it)
   looks at the shapes of the letters and types them out. It runs entirely on
   your computer, with no AI model. Fast and dependable on clean **printed or
   typeset** pages. It cannot read handwriting, and it gives no reading notes.
   *Best for:* printed books, typewritten letters, printed tables.
3. **Local vision model** — an AI model on your own computer reads the page as
   a scholar does: it follows the layout, resolves a damaged or difficult word
   **from context**, and can add brief reading notes (language, script,
   difficult words). Nothing leaves your computer.
   *Best for:* old printed text and the easier hands — use it whenever it is
   good enough.
4. **Remote vision model** — a much larger AI model, over the internet. This
   is the strongest reading available and today the only rung that reliably
   handles **difficult handwriting**, but the page images are sent to the
   provider and it **costs money per page**.
   *Best for:* handwritten manuscripts, secretary hands, damaged or heavily
   annotated pages.

Your choice is made **collection by collection**, so a printed book and a
folder of letters can be read differently, and nothing is permanent — you can
change a collection's method and read it again at any time.

---

## 1. Set up the models and install pha

You can ask your agent to do all of it. Three short steps, in order (step 1a —
installing LM Studio — is only needed if you will run models locally; for
remote models you can skip it and go straight to step 1b):

### 1a. Install LM Studio (if you don't have it)

```
Please install LM Studio on my computer: download it from lmstudio.ai,
install it, and open it so its local server can run. Tell me when it is ready.
```

### 1b. Install pha (from GitHub)

Copy this into your agent's chat and let it do the work:

```
Please install the "personal-historical-archive" (pha) program from
https://github.com/joaquimrcarvalho/personal-historical-archive

Steps:
1. Clone the repository to a folder of your choice, e.g. ~/develop/personal-historical-archive
   (the code stays there — it is NOT my archive)
2. Install `uv` if it is not present, create a Python virtual environment
   in the project and install the package (uv pip install -e .)
3. Check that LM Studio is running with its local server on port 1234.
4. Set up my archive in the empty workspace folder I created at the
   beginning, "~/My historical archive":
       pha init-archive "~/My historical archive"
       pha set archive-dir "~/My historical archive"
5. Verify the installation and tell me the result of `pha status`.
```

**Your agent will ask where your archive is — expect it.** A freshly
installed pha does not know any archive yet, so on its first real action it
stops and asks you for the archive's location. The answer is the **workspace
folder you created in the previous step**; your agent will normally suggest
it, because that is the folder you designated as the archive's home. Confirm
it, and the agent creates the archive inside that folder and remembers the
location for every future session. If that folder already has files in it,
tell the agent to create the archive in an empty subfolder inside it instead.

What you should see afterwards: a short report that the archive is ready and
which reading and editing helpers are configured. Installing pha before
choosing the models lets your agent check your actual setup when it makes the
recommendations below.

**Windows note:** everything works on Windows too; only some folder names
inside the computer differ. Your agent will handle this.

### 1c. Choose the best models for your documents

pha is now installed, so your agent can first look at your actual setup and
then research with that in hand.

Different vision and text models are better for different material, and you are
not limited to what runs on your own computer: pha can use **models hosted
remotely** as well as local ones. That matters more than you might expect.

Two important facts in September 2026:

- **Reading handwritten manuscripts well needs a powerful vision model.** The
  best current vision models (large multi-modal models) are far too big to run
  on a normal laptop or desktop, so **today manuscript reading almost always
  uses a remote model**. This will tend to change in the future as stronger
  models run locally — but don't be surprised that the manuscript-reading model
  is not on your machine yet. For **old printed / typeset text**, by contrast,
  a local vision model (or OCR — see the ladder above) is normally fine; printed letters
  and shapes don't need that much judgement.
- **Editing/translating text is lighter than reading a page** — no images are
  involved, so a local text model is often enough (it can also be remote if you
  prefer). It is a **separate choice** from the reader: if you need a
  translation out of a language you do not read (Latin, classical Greek, …),
  that calls for a model with strong ability in that language.
- **Remote image processing costs money.** A page image is a lot of tokens, so
  a remote vision model bills more per page than a local one (this is a
  current limitation of how vision models are priced). It is usually worth it
  for handwritten manuscripts; for clean printed text a local model or OCR is
  much cheaper.

So the practical setup for most historians right now is: a **remote vision
model** for handwritten **manuscripts**, a **local vision model (or OCR)** for
old **printed / typeset text**, and a **local text model** to edit everything
(remote if you prefer). Use whichever fits each collection — you are not locked
into one model for the whole archive. Below are prompts for both local and
remote cases.

#### Local models (everything on your machine)

Ask your agent to research and recommend:

```
Research and recommend the best LOCAL models for my archive, considering my
computer specs (e.g. MacBook Air M2, 24 GB RAM):

1. a VISION model for reading pages of [describe your documents, e.g. printed
   19th-century Portuguese books and 17th-century manuscript letters] —
   give me 2-3 options with a clear recommendation
2. a TEXT model for editing transcriptions (modernizing old Portuguese,
   translating to English) — 2-3 options with a recommendation
3. an EMBEDDING model for search (a small one is fine)

Then tell me exactly which models to download in LM Studio and their names
in the LM Studio catalog.
```

A good starting point, already configured in pha by default: the vision model
`qwen/qwen3-vl-8b` (excellent at reading historical text), the embedding model
`text-embedding-nomic-embed-text-v1.5`, and the text/editing model
`amalia-9b-0626-dpo` (or `google/gemma-4-e4b`). Keep these if the research
agrees, or switch per the recommendation.

#### Remote models (hosted by a provider)

For the reading model in particular, this is the route most historians will
take today. To use a remote model you need an **API key** from its provider
(an account with MiniMax, OpenRouter, OpenAI, … gives you one; some are paid).
Give your agent a prompt like this:

```
Set me up to use a REMOTE vision model to read my manuscripts. Please:

1. Research and recommend 2-3 strong REMOTE vision models for reading
   [describe your documents, e.g. 17th-century manuscript letters] and pick one.
2. Tell me which provider hosts it and exactly how to get an API key
   (create an account / buy credits / copy the key from the provider's
   dashboard). Do not invent a key — tell me what to do.
3. Once I give you the key, store it safely (run: pha key --set VARNAME,
   where VARNAME is a name pha recognizes, e.g. MINIMAX_API_KEY or
   OPENROUTER_API_KEY). Keep the key secret — do not paste it into documents.
4. Create the model file (models/<id>.md) with the provider's base_url, the
   server-side model name, api_key: "${VARNAME}", and api_style (openai by
   default; anthropic for MiniMax). Set the vision limits (max_vision_px,
   vision_jpeg_quality, context_tokens) to suit the model.
5. Point my palaeographer/editor rules at it in pha.yaml, then verify with
   `pha test` on a couple of pages. Tell me the result.
```

If you would rather not write all that, ask your agent to run the
**Model Helper** prompt (see the note below) — it asks you a few plain-language
questions and produces the model + rules files for you, local or remote, and
safely stores the API key.

> [!TIP]
> **Model Helper prompt for your agent.** A ready-to-use interview prompt that
> guides an agent through configuring any pha model — local (LM Studio /
> Ollama) or remote (MiniMax, OpenRouter, OpenAI, …) — is in
> `prompts/model-helper.md`. Have the agent read that file and follow it: it
> asks you for the provider, the endpoint and the model name, whether the model
> needs to see images, and (for a remote model) stores your API key safely and
> writes the configuration files for you.

---

## 2. Put your documents in the archive

Your archive's "dropbox" folder is already set up with the layout pha
expects — you only add content to it. Tell your agent:

```
Copy my files into the archive's "dropbox" folder, following these rules:
- a PDF or an image file = one document → goes into dropbox/documents/
- a FOLDER containing only images = one document whose pages are those images
  (put it inside documents/ or inside a collection)
- anything that belongs together historically (e.g. all letters of one
  correspondence) goes into its own collection folder under
  dropbox/collections/ — create the collection folder if it does not exist yet
- tell me where each file ended up
```

Rules of thumb for your own use:

- **One document** = a PDF (many pages) **or** an image (one page) **or** a
  folder of page-scan images (each image becomes a page).
- **A collection** = a folder that groups related documents, e.g.
  `collections/missons-do-oriente/`. The folder name becomes a way to filter
  searches.
- Keep the originals somewhere safe; pha reads a copy you place in the
  dropbox and never modifies your source files.

---

## 3. Set up palaeographers and editors

Two kinds of "helpers" read and improve your documents:

- **Palaeographer** — a vision model that *reads* a page image and transcribes
  it. Different palaeographers can be specialised for different hands or
  languages (e.g. 17th-century Portuguese secretary hand). A palaeographer
  **only transcribes faithfully** — it does not expand abbreviations,
  modernize or translate; and its notes are brief reading notes (language,
  script, difficult words), not entity lists or summaries. Entity lists,
  summaries and structured records come from the editor and encoder.
- **Editor** — a text model that *transforms* the transcription: expand
  abbreviations, convert to modern Portuguese, translate to English,
  normalize names, …

Each is a small instruction file kept in your archive — one describing how to
**read** a page, one describing how to **edit** the reading. You never have to
write them yourself: describe in plain language what you need, and your agent
writes the file and tells pha to use it.

Tell your agent:

```
Show me the current palaeographers and editors (run: pha palaeographer
and pha editor). Then, for my documents, I want:

[describe what you need, for example:]
- a palaeographer specialised in 17th-century Portuguese secretary hand,
  transcribing faithfully in the original language
- an editor that converts the transcriptions to modern Portuguese

Create the corresponding files by copying palaeographers/_sample.md and
editors/_sample.md, giving them good names, setting `model:` (the model we
chose in step 1c) and temperature, and writing the instructions in the body.
Then SELECT them for my collections: write a pha.yaml sidecar in each
collection folder, e.g.
  palaeographer:
    rules: portuguese-secretary
  editor:
    rules: modern-portuguese
Show me the result of:
  pha palaeographer
  pha editor
```

Notes:

- These choices are made **collection by collection**, so one collection can
  be read by one specialist and another by a different one. That is how your
  editorial choice is recorded.
- You can change any of it later just by describing what you want; your agent
  updates the archive for you.

### Choosing the rung: let your agent test it

You do not have to guess. If the agent you are working with **can see images
itself** — a local agent with vision, such as DeepSeek or Kimi running with a
vision model — it can look at a few pages and settle the question for you:

```
Use your vision to read a few reference pages and test what is the best
method for reading the document:
1. Pick a few representative pages of the document (one easy, one hard).
2. Read those pages yourself first, so you know what they really say.
3. Use `pha test` on those same pages to try each reading method in the
   ladder order — the file's builtin text, OCR, a local vision model, and a
   remote vision model — overriding the palaeographer and model for each run
   (e.g. pha test <document> --pages 3 --palaeographer <rules> --model <id>).
   `pha test` works on a sample and changes nothing in my archive, so it is
   safe to repeat; it prints a report, and `pha test --show` re-prints the
   last one.
4. Compare each result with your own reading, and tell me in plain language
   which method is best for the result, the time and the money.
5. Set the collection up to use the method you recommend, and show me the
   comparison.
```

If your agent cannot see images, it can still make the same test through pha
and report the results — just ask it to *"test the reading methods on a few
pages of this document and recommend the best one"*.

The reading method is chosen per collection. The **editing** that follows is a
completely separate choice: the editor only ever works on the text, so it does
not need to see images, and it can be a different model altogether. Choose it
for what *editing* demands, not for how the page was read — and above all, if
you want a translation out of a language you do not read (Latin, classical
Greek, …), choose a model with strong ability in that language.

---

## 4. Process the documents and query the archive

### First run (processing)

Tell your agent:

```
Run the extraction:  pha scan
Then, when it finishes:  pha edit
Then show me:  pha status
```

- The first pass reads every page with the reading method you chose.
- The second pass edits the readings (modernise / translate).
- Large books take time; the work can be resumed — if the computer sleeps or is
  restarted, ask your agent to carry on and it continues where it stopped.

### Searching

Ask in plain language, for example:

- *"Search the archive for mentions of Malacca."*
- *"In the collection missons-do-oriente, find the pages about Francis Xavier."*
- *"Show me the full transcription of that page."*

Once your documents have been through the last stage (the encoder, which turns
the text into structured records — one per letter, per person, per entry), you
can also ask about **things** rather than about wording:

- *"Find every letter sent by Francis Xavier."*
- *"List every record whose place is Malacca."*
- *"Which people appear in this collection, and on which pages?"*

Those answers come from the records, each pointing at the page it came from, so
no search depends on guessing the exact words of the transcription.

Your agent answers these directly when it is connected to the archive (below).

### Letting your agent query directly (MCP)

For agents that support MCP (Claude Desktop, Cursor, DeepSeek, Kimi, …), the
archive exposes its search as tools. Ask your agent:

```
Connect to the local MCP server "personal-historical-archive" using:
  <path-to-project>/.venv/bin/python -m personal_historical_archive mcp
(with the environment variable PHA_HOME set to the project folder)
Then use its tools: pha_search, pha_get_document, pha_list_documents,
pha_scan_now, pha_extraction_status.
```

After that you can simply ask questions and the agent will query the archive
itself.

### A window on your archive: the PHA view

If you work in **DeepSeek Harness** (the assistant app introduced in
[HARNESS_INTRODUCTION.md](HARNESS_INTRODUCTION.md)), your archive can have a
window of its own inside it: a **PHA** tab, next to the conversation. Instead of
asking for a page and reading it in the chat, you browse and read directly:

- the **documents** in your archive, with a search box;
- a **page**, with its transcription — and, where your editor has produced one,
  the modernised or translated version beside it;
- the **scan itself**, side by side with the text, so you can check a reading
  against the original at a glance;
- a document **parked in the inbox**, which you can move into the archive from
  there;
- the document's **bibliographic reference**, and links that open the page they
  cite.

The view only ever *reads*: it cannot change your archive. Everything that
writes — reading new pages, editing, encoding — still goes through your agent,
with the same safeguards as before.

It is part of pha, not a separate program to buy; the only requirement is
DeepSeek Harness itself, on the computer that holds your archive. Ask your
agent:

```
Set up the PHA view for this archive and tell me when I need to restart
DeepSeek Harness to see it. It installs with pha: `pha view install`.
If the PHA tab does not appear after the restart, find out why and fix it.
```

After the restart the **PHA** tab appears beside the conversation. If it does
not, tell your agent: the usual cause is that it was installed for a different
Harness profile than the one the app is running.

### Adding ready-made skills to your agent

Your archive also comes with **skills**: short instruction sheets that teach
your agent the jobs this archive needs — recovering the whole page behind a
search result, comparing two readings of the same pages, importing a PDF from
Zotero and giving it its reference, and more. They are already in your archive
and need no setting up.

Further skills are published publicly, for instance one that downloads
high-resolution page images from the Portuguese national archives and national
library. Ask your agent:

```
Show me which additional skills are available to use at
https://github.com/joaquimrcarvalho/pha-skill-index
```

It will list what is on offer, say what each one does, and ask which you want.
Nothing is installed without your agreement, and a skill you add is never
overwritten by an update.

---

### Using the archive from another machine (remote)

You can also work with the archive **from a different computer** — add
documents, or let an agent there search what is already transcribed — while
the archive and models stay on this machine. You do this by making the
archive available over the network (an "MCP server"). Ask your agent:

```
Make the archive available to another machine:
  pha mcp --transport sse --host 0.0.0.0 --port 8010
and tell me the address this computer's network uses (e.g. 192.168.1.20).
(Optional: first run  pha set dropbox <folders>  if you want to move the
documents folder.)
```

From the other machine, an agent can then connect and, among other things,
add a document to the archive, ask how a collection is being processed, and
search what is already transcribed.

Keep the network address internal (home/office network or a VPN). The archive
is designed so the heavy AI models only ever run on **your** machine. The file
`MCP_CLIENTS.md` has the detailed setup for a technical helper.

If you would rather have the heavy *reading* done on another machine — or lend
a document out and collect the finished work later, without the two computers
needing to be connected meanwhile — see [MULTI_COMPUTER.md](MULTI_COMPUTER.md).

---

## Where the results are

For each document there is a folder under the `library/` folder, mirroring the
dropbox layout.
Each document version has a readable folder named after it and its date
(e.g. `1567-Coimbra_2026-08-22`); pages are named after their source scan
(for a folder of images) or `page-NNN` (for a PDF):

```
library/<collection>/<document>_<date>/transcription-<palaeographer>/502V.md   ← faithful transcription
library/<collection>/<document>_<date>/edited-<editor>/502V.md                 ← modernized / edited
```

Each page file starts with a small header (source file, page number,
palaeographer, editor, status) followed by the text.

---

## Giving a document its full bibliographic reference

By default a citation says only which file and page it came from:

```
DocHistMissPadPortOriente_vol04_1548-1550.pdf — doc 22, p. 437
```

That identifies the scan, not the *work*. To make citations citable in a
footnote, put a **reference file next to the document**, named after it:

```
dropbox/collections/DocHistMissPadPortOriente/
    DocHistMissPadPortOriente_vol04_1548-1550.pdf
    DocHistMissPadPortOriente_vol04_1548-1550.dc.json   ← the reference
```

(For a document that is a *folder* of images, the file goes inside the folder
and is named after the folder: `vol04/vol04.dc.json`.)

The format is **plain JSON** — write the fields you know and leave out the rest:

```json
{
  "title": "Documentação para a história das missões do padroado português do Oriente",
  "part_number": "IV",
  "creators": [{ "name": "Rego, António da Silva", "role": "editor" }],
  "place_of_publication": "Lisboa",
  "publisher": "Agência Geral das Colónias",
  "date_issued": "1950",
  "shelfmark": "BNP RES. 1234 V.",
  "repository": "Biblioteca Nacional de Portugal",
  "record_origin": "human-supplied"
}
```

Field names are forgiving: `part_number`, `partNumber` and
`dcterms:partNumber` all mean the same thing, so you can paste a record from
another tool unchanged. All the fields:

| field | meaning |
| --- | --- |
| `title`, `sub_title` | the work's title |
| `part_number`, `part_name` | the volume / part of a set |
| `creators` | list of `{"name": ..., "role": ...}` — role is optional |
| `place_of_publication`, `publisher`, `date_issued`, `edition` | the imprint |
| `repository`, `shelfmark` | where the copy is, and its shelf mark |
| `identifiers` | list of `{"value": ..., "type": ...}`, e.g. an ISBN |
| `language`, `type`, `genre`, `format`, `extent`, `rights`, `classification`, `subject` | further description |
| `is_part_of` | the containing work: `{"title": ..., "volume_number": ...}` |
| `citation` | an exact citation string to use verbatim, instead of the assembled one |
| `record_origin` | where the reference came from (see below) |

Then ask your agent to check the file and show you a citation:

```
Check the reference file beside "<document>" and tell me what pha understood
from it. Then show me how a citation of one of its pages reads now, and fix
anything I wrote wrongly.
```

**If your reference came from Zotero** (which exports an XML format meant for
machines, not people), you do not have to edit XML. Ask your agent to convert it
once, and edit the readable file from then on:

```
The reference beside "<document>" is a Zotero export in XML. Convert it to the
readable JSON form and save it beside the document, then show me the result.
Do the same for every other document that has an XML reference.
```

### BibTeX, if you prefer it

A `.bib` file works exactly the same way — put `<document>.bib` beside the
document instead. This is also the format to use when **an assistant drafted the
reference for you from the scan itself** (reading the title page), with no
Zotero involved:

```bibtex
@book{rego1950,
  title     = {Documentação para a história das missões do padroado português do Oriente},
  editor    = {Rego, António da Silva},
  volume    = {4},
  address   = {Lisboa},
  publisher = {Agência Geral das Colónias},
  year      = {1950},
  shelfmark = {BNP RES. 1234 V.},
  record_origin = {human-supplied}
}
```

`title`, `author`/`editor`/`translator`, `volume`, `address`, `publisher`,
`year`, `edition`, `language`, `pages`, `isbn`, `url`, `series`+`number` and
`keywords` are all understood; `shelfmark`, `repository`, `record_id` and
`record_origin` are additions of ours. LaTeX accents (`{\'o}`, `\c{c}`) and
UTF-8 both work, so a record pasted from anywhere reads correctly. To turn an
existing reference into BibTeX, just ask your agent to convert it.

**If an assistant drafted the reference, it must say so.** Drafting a reference
from the scan itself (reading the title page) is allowed and useful, but it must
be marked as drafted and unverified:

```
Draft a bibliographic reference for "<document>" from its title page, save it
as a BibTeX file beside the document, and mark it as drafted and unverified
(pha bib <doc> --to-bibtex --origin agent-drafted-unverified --write) so that
every citation of it carries an "unverified reference" warning until I check it.
```

That warning stays on every citation until a person checks the reference against
the book. Never remove it without checking — an invented publisher, volume or
shelf mark looks exactly like a right one. Once you have checked it, ask your
agent to mark it as confirmed by you.

**Nothing is inherited.** A document with no reference file simply keeps the
old filename citation — pha never borrows a neighbouring document's reference,
because a wrong citation is worse than a plain one. Your agent can list which
documents still have no reference.

`record_origin` says where the reference came from. A reference marked
`agent-drafted-unverified` is shown with a `[unverified reference]` warning in
every citation until a human confirms it. A reference merely *imported*
(`fetched-from-zotero-unverified`, or a `.bib` with no `record_origin` at all)
is **not** warned about in citations, because it is library data rather than a
model's guess; your agent can report which references are not yet reviewed, and
you can mark them confirmed as you check them.

---

## Reviewing and correcting the transcriptions

You can read the library files and correct them. Each page is stored twice,
and **which one you correct changes what happens next**:

- the **transcription** — the reading taken from the page image. Correcting it
  fixes a misreading at the source; the editor must then run again to use your
  corrected text.
- the **edited text** — the modernised or translated version. Correcting it
  fixes the final output, and pha then leaves it exactly as you wrote it.

**If you corrected the TRANSCRIPTION** (for example you spotted a reading
error):

1. Open the transcription page file and correct the text under the header
   (leave the header itself as it is).
2. Ask your agent:

```
I corrected the transcription of page <N> in "<document>". Import my
correction, re-run the editor for that one page so it uses my text, and update
the search index. Tell me how many pages you imported, and the result.
```

Your corrected text becomes the page's reading, and pha will never read that
page from the image again.

**If the MACHINE read a page badly** (the text is garbled or a passage was
skipped — you have not corrected it yourself), you do not have to reprocess the
whole document. Ask your agent for a second reading of that one page with a
stronger model:

```
Page <N> of "<document>" was read badly. Re-read that single page with
<model>, show me the new text next to what we had, and update the edited text
and the search index for that page.
```

Behind that, the agent re-reads only that page with the model you chose, records
which model read it, and marks the new reading so that a later full re-scan
keeps it instead of replacing it. The edited text and the search index for that
page are updated automatically — there is no extra step for you to ask for. (If
you would rather see the plan before anything is read, ask for a dry run.)
Should you later want the page to go back to the document's normal model, just
say so and the agent will release it.

Your own corrections always win: if you had already corrected that page by hand,
pha refuses to read it again until the agent lifts that correction's protection.

**If you corrected the EDITED text** (the editor's final output):

1. Open the edited page file and correct the text under the header.
2. Ask your agent:

```
I corrected the edited text of page <N> in "<document>". Import my correction
and update the search index. Tell me the result.
```

That page is then protected: neither a new reading pass nor a new editing pass
will overwrite your wording. Corrected pages are marked as *reviewed* in their
file.

Your agent imports **only the pages you actually changed**, and leaves every
other page alone. If you ever need to hand a page back to the machine — for
example before reading it again with a new method — ask the archive operator to
release it. Your text stays exactly as you wrote it; only the protection is
removed.

---

## When the disk fills up

The biggest thing an archive stores is the page images — the pictures of the
pages your agent reads. They are there so that you (or the agent) can look at
the original when a passage is in doubt. Once a document has been read, those
pictures can be kept as a smaller **reading copy**, still enough to check a page
on screen; the full detail is remade automatically if that page is ever read
again.

You do not delete anything, and you do not need to find the folder. Ask:

```
The disk is nearly full. How much space do the page images take, and how much
would be freed by keeping only the smaller reading copies? Tell me before
changing anything.
```

Your agent looks first — it changes nothing — and answers in plain language:
how much space the pictures take, how much would be freed, and how long it
would take. Then, with your go-ahead, it reduces them page by page. The
transcriptions, the edited text, your own corrections, the search index and the
original documents are not touched. If the computer sleeps or the work is
interrupted, nothing is lost: asking again continues from where it stopped. If
you would rather start with one collection, say which one.

If you only want the number, ask only that ("how much room would that free?") —
a question changes nothing.

In an archive that has an **archivist** (a dedicated agent role), your agent
hands this kind of work to it and reports back; you still just ask, in the same
words. You never type a command, and you never have to edit a request file.

---

## Troubleshooting (quick)

- **Nothing happens, or an error mentions a model** → for a **local** model,
  ask your agent to check that LM Studio is open and running. For a **remote**
  model, ask it to check that your API key was stored and is being used. Then
  ask it to test the model on a page and tell you the result.
- **"No pha archive is configured or found"** → the archive was never set up,
  or its location has been forgotten. Point your agent at the workspace folder
  you created at the beginning; it will create or reconnect the archive and
  report back.
- **The reading seems stuck** → it is probably waiting because the computer
  slept. Ask your agent to continue; the work resumes where it stopped.
- **Search returns nothing** → the reading may not be finished yet. Ask your
  agent how far it has got.
- **Windows** → everything works; only some internal paths differ, which your
  agent handles.

---

*pha is designed so that historians control the editorial choices — which
palaeographer reads, which editor transforms — while the technical work stays
in the hands of your AI assistant.*
