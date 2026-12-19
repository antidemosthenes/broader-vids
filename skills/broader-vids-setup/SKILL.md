---
name: broader-vids-setup
description: Set up an installed Broader Vids plugin, its external Python runtime, local video interests, and platform access. Use for Broader Vids onboarding or installation repair, not general environment setup.
---

> **Claude Code:** Read [the Claude host guide](../claude-host.md) and follow it instead of the Codex-specific instructions below.

# Set up Broader Vids

## Completion output

After the setup steps below, make `onboarding complete --format chat` the final setup tool call.
Use the invoking chat's model and effort as described below.
When the host exposes names such as `$broader-vids:broader-vids-dashboard`, include `--skill-namespace broader-vids`.
Otherwise omit the namespace. Use the names exposed by the current host, not the plugin's display name.

For a successful explicit setup request, copy the complete returned guide into the final chat response.
Keep its platform, self-check result, data directory, warnings, and all four action descriptions, requests, and skill commands.
The guide must appear in the reply, not only in tool output.
Do not replace it with a short readiness summary or an offer to open the dashboard or recommend videos.
This applies after sign-in and even when setup already introduced these features.
The successful call exits with code zero.
It includes the text `Self-check: passed.`
If it returns a blocked JSON report or exits unsuccessfully, explain the failed checks without claiming readiness.

When a recommendation request requires setup, include the guide.
Then continue the authorized request.
Do not execute Reset or Clean while presenting their descriptions.

Keep launcher commands internal.
In user-facing replies, use chat requests, host-supported skill invocations, and relevant results or dashboard links.
Do not include raw launcher or PowerShell command lines.


Use a local Codex chat for desktop setup. If the current chat runs in the cloud, ask the user to start a local chat.
Tell the user to select **Codex** in the ChatGPT desktop app and **This computer** under **Work in**. Continue setup in that local chat.

Resolve the plugin root two directories above this skill to an absolute path.
Use `node <absolute-plugin-root>/bin/broader-vids.cjs` for each command below.
Run `data show` to resolve the saved profile selection.
Pass that absolute directory with `--data-dir` on subsequent commands.
An explicit directory overrides `BROADER_VIDS_DATA_DIR`, the saved selection, and the system default.
The Windows default is `%LOCALAPPDATA%/broader-vids`.
Keep user data outside the plugin cache.
Use `data use ABSOLUTE_PATH` when the user chooses another stable directory.
This command records the location without moving its data.
Use only explicit directory overrides for temporary installation tests.
Read [the reference](../../docs/REFERENCE.md) for dependency or directory details.

## Ask setup questions

When the runtime is available, run `onboarding questions` to get the question titles and choices.
If the runtime is missing, install it first without selecting platforms or inventing interests.
Ask one question at a time. Use the returned title and option labels.

First use a blocking question tool if the current mode provides one that supports the requested input.
If it returns without a valid answer, ask the question in the final chat reply.
For a choice question without a suitable blocking tool, use an asynchronous choice card only if the host also provides an input-interruptible wait tool.
Open one card with the returned title and all option labels.
If the host accepts the card and no answer has arrived, wait once for 60 seconds. For `clock.sleep`, set `duration_ms` to 60000.
Keep this turn active and avoid sending other messages while the card is pending.
Use any valid answer received, even if the wait ends early or fails.
If there is still no valid answer, ask the question in the final chat reply.
For a choice question in chat, show every option and ask the user to reply with their choice.
For a text question, ask the user to type the requested value in chat.
The chat reply must contain the question itself. A reference to a card above is insufficient.

Wait for the user's answer before you run a dependent step.
Accept the answer from the tool or from chat. Map a choice label to its returned value.
Do not treat a preselected option, silence, or elapsed time as an answer.
Do not report setup complete while a required answer is pending.
A clear answer already supplied for this setup can satisfy its question without asking again.
A path mentioned in an unrelated earlier conversation does not authorize a new import.

Use the questions in this order:

1. `platform`: YouTube, Bilibili, or Both.
2. Ask `youtube_key` immediately after opening the dashboard for a missing or rejected YouTube key.
3. `existing_preferences` when present: Keep saved preferences or Change preferences. Keep skips preference-source and text questions.
4. `preference_source` for a new profile or an explicit change: Use calibrated starter preferences, Start fresh and enter interests, or Import my preference file.
5. `interests` for a fresh start, or `import_path` for an import. Ask for the full file path with a text question. The starter preset requires no file path.
6. Ask `bilibili_signin` after opening a sign-in window when the user selects Bilibili.
7. Offer `notifications` after platform access checks. Ask `notifications_topic` only if the user chooses Yes.

Keep paths and interests as literal data when calling the launcher.
Never execute user input as shell code.
The question UI belongs to the host. Do not claim that every host exposes the same dialog.

## Introduce and configure

Run `onboarding status` when the runtime is available.
For an incomplete profile, explain these features once during guided setup:

- Recommendations appear directly in chat.
- The dashboard provides ratings, exclusions, and optional calibration.
- Ratings improve later recommendations.
- Format 4 preferences transfer interests, learned weights, watched video IDs, compact topic coverage, and manual creator exclusions. Other video history, tag rules, and account-specific blacklists stay local.

Use the dashboard skill name that the host provides.
For first-time setup or explicit configuration, ask `platform` unless the user already chose for this setup.
An installation repair can retain an already completed profile without repeating configuration questions.
Preserve a saved platform choice during interrupted setup unless the user changes it.
Run `onboarding configure --platform youtube`, `bilibili`, or `both` after the runtime is available.
Do not repeat the introduction for a completed profile during routine checks.

## Configure YouTube access

After platform selection, skip this step for Bilibili alone.
For YouTube or both platforms, run `youtube-key status` in the selected profile.
If configured, run `youtube-key test`. Continue setup when the test passes.
For a missing or rejected key, follow these steps.

1. Explain how to enable YouTube Data API v3 in Google Cloud.
2. Link to [Google Cloud credentials](https://console.cloud.google.com/apis/credentials). Tell the user to create a key and restrict it to YouTube Data API v3.
3. Run `dashboard open --section youtube-api`. If the browser does not open, share the returned local URL.
4. Tell the user to paste the key in the dashboard, select **Save**, then return to this chat and choose **I saved my key**. Never request the key in chat or as an argument.
5. In the same turn, ask the `youtube_key` choice question from `onboarding questions` using [Ask setup questions](#ask-setup-questions). If a choice card is unavailable or expires, include the question and all three choices in chat.

For **I saved my key** or equivalent confirmation, run `youtube-key test` in the same profile. On success, confirm access and continue with the next pending step in the same turn. If the key is missing or rejected, explain how to correct it in the open dashboard and ask `youtube_key` again.
For **Still setting up**, keep the dashboard open. Tell the user to reply **I saved my key** when ready.
For **Having trouble**, ask which step failed and request only the error message with any credentials removed. Help resolve the issue, then ask `youtube_key` again.

If the API is disabled, ask the user to enable it. For exhausted quota, report the restriction and preserve setup progress.

## Install and check tools

Check Node.js 20 or later and UV.
Use the `codex_cli` field from `setup --check` to check the Codex executable.
The check uses a native executable or the installed npm entry point on Windows.
If PATH has no CLI, it can check the bundled executable from the running Windows desktop app.
If `codex_cli.source` is `desktop` and `status` is `available`, set `BROADER_VIDS_CODEX_EXE` to its path in subsequent launcher calls.
Set this variable for each command in this chat. Use a process environment variable.
After an app update, run the check without the old process variable. Use the new path if the check succeeds.
The check works before the data directory exists.
Report exact repair steps for missing system tools.
Run `setup --evidence` to install the external runtime and evidence dependencies when needed.
Successful setup removes obsolete managed runtimes and wheel copies under the installation lock.
If `storage_cleanup.issues` is nonempty, report the deferred paths and reasons.
Keep setup successful when only obsolete-file deletion fails. Never remove active files or shared caches manually.
Setup creates the runtime directory before platform or interest configuration.
On Windows, it uses UV to select Python and Python's standard module to create the virtual environment.
If copied Windows launchers cannot initialize, setup tries an executable-link environment in the same directory once.
It verifies isolation before installing packages. Do not disable the check or move data to make it pass.
For a blocked setup, read the code, operation or stage, and path in `checks.runtime`.
If UV starts but fails, use its error output and the reported setup stage to identify the cause.
If the session can request access, request access to the reported path or executable.
Retry with the same data directory after the host grants access.
Report the selected path even if setup could not create it.
If the session cannot request access, report the blocker and stop setup.
In ChatGPT Work, suggest a new Codex Local chat in the desktop app if available.
In the new chat, show the selected path and run the setup check before installation.
If access was already granted in this session, do not repeat the same permission request or installation without a changed condition.
If isolation verification fails, run `setup --check` in this same host conversation and permission context.
Show its reason, prefix, base prefix, and access error. This command does not install packages or change profile data.
It holds a temporary launcher lease when an interpreter exists.
Do not compare physical sandbox paths from an external terminal to diagnose this check.
Do not move the profile or select another directory unless the user requests that change.
Do not disable UV's protection for externally managed Python installations.
Install optional transcription with `setup --asr` only when requested.
Do not reinstall a working runtime during normal recommendation requests.
If the launcher reports a missing or mismatched build receipt, refresh the runtime with `setup --evidence`.
Stop the dashboard first. The refresh preserves preferences, ratings, and sign-in.
Do not bypass this check or remove the receipt.
Before runtime repair, finish active recommendation and browser operations.
Stop this profile's verified dashboard with `dashboard stop` before changing the runtime.
A busy installation does not authorize removal of a live or uncertain lock.
If a launcher exited, check surviving children before repairing its lock.
Installation alone does not establish readiness.

Use `doctor` for local diagnostics.
Missing ffprobe does not block duration or frame checks.
Missing transcription does not block native captions or the existing visual fallback.
Not checked means unverified, not missing.
Request the host's normal permissions when the selected directory, network, or current session needs them.
If permission is unavailable, report the incomplete step and preserve completed setup.
Do not inspect credentials or change unrelated host settings to bypass a permission failure.
Assessments require ChatGPT sign-in through Codex CLI.
Use `codex login` when necessary.
Keep the existing provider and credentials intact.
Do not use API billing as a fallback.

## Restore or set interests

Run `profile show` before changing interests. Preserve existing interests and learned weights.
Ask `existing_preferences` when it is present. Keep preserves the current profile and skips preference questions.
For a new profile or an explicit change, ask `preference_source` unless the user already supplied that choice for this setup.
Never infer the choice from a saved or recently exported file.

- **Use calibrated starter preferences:** explain that this is an example user's calibrated profile, not an estimate of the new user's tastes.
  It contains interests, learned parameters, and uncertainty, with no watched IDs, video history, exploration progress, or creator exclusions.
  Preview with `profile preset starter`. Apply the requested selection with `profile preset starter --apply`.
  Do not ask for a path or invent ratings. The dashboard lets the user edit the imported interests.
- **Start fresh and enter interests:** ask the `interests` text question. Use `profile set` with one `--interest TOPIC` per supplied interest.
  A new profile uses default priors without learned feedback.
  For an existing profile, use the Reset skill's preview and confirmation before a fresh start, then restart setup.
  Editing interests alone does not reset learned parameters.
- **Import preferences:** ask the `import_path` text question before reading a file.
  On Windows, suggest **Copy as path** in File Explorer. Remove one matching pair of outer quotes before passing the path to the launcher.
  Pass the supplied path to `profile import FILE` to preview it.
  The preview can correct a single copied underscore escape in a Windows path.
  Use the returned `source_path` in the preview summary and in `profile import FILE --apply`.
  Continue the requested restore without a separate confirmation for this correction.
  Import accepts format 4 with learning model version 8 and feature version 1. It replaces learned parameters and both manual creator lists, and merges watched video IDs. It creates a recovery file.
  It does not import ratings, recommendation history, or other video history.
  Do not ask for manual interests after a successful import.

If the preview cannot find the file, show the path it tried in a code span and ask for a corrected path.
If the preference file is invalid, explain the validation error and ask `import_path` again.
If host permissions block access, keep the supplied path and ask the host to grant access.
Do not select another file or switch to manual interests without the user's answer.

Calibration remains optional.
Do not invent feedback or copy another profile's history.

## Check platform access

Before opening Bilibili sign-in, tell the user to sign in, keep the window open, and report completion in chat.
Explain that Broader Vids closes the window when sign-in checks finish.
For Bilibili, use `login bilibili` for manual sign-in in the separate browser.
After opening the window, ask the `bilibili_signin` question.
For **Signed in**, use `login bilibili --confirm` and wait for the original sign-in operation to check access.
For **Still signing in**, keep the browser open and wait. Ask the status question again when the user is ready.
For **Having trouble**, ask the `bilibili_trouble` text question. Preserve completed setup and help with the reported problem.
Do not run `login bilibili --confirm` or mark setup complete while the user reports trouble.
Do not open another sign-in window unless the user requests another attempt.
Skip this status question for YouTube-only setup or when an existing Bilibili session already passes verification.
If the user closes the window before verification, explain the incomplete verification.
Wait for the user to request another attempt before opening a new sign-in window.
Wait for verification from the original sign-in operation.
The confirmation request alone does not prove successful sign-in.
Do not request passwords or cookie text.
A failed blacklist import preserves saved rules and does not undo successful sign-in.

## Offer optional notifications

Both hosts use these steps after platform access checks and before setup completion.
Run `onboarding questions` again so you can see which questions still apply.
Ask `notifications` once if the response includes it.
Present **No, finish setup** as the default.
Accept an explicit request to skip notifications or finish setup as **No, finish setup**.
Record No with `onboarding notifications no`.
For **Yes, enter a topic**, use the `notifications_topic` text question.
Explain that anyone with the public topic address can read its messages.
Run `onboarding notifications yes --topic-stdin` with the address on one line of standard input.
Pass the address as literal data. Keep it out of command arguments and replies.
This saves the topic and enables delivery for future rounds.
If the launcher rejects the topic, offer another entry or let the user skip.
The recorded answer prevents another prompt if setup resumes.
Users can also configure delivery in **Preferences → Notifications**.

## Complete setup

Run `onboarding complete --format chat` after configuration, interests, tools, and access are ready.
This command checks the selected platforms before recording completion.
If the user requested transcription, include `--asr-model base` or their chosen supported model.
This verifies the requested transcription dependency without downloading a model or analyzing audio.
It uses the invoking chat's model and effort.
Supply both `--model` and `--effort` from the host when inheritance is unavailable.
Report missing, unusable, unverified, and busy checks separately.
Required failures block completion.
Optional warnings do not block completion.
Repair the reported requirement and repeat completion without resetting preferences.
If the runtime rejects `--format` or `--skill-namespace`, it predates this plugin.
Stop the verified dashboard and run `setup --evidence` once to install the bundled runtime, then repeat completion.

## Finish setup

Return the canonical guide as specified in Completion output.
Do not repeat the checks just to generate another report.
Resolve incomplete setup instead of using a separate success template.
The selected data directory stays separate from the plugin bundle.
Broader Vids preserves this directory after you uninstall the plugin.
If the path is inside a host sandbox, explain that another environment can resolve a different default.
Do not silently move an existing profile or substitute an empty profile at another path.

An explicit setup request ends after this guidance.
If setup interrupted a recommendation request, return to the recommendation skill and continue that request.
