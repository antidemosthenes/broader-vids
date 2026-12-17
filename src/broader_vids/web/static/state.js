export const ratingGroups = [
  ["topic_interest", "Specific topic"],
  ["depth", "Depth for this video"],
  ["quality_level", "Video quality"],
  ["domain_interest", "Broader subject"],
];

export const missingRatings = (details = {}) =>
  ratingGroups
    .filter(([dimension]) => !details[dimension])
    .map(([, label]) => label);

export const state = {
  view: "recommendations",
  platform: "youtube",
  exclusionTab: "creators",
  data: { runs: {}, videos: {}, pending_items: {}, pending: {} },
  calibration: [],
  exclusions: { creators: {}, tags: {}, bilibili_sync: {} },
  selected: new Map(),
  scrolls: new Map(),
  inspectorScrolls: new Map(),
  drafts: new Map(),
  tagDrafts: new Map(),
  search: new Map(),
  busy: new Set(),
  notes: new Map(),
  generation: 0,
  readVersion: 0,
  ready: false,
  reviewOpen: false,
};

export const contextKey = () => `${state.view}:${state.platform}`;
export const draftKey = (id, dimension) => `${id}|${dimension}`;
export const selectedId = () => state.selected.get(contextKey());

export function record(id) {
  const current = state.data.videos[id];
  const calibration = state.calibration.find(
    (entry) => entry.item.canonical_id === id,
  );
  return current && calibration
    ? { ...current, ...calibration }
    : current || calibration || { details: {}, feedback_context: {} };
}

export const savedTopic = (details) =>
  details?.topic_interest?.target ?? details?.depth?.target ?? "";

export function entries() {
  if (state.view === "calibration")
    return state.calibration
      .filter((entry) => entry.item.platform === state.platform)
      .map((entry) => ({ ...entry.item, quality_evidence: {}, ...entry }));
  return state.data.runs[state.platform]?.selected || [];
}

export function updateRecord(id, fields) {
  if (state.data.videos[id]) Object.assign(state.data.videos[id], fields);
  const calibration = state.calibration.find(
    (entry) => entry.item.canonical_id === id,
  );
  if (calibration) Object.assign(calibration, fields);
}

export function updateRating(id, dimension, payload, saved) {
  const details = { ...record(id).details };
  if (saved && ["topic_interest", "depth"].includes(dimension)) {
    for (const field of ["topic_interest", "depth"]) {
      if (saved[field]) details[field] = saved[field];
      else delete details[field];
    }
  } else if (payload.value === "clear") delete details[dimension];
  else details[dimension] = { ...payload };
  const context = record(id).feedback_context;
  if (
    dimension === "topic_interest" &&
    payload.value === "clear" &&
    context?.mapped_topic
  )
    updateRecord(id, {
      details,
      feedback_context: { ...context, mapped_topic: null },
    });
  else updateRecord(id, { details });
}

export function applyTagRules({ tags, tag_revision = 0 }) {
  if (tag_revision < (state.exclusions.tag_revision || 0)) return;
  state.exclusions.tags = tags;
  state.exclusions.tag_revision = tag_revision;
}

export function applyExclusions(exclusions) {
  const previous = state.exclusions;
  const staleCreators = (exclusions.revision || 0) < (previous.revision || 0);
  applyTagRules(exclusions);
  const tagRules = state.exclusions.tags;
  const tagRevision = state.exclusions.tag_revision;
  state.exclusions = {
    ...exclusions,
    ...(staleCreators
      ? {
          revision: previous.revision,
          creators: previous.creators,
          bilibili_sync: previous.bilibili_sync,
        }
      : {}),
    tags: tagRules,
    tag_revision: tagRevision,
  };
  const creators = state.exclusions.creators || {};
  const creatorIndex = new Map(
    Object.entries(creators).map(([platform, rules]) => [
      platform,
      new Map((rules || []).map((rule) => [rule.creator_id, rule])),
    ]),
  );
  const update = (entry) => {
    const creator = entry.creator;
    if (!creator) return;
    const rule = creatorIndex.get(creator.platform)?.get(creator.creator_id);
    entry.creator = {
      ...creator,
      excluded: !!rule,
      imported: !!rule?.imported,
    };
  };
  Object.values(state.data.videos).forEach(update);
  state.calibration.forEach(update);
}
