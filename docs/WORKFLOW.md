# Recommendation workflow

Broader Vids recommends YouTube and Bilibili videos on request. Each platform has its own list.

| Stage | Rule for a new round | Details |
| --- | --- | --- |
| [Setup](#setup) | Check tools, access and feedback before discovery | [Commands](REFERENCE.md#guided-setup-and-preflight) |
| [Topic selection](#topic-selection) | Plan up to 12 existing topics and 5 new topics | [Implementation](ARCHITECTURE.md#processing-flow) |
| [Admission](#admission) | Target 71 familiar and 29 exploratory videos | [Eligibility](SCORING.md#eligibility) |
| [Relevance](#relevance) | Check up to 50 videos, then up to 25 twice | [Screening](SCORING.md#community-response-and-screening) |
| [Evidence](#evidence) | Assess up to 35 videos. Require quality of at least 60. | [Quality](SCORING.md#initial-quality-and-interest) |
| [Selection](#selection) | Publish up to 10 videos | [Deductions](SCORING.md#score-deductions) |
| [Feedback](#feedback) | Save each rating separately | [Controls](REFERENCE.md#review-and-rate-videos) |
| [Recovery](#recovery) | Resume the saved round or request a new round | [Commands](REFERENCE.md#continue-an-incomplete-run) |

## Setup

1. In the ChatGPT desktop app, select **Codex → Work in → This computer**.
2. Start a local chat.
3. Request setup. For updates, finish active work first. Follow the [update procedure](REFERENCE.md#update-an-installed-plugin).
4. Select YouTube, Bilibili or both. Keep the existing sources if you keep your profile.
5. Complete the access checks below.
6. Select a [preference source](#preferences).
7. Wait for the final check. Setup shows the Dashboard, Recommendations, Reset and Clean actions.

| Condition | Action |
| --- | --- |
| YouTube or both | Open [YouTube API preferences](REFERENCE.md#youtube-access) if the saved key fails. Enter the key there. Select **Save**. |
| **Connected** | Select **I saved my key** in chat. Type that reply if the card closes. Never send the key in chat. |
| Bilibili | Sign in through the separate browser. Keep the window open. Report completion or request help in chat. |
| Missing choice card | Answer in chat. An asynchronous card waits up to 60 seconds. Setup requires an explicit answer. |
| Required tool or access failure | Follow the repair instructions. Transcription and ffprobe remain optional. |
| Experimental Claude Code | Follow the [host guide](../skills/claude-host.md). Use `--host claude` before the engine command. Supply the active model and effort. |

### Preferences

| Choice | Effect |
| --- | --- |
| Keep | Preserve sources and preferences. Skip source selection. |
| Starter | Load the sanitized preset. Keep the source export intact. No reset is necessary. |
| Manual | Enter broad subjects, such as physics, travel or games. Search activity alone never adds a preference. |
| Import | Supply the full local JSON path. Review the [transfer rules](#preference-transfer). |
| Edit | Finish active work. Change **Preferences → Broader interests**. Save the changes. Both platforms use them in the next round. |
| Reset | Preview the changes. Authorize removal of learned data, histories and notifications. Keep tools and Bilibili sign-in. Restart setup. |
| Clean | Preview the changes. Authorize removal of the managed data directory. The plugin stays installed. |

### Readiness and feedback reminder

- Each round checks the tools and selected platforms. Bilibili checks the saved session.
- Automated preflight takes up to 30 seconds. It counts toward an explicit time limit. Manual setup, decisions and repairs do not.
- A new round checks the current dashboard list for each requested platform. An empty list needs no reminder.
- Count each video once. Ignore dismissed videos, calibration examples and pending videos outside the list.
- A blank rating makes a video incomplete, even after viewing. The reminder separates unrated and partially rated videos.
- A resumed round checks readiness again. It skips the reminder.

| Choice | Result |
| --- | --- |
| **Open dashboard and stop** | The request ends. Request recommendations again after review. |
| **Continue this round** | Only this new round can proceed with missing ratings. Blank fields stay blank. |

## Topic selection

A root is a broad subject. A branch is a more specific topic, such as mathematics → algebra → algebraic geometry.

| Decision | Rule |
| --- | --- |
| First six slots | Use familiar roots when available. |
| Remaining slots | Weight familiar roots by three times their count. Weight unrelated roots by their count. |
| Root selection | Choose a least-used root in the selected group. Break ties at random. |
| Branch selection | Select branches after roots. Subdivisions add no slots. Report capacity limits. |
| Recent topics | Avoid the last three rounds on that platform. Other platforms do not advance this interval. |
| Combined round | Remove duplicate proposals against the shared starting set. Platforms can still select the same topic. |
| Removed interest | Stop automatic selection of its branches. Keep map records for later use. |
| Proposed topic | Check results before activation. A small hierarchy can supply fewer than 12 existing topics. |
| Search text | Keep labels, aliases and hierarchy levels. Reject incompatible keyword scripts. Use the generated query for each concept. Preserve creator names. |
| Search retry | If the first 10 titles lack an anchor, try the shortest bilingual alternative once. This needs no new AI call. |

The planner favors different subtopics and intersections. Discovery samples only part of each platform.

| Platform | Sources | Limits and access |
| --- | --- | --- |
| YouTube | English searches and channel uploads | Up to 40 results per page. Resolve channels together. Use saved page tokens. |
| YouTube metadata | YouTube Data API v3 | Up to 50 IDs per request. Reuse valid results for 24 hours. Replace missing videos. |
| Bilibili | Simplified Chinese searches, creator lists and Home | Convert Traditional Chinese keywords. Reject incompatible scripts. Keep discovery anonymous. |
| Bilibili Home | Empty feed with only loading placeholders | Verify the Home request. Record `placeholders_only` and zero videos. Continue with keyword searches. Pause for verification prompts or unknown formats. |
| Bilibili metadata | Isolated browser | Start requests at least one second apart. Allow two concurrent requests. Keep cookies out of reports and model inputs. |

## Admission

| Admission check | YouTube | Bilibili |
| --- | --- | --- |
| Verified playable duration | Greater than 60 seconds and at most 90 minutes | Same, for the selected part |
| Views | At least 100 | At least 100 |
| Likes | At least 3 | At least 3 |
| Likes/views | At least 1% | At least 1% |
| Coins/views | Not required | At least 0.1% |
| Favorites/views | Not required | At least 0.2% |

- Apply raw ratios before smoothing. Reject missing, negative or nonfinite counts.
- Reject known durations of 60 seconds or less before detailed retrieval. Resolve ambiguous Bilibili listings by part.
- Reject unresolved durations. Check watched status, dismissals, creators and tags before and after metadata retrieval.
- Exclude the exact Bilibili tag `视频翻译` by default. Other disclosures inform the originality check.

### Pool limits

| Limit per platform | Behavior |
| --- | --- |
| 100 unique candidates per batch | Scan up to twice the missing slots per group. Give larger deficits more candidates. |
| 71 familiar slots | Count a saved interest origin once unless the origin marks a new topic. |
| 29 exploratory slots | Include new topics, unclassified sources and Home videos without a familiar origin. |
| 4 creator-only results per creator, 12 total | Independent search or Home origins bypass this limit. Archive origins need a topic query or label. |
| 320 metadata requests by default | Include blacklist sync and search refills. Count requests separately from videos. |
| 4,000 candidates | Stop at the safety limit. Honor any explicit time limit. |
| Request cap or exhausted sources | Proceed with at least 35 qualifying videos. Report the pool size and stop reason. |

1. Use saved candidates first. Pending videos compete without reserved slots.
2. Fill missing slots with the highest screening scores in each group. Break ties by canonical ID.
3. Continue searches for the group with missing slots. Stop a query after a repeated page or cursor.
4. Save each batch summary. At the request cap, count qualifying videos from the unfinished batch.

## Relevance

1. Combine 80% metadata score with 20% learned interest. Use the same model snapshot through final selection.
2. Balance query coverage. Rank by screening score minus the short-video deduction.
3. Use the first 35 positions to set the target mix. Check up to 50 candidates.
4. If necessary, check up to two more groups of 25. Stay within the pool and remaining allowance.
5. Prefer supported matches from the same group. Use the other group for remaining gaps.
6. Balance queries again. Count Home as one source. Reject clear mismatches before media retrieval.
7. Use uncertain matches last. Require evidence before publication.

| Origin | Required evidence |
| --- | --- |
| Search | The main subject and purpose support the topic and actual query. A trailer qualifies for game design only if it explains design. |
| Creator | Use the topic query that found the creator. |
| Home | An independent Home origin can qualify on its own. |

Screening uses titles, descriptions and tags. It does not assess content quality. Feedback during a round affects later rounds.

## Evidence

| Input | Rule |
| --- | --- |
| Playback | Check the selected part again. Limit the short edge to 720 pixels. Prefer small streams. |
| Captions | Prefer original English or Chinese YouTube tracks, then other original tracks. Skip automatic translation endpoints. |
| Transcription | Request audio only for optional local transcription. Missing captions do not prove silence. |
| Caption blocks | Group up to 20 seconds and 400 characters. Start a block after an omitted cue or a gap above two seconds. Keep long cues intact. |
| Frames | Sample up to 4 distinct frames with captions or 8 without captions. |
| Frame size | Test 512 or 640 pixels on the long edge. Keep original detail for targeted, detailed or captionless frames. |
| No transcript | Assess frames and visible text. Deduct 10 quality points. An access challenge pauses retrieval. |
| Quality | Assess substance, directness, original contribution and useful visuals against the video's purpose. |
| Evidence limits | A visual demonstration can establish substance. Samples cannot establish unseen pacing, speech or audio quality. |
| Unknown quality | Exclude the video. Report missing evidence separately from download failures. |
| Storage | Remove the full download after assessment. Keep captions, frames and scorecards for reuse. |

## Selection

| Step | Rule |
| --- | --- |
| Align interests | Compare assessed content with saved interests. Require medium or high confidence. Use the central subject for **Familiar**. |
| Resolve uncertainty | Require a supported search match for search-only videos. Credit relevant branches only. |
| Reuse labels | Offer up to 5 labels and 3 examples per video. Limit the batch to 60 labels, 12 examples and 6,000 reference characters. |
| Missing mapping | Keep the original label. Do not retry optional mappings. Show changed labels in **Score details**. |
| Alignment failure | Retry up to three times. Keep valid course and interest results independently. Report any fallback to exact interest matches. |
| Score | Combine quality, interest, community response, recency and creator diversity. Apply [deductions](SCORING.md#score-deductions) once. |
| Travel | Prefer destinations absent from the previous published list on that platform. Check that list again on continuation. |
| Overlap | Subtract 20 priority points per earlier overlap. Apply no cap. Leave the final score unchanged. |
| Publish | Select up to 10 videos per platform. Apply no unrelated-topic quota or minimum final score. |

Open **Score details** to inspect deductions. For [course series](SCORING.md#course-series), compare the matched episodes with the full collection.

### Send recommendations to your devices

1. Select **Yes, enter a topic** during setup or open **Preferences → Notifications**.
2. Enter a public ntfy.sh topic name or URL. Choose a name that others cannot easily guess.
3. Subscribe to the same topic on each device.
4. Select **Test** to check delivery.

Anyone with the address can read messages. Saving or disabling delivery sends no request.

| Event | Result |
| --- | --- |
| Nonempty published list, including a partial list | Send ranks, titles and links. Split long lists. Keep previews local. |
| **Send to ntfy** | Send the published list again. |
| Delivery failure | Check **Recent deliveries**. Chat and dashboard results remain available. A retry can duplicate an unconfirmed message. |

## Feedback

| Control | Meaning |
| --- | --- |
| Specific topic | Your interest in the named narrow subject |
| Broader subject | Your interest in the named larger domain |
| Depth for this video | Whether you want deeper, similar, or lighter treatment |
| Video quality | Your assessment of this video's quality |
| Watched | You watched this video |
| Dismiss | Remove this video from future recommendation lists |

1. Select **Rate**. Check the AI topic labels and prerequisite level.
2. Save each judgment separately. Use **Clear** to remove one judgment. A brown **Save** button indicates a blank group.
3. Use **Previous** or **Next** to change videos. On narrow screens, select **Back** to return to the list.

| Case | Meaning |
| --- | --- |
| High, Medium or Low | Medium interest means indifference. Medium quality means acceptable quality. |
| Too basic | Request greater depth. Keep quality and subject interest independent. |
| Topic dislike | Limit the judgment to that topic. |
| **2/4 rated** | Two groups remain incomplete. |
| **Reviewed** | All four groups have ratings. The dashboard marks the video watched unless you manually chose unwatched. |
| Open a link | Watch status stays unchanged. Unwatched videos can return. The engine infers no dislike. |

### Exclusions

- Use the creator checkbox or **Exclusions → Tags → Add**. Enter the exact platform tag.
- An unknown creator ID disables the checkbox. The video stays eligible.
- Remove manual rules in **Exclusions**. Remove or restore the built-in translation tag there.
- New rounds apply changes. Current lists and resumed rounds retain their rules. Exclusions preserve ratings and watch status.
- Bilibili sign-in and new Bilibili rounds request a complete blacklist. Use **Sync blacklist** to refresh it manually.
- Unblock imported creators on Bilibili first. A failed sync retains the account's last complete copy and reports a warning.

### Calibration

Normal ratings train the model. Optional calibration reserves 30 unrated videos across platforms. Opening **Calibration** reserves nothing.
Rate only dimensions you can judge. Each response type needs independent [evaluation](SCORING.md#calibration-and-evaluation).

## Recovery

| Condition | Action |
| --- | --- |
| Completed list or finished **Partial** list | Request a new round for more videos. |
| Incomplete batch | Continue with the batch ID. Keep saved settings, topic plan, completed results and remaining allowances. |
| Request cap | Explicitly request a higher cap if necessary. The maximum is 1,000 per platform. Previous use still counts. |
| Quota failure | Check the project quota before continuation. |
| Verification challenge | Wait before continuation. The engine checks the affected video first. A higher request cap cannot resolve verification. |
| Candidate exception | Allow up to three retries within saved limits. Resume partial files across offered routes. Continue other assessments after exhaustion. |
| Completed download with unknown quality | Report the reason. Do not download the video again for the same judgment. |
| Combined round pauses | Report the first platform, stage and cause. Both platforms stop unfinished work. Continue only on request. |
| Provisional preview | Review verified assessments in chat or the dashboard. Feedback uses saved context. Previews add no history or pending entries. |
| Early publication | Require an explicit request to publish a provisional subset. |

A round has no total time limit by default. Operation timeouts and request, media and model limits still apply.
See [failure recovery](REFERENCE.md#failure-recovery-and-progress) for access checks and retries.

## Preference transfer

Save interest edits before export. Preview the file before import. See [commands and recovery](REFERENCE.md#export-or-import-learned-preferences).

| Data | Import behavior |
| --- | --- |
| Interests, weights and uncertainty | Save the previous parameters locally. Use imported parameters for future learning. |
| Watched IDs | Add watched states. Preserve local states. |
| Coverage | Transfer up to 1,024 nodes with counts and relative ages. |
| Manual creator rules | Replace local lists. An empty list clears them. |
| Manual tag exclusions and disabled built-in tags | Replace each platform's lists. Empty lists clear manual exclusions and enable all built-in tags. Files without tag settings preserve local rules. |
| Account blacklists | Keep local account rules. |
| Titles, ratings, calibration and recommendation history | Keep these local. Earlier ratings stay visible. Only new or edited ratings update the imported model. |

## Inspect token usage

Open **Token usage**. Select a round in any state.

- Compare exploration, screening, evidence, assessment and final scoring.
- Percentages use reported input plus output. Input already includes cached tokens.
- Local steps use no model tokens. Missing measurements stay unknown.
- The report excludes host chat and subscription quota.
