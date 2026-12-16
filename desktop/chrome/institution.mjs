// Only the worker builds institutional links. Neither the caller nor an article
// can supply an identity provider, a redirect target, or a tab to inspect.
import {address,articlePath,site} from "./capture.mjs";

export function redirector(doi) {
  return "https://go.openathens.net/redirector/huji.ac.il?url=" + encodeURIComponent(address(doi));
}

export function institution(api, pause = ms => new Promise(r => setTimeout(r, ms))) {
  let pending;
  const enabled = async (origin,review=false) =>
    (review || (await api.storage.local.get("institution")).institution === "huji") &&
    await api.permissions.contains({origins: [origin + "/*"]});

  async function finish(state) {
    const previous = pending;
    pending = undefined;
    await api.action.setBadgeText({text: ""});
    // A visible login tab belongs to the user. Never close it, or inject a
    // script there. Even silent success is read in a fresh direct article tab.
    if (previous && !previous.seen) {
      const tab = await api.tabs.get(previous.id).catch(() => null);
      if (tab && !tab.active && tab.url?.split(/[?#]/)[0] === previous.article)
        await api.tabs.remove(previous.id).catch(() => {});
    }
    return {state};
  }

  async function check() {
    if (!pending) return {state: "cancelled"};
    const {id, origin, article, expires} = pending;
    if (Date.now() >= expires || !(await enabled(origin,pending.review))) return finish("cancelled");
    const tab = await api.tabs.get(id).catch(() => null);
    if (!tab) return finish("cancelled");
    if (tab.active) pending.seen = pending.opened = true;
    if (pending.review) return pending.confirmed ? finish("returned") : {state:"waiting"};
    if (tab.status !== "complete") return {state: "waiting"};
    // Chrome hides URLs on ungranted hosts. Only compare the return address.
    const path = tab.url?.split(/[?#]/)[0];
    if (articlePath(pending.doi,path)) return finish("returned");
    if (path?.startsWith(origin + "/")) {
      if (/maintenance|bad gateway|service unavailable|error 5\d\d|unknown error/i.test(tab.title || ""))
        return finish("publisher_error");
      if (/too many requests|rate limit/i.test(tab.title || "")) return finish("rate_limited");
    }
    return {state: "waiting"};
  }

  async function start(doi, silentOnly = false) {
    const article = address(doi);
    const origin = site(doi);
    if (!(await enabled(origin))) return {state: "institution_disabled"};
    if (pending) return {state: "login_pending"};
    const {id} = await api.tabs.create({url: redirector(doi), active: false});
    pending = {id, doi, origin, article, expires: Date.now() + 600000, seen: false};
    // Allow time for intermediate SAML forms and silent redirects. Never
    // inspect or auto-submit a login page, even if a redirect is slow.
    for (let i = 0; i < 32; i++) {
      await pause(250);
      const result = await check();
      if (result.state !== "waiting") return result;
    }
    if (silentOnly) {
      const tab = await api.tabs.get(id).catch(() => null);
      if (tab && !tab.active && !pending.seen) await api.tabs.remove(id).catch(() => {});
      return finish("handoff");
    }
    pending.seen = true;
    await api.action.setBadgeText({text: "HUJI"});
    return {state: "login_pending"};
  }
  async function review(doi,id) {
    if (pending || !(await enabled(site(doi),true))) return false;
    pending={id,doi,review:true,origin:site(doi),expires:Date.now()+600000,seen:true};
    await api.action.setBadgeText({text:"!"});
    return true;
  }
  function resume() {
    if (!pending?.review || !pending.opened) return false;
    pending.confirmed=true;
    return true;
  }
  return {start, check, review, resume, get reviewing(){return !!pending?.review;},
    opened(){if (pending) pending.opened=true;}, get tabId() { return pending?.id; }};
}
