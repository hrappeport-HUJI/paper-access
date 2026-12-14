import test from "node:test";
import assert from "node:assert/strict";
import {readFileSync} from "node:fs";

const capture = eval(readFileSync(new URL("../skills/paper-access/t3.js",import.meta.url),"utf8"));
const doi="10.1126/demo";
const url="https://www.science.org/doi/"+doi;
const wrap=value=>({structuredContent:value});

function mock() {
  const log = {closed:0, read:0, sent:0};
  const tools={
    mcp__t3_code__preview_status:async()=>wrap({available:true,url,title:"Article"}),
    mcp__t3_code__preview_open:async()=>wrap({tabId:"new"}),
    mcp__t3_code__t3_preview_close:async()=>{log.closed++;},
    mcp__t3_code__preview_evaluate:async()=>{
      log.read++;
      return wrap({value:{state:"ready",chunk:"secret",size:6,hash:"a".repeat(64)}});
    },
    exec_command:async ({cmd,tty})=>{
      assert(!cmd.includes("secret"));
      return tty?{session_id:17,output:"READY\n"}:
        {exit_code:0,output:JSON.stringify({url,script:"fn"})};
    },
    write_stdin:async ({chars})=>{
      assert.equal(chars,"secret\n");
      log.sent++;
      return {exit_code:0,output:JSON.stringify({status:"captured",files:["test.pdf"]})};
    }
  };
  return {tools,log};
}

test("returns just a receipt and closes its own tab",async()=>{
  const {tools,log}=mock();
  const receipt=await capture(tools,".",doi);
  assert.equal(receipt.status,"captured");
  assert(!JSON.stringify(receipt).includes("secret"));
  assert.equal(log.closed,1);
  assert.equal(log.sent,1);
});
test("leaves caller tab alone",async()=>{
  const {tools,log}=mock();
  await capture(tools,".",doi,{tabId:"caller"});
  assert.equal(log.closed,0);
});
test("never reads the login page",async()=>{
  const {tools,log}=mock();
  tools.mcp__t3_code__preview_status=async()=>wrap({available:true,url:"https://login.example/",title:"Login"});
  assert.equal((await capture(tools,".",doi)).status,"handoff");
  assert.equal(log.read,0);
  assert.equal(log.sent,0);
});
test("rejects cross-navigation captures",async()=>{
  const {tools,log}=mock();
  let n=0;
  tools.mcp__t3_code__preview_evaluate=async()=>wrap({value:{state:"ready",hash:String(++n).repeat(64),chunk:"a",size:2}});
  assert.equal((await capture(tools,".",doi)).status,"inconsistent");
  assert.equal(log.sent,0);
});
test("only click a file on the expected DOI and publisher",async()=>{
  const {tools,log}=mock();
  const original=tools.mcp__t3_code__preview_evaluate;
  tools.mcp__t3_code__preview_evaluate=async()=>log.read?wrap({value:["https://other.org/test.pdf"]}):original();
  const result=await capture(tools,".",doi,{supplement:1});
  assert.equal(result.pdf,"unmatched_link");
});
