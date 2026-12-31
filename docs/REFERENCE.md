# Terminal and maintenance reference

| Task | Commands and checks |
| --- | --- |
| Install | [First installation](../README.md#install-the-plugin) · [Local build](#build-and-install-locally) · [Claude Code](#experimental-claude-code-installation) |
| Prepare | [Command syntax](#read-command-examples) · [Directory](#choose-a-data-directory) · [Tools](#prepare-tools-and-sign-in) · [YouTube](#youtube-access) · [Preflight](#guided-setup-and-preflight) |
| Configure | [Interests](#set-interests) · [Preference files](#export-or-import-learned-preferences) · [Notifications](#configure-and-send-ntfy-notifications) |
| Recommend | [Request and limits](#request-recommendations) · [Continue or publish](#continue-an-incomplete-run) · [Failure recovery](#failure-recovery-and-progress) |
| Review | [Dashboard server](#open-restart-or-stop-the-dashboard) · [Dashboard controls](#use-the-dashboard) · [Ratings](#review-and-rate-videos) · [Exclusions](#creator-and-tag-exclusions) · [Token usage](#token-usage) |
| Inspect | [Discovery and evidence](#inspect-discovery-and-evidence) · [Calibration](#calibration-and-evidence-maintenance) · [Scoring](SCORING.md) |
| Maintain | [Update](#update-an-installed-plugin) · [Repair](#repair-the-installed-runtime) · [Runtime cleanup](#remove-obsolete-runtime-files) · [Evidence cleanup](#clean-temporary-evidence) · [Reset or Clean](#reset-or-remove-profile-data) |
| Develop | [Tests](#run-automated-checks) · [Release](#prepare-a-release) · [Automation](#automatic-public-releases) · [Dependencies](#tools-dependencies-and-copyright) |

## Read command examples

Examples use PowerShell in the source folder unless stated otherwise.

| Context | Command prefix |
| --- | --- |
| Source checkout | `uv run --no-sync broader-vids` |
| Installed npm package | `broader-vids` |
| Unpacked package | `node C:\path\to\broader-vids\bin\broader-vids.cjs` |

- Replace `VIDEO_URL` and file paths with your values.
- Use the printed `RUN_ID` for one job. Use `BATCH_ID` for a combined job.
- Put `--data-dir` before the command. Put `--help` after the command.

```powershell
uv run --no-sync broader-vids --data-dir 'C:\Broader Vids Data' profile show
```

```powershell
uv run --no-sync broader-vids --help
uv run --no-sync broader-vids recommend --help
uv run --no-sync broader-vids evidence prepare --help
```

## Choose a data directory

| Priority | Directory source |
| --- | --- |
| First | Explicit `--data-dir` before the command |
| Second | `BROADER_VIDS_DATA_DIR` in the current environment |
| Third | [Saved launcher selection](#select-an-existing-profile) |
| Default | `%LOCALAPPDATA%\broader-vids` or `~/.local/share/broader-vids` when `LOCALAPPDATA` is absent |

- Use the same directory for all commands on a profile. A directory change transfers no data.
- Keep the data directory outside an installed plugin or npm package.
- The host can redirect `LOCALAPPDATA`, so setup always reports the actual absolute path.
- An ordinary terminal can resolve a different default from a sandboxed Codex conversation.
- Use the reported directory explicitly to access the same profile.
- Plugin uninstall preserves external profile data.
- The Node launcher also stores its engine environment there.

**PowerShell session override**

```powershell
$env:BROADER_VIDS_DATA_DIR = 'C:\Broader Vids Data'
```

## Prepare tools and sign-in

```powershell
uv sync --locked --extra evidence
uv run --no-sync broader-vids doctor
codex login
uv run --no-sync broader-vids login bilibili
```

| Option or command | Meaning |
| --- | --- |
| `--extra evidence` | Install browser, download, and image tools |
| `--extra asr` | Install optional speech transcription tools |
| `doctor` | Report local tools without checking account authentication |
| `login bilibili` | Open a separate browser for manual sign-in |
| `login bilibili --confirm` | Request verification from the open sign-in window |
| `login bilibili --timeout 600` | Allow 600 seconds for manual sign-in |

1. Sign in manually in the separate Bilibili window.
2. Keep the window and original terminal open.
3. Report completion in chat. For terminal use, run `login bilibili --confirm` in a second terminal.
4. Wait for the engine to check the session and close the window. Restart sign-in if you close it early.

Never paste passwords or cookies into a command. Stop if a security challenge blocks access.

### Required and optional setup items

`doctor` separates local requirements from optional tools and access checks.

| Group | Items | Effect when unavailable |
| --- | --- | --- |
| Required for setup and recommendations | Python 3.12 or later, Node.js 20 or later, UV, Codex CLI, FFmpeg, yt-dlp, Pillow, and OpenCC | The local check fails and lists the required items to install or repair |
| Conditional for Bilibili browser access | Playwright and Edge, Chrome, or Playwright Chromium | Browser sign-in and authenticated Bilibili access need these items |
| Conditional for full Bilibili video access | Verified Bilibili sign-in | Public discovery remains separate from full-video access |
| Optional | faster-whisper | Native captions still work, but transcription fallback is unavailable |
| Optional | ffprobe | Broader Vids duration and frame checks still work through FFmpeg |
| Manual checks | ChatGPT sign-in and internet access | AI assessment and remote access require separate verification |

| `doctor` output | Meaning |
| --- | --- |
| `local_requirements_met` | Required local tools only. Exit 0 means success. Exit 2 means a missing, unusable or unsupported requirement. |
| Optional tools | No effect on exit code. `not_checked` means unknown. |
| FFmpeg | The check runs the executable from PATH or imageio-ffmpeg. The bundle excludes ffprobe. |
| Browser | Detect common browsers without opening them. Skip cached Playwright Chromium. |
| Limits | Check Node.js and packages. Skip credentials, network access and full media tests. |

**Browser installation when Edge and Chrome are absent**

```powershell
uv run --no-sync playwright install chromium
```

## YouTube access

1. Enable YouTube Data API v3 in Google Cloud for YouTube or both platforms.
2. Create a key on the [credentials page](https://console.cloud.google.com/apis/credentials).
3. Restrict the key to YouTube Data API v3.
4. Use the first command below. Paste the key in **Preferences**. Select **Save**.

```powershell
broader-vids dashboard open --section youtube-api
broader-vids youtube-key status
broader-vids youtube-key test
broader-vids youtube-key set
broader-vids youtube-key clear
```

| Command or event | Action |
| --- | --- |
| `status` / `test` | Check local status or test access with Google. |
| `set` / `clear` | Enter a replacement only at the hidden prompt or remove the local copy. Failed checks preserve the saved key. |
| Key storage | Windows protects `access/youtube/api-key.dat` per user and directory. Reset retains it. Clean removes it. Exports and backups omit it. |
| Key rejection | Check restrictions and API activation. Replace a revoked key. |
| `youtube_api` | Read search and other request counts separately. Include retries. Exclude discovery requests before this recommendation. |
| Quota pause | Check [project quota](https://developers.google.com/youtube/v3/determine_quota_cost). Wait for availability. Continue the saved round. Evidence has separate access checks. |

## Guided setup and preflight

1. Select **Codex → Work in → This computer**. Start a [local chat](https://learn.chatgpt.com/docs/environments/modes).
2. Select the platforms. Existing profiles retain interests, ratings and weights.
3. Set interests or import preferences. Complete Bilibili sign-in if applicable.
4. Run the completion check. Repeat it after a platform change.

```powershell
uv run --no-sync broader-vids onboarding status
uv run --no-sync broader-vids onboarding questions
uv run --no-sync broader-vids onboarding configure --platform both
uv run --no-sync broader-vids onboarding complete --format chat --skill-namespace broader-vids
uv run --no-sync broader-vids preflight
```

| Command or field | Behavior |
| --- | --- |
| `onboarding questions` | Return choice values and input types without changing settings or checking access. |
| Choice card | Prefer a blocking tool. Wait up to 60 seconds for an asynchronous reply. Ask in chat if necessary. |
| `notifications` | Ask once at first setup. Use `notifications_topic` for Yes. Skipping preserves the saved setting. |
| `onboarding notifications yes --topic-stdin` | Read one line. Save the topic. Enable delivery. Use `onboarding notifications no` to decline. |
| `onboarding complete --format chat` | Return platforms, directory, warnings and four next actions. Omit the format for JSON. |
| `--skill-namespace broader-vids` | Use only for qualified invocations such as `$broader-vids:broader-vids-dashboard`. Keep launcher commands internal to skills. |
| `--asr-model base` | Check requested transcription support without downloading the model. |
| Completion | Success includes `self_check: passed` and `next_steps` with requests and skill invocations. A block returns diagnostics and a nonzero code. |

### Preflight results

Run `preflight` for diagnostics. Specify `youtube`, `bilibili` or `both` to override the saved source.
Supply the active host's `--model` and `--effort` together if necessary.

| Status | Exit | Action |
| --- | ---: | --- |
| `ready` | 0 | Request recommendations. |
| `setup_required` | 2 | Complete setup. |
| `blocked` | 2 | Repair every required failure. Keep both platforms for a combined request. |
| `feedback_required` | 2 | Read `videos` and `dimension_labels`. Follow the [reminder](WORKFLOW.md#readiness-and-feedback-reminder). |

- Preflight checks sign-in, media modules, FFmpeg and the selected browser session. It skips model calls and blacklist sync.
- Read checks, remedies, optional warnings, platform counts and elapsed time. A busy operation requires a later retry.
- Allow up to 30 seconds. Cleanup releases only the check's own browser lock.
- Charge automated checks once against any explicit allowance. Exclude setup, manual repairs and user decisions.
- Use `recommend --allow-missing-feedback` only after **Continue this round**. Required checks still apply. Blank ratings stay blank.
- Resumed work skips the reminder. A failed blacklist sync preserves the last complete copy.

## Set interests

1. Finish active work. Open **Preferences**.
2. Enter one broad interest per line. Use 1–40 interests with up to 80 characters each.
3. Select **Save**. Start a new round. Both platforms share the list.

```powershell
uv run --no-sync broader-vids profile show
uv run --no-sync broader-vids profile set --interest mathematics --interest travel
uv run --no-sync broader-vids profile preset starter
uv run --no-sync broader-vids profile preset starter --apply
```

| Action | Result |
| --- | --- |
| Save | Preserve ratings, calibration, exclusions and history. A changed list requires a new round. |
| **Reload saved** | Discard the draft. Use after conflicting edits in another window. Exclusion edits preserve drafts. |
| `profile set` | Replace the list. Repeat `--interest` for each subject to retain. Watch history adds no interests. |
| Starter preset | Preview by default. Use `--apply` to import and create a backup. See [preset contents](SCORING.md#transfer-of-learned-parameters). |

## Export or import learned preferences

1. Open **Preferences**. Save interest edits first.
2. Select **Export** to download a file. For import, select **Choose**.
3. Review the automatic preview. Select **Import**. Review any refreshed summary before you retry.
4. Edit imported interests in the same editor if necessary. Closing the dialog releases the file and preserves rating drafts.

```powershell
uv run --no-sync broader-vids profile export 'C:\Broader Vids Data\preferences.json'
uv run --no-sync broader-vids profile import 'C:\Broader Vids Data\preferences.json'
uv run --no-sync broader-vids profile import 'C:\Broader Vids Data\preferences.json' --apply
```

| Check | Requirement or result |
| --- | --- |
| File | `.json`, up to 8 MiB. Check format, model, features, checksum and uncertainty before changes. |
| Export | Publish atomically. Require `--overwrite` for existing files. Reuse an exact cached model if available. |
| Import | Preview by default. Pass the returned `source_path` to `--apply`. Windows can remove one copied escape before an underscore if the preceding folder is missing. |
| [Transferred data](SCORING.md#transfer-of-learned-parameters) | Include parameters, uncertainty, interests, coverage, watched IDs, manual creator lists and tag settings. Exclude credentials, media and dashboard settings. |
| Coverage | Keep local parents. Adjust child depths. Reject conflicts or more than 1,024 merged nodes. Preserve age on repeated imports. |
| Creator rules | Allow up to 10,000 stable platform IDs and names. Replace both manual lists. An empty list clears that platform's rules. |
| Tag settings | Preview counts by platform. Format 5 replaces manual tag exclusions and disabled built-in tags. Format 4 preserves local rules. |
| Local records | Preserve lists, account blacklists, ratings and watch states. Add imported watched IDs. Train only on new and edited ratings. |
| Conflict | Prepare the model before writing. Stop if feedback changes. Preserve that feedback. |
| Recovery | Import `backups/preferences-<identifier>.json` to restore parameters, manual creator lists and tag settings. The backup includes watched IDs. It cannot reconstruct a recommendation list. |

## Reset or remove profile data

Use the installed Reset or Clean skill for the guided workflow.
Their identifiers are `$broader-vids-reset` and `$broader-vids-clean`.
The host can show plugin-qualified names.
These commands are separate from `cleanup`, which removes disposable evidence and preserves preferences.

| Action | Removes | Preserves |
| --- | --- | --- |
| Reset | Preferences, learned weights, ratings, creator and tag rules, histories, results, evidence, notification settings and history, and recovery files | Installed runtime, transcription models, Bilibili sign-in, YouTube key, selected directory, and unknown files |
| Clean | Complete managed data directory, including tools and local sign-in | Installed plugin, exports outside the directory, and shared UV or npm caches |

### Preview the target

```powershell
node bin/broader-vids.cjs data show
node bin/broader-vids.cjs reset
node bin/broader-vids.cjs clean
```

- Use the absolute installed launcher path from setup. Work outside the selected directory.
- Source commands `uv run --no-sync broader-vids reset` and `clean` delegate deletion to Node.
- Check the absolute path, estimated size, removal list, retained items and blockers.
- Save an export outside the target if you need recovery. Neither action creates an archive.
- Finish active work and sign-in. Stop the profile's dashboard.

### Apply one action

Require an explicit removal request. A request for an explanation or implementation gives no permission to remove data.
Use the exact preview path for `--confirm-path`. Choose only the requested action.

**Stop the verified server**

```powershell
node bin/broader-vids.cjs --data-dir 'C:\exact\profile' dashboard stop
```

**Reset only**

```powershell
node bin/broader-vids.cjs --data-dir 'C:\exact\profile' reset --apply --confirm-path 'C:\exact\profile'
```

**Clean only**

```powershell
node bin/broader-vids.cjs --data-dir 'C:\exact\profile' clean --apply --confirm-path 'C:\exact\profile'
```

### Removal safeguards

- Unknown files block Clean, and Reset preserves them.
- The commands reject home directories, system roots, plugin directories, and unrecognized profiles.
- Neither command follows directory links outside the selected data.
- Active or uncertain locks block both actions.
- If staging fails, Reset restores the files before removal starts.
- An interrupted deletion can retain `.reset-pending` for recovery.
- Complete Reset or Clean before using that profile again.
- A partial result means some data can remain.
- Neither action changes your remote Bilibili blacklist.
- A later sync can import that blacklist again.
- Run setup after either action.

## Request recommendations

```powershell
uv run --no-sync broader-vids recommend both --use-browser --asr-model base
```

- Use `youtube` or `bilibili` for one platform. Omit the platform for the saved choice.
- Each command requests a new round. Explicit sources affect this request only. Feedback and pending videos persist.

| Argument | Meaning | Default |
| --- | --- | --- |
| `--use-browser` | Use the separate Bilibili login for metadata and evidence | Automatic for new Bilibili rounds |
| `--allow-missing-feedback` | Continue this round after accepting the feedback reminder | Disabled |
| `--max-seconds` | Optional total time allowance in seconds | No overall deadline |
| `--workers` | Maximum shared model-worker count | 4 |
| `--model` | Explicit host bridge for the invoking chat's model | Inherit current chat |
| `--effort` | Explicit host bridge for its reasoning effort | Inherit current chat |
| `--max-requests` | Metadata request allowance per platform, including blacklist sync and collection refills | 320 |
| `--max-assessments` | Total model-call allowance per platform, including planning | 52 |
| `--max-mib` | New media allowance per platform, in mebibytes | 1024 |
| `--asr-model` | Local transcription model, `tiny`, `base`, or `small` | No transcription fallback |
| `--discovery-run` | Reuse a saved discovery buffer for a single platform | Collect fresh candidates |

### Resource limits

| Resource | Rule |
| --- | --- |
| Combined batch | Share worker slots and any explicit deadline. Separate request, media and model allowances by platform. |
| Time | No overall default limit. Explicit values can exceed 1,800 seconds. Preserve them on continuation. |
| Discovery | Separate request counter. Limit the stage to 10 minutes. |
| Model | Read the active Codex `turn_context`. Save the model and effort for planning and assessment. Supply both if unavailable. |
| Effort | `none`, `minimal`, `low`, `medium`, `high`, `xhigh`, `max` or `ultra`. Require model and CLI support. |
| Planning | Two calls by default, including subdivisions. Allow 120 seconds per call. Failures consume calls. Retry with remaining calls and unchanged settings. |
| Capacity failure | Report the source failure. Wait for service availability. Keep the selected model and account. Never switch to paid API access automatically. |
| Platform pause | Stop unfinished work on both platforms. Save results and the original cause. Candidate skips and published partial lists do not cancel other work. |

## Continue an incomplete run

```powershell
uv run --no-sync broader-vids status
uv run --no-sync broader-vids continue BATCH_ID
uv run --no-sync broader-vids report RUN_ID
```

| Condition | Action |
| --- | --- |
| Combined round | Use the batch ID. Do not continue individual child jobs. |
| Access problem | Resolve the reported problem first. A higher request cap cannot resolve a challenge or exhausted time. |
| Request cap | Keep the saved cap unless the user requests an increase. Use `continue RUN_ID --max-requests N`. Maximum total per platform is 1,000. |
| Active worker | Wait for completion. Require successful readiness checks. Change only unfinished checkpoints. |
| Resume | Preserve plan, model, exclusions, completed work, elapsed time and prior use. |
| `report` | Write JSON and Markdown locally. |
| `publish` | Write local results. Use the saved model, remaining allowance and normal alignment. Report any fallback to exact matches. |

```powershell
uv run --no-sync broader-vids publish RUN_ID --allow-incomplete
```

Use `--allow-incomplete` only to publish an explicit partial list from assessed videos.

### Read the report

| Field or view | Meaning |
| --- | --- |
| `pending_now` | Unwatched, undismissed published videos, including current picks |
| `inspection_summary` | Target and actual group counts, batches, unchecked candidates and stop reason |
| **Score details** | [Deductions](SCORING.md#score-deductions), [series membership](SCORING.md#course-series), final score and [selection cost](SCORING.md#selection-order) |
| `course_series_warnings` | Unknown or uncertain course classification. No course deduction. |
| Counts | Separate metadata rejections, missing evidence and videos that reached the quality threshold. |

## Review and rate videos

```powershell
uv run --no-sync broader-vids serve
```

- Open `http://127.0.0.1:8765`. Use `serve --port 9000` for another port. The server accepts only local connections.
- Press Ctrl+C in the server terminal to stop it. Closing the tab leaves the server active.
- For background servers, identify the listener. Check its command line before stopping it. Stop any remaining launcher for that server.

```powershell
Get-NetTCPConnection -LocalPort 8765 -State Listen
```

### Rating commands

```powershell
uv run --no-sync broader-vids video watched VIDEO_URL
uv run --no-sync broader-vids video dismiss VIDEO_URL
uv run --no-sync broader-vids rate VIDEO_URL topic_interest low --target topology
uv run --no-sync broader-vids rate VIDEO_URL domain_interest high --target mathematics
uv run --no-sync broader-vids rate VIDEO_URL depth deeper --target topology --level introductory
uv run --no-sync broader-vids rate VIDEO_URL quality_level medium
```

| Field | Meaning |
| --- | --- |
| `topic_interest` | Interest in one specific topic |
| `domain_interest` | Interest in one broad subject |
| `quality_level` | Quality of this video |
| `depth` | Preferred treatment depth for the named topic |
| `--target` | Shared specific topic for interest and depth, or the broad subject for domain feedback |
| `--correction` | Use the new label as an example for future classification |
| `--level` | Observed video level, not your preferred level |

| Dimension | Accepted values and behavior |
| --- | --- |
| Topic, subject, quality | `high`, `medium` or `low` |
| Depth | `deeper` for too basic, `suitable` or `lighter` for too advanced |
| Audience level | `unknown`, `introductory`, `intermediate` or `advanced`. Unknown levels do not transfer depth adjustments. |
| Shared topic | Saving topic or depth moves both saved judgments to the selected topic. Saving depth alone leaves draft interest unsaved. |
| Clear topic | Restore the original AI topic. Move depth with it. Without an original, clear depth first or supply a replacement. |
| Clear depth, subject or quality | Restore the AI level or subject where applicable. Keep other judgments. |
| Correction | Select the checkbox before saving. Share original and revised labels and a brief summary without ratings. Changing or clearing the label withdraws the example. |

**Clear one dimension**

```powershell
uv run --no-sync broader-vids rate VIDEO_URL topic_interest clear
```

**Inspect the queue**

```powershell
uv run --no-sync broader-vids queue --platform bilibili
```

Use `video unwatched` to reverse watched status. Use `video restore` to reverse dismissal. Both preserve ratings.

## Creator and tag exclusions

**List rules**

```powershell
uv run --no-sync broader-vids exclusions list
```

**Use a video's saved creator ID**

```powershell
uv run --no-sync broader-vids exclusions video add VIDEO_URL
uv run --no-sync broader-vids exclusions video remove VIDEO_URL
```

Refresh metadata first if the ID is unknown.

**Use exact identifiers**

```powershell
uv run --no-sync broader-vids exclusions creator add youtube CHANNEL_ID
uv run --no-sync broader-vids exclusions creator remove youtube CHANNEL_ID
uv run --no-sync broader-vids exclusions creator add bilibili ACCOUNT_ID
uv run --no-sync broader-vids exclusions tag add bilibili TAG
uv run --no-sync broader-vids exclusions tag remove bilibili TAG
uv run --no-sync broader-vids exclusions sync-bilibili
```

| Input | Rule |
| --- | --- |
| `CHANNEL_ID` | Complete YouTube ID beginning with `UC` |
| `ACCOUNT_ID` | Positive numeric Bilibili creator ID |
| `TAG` | Exact metadata tag. Case variants do not duplicate rules. YouTube uses creator keywords, which can differ from visible hashtags. |
| `视频翻译` | Remove or restore in **Exclusions → Bilibili → Tags**. Removal persists. The tag still informs originality. |
| Imported ban | Unblock on Bilibili first. Removing a manual rule cannot override an imported ban. |
| Sync | Allow 60 seconds and 100 requests. Automatic sync shares round limits. Keep manual rules. On failure, retain the last complete copy and report its age. |
| Creator checkbox | Save separately from ratings. Apply to the next round. Exclusions do not train the model. |

### Use the dashboard

1. Select Recommendations in the navigation.
2. Select YouTube or Bilibili above the list.
3. Select Rate beside a video.
4. Check the topic labels and video level.
5. Select a rating in each applicable group.
6. Select Save within that group.

- Save drafts before closing or reloading. Navigation and failed writes preserve drafts within the tab.
- Select **Earlier unwatched** or **Current picks** to change lists. Use **Help** for controls and **Score details** for calculations.
- Select **Exclusions** for rule sources, account identity and sync status. Times use local time. Tooltips include seconds and zone.
- **Sync blacklist** leaves other navigation available.

### Switch Bilibili accounts

1. Finish active Bilibili work. Select **Exclusions → Bilibili → Switch account**.
2. Sign in manually. Keep the window open.
3. Return to the dashboard. Select **I've signed in**. Wait for verification.
4. If cleanup fails, select **Finish recovery** before using Bilibili again.

| Event | Result |
| --- | --- |
| Cancellation, timeout, failed verification or shutdown before activation | Keep the current session. Navigation and drafts remain available during sign-in. |
| Success | Close the window. Replace the local session only. Preserve preferences, ratings, history and manual exclusions. |
| New blacklist unavailable | Use the new account's saved copy. Without one, apply only manual bans. |

### Token usage

```powershell
uv run --no-sync broader-vids usage
uv run --no-sync broader-vids usage RUN_ID
```

The first command selects the latest round. The second selects an exact round.
Codex exposes model usage through its [JSON event stream](https://learn.chatgpt.com/docs/non-interactive-mode).

| Report | Interpretation |
| --- | --- |
| **Token usage** | Read saved counters in any state. Opening the report makes no model request. |
| Total | Add input and output. Input includes cached tokens. Exclude host chat, prices and subscription quota. |
| Stage shares | Count measured attempts, including retries and failures. Missing measurements stay unknown. Reused assessments add no tokens. |
| Stages | Search relevance counts under screening. Alignment includes course classification. Local metadata, preparation and scoring use no model tokens. |
| Quality | Captions and images share one call. No separate image-token estimate. Child workers use `model_instructions_file` without changing user configuration. |
| `resources.attempts` | Inspect input format, cue and block counts, caption sizes, instruction length, submitted dimensions and hashes. These cannot predict quota. |

## Calibration and evidence maintenance

```powershell
uv run --no-sync broader-vids calibrate start
uv run --no-sync broader-vids calibrate list
uv run --no-sync broader-vids learn status
uv run --no-sync broader-vids learn fit
uv run --no-sync broader-vids learn evaluate
```

| Command | Effect |
| --- | --- |
| `calibrate start` | Reserve 30 unrated videos from verified evidence. Do not discover replacements. Use `calibrate start --new` after the reservation ends. |
| `learn fit` | Rebuild the model. |
| `learn evaluate` | Calculate or read the [holdout result](SCORING.md#calibration-and-evaluation). |

**Refresh metadata without media or model calls**

```powershell
uv run --no-sync broader-vids metadata VIDEO_URL --use-browser
```

**Repair source evidence**

```powershell
uv run --no-sync broader-vids learn repair-evidence --max-seconds 180 --max-videos 1
```

- Limit repair to 1–3 videos and 600 seconds. It can refresh metadata and assess retained captions and frames.
- Preserve ratings and original scorecards. Download no new media.

**Label saved videos**

```powershell
uv run --no-sync broader-vids learn label-videos --max-videos 60 --max-seconds 900
```

Use retained captions for topics and levels. Reuse cached labels. New assessments include these descriptors.

## Inspect discovery and evidence

```powershell
uv run --no-sync broader-vids topics
uv run --no-sync broader-vids discover youtube --seed 42
uv run --no-sync broader-vids discover bilibili --curated
uv run --no-sync broader-vids queries --platform youtube --export my-queries.json
uv run --no-sync broader-vids discover youtube --bank my-queries.json
```

| Argument | Meaning |
| --- | --- |
| `--seed` | Repeatable random seed for topic selection |
| `--curated` | Use the curated query bank instead of hierarchical planning |
| `--bank` | Use the specified query-bank JSON file |
| `--round` | Select a curated-bank round number |
| `--max-planning-calls` | Limit model calls for query planning, default 2 |
| `--creators` | Limit creator expansion sources, default 4 |
| `--creator-pages` | Limit pages per creator expansion, default 2 |
| `--model` | Use the model selected by the invoking host |
| `--effort` | Use the reasoning effort selected by the invoking host |

- Standalone discovery allows 100 requests and 600 seconds by default. Its shortlist shows candidates only.
- Pass both host settings when necessary. Preparation saves them for assessment and continuation.

**Prepare or assess a video**

```powershell
uv run --no-sync broader-vids evidence prepare VIDEO_URL --use-browser --asr-model base
uv run --no-sync broader-vids evidence assess RUN_ID --mode augmented
uv run --no-sync broader-vids evidence captions RUN_ID
uv run --no-sync broader-vids evidence frame RUN_ID --at 120 --reason 'Check the diagram'
```

| Argument | Meaning |
| --- | --- |
| `--mode baseline` | Assess captions without frames |
| `--mode augmented` | Assess captions and selected frames |
| `--mode both` | Run both assessments, the default for the standalone command |
| `--media` | Use an explicit local video file |
| `--captions` | Use explicit JSON3, JSON, VTT, or SRT captions |
| `--at` | Timestamp in seconds for an additional frame |
| `--long-edge` | Maximum output frame dimension, default 768 pixels |

| Resource | Rule |
| --- | --- |
| Bilibili | Use `--use-browser`. Specify the actual part with `?p=1` or another part number. |
| Standalone preparation | Default 128 MiB and 1,200 seconds |
| Assessment | Up to 2 calls and 16 images total. Start with at most 4 frames with captions or 8 without. Add frames before augmented assessment. |
| Reuse | Copy compatible captions and frames at any effort. Skip incompatible bundles. Assess again without copying the scorecard or changing the source. |
| Recovery | Resume verified copies. Remove temporary copies after failure or before reuse. Keep saved limits. |

## Remove obsolete runtime files

```powershell
npx --yes broader-vids@latest --data-dir "C:\path\to\broader-vids" runtime cleanup
```

- Use the same data directory that setup reports.
- The command requires a verified current runtime.
- Stop the dashboard before cleanup. Finish active recommendation and sign-in operations first.
- Add `--apply` to remove the listed candidates.
- Cleanup starts only after the launcher installs the runtime and saves the current build receipt.
- A failed installation preserves the previous runtime and wheel copies.
- A rollback setup also preserves runtimes and wheels from newer versions.
- The launcher holds the installation lock during cleanup.
- The launcher preserves unknown directories, linked storage roots, profile data, account sessions, recovery backups, and optional models.
- A locked file can defer deletion without failing an otherwise successful setup.
- The setup result reports deferred paths under `storage_cleanup.issues`.
- Repeat cleanup after you resolve the reported file or permission issue.
- Interrupted deletions remain recognizable for the next cleanup attempt.
- Host plugin caches and shared npm or UV caches have separate owners.
- Broader Vids does not remove them automatically.

## Clean temporary evidence

```powershell
uv run --no-sync broader-vids cleanup
uv run --no-sync broader-vids cleanup --apply
```

- The first command previews disposable files.
- Use the second command to apply the preview.
- Preserve user originals, active jobs and history.
- Completed assessments normally remove downloaded full videos automatically.
- Cleanup also retries deletion of partial media after a terminal download failure.
- Cleanup preserves resumable transfers, captions, frames, and resource accounting.

## Run automated checks

```powershell
uv sync --locked --extra evidence
npm ci --ignore-scripts
uv run --no-sync ruff check src tests scripts
uv run --no-sync ruff format --check src tests scripts
uv run --no-sync scripts/test.py
npm test
npm run check:web
```

| Check | Scope |
| --- | --- |
| Full suite | Up to four workers. One isolated file per process. Temporary profiles and ports. Run browser files serially. |
| Runner | Start slower files first from `.cache/test-durations.json`. Report failures and slow tests. Exit nonzero on failure. |
| Fixtures | Use explicit model settings, temporary sessions and controlled responses. Require no sign-in or subscription calls. Seed records in one transaction. |
| Core | Exclude files with `dashboard` in the name. Development dependencies include NumPy for buffer tests. |
| Dashboard | Include browser and server tests. Reuse each worker's browser with fresh contexts. Run layout checks by default. |
| Screenshots | Set `BROADER_VIDS_TEST_SCREENSHOTS=1`. Keep screenshots under `.cache/`. |
| Windows | Use Edge by default. Set `BROADER_VIDS_TEST_BROWSER=chromium` to use Playwright Chromium. |
| Linux | Install the Chromium headless shell and system dependencies. |

**Selected tests**

```powershell
uv run --no-sync scripts/test.py --group core
uv run --no-sync scripts/test.py --group dashboard
uv run --no-sync scripts/test.py --pattern test_preflight.py
```

Use `--jobs 1` for sequential isolation. Use this command for one process.

```powershell
uv run --no-sync python -m unittest discover -s tests
```

**Linux browser dependencies**

```bash
uv run --no-sync playwright install --with-deps chromium
```

### Continuous integration

| Event | Checks |
| --- | --- |
| Development push | Ubuntu checks formatting, captions, downloader updates, YouTube API fixtures, course grouping, classification, ranking, dashboard state, Node and browser assets. No browser installation. |
| Pull request to `main` or push to `main` | Full Windows and Ubuntu checks. Tag pushes do not start checks. |
| Superseding change | Cancel the previous run in the same branch or pull request group. Keep required job names stable. |
| Full job | Use `scripts/test.py --jobs 3 --verbose`. Allow 10 minutes. Report active files every 15 seconds and the last test on timeout. |
| Browser | Install the matching headless shell. Windows retries with dependencies on failure. Linux installs dependencies first. |

- Use representative cases for distinct failures and data loss. Keep detailed visual inspection separate.
- Keep normal durability checks for production and checkpoints. Compare resolved paths. Use the exact preview path in destructive tests.
- Test rating saves, drafts, duplicate feedback, dialogs and platform navigation.

## Experimental Claude Code installation

Static checks cover the package and launcher. Live installation, skill loading and recommendations in Claude Code remain unverified.

**npm marketplace**

```powershell
npx --yes broader-vids@latest plugin install --host claude
```

The launcher registers the running package version under `~/.claude/marketplaces/broader-vids-npm` through Claude's marketplace commands.

**Repository marketplace**

```powershell
claude plugin marketplace add antidemosthenes/broader-vids
claude plugin install broader-vids@broader-vids
```

The root catalog tracks npm `latest`. See the [Claude plugin guide](https://code.claude.com/docs/en/plugins/create) and [host instructions](../skills/claude-host.md).

## Remote plugin installation

Choose one [installation route](../README.md#install-the-plugin).

| Route | Source |
| --- | --- |
| GitHub | Add the public repository in the desktop app. Its catalog points to the released npm package. |
| `npx --yes broader-vids@latest plugin install` | Register `broader-vids@broader-vids-npm` through Codex. Pin the running npm version. No GitHub catalog required. |
| `npm install -g broader-vids` | Install the terminal launcher only. Use guided setup for chat onboarding. |

- The package includes the wheel, launcher, skills and dashboard. No npm lifecycle script installs the runtime.
- The npm catalog uses `CODEX_HOME/broader-vids-npm` or `~/.codex/broader-vids-npm`. Reset and Clean preserve it.
- The installer locks catalog writes. A failed command releases its lock. Check for surviving commands before repairing `install.lock`.
- Remove only the matching installation through the desktop app or its source below. External profiles remain available.

```powershell
codex plugin remove broader-vids@broader-vids
codex plugin remove broader-vids@broader-vids-npm
```

## Build and install locally

### Install the local Codex plugin

```powershell
npm run release:prepare
codex plugin marketplace add ./dist/local-marketplace
codex plugin add broader-vids@broader-vids-local
```

- Use `dist/local-marketplace` to test unpublished source changes.
- The repository-root marketplace uses npm, even when you add that folder locally.
- These commands install locally and do not publish anything.
- Open a new desktop or CLI conversation after installation.
- For installation through the ChatGPT desktop app, follow [the README](../README.md#install-the-plugin).
- Use the installed Broader Vids setup skill for guided setup.
- Use the invocation syntax that the host shows.
- The manifest declares the onboarding skill through `extensions.com.openai.onboardingSkill`.
- Allow the host to access the selected external profile, required network services, and existing Codex session when prompted.
- If permission is unavailable, setup reports the incomplete step and preserves completed work.
- See the [official local plugin guide](https://developers.openai.com/plugins/build/plugins).

### Select an existing profile

```powershell
node bin/broader-vids.cjs data show
node bin/broader-vids.cjs data use "C:\path\to\my profile"
node bin/broader-vids.cjs data reset
```

- `data use` records a path without moving or copying profile data.
- `data reset` removes only the saved selection. It preserves every profile.
- The selection lives in `%LOCALAPPDATA%\broader-vids\launcher.json` on Windows.
- An explicit `--data-dir` overrides `BROADER_VIDS_DATA_DIR`, the saved selection, and the system default, in that order.
- Source commands and installed commands honor the same selection.
- Use an explicit temporary directory for installation tests.

### Open, restart, or stop the dashboard

```powershell
node bin/broader-vids.cjs dashboard open
node bin/broader-vids.cjs dashboard open --no-browser
node bin/broader-vids.cjs dashboard restart --no-browser
node bin/broader-vids.cjs dashboard status
node bin/broader-vids.cjs dashboard stop
```

| Action | Result |
| --- | --- |
| Open | Start or reuse the verified server. Request the system browser. Use `--no-browser` for the URL only. |
| Restart | Replace only the verified server for this profile. A new saved round result also triggers a restart, including partial, paused or failed results. |
| Read report or repeat completed job | Leave the server unchanged. |
| Status | Check the server separately before sharing its URL. An occupied port causes a free-port fallback. |
| `browser_status: launch_requested` | The operating system accepted the request. Page rendering remains unverified. |
| `manual_open_required` or blank embedded page | Open the returned URL in the system browser. The server stays available. |
| Windows permission failure | Request permission for a persistent local process. Retry after approval. Saved recommendations remain available. |
| Stop | Authenticate the registered instance. Never stop by port or PID alone. Windows waits up to five seconds. `stopped` indicates exit. `stopping` indicates an unverified exit. |
| Dashboard stop | Select **Stop server** twice. Open the dashboard again to restart. |
| Diagnostics | Find private records and bounded logs under `.dashboard/`. Use `serve` for foreground operation. |

### Configure and send ntfy notifications

Open **Dashboard → Preferences → Notifications**. Enter a public topic or `https://ntfy.sh/<topic>`.
Anyone with the address can read messages. The engine supports only public ntfy.sh topics.

| Action | Effect |
| --- | --- |
| Enable | Show the saved address. Send future nonempty published lists over HTTPS. Settings changes send no request. |
| Disable or change topic | Cancel unsent parts. A request in progress can reach the previous topic. **Clear** also removes the saved address. |
| Publish | Include platform, UTC date and partial status. Limit each numbered part to 4,096 UTF-8 bytes. Host Stop hooks do not control delivery. |
| **Test** | Send one message. Check the subscribed device after acceptance. |
| **Send to ntfy** | Send the current published list in original order to the active topic. This can repeat automatic delivery. |
| **Recent deliveries** | Show the latest three automatic sends per platform. Remove older queued parts. Keep small receipts. |
| **Retry** | Enable delivery first. Retry pending, failed or unconfirmed parts. Skip accepted parts. Unconfirmed sends can duplicate messages. |
| Timeout | Stop starting new parts after 10 seconds per attempt. |

### Prepare a release

```powershell
npm run release:prepare
```

| Local output | Purpose |
| --- | --- |
| Python wheel, npm archive and plugin ZIP | Build and check distribution files. Upload nothing. |
| `dist/local-marketplace` | Install the unpublished plugin locally. |
| `dist/release.json` and `dist/SHA256SUMS` | Record release metadata and checksums. |

### Automatic public releases

| Stage | Checks and actions |
| --- | --- |
| Trigger | Successful `checks` after a push to `main` starts `.github/workflows/release.yml`. Direct commits and merges qualify. |
| Guard | Check repository, branch, event and tested commit. Serialize releases. A newer commit can supersede a queued release. |
| Tests | Automatic runs reuse Windows and Ubuntu results. Manual dispatch checks the current `main` again. |
| Version | Start at `1.0.0`. Increment the patch digit. Carry at ten. Examples include `1.0.9` → `1.1.0` and `1.9.9` → `2.0.0`. |
| Reservation | Existing tags reserve versions. Treat a higher source version as the minimum. Reuse a tag only for matching source, parent and tree. |
| Prepare | Synchronize Node, Python, both host manifests, locks and wheel inclusion. Stage only listed files. Stop on unstaged tracked changes. Preserve the starter preset. |
| Commit | Save `broaderVidsRelease.sourceCommit` in `package.json`. Push the version commit and `vX.Y.Z` tag atomically. Reject stale pushes. |
| Integrity | Check file inclusion, versions, private data exclusions and integrity. Stop on cancellation or preparation failure. |
| Permissions | Only npm publication receives `id-token: write` through `npm-release`. Separate tag and asset jobs receive `contents: write`. |
| Publish | Use OIDC. Allow 15 minutes total for npm to list the version and update `latest`. Stop immediately if the archive checksum differs. Publish GitHub assets after npm verification. Keep artifacts seven days. |
| Synchronize | Merge the exact release commit into `dev`. Preserve existing commits. A conflict affects only this job. |

**Recovery**

- Check the public version after a timeout. A timeout can occur after npm accepts the package.
- Retry failed jobs or dispatch Release from `main`. No manual tag is necessary.
- A push with `GITHUB_TOKEN` does not trigger another push workflow.
- Resolve a version commit to its tested source. Do not allocate another version for the bot commit. See [GitHub's trigger rules](https://docs.github.com/en/actions/how-tos/write-workflows/choose-when-workflows-run/trigger-a-workflow).
- Require identical npm checksums and matching GitHub asset sizes and checksums. Stop on conflicts.
- Keep mismatched tags. Merge a manifest repair into `main` for a later release.
- Retry concurrent `dev` updates. Resolve merge conflicts before retrying. Run `git pull --ff-only origin dev` from the local `dev` checkout after synchronization.

### Configure automatic publication once

1. In GitHub, open this repository's **Settings → Environments**.
2. Create an environment named `npm-release`.
3. Restrict deployment to the `main` branch.
4. Omit required reviewers and wait timers when releases must proceed automatically.
5. Allow the release workflow to push version commits to main, create `v*` tags, and update `dev` after publishing.
6. In npm, open **broader-vids → Settings → Trusted Publisher**.
7. Select **GitHub Actions**. Enter these values.

| Field | Value |
| --- | --- |
| Organization or user | `antidemosthenes` |
| Repository | `broader-vids` |
| Workflow filename | `release.yml` |
| Environment | `npm-release` |
| Allowed action | Enable direct `npm publish` |

- Staging alone does not provide automatic publication. Staged packages require a separate maintainer approval.
- The first successful trusted publication must complete within two days after configuration.
- Recreate an expired configuration before retrying.
- The workflow uses no permanent npm token.
- See the [npm trusted-publisher guide](https://docs.npmjs.com/trusted-publishers/) for account controls and validation requirements.
- Check both the ordinary CI run and the following Release run.
- Check the npm `latest` version and matching GitHub release before announcing the update.
- A Git tag can exist before npm publication finishes.
- Check the `publish` and `github-release` jobs, not only the tag or overall workflow status.
- The account settings and the first live OIDC publication require separate acceptance. Local fixtures cannot check them.

## Update an installed plugin

Finish active recommendations. Stop the dashboard. Select the original marketplace to avoid duplicate installations.

**Codex GitHub**

```powershell
codex plugin marketplace upgrade broader-vids
codex plugin add broader-vids@broader-vids
```

**Codex npm**

```powershell
npx --yes broader-vids@latest plugin install
```

- Run npm acceptance commands outside this source checkout.
- Npm can treat a matching source project as an installed package and omit its executable shim.
- The npm bootstrap updates its catalog. It asks Codex to install that exact package version.
- The GitHub catalog follows `latest` after refresh.
- The host has no separate `codex plugin update` command.
- A marketplace refresh updates catalog information. The following install action selects the current plugin package.
- In the desktop app, refresh the marketplace. Select the current plugin release.
- If an update action is unavailable, use the terminal commands for that marketplace.
- Start a new conversation. Run the setup skill.
- Setup refreshes the matching runtime and preserves preferences, ratings, history, exclusions, and sign-in.
- An update does not run Reset or Clean.

### Update experimental Claude Code support

**Repository marketplace**

```powershell
claude plugin marketplace update broader-vids
claude plugin update broader-vids@broader-vids --scope user
```

**Managed npm marketplace**

```powershell
npx --yes broader-vids@latest plugin update --host claude
```

- The npm command updates the managed catalog's pinned version, refreshes the listing, and updates the installed user-scope plugin.
- Use `plugin install --host claude` for the first installation.
- Installation also synchronizes the plugin version after registration.
- A marketplace refresh alone does not update installed Claude plugins.
- Start a new Claude session. Run `/broader-vids:broader-vids-setup`.
- The new engine preserves the selected profile.
- These commands follow the [Claude plugin command reference](https://code.claude.com/docs/en/plugins/cli-reference).
- Actual Claude-host update behavior remains unverified in this project.

## Repair the installed runtime

Stop active operations and the profile's dashboard before runtime changes. Use Node.js 20 or later and UV.

```powershell
node bin/broader-vids.cjs setup --evidence
node bin/broader-vids.cjs setup --check
node bin/broader-vids.cjs doctor
```

| Command | Effect |
| --- | --- |
| `setup --check` | Report runtime identity, backend, prefixes, links, configuration access and CLI version. No installation or profile edits. Use the same host and directory. |
| `setup` | Install the engine and locked core packages, including OpenCC. Complete onboarding separately. |
| `setup --evidence` | Include browser and media tools. Refresh missing or mismatched receipts, even for a rebuild at the same version. |
| `setup --asr` | Include evidence and transcription dependencies. |
| `dashboard stop` | Remain available during receipt repair. Preserve data and sign-in. |

### Runtime diagnostics

| Symptom | Action |
| --- | --- |
| Missing Codex CLI | Check the native executable, npm entry point and running Windows desktop app. Use the reported `BROADER_VIDS_CODEX_EXE` path. |
| Desktop app update | Repeat the check without the previous process override. A version result does not prove sign-in. |
| `EPERM` or `EACCES` | Check the operation and path. Request access where available. Retry in the same directory after approval. |
| Work session blocks setup | Start a [local chat](#guided-setup-and-preflight). Check directory and CLI access again. Keep sandboxing and ACLs intact. Preserve the profile path. |
| UV failure | Read the reported stage and error. Check environment identity before dependency installation. |
| Busy runtime | Finish active recommendations, Bilibili browser operations and other setup work. A failed command releases its lock. |
| Unexpected launcher exit | Check for surviving children. Preserve uncertain locks. The launcher provides no stale-lock repair command. |

### Runtime checks

| Area | Implementation |
| --- | --- |
| Receipt | Check wheel and installed requirement digests under a launcher lease. Reject unsupported options before changes. Write no success receipt after failure. |
| Downloader | After readiness, check PyPI once per start or continuation, including combined runs. Count time against the limit. |
| Activation | Stage stable yt-dlp wheels separately with UV. Test both extractors. Keep the last verified version on failure. A busy lock defers the check. |
| Report | Read the downloader version and status. Source checkouts and CI retain locked dependencies. An update cannot guarantee video access. |
| Windows | UV selects Python. Standard `venv` uses executable copies without pip. Avoid semicolons in runtime paths. See the [launcher change](https://github.com/astral-sh/uv/pull/19199). |
| Windows fallback | Try one symlink environment in the same directory if copies fail. Require existing permission. Leave Developer Mode unchanged. Stop on failure. |
| Environment | Other platforms use `uv venv`. Check `pyvenv.cfg`, Python 3.12 or later and native directory identities. Repair incomplete environments first. |
| Isolation | Ignore inherited `PYTHONHOME`, `PYTHONPATH`, `__PYVENV_LAUNCHER__` and `UV_INTERNAL__PYTHONHOME`. Preserve UV protection for externally managed installations. |
| Wheel path | For `#`, `%` or `?`, use a temporary copy in a path without these characters. Remove the copy after success or failure. |

## Tools, dependencies, and copyright

Broader Vids uses the [MIT license](../LICENSE).
The project notice names copyright holder **antidemosthenes**, year **2026**.
Keep that notice with redistributed Broader Vids code.

Third parties retain their rights. This list excludes some transitive dependencies.

| Tool | Use | Upstream license or terms |
| --- | --- | --- |
| [Python](https://docs.python.org/3/license.html) | Engine runtime | PSF license and included notices |
| [UV](https://docs.astral.sh/uv/reference/policies/license/) | Python environments and packages | MIT or Apache-2.0 |
| [Node.js](https://github.com/nodejs/node/blob/main/LICENSE) | Launcher runtime | MIT and included third-party notices |
| [Codex CLI](https://developers.openai.com/codex/cli/) | Authenticated model execution | See the CLI distribution and OpenAI service terms |
| [SQLite](https://sqlite.org/copyright.html) | Local database through Python | Public domain dedication |
| [opencc-python-reimplemented](https://github.com/yichen0831/opencc-python) | Local Simplified Chinese keyword conversion | Apache-2.0 |
| [yt-dlp](https://github.com/yt-dlp/yt-dlp#license) | Playable metadata, captions, and media | Unlicense for core source, with separate dependency notices |
| [Playwright](https://github.com/microsoft/playwright-python/blob/main/LICENSE) | Separate browser profile | Apache-2.0 |
| [Pillow](https://pillow.readthedocs.io/en/stable/about.html#license) | Frame image processing | MIT-CMU |
| [imageio-ffmpeg](https://github.com/imageio/imageio-ffmpeg/blob/main/LICENSE) | FFmpeg executable access | BSD-2-Clause for the wrapper |
| [FFmpeg](https://ffmpeg.org/legal.html) | Media decoding and frame extraction | LGPL or GPL, depending on the binary build |
| [faster-whisper](https://github.com/SYSTRAN/faster-whisper/blob/master/LICENSE) | Optional speech transcription | MIT |
| [CTranslate2](https://github.com/OpenNMT/CTranslate2/blob/master/LICENSE) | Transcription inference | MIT |
| [PyAV](https://github.com/PyAV-Org/PyAV/blob/main/LICENSE.txt) | Transcription media access | BSD-3-Clause, with separate FFmpeg terms |
| [Hugging Face Hub](https://github.com/huggingface/huggingface_hub/blob/main/LICENSE) | Optional model download | Apache-2.0 |
| [Hatchling](https://github.com/pypa/hatch/blob/master/LICENSE.txt) | Python wheel build | MIT |
| [Ruff](https://github.com/astral-sh/ruff/blob/main/LICENSE) | Python formatting and checks | MIT |
| [PyYAML](https://github.com/yaml/pyyaml/blob/main/LICENSE) | Development skill checks | MIT |
| [Prettier](https://github.com/prettier/prettier/blob/main/LICENSE) | Browser asset formatting | MIT |

- The Node archive contains the Broader Vids wheel and dependency lock files.
- Setup always installs the core requirements, including OpenCC. Evidence and transcription retain their separate dependency groups.
- The archive does not include the optional Python distributions, browser binaries, or model weights.
- Explicit setup downloads selected dependencies separately.
- FFmpeg binaries and model weights can have terms distinct from their Python wrappers.
- Retain the notices supplied with the exact versions that you redistribute.
- `uv.lock` and `package-lock.json` record resolved dependency versions.
- The three requirements files under `python/` record package hashes for core, evidence, and transcription dependencies.
- Check the installed distributions' license files when preparing a release.
- The Broader Vids license does not grant rights to platform videos or third-party media.

## Captions and media transfer

| Input | Rule |
| --- | --- |
| Missing transcript | Use augmented visual assessment. Caption-only mode requires a transcript. Apply the [quality deduction](SCORING.md#score-deductions). |
| Visible text | Text in a frame differs from a downloadable caption track. |
| Audio | Omit audio unless transcription needs it. Include all selected streams in the size check. |
| Size | Use exact size, estimate or duration times bitrate, in that order. Try a smaller compatible stream if necessary. Enforce byte limits for unknown sizes. |
| Resolution | Prefer heights of 200–480 pixels, including 238. Allow the 720-pixel fallback. At equal resolution, prefer lower Bilibili bitrates before codecs. |
| Transfer | Use 2 MiB chunks and 64 KiB buffers. Reserve up to 30 seconds for duration checks and frame extraction. |
| Bilibili routes | Allow two preparations without a start interval for downloads. Cycle through offered CDN routes in order. |
| Time | Divide remaining time across alternatives. Keep a transfer if recent progress predicts completion. Single routes retain socket and cumulative limits. |
| Resume | Check saved IDs, codecs and resolution against fresh metadata. Remove owned partials if the original selection disappears. Keep byte charges. |
| Byte accounting | Wait for existing reservations. Charge replacement transfers after rejected resume. Count completed streams once. Report upper bounds for unknown bytes. |

## Failure recovery and progress

| Condition | Response |
| --- | --- |
| Recoverable metadata, download or candidate error | Allow one attempt and up to three retries. Preserve counts on continuation. Manual cancellation consumes no retry. |
| Saved limit | Stop early for size, time, request, media, image or model limits. Report actual attempts. |
| Invalid scorecard | Include the validation error in the repair prompt. Respect both candidate and model limits. |
| Fragment or file lock | Close owned files. Retry final rename in place. Allow up to three retries. Skip persistent locks. |
| Permanent error or exhausted candidate | Skip the video. Keep diagnostics, captions and byte charges. Continue other candidates. Assign no quality score or negative rating. |
| Shared failure | Pause for access challenges, permissions, disk space or shared limits. Authentication and provider limits stop shared model work. |
| Platform pause | Keep the first cause separate from later issues. Never retry challenges automatically. |
| YouTube metadata | Request up to 50 IDs sequentially. Respect `Retry-After`. Pause for long waits or mismatched IDs. Replace missing videos. |
| Bilibili metadata | Space starts by one second with at most two requests in flight. Retry temporary failures and API `-404` within the same limit. Refill exhausted slots. |
| Worker timeout | Allow 300 seconds for preparation and 180 for assessment after slot assignment. Only the explicit parent deadline includes queue waits. |
| `candidate_failures` | After the lists, report skips, recovered downloads, actual attempts and reasons. Include recoveries across continuation. Exclude prior cached work. |

### YouTube verification

1. Wait a few minutes after a challenge. Wait longer after another challenge. See [request-rate guidance](https://github.com/yt-dlp/yt-dlp/wiki/Extractors#common-youtube-errors).
2. Choose **Open video**, **Resume without review** or **Stay paused** for a supported evidence pause.
3. For terminal review, use `broader-vids youtube-review RUN_ID -- VIDEO_ID`. Supply the batch ID for combined work and the current 11-character video ID.
4. Check the watch page manually. Review leaves the job paused. Playback cannot guarantee a successful retry.
5. Choose **I can play the video — resume**, **Still checking** or **Having trouble**. In the terminal, use `broader-vids continue RUN_ID` when ready.

- Restore access before continuation for other sign-in requests. The engine does not import browser sign-in.
- Evidence metadata starts at least five seconds apart. After a challenge, check the affected video first. Use ten-second spacing for the remaining round.

### Progress reports

- Read progress on standard error and final JSON on standard output.
- Inspect phase times, queue waits, caption counts and cache hits. Assessment time includes startup and access checks.
- Preview verified assessments during pauses, including alignment pauses. Ratings remain available. Previews change neither publication nor pending membership.
- Topic labels have a 120-character limit in both schema and validator. See the [Structured Outputs guide](https://developers.openai.com/api/docs/guides/structured-outputs).
