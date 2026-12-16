import assert from "node:assert/strict";
import test from "node:test";
import {readerWindow} from "../desktop/chrome/window.mjs";

const idle="chrome-extension://demo/idle.html";
function fixture() {
  const windows=[], tabs=[], closed=[], shown=[], events={};
  const listener=name=>({addListener:fn=>{events[name]=fn;}});
  const api={
    runtime:{getURL:path=>"chrome-extension://demo/"+path},
    windows:{
      onFocusChanged:listener("focus"),
      async create(options) {
        assert.deepEqual(options,{url:idle,focused:false,state:"minimized",type:"popup"});
        const id=windows.length;
        const tab={id:id+100,windowId:id,active:true,url:idle};
        tabs.push(tab);
        const win={id,focused:false,state:"minimized",tabs:[tab]};
        windows.push(win);
        return win;
      },
      async get(id){return windows[id];},
      async update(id,options){
        if(options.focused)shown.push(id);
        return Object.assign(windows[id],options);
      }
    },
    tabs:{
      onRemoved:listener("remove"),onDetached:listener("detach"),
      async get(id){return tabs[id-100];},
      async update(id,value){return Object.assign(tabs[id-100],value);},
      async remove(id){closed.push(id);events.remove(id);}
    }
  };
  return {reader:readerWindow(api,30),tabs,windows,closed,events,shown};
}
const wait=ms=>new Promise(resolve=>setTimeout(resolve,ms));
test("different papers reuse one idle reader and only that tab is retired",async()=>{
  const {reader,windows,closed,tabs}=fixture();
  const first=await reader.open("https://www.nature.com/articles/demo");
  await reader.park(first.id);
  assert.equal(tabs[0].url,idle);
  const second=await reader.open("https://www.pnas.org/doi/10.1073/demo");
  assert.equal(first.id,second.id);
  await wait(50);
  assert.deepEqual(closed,[]);
  assert.equal(windows.length,1);
  await reader.park(second.id);
  await wait(50);
  assert.deepEqual(closed,[second.id]);
});
test("a user handoff is never parked, closed or overwritten",async()=>{
  const {reader,tabs,closed,shown}=fixture();
  const first=await reader.open("https://www.science.org/doi/10.1126/demo");
  await reader.show(first.id);
  assert.deepEqual(shown,[0]);
  await reader.park(first.id);
  await assert.rejects(reader.navigate(first.id,idle));
  const second=await reader.open("https://www.nature.com/articles/demo");
  assert.notEqual(first.id,second.id);
  assert.match(tabs[0].url,/science/);
  assert.deepEqual(closed,[]);
});
for (const action of ["focus","detach","remove","extra","restore","navigate"]) {
  test("do not close an idle tab after "+action,async()=>{
    const {reader,tabs,windows,events,closed}=fixture();
    const {id}=await reader.open("https://www.nature.com/articles/demo");
    await reader.park(id);
    if(action==="extra") windows[0].tabs.push({id:99});
    else if(action==="restore") windows[0].state="normal";
    else if(action==="navigate") tabs[0].url="https://example.org/";
    else events[action](action==="focus"?0:id);
    await wait(60);
    assert.deepEqual(closed,[]);
  });
}
