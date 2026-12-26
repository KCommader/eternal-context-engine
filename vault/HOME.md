---
aliases:
  - Home
cssclasses:
  - cc-home
---

# Eternal Context Engine

**Permanent memory for any AI. Local, private, yours.**

---

## Identity

> [!identity] Who the AI is working with
> Fill in these three files once. Every connected AI reads them at the start of a session.
>
> **[[USER]]**: who you are, your background, how you like to work
> **[[SOUL]]**: how the AI should behave, what to always do and never do
> **[[COMPANY-SOUL]]**: your project or organization, its goal and its rules

## Right now

> [!session] Working state
> The AI reads these when it starts and after its conversation is compacted.
>
> **[[ACTIVE_CONTEXT]]**: the current goal, priorities and next steps
> **[[SESSION_HANDOFF]]**: where the last session stopped

## Memory

> [!memory] Long-term memory
> Facts and decisions that never expire. The AI writes here when you say "remember this" or "from now on".
>
> **[[MEMORY]]**: everything it has been told to keep

## Knowledge

> [!knowledge] Your notes
> Put any Markdown file in `Knowledge/` and link it with double brackets. Press **Ctrl/Cmd + G** to see how it all connects.
>
> **[[Getting-Started]]**: start the engine and connect your AI
> **[[Core-Concepts]]**: how ECE works
> **[[Hardware-Profile]]**: what it needs from your computer
> **[[Automatic-Upgrades]]**: what it does without being asked
> **[[Multi-Vector-Assimilation]]**: optional extra search for strong computers
>
> These five are examples. Delete them when you have your own.

## Skills

> [!skills] Playbooks for any AI
> Instructions the AI loads only when a task needs them. Add a Markdown file to `Skills/`. The format is in `Skills/README.md`.

## Engine

> [!engine] Commands
> | Task | Command |
> |---|---|
> | Start | `.venv/bin/python engine/omniscience.py start` |
> | Status | `.venv/bin/python engine/omniscience.py status` |
> | Check everything | `.venv/bin/python engine/omniscience.py doctor` |
> | Read the log | `.venv/bin/python engine/omniscience.py logs` |
>
> **[[DASHBOARD]]**: a list of your notes, written by ECE when it starts
