# Skills (User Populated)

This directory is where you add your own skills.

The Eternal Context Engine / ECE skill system lets any connected AI (via MCP tools `list_skills`, `read_skill`, `resolve_skills`, `sync_skills`) discover and load Markdown skills on demand.

The engine's `skill_adapter.py` can sync them to native formats for Claude Code, Gemini CLI, Codex, custom agents, etc.

## How to Add Skills

1. Create a new `.md` file here, e.g. `my-analysis-skill.md`
2. Use frontmatter like:

```markdown
---
name: my-analysis-skill
description: Performs X analysis using your specific rules
---
# My Analysis Skill

Detailed prompt/instructions the AI should follow...
```

3. Run `python engine/omniscience.py sync-skills` (or the MCP equivalent) to push to your AI runtimes' skill folders.

See the main README.md "Skills — Universal Across All AIs" section for full details, sync commands, and examples.

**This template ships the loading mechanism and adapter — not a library of pre-written skills.** Fill this directory with skills that match *your* workflow, projects, and preferences. That's the point of the template.

Start with 1-2 high-value ones for your most common tasks.
