const status = document.querySelector("[role=status]");
const enableAll = document.querySelector("#all");
const origins = chrome.runtime.getManifest().optional_host_permissions;
const controls = new Map();
let revision = 0;

// Always show Chrome's actual grants, including after a declined prompt or
// changes made in another window. Discard stale connection checks.
async function refresh() {
  const current = ++revision;
  const enabled = await Promise.all(origins.map(origin =>
    chrome.permissions.contains({origins: [origin]})));
  if (revision !== current) return;
  origins.forEach((origin, i) => { controls.get(origin).checked = enabled[i]; });
  enableAll.hidden = enabled.every(Boolean);
  if (!enabled.some(Boolean)) {
    status.textContent = "Enable all publishers or select individual sites.";
    return;
  }
  status.textContent = "Connecting to local reader…";
  for (let i = 0; i < 6; i++) {
    const ready = await chrome.runtime.sendMessage("status").catch(() => false);
    if (revision !== current) return;
    if (ready) {
      status.textContent = "Local reader connected";
      return;
    }
  }
  status.textContent = "Check the local installation, then reopen Paper Access.";
}

// Request the full set directly inside the click gesture, with no intermediate
// reads or background requests. A denial must never trigger individual prompts.
async function change(sites, enable) {
  const grant = {origins: sites};
  try {
    if (enable) await chrome.permissions.request(grant);
    else await chrome.permissions.remove(grant);
    await refresh();
  } catch {
    await refresh();
    status.textContent = "Chrome could not change site access. Check extension settings.";
  }
}

enableAll.onclick = () => change(origins, true);
for (const origin of origins) {
  const label = document.createElement("label");
  const control = document.createElement("input");
  control.type = "checkbox";
  controls.set(origin, control);
  control.onchange = () => change([origin], control.checked);
  label.append(control, new URL(origin).hostname);
  document.querySelector("#sites").append(label);
}
chrome.permissions.onAdded.addListener(refresh);
chrome.permissions.onRemoved.addListener(refresh);
const institution = document.querySelector("#institution");
const show = document.querySelector("#show");
const portal = document.querySelector("#portal");
institution.value = (await chrome.storage.local.get("institution")).institution === "huji" ? "huji" : "";
institution.onchange = async () => {
  await chrome.storage.local.set({institution: institution.value});
  show.hidden = true;
  portal.hidden = institution.value !== "huji";
};
show.hidden = !(await chrome.runtime.sendMessage("pending"));
portal.hidden = !show.hidden || institution.value !== "huji";
const resume = document.querySelector("#resume");
resume.hidden = !(await chrome.runtime.sendMessage("review"));
resume.onclick = async () => {
  if (await chrome.runtime.sendMessage("resume")) {
    resume.hidden = show.hidden = true;
    status.textContent = "Resuming pending papers…";
  }
};
show.onclick = () => chrome.runtime.sendMessage("show");
await refresh();
