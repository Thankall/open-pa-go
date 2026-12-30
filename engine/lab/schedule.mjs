// Test only: isolated Cordis root + private disposable backend directories.
// No profile discovery, real clock deadlines, installed tools, network or credentials.
import assert from 'node:assert/strict'
import {mkdtempSync} from 'node:fs'
import {createRequire} from 'node:module'
import {join} from 'node:path'
import {createBridge} from '../dsh/bridge.mjs'
import {wakeRequest, registration, inspectWake, cancelRequest} from '../dsh/wake.mjs'

const [mode, python, space, input] = process.argv.slice(2)
const home = process.cwd()
assert.equal(home, process.env.HOME)
assert.equal(process.env.PA_SYNTHETIC, '1')
assert.ok(['register','recover','replay'].includes(mode))
const root = join(home,'copied app')
const sessionId = 'pa-wake-fixture'
const atMs = Date.parse('2030-02-06T08:00:00Z')
const now = mode === 'register' ? Date.parse('2030-02-05T21:00:00Z') : atMs + 900000
Date.now = () => now
const req = createRequire(join(process.env.DSH_INSTALL_DIR,'package.json'))
const load = name => import(req.resolve('@deepseek-ai/'+name))
const {Context} = await load('cordis')
const {LlmAdapter} = await load('dsh-llm')
const ctx = new Context()
async function mount(name, config={}) {
  const m = await load('dsh-'+name)
  const fiber = ctx.plugin(m.default ?? m,config)
  await fiber.await()
  return fiber
}
await mount('storage')
const storage = mode === 'register' ? mkdtempSync(join(home,'synthetic-test-domain-')) : JSON.parse(input).storage
assert.equal(storage.startsWith(join(home,'synthetic-test-domain-')),true)
assert.match(storage.slice(home.length+1),/^synthetic-test-domain-[a-z0-9]+$/i)
await mount('storage-json',{root:storage})
await mount('storage-domain',{backend:'json'})
await mount('session-store')
await mount('session-persistence-jsonl',{root:join(home,'session-logs'),compression:'none'})
for (const name of ['session-data-persisted','session-projection','agent','llm','system-prompt',
  'tools','tool-registry-native','agent-loop']) await mount(name)

const requests = [], events = []
class Offline extends LlmAdapter {
  async *stream(options) {
    requests.push(options.messages)
    const text = 'fixture'
    yield {type:'block-start',index:0,blockType:'text'}
    yield {type:'text-delta',index:0,text}
    yield {type:'block-end',index:0,block:{type:'text',text}}
    yield {type:'finish',reason:{kind:'stop'}}
  }
}
const changed = Promise.withResolvers()
await ctx.plugin({name:'pa-test-schedule',inject:['llm','agents'],apply(c) {
  c.llm.registerAdapter(['offline'],new Offline())
  c.on('schedule/resolve-agent',async id => {
    assert.equal(id,sessionId)
    return c.agents.get(id)
  })
  c.on('schedule/changed',()=>changed.resolve())
  c.on('agent/error',({error})=>console.error(error))
}})
// Even when a session is eligible for human recall, scheduling must not count as human input.
const bridge = createBridge({root,python,configHome:join(home,'.config'),space,
  attest:session=>({privateOwner:true,shared:false,local:true,cwd:root,sessionId:session.id,space}),
  report:status=>events.push(status)})
await ctx.plugin(bridge.plugin)
const agentOptions = {provider:'offline',model:'fixture'}
const handle = mode === 'register' ? await ctx.agents.create({sessionId,agentOptions,meta:{cwd:root}}) :
  await ctx.agents.resume({resumeSessionId:sessionId,agentOptions})
assert.deepEqual(events,['ready'])
const authorize = q => q.sessionId === sessionId && q.atMs === atMs
// Fixed prior-state fixture for the offline recovery test. It is NOT the result
// of the denied creation below, and does not simulate a human approving anything.
if (mode === 'register') {
  const {scheduleDomain} = await load('dsh-schedule')
  const domain = await ctx.storageDomain.open(scheduleDomain)
  const request = wakeRequest(sessionId,atMs,authorize)
  for (const id of ['synthetic-wake','synthetic-cancel']) {
    await domain.table('tasks').put(id,{
      record:{id,kind:'at',title:request.title,prompt:request.prompt,scheduledAt:request.timing.at},
      target:request.target,involvedSessionIds:[sessionId],status:'active',
      createdAt:new Date(now).toISOString(),updatedAt:new Date(now).toISOString(),
      deliveryHistory:{records:[],earlierRecordsUnavailable:false,earlierRecordsPruned:false},
    })
  }
  await domain.close()
}
const schedule = await mount('schedule')
try {
  if (mode === 'register') {
    assert.equal(Number(input),atMs)
    assert.throws(()=>wakeRequest(sessionId,atMs,()=>false))
    assert.throws(()=>wakeRequest('wrong-session',atMs,authorize))
    const request = wakeRequest(sessionId,atMs,authorize)
    assert.doesNotMatch(JSON.stringify(request),/合成私密|个人待办/)
    if (typeof ctx.schedule.dshGoAuthorize === 'function') {
      await assert.rejects(ctx.schedule.create(request,sessionId),{code:'schedule-authorization-required'})
      assert.equal((await ctx.schedule.list()).total,2)
    }
    const trial = registration(await ctx.schedule.view({id:'synthetic-cancel'}),sessionId,atMs)
    assert.throws(()=>cancelRequest(trial,()=>false))
    const cancel = cancelRequest(trial,authorize)
    const mismatch = await ctx.schedule.edit({...cancel,expectedUpdatedAt:null},sessionId)
    assert.equal(mismatch.code,'schedule_conflict')
    assert.equal((await ctx.schedule.edit(cancel,sessionId)).deleted,true)
    assert.equal((await inspectWake(ctx.schedule,trial,authorize)).status,'changed')
    const ticket = registration(await ctx.schedule.view({id:'synthetic-wake'}),sessionId,atMs)
    assert.throws(()=>registration({...request,id:ticket.id},sessionId,atMs))
    assert.equal((await inspectWake(ctx.schedule,ticket,authorize)).status,'registered')
    assert.equal(await ctx.sessions.flush(handle.agent.session),true)
    assert.equal(requests.length,0)
    console.log(JSON.stringify({ticket,storage,goGate:typeof ctx.schedule.dshGoAuthorize === 'function'}))
  } else {
    const {ticket} = JSON.parse(input)
    if (mode === 'recover') {
      const timer = setTimeout(()=>changed.reject(new Error('no durable delivery')),10000)
      try { await changed.promise } finally { clearTimeout(timer) }
    }
    await handle.agent.whenIdle()
    await bridge.drain(handle.agent.session)
    let views = 0
    const reader = {view:async request=>{ views++; return ctx.schedule.view(request) }}
    assert.equal((await inspectWake(reader,ticket,()=>false)).status,'unavailable')
    assert.equal(views,0)
    let allowed = true
    const revoke = {view:async request=>{ allowed=false; return ctx.schedule.view(request) }}
    assert.equal((await inspectWake(revoke,ticket,()=>allowed)).status,'unavailable')
    const receipt = await inspectWake(ctx.schedule,ticket,authorize)
    assert.equal(receipt.status,'inbox')
    const row = await ctx.schedule.view({id:ticket.id})
    for (const patch of [{target:{kind:'new'}},{prompt:'altered'},{status:'active'},
      {lastDelivery:{...row.lastDelivery,messageId:''}},
      {lastDelivery:{...row.lastDelivery,targetSessionId:'other'}},
      {lastDelivery:{...row.lastDelivery,scheduledAt:'2030-01-01T00:00:00.000Z'}}]) {
      const edited = await inspectWake({view:async()=>({...row,...patch})},ticket,authorize)
      assert.notEqual(edited.status,'inbox')
      assert.equal(edited.retry,false)
    }
    const history = await ctx.schedule.history({id:ticket.id,limit:5})
    assert.equal(history.records.length,1)
    assert.equal(history.records[0].messageId,receipt.messageId)
    assert.equal(requests.length,mode === 'recover' ? 1 : 0)
    assert.deepEqual(events,['ready'])
    const messages = handle.agent.session.deriveMessages()
    const automated = messages.filter(m=>m.source?.kind === 'schedule')
    assert.equal(automated.length,1)
    assert.equal(automated[0].id,receipt.messageId)
    assert.doesNotMatch(JSON.stringify([...messages,...requests]),/合成私密|open-pa-go|个人待办/)
    console.log(JSON.stringify(receipt))
  }
} finally {
  await schedule.dispose()
  await handle.dispose()
}
