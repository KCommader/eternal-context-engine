<p align="center">
  <img src="assets/ece-banner.png" width="100%" style="max-width:900px; border-radius:8px;" alt="Eternal Context Engine">
</p>

# Eternal Context Engine

Long-term memory for your AI, kept on your own computer.

Your AI should not start from zero in every chat. ECE keeps what you decided, what you are building and how you like to work outside the chat, as plain Markdown files you can open in Obsidian, search and edit. Any AI that speaks MCP can read them and add to them.

In development since late 2025. The history of this repository starts with the first code, in February 2026.

- **Local.** Your notes, the index and the models stay on your machine. No account, no subscription.
- **Light.** No PyTorch. Search runs on ONNX Runtime and needs no graphics card.
- **Finds by meaning and by exact words**, and understands dates: "what did we decide last week" returns last week's notes.
- **One memory for every AI**: Claude, Cursor, Zed, Gemini CLI, Codex and others, at the same time.
- **Works in many languages**, including asking in one language and finding notes in another.

## The problem: long chats get worse

Every model does this: Claude, GPT, Gemini, Grok, Codex. As a chat grows, the model drops decisions, contradicts itself and suggests things you already ruled out. You spend more time correcting than building.

Then the chat gets too long and the provider replaces your history with a summary. The code you shared becomes "the user shared some code". The decision you made becomes "the user discussed the project". The model does not know what was cut, so it fills the gaps with guesses.

And when you open a new chat, or change to another AI, you explain everything again.

ECE keeps the real text in your vault. When a chat ends, is summarized or moves to another AI, the next one reads what you actually wrote.

## What it does

```
 Your notes (Markdown)  <-->  Obsidian: read, edit, see the graph
          |
          v
 ECE engine: indexes every note on your computer
          |
          v
 MCP server / REST API  <-->  Claude, Cursor, Zed, Gemini CLI, Codex, your scripts
```

- **You write notes, ECE reads them.** Save a file in the vault and it can be found a few seconds later.
- **The AI searches before it answers**, and gets the passage with its file and section.
- **The AI saves what matters.** Facts, preferences and decisions go to your vault, where you can read, correct or delete them.
- **Work continues where it stopped.** At the end of a session the AI writes a handoff; the next one starts from it.
- **Several AIs share one memory**, and each can also have its own private space.
- **Your old chats come with you.** Exports from Claude, ChatGPT and Gemini become notes.
- **It takes care of itself.** A nightly job clears session noise, archives old task notes, looks for broken links and checks that search works.

**What people can use it for:** long coding projects, research notes, a personal assistant that knows your preferences, a shared memory for several agents, or the search part (RAG) of your own program.

## Contents

[The problem](#the-problem-long-chats-get-worse) · [What it does](#what-it-does) · [Quick start](#quick-start) · [Connect your AI](#connect-your-ai) · [What the AI can do](#what-the-ai-can-do) · [Embedding models](#embedding-models) · [How search works](#how-search-works) · [The vault](#the-vault) · [Obsidian](#obsidian) · [Surviving compaction](#surviving-compaction) · [Memory tiers](#memory-tiers) · [Privacy and security](#privacy-and-security) · [Settings](#settings) · [Commands](#commands) · [Skills](#skills) · [Import old chats](#import-old-chats) · [REST API](#rest-api) · [Run it all the time](#run-it-all-the-time) · [How it is built](#how-it-is-built) · [Tests](#tests) · [License](#license)

## Quick start

Needs Python 3.11 or newer and about 2 GB of free disk space.

```bash
git clone https://github.com/KCommader/eternal-context-engine
cd eternal-context-engine
bash setup.sh
```

`setup.sh` creates `.venv`, installs what is needed and creates your vault files. Then:

1. Fill in `vault/Core/USER.md` (who you are), `vault/Core/SOUL.md` (how the AI should behave) and `vault/Core/COMPANY-SOUL.md` (your organization or project).
2. Start the engine:

   ```bash
   .venv/bin/python engine/omniscience.py start
   ```

   The first start downloads the embedding model (579 MB) and reads your notes. Later starts work offline.
3. Connect your AI (next section).

On Windows run `powershell -ExecutionPolicy Bypass -File setup.ps1` in place of `bash setup.sh`, and use `.venv\Scripts\python` in place of `.venv/bin/python`. Development and testing happen on Linux; Windows and Mac have not been tested yet, so please open an issue if something fails there.

## Connect your AI

```bash
.venv/bin/python engine/omniscience.py setup-ai claude-code      # or claude-desktop, cursor, zed
```

This adds one entry named `ece` to the file that program reads. Your other settings are kept, and the previous file is saved next to it as `*.before-ece`. If the file cannot be read as plain JSON it is not touched, and you get the text to paste.

| Program | File |
|---|---|
| Claude Code | `.mcp.json` in this folder. The command also prints the line that adds ECE to every project |
| Claude Desktop | `claude_desktop_config.json` in Claude's settings folder |
| Cursor | `~/.cursor/mcp.json` |
| Zed | `~/.config/zed/settings.json` |

Any other MCP client:

```json
{
  "mcpServers": {
    "ece": {
      "command": "/absolute/path/to/eternal-context-engine/.venv/bin/python",
      "args": ["/absolute/path/to/eternal-context-engine/engine/mcp_server.py"],
      "env": { "OMNI_VAULT_PATH": "/absolute/path/to/eternal-context-engine/vault" }
    }
  }
}
```

### One memory for several computers

Run ECE on a home server and let the others connect to it:

```bash
.venv/bin/python engine/omniscience.py start
.venv/bin/python engine/omniscience.py mcp-start --key a-long-random-key
```

The other computers use `http://SERVER_ADDRESS:8766/mcp` with the header `Authorization: Bearer a-long-random-key`. This prints the entry ready to paste:

```bash
OMNI_MCP_KEY=a-long-random-key .venv/bin/python engine/omniscience.py setup-ai --http SERVER_ADDRESS
```

Without a key the server only accepts connections from the same machine. The traffic is not encrypted, so outside a network you trust put a reverse proxy with HTTPS, such as Caddy, in front of port 8766.

## What the AI can do

| Tool | What it does |
|---|---|
| `search_memory` | Search the vault by meaning, words and date |
| `store` | Save a fact, preference or decision; the engine picks the memory tier |
| `read_vault_file`, `list_vault`, `verify_vault_file` | Read a note, browse notes, check that a note exists |
| `bootstrap_agent` | Load who you are, the last handoff and the current work at the start of a session |
| `record_handoff`, `update_working_set`, `pre_compaction_save` | Write down where the work stands before the chat ends or is summarized |
| `freshness_report` | Show when each core file was last updated |
| `list_skills`, `read_skill`, `resolve_skills`, `sync_skills` | Find and load the skills in your vault |
| `register_agent`, `list_agents` | Give each AI its own private space next to the shared one |
| `migrate_history` | Turn an exported chat history into notes |

## Embedding models

An embedding model turns text into numbers so that a search can match meaning, not only words. It runs on your computer; your text is never sent anywhere.

| `embedding.model` in `vault/config.yaml` | Download | Memory while searching | Speed on a laptop CPU | Best for |
|---|---|---|---|---|
| **`Qwen/Qwen3-Embedding-0.6B`** (default) | 579 MB | about 1 GB | 1 piece per second; 0.1 s per question | Best results |
| `ibm-granite/granite-embedding-97m-multilingual-r2` | 124 MB | about 410 MB | 19 per second; under 0.01 s per question | Large vaults and older computers |
| `sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2` | 128 MB | about 430 MB | 20 per second; under 0.01 s per question | The smallest first start (465 MB at its peak) |

How often the right note was among the first five results, with the complete search (meaning, words):

| | 42 direct questions | 20 questions in other words than the note | 40 rare names and codes |
|---|---|---|---|
| Qwen3 0.6B | 100% | 70% | 100% |
| Granite 97M | 100% | 50% | 100% |
| MiniLM | 95% | 45% | 100% |

Measured in December 2026 on real notes in English and Spanish, against 876 passages chosen to be easy to confuse. It is a small test: use it to compare the models with each other, not as a promise for your notes. Memory is for the whole engine with a small vault; speeds are with 4 threads of a laptop processor and passages of about 900 characters.

**Choosing.** Qwen finds more, and reading a large vault for the first time takes long: about 15 minutes for every 1,000 pieces of text (a piece is up to 1,500 characters). After that only notes that change are read again. With thousands of notes or less than 8 GB of memory, start with Granite.

**Changing.** Edit `vault/config.yaml` and restart the engine. It notices the new model, starts a new index and reads the vault again. Your notes are not modified.

**Safety.** These three models are pinned in [`engine/ready_models.py`](engine/ready_models.py): one exact version and one SHA-256 fingerprint per file. A file that does not match is deleted and never loaded. Models are data; ECE does not run code that comes with a model. `OMNI_TRUST_REMOTE_CODE=1` turns that protection off for models that demand it, and there is no reason to do so with the ones above.

**Other models.** Any [sentence-transformers](https://www.sbert.net) model works after installing PyTorch (several GB):

```bash
.venv/bin/pip install -r engine/requirements-power.txt
```

That also enables the optional [reranker and token-level search](ECE-MULTI-VECTOR-UPGRADE.md).

## How search works

1. **By meaning**: the question and your notes are compared as vectors (LanceDB, on disk).
2. **By words**: a BM25 index finds exact names, numbers and rare terms.
3. **By section title**: a heading that matches the question counts too.
4. The three lists are merged by position (reciprocal rank fusion). A match by words counts by how much of the question it covers: a note with the exact name or code comes first, and one that only shares small words does not push down a note that says the same thing in other words.
5. At most two pieces per note are returned, so one long file cannot fill the answer.
6. **Dates**: with words such as "today", "last week" or "latest" (English and Spanish), newer notes come first. The date comes from the heading, the file name or the note itself.

Each result carries its file and section, so the AI can cite where something came from. When a result shares no words with the question, it is marked as a weak match to check first.

New and edited notes are searchable a few seconds after you save them.

## The vault

```
vault/
├── Core/        who you are, how the AI behaves, the current handoff
├── Knowledge/   your notes
├── Archive/     MEMORY.md: facts and decisions the AI saved
├── Skills/      reusable instructions for any AI
├── Local/       private: left out of searches unless asked for by name
└── config.yaml  settings
```

Everything is Markdown. The index in `.lancedb/` is built from it and can be deleted at any time; the engine makes it again.

**Moving to another computer:** copy the folder without `.venv`, run `bash setup.sh` and start the engine. It also works from a USB drive.

## Obsidian

ECE works without Obsidian, and Obsidian is the best way to look at your memory. Install it from [obsidian.md](https://obsidian.md) (free) and open the `vault/` folder, not the folder of the repository.

![A note and the graph side by side in Obsidian](assets/screenshots/vault-and-graph.png)

![The whole vault as a graph, colored by folder](assets/screenshots/graph.png)

*The notes in these pictures are invented examples.*

It comes prepared:

- **Graph view** with Ctrl/Cmd+G: Core in cyan, Knowledge in green, Archive in violet, Skills in orange. The example notes are linked, so there is something to see on the first day.
- **Dark theme** with folder colors in the sidebar and styled callouts.
- **`HOME.md`** as the starting page, and **`DASHBOARD.md`**, a list of your notes that ECE writes when it starts.
- **Panels already on**: graph, backlinks, outline, properties, tags, templates and daily notes.

Link notes with double brackets (`[[Note name]]`) and the graph grows with your work. Delete the examples in `Knowledge/` when you have your own notes.

## Surviving compaction

A model can only hold a limited amount of text at once. When a chat gets close to that limit, the provider compacts it: it replaces the chat with a short summary. Details and decisions disappear and the model does not know what is missing, so it treats the summary as the whole story.

`bootstrap_agent(reason="session_start")` loads the real notes back: your Core files, the last handoff and the current work. They are the files you and your AI wrote, not a summary of a summary. `setup-ai claude-code` writes a `CLAUDE.md` that asks Claude Code to do this in every session. For other programs add this to your system prompt:

```
At the start of every session call bootstrap_agent(reason="session_start") before anything else.
At the end of meaningful work call record_handoff.
```

The state lives in `vault/Core/`:

- `SESSION_HANDOFF.md`: what was just done and what comes next
- `ACTIVE_CONTEXT.md`: the files and goals of the current work
- `FRESHNESS.md`: when each core file was last updated, so the AI knows what may be old

## Memory tiers

The AI calls `store("...")` and the engine decides where it goes, with fixed rules and no extra model:

| Tier | What goes there | File | Kept |
|---|---|---|---|
| Session noise | greetings, one-off questions | `vault/Cache/session-YYYY-MM-DD.md` | until the nightly cleanup |
| Current work | "working on", "blocked", "this week" | `vault/Archive/short/YYYY-MM-DD.md` | 30 days, then moved to `Archive/short_expired/`, where it ranks lower but can still be found |
| Preferences and decisions | "always", "never", "we decided", "from now on" | `vault/Archive/MEMORY.md` | always |

"Remember this" or "never forget" always means keep. When in doubt it keeps the note as current work.

## Privacy and security

- **Only your computer can connect.** The engine listens on `127.0.0.1` and refuses to listen on a network without a key.
- **Web pages are kept out.** A page open in your browser cannot query the engine: requests from other sites and unknown host names are refused. Allow your own with `OMNI_ALLOWED_ORIGINS` and `OMNI_ALLOWED_HOSTS`.
- **Private folders.** Notes in `vault/Local/` are left out of searches unless that space is asked for by name. Add more under `privacy.private_namespaces`. This is a filter, not a password: an AI with access to your files can still open them.
- **What the AI reads goes to its provider.** If you use a cloud AI, the search results it receives are sent to that company like the rest of the chat. For notes that must never leave, use a local model.
- **Guard rails for writing**: an exact repeat is not saved twice, and a corrected fact is always saved. The REST API accepts at most 30 saves per minute from each source.
- **Separate keys** for reading, writing and administration if you want them (see [REST API](#rest-api)).
- `.gitignore` leaves out your notes, index, models and logs, so they do not end up in a public copy of this repository by accident.

## Settings

`vault/config.yaml` holds the settings, with comments. Environment variables (`OMNI_*`) win over the file.

| Setting | Default | Meaning |
|---|---|---|
| `embedding.model` | `Qwen/Qwen3-Embedding-0.6B` | see [Embedding models](#embedding-models) |
| `search.mode` | `balanced` | `strict` returns only close matches, `exploratory` returns more |
| `search.bm25_enabled` | `true` | search by exact words |
| `search.rerank_enabled` | `false` | a second model re-reads the best results; needs PyTorch |
| `chunking.max_chars` | `1500` | size of the pieces notes are split into |
| `memory.classifier_mode` | `regex` | `llm` or `hybrid` use a local model through Ollama |
| `privacy.private_namespaces` | `local_only` | spaces left out of searches |
| `OMP_NUM_THREADS` (environment) | `4` | processor threads the model may use |

## Commands

All start with `.venv/bin/python engine/omniscience.py`:

| Command | What it does |
|---|---|
| `start`, `stop`, `status`, `logs` | run and watch the engine |
| `doctor` | check the installation, including a real save and search |
| `reindex` | read the whole vault again |
| `setup-ai` | connect an AI program |
| `mcp-start`, `mcp-stop`, `mcp-status` | share the memory with other computers |
| `sentinel-start`, `sentinel-stop`, `sentinel-status` | restart the engine if it stops answering |
| `sync-skills` | copy the vault's skills to each AI program |
| `import-history` | turn exported chats into notes |
| `backup` | save the vault and index to one file |

## Skills

A skill is a Markdown file in `vault/Skills/` with instructions an AI loads when it needs them:

```markdown
---
type: skill
trigger: release-checklist
description: Steps to publish a new version. Use before every release.
targets: [claude, gemini, codex]
---

1. Run the tests.
2. Update the version number.
```

`sync-skills` copies them to the folder each program reads (`--dry-run` shows what it would do, `--runtime claude` limits it to one). Edit them in the vault, not in the copies.

## Import old chats

Export your data from Claude, ChatGPT or Gemini (Google Takeout), then:

```bash
.venv/bin/python engine/omniscience.py import-history ~/Downloads/conversations.json --provider claude --dry-run
```

Remove `--dry-run` to write the notes. Providers: `claude`, `gpt`, `gemini`. Very short chats are left out.

## REST API

For scripts and bots, on `http://127.0.0.1:8765`:

```bash
curl -X POST http://127.0.0.1:8765/search \
  -H "Content-Type: application/json" \
  -d '{"query": "database decision", "k": 5}'

curl -X POST http://127.0.0.1:8765/capture \
  -H "Content-Type: application/json" \
  -d '{"text": "We use Python for data pipelines"}'
```

| Endpoint | Method | What it does |
|---|---|---|
| `/health` | GET | state, number of notes, model in use |
| `/search` | POST | search; optional `namespaces`, `k` and `mode` |
| `/search/grounded` | POST | search that also says whether the evidence is enough to answer |
| `/capture` | POST | save a note |
| `/vault/graph` | GET | notes and links as graph data |
| `/admin/reindex`, `/admin/cleanup` | POST | update the index; tidy up |

Keys are optional on your own machine. Set `OMNI_API_KEY` for one key, or `OMNI_API_KEYS_READ`, `OMNI_API_KEYS_WRITE` and `OMNI_API_KEYS_ADMIN` for separate ones, and send `Authorization: Bearer <key>`.

## Run it all the time

On Linux with systemd, without root:

```bash
bash setup.sh --install-service            # start at every login, restart if it fails
bash engine/install_nightly_timer.sh       # nightly check and cleanup
```

The nightly job checks that saving and searching work, empties `vault/Cache/`, moves notes in `Archive/short/` older than 30 days to `Archive/short_expired/`, lists broken links, updates `FRESHNESS.md`, compacts the index and writes its log to `.omniscience/nightly.log`.

## How it is built

| File | Job |
|---|---|
| `engine/engine.py` | watches the vault, keeps the index, answers searches |
| `engine/ready_models.py`, `light_model.py`, `light_tokenizer.py` | run the embedding model without PyTorch |
| `engine/time_sense.py` | dates in questions and notes |
| `engine/local_guard.py` | keeps web pages out |
| `engine/mcp_server.py` | connects AI programs (MCP over stdio or HTTP) |
| `engine/omniscience.py` | the command line |
| `engine/memory_classifier.py`, `memory_files.py` | memory tiers |
| `engine/context_state.py` | handoff and current work |
| `engine/skill_adapter.py` | skills for each AI program |
| `engine/history_ingester.py` | imports old chats |
| `engine/nightly_maintenance.py`, `link_check.py`, `sentinel.py` | upkeep |

Python does the coordination; the heavy work runs in compiled code (LanceDB in Rust, ONNX Runtime in C++).

**Design decisions**

- **Markdown is the source of truth.** The index is only a copy for searching. If ECE disappeared tomorrow, you would still have your notes.
- **The AI does not choose the memory tier.** Fixed rules do, so the memory stays tidy with any model.
- **No lock-in.** Change the AI, the embedding model or the computer and keep the same vault.
- **Two ways to connect.** On the same computer the AI starts the MCP server itself; over the network one server serves every machine.

## Tests

```bash
.venv/bin/pip install -r tests/requirements-test.txt
.venv/bin/python -m pytest tests
```

They use a temporary vault and never touch your notes. The first run downloads the small MiniLM model.

## License

Dual license, see [LICENSE](LICENSE): AGPL-3.0 for free use (if you change it or offer it as a service, you publish your changes), or a commercial license for closed products. [Open an issue](https://github.com/KCommader/eternal-context-engine/issues) to ask for one.

Contributions are welcome: [CONTRIBUTING.md](CONTRIBUTING.md). By sending one you assign its copyright to KCommander, which is what makes the dual license possible. Copyright © 2026 KCommander.
