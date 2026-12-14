import {capture} from "./capture.mjs";
import reader from "./reader.js";

let port;
let ready = false;
async function connect() {
  const grants = await chrome.permissions.getAll();
  if (!grants.origins?.length) {
    port?.disconnect();
    port = undefined;
    ready = false;
  } else if (!port) {
    const current = chrome.runtime.connectNative("org.paper_access.chrome");
    port = current;
    current.onDisconnect.addListener(() => {
      void chrome.runtime.lastError;
      if (port === current) { port = undefined; ready = false; }
    });
    current.onMessage.addListener(async job => {
      if (job.state === "ready") { ready = true; return; }
      const response = await capture(chrome, reader, job).catch(() => ({state: "handoff"}));
      if (port === current) current.postMessage({...response, id: job.id});
    });
  }
}
chrome.runtime.onStartup.addListener(connect);
chrome.runtime.onInstalled.addListener(({reason}) => {
  if (reason === "install") {
    chrome.tabs.create({url: chrome.runtime.getURL("publishers.html")});
  }
  connect();
});
chrome.permissions.onAdded.addListener(connect);
chrome.permissions.onRemoved.addListener(connect);
chrome.runtime.onMessage.addListener((msg, sender, reply) => {
  if (msg !== "status" || sender.id !== chrome.runtime.id) return;
  connect().then(() => setTimeout(() => reply(ready), 450));
  return true;
});
