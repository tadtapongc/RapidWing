# AGENTS.md — RapidWing

Instructions for AI coding agents (Codex, Gemini, Cursor, Claude, OpenCode and others).

**The rules live in [CLAUDE.md](CLAUDE.md); read it first and follow it as written.** It is not
Claude-specific: environment, commands, import boundaries, single sources of truth, hard rules
and conventions apply to every agent. This file only adds what CLAUDE.md does not say.

Then read, as needed:

1. [docs/KNOWLEDGE_BASE.md](docs/KNOWLEDGE_BASE.md) — architecture, data flow, conventions, recipes.
2. [README.md](README.md) — user-facing usage.
3. Sibling repo `../RapidFOAM` is **read-only** from here; all coupling goes through
   `src/rapidwing/cfd/`.

For cluster work use the global `/slurm` skill; for session state use `.claude/HANDOFF.md`
(never commit it).
