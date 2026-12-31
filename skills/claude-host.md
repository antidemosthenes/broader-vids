# Claude Code host guide

Use this guide for all five Broader Vids skills in Claude Code. Skip Codex-specific host checks.
Keep launcher commands internal. Report results and repair steps in chat.

## Select the host

1. Resolve the plugin root from the installed skill path. Use `node <plugin-root>/bin/broader-vids.cjs`.
2. Run `data show`. Keep the user's selected absolute `--data-dir` on subsequent commands.
3. Put `--host claude` before each engine subcommand. Node handles directory selection, runtime cleanup, Reset and Clean.
4. Use Claude's active model and effort only when the session supplies both. Otherwise ask once for both values. Wait for the answer.
5. Include `--model MODEL --effort EFFORT` for setup completion and recommendations. Never infer either value from Codex or defaults.

The engine also accepts `BROADER_VIDS_CLAUDE_MODEL` and `BROADER_VIDS_CLAUDE_EFFORT` when the user explicitly sets both.

## Setup

1. Check Node.js, UV, Claude CLI, FFmpeg, yt-dlp, Pillow and selected access. Use `doctor` for diagnostics.
2. Use `setup --host claude --evidence` only for installation or repair. Preserve the profile. Report `storage_cleanup.issues` without treating deferred cleanup as failure.
3. Read `onboarding status` and `onboarding questions`. Ask one question at a time. Use AskUserQuestion when available. Otherwise list all choices in chat.
4. Run `onboarding configure` with the user's source. Read `profile show` before changes. Never choose platforms, interests or import paths for the user.
5. For YouTube or both, follow [Configure YouTube access](broader-vids-setup/SKILL.md#configure-youtube-access). Include `--host claude` on key and dashboard commands.
6. Ask `youtube_key` immediately after opening the form. Never request keys in chat. Test access after **I saved my key**.
7. Follow [Restore or set interests](broader-vids-setup/SKILL.md#restore-or-set-interests).
8. Follow [Bilibili sign-in](broader-vids-setup/SKILL.md#check-platform-access) only when necessary. Wait for the user's answer before checking access.
9. Follow [Offer optional notifications](broader-vids-setup/SKILL.md#offer-optional-notifications).
10. Run `onboarding complete --format chat --model MODEL --effort EFFORT` with the host prefix. Repair required failures before repeating completion.

Never claim success with missing answers or required checks. Return the complete guide after success.
Resume an interrupted recommendation request only after setup succeeds.

## Recommendations

| Event | Action |
| --- | --- |
| Request | Run one recommendation command with the host, active model, effort and requested platforms. Follow [result handling](broader-vids/SKILL.md#handle-the-result). |
| `feedback_required` | Follow [missing feedback](broader-vids/SKILL.md#missing-feedback). Read `feedback.platforms[platform].videos` and `feedback.dimension_labels`. Require an explicit answer before bypassing the reminder. |
| Missing or rejected key | Repeat YouTube access setup. Separate API quota from evidence access. Report local counts without estimating remaining quota. |
| Downloader fallback | Report the retained version. Continue. |
| YouTube evidence pause | Follow [guided browser review](broader-vids/SKILL.md#guided-browser-review) in this turn with `--host claude`. Use AskUserQuestion or list all choices in chat. |
| Other pause | Report the original cause and saved checkpoint. Stop. Continue only on request. |
| Results | Follow [Present results and feedback](broader-vids/SKILL.md#present-results-and-feedback). Preserve platform coverage and failure details. Label finished short lists **Partial**. |

## Dashboard

Follow the [dashboard actions](broader-vids-dashboard/SKILL.md#run-the-requested-action) with `--host claude`.
Check `dashboard status` separately after startup. Share a link only for a verified running server.
Request host permission for blocked persistent startup. Retry once after approval. Report any remaining failure.
Opening the dashboard requires no recommendation round. Change ratings or preferences only on instruction.

## Reset and Clean

Use the matching [Reset procedure](broader-vids-reset/SKILL.md#preview-the-selected-profile) or [Clean procedure](broader-vids-clean/SKILL.md#preview-the-selected-profile).

- Preview the exact profile first. Require an explicit request for that target.
- Stop the verified dashboard before applying. Use the exact preview path for confirmation.
- Preserve unknown files. Report partial results and remaining files. Offer setup before further use.
