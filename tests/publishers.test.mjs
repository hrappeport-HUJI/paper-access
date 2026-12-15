import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import {runInNewContext} from "node:vm";
import test from "node:test";

const source = readFileSync(new URL("../desktop/chrome/publishers.js",import.meta.url),"utf8");
const manifest = JSON.parse(readFileSync(new URL("../desktop/chrome/manifest.json",import.meta.url)));
const sites = manifest.optional_host_permissions;

async function popup(accepted) {
  const grants = new Set(), requests = [], removed = [], checks = [];
  const button = {}, status = {}, school = {}, show = {}, settings = {};
  const document = {
    querySelector: s => s === "#institution" ? school : s === "#show" ? show : s === "#all" ? button : s === "#sites" ? {append(){}} : status,
    createElement(tag) {
      if (tag === "label") return {append(){}};
      const input = {};
      checks.push(input);
      return input;
    }
  };
  const chrome = {
    storage:{local:{get:async()=>settings,set:async value=>Object.assign(settings,value)}},
    runtime:{getManifest:()=>manifest,sendMessage:async()=>true},
    permissions:{
      contains: async ({origins})=>origins.every(x=>grants.has(x)),
      request: async ({origins})=>{
        requests.push([...origins]);
        if (accepted) origins.forEach(x=>grants.add(x));
        return accepted;
      },
      remove: async ({origins})=>{
        removed.push([...origins]);
        origins.forEach(x=>grants.delete(x));
        return true;
      },
      onAdded:{addListener(){}}, onRemoved:{addListener(){}}
    }
  };
  await runInNewContext("(async()=>{"+source+"})()",{chrome,document,URL});
  return {button,status,checks,requests,removed,school,settings};
}

test("one explicit request for the three optional hosts, then independent revocation",async()=>{
  const {button,status,checks,requests,removed} = await popup(true);
  assert.equal(requests.length,0);
  assert.equal(button.hidden,false);
  const clicked=button.onclick();
  assert.deepEqual(requests,[sites]);
  await clicked;
  assert.ok(checks.every(input=>input.checked));
  assert.equal(status.textContent,"Local reader connected");
  assert.equal(button.hidden,true);
  checks[1].checked=false;
  await checks[1].onchange();
  assert.deepEqual(removed,[[sites[1]]]);
  assert.deepEqual(checks.map(x=>x.checked),[true,false,true]);
  assert.equal(button.hidden,false);
  assert.equal(requests.length,1);
});
test("declining does not trigger additional prompts or fake a connection",async()=>{
  const {button,status,checks,requests}=await popup(false);
  await button.onclick();
  assert.deepEqual(requests,[sites]);
  assert.ok(checks.every(x=>!x.checked));
  assert.equal(button.hidden,false);
  assert.doesNotMatch(status.textContent,/connected/);
});

test("HUJI routing is an explicit local choice, independent of host grants",async()=>{
  const {school,settings,requests}=await popup(true);
  assert.equal(school.value,"");
  school.value="huji";
  await school.onchange();
  assert.equal(settings.institution,"huji");
  school.value="";
  await school.onchange();
  assert.equal(settings.institution,"");
  assert.equal(requests.length,0);
});
