---
name: quant-researcher
description: "Claude compatibility wrapper for the shared agent-agnostic Aerodrome/Base LP quant researcher skill. Use when working on LP research, pool/range selection, emission farming, LP NFT management, backtests, hedge sizing, dry-run reviews, live-operation safety, or troubleshooting. Load the canonical instructions from `.agents/skills/quant-researcher/SKILL.md` before acting."
---

# Quant Researcher Claude Wrapper

This is only a Claude middleware shim. The canonical skill is shared across agents at:

```text
../../../.agents/skills/quant-researcher/SKILL.md
```

Before doing any LP analysis or operation:

1. Read `../../../.agents/skills/quant-researcher/SKILL.md` completely.
2. Load the shared references from `../../../.agents/skills/quant-researcher/references/` according to that file.
3. Treat the shared `.agents` skill as the source of truth.

Do not duplicate or update operating instructions here. Keep this wrapper thin so Codex, Claude, Gemini, and other agents use the same LP research and management protocol.
