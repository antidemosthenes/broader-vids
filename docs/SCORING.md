# Scoring rules

| Question | Current rule | Implementation |
| --- | --- | --- |
| [Can the video enter the pool?](#eligibility) | Check raw counts, duration and exclusions. | `recommendations/screening.py` |
| [Which videos need inspection?](#community-response-and-screening) | Balance query coverage and screening priority. | `engagement.py`, `personalization.py`, `ranking.py` |
| [Does the evidence support a score?](#initial-quality-and-interest) | Require at least 60 quality points. | `evidence/scoring.py`, `recommendations/quality.py` |
| [What determines the score?](#full-ranking) | Combine five components. Apply [deductions](#score-deductions) once. | `recommendations/ranking.py` |
| [Does a course qualify?](#course-series) | Count only verified parts or matching episodes. | `series.py`, `collection_series.py`, `learning/alignment.py` |
| [Why can a lower score appear first?](#selection-order) | Apply destination preference and overlap cost. | `recommendations/diversity.py` |
| [What does a rating change?](#structured-feedback) | Update one dimension at its saved scope. | `learning/feedback.py`, `learning/scoped.py` |
| [How reliable are predictions?](#calibration-and-evaluation) | Compare predictions with independent ratings. | `learning/calibration.py`, `learning/evaluation.py` |
| [What transfers?](#transfer-of-learned-parameters) | Transfer learned parameters and uncertainty. | `learning/transfer.py` |

Paths start at `src/broader_vids/`. Unqualified filenames refer to `recommendations/`.
Both hosts use these formulas. Different models can produce different assessments.
Predictions apply to videos and contexts with feedback. They do not measure universal quality.

## Terms

| Term | Meaning |
| --- | --- |
| Prior | A model assumption before the current observations |
| Posterior | The distribution after the model includes those observations |
| Predictor | A measured or derived input to a model |
| Likelihood | The probability model for observed feedback |
| Holdout | Feedback reserved for testing before training |
| Calibration | Comparison between predicted responses and observed responses |
| Provenance | Information about a video's source and the uploader's contribution |
| Ordinal response | An ordered category such as Low, Medium, or High |
| BV ID | Bilibili identifier for one upload, which can have multiple parts |
| CID | Bilibili identifier for the video content of a part |
| MAP | Maximum a posteriori estimate of the model parameters |

## Eligibility

| Check | YouTube | Bilibili |
| --- | --- | --- |
| Verified playback | Over 60 seconds through 90 minutes | Same range for the selected part |
| Minimum views and likes | 100 views and 3 likes | 100 views and 3 likes |
| Minimum like rate | 1% | 1% |
| Minimum coin and favorite rates | None | 0.1% coins and 0.2% favorites |
| Exclusions | Watched, dismissed, excluded creator or exact tag | Same checks. Default exclusion includes `视频翻译`. |
| Final selection | Known evidence quality ≥ 60/100 | Same threshold |

- Check raw counts before smoothing. Reject missing required metrics. Learned preferences cannot override eligibility.
- Match YouTube results by ID. A request with 50 IDs does not define a screening group or baseline.
- Check creator IDs against the round's saved exclusions. Unknown IDs stay eligible. Exclusions add no negative ratings.
- An access failure leaves quality unknown. A missing score excludes the candidate.
- Use evidence quality before final deductions. No minimum final score applies.

## Score deductions

| Rule | Condition | Points | Where it applies |
| --- | --- | ---: | --- |
| Missing transcript | No usable captions or transcription | 10 | Evidence quality after the duration benefit. Apply the same adjustment to learned quality. |
| Short video | Playback below 12 minutes | Up to 30 | Inspection priority uses metadata duration. Final scoring uses verified playback. |
| Portrait video | Verified playback height exceeds width | 5 | Final score. Square, landscape and unknown dimensions cost zero. |
| [Course series](#course-series) | Verified long Bilibili series and a recorded lesson | 25 | Final score, once per video. |

Quality and final scores have a floor of zero. The dashboard already includes the applicable deductions.
Frame resizing does not change playback orientation.

### Short video

Use fractional seconds for $t$. Round the result to four decimal places.

$$
P_{\mathrm{short}}(t)=30\max\left(0,\min\left(1,\frac{720-t}{660}\right)\right).
$$

| Minutes | 2 | 3 | 5 | 8 | 10 | 12 or more |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Points | 27.27 | 24.55 | 19.09 | 10.91 | 5.45 | 0 |

### Course series

Deduct **25 points** if all conditions hold.

| Check | Required evidence | If the check fails |
| --- | --- | --- |
| Platform | Bilibili | YouTube playlists receive no deduction. |
| Membership | At least two verified parts or two distinct episodes in the candidate's group | Skip classification. |
| Duration | Group total above 18,000 seconds | Exactly five hours costs zero. |
| Content | The existing alignment batch identifies a recorded lesson with medium or high confidence. | Other content costs zero. Report missing or uncertain classifications in `course_series_warnings`. |

**Detection order**

1. Check the archive under one BV ID. Check the selected part, consecutive part numbers, unique CIDs, durations and declared count.
2. Use that archive if it qualifies. Otherwise, check the collection in the existing metadata response.
3. Check the collection count and membership. Require the selected upload's duration to match the sum of its parts.
   Ignore paired label brackets when comparing titles for the same BV ID. Reject conflicting text or numbers.
4. Compare the selected video with each original title across all sections. Normalize case, Chinese script and character width.
5. Exclude trailers, announcements, conflicting sources and conflicting episode numbers. Use the rules below.
6. Count the full duration of each matching BV ID once. Send only qualifying series to the existing classification batch.

| Grouping rule | Scope | Membership |
| --- | --- | --- |
| Course name followed by `#` and a number | All sections | Match the name before `#`. Require a consecutive pair. Ignore shared suffixes and unnumbered entries. |
| Title pattern | All sections | Compare fields in the same position. Keep matching separators and fixed text. Let the lesson number and topic vary. |
| Named course | All sections | Match the course name before an episode marker. Require at least one consecutive pair. Allow other gaps. |
| Shared text | All sections | Match a label at the start, at the end or in the same middle field. Exclude titles where the label moves. |
| Numbers alone | Same section and source | Count only the consecutive sequence that includes the selected video. Reject duplicate numbers. |

For other patterns with a mix of numbered and unnumbered lessons, use the shared label. Use numbers alone as a fallback.

**Title patterns**

- Compare fields by position, regardless of the length of earlier fields.
- Require at least two letters or Chinese characters. Count one matching separator on each side of the field.
- Require three characters for numbered patterns and four for unnumbered patterns. For example, `-电学-` counts as four.
- For two unnumbered fields with a single separator, use the shared text rules below. A separator alone cannot establish a series.
- Prefer the field that separates repeated groups. For example, `电学` and `力学` can identify two series under `物理`.
- Prefer the larger group when the evidence is equal. Skip a tie between different groups.
- If all lessons have numbers, require a consecutive pair and reject duplicate numbers.

**Shared text without a fixed pattern**

| Label | Minimum length |
| --- | --- |
| Plain text | Six Chinese characters or three English words. Ignore generic words such as `course`. |
| Text ending with `系列`, `课程` or `课堂` | Four Chinese characters |
| Text inside brackets | Four Chinese characters or two English words |

Keep both sides of a slash together. Match each title directly to the selected title.
Keep a single leading abbreviation such as `MIT` with an English subject. Reject conflicting university names.

| Example | Decision |
| --- | --- |
| `【电赛】TI教程#1_入门` and `电赛TI教程#2，时钟` | Match `【电赛】TI教程#{n}`. Exclude `电赛TI教程答疑` and `【电赛】小车教程#1`. |
| `第一课-电学-法拉第` and `第二课-电学-电场线` | Infer `第{n}课-电学-{topic}`. Exclude `第三课-力学-电学`. |
| `量子动力学 第十二讲` and `量子动力学 第13讲` | Same name and consecutive numbers. Check duration and content. |
| `1 幺半群1`, `2 幺半群2` and `3 群的定义` | Count the three lessons. Exclude an unnumbered introduction. |
| `Lecture 1` and `Lecture 2` | Require a specific section name and consistent source evidence. |
| Three independent quantum lectures from different sources | Shared subject alone gives no match. |
| `优质课高中/省赛 涡流、电磁阻尼和电磁驱动` and `优质课高中/省赛 光学` | Match the shared prefix. Exclude `优质课高中/市赛` and `万有引力定律 优质课高中/省赛`. |
| Four-hour course inside a 20-hour collection | Count four hours. Deduct zero. |

Open **Score details** for the source, collection size, matched series, episode count, duration and classification or skip reason.
The report stores the result in `ranking_adjustments.course_series` and the deduction in `ranking_adjustments.course_series_penalty`.

## Community response and screening

| Input | Rule |
| --- | --- |
| Rate | Divide each count by views. YouTube uses likes. Bilibili gives equal weight to likes, coins and favorites. |
| Baseline $b$ | Use the middle sorted rate from at least 10 valid platform observations. Apply a minimum of $10^{-6}$. |
| Fewer observations | Use 0.03 for likes, 0.01 for coins and 0.02 for favorites. |
| Missing count or zero denominator | The helper returns 50. The raw admission check still rejects the video. |

For metric count $c$, views $v$, and platform baseline $b$, the adjusted rate is

$$
\widehat r=\frac{c+1000b}{v+1000}.
$$

The metric score is

$$
 e=100\sigma\left(\operatorname{clip}\left(\log\frac{\max(\widehat r,10^{-12})}{b},-8,8\right)\right),
 \qquad \sigma(z)=\frac{1}{1+e^{-z}}.
$$

### Inspection priority

| Stage | Calculation |
| --- | --- |
| Pool | Fill 71 familiar and 29 exploratory slots. Use the [batch limits](WORKFLOW.md#pool-limits). |
| Metadata | 70% community response + 30% title anchors. An anchor is a query term in the metadata. |
| Learned interest | Use a verified topic from the title or tags, then a broad subject, then 50. Count each topic once. |
| Depth | Average only verified levels. Count each topic once. |
| Screening | 80% metadata + 20% learned interest. Exclude estimates of content quality. |
| Priority | $I=S_{\mathrm{screen}}-P_{\mathrm{short}}(t)$ with metadata duration. Negative values remain valid. |
| Query coverage | Prefer fewer selections. For multiple origins, use the largest count. Break ties by priority, then canonical ID. |
| Origin | Use the actual seed query for a creator. Use retrieval family if necessary. Home shares one inspection key. |
| Relevance | The first 35 positions set group targets. Rebalance supported origins after [relevance checks](WORKFLOW.md#relevance). |

- Pending videos receive no reserved slots. Duplicate and rejected videos fill no slots.
- Freeze the model and creator rules for the round. Use them for continuation, preview and publication.
- Save ratings immediately. Fit the model when necessary before a new round or preference export.

## Initial quality and interest

| Criterion | Initial content weight | Meaning |
| --- | ---: | --- |
| Substance | 40% | Useful explanations or substantive content |
| Directness | 25% | Relevant content without avoidable repetition or filler |
| Original contribution | 25% | Evidence of the uploader's own contribution |
| Purposeful visuals | 10% | Visual material that supports the content |

| Evidence | Interpretation |
| --- | --- |
| Instruction | Require the explanations that the lesson needs. Demonstrating software does not establish an explanation of its algorithm. |
| Travel, crafts, games and performances | Assess visible places, actions, execution and outcomes according to purpose. |
| Directness | Judge sampled focus. Gaps widen uncertainty. Samples cannot establish full pacing or continuity. |
| Visuals | Check contrast, framing, legibility and diagrams. Simple slides or phone recordings can qualify. |
| Captions | Keep cue IDs for each cited block. Text alone cannot establish visual quality or AI generation. |
| Originality | Consider links, repost declarations, `中配` and YouDub. Separate source quality from uploader contribution. Leave unknown copyright codes unresolved. |
| Unsupported evidence | A title card alone can leave quality unknown. Keep unsupported properties unknown. Use a new evidence run if necessary. |
| Audio | Exclude audio quality. Silent frames cannot establish musical performance quality. |

- A short explanation can receive high grades. A course label alone costs no quality points. Creator reputation guarantees no grade.
- Require the current scoring rubric for new work and cache reuse. Keep existing scorecards.
- Grade each supported criterion from 0 to 4. Use $u_j=\mathrm{grade}_j/4$.
- Keep unsupported grades unknown. Use a prior mean of 0.5 and a missingness predictor.

For duration $t$ seconds, the derived initial quality index is

$$
d=\min(t/3600,1),\qquad Q_0=95\sum_j w_j u_j+5d.
$$

The duration benefit stops at five points after one hour. These weights express design choices.
Keep the saved holistic score as a separate observation.

### Interest and topic labels

| Context | Initial probability $I_0$ |
| --- | ---: |
| Related domain | 0.75 |
| Known unrelated domain | 0.35 |
| Unknown domain | 0.50 |

- Align up to 35 assessed titles, summaries and labels in one text batch. Ignore retrieval origin.
- Accept canonical matches at medium or high confidence. Preserve original labels and user ratings.
- Match the central subject. A crime investigation can qualify without establishing guilt. Preserve uncertainty about allegations.
- Limit each new topic label to 120 characters and 12 words. Remove citations, instructions, control characters and editing notes.
- Filter fresh and saved labels before validation. Retain raw responses, scores and explicit targets. Retry remaining errors within the saved limits.

## Full ranking

The initial weighted score is

$$
B=0.60Q+0.25I+0.05E+0.05R+0.05D.
$$

| Component | Weight | Value on a 0–100 scale |
| --- | ---: | --- |
| Quality $Q$ | 60% | Learned [ordinal quality](#ordinal-quality) or initial quality |
| Interest $I$ | 25% | Learned [interest](#topic-and-broad-subject-interest) with [depth fit](#depth-fit) or initial interest |
| Community $E$ | 5% | Adjusted rate score |
| Recency $R$ | 5% | $100/(1+a/10)$ for age $a$ in years. Use 50 for an unknown date. |
| Creator diversity $D$ | 5% | $100/(1+n+0.1h)$. Count current picks in $n$ and recent exposures in $h$ for that creator. |

Use the calibrated score $L$ from the weighted components. Apply [final deductions](#score-deductions) once.

$$
S=\max(0,L-P_{\mathrm{short}}-P_{\mathrm{portrait}}-P_{\mathrm{course}}).
$$

### Selection order

1. Prefer countries and territories absent from the previous published list for this platform. Relax this preference to fill gaps.
2. Count each earlier overlapping pick once in $n_i$. Use only relevant queries.
3. Select the greatest priority $U_i$ in the destination group. Allow negative priority.
4. Break ties by higher final score, fewer overlaps, then greater canonical ID.

$$
C_i=20n_i,\qquad U_i=S_i-C_i.
$$

| Overlap signal | Match |
| --- | --- |
| Query | Shared verified query. A shared Home source does not qualify. |
| Topic | Normalized primary label, including possessives and multiword phrase containment. Broad subjects and missing labels do not qualify. |
| School course | Shared secondary-school or Gaokao markers in titles or tags |
| Travel | Shared assessed destination |

The cost has no cap. It changes order only. `selection_diversity` records count, cost and priority.
Incomplete labels can allow repeated subjects. Discovery can vary. Final scores receive no random bonus.
Previews use the saved model and accepted mappings. They create no recommendation history.

## Structured feedback

| Input | Effect |
| --- | --- |
| Blank or **Clear** | No active observation for that dimension |
| Medium interest | Indifference |
| Medium quality | Acceptable quality |
| Edit | Replace the effective observation. Keep other dimensions independent. |
| Topic or level correction | Use the user's label. The engine can label older videos from retained captions. |
| Tag exclusion | Require an observed tag match during screening and selection. Add no training label. |

### Topic and broad-subject interest

Each user-selected topic or subject uses a separate Dirichlet categorical model.
For initial mean $b$, its Low/Medium/High prior is

$$
\alpha=2\left((1-b)^2,\ 2b(1-b),\ b^2\right).
$$

Use $b=0.75$ for an onboarding-related topic or subject and $b=0.35$ otherwise.
Current distinct-video category counts $n$ give posterior $\operatorname{Dirichlet}(\alpha+n)$.
The interest index is $100[P(\mathrm{High})+0.5P(\mathrm{Medium})]$.

#### Rating scope

- The earliest explicit topic or depth action anchors the topic's parent domains.
- Edits and clears preserve that anchor. An explicit onboarding change can change the prior.
- A topic judgment does not update parent, sibling, global, or creator dislikes.
- Canonical alignment contributes to broad-domain lookup. It does not replace assessed specific or broad labels. Lookup also retains raw broad labels so existing subject ratings and learned coefficients remain usable.
- New rounds do not inherit final interest membership from retrieval domains when content labels are missing.
- Manual per-video topic and domain feedback contributes at its own scope. Matching specific-topic scores take precedence over broad-root scores.

#### Lookup order

- Depth feedback then adjusts interest for the assessed topic and audience level. Direct feedback for that level takes precedence over transferred depth fit.
- Several matching topic scores use an average.
- A saved topic change moves the active depth observation to the same target and retains its level and response.
- Each video contributes at most one active observation per dimension.
- When targets conflict, use the specific interest target. Keep imported counts unchanged.

#### Label corrections

- The engine can match a new primary topic to an established label.
- User-approved corrections for the same video take precedence over model matches.
- The effective primary replaces the original primary for preference lookup and overlap detection.
- Independent secondary labels remain available. The original label stays in the quality evidence.
- The mapping changes no quality grade. Only a saved rating contributes an observation.

### Depth fit

Depth uses an exact categorical model for each observed topic and audience level.
The responses are **Want deeper**, **Suitable** and **Want lighter**.
Their Dirichlet prior is $(0.5,1,0.5)$.
For an observed level, $s=P(\mathrm{suitable})$ multiplies interest odds by $s/(1-s)$.
Its prior mean of 0.5 is neutral.

For a level without direct feedback, a separate directional model transfers information within that topic.
Encode introductory, intermediate, and advanced as $l=0,1,2$.
A latent preferred level has prior $\mu\sim N(1,1.5^2)$.
With $w=0.75$, its likelihood is

$$
P(\mathrm{deeper}\mid\mu,l)=\sigma(\mu-l-w),
\quad P(\mathrm{lighter}\mid\mu,l)=\sigma(l-\mu-w),
$$

$$
P(\mathrm{suitable}\mid\mu,l)=1-P(\mathrm{deeper})-P(\mathrm{lighter}).
$$

- Adaptive one-dimensional quadrature approximates this posterior.
- The transfer adds $\operatorname{logit}(s_{post})-\operatorname{logit}(s_{prior})$ to interest log odds.
- No feedback gives no adjustment. **Want deeper** shifts preference upward. **Want lighter** shifts preference downward.
- Direct categorical feedback takes precedence when that candidate level receives observations.
- The directional model does not add duplicate categorical counts.
- Directional transfer adjusts ranking. It does not model joint probabilities. Its fixed width cannot model every response distribution.
- The exact categorical consistency result applies to directly observed topic-level groups.
- No unconditional convergence claim applies to transferred scores at an unobserved level.
- The engine clips depth suitability to $10^{-12}$ through $1-10^{-12}$ before conversion to log odds.

#### Audience levels

- Depth does not change quality or domain interest.
- Unknown audience levels retain feedback but do not adjust future scores.
- The model supplies a cited level when the evidence supports one. The user can override that level.
- An explicit Unknown choice prevents the AI estimate from overriding that judgment.
- Later labels can resolve a pending AI level. Errors in estimated levels can still bias depth predictions.
- Duration does not establish audience level.

### Logistic components

Each categorical quality judgment supplies logistic events with Gaussian priors.

$$
y_i\sim\operatorname{Bernoulli}(\sigma(o_i+x_i^T\beta)),
\qquad \beta_j\sim N(0,s_j^2).
$$

- Numerical clipping keeps offsets finite. It does not limit the final learned probability.
- An offset also enters as a predictor, so learning can cancel that offset.
- Prior standard deviations are 0.60 for domain and topic corrections and 0.35 for other implemented corrections.
- These priors have full support and fixed finite precision.
- Quality predictors include criteria, missingness indicators, duration, platform, and source indicators.
- Several tags form one predictor vector for one judgment. They do not create duplicate observations.
- The engine rebuilds models from current training labels. An edit replaces one effective observation.

### Ordinal quality

The model uses two stages.

$$
a=P(\mathrm{Medium\ or\ High}),\quad b=P(\mathrm{High}\mid\mathrm{not\ Low}).
$$

The category probabilities are $(1-a,\ a(1-b),\ ab)$.

- A Low response supplies only the first-stage event. Medium and High responses also supply the conditional second-stage event.
- Both stages describe one categorical judgment.
- The quality index is $Q=100[0.5P(\mathrm{Medium})+P(\mathrm{High})]$.
- The index measures expected ordinal utility. It does not measure binary approval.
- Stage offsets start from the quality prior. Learned corrections can cancel them.

## Calibration and evaluation

| Decision | Rule |
| --- | --- |
| Reserve | Select 15 unrated videos per platform. Balance available groups. Limit repeated creators and retrieval families. |
| Holdout | Exclude training creators. Keep all feedback for a reserved creator outside training until release. |
| Release | Save evaluation first. Require at least 26 judgments per main channel for a completed review. |
| Expiration | An incomplete reservation expires after 60 distinct newly rated videos. Expiration does not prove calibration. |
| Metrics | Report Brier score, log loss, prior comparisons and creator-group bootstrap intervals. Use multiclass losses for categories. |
| Limits | Reliability bins compare predicted and observed binary frequencies. Small samples cannot guarantee interval coverage or semantic diversity. |

### Development checks

1. A thirty-video cohort and at least 26 judgments per main channel.
2. At least ten judgments per channel and platform.
3. At least eighteen training judgments for each active main response type.
4. At least eight holdout judgments with two examples in each of two response categories.
5. At least six holdout creator groups for each checked response type.
6. No detected Brier degradation relative to the prior.

#### Evaluation limits

- The check includes mixed binary and structured response types separately.
- Only known-level depth feedback can establish known-level depth coverage.
- The separate overall model is outside this main-channel check.
- Wide intervals do not prove equivalence or improvement.
- Read-only status does not fit a missing model.
- Changed labels or effective features invalidate affected frozen evaluations.
- A new response type requires new holdout coverage.
- Training on released labels does not replace the earlier test result.

### Evidence maintenance

- Evidence maintenance adds derived feature records after source checks.
- Corrections include the current missing-caption deduction, which replaces any earlier deduction.
- Corrections preserve original ratings, scorecards, and captured features.
- Incomplete source metadata can pause quality fitting.
- Maintenance uses retained frames and captions without downloading replacement media.

## Transfer of learned parameters

| Data | Representation or effect |
| --- | --- |
| Compatibility | Export preference format 5. Accept formats 4 and 5 with model 8 and feature format 1. |
| Starter | Keep interests, parameters and uncertainty. Clear watched IDs, creator exclusions and exploration progress. |
| Logistic groups | Names, means and full covariance or precision. Aggregate sparse precision before export. Exclude observation rows. |
| Categories | Dirichlet concentration parameters and aggregate counts |
| Depth | Posterior summaries and a 3 × 3 table of level and response counts per topic |
| Quality | Both conditional models |
| Coverage | Up to 1,024 nodes, relative ages and counts by platform and root. Merge counters by maximum. Missing counters start at zero. |
| Watched IDs | Merge IDs without titles, ratings or chronology. |
| Creator exclusions | Replace manual creator lists. Keep account blacklists local. |
| Tag settings | Format 5 replaces `preferences.excluded_tags` and `preferences.disabled_builtin_tags` for each platform. Format 4 and the starter preserve local tags. |
| Local data | Preserve corrections, ratings and lists locally. Exclude test cohorts and validation claims from transfer. |

### Update the imported model

Use the saved Gaussian approximation as a proper prior.

$$
\beta\sim N(m_0,\Sigma_0),\qquad
\log p(\beta\mid D_{\mathrm{new}})
=-\tfrac12(\beta-m_0)^\top\Sigma_0^{-1}(\beta-m_0)
+\sum_{i\in D_{\mathrm{new}}}\log p(y_i\mid x_i,\beta)+C.
$$

- The implementation preserves off-diagonal correlations. New coefficients receive the usual independent proper priors.
- MAP fitting and a full Hessian update the imported Gaussian approximation.
- Sequential Bayesian updates cannot reconstruct the original non-Gaussian posterior from aggregate parameters.
- Immediately after import, predictions and parameter uncertainty match the exported approximation, subject to floating-point arithmetic.
- Per-video corrections and local exclusion rules are outside this comparison.
- For each categorical group, new counts add to the imported concentration vector.
- Depth fitting combines imported aggregate counts with new counts and repeats its numerical integration.
- Each topic uses at most nine level-response counts. This is the same likelihood as separate response rows.

### Ratings after import

- Local ratings saved before import do not enter these likelihoods again.
- Editing an older rating supplies one new post-import observation. Later edits replace that post-import observation.
- Clearing it removes its post-import contribution.
- Clearing cannot remove an unidentified historical observation embedded in the imported aggregate posterior.
- Import the recovery file to restore its parameters.
- Repeated import replaces the baseline. It does not add two copies of the same parameters.
- Frozen evaluation results cannot cross an import boundary.
- The consistency assumptions below apply to a fixed imported proper prior and sufficiently many subsequent distinct-video observations.
- Repeated transfers of successively approximated posteriors do not establish unconditional consistency.

## Consistency assumptions

Each edit replaces one observation. More ratings cannot identify unobserved topics or confounded creator effects.
The following conditions assume a fixed model and finite feature support.

1. Distinct videos supply stationary, conditionally independent responses with probabilities strictly between zero and one.
2. Each covered context has positive limiting observation frequency. Missing labels do not select outcomes after conditioning on modeled features.
3. The true conditional logits lie within the implemented offset and feature family.
4. The prediction target is identifiable on the covered support. Redundant coefficients need not be separately identifiable.
5. The prior is proper and positive near the true target, with fixed finite precision.
6. Plug-in component offsets converge uniformly where an overall or ordinal stage uses them.

### Limits of inference

- Under regular finite-dimensional conditions, the exact posterior concentrates around the true identified target. Consequently, predictions converge on the covered support.
- The normalized likelihood contrast is a negative weighted sum of Bernoulli KL divergences. Positive coverage and identifiability separate the truth from alternatives.
- The fixed Gaussian log prior divided by sample size tends to zero. Its positive local density supplies prior mass near the truth.
- The standard concentration argument then applies on the identifiable design span. Null-space coefficients can retain prior uncertainty.
- Uniformly vanishing offset errors preserve the limiting likelihood contrast.

#### Numerical methods

- Routine inference uses MAP with a Laplace approximation. Small models use a full Hessian.
- Larger models use matrix-free preconditioned conjugate gradients.
- Prediction uses finite Gaussian quadrature.
- Numerical approximations have conditional asymptotic support. Finite samples can introduce error.
- For a fixed categorical group, the exact posterior is $\operatorname{Dirichlet}(\alpha+n)$.
- If that group's distinct-video sample grows under stationary independent responses, empirical proportions converge and posterior variance tends to zero.
- Each topic or level group needs its own coverage.
- The ordinal model also requires positive second-stage frequency and well-specified conditional models.

#### Coverage limits

- The project does not claim unconditional consistency for growing hierarchies, changing preferences, missing predictors, selective feedback, or arbitrary adaptive retrieval.
- Difficulty-related abstentions can violate the missing-label assumption.
- Model misspecification can produce a best-fitting approximation instead of the actual preference.
- There is no fixed observation cap, forgetting window, or learned correction cap.
- Unseen features retain prior uncertainty.
- Evidence-sensitivity intervals remain separate from point predictions. Persistent artificial measurement noise does not enter the point prediction.

## References

- [Stan regression models](https://mc-stan.org/docs/stan-users-guide/regression.html).
- [Stan categorical and Dirichlet distributions](https://mc-stan.org/docs/functions-reference/multinomial-distribution.html).
- [Miller, 2021](https://www.jmlr.org/papers/v22/20-469.html) — posterior concentration and Laplace conditions.
- [Kasprzak, Giordano, and Broderick, 2025](https://www.jmlr.org/beta/papers/v26/24-0619.html) — finite-sample Laplace accuracy.
- [Li et al.](https://arxiv.org/abs/1003.5956) — assumptions for offline recommendation evaluation.
