const status = document.querySelector("[role=status]");
async function refresh() {
  status.textContent = "Connecting to local reader…";
  let connected = false;
  for (let i = 0; i < 6 && !connected; i++) {
    connected = await chrome.runtime.sendMessage("status");
    if (!document.querySelector("input:checked")) break;
  }
  status.textContent = connected ? "Local reader connected" : "Reader disconnected · enable a site and check the local installation.";
}
for (const origin of chrome.runtime.getManifest().optional_host_permissions) {
  const label = document.createElement("label");
  const control = document.createElement("input");
  const grant = {origins: [origin]};
  control.type = "checkbox";
  control.checked = await chrome.permissions.contains(grant);
  control.onchange = async () => {
    try {
      if (control.checked) await chrome.permissions.request(grant);
      else await chrome.permissions.remove(grant);
    } finally {
      control.checked = await chrome.permissions.contains(grant);
      await refresh();
    }
  };
  label.append(control, new URL(origin).hostname);
  document.querySelector("#sites").append(label);
}
await refresh();
