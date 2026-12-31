# Architecture

The terminal, Codex, Claude Code and the dashboard use one local Python engine.
The Node launcher installs and starts that engine. Runs start only on request.

| Find | Start here |
| --- | --- |
| Pipeline and code | [Processing flow](#processing-flow) · [Modules](#module-responsibilities) · [Project files](#project-files) |
| Rules and formulas | [Workflow](WORKFLOW.md) · [Scoring](SCORING.md) · [Series detection](#series-detection) |
| Storage and updates | [Profile files](#data-storage) · [Preference transfer](#preference-transfer) · [Dashboard](#dashboard-files-and-state) |
| Workers and recovery | [Limits](#concurrency-and-recovery) · [Platform access](#platform-access) · [Evidence](#evidence-lifetime) |
| Operations | [Notifications](#notification-delivery) · [Installation](#installation-boundary) · [Reset and Clean](#profile-lifecycle) |

## Processing flow

| Stage | Implementation | Result |
| --- | --- | --- |
| Start | `onboarding.py`, `preflight.py` | Check tools, selected accounts and missing ratings. Block on required failures. |
| Select host | `worker_context.py`, `claude_worker.py` | Read Codex turn metadata or explicit Claude settings. Save host, model and effort. |
| Plan | `exploration/`, `discovery/` | Assign topics and queries per platform. Preserve origins and anchors through refills. |
| Collect | `recommendations/collection_policy.py`, `collection_batches.py`, `collection.py` | Target 100 eligible candidates. Continue searches for missing groups. Save partial batches. |
| Screen | `screening.py`, `relevance_screening.py` | Set group targets from the first 35. Check 50 candidates and up to two more batches of 25. |
| Inspect | `recommendations/quality.py`, `evidence/` | Reuse valid evidence or assess up to 35 videos. Balance queries. Group Home under one key. |
| Align | `learning/alignment.py` | Match interests, resolve uncertain searches and classify eligible courses. |
| Rank | `ranking.py`, `diversity.py` | Apply [score rules](SCORING.md#score-deductions). Subtract 20 priority points per earlier overlap. |
| Publish | `service.py`, `reports.py` | Check for conflicting changes. Save up to 10 picks, the report and the digest. |
| Learn | `learning/` | Save explicit feedback. Use pending videos as candidates in future rounds. |

Unqualified filenames above refer to `src/broader_vids/recommendations/`.

- Keep one model snapshot throughout screening, preview and selection. Use the same recent creator counts for preview and publication.
- Save ordered candidates, batch boundaries, attempt counts and decisions by index. Recover group targets from that order and profile.
- Keep the host on continuation. Claude requires matching model and effort for score reuse.
- Claude commands use `--host claude` before each engine subcommand.
- Both hosts can select the same profile with `--data-dir`. The web layer reads saved scores.

### Series detection

| File in `recommendations/` | Responsibility |
| --- | --- |
| `engagement.py` | Parse `View.pages` and `View.ugc_season` from the same detail response. Refresh incompatible snapshots during screening. |
| `series.py` | Check one BV archive first. Reject missing durations, duplicate parts, identity errors and count mismatches. |
| `collection_series.py` | Verify collection membership. Infer [title patterns](SCORING.md#course-series) from field positions, separators and episode numbers across sections. |
| `ranking.py` | Store the source, group, duration, evidence or skip reason and deduction in `ranking_adjustments`. |

- The alignment key includes the learning snapshot and eligible series metadata. Member IDs stay out of the model prompt.
- Match each collection once when the metadata arrives. Save the result, member IDs, total duration and up to 12 sample titles.
- Discard the complete episode list after matching. Refresh incompatible cached metadata on the next screening pass.
- The alignment batch requests [course classification](SCORING.md#course-series) only for eligible series.
- Check interest and course results separately. Retain successful results during retries. Keep quality evidence separate.
- `learning/topic_references.py` indexes normalized terms and character pairs. The worker receives labels and examples without preference scores.

## Module responsibilities

| Area | Main files | Responsibility |
| --- | --- | --- |
| Discovery | `queries.py`, `languages.py`, `sources.py`, `state.py`, `service.py` | Build searches, check keyword scripts, parse results, and retain discovery progress |
| Exploration | `domains.py`, `coverage.py`, `allocation.py`, `rotation.py`, `proposals.py`, `planning.py` | Allocate per-platform topics by broad-root use, select branches, and plan queries |
| Evidence | `service.py`, `media.py`, `downloader.py`, `captions.py`, `browser.py` | Resolve playable videos and collect bounded evidence |
| Evidence workers | `preparation_worker.py`, `asr_worker.py` | Separate media preparation and optional transcription processes |
| Assessment | `assessment.py`, `inputs.py`, `worker_instructions.txt`, `reports.py`, `retention.py` | Check model output, report evidence limits, and remove completed media |
| Recommendations | `service.py`, `batch.py`, `parallel.py`, `timing.py` | Coordinate platform jobs, worker limits, and recovery |
| Ranking | `engagement.py`, `metadata.py`, `originality.py`, `quality.py`, `ranking.py`, `diversity.py`, `personalization.py` | Screen candidates and select the final list |
| Interest alignment | `learning/alignment.py`, `learning/features.py`, `learning/scoped.py` | Map assessed labels to saved interests and build learning features |
| Learning | `features.py`, `topic_labels.py`, `inference.py`, `scoped.py`, `depth.py`, `service.py` | Capture predictors, fit models, and calculate predictions |
| Preference transfer | `learning/transfer.py`, `learning/posterior.py`, `learning/baseline.py`, `web/static/preferences.js` | Transfer learned parameters without video records |
| Feedback | `feedback.py`, `calibration.py`, `evaluation.py`, `evidence.py`, `annotations.py` | Store judgments, reserve test videos, and record evidence corrections |
| Budget | `recommendations/budgets.py` | Change request limits under platform and run locks. Commit the settings and audit event together. |

Paths use the corresponding area under `src/broader_vids/`.

## Data storage

Each command selects one [external profile directory](REFERENCE.md#choose-a-data-directory).
The package and the user profile have separate lifetimes.

| Stored data | Purpose |
| --- | --- |
| `.broader-vids-profile.json` | Profile ownership marker for safe lifecycle operations |
| `onboarding.json` | Default platform, setup completion, and optional prompt answer |
| `broader-vids.sqlite3` | Jobs, request records, profile, video state, feedback, models, calibration, and notifications |
| `evidence/` | Captions, frames, scorecards, retained hashes, and unfinished media |
| `recommendations/` | Local Markdown digests and JSON reports |
| `feedback/` | Local content descriptor records |
| `discovery/` | Discovery reports and request traces |
| `access/bilibili/profile/` | Separate browser profile for Bilibili sign-in |
| `runtimes/`, `wheels/` | External engine environments and cached wheels for the Node launcher |
| `backups/` | Preference recovery files, including prior watched IDs, manual creator rules and tag settings |
| `access/youtube/api-key.dat` | YouTube key for the current Windows user and profile |

### State and consistency

| Record | Behavior |
| --- | --- |
| Onboarding | Use an atomic file and a configuration lease. Exclude the file from preference transfer. The prompt answer controls future prompts only. |
| Database | Accept an empty database or SQLite schema 12. Reject incompatible schemas without changes. Store ratings and actions separately. |
| Creator rules | `creator_exclusions` stores rules. `creator_policy` stores revision and account ID. `creator_sync` stores per-account import status. |
| Reports | Report creator counts. Keep imported creator IDs private. |
| Tags | `tag_rules.py` combines manual rules and built-in defaults. Store disabled defaults separately. Imports preserve both. |
| Round | Save creator rules, tag rules and the model reference. Compare saved interests on resume. Tag edits affect new rounds only. |
| Feedback | Update both topic targets together. Preserve anchors during edits and clears. **Clear** restores the evidence label. |
| Model | Keep training input identities and the model identity for each frozen evaluation. Derived evidence preserves scorecards and ratings. |
| Indexes | Create observation indexes during writable planning. Keep history intact. Per-invocation limits preserve the round allowance. |

### Preference transfer

1. Check the file once per request. Follow [format and parameter rules](SCORING.md#transfer-of-learned-parameters).
2. Acquire both platform locks and the learning lock for import.
3. Prepare the model and recovery file before the write transaction.
4. Check the preview revision. Reject stale imports after concurrent changes.
5. Commit parameters, manual creator lists, tag settings, watched IDs and the feedback cutoff atomically.
6. Keep referenced models. Remove obsolete caches. Retain the recovery file if the commit result remains uncertain.

- Failed imports remove unused backups. Export can reuse an exact model snapshot.
- A completed `preference_import` job supplies the baseline and cutoff. Fit only active ratings after that cutoff.
- Keep earlier ratings visible. Use authenticated local POST requests for export, preview and import.

## Dashboard files and state

| File under `web/static/` | Responsibility |
| --- | --- |
| `index.html`, `dashboard.css` | Application shell, themes, and responsive layout |
| `dashboard.js` | Navigation, refresh coordination, and user actions |
| `state.js` | Server records, selections, scroll positions, and local drafts |
| `api.js` | Local requests, action tokens, and response errors |
| `token-usage.js` | Saved-round token reports and scoped dialog refresh |
| `bilibili-account.js` | Account-switch controls, scoped status polling, and cancellation |
| `views.js` | Compact video rows and exclusion management |
| `review.js` | Four independent rating groups and the creator checkbox |
| `score.js`, `ui.js` | Technical score presentation and shared controls |
| `preferences.js` | Coordinate `/api/interests` and preference files. Serialize saves and transfers. |

| Area | Behavior |
| --- | --- |
| Server | Serve explicit static paths over HTTP/1.1. Reuse sockets. Reject ambiguous lengths. Close connections after errors. |
| Timeouts | Idle socket 1 second. Active socket 30 seconds. Browser GET 30 seconds. Browser write 90 seconds. |
| Shutdown | Disconnect clients. Wait for handlers to close database connections. Close the account controller last. |
| Lifecycle | Use an operating-system lock per profile. Authenticate reuse and shutdown with a private token and public instance ID. |
| Port | Use exclusive Windows loopback binding. Select a free port if necessary. Stop outside database write transactions. |
| Layout | Separate recommendation, exclusion and calibration views. Desktop panes scroll independently. Narrow windows use a dialog with **Back**. |
| Controls | Use native dialogs and forms. Share system typography and sizes. Reduce compact button padding only. |
| Account | Keep the management link in the header. Poll one status at a time. Preserve failed states and errors for recovery. |
| Drafts | Join records by video ID. Separate drafts from saved records. Save before closing the page. |
| Refresh | Serialize reads. Pause during writes or hidden tabs. Reject stale read versions and mutation generations. Preserve controls and positions. |
| Retention | Keep videos while the server returns them, lists reference them or drafts need them. Remove obsolete inspector positions and notes. |
| Creator lookup | Resolve up to 500 IDs per batch. Build a temporary index per response. Keep separate creator and tag revisions. |
| Writes | Serialize tag edits by platform. Preserve interest drafts across exclusion changes. Lock both platforms for interest writes. |
| Conflicts | Use profile revisions to prevent stale interest edits. Return the saved profile after import. Preserve drafts during transfers. |

### Token usage

- Store `token_usage` events in SQLite. Use the last event for each call ID.
- Record the owning recommendation and source evidence IDs. Keep counters separate from prompts, frames, transcripts and credentials.
- Query the ledger through a derived index. Reports need neither publication nor media files. Missing measurements stay unknown.
- Exclude usage from preference transfer. Reset and Clean remove usage history.

## Concurrency and recovery

| Resource | Limit or owner |
| --- | --- |
| Batch | Both platforms share worker limits and any explicit deadline. The default has no deadline. Omit unlimited values from JSON. |
| Preflight | Count unique exposures against current ratings. Bound subprocesses. Charge automated time to the explicit allowance. |
| Preparation | 4 workers total, up to 2 per platform. Allow 5 minutes after slot assignment. Prepared evidence bypasses the queue. |
| Assessment | Up to 4 model workers. Allow 3 minutes after slot assignment. Queue waits count only toward an explicit parent deadline. |
| Reservation | Reserve platforms in the same order from readiness through reporting. Release reservations when the request ends. |
| Worker | Use an owned process group. Windows Job Objects stop child processes. Cancellation and deadlines prevent dispatch. |
| Database | Use short transactions. Resolve feedback evidence before writing. Check profile, queue and feedback revisions before publication. Recalculate on conflict. |
| Dashboard | Search newest rounds first. Keep saved topic and depth context for pending videos. |

### Platform access

| Platform | Implementation |
| --- | --- |
| YouTube discovery | `youtube_data_v3` uses `search.list`, `channels.list` and `playlistItems.list`. Count the fallback separately within the same topic allocation. |
| YouTube metadata | Check `videos.list` identities against requested IDs. Commit batches. Resume in candidate order. Reject incompatible discovery buffers. |
| YouTube transport | Restrict HTTPS to these four endpoints on `www.googleapis.com`. Reject redirects. Limit responses to 4 MiB. |
| Key storage | Windows DPAPI uses the resolved profile path as additional entropy. Test replacements with `channels.list` before saving. |
| Key access | Send `X-Goog-Api-Key` only to the API. Status shows configuration and the last four characters. Evidence workers receive no key. |
| YouTube evidence | Serialize metadata through a profile lock. Save monotonic time and a challenge execution ID. Block waiting extractors after a challenge. Downloads can overlap. |
| Bilibili metadata | Use two database connections and a shared gate. Space starts by at least one second. Count waits toward explicit deadlines. |
| Bilibili access | Check the separate browser profile. Exclude cookies from model inputs. Replace verified status atomically. |

### Bilibili account switch

1. Stage a fresh profile in `access/bilibili/switches/`.
2. Reserve the browser, blacklist and Bilibili recommendation resources. Poll status without blocking edits.
3. Check the account and blacklist. Release each Playwright response body after parsing, including failures.
4. Coordinate activation through a file journal and database receipt.
5. Before commit, restore previous files on failure. After commit, remove the previous session.
6. Remove temporary profiles and staged databases after completion or cancellation. Retain the journal if cleanup fails. Block browser use until recovery.

### Recovery decisions

| Event | Engine response |
| --- | --- |
| Recoverable candidate error | Save attempts before dispatch. Allow up to three retries. Skip exhausted candidates. Preserve counts on cancellation and continuation. |
| Access challenge | Stop new work on both platforms. Submitted YouTube assessments can finish within their limits. |
| Interrupted transfer | Save progress and byte use. Keep an upper bound for unknown use. Charge nothing for unstarted transfers. |
| Pause | Preserve the first failure, completed lists, candidate position and remaining resources. Update elapsed time through heartbeats. |
| Provisional preview | Read only inspection candidates. Use accepted mappings and saved settings. Add no exposure history. |
| Continuation | Require a new user request. Keep the plan, limits and prior use. An explicit cap increase changes only the cap. |

## Notification delivery

| Stage | Action |
| --- | --- |
| Configure | Store settings in the profile database. Setup reads standard input and returns status only. Authenticated settings include the address. |
| Publish | Commit queued parts with each enabled, nonempty published list. Include partial lists. Exclude previews. |
| Deliver | Send ordered plain text over HTTPS to the saved public ntfy.sh topic. Limit parts to 4,096 UTF-8 bytes. Include rank, title and link. |
| Retry | Skip accepted parts. Retry failed or unconfirmed parts from the dashboard. Topic changes and disabling delivery cancel unsent parts. |
| Failure | Preserve the list and chat output. Delivery runs independently of host Stop hooks. Preference transfer excludes settings and status. |

## Evidence lifetime

| Item | Retention |
| --- | --- |
| Full video | Retain for unfinished jobs. Remove after a checked assessment. Preserve user originals. |
| Source evidence | Keep captions, frame samples, hashes and scorecards. Check the rubric before reuse. |
| Worker input | Include the input format in the job key. Send only the submitted representation. Record separate hashes. Remove temporary copies at worker exit. |
| Orientation | Use decoded FFmpeg dimensions after rotation. Cache dimensions with quality. A verified retained frame can supply missing dimensions. |
| Transcription | Decode at most 10 minutes per chunk. Release each buffer before the next chunk. Release the model on process exit. |

## Installation boundary

- The portable manifest points to five skills for recommendations, setup, the dashboard, Reset, and Clean.
- The GitHub marketplace catalog uses the name `broader-vids` and follows the npm `latest` distribution tag.
- The npm archive and plugin ZIP carry the same engine and public assets.
- The npm installers register isolated host catalogs without GitHub access or profile access.
- Setup installs the bundled engine into external profile storage after plugin installation.
- The launcher's saved profile selection also applies to source commands.
- Profile data remains separate from installed copies and their upgrades.
- The current project does not provide cloud execution, a hosted dashboard, or a remote MCP service.

### Runtime locks

- Ordinary commands can share the runtime. Setup requires exclusive access.
- Active engine operations and dashboard servers block setup.
- The launcher releases locks after normal completion or command failure.
- A stale or unreadable lock blocks later work until the operator checks for surviving processes and repairs the lock.
- The launcher has no stale-lock repair command. The Python engine owns recommendation logic.

### Installation receipt

- A receipt stores the installed wheel digest, installed dependency groups, and their requirement-file digests after setup.
- The launcher checks this receipt under the runtime lease before normal commands.
- A mismatch or an older receipt requires setup, including after a package rebuild with the same version.
- Setup removes the old receipt before installation and writes the new one atomically after all tools succeed.
- Failed setup leaves the runtime unverified. `dashboard stop` bypasses the digest check so repair can proceed.

### Runtime cleanup

- After successful setup, `bin/runtime-storage.cjs` removes superseded managed runtimes and wheel copies.
- The launcher holds its exclusive installation lease through installation and cleanup.
- The launcher retains the current build, newer versions, unknown content, and all profile records.
- Failed deletion leaves a recognizable staged directory for a later retry.
- The launcher reports cleanup issues without invalidating successful installation.
- The `runtime cleanup` command provides a preview and an explicit apply operation.

## Profile lifecycle

- The external Node launcher runs Reset and Clean outside the removable runtime.
- Both actions preview their scope and require the exact absolute path before application.
- A marker identifies managed profiles. Existing completed profiles also have a metadata-based recognition path.
- The launcher rejects protected roots and root directory links.
- Unknown files block complete removal and survive Reset.
- The exclusive runtime lease blocks concurrent launcher operations.
- Active engine locks, browser sign-in, and dashboard processes block destructive changes.

### Removal and recovery

- Reset stages its managed files before deletion and restores them if staging fails.
- An unfinished reset blocks new database access until recovery completes.
- Clean removes the runtime only after engine processes finish.
- Clean releases its control lease before removing the empty control directory and profile directory.
- Those final removals are nonrecursive and preserve any concurrently recreated directory.
- Reset retains tools, transcription models, and Bilibili sign-in.
- Neither operation removes a user export outside the selected data directory or changes a remote blacklist.

## Project files

```text
broader-vids/
  README.md                    Purpose, remote installation, and first use
  LICENSE                      Broader Vids license
  plugin.json                  Portable plugin identity
  .agents/plugins/
    marketplace.json           Remote catalog tracking the latest public npm release
  bin/
    broader-vids.cjs            Node setup and process launcher
    plugin-install.cjs         Explicit npm plugin registration through Codex
    runtime-lock.cjs            Shared runtime use and exclusive installation
    runtime-storage.cjs         Obsolete runtime and wheel cleanup
    profile-data.cjs            Preview, reset, and complete data removal
  skills/
    broader-vids/               Recommendations and feedback instructions
    broader-vids-setup/         Guided installation and profile selection
    broader-vids-dashboard/     Local dashboard access and shutdown
    broader-vids-reset/         Fresh profile with tools and sign-in retained
    broader-vids-clean/         Complete local data removal
  src/broader_vids/
    cli/                       Command arguments and dispatch
    discovery/                 Public searches and creator expansion
    exploration/               Topic hierarchy and query planning
    evidence/                  Captions, frames, transcription, and assessment
      account_switch.py        Staged sign-in, verified replacement, and recovery
    recommendations/           Screening, ranking, batches, and reports
      retries.py               Shared candidate retry counts and cancellation recovery
    learning/                  Feedback models and calibration
    web/                       Local server and browser assets
    data/queries.json          Curated search terms
    onboarding.py              Atomic platform choice and setup completion
    preflight.py               Shared readiness and incomplete-feedback checks
    preflight_checks.py        Bounded tool and authenticated-access probes
    preferences.py             Profile and video actions
    creators.py                Creator rules and immutable round snapshots
    blacklist.py               Authenticated Bilibili blacklist import
    identity.py               Platform, video, and part identities
    policy.py                 Default weights and duration rules
    parsing.py                Platform response parsing
    http.py                    Request limits and request records
    processes.py               Process deadlines and cleanup
    time_budget.py             Optional round time limits and JSON representation
    windows_job.py             Windows process ownership
    owned_process.py           Worker startup gate
    storage.py                Schema 12 database and exclusive locks
    maintenance.py            Evidence cleanup
    token_usage.py             Durable model-attempt receipts and stage reports
  python/
    core-requirements.txt       Locked keyword-conversion dependency
    evidence-requirements.txt   Locked media and browser dependencies
    asr-requirements.txt        Locked transcription dependencies
    *.whl                      Generated engine package, excluded from Git
  scripts/
    release.py                 Build, check, and synchronize release artifacts
    release_ci.py              Version planning, publication checks, GitHub assets, and dev synchronization
    versioning.py              Validated release metadata synchronization
    test.py                    Isolated parallel regression runner
    verify_package.py          Distribution checks
    build_plugin.py            Clean marketplace payload and plugin ZIP
  tests/                       Automated tests
  docs/
    WORKFLOW.md                Recommendation steps
    ARCHITECTURE.md            This document
    SCORING.md                 Scoring and learning models
    REFERENCE.md               Commands and project maintenance
  .github/workflows/ci.yml      Automated repository checks
  pyproject.toml, uv.lock       Python package and dependency definitions
  package.json                 Node launcher and package file list
  package-lock.json            Locked Node development dependencies
```
