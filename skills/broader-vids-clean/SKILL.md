---
name: broader-vids-clean
description: Remove all managed Broader Vids profile data and local tools. Use only for complete removal. Keep the plugin installed.
---

> **Claude Code:** Read [the Claude host guide](../claude-host.md) and follow it instead of the Codex-specific instructions below.

# Clean Broader Vids data

Keep launcher and PowerShell commands internal. Use chat requests, host skill names and verified links in replies.

## Preview the selected profile

1. Resolve the plugin root two directories above this skill.
2. Use `node <absolute-plugin-root>/bin/broader-vids.cjs`. Run `data show` to locate the profile.
3. Honor an explicit directory. Pass its exact absolute `--data-dir` before every subsequent command.
4. Run `clean` without apply flags. Report the absolute target, estimated size, removals, retained items, unknown files and blockers.

| Effect | Scope |
| --- | --- |
| Remove | Entire managed directory, including tools, preferences, histories, recovery files, notifications and local sign-in |
| Preserve | Plugin, external exports and shared npm and UV caches |

The host can redirect `LOCALAPPDATA`. Never substitute the terminal's default or a different profile.

## Check authorization and blockers

- Require an explicit Clean request for the target in the preview. A question or implementation request gives no removal authority.
- If intent is unclear, ask after the preview. Do not repeat an explicit authorization merely because flags are necessary.
- Stop only the verified dashboard with `dashboard stop` before applying. Wait for process exit if busy.
- Never cancel active recommendations or sign-in to force removal. Preserve live and uncertain locks.
- If unknown files block Clean, ask the user to relocate them. Never remove them to bypass the block.

## Apply the requested action

Run `clean --apply --confirm-path ABSOLUTE_PATH` through the Node launcher. Use the same directory and exact preview path.

| Result | Response |
| --- | --- |
| `completed` or `absent` | Report the actual result. Offer [setup](../broader-vids-setup/SKILL.md) before later use. |
| Partial result or error | Explain the failure. Report the remaining data. Preserve remaining files. |

Do not uninstall the plugin or remove shared caches.
