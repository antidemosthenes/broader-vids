---
name: broader-vids-dashboard
description: Open, restart, inspect or stop the Broader Vids dashboard. Use for local feedback, preferences, exclusions and usage reports.
---

> **Claude Code:** Read [the Claude host guide](../claude-host.md) and follow it instead of the Codex-specific instructions below.

# Broader Vids dashboard

Keep launcher and PowerShell commands internal. Use chat requests, host skill names and verified links in replies.

## Select the profile

1. Use a local chat. For cloud sessions, direct the user to **Codex → Work in → This computer**.
2. Resolve the plugin root two directories above this skill.
3. Use `node <absolute-plugin-root>/bin/broader-vids.cjs`. Run `data show` for the saved directory.
4. Honor an explicit directory. Pass the same absolute `--data-dir` before each subsequent command.
5. Keep the profile outside the plugin. Never substitute another environment's default directory.

Use the [setup skill](../broader-vids-setup/SKILL.md) for a missing runtime.
Dashboard access needs no recommendation preflight or completed onboarding. Do not start a round just to show saved results.

## Run the requested action

| Request | Command | Result |
| --- | --- | --- |
| Open | `dashboard open` | Start or reuse this profile's server. Request the system browser. |
| Link or server only | `dashboard open --no-browser` | Start or reuse the server without a browser request. |
| Restart | `dashboard restart` | Wait for the verified server to stop. Start its replacement. |
| Inspect | `dashboard status` | Read the registered instance and URL. |
| Stop | `dashboard stop` | Stop only the verified server for this profile. Report the returned state. |

1. After open or restart, run `dashboard status` separately in the same directory.
2. Share the returned URL as a clickable link only for `running`. Never assume port 8765.
3. If Windows blocks process creation or the server stops, request host permission for persistent startup.
4. Retry the requested startup once after approval. Check status again. If permission or startup fails, report the failure and stop.

- `browser_opened: true` means the system accepted the request. It does not prove page rendering.
- For `browser_opened: false`, include the fallback message and verified link.
- Use an embedded browser only on request. Use the system browser if the embedded page stays blank or cannot attach.
- Check status before restarting an inaccessible server. Never reset a profile for a browser error.
- Closing the tab leaves the server active. Never stop a process by port or old PID alone.

## Guide the user

| Goal | Control or action |
| --- | --- |
| Review | Select **Recommendations** or optional **Calibration**. Save only explicit judgments. Opening the page creates no ratings. |
| Feedback reminder | After **Open dashboard and stop**, end the request. Saving ratings never authorizes an automatic restart. |
| Edit interests | Finish active work. Use **Preferences**. Preserve ratings and calibration. Request a new round after changes. |
| Import or export | Save edits before export. Follow [preference transfer](../../docs/WORKFLOW.md#preference-transfer). Import replaces manual creator lists. Check the preview for tag settings. Files without them preserve local rules. |
| Delivery | Use **Preferences → Notifications** for the active topic, failures and retries. Send a test or repeat a published list only on request. |
| Exclusions | Use **Exclusions → Bilibili → Tags** to remove or restore `视频翻译`. Manage imported bans on Bilibili. Sync preserves manual rules. |
| Usage | Select **Token usage** and a round, including paused or failed work. Report measured shares and missing counts. Reading usage starts no model calls. |

### Switch Bilibili accounts

1. Finish active Bilibili work. Select **Exclusions → Bilibili → Switch account**.
2. Ask the user to sign in manually. Ask them to keep the separate window open. Never request credentials or cookies.
3. Direct the user to select **I've signed in** on the dashboard.
4. Wait for verification. Broader Vids closes the window. Cancellation before activation preserves the previous session.

Preserve preferences and ratings. See [account recovery](../../docs/REFERENCE.md#switch-bilibili-accounts) for failures.
