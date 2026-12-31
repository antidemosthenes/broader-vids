---
name: broader-vids-reset
description: Reset Broader Vids preferences, ratings, exclusions and history. Use for a fresh profile that retains tools and Bilibili sign-in.
---

> **Claude Code:** Read [the Claude host guide](../claude-host.md) and follow it instead of the Codex-specific instructions below.

# Reset Broader Vids

Keep launcher and PowerShell commands internal. Use chat requests, host skill names and verified links in replies.

## Preview the selected profile

1. Resolve the plugin root two directories above this skill.
2. Use `node <absolute-plugin-root>/bin/broader-vids.cjs`. Run `data show` to locate the profile.
3. Honor an explicit directory. Pass its exact absolute `--data-dir` before every subsequent command.
4. Run `reset` without apply flags. Report the absolute target, estimated size, removals, retained items, unknown files and blockers.

| Effect | Scope |
| --- | --- |
| Remove | Preferences, weights, ratings, exclusions, histories, results, evidence, recovery files, notification settings and delivery history |
| Preserve | Selected directory, installed tools, transcription models, sign-in, external exports, unknown files and shared caches |

The host can redirect `LOCALAPPDATA`. Never substitute the terminal's default or a different profile.

## Check authorization and blockers

- Require an explicit Reset request for the target in the preview. A question or implementation request gives no removal authority.
- If intent is unclear, ask after the preview. Do not repeat an explicit authorization merely because flags are necessary.
- Stop only the verified dashboard with `dashboard stop` before applying. Wait for process exit if busy.
- Never cancel active recommendations or sign-in to force removal. Preserve live and uncertain locks.
- Preserve unknown files. Exclude them from deletion commands.

## Apply the requested action

Run `reset --apply --confirm-path ABSOLUTE_PATH` through the Node launcher. Use the same directory and exact preview path.

| Result | Response |
| --- | --- |
| `completed` or `absent` | Report the actual result. Offer [setup](../broader-vids-setup/SKILL.md) to select interests or import preferences. |
| Partial result or error | Explain the failure. Report the remaining data. Preserve remaining files. |

Do not uninstall the plugin or remove shared caches.
