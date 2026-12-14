import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import test from "node:test";
import {address,capture} from "../desktop/chrome/capture.mjs";

const doi="10.1073/pnas.1234";
const url=address(doi);
const pause=async()=>{};
function fake(opts={}) {
  const log=[];
  const api={
    permissions:{contains:async ({origins})=> {
      assert.deepEqual(origins,["https://www.pnas.org/*"]);
      return opts.grant??true;
    }},
    tabs:{
      create:async req=>{assert.deepEqual(req,{url,active:false});log.push("open");return {id:1};},
      get:async id=>{assert.equal(id,1);return {url,status:"complete",...opts.tab};},
      remove:async id=>{assert.equal(id,1);log.push("close");}
    },
    scripting:{executeScript:async req=>{
      assert.deepEqual(req.target,{tabId:1});
      assert.deepEqual(req.args,[url,0,true]);
      log.push("read");
      return [{result:{state:"ready",chunk:"article"}}];
    }}
  };
  return {api,log};
}
test("exact supported publishers only, no ambient host access",()=>{
  const manifest=JSON.parse(readFileSync(new URL("../desktop/chrome/manifest.json",import.meta.url)));
  assert.deepEqual(manifest.permissions,["nativeMessaging","scripting"]);
  assert.equal(manifest.host_permissions,undefined);
  assert.equal(manifest.content_scripts,undefined);
  assert.deepEqual(manifest.optional_host_permissions,["https://www.nature.com/*","https://www.pnas.org/*","https://www.science.org/*"]);
  for(const bad of ["10.1038/../login","10.1111/abc",doi+"?x",doi+"/file",doi+"%2f",doi+"#login",doi+"@x",{}])
    assert.throws(()=>address(bad));
});
test("declining a site opens nothing",async()=>{
  const {api,log}=fake({grant:false});
  assert.equal((await capture(api,null,{doi},pause)).state,"disabled");
  assert.deepEqual(log,[]);
});
test("read only our background article tab",async()=>{
  const {api,log}=fake();
  assert.equal((await capture(api,null,{doi},pause)).state,"ready");
  assert.deepEqual(log,["open","read","close"]);
});
test("never read a redirected page or close a tab the user took over",async()=>{
  for(const tab of [{url:"https://login.example.org"},{url:url+"?token=x"},{active:true},{url:undefined}]){
    const {api,log}=fake({tab});
    await capture(api,null,{doi},pause);
    assert.ok(!log.includes("read"));
    if(tab.active)assert.ok(!log.includes("close"));
  }
});
test("reject mismatched, redirected and oversized PDF requests",async t=>{
  const {api}=fake();
  const pdf="https://www.pnas.org/doi/suppl/"+doi+"/suppl_file/si.pdf";
  const fetch=t.mock.method(globalThis,"fetch",async (u,opts)=>{
    assert.equal(u,pdf);
    assert.equal(opts.redirect,"error");
    return new Response("%PDF-demo",{headers:{"Content-Length":"16000001"}});
  });
  for(const bad of [pdf+"?x",pdf.replace("si","../si"),pdf.replace(doi,doi+"1"),pdf+".exe"])
    assert.equal((await capture(api,null,{doi,pdf:bad},pause)).state,"invalid");
  assert.equal(fetch.mock.callCount(),0);
  assert.equal((await capture(api,null,{doi,pdf},pause)).state,"handoff");
});
