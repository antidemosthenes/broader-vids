import { get, request } from "./api.js";
import { createNotifications } from "./notifications.js";

function createYouTubeKey() {
  const find = (id) => document.getElementById("youtube-" + id);
  const form = find("form"),
    input = find("key"),
    dialog = find("dialog"),
    status = find("status");
  let busy = false;
  function syncSave() {
    find("save").disabled = busy || !input.value.trim();
  }
  function visibility(show) {
    input.type = show ? "text" : "password";
    find("show").textContent = show ? "Hide" : "Show";
  }
  function reset() {
    input.value = "";
    visibility(false);
    syncSave();
  }
  async function update(action) {
    if (busy) return;
    busy = true;
    const editing = action !== "status";
    syncSave();
    if (editing) {
      visibility(false);
      for (const control of form.elements) control.disabled = true;
      status.textContent =
        action === "clear" ? "Clearing…" : "Checking the key…";
    }
    try {
      const result = await request(
        "/api/youtube-key",
        action === "set" ? { action, key: input.value } : { action },
      );
      const saved = result.configured;
      find("connected").hidden = !saved;
      find("label").textContent = saved
        ? "API key ending in ••••" + result.ending
        : "An API key is required for YouTube recommendations.";
      input.placeholder = saved ? "New API key" : "Paste your API key";
      find("test").hidden = !saved;
      find("clear").hidden = !saved && !result.problem;
      if (action === "set" || action === "clear") reset();
      status.textContent =
        result.problem ||
        {
          set: "API key saved. If you’re setting up Broader Vids, return to chat and choose or reply “I saved my key” to continue.",
          test: "Saved key verified.",
          clear: "API key cleared.",
        }[action] ||
        "";
    } catch (error) {
      status.textContent = error.message;
      if (action === "test") find("connected").hidden = true;
    } finally {
      busy = false;
      for (const control of form.elements) control.disabled = false;
      syncSave();
      if (
        editing &&
        document.activeElement === document.body &&
        form.getClientRects().length
      )
        input.focus({ preventScroll: true });
    }
  }
  form.onsubmit = (event) => {
    event.preventDefault();
    update("set");
  };
  input.oninput = syncSave;
  window.addEventListener("pagehide", reset);
  find("show").onclick = () => visibility(input.type === "password");
  find("test").onclick = () => update("test");
  find("clear").onclick = () => {
    dialog.returnValue = "";
    dialog.showModal();
  };
  dialog.onclose = () => {
    if (dialog.returnValue === "clear") update("clear");
  };
  return { open: () => update("status"), close: reset };
}

export function createPreferences({
  busy,
  changed,
  getProfile,
  notificationsChanged,
}) {
  const youtube = createYouTubeKey();
  const notifications = createNotifications(notificationsChanged);
  const find = (id) => document.getElementById(`preferences-${id}`);
  const input = document.getElementById("interests-input"),
    interestStatus = document.getElementById("interests-status"),
    file = find("file"),
    status = find("status");
  let profile,
    dirty = false,
    active = false,
    visible = false,
    text,
    preview;
  function controls() {
    input.disabled = active;
    document.getElementById("interests-save").disabled = active || !profile;
    document.getElementById("interests-reload").disabled = active;
    for (const id of ["choose", "file"]) find(id).disabled = active;
    find("import").disabled = active || !preview;
    find("export").disabled = active || dirty;
    find("export-warning").hidden = !dirty;
    find("draft-warning").hidden = !dirty || !preview;
  }
  function applyProfile(value) {
    profile = value;
    input.value = value.interests.join("\n");
    input.setCustomValidity("");
    dirty = false;
    changed(value);
    controls();
  }
  function resetTransfer() {
    text = preview = undefined;
    file.value = "";
    find("filename").textContent = "";
    find("preview").hidden = true;
    find("summary").replaceChildren();
    status.textContent = "";
    controls();
  }
  function showPreview(value) {
    preview = value;
    const summary = find("summary");
    summary.replaceChildren();
    const counts = ({ youtube, bilibili }) =>
      `${youtube.toLocaleString()} YouTube, ${bilibili.toLocaleString()} Bilibili`;
    for (const [label, content] of [
      ["Interests", value.interests.join(", ") || "None"],
      ["Model parameters", value.model_parameters.toLocaleString()],
      [
        "Preference groups",
        Object.values(value.preference_cells)
          .reduce((a, b) => a + b, 0)
          .toLocaleString(),
      ],
      ["Exploration topics", value.exploration_nodes.toLocaleString()],
      [
        "Watched video IDs",
        `${value.watched_videos.toLocaleString()} (${counts(value.watched_by_platform)})`,
      ],
      [
        "Manual creator exclusions",
        `${value.creator_exclusions.toLocaleString()} (${counts(value.creator_exclusions_by_platform)})`,
      ],
      ...(value.tag_rules_mode === "replace"
        ? [
            ["Manually excluded tags", counts(value.excluded_tags_by_platform)],
            [
              "Disabled built-in tags",
              counts(value.disabled_builtin_tags_by_platform),
            ],
            [
              "Tag settings",
              "Replace local rules. Empty lists clear existing settings.",
            ],
          ]
        : [
            [
              "Tag settings",
              "Keep local rules. This file has no tag settings.",
            ],
          ]),
    ]) {
      const term = document.createElement("dt"),
        detail = document.createElement("dd");
      term.textContent = label;
      detail.textContent = content;
      summary.append(term, detail);
    }
    find("preview").hidden = false;
    controls();
  }
  async function operation(target, message, task) {
    if (active) return;
    let nextFocus = document.activeElement;
    active = true;
    busy(true);
    target.textContent = message;
    controls();
    try {
      nextFocus = (await task()) || nextFocus;
    } catch (error) {
      target.textContent = error.message;
    } finally {
      active = false;
      if (!visible) resetTransfer();
      controls();
      busy(false);
      if (
        visible &&
        document.activeElement === document.body &&
        find("page").contains(nextFocus)
      )
        nextFocus.focus();
    }
  }
  function loadInterests() {
    return operation(interestStatus, "Loading saved interests…", async () => {
      applyProfile(await get("/api/interests"));
      interestStatus.textContent = "";
    });
  }
  input.oninput = () => {
    dirty = input.value !== (profile?.interests || []).join("\n");
    input.setCustomValidity("");
    interestStatus.textContent = "";
    controls();
  };
  document.getElementById("interests-reload").onclick = loadInterests;
  document.getElementById("interests-form").onsubmit = (event) => {
    event.preventDefault();
    if (active || !profile) return;
    const interests = input.value
      .split(/\r?\n/)
      .map((line) => line.trim())
      .filter(Boolean);
    if (
      !interests.length ||
      interests.length > 40 ||
      interests.some((name) => Array.from(name).length > 80)
    ) {
      input.setCustomValidity(
        "Enter 1–40 interests, each with 1–80 characters.",
      );
      input.reportValidity();
      return;
    }
    operation(interestStatus, "Saving interests…", async () => {
      const saved = await get("/api/interests");
      if (
        saved.revision > profile.revision &&
        JSON.stringify(saved.interests) === JSON.stringify(profile.interests)
      )
        profile = saved;
      applyProfile(
        await request("/api/interests", {
          interests,
          revision: profile.revision,
        }),
      );
      interestStatus.textContent =
        "Saved. New recommendation rounds will use these interests.";
    });
  };
  find("choose").onclick = () => file.click();
  file.onchange = () => {
    if (active) return;
    const selected = file.files[0];
    resetTransfer();
    if (!selected) return;
    find("filename").textContent = selected.name;
    operation(status, "Checking preference file…", async () => {
      if (selected.size > 8 * 1024 * 1024)
        throw Error("The preference file must not exceed 8 MiB.");
      const contents = (await selected.text()).replace(/^\uFEFF/, "");
      showPreview(
        await request("/api/preferences/preview", { file_text: contents }),
      );
      text = contents;
      status.textContent =
        "File is compatible. Check the summary before importing.";
    });
  };
  find("import").onclick = () => {
    if (active || !preview || text === undefined) return;
    const selectedText = text,
      revision = preview.revision;
    operation(status, "Checking preferences…", async () => {
      const current = await request("/api/preferences/preview", {
        file_text: selectedText,
      });
      if (current.revision !== revision) {
        showPreview(current);
        status.textContent =
          "Preferences changed since you chose this file. Check the summary, then select Import again.";
        return;
      }
      status.textContent = "Replacing learned preferences…";
      const result = await request("/api/preferences/import", {
        file_text: selectedText,
        revision,
      });
      applyProfile(result.profile || (await get("/api/interests")));
      resetTransfer();
      interestStatus.textContent =
        "Imported interests are ready. Edit them here, then select Save.";
      const creatorExclusions = result.creator_exclusions ?? 0,
        creatorsByPlatform = result.creator_exclusions_by_platform || {},
        creatorNoun = creatorExclusions === 1 ? "exclusion" : "exclusions";
      const creatorResult = `Manual creator lists replaced with ${creatorExclusions.toLocaleString()} ${creatorNoun} (${(creatorsByPlatform.youtube ?? 0).toLocaleString()} YouTube, ${(creatorsByPlatform.bilibili ?? 0).toLocaleString()} Bilibili).`;
      const tagResult =
        result.tag_rules_mode === "replace"
          ? "Tag settings restored from the file."
          : "Local tag settings kept.";
      status.textContent = `Preferences imported. Restored watched status for ${result.watched_videos.toLocaleString()} video IDs. ${creatorResult} ${tagResult} Recovery file: ${result.backup_path}`;
      return input;
    });
  };
  find("export").onclick = () => {
    if (dirty) return;
    operation(find("export-status"), "Preparing preference file…", async () => {
      const result = await request("/api/preferences/export", {});
      const url = URL.createObjectURL(
        new Blob([result.file_text], { type: "application/json" }),
      );
      const link = document.createElement("a");
      try {
        link.href = url;
        link.download = `broader-vids-preferences-${new Date().toISOString().slice(0, 10)}.json`;
        document.body.append(link);
        link.click();
      } finally {
        link.remove();
        setTimeout(() => URL.revokeObjectURL(url), 1000);
      }
      find("export-status").textContent =
        "Preference file ready. Your browser manages the download.";
    });
  };
  controls();
  return {
    refresh() {
      if (visible) notifications.refresh();
    },
    open() {
      if (visible) return;
      visible = true;
      youtube.open();
      notifications.refresh();
      if (!dirty) {
        const saved = getProfile?.();
        if (saved) applyProfile(saved);
        loadInterests();
      }
    },
    close() {
      if (!visible) return;
      visible = false;
      youtube.close();
      if (!active) resetTransfer();
    },
  };
}
