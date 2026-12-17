import { state, record, draftKey, ratingGroups, savedTopic } from "./state.js";
import { el, button, link, platformName } from "./ui.js";

export function createReview(item, actions) {
  const id = item.canonical_id;
  const root = el("div", "review-content");
  const title = link(item.title, item.url, "review-title");
  const creatorName = el("p", "muted");
  const reason = el("p", "review-reason");
  root.append(title, creatorName, reason);
  const forms = [];
  const topic = el("input", "text-input");
  const normalized = (text) =>
    text
      .normalize("NFKC")
      .toLowerCase()
      .replace(/[^\p{L}\p{N}+#*]+/gu, " ")
      .trim();
  for (const [dimension, label] of ratingGroups) {
    const form = el("form", "rating-form");
    const fieldset = el("fieldset", "rating-group");
    fieldset.append(el("legend", "", label));
    const key = draftKey(id, dimension);
    const specific = dimension === "topic_interest";
    const depth = dimension === "depth";
    const target = specific
      ? topic
      : dimension === "domain_interest"
        ? el("input", "text-input")
        : null;
    const correction = specific ? el("input") : null;
    const confirmLabel = specific ? el("label", "toggle-label") : null;
    function showCorrection(data) {
      const context = data.feedback_context || {};
      const saved = data.details?.topic_interest;
      const labels = context.topics || [];
      const text = normalized(topic.value);
      confirmLabel.hidden =
        !text ||
        !labels.length ||
        labels.some((x) => normalized(x) === text) ||
        (normalized(context.mapped_topic || "") === text &&
          !(saved?.correction && normalized(saved.target) === text));
      if (confirmLabel.hidden) correction.checked = false;
    }
    const suggestions = target ? el("datalist") : null;
    const level = depth ? el("select", "select-input") : null;
    const radios = [];
    let source = "ai";
    if (target) {
      suggestions.id = `suggestions-${dimension}-${id.replace(/[^a-zA-Z0-9]/g, "_")}`;
      const targetLabel = el(
        "label",
        "field-label",
        specific ? "Topic" : "Subject",
      );
      target.type = "text";
      target.maxLength = 120;
      target.setAttribute("list", suggestions.id);
      target.placeholder =
        dimension === "domain_interest" ? "Broader subject" : "Specific topic";
      targetLabel.append(target);
      fieldset.append(targetLabel, suggestions);
    }
    if (specific) {
      correction.type = "checkbox";
      confirmLabel.append(
        correction,
        el("span", "", "Use this correction to improve future topic labels."),
      );
      fieldset.append(confirmLabel);
    }
    if (depth) {
      const levelLabel = el("label", "field-label", "Video level");
      for (const [value, text] of [
        ["unknown", "Unknown"],
        ["introductory", "Introductory"],
        ["intermediate", "Intermediate"],
        ["advanced", "Advanced"],
      ])
        level.add(new Option(text, value));
      levelLabel.append(level);
      fieldset.append(levelLabel);
    }
    const options = el("div", "rating-options");
    const values = depth
      ? [
          ["deeper", "Too basic"],
          ["suitable", "About right"],
          ["lighter", "Too advanced"],
        ]
      : [
          ["high", "High"],
          ["medium", "Medium"],
          ["low", "Low"],
        ];
    for (const [value, text] of values) {
      const option = el("label", "rating-option");
      const input = el("input");
      input.type = "radio";
      input.name = key;
      input.value = value;
      option.append(input, el("span", "", text));
      options.append(option);
      radios.push(input);
    }
    fieldset.append(options);
    const footer = el("div", "rating-footer");
    const message = el("span", "field-status");
    message.setAttribute("role", "status");
    const read = () => ({
      value: radios.find((input) => input.checked)?.value || "",
      ...(target ? { target: target.value } : {}),
      ...(specific
        ? {
            correction: correction.checked,
            expected_topic:
              state.drafts.get(key)?.expected_topic ??
              savedTopic(record(id).details),
          }
        : {}),
      level: level?.value ?? "unknown",
      level_source: source,
    });
    const remember = () => {
      state.drafts.set(key, read());
      if (!state.busy.has(key)) state.notes.delete(key);
      updateFooter();
    };
    radios.forEach((input) => input.addEventListener("input", remember));
    target?.addEventListener("input", () => {
      if (specific) {
        correction.checked = false;
        showCorrection(record(id));
      }
      remember();
    });
    if (specific) correction.addEventListener("change", remember);
    level?.addEventListener("change", () => {
      source = "user";
      remember();
    });
    const save = button(
      "Save",
      () => form.requestSubmit(),
      "button primary small",
    );
    const clear = button(
      "Clear",
      () =>
        actions.rate(id, dimension, { ...read(), value: "clear" }, key, read()),
      "button quiet small",
    );
    footer.append(message, clear, save);
    fieldset.append(footer);
    form.append(fieldset);
    form.onsubmit = (event) => {
      event.preventDefault();
      const payload = read();
      if (!payload.value) {
        state.notes.set(key, { kind: "error", text: "Choose a rating." });
        updateFooter();
        return;
      }
      actions.rate(
        id,
        dimension,
        depth ? { ...payload, target: topic.value } : payload,
        key,
        payload,
      );
    };
    function updateFooter(data = record(id)) {
      const note = state.notes.get(key);
      const unrated = !data.details?.[dimension];
      const dirty = state.drafts.has(key);
      const busy =
        state.busy.has(key) ||
        ((specific || depth) &&
          state.busy.has(draftKey(id, specific ? "depth" : "topic_interest")));
      message.textContent =
        dirty && !busy && note?.kind !== "error" ? "Unsaved" : note?.text || "";
      message.className = `field-status ${note?.kind || ""}`;
      save.classList.toggle("unrated", unrated);
      save.setAttribute(
        "aria-description",
        unrated
          ? `No saved rating for ${label}.`
          : `Saved rating for ${label}.`,
      );
      save.disabled = busy;
      clear.disabled =
        busy ||
        (!dirty &&
          unrated &&
          !(
            specific &&
            (data.feedback_context?.mapped_topic ||
              (data.details?.depth?.target &&
                data.details.depth.target !==
                  data.feedback_context?.topics?.[0]))
          ));
    }
    function update(data) {
      const context = data.feedback_context || {};
      const saved = data.details?.[dimension] || {};
      const prior = state.drafts.get(key) || saved;
      const choices =
        dimension === "domain_interest"
          ? context.domains || []
          : context.topics || [];
      const focus = document.activeElement;
      const editing = fieldset.contains(focus);
      if (!editing || !state.drafts.has(key)) {
        radios.forEach(
          (input) => (input.checked = input.value === prior.value),
        );
        if (target)
          target.value =
            prior.target ??
            (specific
              ? (data.details?.depth?.target ?? context.mapped_topic)
              : null) ??
            choices[0] ??
            "";
        if (specific) {
          correction.checked = !!prior.correction;
          showCorrection(data);
        }
        if (depth) {
          source = prior.level_source === "user" ? "user" : "ai";
          level.value =
            source === "user"
              ? prior.level
              : context.audience_level || prior.level || "unknown";
        }
      }
      const choicesKey = suggestions && JSON.stringify(choices);
      if (suggestions && suggestions.dataset.choices !== choicesKey) {
        suggestions.dataset.choices = choicesKey;
        suggestions.replaceChildren(
          ...choices.map((value) => new Option(value, value)),
        );
      }
      updateFooter(data);
    }
    root.append(form);
    forms.push(update);
  }
  const creator = el("div", "creator-rule");
  const creatorLabel = el("label", "toggle-label");
  const toggle = el("input");
  toggle.type = "checkbox";
  creatorLabel.append(
    toggle,
    el("span", "", "Exclude this creator from future rounds"),
  );
  const explanation = el("p", "muted compact");
  explanation.setAttribute("role", "status");
  creator.append(creatorLabel, explanation);
  toggle.onchange = () => actions.creator(id, toggle.checked);
  root.append(
    creator,
    button("Score details", () => actions.score(item), "button details-button"),
  );
  return {
    element: root,
    update(latest = item) {
      item = latest;
      if (title.textContent !== item.title) title.textContent = item.title;
      if (title.getAttribute("href") !== item.url) title.href = item.url;
      const summary =
        item.quality_evidence?.summary ||
        (item.score != null
          ? "Selected for your recommendation list."
          : "An extra example for your feedback.");
      if (reason.textContent !== summary) reason.textContent = summary;
      const data = record(id);
      creatorName.textContent =
        data.creator?.name ||
        data.creator?.creator_id ||
        platformName(item.platform);
      forms.forEach((update) => update(data));
      const busy = state.busy.has(
        `creator:${data.creator?.platform}:${data.creator?.creator_id}`,
      );
      const note = state.notes.get(`creator:${id}`);
      if (!busy) toggle.checked = !!data.creator?.excluded;
      toggle.disabled =
        busy || !data.creator?.creator_id || !!data.creator?.imported;
      explanation.textContent =
        note?.text ||
        (data.creator?.imported
          ? "Managed on Bilibili."
          : !data.creator?.creator_id
            ? "Creator ID is unavailable."
            : "");
    },
  };
}
