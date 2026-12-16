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
  assert.deepEqual(manifest.permissions,["nativeMessaging","scripting","storage"]);
  assert.equal(manifest.host_permissions,undefined);
  assert.equal(manifest.content_scripts,undefined);
  assert.deepEqual(manifest.optional_host_permissions,["https://www.nature.com/*", "https://www.pnas.org/*", "https://www.science.org/*", "https://link.springer.com/*", "https://onlinelibrary.wiley.com/*", "https://academic.oup.com/*", "https://journals.asm.org/*", "https://ieeexplore.ieee.org/*", "https://www.sciencedirect.com/*"]);
  for(const bad of ["10.1038/../login","10.9999/abc",doi+"?x",doi+"/file",doi+"%2f",doi+"#login",doi+"@x",{}])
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
    assert.equal(u,"https://www.pnas.org/action/downloadSupplement?doi=10.1073%2Fpnas.1234&file=si.pdf");
    assert.equal(opts.redirect,"error");
    return new Response("%PDF-demo",{headers:{"Content-Length":"16000001"}});
  });
  for(const bad of [pdf+"?x",pdf.replace("si","../si"),pdf.replace(doi,doi+"1"),pdf+".exe"])
    assert.equal((await capture(api,null,{doi,pdf:bad},pause)).state,"invalid");
  assert.equal(fetch.mock.callCount(),0);
  assert.equal((await capture(api,null,{doi,pdf},pause)).state,"handoff");
});

test("direct PDF request stays on the publisher and encodes both identifiers",async t=>{
  const {api,log}=fake();
  api.permissions.contains=async()=>true;
  const fetch=t.mock.method(globalThis,"fetch",async (url,opts)=>{
    assert.equal(opts.redirect,"error");
    assert.equal(opts.credentials,"include");
    assert.equal(opts.cache,"no-store");
    return new Response("%PDF-fixture");
  });
  for(const [host,identifier] of [["www.pnas.org",doi],["www.science.org","10.1126/science.test"]]){
    const pdf="https://"+host+"/doi/suppl/"+identifier+"/suppl_file/a+test.pdf";
    const result=await capture(api,null,{doi:identifier,pdf},pause);
    assert.equal(result.state,"pdf");
    assert.equal(atob(result.data),"%PDF-fixture");
    assert.equal(fetch.mock.calls.at(-1).arguments[0],
      "https://"+host+"/action/downloadSupplement?doi="+encodeURIComponent(identifier)+"&file=a%2Btest.pdf");
  }
  assert.deepEqual(log,[]);
  assert.equal(fetch.mock.callCount(),2);
});

test("do not follow a redirect, parse HTML as a PDF, or retry rate limits",async t=>{
  const {api,log}=fake();
  const pdf="https://www.pnas.org/doi/suppl/"+doi+"/suppl_file/si.pdf";
  const responses=[
    new Response(null,{status:302,headers:{Location:"https://other.org/file"}}),
    new Response("<html>%PDF-no</html>"), new Response(null,{status:429})
  ];
  const fetch=t.mock.method(globalThis,"fetch",async()=>responses.shift());
  for(const expected of ["handoff","handoff","rate_limited"]) assert.equal((await capture(api,null,{doi,pdf},pause)).state,expected);
  assert.equal(fetch.mock.callCount(),3);
  assert.deepEqual(log,[]);
});

test("first-party retry rechecks article identity and link before fetching",async t=>{
  const {api,log}=fake();
  const pdf="https://www.pnas.org/doi/suppl/"+doi+"/suppl_file/si.pdf";
  const fetch=t.mock.method(globalThis,"fetch",async (target,opts)=>{
    if(opts.credentials==="include") return new Response(null,{status:403});
    assert.equal(opts.mode,"same-origin");
    assert.equal(opts.redirect,"error");
    assert.equal(new URL(target).origin,"https://www.pnas.org");
    return new Response("%PDF-retry");
  });
  const meta={content:doi};
  const links=[{href:pdf}];
  api.scripting.executeScript=async ({func,args})=>{
    const {runInNewContext}=await import("node:vm");
    const injected=runInNewContext("("+func.toString()+")",{
      document:{querySelector:()=>meta,querySelectorAll:()=>links},
      location:new URL(url),URL,fetch:globalThis.fetch,AbortSignal,TextDecoder,Blob,btoa
    });
    return [{result:await injected(...args)}];
  };
  const result=await capture(api,null,{doi,pdf},pause);
  assert.equal(atob(result.data),"%PDF-retry");
  assert.deepEqual(log,["open","close"]);
  meta.content="10.1073/different";
  assert.equal((await capture(api,null,{doi,pdf},pause)).state,"handoff");
  meta.content=doi;
  links.length=0;
  assert.equal((await capture(api,null,{doi,pdf},pause)).state,"handoff");
  assert.equal(fetch.mock.callCount(),4);
});

test("article may finish after 15 seconds but stops before the host alarm",async t=>{
  let clock=0;
  t.mock.method(performance,"now",()=>clock);
  for(const delay of [17000,26000]){
    clock=0;
    const tab={status:"loading"};
    const {api,log}=fake({tab});
    const answer=await capture(api,null,{doi},async ms=>{
      clock+=ms;
      if(clock>=delay) tab.status="complete";
    });
    assert.equal(answer.state,delay<20000?"ready":"timeout");
    assert.ok(clock<24000);
    assert.equal(log.at(-1),"close");
  }
});

test("expanded routes require an approved article path and matching DOI",async()=>{
  const {articlePath,site}=await import("../desktop/chrome/capture.mjs");
  for(const [d,h,p] of [
    ["10.1007/bf123","link.springer.com","/article/10.1007/BF123"],
    ["10.1002/a","onlinelibrary.wiley.com","/doi/full/10.1002/a"],
    ["10.1093/journal/id-23","academic.oup.com","/journal/article/4/2/999"],
    ["10.1093/journal.abc","academic.oup.com","/journal/article/12/3/321"],
    ["10.1128/x","journals.asm.org","/doi/10.1128/x"],
    ["10.1109/x","ieeexplore.ieee.org","/document/12345/"],
    ["10.1016/x","www.sciencedirect.com","/science/article/pii/S12345678"]
  ]) {
    const u="https://"+h+p;
    assert.equal(site(d),"https://"+h);
    assert.ok(articlePath(d,u));
    for(const bad of [u+"?key=x",u+"#x",u.replace(h,h+".invalid"),site(d)+"/login"]) assert.ok(!articlePath(d,bad));
    const {api}=fake();
    api.permissions.contains=async ({origins})=>origins[0]===site(d)+"/*";
    api.tabs.create=async()=>({id:1});
    api.tabs.get=async()=>({url:u,status:"complete"});
    api.scripting.executeScript=async ({args})=>{
      assert.deepEqual(args,[u,0,true,d]);
      return [{result:{state:"ready"}}];
    };
    assert.equal((await capture(api,null,{doi:d},pause)).state,"ready");
  }
});

test("leave the challenge tab to the user and do not try to solve it",async()=>{
  const {api,log}=fake();
  api.scripting.executeScript=async()=>[{result:{state:"challenge"}}];
  const result=await capture(api,null,{doi,onChallenge:async id=>id===1},pause);
  assert.equal(result.state,"verification_pending");
  assert.deepEqual(log,["open"]);
});

test("Oxford journal slash is specific, and query strings never reach the reader", async()=>{
  assert.equal(address("10.1093/demo/item"),"https://academic.oup.com/demo/article-lookup/doi/10.1093/demo/item");
  for (const d of ["10.1093/demo/../item","10.1093/demo/item/other","10.1126/demo/item"]) assert.throws(()=>address(d));
  const {api}=fake();
  const d="10.1016/x", canonical="https://www.sciencedirect.com/science/article/pii/S123456789";
  let current=canonical+"?via=identifier";
  api.permissions.contains=async()=>true;
  api.tabs.create=async()=>({id:1});
  api.tabs.get=async()=>({url:current,status:"complete"});
  api.tabs.update=async (id,{url})=>{assert.equal(url,canonical);current=url};
  api.scripting.executeScript=async({args})=>{
    assert.deepEqual(args,[canonical,0,true,d]);return [{result:{state:"ready"}}];
  };
  assert.equal((await capture(api,null,{doi:d},pause)).state,"ready");
});
