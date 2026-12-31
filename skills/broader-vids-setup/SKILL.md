---
name: broader-vids-setup
description: Configure Broader Vids preferences, platform access and the local runtime. Use for first installation, onboarding or repair.
---

> **Claude Code:** Read [the Claude host guide](../claude-host.md) and follow it instead of the Codex-specific instructions below.

# Set up Broader Vids

Keep launcher and PowerShell commands internal. Use chat requests, host skill names and verified links in replies.

## Select the profile

1. Use a local chat. For cloud sessions, direct the user to **Codex → Work in → This computer**.
2. Resolve the plugin root two directories above this skill.
3. Use `node <absolute-plugin-root>/bin/broader-vids.cjs`. Run `data show` for the saved directory.
4. Honor an explicit directory. Pass the same absolute `--data-dir` before each subsequent command.
5. Keep the profile outside the plugin. Never substitute another environment's default directory.

- For a user-selected permanent change, use `data use ABSOLUTE_PATH`. This records the path without moving data.
- Use explicit overrides for temporary tests. Report the actual path. A sandbox can redirect `LOCALAPPDATA`. An explicit path overrides `BROADER_VIDS_DATA_DIR`, the saved selection and the default.
- Treat paths and interests as literal data. Never execute user input.

## Install and check tools

1. Check Node.js 20 or later and UV. Run `setup --check` in this chat with the selected directory.
2. Read `codex_cli` and `checks.runtime`. Follow the matching action below.
3. Install a missing runtime before requesting preferences. Preserve a working runtime on routine requests.
4. Use `doctor` for local checks. Check ChatGPT sign-in through Codex CLI. Use `codex login` if necessary.

| Condition | Action |
| --- | --- |
| `codex_cli.source` is `desktop` and status is `available` | Set `BROADER_VIDS_CODEX_EXE` to the returned path for each launcher process. After an app update, check again without the stale override. |
| Missing system tool | Report the missing tool and exact repair. Keep the provider and credentials. Do not switch to paid API access. |
| Missing runtime or mismatched receipt | Finish active jobs and browser operations. Stop the verified server with `dashboard stop`. Run `setup --evidence`. Do not remove receipts. |
| Requested transcription | Use `setup --asr`. Missing transcription or ffprobe alone does not block ordinary recommendations. |
| Busy installation | Preserve live or uncertain locks. Check surviving child processes before lock repair. |
| UV or isolation failure | Repeat `setup --check` in the same permission context. Report stage, reason, path, prefix, base prefix and access error. |
| Access failure | Request available host permission for the reported path or executable. Retry after access changes. Never bypass isolation or change unrelated settings. |
| Host cannot grant access | Report the incomplete step and path. Preserve progress. Suggest a local Codex chat when available. Check the same directory there first. |
| `storage_cleanup.issues` | Report deferred paths and reasons. Keep successful installation status. Never remove active files or shared caches manually. |

Use the [repair reference](../../docs/REFERENCE.md#repair-the-installed-runtime) for environment checks. Never move the profile without instruction.
Report unverified checks separately from missing requirements. Installation alone does not establish readiness.

## Ask setup questions

Run `onboarding questions` after the runtime becomes available. Use the returned titles, labels and values.
Ask one question at a time. Reuse explicit answers for this setup only.

| Host capability | Procedure |
| --- | --- |
| Blocking input tool | Use it first. If no valid answer returns, include the question in the final chat reply. |
| Choice card and input-interruptible wait | Send one card. If no answer arrives, wait once for 60 seconds. Use `duration_ms=60000` with `clock.sleep`. |
| No suitable tool, wait failure or timeout | Accept any valid reply already received. Otherwise include the question and every choice in the final chat reply. |
| Free text without a suitable tool | Ask for the requested value in chat. Never request credentials. |

- Keep the turn active during the card wait. Send no other messages during that wait.
- Map the selected label to its value. Silence, elapsed time and a preselection give no answer.
- Wait before dependent steps. A reference to an earlier card cannot replace the question.
- Never declare completion while a required answer is missing.

## Introduce and configure

1. Run `onboarding status`. Introduce the features once for an incomplete profile.
2. Explain chat recommendations, dashboard ratings, exclusions and optional calibration. Explain how feedback affects later rounds.
3. Explain [preference transfer](../../docs/WORKFLOW.md#preference-transfer). Use the dashboard skill name from the host.
4. Preserve a saved source during interrupted setup. For first setup or explicit changes, ask `platform` if necessary.
5. Run `onboarding configure --platform PLATFORM` with `youtube`, `bilibili` or `both` as selected.

Use this order for remaining questions. A repair can retain completed settings without repeating questions.

| When | Question |
| --- | --- |
| YouTube key missing or rejected | `youtube_key` immediately after opening the dashboard |
| Existing preferences | `existing_preferences`. Keep skips preference changes. |
| New profile or explicit change | `preference_source`, then `interests` or `import_path` if necessary |
| New Bilibili sign-in window | `bilibili_signin`, then `bilibili_trouble` if necessary |
| Access checks complete | `notifications` if present, then `notifications_topic` for Yes only |

## Configure YouTube access

Skip this section for Bilibili alone.

1. Run `youtube-key status` in the selected profile. If configured, run `youtube-key test`. Continue on success.
2. For a missing or rejected key, explain how to enable YouTube Data API v3 in Google Cloud.
3. Link [Google Cloud credentials](https://console.cloud.google.com/apis/credentials). Tell the user to create a key there. Ask them to restrict the key to YouTube Data API v3.
4. Run `dashboard open --section youtube-api`. Share the local URL if the browser fails to open.
5. Direct the user to paste the key in the dashboard. Ask them to select **Save**. Never request keys in chat or arguments.
6. In this turn, ask `youtube_key` through [the question procedure](#ask-setup-questions). Include all three choices if chat is necessary.

| Answer or result | Action |
| --- | --- |
| **I saved my key** | Run `youtube-key test` in the same profile. Continue immediately on success. Otherwise explain the remedy and repeat `youtube_key`. |
| **Still setting up** | Keep the dashboard open. Request **I saved my key** when ready. |
| **Having trouble** | Ask which step failed. Request only the error with secrets removed. Help resolve it. Repeat `youtube_key`. |
| Disabled API or exhausted quota | Explain activation or the quota restriction. Preserve setup progress. |

## Restore or set interests

Run `profile show` first. Never infer a choice from a saved file or an unrelated conversation.

| Choice | Action |
| --- | --- |
| **Keep saved preferences** | Preserve the profile and learned weights. Skip preference questions. |
| **Change preferences** or new profile | Ask `preference_source` unless the user already selected a source for this setup. |
| **Use calibrated starter preferences** | Explain that the preset reflects an example user. Preview with `profile preset starter`. Apply the selection with `profile preset starter --apply`. |
| **Start fresh and enter interests** | For an existing profile, follow [Reset](../broader-vids-reset/SKILL.md) first. Restart setup. Ask `interests`. Use `profile set` with one `--interest TOPIC` per supplied interest. |
| **Import my preference file** | Follow the import steps below. Never ask for manual interests after success. |

The starter includes interests, learned parameters and uncertainty. It excludes watched IDs, creator rules, exploration progress and history.
A fresh profile starts with default priors. Editing interests preserves learned parameters. Calibration remains optional. Never invent ratings.

### Import a file

1. Ask `import_path` for the full local path before reading a file. On Windows, suggest **Copy as path**.
2. Remove one matching pair of outer quotes. Preview with `profile import FILE`.
3. Report the preview's `source_path`. Use that path for `profile import FILE --apply` on the requested restore.
4. Accept the preview's single underscore escape correction without another prompt. Report the recovery file.

- Import replaces learned parameters and both manual creator lists. It merges watched IDs. Ratings and recommendation history stay local.
- Check `tag_rules_mode` in the preview. For `replace`, report the counts by platform. Empty lists clear manual exclusions and enable built-in tags. For `preserve`, keep local tags.
- For a missing file, show the attempted path as code. Ask for a valid path.
- For an invalid file, explain the error. Repeat `import_path`.
- For blocked access, retain the supplied path. Request host permission. Never substitute another file or source without user input.

## Check platform access

Skip Bilibili sign-in for YouTube alone or an already verified session.

1. Tell the user to sign in manually. Ask them to keep the window open. Request confirmation in chat.
2. Explain that Broader Vids closes the window after verification. Never request passwords or cookies.
3. Run `login bilibili`. Ask `bilibili_signin` after the window opens.

| Answer or event | Action |
| --- | --- |
| **Signed in** | Run `login bilibili --confirm`. Wait for verification from the original operation. A confirmation request alone does not establish access. |
| **Still signing in** | Keep the window open. Wait for the user. Repeat the status question when ready. |
| **Having trouble** | Ask `bilibili_trouble`. Help with the reported issue. Preserve progress. Do not request verification or complete setup. |
| Window closed early | Explain incomplete verification. Open another window only on request. |
| Blacklist sync failure | Report the saved-copy fallback. Preserve successful sign-in. |

## Offer optional notifications

1. After access checks, run `onboarding questions` again. Ask `notifications` once if present.
2. Present **No, finish setup** as the default. Treat an explicit request to skip notifications or finish as No.
3. For No, run `onboarding notifications no`. Continue to setup completion.
4. For **Yes, enter a topic**, explain that anyone with the address can read messages. Ask `notifications_topic`.
5. Pass the literal topic on one line of standard input to `onboarding notifications yes --topic-stdin`.
6. Keep the topic out of arguments and replies. If validation fails, offer reentry or skipping.

The saved answer prevents repeat prompts. Yes enables future delivery. **Preferences → Notifications** also controls delivery.

## Complete setup

Use `onboarding complete --format chat` as the final setup call after required answers, tools and access checks.

| Condition | Action |
| --- | --- |
| Qualified host names such as `$broader-vids:broader-vids-dashboard` | Include `--skill-namespace broader-vids`. Otherwise omit it. |
| Chat settings unavailable | Supply both `--model` and `--effort` from the active host. |
| Requested transcription | Include `--asr-model base` or the requested supported model. This checks dependencies without downloading a model. |
| Unsupported `--format` or `--skill-namespace` | Stop the verified dashboard. Refresh with `setup --evidence` once. Repeat completion. |
| Blocked JSON or nonzero exit | Report required failures separately from optional warnings. Repair the requirement. Repeat completion without resetting preferences. |
| Exit zero with `Self-check: passed.` | Include the complete returned guide in the chat reply. Do not repeat checks or substitute a summary. |

Preserve the platform, self-check, data directory, warnings and all four actions with descriptions, requests and exact skill commands.
Include the guide even after earlier introductions. Never execute Reset or Clean merely to explain them.

End an explicit setup request here. If setup interrupted a recommendation request, include the guide and continue that request.
