# Claude Code host guide

This guide is for Claude Code. Use it instead of the Codex-specific instructions in the five Broader Vids skill files.

## Host and engine rules

- Keep the user's selected profile stable. Run `data show` and pass its absolute path with `--data-dir` on every engine command.
- Resolve the plugin root from the installed skill path. Run the Node launcher from that root.
- Put `--host claude` before each engine subcommand. For example, run `node <plugin-root>/bin/broader-vids.cjs --host claude recommend`.
- The Node launcher handles `data show`, `data use`, `data reset`, `runtime cleanup`, `reset`, and `clean`. It consumes `--host` for these commands.
- Run `setup --host claude --evidence` only to install or repair the runtime. The Node setup command does not complete onboarding.
- Use Claude's active model and effort only when Claude exposes both values in the current session. Otherwise ask the user once for both values and wait. Never infer either value from Codex, an old setting, or a default.
- Pass the verified values with `--model MODEL --effort EFFORT` for setup completion and recommendation commands. The engine can also read `BROADER_VIDS_CLAUDE_MODEL` and `BROADER_VIDS_CLAUDE_EFFORT` when the user explicitly sets both values.
- Keep launcher commands internal. Report results and repair steps in ordinary chat.

## Setup

Use the setup skill's workflow as described here, with the engine's returned questions. Do not apply its Codex-specific host checks. Ask one question at a time. Do not invent interests, select a platform, or import a file without the user's answer.

Check Node.js, UV, Claude CLI, FFmpeg, yt-dlp, Pillow, and the selected platform access. Use the Node launcher setup command to install the runtime. Use `doctor` for diagnostics. Preserve a working profile during repair.

Successful setup removes obsolete managed runtimes and wheel copies. Report any `storage_cleanup.issues` without treating cleanup alone as an installation failure.

Use `onboarding questions`, `onboarding status`, `profile show`, and `onboarding configure` as required by the engine.
For YouTube or both platforms, follow [Configure YouTube access](broader-vids-setup/SKILL.md#configure-youtube-access) after platform selection.
Use `--host claude` for the key and dashboard commands. Never request keys in chat.
When you open the dashboard for key entry, immediately ask the `youtube_key` choice question. Use AskUserQuestion if available, or show all three choices in chat. Verify access after **I saved my key** and resume the pending setup step.
Follow [Restore or set interests](broader-vids-setup/SKILL.md#restore-or-set-interests) for the user's preference choice.
Open Bilibili sign-in only when needed. Wait for the user to report sign-in completion, then check access.

Follow [Offer optional notifications](broader-vids-setup/SKILL.md#offer-optional-notifications) after platform access checks.

Complete onboarding with `onboarding complete --format chat --model MODEL --effort EFFORT`. Include the exact active Claude model and effort. If the engine reports a required failure, repair it and repeat completion. Do not report success while an answer or required check is pending.

For a successful explicit setup request, return the full guide produced by `onboarding complete --format chat`. When setup interrupts a recommendation request, continue that request after setup succeeds.

## Recommendations

New YouTube rounds use YouTube Data API v3. For a missing or invalid key, repeat the YouTube access step.
Report quota pauses with the saved checkpoint. Local request counts cannot show the remaining project quota.
Keep evidence access failures separate from API problems. The managed engine checks for stable yt-dlp updates on startup. If the downloader falls back to a working release, mention its version and continue.

Use the recommendation skill's engine workflow, evidence rules, saved profile, and feedback gate. Run one recommendation command with `--host claude`, the verified `--model` and `--effort`, and the requested platform options.

For `feedback_required`, list each current dashboard video by title and URL, with its missing rating groups.
Use `feedback.platforms[platform].videos` and `feedback.dimension_labels` from the report.
The reminder covers only the current dashboard list for each requested platform. An empty list has no reminder.
A new current list replaces the earlier list as the reminder target.
Do not bypass incomplete feedback without the user's explicit choice. Do not reduce requested platform coverage. Report incomplete results as partial and keep candidate failure details accurate. If either platform pauses, report the original batch cause. For YouTube evidence access pauses, follow [Guided browser review](broader-vids/SKILL.md#guided-browser-review) in the same turn with `--host claude`. Use AskUserQuestion when available, or offer all choices in chat. For other pauses, end the request. Continue a paused run only when the user asks.

Verify the dashboard URL before sharing it with the results.
Follow [Present results and feedback](broader-vids/SKILL.md#present-results-and-feedback) with `--host claude` on dashboard commands.

## Dashboard

Open the dashboard with the engine's `dashboard` command and `--host claude`.
After open finishes, verify `dashboard status` in a separate tool call before presenting the returned local URL.
If Windows denies persistent startup, request host permission through its supported approval mechanism.
Verify status after one retry. Report the failure if startup remains blocked.
Use Open to reuse a running server.
Use Restart to stop the verified dashboard for the selected profile and start a replacement.

The dashboard manages ratings, exclusions, interests, imports, notifications, and token reports. Do not create ratings or change preferences without the user's instruction. Dashboard access does not require a recommendation round.

## Reset

Run `reset` without apply flags first. Show the exact profile path, removal summary, retained items, unknown files, and blockers. Apply Reset only when the user explicitly requests it for that previewed path. Stop the verified dashboard first. Pass the same `--data-dir` and exact confirmation path. Preserve unknown files and report partial failures.

## Clean

Run `clean` without apply flags first. Show the exact profile path, removal summary, unknown files, and blockers. Apply Clean only when the user explicitly requests it for that previewed path. Stop the verified dashboard first. Pass the same `--data-dir` and exact confirmation path. Do not remove unknown files as a workaround. Report partial failures and offer setup if the user wants to use Broader Vids again.
