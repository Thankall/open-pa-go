// Offline DSH, temporary JSONL. Never attach to the user's live profile or model.
import assert from 'node:assert/strict'
import { execFileSync } from 'node:child_process'
import { createRequire } from 'node:module'
import { join } from 'node:path'
import { createBridge, mountRecovery } from '../dsh/bridge.mjs'

const [root, python, configHome, space, task] = process.argv.slice(2)
assert.equal(root, join(process.cwd(), 'copied app'))
assert.equal(configHome, join(process.cwd(), '.config'))
assert.match(task, /^[0-9a-f]{16}$/)
const events = []
let permitted = true
const bridge = createBridge({root, python, configHome, space, learn:true,
  attest(session) {
    if (session.id !== 'pa-test' || !permitted) return null
    return {privateOwner:true, shared:false, local:true, cwd:root, sessionId:session.id, space, learn:true}
  },
  report(status, counts) { events.push({status, counts}) },
})

const req = createRequire(join(process.env.DSH_INSTALL_DIR, 'package.json'))
const load = name => import(req.resolve('@deepseek-ai/' + name))
const { Context } = await load('cordis')
const { LlmAdapter, createUserMessage } = await load('dsh-llm')
const ctx = new Context()
for (const name of ['session-store', 'session-persistence-jsonl', 'session-data-persisted', 'session-projection', 'agent',
  'llm', 'system-prompt', 'tools', 'tool-registry-native', 'agent-loop', 'token-meter', 'compaction-basic']) {
  const module = await load('dsh-' + name)
  const config = name === 'session-persistence-jsonl' ? {root:join(process.cwd(),'synthetic-logs'),compression:'none'} :
    name === 'compaction-basic' ? {auto:false} : {}
  await ctx.plugin(module.default ?? module, config).await()
}
const requests = []
class Offline extends LlmAdapter {
  async *stream(options) {
    const summary = options.purpose === 'compaction'
    if (!summary) requests.push(options.messages)
    const text = summary ? 'No personal context retained.' : 'Synthetic response. '.repeat(100)
    yield {type:'block-start', index:0, blockType:'text'}
    yield {type:'text-delta', index:0, text}
    yield {type:'block-end', index:0, block:{type:'text', text}}
    yield {type:'finish', reason:{kind:'stop'}}
  }
}
await ctx.plugin({ name:'pa-test', inject:['llm'], apply(c) {
  c.llm.registerAdapter(['offline'], new Offline())
  c.on('agent/error', ({error}) => console.error(error))
}})
await ctx.plugin(bridge.plugin)
const failures = []
const limited = createBridge({root, python, configHome, space, timeout:1, recallMs:1,
  attest(session) {
    if (session.id !== 'pa-timeout') return null
    return {privateOwner:true,shared:false,local:true,cwd:root,sessionId:session.id,space}
  },
  report(status) { failures.push(status) },
})
await ctx.plugin({...limited.plugin,name:'pa-deadline-fixture'})
const open = sessionId => ctx.agents.create({sessionId, agentOptions:{provider:'offline', model:'fixture'}, meta:{cwd:root}})
const handle = await open('pa-test')
const agent = handle.agent
async function send(target, text, kind='user') {
  target.followup(createUserMessage({content:[{type:'text',text}],source:{kind}}))
  await target.whenIdle()
  await bridge.drain(target.session)
  return requests.at(-1)
}
try {
  assert.equal(events[0]?.status, 'ready')
  for (let i=0; i<=10; i++) {
    const query = i === 10 ? '我喜欢合成茶' : `查询纸张 ${i} ` + 'fixture '.repeat(250)
    const request = await send(agent, query)
    assert.equal(requests.length, i+1)
    assert.equal(events.at(-1).status, 'completed', JSON.stringify(events))
    const user = request.findLastIndex(m => m.content[0]?.text === query)
    assert.ok(user >= 0)
    const context = request.slice(user+1).find(m => m.source?.kind === 'open-pa-go')
    assert.ok(context, 'no fresh PA context')
    const data = context.content[0].text
    assert.ok(Buffer.byteLength(data) <= 4096)
    for (const value of ['北星', '合成样稿', '复查封面', '采用公制']) assert.ok(data.includes(value), value)
    const {focus} = JSON.parse(data.split('\n').at(-1))
    assert.equal(focus.id, task)
    assert.equal(focus.revision, i+1)
    if (i) assert.equal(focus.progress, i*9)
    if (i < 10) {
      assert.ok(data.includes('纸张规格'))
      const result = await ctx.compaction.compactNow(agent, new AbortController().signal)
      assert.ok(result?.shadowedSeqs.length)
      assert.equal(result.summary[0].text, 'No personal context retained.')
      const surface = agent.session.deriveMessages()
      assert.ok(Array.isArray(surface) && !JSON.stringify(surface).includes('北星'),
        'PA state must really leave the active message surface before recovery')
      // Simulate another authorized client updating the synthetic vault while compressed.
      execFileSync(python, ['-I','-B',join(root,'pa.py'),'track',task,'--revision',String(i+1),
        '--progress', String((i+1)*9)], {cwd:root,timeout:5000,
        env:{HOME:process.cwd(), XDG_CONFIG_HOME:configHome, LANG:'C.UTF-8',PATH:'/usr/bin:/bin'}})
    }
  }
  assert.equal(events.at(-1).counts.pending, 1)
  const previous = events.length
  const unrelated = await send(agent, '我喜欢自动消息', 'fixture-automation')
  assert.notEqual(unrelated.at(-1).source.kind, 'open-pa-go')
  permitted = false
  const blocked = await send(agent, '我喜欢撤销后的茶')
  assert.notEqual(blocked.at(-1).source.kind, 'open-pa-go')
  const other = await open('pa-excluded')
  try {
    const request = await send(other.agent, '我喜欢别的茶')
    assert.ok(!JSON.stringify(request).includes('北星'))
    assert.equal(events.length, previous)
  } finally { await other.dispose() }
  const slow = await open('pa-timeout')
  try {
    const request = await send(slow.agent, '我喜欢超时后的茶')
    assert.ok(request.some(m => m.content[0]?.text === '我喜欢超时后的茶'))
    assert.ok(!request.some(m => m.source?.kind === 'open-pa-go'))
    assert.ok(failures.includes('unavailable'))
  } finally { await slow.dispose() }
  const pa = (...args) => JSON.parse(execFileSync(python,['-I','-B',join(root,'pa.py'),...args],{
    cwd:root,timeout:5000,env:{HOME:process.cwd(), XDG_CONFIG_HOME:configHome, LANG:'C.UTF-8',PATH:'/usr/bin:/bin'}}))
  const select = ['init','continuity','--mode','dsh']
  pa(...select,'--confirm',pa(...select).confirm)
  const {profile} = pa('init','continuity','--export')
  const existing = await open('pa-existing')
  let mounted, authorized = true
  try {
    const live = existing.agent
    mounted = await mountRecovery(ctx,live,{...profile,attest:session =>
      authorized && session===live.session ? {sessionId:session.id,privateOwner:true,shared:false,local:true,
        cwd:root,space,topic:'common',recovery:profile.recovery} : null})
    assert.equal(mounted.status().status,'attached')
    await send(live,'not a human','fixture-automation')
    assert.equal(mounted.status().admitted,0)
    const fresh = async text => {
      const request = await send(live,text)
      const index = request.findLastIndex(m => m.content[0]?.text===text)
      assert.ok(index>=0)
      const message = request.slice(index+1).find(m => m.source?.form==='recovery')
      assert.equal(message?.source.kind,'open-pa-go')
      return JSON.parse(message.content[0].text)
    }
    assert.equal((await fresh('fixture '.repeat(1200))).level,'rebuild')
    assert.equal((await fresh('我喜欢合成咖啡')).level,'turn')
    assert.equal(mounted.status().admitted,2)
    await ctx.compaction.compactNow(live,new AbortController().signal)
    pa('identity','--revision','1','--name','合成南星')
    const rebuilt = await fresh('接着做')
    assert.equal(rebuilt.identity.name,'合成南星')
    assert.equal(rebuilt.focus.progress,90)
    assert.equal(rebuilt.preferences[0].text,'采用公制')
    assert.equal(mounted.status().afterCompaction,1)
    authorized = false
    const revoked = await send(live,'撤回许可')
    assert.notEqual(revoked.at(-1).source?.kind,'open-pa-go')
    assert.equal(mounted.status().status,'inactive')
  } finally {
    await mounted?.dispose()
    await existing.dispose()
  }
  console.log('10 real DSH compactions; 11 fresh PA contexts; excluded session isolated')
} finally {
  await handle.dispose()
}
