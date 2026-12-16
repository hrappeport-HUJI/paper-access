import {capture} from "./capture.mjs";
import reader from "./reader.js";
import {institution} from "./institution.mjs";
import {readerWindow} from "./window.mjs";

const api = {
  reader:readerWindow(chrome), permissions:chrome.permissions, scripting:chrome.scripting,
  storage:chrome.storage, action:chrome.action
};
let session;
async function handle(job) {
  if (job.action === "sites") {
    const sites=chrome.runtime.getManifest().optional_host_permissions;
    const grants=await chrome.permissions.getAll();
    return {state:"sites",count:sites.filter(site=>grants.origins?.includes(site)).length};
  }
  if (job.action === "check") return session.check();
  if (job.action === "institution") return session.start(job.doi, job.silentOnly);
  const current=session;
  return capture(api, reader, {...job, onChallenge:job.replay ? undefined : id=>current.review(job.doi,id)});
}

let port;
let ready = false;
async function connect() {
  const grants = await chrome.permissions.getAll();
  if (!grants.origins?.length) {
    port?.disconnect();
    port = undefined;
    session = undefined;
    await chrome.action.setBadgeText({text: ""});
    ready = false;
  } else if (!port) {
    const current = chrome.runtime.connectNative("org.paper_access.chrome");
    port = current;
    session = institution(api);
    current.onDisconnect.addListener(() => {
      void chrome.runtime.lastError;
      if (port === current) {
        port = undefined;
        session = undefined;
        ready = false;
        chrome.action.setBadgeText({text: ""});
      }
    });
    current.onMessage.addListener(async job => {
      if (job.state === "ready") { ready = true; return; }
      const response = await handle(job).catch(() => ({state: "handoff"}));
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
  if (sender.id !== chrome.runtime.id) return;
  if (msg === "review") { reply(!!session?.reviewing); return; }
  if (msg === "resume") { reply(!!session?.resume()); return; }
  if (msg === "pending") { reply(Boolean(session?.tabId)); return; }
  if (msg === "show" && session?.tabId) {
    const current=session;
    api.reader.show(current.tabId).then(()=>{current.opened();reply(true);}).catch(()=>reply(false));
    return true;
  }
  if (msg !== "status") return;
  connect().then(() => setTimeout(() => reply(ready), 450));
  return true;
});
