// Test the installed DSH client and its independent SDK in a synthetic workspace only.
import assert from 'node:assert/strict'
import {createRequire} from 'node:module'
import {join} from 'node:path'

const req = createRequire(join(process.env.DSH_INSTALL_DIR,'package.json'))
const load = name => import(req.resolve('@deepseek-ai/'+name))
const {Context} = await load('cordis')
const {McpClientHost} = await load('dsh-mcp-client')
const sdk = createRequire(req.resolve('@deepseek-ai/dsh-mcp-client'))
const {Client} = sdk('@modelcontextprotocol/client')
const {StdioClientTransport} = sdk('@modelcontextprotocol/client/stdio')
const config = JSON.parse(process.argv[2])
assert.equal(process.cwd(),process.env.HOME)
assert.equal(config.cwd,join(process.cwd(),'copied app'))
assert.deepEqual(config.args,['-I','-B',join(config.cwd,'pa.py'),'mcp'])
assert.equal(config.command,process.argv[3])
config.env = {HOME:process.cwd(),XDG_CONFIG_HOME:join(process.cwd(),'.config'),LANG:'C.UTF-8'}

const ctx = new Context()
const host = new McpClientHost(ctx)
const resolved = host.validate(config,['pa-synthetic'])
const probe = await host.probe(resolved,{timeoutMs:10000})
assert.equal(probe.ok,true,JSON.stringify(probe))
assert.equal(probe.serverInfo.name,'open-pa-go')
assert.equal(probe.serverInfo.version,'1.0.0-dev')
assert.deepEqual(probe.toolNames.sort(),['pa_context','pa_review','pa_search'])
assert.equal(probe.closeConfirmed,true)

// Mount in this in-memory host only and make the actual AgentLoop call the tool.
for (const name of ['session-store','session-data-persisted','session-projection','agent',
  'llm','system-prompt','tools','tool-registry-native','agent-loop']) {
  const module = await load('dsh-'+name)
  await ctx.plugin(module.default ?? module)
}
const {LlmAdapter,createUserMessage} = await load('dsh-llm')
const tool = 'mcp__open-pa-go__pa_context'
const requests = []
class Fixture extends LlmAdapter {
  async *stream(options) {
    requests.push(options.messages)
    if (requests.length === 1) {
      const args = JSON.stringify({query:'单车',expand:['自行车'],topic:'lab',resume:true})
      const id = 'fixture-call'
      yield {type:'block-start',index:0,blockType:'tool-call'}
      yield {type:'tool-call-delta',index:0,id,name:tool,argumentsDelta:args}
      yield {type:'block-end',index:0,block:{type:'tool-call',id,name:tool,arguments:args}}
      yield {type:'finish',reason:{kind:'tool-calls'}}
    } else {
      yield {type:'block-start',index:0,blockType:'text'}
      yield {type:'text-delta',index:0,text:'OK'}
      yield {type:'block-end',index:0,block:{type:'text',text:'OK'}}
      yield {type:'finish',reason:{kind:'stop'}}
    }
  }
}
await ctx.plugin({name:'pa-offline',inject:['llm'],apply(c) {
  c.llm.registerAdapter(['offline'],new Fixture())
  c.on('agent/error',({error}) => console.error(error))
}})
const instance = host.mount(resolved)
try {
  const status = await instance.ready
  assert.ok(status.registers(ctx.tools.get(tool)))
  assert.equal(ctx.tools.get('mcp__open-pa-go__pa_propose'),undefined)
  const handle = await ctx.agents.create({sessionId:'pa-mcp-synthetic',
    agentOptions:{provider:'offline',model:'fixture'},meta:{cwd:config.cwd}})
  try {
    handle.agent.followup(createUserMessage({content:[{type:'text',text:'查询测试条目'}],source:{kind:'user'}}))
    await handle.agent.whenIdle()
    assert.equal(requests.length,2)
    const reply = requests[1].find(m=>m.source?.kind==='tool')
    assert.ok(reply)
    assert.match(JSON.stringify(reply.content),/合成自行车/)
    assert.match(JSON.stringify(reply.content),/合成北星/)
  } finally { await handle.dispose() }
} finally {
  const close = await instance.dispose()
  assert.equal(close.closeConfirmed,true)
}
assert.equal(ctx.tools.get(tool),undefined)

const client = new Client({name:'synthetic-pa-client',version:'1.0.0'},
  {capabilities:{},versionNegotiation:{mode:'auto'}})
try {
  await client.connect(new StdioClientTransport({command:config.command,args:config.args,
    env:config.env,cwd:config.cwd}),{signal:AbortSignal.timeout(10000)})
  const call = async (name,args) => client.callTool({name,arguments:args})
  const tools = await client.listTools()
  assert.deepEqual(tools.tools.map(t=>t.name).sort(),probe.toolNames)
  const context = await call('pa_context',{query:'单车',expand:['自行车'],topic:'lab',resume:true})
  assert.deepEqual(context.structuredContent.items.map(x=>x.text),['合成自行车'])
  assert.equal(context.structuredContent.continuity.identity.name,'合成北星')
  const overview = await call('pa_review',{topic:'lab',agenda:true})
  assert.equal(overview.structuredContent.ready[0].text,'检查车架')
  const other = await call('pa_search',{query:'自行车',kind:'memory'})
  assert.deepEqual(other.structuredContent.items,[])
  const invalid = await call('pa_context',{query:'单车',resume:'true'})
  assert.equal(invalid.isError,true)
  console.log('DSH probe and SDK calls OK')
} finally {
  await client.close()
}
