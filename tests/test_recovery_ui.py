"""Offline behavior checks for recovery after a lost connection or POST reply."""

from __future__ import annotations

import shutil
import subprocess
import unittest
from pathlib import Path

WEB = Path(__file__).resolve().parents[1] / "src" / "agent_team" / "assets" / "web"
NODE = shutil.which("node")
PREFIX = r"""
const assert = require("node:assert/strict");
const app = require("node:fs").readFileSync(process.argv[1], "utf8");
const h = require(process.argv[2]);
const section = (start, end) => {
  const offset = app.indexOf(start);
  assert.notEqual(offset, -1, start);
  const finish = app.indexOf(end, offset + start.length);
  assert.notEqual(finish, -1, end);
  return app.slice(offset, finish);
};
const tick = () => new Promise(resolve => setImmediate(resolve));
"""


@unittest.skipUnless(NODE, "Node is required for offline UI behavior checks")
class RecoveryUiTests(unittest.TestCase):
    def run_js(self, body: str) -> None:
        proc = subprocess.run(
            [NODE, "-e", PREFIX + body, str(WEB / "app.js"), str(WEB / "ui_helpers.js")],
            capture_output=True, text=True, timeout=15, check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr or proc.stdout)

    def test_sidebar_renders_when_no_workers_are_active(self) -> None:
        self.run_js(r"""
const state = {
  unreadByChannel: {}, activeChannel: "team", teamNames: {team:"equipo"},
  agents: {lead:{agent_id:"lead"}},
};
const button = {classList:{add(){},toggle(){}},setAttribute(){},removeAttribute(){}};
const els = {
  teamChannelBtn:button, teamUnread:button, baseAgentsList:{querySelectorAll:()=>[]},
  taskAgentsList:{},
};
const render = new Function(
  "state","els","isTaskAgent","renderAgentRow","esc",
  section("  function renderSidebar()", "  // ---------------------------------------------------------------- Messages")
    + "\nreturn renderSidebar;",
)(state,els,()=>false,(ag)=>ag.agent_id,String);
render();
assert.equal(els.baseAgentsList.innerHTML,"lead");
assert.match(els.taskAgentsList.innerHTML,/Sin workers activos/);
""")

    def test_sse_reopens_and_waits_for_current_snapshot_not_old_reply(self) -> None:
        self.run_js(r"""
(async () => {
  const state = {
    connection: "starting", connectionEpoch: 0, stateReadSeq: 0, stateAppliedSeq: 0,
    liveRevision: 0, eventSource: null, pendingAttachments: [{meta:{id:"file"}}],
    liveStreams: {partial:{text:"fragmento"}},
  };
  const draft = {value:"mi borrador"};
  const requests = [];
  const transitions = [];
  const replies = [];
  const loaded = [];
  const post = (value) => ({ok:true,json:async()=>value});
  const get = (url, opts) => new Promise((resolve) => {
    requests.push({url,opts});
    replies.push(resolve);
  });
  class EventSource {
    constructor(url) { this.url=url; this.readyState=0; }
    close() { this.readyState=2; }
  }
  const code = [
    section("  async function fetchState(", "  function composerDraftKey("),
    section("  function setConnection(", '    handle("agent_registered"'),
    "}\nreturn {connectSSE};",
  ].join("\n");
  const boot = new Function(
    "state","window","fetch","EventSource","applyState","updateComposerControls","fetchUsage",code
  );
  boot(state, {setTimeout,clearTimeout}, get, EventSource, d=>loaded.push(d),
       ()=>transitions.push(state.connection), ()=>{}).connectSSE();
  const es = state.eventSource;
  assert.equal(es.url, "/api/events");
  es.readyState=1;
  es.onopen();
  assert.equal(state.connection, "syncing");
  es.readyState=0;
  es.onerror();
  assert.equal(state.connection, "reconnecting");
  es.readyState=1;
  es.onopen();
  assert.equal(state.connection, "syncing");
  replies[0](post({repo_root:"/old",run_in_progress:false,active_run_id:"old"}));
  await tick();
  assert.deepEqual(loaded, []);
  replies[1](post({repo_root:"/real",run_in_progress:true,active_run_id:"actual"}));
  await tick();
  assert.equal(state.connection, "ready");
  assert.deepEqual(loaded.map(row=>row.active_run_id), ["actual"]);
  assert.deepEqual(transitions, ["syncing","reconnecting","syncing","ready"]);
  assert.deepEqual(requests.map(r=>[r.url,r.opts.method||"GET"]), [["/api/state","GET"],["/api/state","GET"]]);
  assert.equal(draft.value,"mi borrador");
  assert.deepEqual(state.pendingAttachments,[{meta:{id:"file"}}]);
  assert.deepEqual(state.liveStreams,{});
})().catch(err=>{console.error(err); process.exitCode=1;});
""")

    def test_lost_send_reply_keeps_draft_until_exact_message_ack_and_never_resends(self) -> None:
        self.run_js(r"""
(async () => {
  const original = {localId:"one",status:"ready",fileName:"a.png",kind:"image",
                    meta:{id:"ack-file",url:"/api/attachments/ack-file"}};
  const state = {connection:"reconnecting",repoRoot:"/repo",activeChannel:"team",
    pendingAttachments:[original],sending:false,teamMessages:[],uncertainSend:null};
  const els = {composerInput:{value:"  Mi borrador  "}};
  const storage = new Map();
  const window = {sessionStorage:{
    getItem:key=>storage.get(key),setItem:(k,v)=>storage.set(k,v),removeItem:key=>storage.delete(key)
  }};
  const posts = [];
  const revoked = [];
  let reconciliations = 0;
  const code = section("  function composerDraftKey(", "  // ---------------------------------------------------------------- Mention autocomplete")
    + section("  async function submitComposer(", '  on(els.composerForm, "submit"')
    + "return {submitComposer,reconcileComposerSnapshot,persistComposerDraft,restoreComposerDraft};";
  const api = new Function("state","els","window","fetch","refreshConnectionState",
    "revokeAttachmentPreview","isSafeAttachmentUrl","renderComposerAttachments","autoGrowComposer",
    "stopDictation","hideMentionPopover","updateComposerControls","toast","renderQueueTray",code)(
      state, els, window, async (url,options)=>{
        posts.push({url,body:JSON.parse(options.body)});
        throw new Error("response lost");
      }, ()=>{reconciliations++;}, item=>revoked.push(item.localId), url=>url.startsWith("/api/attachments/"),
      ()=>api.persistComposerDraft(), ()=>{}, ()=>{}, ()=>{}, ()=>{}, ()=>{}, ()=>{}
    );
  const event = {preventDefault(){}};
  await api.submitComposer(event);
  assert.equal(posts.length,0);
  state.connection="ready";
  await api.submitComposer(event);
  await api.submitComposer(event);
  assert.equal(posts.length,1,"an uncertain send must not be re-sent");
  assert.equal(reconciliations,1);
  assert.equal(els.composerInput.value,"  Mi borrador  ");
  assert.equal(state.pendingAttachments[0],original);
  const id = posts[0].body.client_message_id;
  assert.deepEqual(posts[0].body.attachments,["ack-file"]);
  state.teamMessages = [{sender_role:"user",channel:"team",meta:{client_message_id:"not-it"}}];
  api.reconcileComposerSnapshot();
  assert.equal(state.uncertainSend.id,id);
  assert.equal(state.pendingAttachments[0],original);

  // Ready attachment metadata and the uncertain operation survive a reload in this tab.
  els.composerInput.value="";
  state.repoRoot="";
  state.pendingAttachments=[];
  state.uncertainSend=null;
  api.restoreComposerDraft("/repo");
  state.repoRoot="/repo";
  assert.equal(els.composerInput.value,"  Mi borrador  ");
  assert.equal(state.pendingAttachments[0].previewUrl,"/api/attachments/ack-file");
  assert.equal(state.uncertainSend.id,id);

  // A different draft and attachment added while awaiting confirmation must not be lost.
  els.composerInput.value="Texto nuevo";
  state.pendingAttachments.push({localId:"two",status:"ready",meta:{id:"new-file"}});
  state.teamMessages.push({sender_role:"user",channel:"team",meta:{client_message_id:id}});
  api.reconcileComposerSnapshot();
  assert.equal(state.uncertainSend,null);
  assert.equal(els.composerInput.value,"Texto nuevo");
  assert.deepEqual(state.pendingAttachments.map(it=>it.meta.id),["new-file"]);
  assert.deepEqual(revoked,["one"]);
  assert.equal(posts.length,1);
})().catch(err=>{console.error(err); process.exitCode=1;});
""")

    def test_cancel_targets_live_run_and_stays_pending_until_reconciliation(self) -> None:
        self.run_js(r"""
(async () => {
  const state = {connection:"reconnecting",activeChannel:"team",runningRunId:"actual",
    activeRunId:"historic",pendingCancels:new Set(),executionChannels:{team:{cancellable:true}}};
  const requests = [];
  let synced = false;
  let finishSync;
  const sync = () => new Promise(resolve => {finishSync=()=>{synced=true;resolve(true);};});
  const code = section("  function composerExecution(", "  function updateComposerControls(");
  const cancel = new Function("state","fetch","refreshConnectionState","updateComposerControls","toast",
    code+"\nreturn cancelActiveExecution;")(
      state, async (url, opts)=>{requests.push({url, body:JSON.parse(opts.body)});
       return {ok:true,json:async()=>({ok:true,cancelled:true})};}, sync, ()=>{}, ()=>{}
    );
  await cancel();
  assert.equal(requests.length,0);
  state.connection="ready";
  const pending = cancel();
  await tick();
  await cancel();
  assert.equal(requests.length,1);
  assert.deepEqual(requests[0],{url:"/api/runs/actual/cancel",body:{channel:"team",clear_queue:false}});
  assert.equal(state.pendingCancels.has("team"),true);
  assert.equal(synced,false);
  finishSync();
  await pending;
  assert.equal(state.pendingCancels.has("team"),false);
})().catch(err=>{console.error(err); process.exitCode=1;});
""")

    def test_status_and_retry_require_proven_failed_run(self) -> None:
        self.run_js(r"""
assert.equal(h.executionRecoveryView({connection:"reconnecting",cancelling:true}).kind,"connecting");
assert.equal(h.executionRecoveryView({connection:"ready",cancelling:true}).kind,"cancelling");
assert.equal(h.executionRecoveryView({connection:"ready",runStatus:"failed"}).kind,"failed");
assert.equal(h.executionRecoveryView({connection:"ready",runStatus:"completed"}).label,"Listo");
assert.equal(h.executionRecoveryView({connection:"ready",uncertainSend:true}).kind,"warning");
const state = {activeChannel:"team",connection:"ready",activeRunId:"known",runs:[],
               activeRun:{run_id:"different",status:"failed"}};
const code = section("  function selectedPersistedRunStatus(", "  function updateRunActionControls(");
const retry = new Function("state","composerExecution",code+"\nreturn retryableRunId;")(state,()=>({}));
assert.equal(retry(),"","another run's failure must not make the selected run retryable");
state.runs=[{run_id:"known",status:"failed"}];
assert.equal(retry(),"known");
state.connection="syncing";
assert.equal(retry(),"");
state.connection="ready";
state.runInProgress=true;
assert.equal(retry(),"");
state.runInProgress=false;
state.runs[0].status="cancelled";
assert.equal(retry(),"");
""")
