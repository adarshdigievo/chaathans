import { test, expect } from "@playwright/test";
import { agentActions, transcript } from "../src/agentObservations";
import { progressTool } from "../src/progressIcons";

test("Codex MCP searches remain tool calls alongside real shell commands on new and older hosts", () => {
  const args = JSON.stringify({server:"chaathans-serpapi",tool:"search",arguments:{q:"python"}});
  for (const start of [
    {mcp:true,input:args},
    {title:"mcp.chaathans-serpapi.search",terminal:{display:true}},
    {input:args,terminal:{display:true}},
  ]) {
    const [search, shell] = agentActions([
      {type:"tool",id:"search",kind:"execute",...start},
      {type:"tool",id:"shell",kind:"execute",title:"Run tests",input:{command:"pytest"}},
      {type:"tool",id:"search",status:"completed",result:"Source: https://python.org"},
    ]);
    expect(search).toMatchObject({terminal:false,kind:"execute",status:"completed",result:"Source: https://python.org"});
    expect(progressTool(search.kind, search.terminal).label).toBe("Tool call");
    expect(shell).toMatchObject({terminal:true,command:"pytest"});
  }
});

test("native command append, replay, exit and parallel operations remain independent", () => {
  const one = {type:"tool", id:"same", session_id:"one"};
  const two = {...one, session_id:"two"};
  const append = {...one, seq:3, terminal:{output_delta:"A"}};
  const rows = agentActions([
    {...one, seq:1, kind:"execute", status:"in_progress", input:'{"command":"npm test","cwd":"/tmp/project"}'},
    {...two, seq:2, kind:"read", title:"Read README", locations:["README.md"]},
    append, append,
    {...one, seq:4, terminal:{output_delta:"B"}},
    {...two, seq:5, status:"completed", result:'[{"type":"content","content":{"type":"text","text":"note"}}]'},
    {...one, seq:6, terminal:{exited:true,exit_code:2}, status:"failed"},
  ]);
  expect(rows).toHaveLength(2);
  expect(rows[0]).toMatchObject({command:"npm test",cwd:"/tmp/project",output:"AB",status:"failed",exitCode:2,terminal:true});
  expect(rows[1]).toMatchObject({title:"Read README",locations:["README.md"],status:"completed",result:"note",terminal:false});
});

test("legacy results, late metadata and missing outputs preserve native facts", () => {
  const base = {type:"tool",id:"x"};
  const [legacy] = agentActions([
    {...base,kind:"execute",title:"Run check",result:"original output"},
    {...base,status:"completed",result:'[{"type":"terminal","terminalId":"old"}]'},
  ]);
  expect(legacy.result).toBe("original output");
  expect(legacy.exitCode).toBeUndefined();
  const [tail] = agentActions([{...base,terminal:{output_delta:"x".repeat(40_000)}},
    {...base,terminal:{id:"a",display:true,signal:"TERM",exited:true}}]);
  expect(tail.output?.length).toBe(32_000);
  expect(transcript("\x1b[31mfail\x1b[0m\r\n\x1b]52;c;dGVzdA==\x07end")).toBe("fail\nend");
  expect(tail).toMatchObject({truncated:true,terminal:true,exited:true,signal:"TERM"});
});

test("streamed terminal output and snapshots use the same Unicode character limit", () => {
  const event = {type:"tool", id:"command"};
  const bodies = (text: string) => [
    agentActions([{...event, terminal:{output:text}}])[0],
    agentActions([{...event, terminal:{output_delta:text.slice(0, 16_000)}},
      {...event, terminal:{output_delta:text.slice(16_000)}}])[0],
  ];
  const within = "🟤".repeat(16_000) + "!";
  for (const row of bodies(within)) expect(row).toMatchObject({output:within, truncated:false});
  const tail = "🟤".repeat(31_999) + "!";
  for (const row of bodies("🔴" + tail)) expect(row).toMatchObject({output:tail, truncated:true});
});
