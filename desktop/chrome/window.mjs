// Native requests are serial. Only reuse a window created here, with the same
// single tab, still minimized. Never search the user's tabs for a candidate.
export function readerWindow(api, idleMs = 5 * 60 * 1000) {
  const idle = api.runtime.getURL("idle.html");
  let owned, timer;
  function forget() {
    clearTimeout(timer);
    timer = undefined;
    owned = undefined;
  }
  api.windows.onFocusChanged.addListener(id => {
    if (id === owned?.windowId) forget();
  });
  api.tabs.onDetached.addListener(id => { if (id === owned?.id) forget(); });
  api.tabs.onRemoved.addListener(id => { if (id === owned?.id) forget(); });

  async function get(id) {
    const ref = owned;
    const tab = await api.tabs.get(id);
    if (ref?.id === id && ref.windowId === tab.windowId) {
      const win = await api.windows.get(ref.windowId, {populate:true});
      if (ref === owned && !win.focused && win.state === "minimized" &&
          win.tabs?.length === 1 && win.tabs[0].id === id)
        return {...tab, taken:false};
      if (ref === owned) forget();
    }
    return {...tab, taken:true};
  }

  async function navigate(id, url) {
    if ((await get(id)).taken) throw Error("Reader no longer owns this window");
    return api.tabs.update(id, {url});
  }

  async function open(url) {
    clearTimeout(timer);
    timer = undefined;
    if (owned) {
      const tab = await get(owned.id).catch(() => null);
      if (!tab || tab.taken || (tab.pendingUrl || tab.url) !== idle) forget();
    }
    if (!owned) {
      const win = await api.windows.create({type:"popup", url:idle, focused:false, state:"minimized"});
      // Some Chrome builds apply the initial window state asynchronously.
      await new Promise(resolve => setTimeout(resolve, 250));
      const initial = await api.tabs.get(win.tabs[0].id);
      if (initial.windowId !== win.id || initial.url !== idle) throw Error("Reader changed during startup");
      await api.windows.update(win.id, {state:"minimized"});
      owned = {id:win.tabs[0].id, windowId:win.id};
    }
    const id = owned.id;
    await navigate(id, url);
    return {id};
  }

  async function park(id) {
    if (owned?.id !== id) return;
    await navigate(id, idle);
    const ref = owned;
    const token = timer = setTimeout(async () => {
      if (token !== timer || !ref || owned !== ref) return;
      const tab = await get(id).catch(() => null);
      if (token !== timer || !tab || tab.taken || ref !== owned || tab.url !== idle || tab.pendingUrl) return;
      forget();
      await api.tabs.remove(id).catch(() => {});
    }, idleMs);
  }

  async function show(id) {
    const tab = await api.tabs.get(id);
    if (owned?.id === id) forget();
    await api.windows.update(tab.windowId, {state:"normal", focused:true});
    await api.tabs.update(id, {active:true});
  }
  return {open, get, park, navigate, show};
}
