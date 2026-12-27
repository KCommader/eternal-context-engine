<p align="center">
  <img src="assets/ece-banner.png" width="100%" style="max-width:900px; border-radius:8px;" alt="Eternal Context Engine">
</p>

<div align="center">

# Eternal Context Engine (ECE)

### Eternal memory for any AI. Local, private, portable.

[![Python](https://img.shields.io/badge/Python-3.11%2B-blue?style=flat-square&logo=python)](https://python.org)
[![MCP](https://img.shields.io/badge/MCP-stdio%20%2B%20HTTP-purple?style=flat-square)](https://modelcontextprotocol.io)
[![LanceDB](https://img.shields.io/badge/Vector%20DB-LanceDB-orange?style=flat-square)](https://lancedb.com)
[![Obsidian](https://img.shields.io/badge/Vault-Obsidian%20ready-7C3AED?style=flat-square&logo=obsidian)](https://obsidian.md)
[![License](https://img.shields.io/badge/License-AGPL%20v3%20%2F%20Commercial-blue?style=flat-square)](LICENSE)

</div>

Your AI shouldn't start from scratch every session. And the longer you talk to it, the more it forgets, contradicts itself and hallucinates.

**ECE fixes the memory part.** It gives your AI a permanent, searchable long-term memory, stored on your computer as plain Markdown files that you can read and edit.

**Works with** Claude Code, Claude Desktop, Cursor, Zed, Gemini CLI, Codex, or any AI that speaks MCP.

> No cloud. No subscription. No lock-in. Your context lives on your machine, or on a USB drive.

---

## The problem: the longer the conversation, the worse the AI gets

Every AI has this problem: Claude, GPT, Gemini, Grok, Codex, all of them. The longer a conversation runs, the more the model degrades. It forgets decisions. It contradicts itself. It loses track of your architecture, your constraints, what you already ruled out. You spend more time correcting than building.

Then the conversation gets too long and the provider **compacts** it: your history is replaced with a summary. The code you shared becomes "user shared some code". The architecture you locked in becomes "user discussed project structure". The AI doesn't know what was lost, so it fills the gaps with guesses.

And when you open a new chat, or switch to another AI, you explain everything again.

## The solution: keep the context outside the conversation

With ECE, your context lives in **your vault**, a folder of notes on your computer, and not in the chat. The AI looks things up there while it works, writes down what matters, and leaves a handoff for the next session. The chat can end, be summarized or move to another AI, and the memory is still there.

## How ECE solves it

| The problem | What ECE does |
|---|---|
| **The AI forgets what you decided** | It saves decisions, preferences and facts in your vault (`store`) and searches them before answering (`search_memory`) |
| **It fills the gaps with guesses** | Each result comes with the note and section it was taken from, and weak matches are marked, so the AI has something real to stand on |
| **Compaction erases the details** | The original notes are outside the chat. After a compaction the AI reads them again (`bootstrap_agent`) |
| **Every new chat starts from zero** | The last session leaves a handoff: what was done, what comes next, what is still open (`record_handoff`) |
| **Each AI has its own memory, or none** | Claude, Gemini, Codex and the rest read and write the same vault |
| **Your history sits on a provider's servers** | Notes, index and search models stay on your machine |

ECE can't make a model smarter, and a model can still make mistakes. What it does is give it the facts you wrote down, so that it doesn't have to guess.

### Why "Eternal Context Engine"?

- **Context** is everything the AI knows while it answers you: who you are, what you are building, what you already decided. Normally it lives inside the chat.
- **Eternal**, because here it does not end with the chat. It outlives the session, the summary, the model and the computer.
- **Engine**, because it is not only a folder of notes. A program runs in the background, indexes every note, finds the right one and hands it to the AI.

In development since late 2025. The history of this repository starts with the first code, in February 2026.

---

## What it does

```
 Your notes (Markdown)  <-->  the ECE screen, or Obsidian: see, ask, correct
          |
          v
 ECE engine: indexes every note on your computer (LanceDB + BM25)
          |
          v
 MCP server / REST API  <-->  any AI on your machine or your network
          |
          v
 The AI remembers you. Every session. On every machine.
```

- **It has its own window.** See what your AIs know, ask it questions, and correct or forget anything. Obsidian works too, if you prefer it.
- **Write notes in Markdown.** The engine indexes them by itself, a few seconds after you save.
- **The AI searches your vault** and gets the passage it needs, with its file and section.
- **The AI saves what matters.** Facts, preferences and decisions go to your vault, where you can read, correct or delete them.
- **It finds things by meaning and by exact words**, and understands dates: "what did we decide last week" puts last week's notes first. You can ask in one language and find notes in another.
- **Several AIs, one memory.** Claude, Gemini and Codex can work from the same vault at the same time, each with its own private space too.
- **It is light.** No PyTorch and no graphics card needed. Search runs on ONNX Runtime.
- **Your old chats come with you.** Exports from Claude, ChatGPT and Gemini become notes.
- **It takes care of itself.** An optional nightly job clears session noise, archives old task notes and checks that search works.

**Use it for** long coding projects, research, a personal assistant that knows your preferences, a shared memory for several agents, or as the search part (RAG) of your own program.

---

## Contents

**Start:** [Quick start](#quick-start) · [The ECE screen](#the-ece-screen) · [Using ECE day to day](#using-ece-day-to-day) · [Commands](#commands) · [Connect your AI](#connect-your-ai) · [Which embedding model to use](#embedding-models) · [Obsidian](#obsidian)

**Understand:** [Surviving compaction](#surviving-compaction) · [The vault](#the-vault) · [Memory tiers](#memory-tiers) · [How search works](#how-search-works) · [Privacy and security](#privacy-and-security) · [How it is built](#how-it-is-built)

**Look up:** [What the AI can do](#what-the-ai-can-do) · [Settings](#settings) · [Skills](#skills) · [Import old chats](#import-old-chats) · [REST API](#rest-api) · [Run it all the time](#run-it-all-the-time) · [Moving to a new computer](#moving-to-a-new-computer) · [Tests](#tests) · [License](#license)

## Quick start

Needs Python 3.11 or newer and about 2 GB of free disk space.

```bash
git clone https://github.com/KCommader/eternal-context-engine
cd eternal-context-engine
bash setup.sh
```

`setup.sh` creates `.venv`, installs what is needed, creates your vault files and adds the ECE icon to your programs. Then:

1. Fill in `vault/Core/USER.md` (who you are), `vault/Core/SOUL.md` (how the AI should behave) and `vault/Core/COMPANY-SOUL.md` (your organization or project).
2. Open ECE with its icon, or from the terminal:

   ```bash
   .venv/bin/python engine/omniscience.py app      # starts the engine and opens the window
   .venv/bin/python engine/omniscience.py start    # only the engine, without a window
   ```

   The first start downloads the embedding model (579 MB) and reads your notes. Later starts work offline.
3. Connect your AI. For Claude Code:

   ```bash
   .venv/bin/python engine/omniscience.py setup-ai claude-code
   ```

   For the others, see [Connect your AI](#connect-your-ai).

On Windows run `powershell -ExecutionPolicy Bypass -File setup.ps1` in place of `bash setup.sh`, and use `.venv\Scripts\python` in place of `.venv/bin/python`. Development and testing happen on Linux; Windows and Mac have not been tested yet, so please open an issue if something fails there.

## The ECE screen

ECE has its own window. Open it with the **ECE icon**, next to your other programs, or with `omniscience.py app`. There is nothing else to install.

![The ECE screen: a map of the memory, with the newest notes near the center](assets/screenshots/screen.png)

**The map is time.** In the center is what every AI loads first: who you are, how the AI should behave, the project. The farther a note is from the center, the longer it has gone unused. Green is notes, violet is decisions and facts, amber is skills. In a large vault the map shows the most recent notes and some from each age; **All notes** lists every one.

**Ask it something** and the notes that answer light up and come forward, with who saved them and when. It is the same search your AIs use, so you see what they would find.

![A question, and the three notes that answer it](assets/screenshots/screen-ask.png)

| On the screen | What it does |
|---|---|
| **Ask** | Searches your memory by meaning and by exact words |
| **remember …** in the same box | Saves a fact for good, in your name |
| **Where you left off** | The last handoff and its next steps. Tick a step and every AI sees it as done |
| **Continue in any AI** | Copies the sentence that makes a connected AI pick up from there |
| **What your AIs learned** | What was saved, by which AI and when. **Correct** it or **Forget** it |
| **Watch it grow** | Replays your memory from the first day |
| **Top right** | The AIs that use this memory. Green means in the last 15 minutes |
| **Open in Obsidian** | Opens that note there, if you use it |

**You cannot lose a note by accident.** Everything you correct or forget is first copied to `.omniscience/trash`, and the message at the bottom has an Undo button. That copy stays until you delete it, so empty the folder yourself when something has to be gone completely.

**It opens even when the engine is off.** The icon looks for the engine, starts it if needed and shows a waiting page meanwhile. If it cannot start, that page says why. If the engine stops while the window is open, the window says so and comes back by itself.

The screen changes the same Markdown files Obsidian and your AIs use. It loads nothing from the internet. Notes in `vault/Local/` are not shown, and a folder that is only linked into the vault can be read but not changed.

### On your phone

The memory stays on your computer and the phone opens the same screen from there. The computer has to be on.

1. On the computer, stop the engine and start it with a key of your choice, open to your network:

   ```bash
   .venv/bin/python engine/omniscience.py stop
   OMNI_API_KEY=a-long-key .venv/bin/python engine/omniscience.py start --host 0.0.0.0
   ```

2. On the phone, open `http://ADDRESS-OF-THE-COMPUTER:8765/app` and type the key once. Add it to the home screen from the menu of the browser.
3. AI programs on the computer now need the key too: set the same `OMNI_API_KEY` in their ECE entry.

The connection is not encrypted by itself. Use it on a network you trust; away from home, use a private network such as Tailscale or WireGuard, and never open the port to the internet.

## Using ECE day to day

Once your AI is connected you talk to it as always. You don't type these commands: the AI calls them. You can also ask for them in plain words.

**1. Start: the AI loads your context.** At the beginning of a session it calls

```
bootstrap_agent(agent="claude", reason="session_start")
```

and gets a map of what to read first: your Core files, the current work, the last handoff and its next actions, and which files may be out of date. With Claude Code this is automatic after `setup-ai claude-code`. In other programs, add the lines in [Surviving compaction](#surviving-compaction) to your system prompt, or say *"load my context from ECE"*.

**2. Work: it searches and saves.**

| You say | The AI calls |
|---|---|
| "What did we decide about the database last week?" | `search_memory` |
| "Remember that I prefer Python for data pipelines" | `store`, and it is kept for good |
| "This week we are only working on the login page" | `update_working_set` or `store` |

**3. Finish: it leaves a handoff.** Say *"record a handoff"* before you close, and the AI writes down where things stand:

```
record_handoff(
  summary="Login page works. Password reset is half done.",
  next_actions=["Finish the reset email", "Test it on a phone"],
  changed_files=["app/login.py", "app/reset.py"],
  open_questions=["How long should a reset link last?"]
)
```

That becomes `vault/Core/SESSION_HANDOFF.md`, a note you can open and correct. The next session starts from it, tomorrow or on another computer that uses the same vault, **even if it is a different AI**.

**4. Very long chat?** Say *"save your context before it compacts"*. The AI calls `pre_compaction_save`, which adds a dated snapshot to its own file in `vault/Agents/` and never erases the earlier ones.

## Commands

ECE is an engine, not only a folder of notes, and this is how you drive it. Every command has the same form:

```bash
.venv/bin/python engine/omniscience.py COMMAND
```

Run them from the `eternal-context-engine` folder (on Windows, `.venv\Scripts\python engine\omniscience.py COMMAND`). To type less on Linux or Mac, make a short name for it, from that same folder:

```bash
echo "alias ece='$PWD/.venv/bin/python $PWD/engine/omniscience.py'" >> ~/.bashrc    # on Mac: ~/.zshrc
```

Open a new terminal, and `ece status` does the same as the long version. Add `--help` to any command to see all its options.

**The five you will use most**

| When | Command |
|---|---|
| You want to see your memory | `app`, or the icon |
| You turned the computer on | `start` |
| You want to know if it is working | `status` |
| Something looks wrong | `doctor`, then `logs` |
| Before a big change | `backup` |

### The engine

| Command | What it does | When to use it |
|---|---|---|
| `app` | Opens the ECE window, and starts the engine first if it is off | Any time. The icon does the same |
| `install-app`, `uninstall-app` | Adds or removes the ECE icon | If you moved the folder, or do not want the icon |
| `start` | Starts the engine in the background. It reads new and changed notes and then watches the vault | After turning the computer on, unless you [installed the service](#run-it-all-the-time) |
| `start --foreground` | The same, attached to the terminal | To watch what it does. Ctrl+C stops it |
| `status` | Shows whether it is running and how many notes it has | To check that it is alive |
| `logs` | Shows the last lines of the log. `--lines 200` shows more | To see what it is doing or why it failed |
| `doctor` | Checks the installation, including a real save and a real search | First thing when something does not work |
| `reindex` | Reads the whole vault again. The engine must be running | If searches miss notes that exist. Normally you never need it: edited notes and a new model are noticed on their own |
| `stop` | Stops the engine. Your notes are not touched | Before changing the settings, or to free the memory |

### Connecting AIs

| Command | What it does | When to use it |
|---|---|---|
| `setup-ai claude-code` | Connects that program to your memory. Also `claude-desktop`, `cursor` and `zed` | Once for each AI program, and again if you move the folder |
| `setup-ai --http ADDRESS` | Prints the entry for another computer | When the memory lives on a home server |
| `mcp-start --key KEY` | Shares the memory on your network, on port 8766 | On the computer that keeps the vault |
| `mcp-status`, `mcp-stop` | Shows or stops that sharing | |

### Skills and old chats

| Command | What it does | When to use it |
|---|---|---|
| `sync-skills` | Copies the skills in your vault to each AI program | After you add or edit a skill |
| `sync-skills --list` | Lists the skills in the vault | |
| `sync-skills --dry-run` | Shows what would be copied, without doing it | Before the first time |
| `sync-skills --reverse` | Brings into the vault the skills you wrote in other programs | When you start with ECE and already have skills |
| `import-history FILE --provider claude` | Turns an exported chat history into notes. Also `gpt` and `gemini` | To bring your past with you. Add `--dry-run` first to see the result, or `--limit 10` to try a few |

### Safety net

| Command | What it does | When to use it |
|---|---|---|
| `backup` | Saves the vault and the index to one file in `.omniscience/backups/` | Before a big change, or every so often |
| `backup --output FOLDER` | The same, in the folder you choose | To keep the copy on another disk |
| `sentinel-start` | Starts a small watcher that restarts the engine if it stops answering | When the engine runs for days without you looking |
| `sentinel-status`, `sentinel-stop` | Shows or stops the watcher | |

### A first day, from start to finish

```bash
.venv/bin/python engine/omniscience.py start                   # start the memory
.venv/bin/python engine/omniscience.py doctor                  # everything in order?
.venv/bin/python engine/omniscience.py setup-ai claude-code    # connect your AI
.venv/bin/python engine/omniscience.py status                  # how many notes it knows
.venv/bin/python engine/omniscience.py backup                  # a copy, just in case
```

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

## Embedding models

**What they are.** An embedding model is a small neural network that turns text into a list of numbers (a vector) that stands for its meaning. ECE does this with every piece of your notes. When you search, your question becomes a vector too, and the engine finds the notes whose vectors are closest. That is how "what did we choose for storage" can find a note that only says "we are going with PostgreSQL".

The better the vectors, the better the results, so this is the most important choice in the whole configuration. All of them run **100% on your computer**: no API key, no cloud call, and your text is never sent anywhere.

**The three models ECE is ready for.** Set `embedding.model` in `vault/config.yaml`:

| Model | Download | Vector size | Memory while searching | Speed on a laptop CPU | Best for |
|---|---|---|---|---|---|
| **`Qwen/Qwen3-Embedding-0.6B`** (default) | 579 MB | 1024 | about 1 GB | 1 piece per second; 0.1 s per question | Best results |
| `ibm-granite/granite-embedding-97m-multilingual-r2` | 124 MB | 384 | about 410 MB | 19 per second; under 0.01 s per question | Large vaults and older computers |
| `sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2` | 128 MB | 384 | about 430 MB | 20 per second; under 0.01 s per question | The smallest first start (465 MB at its peak) |

**How well they find things.** How often the right note was among the first five results, with the complete search (meaning and words):

| | 42 direct questions | 20 questions in other words than the note | 40 rare names and codes |
|---|---|---|---|
| Qwen3 0.6B | 100% | 70% | 100% |
| Granite 97M | 100% | 50% | 100% |
| MiniLM | 95% | 45% | 100% |

Measured in December 2026 on real notes in English and Spanish, against 876 passages chosen to be easy to confuse. It is a small test: use it to compare the models with each other, not as a promise for your notes. Memory is for the whole engine with a small vault; speeds are with 4 threads of a laptop processor and passages of about 900 characters.

**Which one should I use?** Start with the memory (RAM) of your computer and the size of your vault:

| Your computer and your notes | Use | Why |
|---|---|---|
| Less than 8 GB of memory | **Granite 97M** | The whole engine stays around 410 MB, so the rest of your programs keep their space |
| 8 GB or more, a normal vault | **Qwen3 0.6B** | About 1 GB while searching, and the best results of the three |
| Any computer, thousands of notes | **Granite 97M** | 1,000 pieces of text are read in about 1 minute. With Qwen it is about 15 |
| The first start runs out of memory | **MiniLM** | The lowest peak while it starts: 465 MB |
| A strong computer: 6 or more processor threads, 8 GB or more, and several GB of disk to spare | **Qwen3 0.6B**, and try the [two extra steps](#embedding-models-for-strong-computers) | They re-order the best results. Compare them with your own questions |

This is about the model that **searches** your notes. The AI you talk to (Claude, Gemini, a local model) is a separate choice: any of them works with any of these three. If that AI also runs on your computer, it needs its own memory on top of these numbers.

More about each one:

- **Qwen3 0.6B** finds more when you ask in other words than the note uses. It is also told that your question is a question, which helps it match questions with answers. The price is the first read: about 15 minutes for every 1,000 pieces of text (a piece is up to 1,500 characters). After that only notes that change are read again.
- **Granite 97M** reads about 19 times faster and uses less than half the memory. Start here with thousands of notes, or with less than 8 GB of memory.
- **MiniLM** is an older, proven model with a slightly lighter first start. The tests use it.

**Changing the model.** Edit that line in `vault/config.yaml` and restart the engine:

```bash
.venv/bin/python engine/omniscience.py stop
.venv/bin/python engine/omniscience.py start
```

It notices the new model, starts a new index and reads the vault again. Your notes are not modified.

**Why no PyTorch.** PyTorch takes several GB, too much just to run a small model. ECE runs the three models with ONNX Runtime and the `tokenizers` library, in compressed (quantized) versions.

**Safety.** The three models are pinned in [`engine/ready_models.py`](engine/ready_models.py): one exact version and one SHA-256 fingerprint per file. A file that does not match is deleted and never loaded. Models are data; ECE does not run code that comes with a model. `OMNI_TRUST_REMOTE_CODE=1` turns that protection off for models that demand it, and there is no reason to do so with the ones above.

**Other models.** Any [sentence-transformers](https://www.sbert.net) model works after installing PyTorch (several GB):

```bash
.venv/bin/pip install -r engine/requirements-power.txt
```

<a id="embedding-models-for-strong-computers"></a>
**For strong computers.** The same install enables two extra steps that re-order the best results: a **reranker**, a second model that reads the question next to each result, and **token-level search** (MaxSim, as in ColBERT), which compares word by word instead of one vector per piece. Both cost memory and time. See [how to turn them on](ECE-MULTI-VECTOR-UPGRADE.md).

## Obsidian

You have two ways to see your memory, and you can use both at once because they open the same files. [The ECE screen](#the-ece-screen) is for asking, correcting and seeing what your AIs know. Obsidian is for writing: a full editor, with its graph and plugins. Install it from [obsidian.md](https://obsidian.md) (free) and open the `vault/` folder, not the folder of the repository.

**This is how it looks when you open it:**

![The start page in Obsidian: folders in color, cards and the graph of the notes](assets/screenshots/home.png)

*`HOME.md`, the start page, next to the graph.*

![A project note next to the graph](assets/screenshots/vault-and-graph.png)

*A project note with its links. Every link you write is a line in the graph.*

![The whole vault as a graph, colored by folder](assets/screenshots/graph.png)

*The whole vault as a graph. The notes in these pictures are invented examples.*

The look is part of the repository and is already turned on, there is no theme to install:

- **One color per folder**, the same in the sidebar and in the graph: Core in cyan, Knowledge in green, Archive in violet, Skills in amber.
- **`HOME.md`**, a start page with a card for each part of the memory, linked to the files behind it.
- **Cards for your own notes.** Write `> [!memory] Title` and the text below it. The types are `identity`, `memory`, `session`, `cache`, `knowledge`, `skills` and `engine`, besides the ones Obsidian already has.
- **Graph view** with Ctrl/Cmd+G. The example notes are linked, so there is something to see on the first day.
- **`DASHBOARD.md`**, a list of your notes that ECE writes when it starts.
- **Panels already on**: graph, backlinks, outline, properties, tags, templates and daily notes.

The whole style is one file, `vault/.obsidian/snippets/ece.css`. It loads nothing from the internet. To change a color, edit it there; to turn the style off, go to Settings → Appearance → CSS snippets.

Link notes with double brackets (`[[Note name]]`) and the graph grows with your work. Delete the examples in `Knowledge/` when you have your own notes.

## Surviving compaction

**What compaction actually is.** Every AI runs on a context window: a hard limit on how much text the model can hold at once. When a long conversation gets close to that limit there is no more room, so the program replaces your history with a summary.

The AI works from that summary as if it were the full picture. That is why it suddenly contradicts decisions you made earlier, suggests what you already ruled out, or acts like it is meeting your project for the first time. It isn't malfunctioning. It no longer has access to what you said.

**What ECE does about it.** It gives the AI a source of truth outside the conversation:

```
bootstrap_agent(agent="claude", reason="compact_recovery")
```

The AI is pointed to your Core files, the last handoff and the current work, and reads them again. Not a summary of a summary: the actual files.

`setup-ai claude-code` writes a `CLAUDE.md` that asks Claude Code to do this in every session. For other programs add this to your system prompt:

```
At the start of every session call bootstrap_agent(agent="your AI's name", reason="session_start") before anything else.
At the end of meaningful work call record_handoff.
```

The state lives in `vault/Core/`:

- `SESSION_HANDOFF.md`: what was just done and what comes next
- `ACTIVE_CONTEXT.md`: the files and goals of the current work
- `FRESHNESS.md`: when each core file was last updated, so the AI knows what may be old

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

The three Core files are the foundation: `USER.md` says who you are, `SOUL.md` how the AI should behave and `COMPANY-SOUL.md` what your project or organization is about. Fill them in once and every session starts with them.

## Memory tiers

Not everything deserves to be remembered forever. ECE sorts what the AI saves into three tiers, and you never classify anything by hand:

| Tier | What goes there | File | Kept |
|---|---|---|---|
| **Session noise** | greetings, one-off questions | `vault/Cache/session-YYYY-MM-DD.md` | until the nightly cleanup |
| **Current work** | active tasks, project state, work in progress | `vault/Archive/short/YYYY-MM-DD.md` | 30 days, then moved to `Archive/short_expired/`, where it ranks lower but can still be found |
| **Long term** | preferences, decisions, who you are, rules | `vault/Archive/MEMORY.md` | always |

**How it decides** (`engine/memory_classifier.py`). Fixed rules read the text. No extra model is involved, so it is instant and works the same with any AI:

- **Some words always mean keep**: "remember this", "never forget", "important", "permanent".
- **Long term**: "always", "never", "prefer", "we decided", "from now on", "tech stack".
- **Current work**: "working on", "next step", "blocked", "pending", "this week", "for now".
- **Session noise**: greetings, "just checking", "show me", "right now". Only for short remarks: a text of more than 12 words is never treated as noise.
- **When nothing matches, it is kept as current work.** Better to keep than to lose.

The AI calls `store("...")` and the engine does the rest. That is the whole interface. If you want a model to decide instead, set `memory.classifier_mode` to `llm` or `hybrid` (needs [Ollama](https://ollama.com), also local).

## How search works

1. **By meaning**: the question and your notes are compared as vectors (LanceDB, on disk).
2. **By words**: a BM25 index finds exact names, numbers and rare terms.
3. **By section title**: a heading that matches the question counts too.
4. The three lists are merged by position (reciprocal rank fusion). A match by words counts by how much of the question it covers: a note with the exact name or code comes first, and one that only shares small words does not push down a note that says the same thing in other words.
5. At most two pieces per note are returned, so one long file cannot fill the answer.
6. **Dates**: with words such as "today", "last week" or "latest" (English and Spanish), newer notes come first. The date comes from the heading, the file name or the note itself.

Each result carries its file and section, so the AI can cite where something came from. When a result shares no words with the question, it is marked as a weak match to check first.

New and edited notes are searchable a few seconds after you save them.

## Privacy and security

- **Only your computer can connect.** The engine listens on `127.0.0.1` and refuses to listen on a network without a key.
- **The screen follows the same rules.** Notes are shown as text and can never run as code, and only files inside the vault can be changed.
- **Web pages are kept out.** A page open in your browser cannot query the engine: requests from other sites and unknown host names are refused. Allow your own with `OMNI_ALLOWED_ORIGINS` and `OMNI_ALLOWED_HOSTS`.
- **Private folders.** Notes in `vault/Local/` are left out of searches unless that space is asked for by name. Add more under `privacy.private_namespaces`. This is a filter, not a password: an AI with access to your files can still open them.
- **What the AI reads goes to its provider.** If you use a cloud AI, the search results it receives are sent to that company like the rest of the chat. For notes that must never leave, use a local model.
- **Guard rails for writing**: an exact repeat is not saved twice, and a corrected fact is always saved. The REST API accepts at most 30 saves per minute from each source.
- **Separate keys** for reading, writing and administration if you want them (see [REST API](#rest-api)).
- `.gitignore` leaves out your notes, index, models and logs, so they do not end up in a public copy of this repository by accident.

## How it is built

| File | What it does | Why it exists |
|---|---|---|
| `vault/` | Your notes, in Markdown | You can read, edit and keep them without ECE |
| `engine/engine.py` | Watches the vault, keeps the index, answers searches | One process for the index and the API |
| `engine/ready_models.py`, `light_model.py`, `light_tokenizer.py` | Download, check and run the embedding model | Good search without PyTorch |
| `engine/time_sense.py` | Reads dates in questions and notes | "Last week" has to mean last week |
| `engine/mcp_server.py` | Connects AI programs (MCP over stdio or HTTP) | One connection that every AI understands |
| `engine/context_state.py` | Handoff, current work and freshness | Surviving compaction |
| `engine/memory_classifier.py`, `memory_files.py` | Choose and write the memory tier | The memory stays tidy with any AI |
| `engine/screen.py`, `engine/app/` | The ECE screen and what it can do | You should have the last word on what the AIs know |
| `engine/app_window.py` | The icon and the window | Opening your memory should not need a terminal |
| `engine/local_guard.py` | Refuses requests from web pages | Your browser should not be a way in |
| `engine/omniscience.py` | The command line | Start, stop, check and connect from one place |
| `engine/config.py` | Reads `vault/config.yaml` | Settings a person can read |
| `engine/skill_adapter.py` | Copies skills to each AI program | Write once, use everywhere |
| `engine/history_ingester.py` | Imports old chats | Your past work counts too |
| `engine/nightly_maintenance.py`, `link_check.py` | Cleanup, broken links, health check | Memory that does not fill up with noise |
| `engine/sentinel.py` | Restarts the engine if it stops answering | Memory that is there when you need it |
| `.lancedb/` | The search index | Made from your notes; can be deleted and made again |

Python does the coordination; the heavy work runs in compiled code (LanceDB in Rust, ONNX Runtime in C++).

**Design decisions**

- **Markdown is the source of truth.** The index is only a copy for searching. If ECE disappeared tomorrow, you would still have your notes.
- **The AI does not choose the memory tier.** Fixed rules do, so the memory stays tidy with any model.
- **No lock-in.** Change the AI, the embedding model or the computer and keep the same vault.
- **Two ways to connect.** On the same computer the AI starts the MCP server itself; over the network one server serves every machine.
- **Closed by default.** The engine only listens on your own computer until you give it a key.

## What the AI can do

| Tool | What it does |
|---|---|
| `search_memory` | Search the vault by meaning, words and date |
| `store` | Save a fact, preference or decision; the engine picks the memory tier |
| `read_vault_file`, `list_vault`, `verify_vault_file` | Read a note, browse notes, mark a note as checked and up to date |
| `bootstrap_agent` | Load who you are, the last handoff and the current work at the start of a session |
| `record_handoff`, `update_working_set`, `pre_compaction_save` | Write down where the work stands before the chat ends or is summarized |
| `freshness_report` | Show when each core file was last updated |
| `list_skills`, `read_skill`, `resolve_skills`, `sync_skills` | Find and load the skills in your vault |
| `register_agent`, `list_agents` | Give each AI its own private space next to the shared one |
| `migrate_history` | Turn an exported chat history into notes |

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

## Skills

A skill is a set of instructions for a task you repeat: how you publish a release, how you like your reports, how you review code. Write it once in `vault/Skills/` and every AI can use it:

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

There are two ways to use them:

- **Through MCP.** The AI finds the right one for the task (`resolve_skills`) and loads it (`read_skill`). Nothing to copy.
- **In each program's own format.** `sync-skills` copies them to the folder each program reads:

```
vault/Skills/   →   ~/.claude/skills/    Claude Code
                →   ~/.gemini/skills/    Gemini CLI
                →   ~/.codex/skills/     Codex
                →   ~/.agents/skills/    shared by several agent tools
```

```bash
.venv/bin/python engine/omniscience.py sync-skills                    # all of them
.venv/bin/python engine/omniscience.py sync-skills --runtime claude   # only one program
.venv/bin/python engine/omniscience.py sync-skills --reverse          # bring in skills you wrote elsewhere
```

The vault is the source: edit skills there, not in the copies.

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
| `/app` | GET | the ECE screen |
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

## Moving to a new computer

1. Copy the whole `eternal-context-engine` folder, with `vault/` and without `.venv`.
2. On the new computer:

   ```bash
   bash setup.sh
   .venv/bin/python engine/omniscience.py start
   ```

3. Run `setup-ai` again, because the paths have changed.

The notes are the memory; everything else can be made again from them. It also works from a USB drive.

## Tests

```bash
.venv/bin/pip install -r tests/requirements-test.txt
.venv/bin/python -m pytest tests
```

They use a temporary vault and never touch your notes. The first run downloads the small MiniLM model.

## License

Dual license, see [LICENSE](LICENSE): AGPL-3.0 for free use (if you change it or offer it as a service, you publish your changes), or a commercial license for closed products. [Open an issue](https://github.com/KCommader/eternal-context-engine/issues) to ask for one.

Contributions are welcome: [CONTRIBUTING.md](CONTRIBUTING.md). By sending one you assign its copyright to KCommander, which is what makes the dual license possible. Copyright © 2026 KCommander.
