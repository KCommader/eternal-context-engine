#!/usr/bin/env python3
"""
ECE — MCP Server
Exposes your vault as an MCP (Model Context Protocol) server.

Any MCP-compatible AI (Claude Desktop, Claude Code, Cursor, Zed, etc.)
gets your persistent memory automatically — no manual commands needed.

Memory is stored in three automatic tiers:
  cache      → Session context. Cleared nightly.
  short_term → Project/task state. After 30 days it ranks lower; it is not deleted.
  long_term  → Preferences, decisions, identity. Never expires.

The AI never decides the tier — the engine's classifier does.

── Transport Modes ───────────────────────────────────────────────────────────

  stdio (default — local machine)
      python engine/mcp_server.py
      Works instantly. Claude Code, Claude Desktop, Cursor, Zed spawn it
      as a child process. No network, no auth needed.

  http (NAS / network — all machines on your LAN share one vault)
      python engine/mcp_server.py --transport http --port 8766
      Any AI on your network connects via URL instead of spawning a process.
      Protect with a Bearer token (OMNI_MCP_KEY env var).

── Connecting Claude Code (local stdio) ──────────────────────────────────────

  ~/.claude/settings.json:
  {
    "mcpServers": {
      "ece": {
        "command": "/path/to/.venv/bin/python",
        "args": ["/path/to/ECE/engine/mcp_server.py"],
        "env": {
          "OMNI_VAULT_PATH": "/path/to/ECE/vault",
          "OMNI_ENGINE_URL": "http://127.0.0.1:8765"
        }
      }
    }
  }

── Connecting Claude Code (network HTTP — NAS or server) ─────────────────────

  ~/.claude/settings.json:
  {
    "mcpServers": {
      "ece": {
        "url": "http://YOUR_NAS_IP:8766/mcp",
        "headers": { "Authorization": "Bearer YOUR_MCP_KEY" }
      }
    }
  }

── Running the HTTP server on your NAS ───────────────────────────────────────

  OMNI_MCP_KEY=your_secret_token \\
  OMNI_VAULT_PATH=/path/to/vault \\
  OMNI_ENGINE_URL=http://127.0.0.1:8765 \\
  python engine/mcp_server.py --transport http --port 8766
"""

import argparse
import hmac
import json
import os
import sys
import asyncio
import time
import re
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path

import httpx

# Optional HTTP transport deps — imported at module level so FastAPI can
# resolve all type annotations properly (local imports break Pydantic forward refs).
try:
    from fastapi import FastAPI, Request, HTTPException
    from fastapi.responses import JSONResponse
    import uvicorn
    _HTTP_TRANSPORT_AVAILABLE = True
except ImportError:
    _HTTP_TRANSPORT_AVAILABLE = False

sys.path.insert(0, str(Path(__file__).parent))
from local_guard import LocalGuard, is_local
from memory_classifier import MemoryTier, already_saved, classify, write_to_tier
from home import ECE, HOME  # noqa: E402
from context_state import (
    ACTIVE_CONTEXT_PATH,
    EARLIER,
    FRESHNESS_PATH,
    SESSION_HANDOFF_PATH,
    atomic_write_text,
    ensure_state_files,
    file_lock,
    keep_replaced,
    read_handoff,
    read_working_set,
    record_handoff as write_session_handoff,
    refresh_freshness_report,
    update_working_set as write_working_set,
    verify_vault_file as mark_vault_file_verified,
)

# ─── Config ───────────────────────────────────────────────────────────────────

PROTOCOL_VERSION = "2024-11-05"
SERVER_NAME = "ece"
from __version__ import __version__ as SERVER_VERSION

ENGINE_URL = os.environ.get("OMNI_ENGINE_URL", "http://127.0.0.1:8765")
ENGINE_API_KEY = os.environ.get("OMNI_API_KEY", "")
VAULT_PATH = Path(os.environ.get("OMNI_VAULT_PATH", HOME / "vault"))
SKILL_PATHS_ENV = os.environ.get("OMNI_SKILL_PATHS", "")

# Bearer token protecting the HTTP MCP endpoint (separate from the engine key)
MCP_KEY = os.environ.get("OMNI_MCP_KEY", "")
MCP_DEFAULT_PORT = int(os.environ.get("OMNI_MCP_PORT", "8766"))

# The AI program on the other side ("claude-code", "codex", ...), so a memory can say who saved it.
CLIENT: ContextVar[str] = ContextVar("client", default="")


def _client_name(raw: object) -> str:
    name = re.sub(r"[^\w.-]+", "-", str(raw or "")).strip("-").lower()[:40]
    return "" if name.startswith(("python", "node", "httpx", "curl", "mozilla", "undici", "go-http")) else name


SERVER_INSTRUCTIONS = (
    "Eternal Context Engine (ECE) provides local, Markdown-backed long-term memory, "
    "session-compaction survival, and a cross-AI skill vault.\n"
    "- Session lifecycle: Call bootstrap_agent at startup and after context compaction "
    "(call register_agent once per agent on first connection if using an agent-private namespace).\n"
    "- Retrieval: Use compile_context for token-budgeted, disk-verified excerpts with line citations; "
    "search_memory for quick semantic snippets; list_vault and read_vault_file for known Markdown paths.\n"
    "- Persistence: Use store for individual facts/preferences/decisions (auto-tiered), "
    "update_working_set for shared active mission/priorities, record_handoff for shared session handoffs, "
    "and pre_compaction_save before context-window compaction.\n"
    "- Skills & freshness: Use resolve_skills to rank skills for a task, list_skills to browse/filter, "
    "read_skill to load instructions, sync_skills after editing vault/Skills/, freshness_report to check "
    "core file staleness, and verify_vault_file after confirming a file is current."
)

# ─── Tools ────────────────────────────────────────────────────────────────────

TOOLS = [
    {
        "name": "search_memory",
        "description": (
            "Run a read-only semantic search across the local Eternal Context Engine (ECE) Markdown vault "
            "and return top-k ranked passages with file/line citations, similarity scores, and a grounding verdict. "
            "Pass namespace to scope to one vault namespace; agent_id adds that agent's private namespace "
            "(agent_<id>) when namespace is set (unfiltered searches already cover all indexed namespaces). "
            "Returns a plain-text notice if nothing matches or if the local engine is unreachable. "
            "Use for quick open-ended recall of preferences, decisions, or notes; use compile_context for "
            "a strict token-budgeted, disk-verified pack, or read_vault_file when you know the exact path."
        ),
        "annotations": {
            "title": "Search Vault Memory",
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "What to search for or recall"
                },
                "k": {
                    "type": "integer",
                    "description": "Number of results (default: 5, max: 20)",
                    "default": 5,
                    "minimum": 1,
                    "maximum": 20
                },
                "namespace": {
                    "type": "string",
                    "description": "Optional: filter to a namespace (e.g. 'company_core', 'knowledge', 'projects')"
                },
                "agent_id": {
                    "type": "string",
                    "description": "Optional: include this agent's private memory in the search alongside shared vault (e.g. 'claude', 'grok', 'gemini')"
                }
            },
            "required": ["query"]
        }
    },
    {
        "name": "compile_context",
        "description": (
            "Compile a read-only, freshness-verified context pack strictly fitted to token_budget with exact "
            "path:Lstart-Lend citations, file hashes, and section breadcrumbs. "
            "Verifies every chunk against the live Markdown file on disk, skips deleted or stale ghosts, "
            "merges adjacent spans from the same file, and makes zero external or LLM calls. "
            "mode controls strictness ('strict', 'balanced', 'exploratory'); path_prefix limits to a vault "
            "subfolder; agent_id appends agent_<id> when namespace is also set. "
            "Use when you need compact, high-precision context with provenance; use search_memory for fast "
            "exploratory snippets or read_vault_file to load a full known file."
        ),
        "annotations": {
            "title": "Compile Cited Context Pack",
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "Task or question to compile context for"
                },
                "token_budget": {
                    "type": "integer",
                    "description": "Maximum tokens in the returned context pack (default: 2000, range: 150-32000)",
                    "default": 2000,
                    "minimum": 150,
                    "maximum": 32000
                },
                "namespace": {
                    "type": "string",
                    "description": "Optional: filter to a namespace (e.g. 'company_core', 'knowledge', 'projects')"
                },
                "agent_id": {
                    "type": "string",
                    "description": "Optional: include this agent's private memory alongside shared vault"
                },
                "path_prefix": {
                    "type": "string",
                    "description": "Optional: restrict results to notes under a vault folder prefix"
                },
                "mode": {
                    "type": "string",
                    "enum": ["strict", "balanced", "exploratory"],
                    "description": "Search strictness: 'strict', 'balanced' (default), or 'exploratory'",
                    "default": "balanced"
                }
            },
            "required": ["query"]
        }
    },
    {
        "name": "store",
        "description": (
            "Append a fact, preference, or decision to the local ECE vault with automatic tier classification. "
            "Without agent_id, the engine classifies content into cache (cleared nightly), short_term "
            "(ranks lower after 30 days), or long_term (permanent) and deduplicates exact prior text; "
            "with agent_id, it appends a timestamped bullet to vault/Agents/<agent_id>/memory-YYYY-MM-DD.md "
            "(not deduplicated). Non-destructive; returns the assigned tier, category/confidence, and relative "
            "file path (or an already-saved notice). source defaults to the connected client or 'conversation'; "
            "origin records optional file:line or session provenance. "
            "Use for individual durable facts; use update_working_set for shared priorities, record_handoff "
            "for shared session handoffs, or pre_compaction_save before context compaction."
        ),
        "annotations": {
            "title": "Store Memory Entry",
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": False,
            "openWorldHint": False,
        },
        "inputSchema": {
            "type": "object",
            "properties": {
                "content": {
                    "type": "string",
                    "description": "The fact, preference, decision, or context to store"
                },
                "source": {
                    "type": "string",
                    "description": "Where this came from (e.g. 'conversation', 'user_stated', 'inferred')",
                    "default": "conversation"
                },
                "origin": {
                    "type": "string",
                    "description": "Optional provenance reference (e.g. 'Core/USER.md:L12' or 'session:2026-12-30')"
                },
                "agent_id": {
                    "type": "string",
                    "description": "Optional: store in this agent's private namespace instead of shared vault (e.g. 'claude', 'grok', 'gemini')"
                }
            },
            "required": ["content"]
        }
    },
    {
        "name": "read_vault_file",
        "description": (
            "Read and return the full raw UTF-8 text of one Markdown file from the local ECE vault by "
            "vault-relative path. Read-only and local-only; blocks path traversal outside the vault and "
            "returns an error message if the file is missing. "
            "Use when you already know the exact path (e.g. Core/USER.md, Archive/MEMORY.md, or a citation "
            "from search_memory). Use list_vault to discover paths, search_memory or compile_context for "
            "topic search, read_skill for skills, and verify_vault_file to update freshness metadata."
        ),
        "annotations": {
            "title": "Read Vault File",
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "Relative path within vault (e.g. 'Core/USER.md', 'Archive/MEMORY.md')"
                }
            },
            "required": ["path"]
        }
    },
    {
        "name": "list_vault",
        "description": (
            "Recursively list all Markdown (.md) files in a local ECE vault directory (or the entire vault "
            "when directory is empty). Read-only and local-only; walks nested subdirectories and returns "
            "newline-separated, vault-relative POSIX paths sorted alphabetically (unpaginated), or "
            "'No markdown files found.' if the directory is missing or empty. "
            "Use to discover paths before calling read_vault_file or verify_vault_file; do not use to search "
            "note contents (use search_memory or compile_context) or skills (use list_skills)."
        ),
        "annotations": {
            "title": "List Vault Markdown Files",
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
        "inputSchema": {
            "type": "object",
            "properties": {
                "directory": {
                    "type": "string",
                    "description": "Subdirectory to list (e.g. 'Core', 'Archive', 'Knowledge'). Empty for root.",
                    "default": ""
                }
            }
        }
    },
    {
        "name": "migrate_history",
        "description": (
            "Parse a local ChatGPT, Claude, or Gemini export and write a categorized project history "
            "analysis to gitignored vault/Migration/. Local-only; overwrites any existing file with the same "
            "output_name (or default <PROVIDER>_<DATE>_ANALYSIS.md). Returns provider, conversation count, "
            "date range, top categories, output path, and file size, or an error string if detection fails. "
            "provider='auto' inspects export_path to detect format; pass an explicit provider if detection fails. "
            "Use once when importing exports from another AI provider; do not use for ongoing session memory "
            "(use store or record_handoff instead)."
        ),
        "annotations": {
            "title": "Migrate AI Chat History",
            "readOnlyHint": False,
            "destructiveHint": True,
            "idempotentHint": True,
            "openWorldHint": False,
        },
        "inputSchema": {
            "type": "object",
            "properties": {
                "export_path": {
                    "type": "string",
                    "description": "Absolute path to the export folder or file"
                },
                "provider": {
                    "type": "string",
                    "enum": ["chatgpt", "claude", "gemini", "auto"],
                    "description": "Export format. Use 'auto' to detect automatically.",
                    "default": "auto"
                },
                "output_name": {
                    "type": "string",
                    "description": "Optional custom output filename (e.g. 'MY_CHATGPT_ANALYSIS.md')"
                }
            },
            "required": ["export_path"]
        }
    },
    {
        "name": "list_skills",
        "description": (
            "Browse or filter the cross-AI skill catalog aggregated by Eternal Context Engine (ECE) from "
            "vault/Skills/, ~/.claude/skills, and OMNI_SKILL_PATHS. Read-only and local-only; deduplicates "
            "synced copies (preferring vault), combines filters with AND semantics (query matches substrings; "
            "source/category match exact lowercase values; target matches name/description/targets), and "
            "returns up to limit (1-100, default 25; unpaginated) Markdown summary blocks with skill_id, "
            "source, path, category, trigger, targets, and description. "
            "Use to inventory or filter skills; use resolve_skills for task-ranked recommendations, "
            "read_skill to load full instructions, and sync_skills to publish vault edits to runtimes."
        ),
        "annotations": {
            "title": "List Skill Catalog",
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "Optional free-text filter for skill name or description",
                    "default": ""
                },
                "source": {
                    "type": "string",
                    "description": "Optional skill source filter (e.g. 'vault', 'claude')",
                    "default": ""
                },
                "category": {
                    "type": "string",
                    "description": "Optional category filter",
                    "default": ""
                },
                "target": {
                    "type": "string",
                    "description": "Optional target/domain hint (e.g. 'flutter', 'react', 'trading')",
                    "default": ""
                },
                "limit": {
                    "type": "integer",
                    "description": "Maximum number of skills to return (default: 25, max: 100)",
                    "default": 25,
                    "minimum": 1,
                    "maximum": 100
                }
            }
        }
    },
    {
        "name": "read_skill",
        "description": (
            "Read the full untruncated Markdown instructions and metadata of one registered skill. "
            "Read-only and local-only; returns skill_id, source, path, category, trigger, targets, and full "
            "body, or 'Skill not found. Use list_skills first.' when unmatched or when neither skill_id nor "
            "name is supplied. skill_id (canonical '<source>:<slug>') is matched first; otherwise name is "
            "matched case-insensitively and optionally narrowed by source. "
            "Use after resolve_skills (ranked matches) or list_skills (catalog browse) to load skill rules; "
            "use read_vault_file for ordinary non-skill vault notes."
        ),
        "annotations": {
            "title": "Read Skill Instructions",
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
        "inputSchema": {
            "type": "object",
            "properties": {
                "skill_id": {
                    "type": "string",
                    "description": "Canonical skill id (for example 'claude:elite-landing-page')"
                },
                "source": {
                    "type": "string",
                    "description": "Optional source override when looking up by name",
                    "default": ""
                },
                "name": {
                    "type": "string",
                    "description": "Optional skill name when skill_id is not known yet",
                    "default": ""
                }
            }
        }
    },
    {
        "name": "resolve_skills",
        "description": (
            "Rank and recommend the most relevant ECE skills for a task, agent runtime, and optional "
            "delivery target. Read-only and local-only; scores non-meta skills by token overlap across name, "
            "description, targets, and body (boosting name/description and target/agent matches) and returns "
            "up to limit (1-20, default 8) Markdown summaries ordered by descending score with skill_id, "
            "score, matched tokens, and description (or a fallback notice suggesting list_skills). "
            "Use before planning domain-specific work to find relevant skills; use list_skills to browse "
            "without ranking, and follow up with read_skill to load the chosen skill's full instructions."
        ),
        "annotations": {
            "title": "Recommend Skills for Task",
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
        "inputSchema": {
            "type": "object",
            "properties": {
                "task": {
                    "type": "string",
                    "description": "Task description or user request"
                },
                "agent": {
                    "type": "string",
                    "description": "Optional agent/client name (e.g. 'Custom AI', 'Codex', 'Claude')",
                    "default": ""
                },
                "target": {
                    "type": "string",
                    "description": "Optional delivery target (e.g. 'frontend', 'flutter', '3d', 'trading')",
                    "default": ""
                },
                "limit": {
                    "type": "integer",
                    "description": "Maximum number of matches to return (default: 8, max: 20)",
                    "default": 8,
                    "minimum": 1,
                    "maximum": 20
                }
            },
            "required": ["task"]
        }
    },
    {
        "name": "register_agent",
        "description": (
            "Register an AI agent in the local ECE network registry and create its private namespace "
            "(vault/Agents/<agent_id>/). Non-destructive and safe to re-call: normalizes agent_id to "
            "lowercase underscores, preserves registered_at and prior host when omitted, updates last_seen, "
            "and writes SOUL.md if personality is provided (archiving any replaced SOUL.md to Archive/replaced). "
            "Returns confirmation with namespace path, timestamp, and next-step bootstrap_agent call. "
            "Call once on first connection or when updating SOUL.md/host; use bootstrap_agent for normal "
            "session startup and list_agents to inspect registered peers."
        ),
        "annotations": {
            "title": "Register Agent Namespace",
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
        "inputSchema": {
            "type": "object",
            "properties": {
                "agent_id": {"type": "string", "description": "Unique agent identifier (e.g. 'reasoner', 'oracle')"},
                "name": {"type": "string", "description": "Human-readable agent name"},
                "host": {"type": "string", "description": "Machine this agent runs on (e.g. 'desktop', 'nas')", "default": ""},
                "personality": {"type": "string", "description": "Optional SOUL.md content to save for this agent", "default": ""},
            },
            "required": ["agent_id", "name"],
        },
    },
    {
        "name": "list_agents",
        "description": (
            "List all AI agents registered in the local ECE network registry, including offline or idle peers. "
            "Read-only and local-only; returns all registered agents (unpaginated, in registry order) as "
            "Markdown sections with name, agent_id, host, private namespace, registered_at, and last_seen "
            "(or a prompt to call register_agent if none exist). "
            "Use to audit registered peers or look up agent_id values; use register_agent to enroll or update "
            "an agent, and bootstrap_agent to load session context."
        ),
        "annotations": {
            "title": "List Registered Agents",
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "pre_compaction_save",
        "description": (
            "Append a timestamped recovery snapshot to vault/Agents/<agent_id>/LAST_SESSION.md before "
            "context-window compaction or ending a long session. Append-only and non-destructive: never "
            "overwrites prior snapshots (repeated calls add new timestamped entries and update last_seen). "
            "context_summary records decisions and state; optional next_actions adds a Next Actions section "
            "for post-compaction pickup. Returns saved path, UTC timestamp, and bootstrap_agent recovery hint. "
            "Use for agent-private compaction survival; use record_handoff for shared cross-AI handoffs, "
            "update_working_set for shared priorities, or store for individual long-term facts."
        ),
        "annotations": {
            "title": "Save Pre-Compaction Snapshot",
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": False,
            "openWorldHint": False,
        },
        "inputSchema": {
            "type": "object",
            "properties": {
                "agent_id": {"type": "string", "description": "Agent identifier"},
                "context_summary": {"type": "string", "description": "Summary of current context, decisions, and state"},
                "next_actions": {"type": "string", "description": "What to do next session", "default": ""},
            },
            "required": ["agent_id", "context_summary"],
        },
    },
    {
        "name": "bootstrap_agent",
        "description": (
            "Generate an Eternal Context Engine (ECE) startup packet for an AI agent at session start or "
            "post-compaction recovery. Local-only, non-destructive, and idempotent: initializes missing core "
            "state templates if needed and, when agent_id is set, ensures vault/Agents/<agent_id>/ exists "
            "and refreshes last_seen. Returns a Markdown packet with core resource URIs, working-set snapshot, "
            "latest and earlier handoffs, a first search_memory query, up to limit (1-12, default 6) "
            "recommended skills, freshness warnings, and (with agent_id) inline SOUL/IDENTITY/USER files plus "
            "LAST_SESSION.md pointer. task tailors skill ranking and initial search (defaulting to working-set "
            "mission/summary). Call first at startup and after compaction; do not use for mid-session lookups "
            "(use compile_context, search_memory, or resolve_skills instead)."
        ),
        "annotations": {
            "title": "Bootstrap Agent Session",
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
        "inputSchema": {
            "type": "object",
            "properties": {
                "agent": {
                    "type": "string",
                    "description": "Agent or runtime name (e.g. 'Custom AI', 'Claude', 'Codex')"
                },
                "task": {
                    "type": "string",
                    "description": "Optional active task to tailor the bootstrap packet",
                    "default": ""
                },
                "target": {
                    "type": "string",
                    "description": "Optional domain target (e.g. 'frontend', 'flutter', '3d', 'trading')",
                    "default": ""
                },
                "reason": {
                    "type": "string",
                    "description": "Why the bootstrap is being requested (e.g. 'startup', 'compact_recovery', 'handoff')",
                    "default": "startup"
                },
                "limit": {
                    "type": "integer",
                    "description": "Maximum recommended skills to include (default: 6, max: 12)",
                    "default": 6,
                    "minimum": 1,
                    "maximum": 12
                },
                "agent_id": {
                    "type": "string",
                    "description": "Optional: include this agent's private context files in the boot packet alongside shared vault resources",
                    "default": ""
                }
            },
            "required": ["agent"]
        }
    },
    {
        "name": "update_working_set",
        "description": (
            "Merge updates into the shared canonical active working set (Core/ACTIVE_CONTEXT.md) so every "
            "agent reloads the same mission and priorities. Partial-merge, file-locked, and non-destructive: "
            "omitted or empty string fields (project, mission, summary) and omitted list fields (priorities, "
            "constraints, open_questions, next_actions, files) preserve their existing values; passing an "
            "explicit list replaces that section, and the prior version is archived to Archive/replaced. "
            "Returns confirmation with the updated file path. "
            "Use after major strategy changes, live incidents, or priority shifts; do not use for routine "
            "facts (use store), end-of-session handoffs (use record_handoff), or private compaction saves "
            "(use pre_compaction_save)."
        ),
        "annotations": {
            "title": "Update Shared Working Set",
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
        "inputSchema": {
            "type": "object",
            "properties": {
                "project": {"type": "string", "description": "Active project name", "default": ""},
                "mission": {"type": "string", "description": "Current mission statement", "default": ""},
                "summary": {"type": "string", "description": "Current state summary", "default": ""},
                "priorities": {"type": "array", "items": {"type": "string"}, "description": "Ordered current priorities"},
                "constraints": {"type": "array", "items": {"type": "string"}, "description": "Constraints or guardrails"},
                "open_questions": {"type": "array", "items": {"type": "string"}, "description": "Open questions or unresolved decisions"},
                "next_actions": {"type": "array", "items": {"type": "string"}, "description": "Immediate next actions"},
                "files": {"type": "array", "items": {"type": "string"}, "description": "Relevant file paths or systems"},
                "source": {"type": "string", "description": "Who updated the working set", "default": "agent"}
            }
        }
    },
    {
        "name": "record_handoff",
        "description": (
            "Prepend a new shared session handoff to Core/SESSION_HANDOFF.md while keeping earlier handoffs "
            "from all AIs intact below it. File-locked and non-destructive: shifts the previous handoff into "
            "'## Earlier handoffs' (retaining 8 inline and archiving older ones to Archive/replaced); repeated "
            "calls append new entries. summary is required; optional lists (next_actions, changed_files, "
            "open_questions, risks) fill structured sections; source defaults to the connected client or 'agent'. "
            "Returns confirmation with the updated file path (or an error if summary is empty). "
            "Use before ending a session or finishing a milestone; use pre_compaction_save for agent-private "
            "compaction snapshots, update_working_set for priority shifts, or store for single facts."
        ),
        "annotations": {
            "title": "Record Shared Session Handoff",
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": False,
            "openWorldHint": False,
        },
        "inputSchema": {
            "type": "object",
            "properties": {
                "summary": {"type": "string", "description": "Durable handoff summary"},
                "next_actions": {"type": "array", "items": {"type": "string"}, "description": "What should happen next"},
                "changed_files": {"type": "array", "items": {"type": "string"}, "description": "Changed files or systems"},
                "open_questions": {"type": "array", "items": {"type": "string"}, "description": "Open questions that remain"},
                "risks": {"type": "array", "items": {"type": "string"}, "description": "Live risks or caveats"},
                "source": {"type": "string", "description": "Who wrote the handoff", "default": "agent"}
            },
            "required": ["summary"]
        }
    },
    {
        "name": "verify_vault_file",
        "description": (
            "Stamp YAML frontmatter freshness metadata (last_verified, status, verified_by, optional "
            "verified_note, and review_after_days) on an existing vault Markdown file without altering its body. "
            "File-locked, non-destructive, and idempotent: overwrites only freshness frontmatter keys "
            "(defaulting review_after_days to 7 if omitted and absent), preserves all other frontmatter and "
            "body text, and returns the verified relative path (or 'File not found' if missing). "
            "Use after reviewing a file and confirming it is current; use freshness_report to check which "
            "core files are stale, and read_vault_file to inspect file contents first."
        ),
        "annotations": {
            "title": "Verify Vault File Freshness",
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Relative path within the vault"},
                "status": {"type": "string", "description": "Declared file status (e.g. 'active', 'deprecated')", "default": "active"},
                "note": {"type": "string", "description": "Optional verification note", "default": ""},
                "review_after_days": {
                    "type": "integer",
                    "description": "Days before this file should be reviewed again",
                    "minimum": 1
                },
                "source": {"type": "string", "description": "Who verified the file", "default": "agent"}
            },
            "required": ["path"]
        }
    },
    {
        "name": "freshness_report",
        "description": (
            "Audit staleness of the six core ECE operating files (Core/USER.md, Core/SOUL.md, "
            "Core/COMPANY-SOUL.md, Core/ACTIVE_CONTEXT.md, Core/SESSION_HANDOFF.md, Archive/MEMORY.md) "
            "and return fresh/stale/missing counts plus a Markdown freshness table. "
            "When write=true (default), persists the refreshed report to Core/FRESHNESS.md (overwriting that "
            "generated file); pass write=false for a strictly read-only check. stale_days (default 7, min 1) "
            "sets the fallback threshold for files without review_after_days frontmatter. "
            "Use to catch stale identity docs, working state, or handoffs; follow up with verify_vault_file "
            "to re-verify a reviewed file, or read_vault_file to inspect a specific note."
        ),
        "annotations": {
            "title": "Generate Core Freshness Report",
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
        "inputSchema": {
            "type": "object",
            "properties": {
                "stale_days": {
                    "type": "integer",
                    "description": "Default review window in days when a file has no explicit metadata",
                    "default": 7,
                    "minimum": 1
                },
                "write": {
                    "type": "boolean",
                    "description": "Whether to persist the refreshed report to Core/FRESHNESS.md",
                    "default": True
                }
            }
        }
    },
    {
        "name": "sync_skills",
        "description": (
            "Sync canonical skills from vault/Skills/ into each connected AI runtime's native directory "
            "(Claude Code, Gemini CLI, Codex, shared .agents, Custom AI), or import in reverse. "
            "Local-only and idempotent: forward sync (reverse=false, default) overwrites auto-generated "
            "runtime copies when changed, skips unchanged files, and never deletes orphan files in runtime "
            "directories; reverse=true imports runtime skills into vault/Skills/ where vault always wins on "
            "conflict; dry_run=true previews without writing files. runtimes narrows sync to named adapters "
            "(empty syncs all installed). Returns per-runtime counts of written, unchanged (or dry-run), and "
            "errored skills. Use after adding or editing skills; use list_skills, resolve_skills, or "
            "read_skill to inspect skills without writing."
        ),
        "annotations": {
            "title": "Sync Skills Across AI Runtimes",
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
        "inputSchema": {
            "type": "object",
            "properties": {
                "runtimes": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Runtimes to sync (e.g. ['claude', 'gemini']). Default: all registered runtimes.",
                    "default": []
                },
                "dry_run": {
                    "type": "boolean",
                    "description": "If true, preview changes without writing files.",
                    "default": False
                },
                "reverse": {
                    "type": "boolean",
                    "description": "If true, import skills FROM runtimes INTO vault (one-way promotion, vault wins on conflicts).",
                    "default": False
                }
            }
        }
    }
]

# ─── Resources (auto-loaded context) ──────────────────────────────────────────

RESOURCES = [
    {
        "uri": "vault://core/soul",
        "name": "AI Soul — Identity & Behavior",
        "description": "Who you are and how to behave. Load every session.",
        "mimeType": "text/markdown"
    },
    {
        "uri": "vault://core/user",
        "name": "User Context",
        "description": "Who you're helping. Load every session.",
        "mimeType": "text/markdown"
    },
    {
        "uri": "vault://core/company-soul",
        "name": "Organization Mission",
        "description": "Company/project mission and operating principles.",
        "mimeType": "text/markdown"
    },
    {
        "uri": "vault://archive/memory",
        "name": "Long-Term Memory",
        "description": "Permanent preferences, decisions, and context accumulated over time.",
        "mimeType": "text/markdown"
    },
    {
        "uri": "vault://core/active-context",
        "name": "Active Context",
        "description": "Current mission, priorities, and constraints. Load on startup and after compaction.",
        "mimeType": "text/markdown"
    },
    {
        "uri": "vault://core/session-handoff",
        "name": "Session Handoff",
        "description": "Latest durable session summary, next actions, and risks.",
        "mimeType": "text/markdown"
    },
    {
        "uri": "vault://core/freshness",
        "name": "Freshness Report",
        "description": "Freshness status for the critical operating files.",
        "mimeType": "text/markdown"
    }
]

RESOURCE_FILE_MAP = {
    "vault://core/soul": "Core/SOUL.md",
    "vault://core/user": "Core/USER.md",
    "vault://core/company-soul": "Core/COMPANY-SOUL.md",
    "vault://archive/memory": "Archive/MEMORY.md",
    "vault://core/active-context": ACTIVE_CONTEXT_PATH,
    "vault://core/session-handoff": SESSION_HANDOFF_PATH,
    "vault://core/freshness": FRESHNESS_PATH,
}

# ─── Helpers ──────────────────────────────────────────────────────────────────

SKILL_EXCLUDE_DIRS = {"assets", "scripts", "references", "eval-viewer", "__pycache__"}

# ─── Agent Registry Helpers ────────────────────────────────────────────────────

_REGISTRY_PATH = VAULT_PATH / "Agents" / "registry.yaml"


def _read_registry() -> dict:
    try:
        import yaml
        if _REGISTRY_PATH.exists():
            data = yaml.safe_load(_REGISTRY_PATH.read_text(encoding="utf-8")) or {}
            return data if isinstance(data, dict) else {"version": 1, "agents": {}}
    except Exception:
        pass
    return {"version": 1, "agents": {}}


def _write_registry(data: dict) -> None:
    try:
        import yaml
        _REGISTRY_PATH.parent.mkdir(parents=True, exist_ok=True)
        with file_lock(_REGISTRY_PATH):
            atomic_write_text(
                _REGISTRY_PATH,
                "# ECE Agent Registry — auto-managed, do not edit by hand\n"
                + yaml.dump(data, default_flow_style=False, allow_unicode=True),
            )
    except Exception:
        pass
META_TOOL_TRIGGERS = {
    "search_memory",
    "store",
    "read_vault_file",
    "list_vault",
    "migrate_history",
    "list_skills",
    "read_skill",
    "resolve_skills",
    "bootstrap_agent",
    "register_agent",
    "list_agents",
    "pre_compaction_save",
    "update_working_set",
    "record_handoff",
    "verify_vault_file",
    "freshness_report",
    "sync_skills",
}
STOPWORDS = {
    "a", "an", "and", "any", "app", "apps", "as", "at", "be", "bot", "build", "for",
    "from", "how", "i", "in", "into", "is", "it", "make", "me", "need", "of", "on",
    "or", "our", "project", "session", "so", "that", "the", "this", "to", "use",
    "want", "we", "with", "you", "your",
}


@dataclass
class SkillRecord:
    skill_id: str
    name: str
    description: str
    source: str
    path: Path
    relative_path: str
    category: str
    trigger: str
    targets: list[str]
    body: str


def _slugify(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")


def _split_path_list(value: str) -> list[str]:
    return [item.strip() for item in value.split(os.pathsep) if item.strip()]


def _parse_listish(value: str) -> list[str]:
    if not value:
        return []
    text = value.strip()
    if text.startswith("[") and text.endswith("]"):
        text = text[1:-1]
    return [
        item.strip().strip("\"'")
        for item in text.split(",")
        if item.strip()
    ]


def _parse_frontmatter(text: str) -> tuple[dict[str, str], str]:
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}, text

    metadata: dict[str, str] = {}
    for i in range(1, len(lines)):
        line = lines[i]
        if line.strip() == "---":
            body = "\n".join(lines[i + 1:]).lstrip()
            # Real YAML first, so folded values like `description: >` (the
            # standard SKILL.md style) come through; line split as fallback.
            try:
                import yaml
                parsed = yaml.safe_load("\n".join(lines[1:i]))
                if isinstance(parsed, dict):
                    return {str(k): str(v).strip() for k, v in parsed.items() if v is not None}, body
            except Exception:
                pass
            return metadata, body
        if ":" not in line:
            continue
        key, value = line.split(":", 1)
        metadata[key.strip()] = value.strip()

    return {}, text


def _skill_roots() -> list[tuple[str, Path]]:
    roots: list[tuple[str, Path]] = [
        ("vault", VAULT_PATH / "Skills"),
        ("claude", Path.home() / ".claude" / "skills"),
    ]
    for idx, raw in enumerate(_split_path_list(SKILL_PATHS_ENV), 1):
        roots.append((f"external{idx}", Path(raw).expanduser()))

    deduped: list[tuple[str, Path]] = []
    seen: set[str] = set()
    for source, root in roots:
        try:
            resolved = str(root.expanduser().resolve())
        except FileNotFoundError:
            resolved = str(root.expanduser())
        if resolved in seen:
            continue
        seen.add(resolved)
        deduped.append((source, root.expanduser()))
    return deduped


def _is_skill_candidate(path: Path, metadata: dict[str, str]) -> bool:
    if path.suffix.lower() != ".md":
        return False
    if any(part in SKILL_EXCLUDE_DIRS for part in path.parts):
        return False
    if metadata.get("type", "").lower() == "skill":
        return True
    return bool(metadata.get("name") and metadata.get("description"))


def _discover_skills() -> list[SkillRecord]:
    records: list[SkillRecord] = []

    for source, root in _skill_roots():
        if not root.exists():
            continue
        for path in sorted(root.rglob("*.md")):
            try:
                relative = path.relative_to(root).as_posix()
            except ValueError:
                relative = path.name
            if any(part in SKILL_EXCLUDE_DIRS for part in Path(relative).parts[:-1]):
                continue

            try:
                text = path.read_text(encoding="utf-8")
            except Exception:
                continue

            metadata, body = _parse_frontmatter(text)
            if not _is_skill_candidate(path, metadata):
                continue

            name = metadata.get("name", path.stem)
            slug = metadata.get("skill_id", _slugify(name))
            description = metadata.get("description", "").strip()
            category = metadata.get("category", "knowledge").strip() or "knowledge"
            trigger = metadata.get("trigger", "").strip()
            targets = [item.lower() for item in _parse_listish(metadata.get("targets", ""))]

            records.append(
                SkillRecord(
                    skill_id=f"{source}:{slug}",
                    name=name,
                    description=description,
                    source=source,
                    path=path,
                    relative_path=relative,
                    category=category,
                    trigger=trigger,
                    targets=targets,
                    body=body,
                )
            )

    # Runtime folders hold synced copies of vault skills: list each skill once, from the vault when it has one.
    records.sort(key=lambda r: r.source != "vault")
    seen: set[str] = set()
    unique = [r for r in records if not (r.skill_id.split(":", 1)[1] in seen or seen.add(r.skill_id.split(":", 1)[1]))]
    return unique


def _find_skill(skill_id: str = "", name: str = "", source: str = "") -> SkillRecord | None:
    source = source.strip().lower()
    name = name.strip().lower()
    skill_id = skill_id.strip().lower()

    for skill in _discover_skills():
        if skill_id and skill.skill_id.lower() == skill_id:
            return skill
        if name and skill.name.lower() == name and (not source or skill.source == source):
            return skill
    return None


def _tokenize(text: str) -> list[str]:
    return [
        token for token in re.findall(r"[a-z0-9][a-z0-9+._-]*", text.lower())
        if len(token) > 1 and token not in STOPWORDS
    ]


def _score_skill(skill: SkillRecord, task: str, agent: str, target: str) -> tuple[int, list[str]]:
    combined = " ".join(
        [
            skill.name,
            skill.description,
            skill.category,
            skill.trigger,
            " ".join(skill.targets),
            skill.body[:6000],
        ]
    ).lower()
    name_desc = f"{skill.name} {skill.description}".lower()
    tokens = list(dict.fromkeys(_tokenize(" ".join([task, agent, target]))))

    score = 0
    matched: list[str] = []
    for token in tokens:
        if token not in combined:
            continue
        matched.append(token)
        score += 5 if token in name_desc else 2
        if token in skill.targets:
            score += 2
        if token == skill.source:
            score += 1

    if target and skill.targets and target.lower() in skill.targets:
        score += 3
    if agent and agent.lower() in combined:
        score += 2

    return score, matched


def _resolve_skill_matches(
    task: str,
    agent: str = "",
    target: str = "",
    limit: int = 8,
) -> list[tuple[SkillRecord, int, list[str]]]:
    scored: list[tuple[SkillRecord, int, list[str]]] = []
    for skill in _discover_skills():
        if skill.trigger in META_TOOL_TRIGGERS:
            continue
        score, matched = _score_skill(skill, task, agent, target)
        if score <= 0:
            continue
        scored.append((skill, score, sorted(set(matched))))

    scored.sort(key=lambda item: (-item[1], item[0].source, item[0].name.lower()))
    return scored[: max(1, min(limit, 20))]

def _headers() -> dict:
    h = {"Content-Type": "application/json"}
    if CLIENT.get():
        h["X-Agent-Name"] = CLIENT.get()
    if ENGINE_API_KEY:
        h["Authorization"] = f"Bearer {ENGINE_API_KEY}"
    return h


_SEEN: dict[str, float] = {}
_TASKS: set[asyncio.Task] = set()


async def _say_hello(name: str) -> None:
    try:
        async with httpx.AsyncClient(timeout=3) as client:
            (await client.post(f"{ENGINE_URL}/app/api/seen", headers=_headers())).raise_for_status()
    except Exception:
        _SEEN.pop(name, None)      # the engine is off or older: try again with the next call


def _connected() -> None:
    """Tell the ECE screen which AI is using the memory, at most once a minute and without making it wait."""
    name, now = CLIENT.get(), time.monotonic()
    if not name or now - _SEEN.get(name, -60.0) < 60:
        return
    _SEEN[name] = now
    task = asyncio.get_running_loop().create_task(_say_hello(name))
    _TASKS.add(task)
    task.add_done_callback(_TASKS.discard)


async def _engine_search(
    query: str,
    k: int = 5,
    namespace: str | None = None,
    namespaces: list[str] | None = None,
) -> dict:
    payload: dict = {"query": query, "k": k}
    # namespaces list takes precedence; namespace (singular) is the legacy param
    ns = namespaces or ([namespace] if namespace else None)
    if ns:
        payload["namespaces"] = ns
    async with httpx.AsyncClient(timeout=45) as client:
        resp = await client.post(f"{ENGINE_URL}/search", json=payload, headers=_headers())
        resp.raise_for_status()
        return resp.json()


async def _engine_compile_context(
    query: str,
    token_budget: int = 2000,
    namespaces: list[str] | None = None,
    path_prefix: str | None = None,
    mode: str = "balanced",
) -> dict:
    payload: dict = {
        "query": query,
        "token_budget": max(150, min(int(token_budget or 2000), 32000)),
        "mode": mode or "balanced",
    }
    if namespaces:
        payload["namespaces"] = namespaces
    if path_prefix:
        payload["path_prefix"] = path_prefix
    async with httpx.AsyncClient(timeout=45) as client:
        resp = await client.post(f"{ENGINE_URL}/context/compile", json=payload, headers=_headers())
        resp.raise_for_status()
        return resp.json()


def _read_vault_file(relative_path: str) -> str:
    if relative_path in {ACTIVE_CONTEXT_PATH, SESSION_HANDOFF_PATH, FRESHNESS_PATH}:
        ensure_state_files(VAULT_PATH)
    full_path = (VAULT_PATH / relative_path).resolve()
    if not str(full_path).startswith(str(VAULT_PATH.resolve())):
        raise PermissionError("Path traversal not allowed")
    if not full_path.exists():
        raise FileNotFoundError(f"Not found: {relative_path}")
    return full_path.read_text(encoding="utf-8")


def _list_vault(directory: str = "") -> list[str]:
    target = (VAULT_PATH / directory).resolve() if directory else VAULT_PATH.resolve()
    if not target.exists() or not target.is_dir():
        return []
    return [p.relative_to(VAULT_PATH).as_posix() for p in sorted(target.rglob("*.md"))]


def _format_skill_summary(
    skill: SkillRecord,
    matched: list[str] | None = None,
    score: int | None = None,
) -> str:
    lines = [
        f"**{skill.skill_id}**",
        f"source: {skill.source}",
        f"name: {skill.name}",
        f"path: {skill.path}",
        f"category: {skill.category}",
    ]
    if skill.trigger:
        lines.append(f"trigger: {skill.trigger}")
    if skill.targets:
        lines.append(f"targets: {', '.join(skill.targets)}")
    if score is not None:
        lines.append(f"score: {score}")
    if matched:
        lines.append(f"matched: {', '.join(matched)}")
    if skill.description:
        lines.append(f"description: {skill.description}")
    return "\n".join(lines)

# ─── Tool Handlers ────────────────────────────────────────────────────────────

async def handle_tool_call(name: str, arguments: dict) -> str:

    if name == "search_memory":
        try:
            # When agent_id is provided, search both the shared vault and the
            # agent's private namespace. Without a namespace filter the shared
            # search already covers agent namespaces, so only a namespace-scoped
            # search needs the private one added.
            agent_id = arguments.get("agent_id", "").strip()
            namespace = arguments.get("namespace")
            namespaces = None
            if namespace:
                namespaces = [namespace]
                if agent_id:
                    namespaces.append(f"agent_{agent_id.lower().replace(' ', '_')}")

            result = await _engine_search(
                query=arguments["query"],
                k=arguments.get("k", 5),
                namespaces=namespaces,
            )
            results = result.get("results", [])
            if not results:
                return "No relevant context found in vault."
            parts = []
            grounding = result.get("grounding", {})
            if grounding.get("verdict", "grounded") != "grounded":
                parts.append(
                    f"Weak match ({grounding.get('verdict')}: {grounding.get('reason')}). "
                    "These are the closest notes; check them before relying on them."
                )
            for i, r in enumerate(results, 1):
                score = r.get("similarity", r.get("score", 0))
                source = r.get("citation") or r.get("path") or r.get("source", "unknown")
                text = r.get("text", "").strip()
                parts.append(f"**[{i}] {source}** (similarity: {score:.2f})\n{text}")
            return "\n\n---\n\n".join(parts)
        except httpx.TimeoutException:
            return f"Search timed out at {ENGINE_URL}. The engine is up but busy; try again."
        except httpx.HTTPStatusError as e:
            return f"Engine at {ENGINE_URL} returned an error: {e.response.status_code} {e.response.text[:200]}"
        except Exception as e:
            return (
                f"Engine not reachable at {ENGINE_URL}.\n"
                f"Start it with: {ECE} start\n"
                f"Error: {e}"
            )

    elif name == "compile_context":
        try:
            agent_id = arguments.get("agent_id", "").strip()
            namespace = arguments.get("namespace")
            namespaces = None
            if namespace:
                namespaces = [namespace]
                if agent_id:
                    namespaces.append(f"agent_{agent_id.lower().replace(' ', '_')}")

            pack = await _engine_compile_context(
                query=arguments["query"],
                token_budget=arguments.get("token_budget", 2000),
                namespaces=namespaces,
                path_prefix=arguments.get("path_prefix"),
                mode=arguments.get("mode", "balanced"),
            )
            return pack.get("compiled_text") or "No verified context found in vault."
        except httpx.TimeoutException:
            return f"Context compile timed out at {ENGINE_URL}. The engine is up but busy; try again."
        except httpx.HTTPStatusError as e:
            return f"Engine at {ENGINE_URL} returned an error: {e.response.status_code} {e.response.text[:200]}"
        except Exception as e:
            return (
                f"Engine not reachable at {ENGINE_URL}.\n"
                f"Start it with: {ECE} start\n"
                f"Error: {e}"
            )

    elif name == "store":
        content = arguments.get("content", "").strip()
        source = arguments.get("source") or CLIENT.get() or "conversation"
        origin = arguments.get("origin", "").strip()
        agent_id = arguments.get("agent_id", "").strip()
        if not content:
            return "Nothing to store."

        # Agent-private writes go to vault/Agents/{agent_id}/ and are indexed
        # under the agent_{id} namespace — isolated from the shared vault.
        # Shared writes (no agent_id) go through the normal classifier pipeline.
        if agent_id:
            from datetime import datetime as _dt, timezone as _tz
            safe_id = agent_id.lower().replace(" ", "_")
            agent_dir = VAULT_PATH / "Agents" / safe_id
            agent_dir.mkdir(parents=True, exist_ok=True)
            now = _dt.now(_tz.utc).replace(tzinfo=None)
            date_stamp = now.strftime("%Y-%m-%d")
            target = agent_dir / f"memory-{date_stamp}.md"
            ts = now.isoformat()
            clean_origin = re.sub(r"[\]\r\n]+", " ", origin).strip()[:160]
            origin_part = f" [origin={clean_origin}]" if clean_origin else ""
            with file_lock(target), target.open("a", encoding="utf-8") as f:
                f.write(f"- [{ts}] [source={source}]{origin_part} — {content}\n")
            # No reindex call: the engine's file watcher indexes this file within seconds.
            return (
                f"Stored in **agent private memory** ({safe_id}).\n"
                f"Namespace: agent_{safe_id}\n"
                f"File: Agents/{safe_id}/{target.name}"
                + (f"\nOrigin: {clean_origin}" if clean_origin else "")
            )

        result = classify(content)
        tier = result.tier

        try:
            if already_saved(content, tier, VAULT_PATH, result.category):
                return "Already saved: this exact text is in memory. Nothing was added."
            target = write_to_tier(
                content=content,
                tier=tier,
                vault=VAULT_PATH,
                category=result.category,
                source=source,
                origin=origin,
            )
            # No reindex call: the engine's file watcher indexes this file within seconds.

            tier_label = {
                MemoryTier.CACHE: "session noise (cleared tonight)",
                MemoryTier.SHORT_TERM: "short-term (stays searchable; after 30 days it ranks lower)",
                MemoryTier.LONG_TERM: "long-term (permanent)",
            }[tier]

            return (
                f"Stored as **{tier_label}**.\n"
                f"Category: {result.category} (confidence: {result.confidence:.0%})\n"
                f"File: {target.relative_to(VAULT_PATH).as_posix()}"
                + (f"\nOrigin: {origin[:160]}" if origin else "")
            )
        except Exception as e:
            return f"Failed to store: {e}"

    elif name == "read_vault_file":
        try:
            return _read_vault_file(arguments["path"])
        except FileNotFoundError as e:
            return f"File not found: {e}"
        except Exception as e:
            return f"Error: {e}"

    elif name == "list_vault":
        files = _list_vault(arguments.get("directory", ""))
        return "\n".join(files) if files else "No markdown files found."

    elif name == "migrate_history":
        export_path = arguments.get("export_path", "").strip()
        provider = arguments.get("provider", "auto")
        output_name = arguments.get("output_name")

        if not export_path:
            return "export_path is required."

        try:
            repo_root = Path(__file__).parent.parent
            sys.path.insert(0, str(repo_root))

            from migration.classifier import Classifier
            from migration.writer import write_analysis

            if provider == "auto":
                from migration.parsers import auto_detect
                parser = auto_detect(export_path)
                if not parser:
                    return (
                        "Could not auto-detect provider.\n"
                        "Specify provider explicitly: chatgpt, claude, or gemini."
                    )
            else:
                from migration.parsers import PARSERS
                if provider not in PARSERS:
                    return f"Unknown provider: {provider}. Options: chatgpt, claude, gemini, auto"
                parser = PARSERS[provider](export_path)

            summary = parser.parse()
            Classifier().classify_batch(summary.conversations)
            output = write_analysis(summary, VAULT_PATH, output_name)

            from collections import Counter
            cats = Counter(c.category for c in summary.conversations)
            top_cats = "\n".join(
                f"  {count:4d}  {cat}" for cat, count in cats.most_common(5)
            )

            return (
                f"Migration complete.\n"
                f"Provider: {summary.provider}\n"
                f"Conversations: {summary.total}\n"
                f"Date range: {summary.date_range[0]} → {summary.date_range[1]}\n"
                f"Top categories:\n{top_cats}\n"
                f"Output: vault/Migration/{output.name}\n"
                f"Size: {output.stat().st_size // 1024} KB"
            )
        except Exception as e:
            return f"Migration failed: {e}"

    elif name == "list_skills":
        query = arguments.get("query", "").strip().lower()
        source = arguments.get("source", "").strip().lower()
        category = arguments.get("category", "").strip().lower()
        target = arguments.get("target", "").strip().lower()
        limit = max(1, min(int(arguments.get("limit", 25)), 100))

        skills = []
        for skill in _discover_skills():
            if source and skill.source != source:
                continue
            if category and skill.category.lower() != category:
                continue
            if target and target not in " ".join(
                [skill.name, skill.description, " ".join(skill.targets)]
            ).lower():
                continue
            if query:
                haystack = " ".join(
                    [skill.skill_id, skill.name, skill.description, skill.body[:2000]]
                ).lower()
                if query not in haystack:
                    continue
            skills.append(skill)

        if not skills:
            return "No skills matched the filters."

        parts = [_format_skill_summary(skill) for skill in skills[:limit]]
        return f"Registered skills: {len(skills)} match(es)\n\n" + "\n\n---\n\n".join(parts)

    elif name == "read_skill":
        skill = _find_skill(
            skill_id=arguments.get("skill_id", ""),
            name=arguments.get("name", ""),
            source=arguments.get("source", ""),
        )
        if not skill:
            return "Skill not found. Use list_skills first."
        return (
            f"# {skill.name}\n\n"
            f"- skill_id: `{skill.skill_id}`\n"
            f"- source: `{skill.source}`\n"
            f"- path: `{skill.path}`\n"
            f"- category: `{skill.category}`\n"
            f"- trigger: `{skill.trigger or 'n/a'}`\n"
            f"- targets: `{', '.join(skill.targets) if skill.targets else 'n/a'}`\n\n"
            f"{skill.body}"
        )

    elif name == "resolve_skills":
        task = arguments.get("task", "").strip()
        agent = arguments.get("agent", "").strip()
        target = arguments.get("target", "").strip()
        limit = max(1, min(int(arguments.get("limit", 8)), 20))

        matches = _resolve_skill_matches(task=task, agent=agent, target=target, limit=limit)
        if not matches:
            return "No relevant skills matched. Try list_skills with a broader query."

        parts = [
            _format_skill_summary(skill, matched=matched, score=score)
            for skill, score, matched in matches
        ]
        return (
            f"Recommended skills for task: {task}\n"
            f"agent: {agent or 'n/a'}\n"
            f"target: {target or 'n/a'}\n\n"
            + "\n\n---\n\n".join(parts)
        )

    elif name == "register_agent":
        agent_id = arguments.get("agent_id", "").strip().lower().replace(" ", "_")
        display_name = arguments.get("name", agent_id).strip()
        host = arguments.get("host", "").strip()
        personality = arguments.get("personality", "").strip()

        if not agent_id:
            return "Error: agent_id is required."

        import datetime
        now = datetime.datetime.utcnow().isoformat() + "Z"

        # Create private vault namespace
        agent_dir = VAULT_PATH / "Agents" / agent_id
        agent_dir.mkdir(parents=True, exist_ok=True)

        # Write personality if provided
        if personality:
            soul_path = agent_dir / "SOUL.md"
            with file_lock(soul_path):
                old = soul_path.read_text(encoding="utf-8") if soul_path.exists() else ""
                if old.strip() != personality:
                    keep_replaced(VAULT_PATH, f"Agents/{agent_id}/SOUL.md", old)
                atomic_write_text(soul_path, personality)

        # Update registry
        registry = _read_registry()
        existing = registry.get("agents", {}).get(agent_id, {})
        registry.setdefault("agents", {})[agent_id] = {
            "name": display_name,
            "host": host or existing.get("host", "unknown"),
            "registered_at": existing.get("registered_at", now),
            "last_seen": now,
            "namespace": f"vault/Agents/{agent_id}/",
        }
        _write_registry(registry)

        return (
            f"Agent '{display_name}' registered (id={agent_id}).\n"
            f"Private namespace: vault/Agents/{agent_id}/\n"
            f"Last seen: {now}\n"
            f"{'SOUL.md written.' if personality else 'No personality provided — add vault/Agents/' + agent_id + '/SOUL.md manually.'}\n\n"
            f"Next: call bootstrap_agent(agent='{display_name}', agent_id='{agent_id}') to load your context."
        )

    elif name == "list_agents":
        registry = _read_registry()
        agents = registry.get("agents", {})
        if not agents:
            return "No agents registered yet. Call register_agent() to add one."
        lines = ["# Registered Agents\n"]
        for aid, info in agents.items():
            lines.append(
                f"## {info.get('name', aid)} (id={aid})\n"
                f"- host: {info.get('host', 'unknown')}\n"
                f"- namespace: {info.get('namespace', f'vault/Agents/{aid}/')}\n"
                f"- registered: {info.get('registered_at', 'unknown')}\n"
                f"- last_seen: {info.get('last_seen', 'unknown')}\n"
            )
        return "\n".join(lines)

    elif name == "pre_compaction_save":
        agent_id = arguments.get("agent_id", "").strip().lower().replace(" ", "_")
        context_summary = arguments.get("context_summary", "").strip()
        next_actions = arguments.get("next_actions", "").strip()

        if not agent_id or not context_summary:
            return "Error: agent_id and context_summary are required."

        import datetime
        now = datetime.datetime.utcnow().isoformat() + "Z"

        agent_dir = VAULT_PATH / "Agents" / agent_id
        agent_dir.mkdir(parents=True, exist_ok=True)

        section = f"## Snapshot {now}\n\n### Context Summary\n\n{context_summary}\n"
        if next_actions:
            section += f"\n### Next Actions\n\n{next_actions}\n"

        # Append, never overwrite: this file holds the agent's whole session history.
        snapshot_path = agent_dir / "LAST_SESSION.md"
        with file_lock(snapshot_path):
            old = snapshot_path.read_text(encoding="utf-8") if snapshot_path.exists() else ""
            if not old.strip():
                old = f"# Last Session Snapshots ({agent_id})\n"
            atomic_write_text(snapshot_path, old.rstrip() + "\n\n" + section)

        # Update last_seen in registry
        registry = _read_registry()
        if agent_id in registry.get("agents", {}):
            registry["agents"][agent_id]["last_seen"] = now
            _write_registry(registry)

        return (
            f"Context saved to vault/Agents/{agent_id}/LAST_SESSION.md\n"
            f"Timestamp: {now}\n"
            f"This snapshot will be loaded automatically on next bootstrap_agent(agent_id='{agent_id}')."
        )

    elif name == "bootstrap_agent":
        agent = arguments.get("agent", "").strip()
        task = arguments.get("task", "").strip()
        target = arguments.get("target", "").strip()
        reason = arguments.get("reason", "startup").strip() or "startup"
        limit = max(1, min(int(arguments.get("limit", 6)), 12))
        agent_id = arguments.get("agent_id", "").strip()

        ensure_state_files(VAULT_PATH)
        working_set = read_working_set(VAULT_PATH)
        handoff = read_handoff(VAULT_PATH)
        freshness = refresh_freshness_report(VAULT_PATH, write=False)
        stale_entries = [item for item in freshness["entries"] if item["freshness"] != "fresh"]

        effective_task = task or working_set["mission"] or working_set["summary"] or agent
        matches = _resolve_skill_matches(task=effective_task, agent=agent, target=target, limit=limit)
        skill_lines = []
        for skill, score, matched in matches:
            skill_lines.append(
                f"- {skill.skill_id} ({skill.source})"
                f" — score {score}, matched: {', '.join(matched) if matched else 'general'}"
            )

        search_query = " | ".join(part for part in [effective_task, target, agent] if part).strip() or agent
        priority_lines = "\n".join(f"- {item}" for item in working_set["priorities"]) or "- No priorities set."
        next_action_lines = "\n".join(f"- {item}" for item in handoff["next_actions"]) or "- No next actions recorded."
        # Other chats may be in the middle of something else: name their work, the file has all of it.
        earlier_lines = []
        for entry in handoff["earlier"][:4]:
            title, _, text = entry.removeprefix("### ").partition("\n")
            gist = " ".join(re.sub(r"(?m)^#### .*$", "", text.split("#### Next Actions")[0]).split())
            earlier_lines.append(f"- {title}: {gist[:200]}{'…' if len(gist) > 200 else ''}")
        earlier_block = "### Earlier Handoffs (whole in vault://core/session-handoff)\n" + "\n".join(earlier_lines) + "\n\n" if earlier_lines else ""
        stale_lines = "\n".join(
            f"- {item['path']} — {item['freshness']} ({item['notes']})"
            for item in stale_entries[:8]
        ) or "- No stale core files detected."

        # If the agent has a private namespace, load personality + surface memory files.
        agent_private_section = ""
        if agent_id:
            import datetime
            safe_id = agent_id.lower().replace(" ", "_")
            agent_dir = VAULT_PATH / "Agents" / safe_id
            agent_dir.mkdir(parents=True, exist_ok=True)

            # Update last_seen in registry
            registry = _read_registry()
            if safe_id in registry.get("agents", {}):
                registry["agents"][safe_id]["last_seen"] = datetime.datetime.utcnow().isoformat() + "Z"
                _write_registry(registry)

            # Load personality files inline
            personality_sections = []
            for fname in ["SOUL.md", "IDENTITY.md", "USER.md"]:
                fpath = agent_dir / fname
                if fpath.exists():
                    content = fpath.read_text(encoding="utf-8").strip()
                    if content:
                        personality_sections.append(f"### {fname}\n{content}")

            # Surface LAST_SESSION.md first, then other memory files
            last_session = agent_dir / "LAST_SESSION.md"
            other_files = sorted(
                [p for p in agent_dir.glob("*.md")
                 if p.name not in {"SOUL.md", "IDENTITY.md", "USER.md", "LAST_SESSION.md"}]
            )
            file_list = []
            if last_session.exists():
                file_list.append(f"- Agents/{safe_id}/LAST_SESSION.md  ← last session snapshot")
            file_list += [f"- Agents/{safe_id}/{p.name}" for p in other_files[-4:]]

            personality_block = "\n\n".join(personality_sections)
            files_block = "\n".join(file_list) or "- No private files yet."

            agent_private_section = (
                f"\n## Agent Identity ({safe_id})\n"
                + (f"{personality_block}\n" if personality_block else "- No personality files found. Add SOUL.md to vault/Agents/{safe_id}/\n")
                + f"\n## Agent Private Files\n{files_block}\n"
            )

        return (
            f"# ECE Bootstrap\n\n"
            f"agent: {agent}\n"
            f"agent_id: {agent_id or 'shared'}\n"
            f"reason: {reason}\n"
            f"task: {task or effective_task or 'n/a'}\n"
            f"target: {target or 'n/a'}\n\n"
            f"## Load These Resources First\n"
            f"- vault://core/soul\n"
            f"- vault://core/user\n"
            f"- vault://core/company-soul\n"
            f"- vault://core/active-context\n"
            f"- vault://core/session-handoff\n"
            f"- vault://core/freshness\n"
            f"- vault://archive/memory\n\n"
            f"## Working Set Snapshot\n"
            f"- active_project: {working_set['metadata'].get('active_project', 'n/a') or 'n/a'}\n"
            f"- mission: {working_set['mission'] or 'n/a'}\n"
            f"- summary: {working_set['summary'] or 'n/a'}\n\n"
            f"### Current Priorities\n"
            f"{priority_lines}\n\n"
            f"### Latest Handoff ({handoff['metadata'].get('updated_by', 'n/a')})\n"
            f"{handoff['summary'] or 'n/a'}\n\n"
            f"### Next Actions\n"
            f"{next_action_lines}\n\n"
            f"{earlier_block}"
            f"## First Memory Search\n"
            f"- search_memory(query=\"{search_query}\")\n\n"
            f"## Recommended Skills\n"
            f"{chr(10).join(skill_lines) if skill_lines else '- No direct skill matches found yet.'}\n\n"
            f"## Freshness Warnings\n"
            f"{stale_lines}\n\n"
            f"## Operating Order\n"
            f"1. Read the core identity files plus active-context, session-handoff, and freshness.\n"
            f"2. Run the first memory search.\n"
            f"3. Call read_skill() on each recommended skill before planning.\n"
            f"4. If this is a post-compact recovery, trust the working set and handoff before old chat fragments.\n"
            f"5. Store durable preferences with store(), update_working_set(), record_handoff(), or verify_vault_file()."
            + agent_private_section
        )

    elif name == "update_working_set":
        try:
            path = write_working_set(
                VAULT_PATH,
                project=arguments.get("project", ""),
                mission=arguments.get("mission", ""),
                summary=arguments.get("summary", ""),
                priorities=arguments.get("priorities"),
                constraints=arguments.get("constraints"),
                open_questions=arguments.get("open_questions"),
                next_actions=arguments.get("next_actions"),
                files=arguments.get("files"),
                source=arguments.get("source") or CLIENT.get() or "agent",
            )
            return (
                "Updated active working set.\n"
                f"File: {path.relative_to(VAULT_PATH).as_posix()}\n\n"
                f"{_read_vault_file(ACTIVE_CONTEXT_PATH)}"
            )
        except Exception as e:
            return f"Failed to update working set: {e}"

    elif name == "record_handoff":
        try:
            path = write_session_handoff(
                VAULT_PATH,
                summary=arguments.get("summary", ""),
                next_actions=arguments.get("next_actions"),
                changed_files=arguments.get("changed_files"),
                open_questions=arguments.get("open_questions"),
                risks=arguments.get("risks"),
                source=arguments.get("source") or CLIENT.get() or "agent",
            )
            latest, _, _ = _read_vault_file(SESSION_HANDOFF_PATH).partition(f"\n{EARLIER}\n")
            kept = len(read_handoff(VAULT_PATH)["earlier"])
            return (
                "Recorded session handoff.\n"
                f"File: {path.relative_to(VAULT_PATH).as_posix()}\n"
                f"Earlier handoffs kept below it: {kept}\n\n"
                f"{latest}"
            )
        except Exception as e:
            return f"Failed to record handoff: {e}"

    elif name == "verify_vault_file":
        try:
            path = mark_vault_file_verified(
                VAULT_PATH,
                relative_path=arguments.get("path", ""),
                status=arguments.get("status", "active"),
                note=arguments.get("note", ""),
                review_after_days=arguments.get("review_after_days"),
                source=arguments.get("source") or CLIENT.get() or "agent",
            )
            return (
                "Verified vault file freshness.\n"
                f"File: {path.relative_to(VAULT_PATH).as_posix()}"
            )
        except FileNotFoundError as e:
            return f"File not found: {e}"
        except Exception as e:
            return f"Failed to verify vault file: {e}"

    elif name == "freshness_report":
        try:
            report = refresh_freshness_report(
                VAULT_PATH,
                stale_days=max(1, int(arguments.get("stale_days", 7))),
                write=bool(arguments.get("write", True)),
            )
            counts = report["counts"]
            return (
                f"Freshness report generated.\n"
                f"fresh={counts['fresh']} stale={counts['stale']} missing={counts['missing']}\n\n"
                f"{report['markdown']}"
            )
        except Exception as e:
            return f"Failed to generate freshness report: {e}"

    elif name == "sync_skills":
        try:
            from skill_adapter import sync_skills, import_from_runtimes, ADAPTERS
            runtimes_arg = arguments.get("runtimes") or []
            runtimes = [r for r in runtimes_arg if r in ADAPTERS] or None
            dry_run = bool(arguments.get("dry_run", False))
            reverse = bool(arguments.get("reverse", False))

            if reverse:
                results = import_from_runtimes(
                    runtimes=runtimes,
                    vault_skills_path=VAULT_PATH / "Skills",
                    dry_run=dry_run,
                    verbose=False,
                )
                lines = ["Imported skills from runtimes into vault/Skills/\n"]
            else:
                results = sync_skills(
                    runtimes=runtimes,
                    source=VAULT_PATH / "Skills",
                    dry_run=dry_run,
                    verbose=False,
                )
                lines = [f"{'[DRY RUN] ' if dry_run else ''}Skill sync complete\n"]

            for runtime, runtime_results in results.items():
                written = sum(1 for r in runtime_results if r.action == "write")
                unchanged = sum(1 for r in runtime_results if r.action == "unchanged")
                dry = sum(1 for r in runtime_results if r.action == "dry_run")
                errors = [r for r in runtime_results if r.action == "error"]
                parts = []
                if dry_run:
                    parts.append(f"{dry} would write")
                else:
                    parts.append(f"{written} written, {unchanged} unchanged")
                if errors:
                    parts.append(f"{len(errors)} errors")
                lines.append(f"  {runtime}: {', '.join(parts)}")
                for e in errors:
                    lines.append(f"    ERROR {e.skill_slug}: {e.error}")

            return "\n".join(lines)
        except Exception as e:
            return f"Failed to sync skills: {e}"

    return f"Unknown tool: {name}"

# ─── Resource Handler ─────────────────────────────────────────────────────────

async def handle_resource_read(uri: str) -> str:
    relative = RESOURCE_FILE_MAP.get(uri)
    if not relative:
        raise ValueError(f"Unknown resource: {uri}")
    try:
        return _read_vault_file(relative)
    except FileNotFoundError:
        return f"# Not configured yet\n\nFill in `vault/{relative}` with your details."

# ─── Shared JSON-RPC Handler ──────────────────────────────────────────────────

async def handle_jsonrpc(request: dict) -> dict | None:
    """Process one MCP JSON-RPC message. Returns response dict or None (for notifications)."""
    req_id = request.get("id")
    method = request.get("method", "")
    params = request.get("params", {})

    if method == "initialize":
        if name := _client_name((params.get("clientInfo") or {}).get("name")):
            CLIENT.set(name)
        return {
            "jsonrpc": "2.0", "id": req_id,
            "result": {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {"tools": {}, "resources": {}},
                "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
                "instructions": SERVER_INSTRUCTIONS,
            }
        }

    elif method == "tools/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS}}

    elif method == "tools/call":
        _connected()
        result_text = await handle_tool_call(
            params.get("name", ""),
            params.get("arguments", {})
        )
        return {
            "jsonrpc": "2.0", "id": req_id,
            "result": {
                "content": [{"type": "text", "text": result_text}],
                "isError": False
            }
        }

    elif method == "resources/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"resources": RESOURCES}}

    elif method == "resources/read":
        uri = params.get("uri", "")
        try:
            content = await handle_resource_read(uri)
            return {
                "jsonrpc": "2.0", "id": req_id,
                "result": {
                    "contents": [{"uri": uri, "mimeType": "text/markdown", "text": content}]
                }
            }
        except Exception as e:
            return {
                "jsonrpc": "2.0", "id": req_id,
                "error": {"code": -32600, "message": str(e)}
            }

    elif method == "notifications/initialized":
        return None  # No response for notifications

    else:
        return {
            "jsonrpc": "2.0", "id": req_id,
            "error": {"code": -32601, "message": f"Method not found: {method}"}
        }

# ─── Transport: stdio ─────────────────────────────────────────────────────────

async def run_stdio() -> None:
    """Local transport. Claude Code / Claude Desktop spawns this as a child process."""
    while True:
        try:
            line = await asyncio.to_thread(sys.stdin.readline)      # waiting here must not stop the rest
        except EOFError:
            break
        if not line:
            break
        line = line.strip()
        if not line:
            continue
        try:
            request = json.loads(line)
        except json.JSONDecodeError:
            continue

        response = await handle_jsonrpc(request)
        if response is not None:
            sys.stdout.write(json.dumps(response) + "\n")
            sys.stdout.flush()

# ─── Transport: Streamable HTTP ───────────────────────────────────────────────

async def run_http(port: int) -> None:
    """
    Network transport — MCP over HTTP (Streamable HTTP, MCP spec 2025-03-26).

    Run this on a NAS or server. Any AI on your LAN connects via URL.
    Protect with OMNI_MCP_KEY env var (Bearer token).

    Why this exists:
      stdio requires the MCP server to run on the same machine as the AI client.
      HTTP lets one ECE instance serve every machine on your network.
      One vault. One memory. Accessible from laptop, desktop, and agents alike.
    """
    if not _HTTP_TRANSPORT_AVAILABLE:
        print(
            "ERROR: HTTP transport requires fastapi and uvicorn.\n"
            "Install with: pip install fastapi uvicorn",
            file=sys.stderr
        )
        sys.exit(1)

    # Without a key only this machine can connect: the vault is private.
    host = os.environ.get("OMNI_MCP_HOST") or ("0.0.0.0" if MCP_KEY else "127.0.0.1")
    if not MCP_KEY and not is_local(host):
        print(f"ERROR: listening on {host} without a key would show the vault to the whole network.\n"
              "Set OMNI_MCP_KEY (or mcp-start --key).", file=sys.stderr)
        sys.exit(1)

    app = FastAPI(title="ECE MCP", version=SERVER_VERSION)
    app.add_middleware(LocalGuard, check_host=is_local(host))

    def _verify_auth(authorization: str | None) -> None:
        """Enforce Bearer token when OMNI_MCP_KEY is set. Open mode if not set."""
        if not MCP_KEY:
            return  # No key: run_http only listens on this machine
        if not authorization or not authorization.startswith("Bearer "):
            raise HTTPException(status_code=401, detail="Authorization header required")
        if not hmac.compare_digest(authorization[len("Bearer "):].encode(), MCP_KEY.encode()):
            raise HTTPException(status_code=403, detail="Invalid token")

    @app.post("/mcp")
    async def mcp_endpoint(request: Request) -> JSONResponse:
        _verify_auth(request.headers.get("Authorization"))
        try:
            body = await request.json()
        except Exception:
            raise HTTPException(status_code=400, detail="Invalid JSON")

        CLIENT.set(_client_name(request.headers.get("User-Agent", "").split("/")[0]))
        response = await handle_jsonrpc(body)
        if response is None:
            return JSONResponse({})
        return JSONResponse(response)

    @app.get("/health")
    async def health() -> JSONResponse:
        return JSONResponse({"status": "ok", "server": SERVER_NAME, "version": SERVER_VERSION})

    print(f"ECE MCP — HTTP transport")
    print(f"Listening on http://{host}:{port}/mcp")
    print(f"Auth: {'enabled (OMNI_MCP_KEY set)' if MCP_KEY else 'none, this machine only (set OMNI_MCP_KEY to open it to your network)'}")
    print(f"Vault: {VAULT_PATH}")
    print(f"Engine: {ENGINE_URL}")

    config = uvicorn.Config(app, host=host, port=port, log_level="warning")
    server = uvicorn.Server(config)
    await server.serve()

# ─── Entry Point ──────────────────────────────────────────────────────────────

async def main() -> None:
    parser = argparse.ArgumentParser(description="ECE MCP Server")
    parser.add_argument(
        "--transport",
        choices=["stdio", "http"],
        default="stdio",
        help="stdio (default, local) or http (network/NAS)"
    )
    parser.add_argument(
        "--port",
        type=int,
        default=MCP_DEFAULT_PORT,
        help=f"Port for HTTP transport (default: {MCP_DEFAULT_PORT})"
    )
    args = parser.parse_args()

    if args.transport == "http":
        await run_http(args.port)
    else:
        await run_stdio()


if __name__ == "__main__":
    if os.name == "nt":      # Windows would use its old alphabet and break accents
        for stream in (sys.stdin, sys.stdout, sys.stderr):
            if stream is not None:
                stream.reconfigure(encoding="utf-8", errors="replace")
    asyncio.run(main())
