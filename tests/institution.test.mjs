import assert from "node:assert/strict";
import test from "node:test";
import {institution,redirector} from "../desktop/chrome/institution.mjs";
import {address} from "../desktop/chrome/capture.mjs";

const doi="10.1126/science.test";
const article=address(doi);
function fixture(tab={}) {
  const settings={institution:"huji", grant:true},opened=[],closed=[],badge=[];
  const api={
    permissions:{contains:async ({origins})=>settings.grant && origins[0]==="https://www.science.org/*"},
    storage:{local:{get:async()=>settings}},
    reader:{
      open:async req=>{opened.push(req);return {id:44};},
      get:async id=>{assert.equal(id,44);if(tab.gone)throw Error("closed");return {status:"complete",...tab};},
      park:async id=>{if(!tab.taken)closed.push(id)}
    },
    action:{setBadgeText:async ({text})=>badge.push(text)}
  };
  return {session:institution(api,async()=>{}),settings,opened,closed,badge,tab};
}
test("redirector fixes the institution and destination",()=>{
  const url=new URL(redirector(doi));
  assert.equal(url.origin,"https://go.openathens.net");
  assert.equal(url.pathname,"/redirector/huji.ac.il");
  assert.deepEqual([...url.searchParams],[["url",article]]);
  for(const bad of [doi+"?target=other",doi+"/../secret","10.5555/n","https://example.com"])assert.throws(()=>redirector(bad));
});
test("institution and publisher both require consent",async()=>{
  const {session,settings,opened}=fixture();
  settings.institution="";
  assert.equal((await session.start(doi)).state,"institution_disabled");
  settings.institution="huji";
  settings.grant=false;
  assert.equal((await session.start(doi)).state,"institution_disabled");
  assert.equal(opened.length,0);
});
test("a silent return parks only our own tab and exports no redirect parameters",async()=>{
  const {session,opened,closed}=fixture({url:article+"?token=private"});
  assert.deepEqual(await session.start(doi),{state:"returned"});
  assert.deepEqual(opened,[redirector(doi)]);
  assert.deepEqual(closed,[44]);
});
test("one pending tab, no login-page scripting and no close after handoff",async()=>{
  const {session,tab,opened,closed,badge}=fixture();
  assert.equal((await session.start(doi)).state,"login_pending");
  assert.equal((await session.start(doi)).state,"login_pending");
  assert.equal(opened.length,1);
  assert.equal(badge.at(-1),"HUJI");
  tab.taken=true;
  tab.url=article+"-other";
  assert.equal((await session.check()).state,"waiting");
  tab.url=article;
  assert.equal((await session.check()).state,"returned");
  assert.equal(badge.at(-1),"");
  assert.equal(session.tabId,undefined);
  assert.deepEqual(closed,[]);
});
test("cancel, revoke or expire without resuming",async t=>{
  let now=0;
  t.mock.method(Date,"now",()=>now);
  for(const reason of ["closed","revoked","off","expired"]){
    const {session,tab,settings}=fixture();
    await session.start(doi);
    if(reason==="closed") tab.gone=true;
    if(reason==="revoked") settings.grant=false;
    if(reason==="off") settings.institution="";
    if(reason==="expired") now+=600001;
    assert.equal((await session.check()).state,"cancelled");
    assert.equal(session.tabId,undefined);
  }
});
test("publisher maintenance on SSO return is not a password request",async()=>{
  const {session,badge}=fixture({url:"https://www.science.org/action/authenticateSharedSP",title:"The site is under maintenance"});
  assert.equal((await session.start(doi)).state,"publisher_error");
  assert.equal(badge.includes("HUJI"),false);
});
test("background replay cannot repeatedly prompt",async()=>{
  const {session,badge,closed}=fixture();
  assert.equal((await session.start(doi,true)).state,"handoff");
  assert.deepEqual(closed,[44]);
  assert.ok(!badge.includes("HUJI"));
});

test("verification needs the user and no institutional login",async()=>{
  const {session,settings,tab,opened,closed,badge}=fixture({url:article});
  settings.institution="";
  assert.equal(await session.review(doi,44),true);
  assert.equal(await session.review(doi,45),false);
  assert.equal(badge.at(-1),"!");
  assert.equal(session.resume(),false);
  assert.equal((await session.check()).state,"waiting");
  tab.taken=true;
  assert.equal((await session.check()).state,"waiting");
  assert.equal(session.resume(),true);
  assert.equal((await session.check()).state,"returned");
  assert.deepEqual(opened,[]);
  assert.deepEqual(closed,[]);
});
