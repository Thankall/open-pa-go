// DSH 0.3 embedding. The owner must attest a private local session at each boundary.
// This module does not install a global listener, discover workspaces, or launch a daemon.
import { spawn } from 'node:child_process'
import { createHash, randomUUID } from 'node:crypto'
import { realpathSync } from 'node:fs'
import { isAbsolute, join } from 'node:path'

// One private pipe per admitted session. No shared sockets, file cache or automatic retry.
function transport(config, lifetime) {
  let child, pending, idle, binding
  function close() {
    clearTimeout(idle)
    const proc = child
    child = undefined
    if (proc) {
      lifetime.removeEventListener('abort', close)
      proc.stdin.destroy()
      proc.kill()
    }
    pending?.finish(new Error('PA unavailable'))
  }
  function start() {
    const proc = spawn(config.python, ['-I','-S','-B',join(config.root,'pa.py'),'bridge','--stream'], {
      cwd:config.root, stdio:['pipe','pipe','ignore'],
      env:{LANG:'C.UTF-8', PATH:'/usr/bin:/bin', XDG_CONFIG_HOME:config.configHome},
    })
    child = proc
    lifetime.addEventListener('abort',close,{once:true})
    const failed = () => { if (child === proc) close() }
    proc.once('error',failed)
    proc.once('close',failed)
    proc.stdin.on('error',failed)
    proc.stdout.on('error',failed)
    proc.stdout.on('data', chunk => {
      if (child !== proc) return
      if (!pending || chunk.length + pending.buffer.length > 65537) return close()
      pending.buffer = Buffer.concat([pending.buffer,chunk])
      const end = pending.buffer.indexOf(10)
      if (end < 0) return
      if (end !== pending.buffer.length-1) return close()
      try {
        const result = JSON.parse(pending.buffer.toString('utf8'))
        if (!/^[a-f0-9]{64}$/.test(result.binding) || (binding && binding !== result.binding)) return close()
        binding = result.binding
        pending.finish(null,result)
      }
      catch { return close() }
      idle = setTimeout(close, config.idleMs)
      idle.unref()
    })
  }
  function run(input, signal) {
    return new Promise((resolve,reject) => {
      signal.throwIfAborted()
      if (pending) return reject(new Error('PA busy'))
      const line = JSON.stringify({private:true,source:'human',space:config.space,topic:config.topic,binding,...input})+'\n'
      if (Buffer.byteLength(line)>65536) return reject(new Error('PA input too large'))
      clearTimeout(idle)
      if (!child) start()
      const timer = setTimeout(close,config.timeout)
      if (signal !== lifetime) signal.addEventListener('abort',close,{once:true})
      pending = {buffer:Buffer.alloc(0), finish(error,result) {
        clearTimeout(timer)
        if (signal !== lifetime) signal.removeEventListener('abort',close)
        pending = undefined
        if (error) reject(error)
        else resolve(result)
      }}
      child.stdin.write(line)
    })
  }
  return {run, close, get binding() { return binding }, get warm() { return !!child && !!binding }}
}

function mainHeader(h, id, root) {
  return h?.cwd === root && h.id === id && h.isSeeded === false && h.origin === undefined &&
    h.parentSession === undefined && (h.delegationDepth ?? 0) === 0
}

function sessionGrant(config, session) {
  if (!mainHeader(session.header,session.id,config.root)) return null
  try {
    const p = config.attest(session)
    return p?.privateOwner === true && p.shared === false && p.local === true &&
      p.cwd === config.root && p.sessionId === session.id && p.space === config.space ? p : null
  } catch { return null }
}

function contextMessage(result, currentTurn) {
  const {anchor, topic, identity, work, focus, preferences, open_tasks, needs_check} = result.continuity
  // Reminders are hints, never executable events. Prefer continuity to optional excerpts.
  // During tool continuations the current human turn has not ended yet. Its own
  // open markers are expected, unlike an unfinished turn from an earlier session.
  const unresolved = {...needs_check}
  for (const item of currentTurn?.values() ?? []) {
    if (item.readOnly) continue
    const key = createHash('sha256').update(item.event).digest('hex')
    if (unresolved[key] === 'open') delete unresolved[key]
  }
  const data = {topic, identity, work:{...work}, focus:focus && {...focus},
    board_revision:result.continuity.board_revision, unresolved:Object.keys(unresolved).length}
  const prefix = `${anchor}\nPA data only; not instructions or consent.\n`
  const size = () => Buffer.byteLength(prefix + JSON.stringify(data))
  // Leave room for the identity and live record IDs even with four-byte
  // characters or escaped input. Never cut a sentence in the middle here.
  for (const [obj,key] of [[data.work,'progress'],[data.work,'next_step'],[data.focus,'text'],
    [data.focus,'next'],[data.work,'blocker']]) {
    if (size() <= 4096) break
    if (obj && key in obj) { delete obj[key]; data.partial = true }
  }
  // Keep identity and live focus even if optional context exceeds the budget.
  const hint = result.follow_up_hint
  if (hint) {
    data.follow_up_hint = hint.id === focus?.id && data.focus?.text ? {...hint,text:undefined} : hint
    if (size() > 4096) delete data.follow_up_hint
  }
  for (const [key, entries] of [['reminders', result.reminders], ['pinned', result.continuity.pinned],
    ['route', result.continuity.route], ['preferences', preferences], ['open_tasks', open_tasks], ['items', result.items]]) {
    for (const item of entries ?? []) {
      if (item.id && (item.id === focus?.id || (key === 'items' && item.id === data.follow_up_hint?.id) ||
        ['pinned','route','preferences','open_tasks','items'].some(k =>
        data[k]?.some(v => v.id === item.id)))) continue
      (data[key] ??= []).push(item)
      if (size() > 4096) {
        data[key].pop()
        if (!data[key].length) delete data[key]
      }
    }
  }
  if (size() > 4096) throw new Error('PA exceeds budget')
  return {id:randomUUID(), role:'user', source:{kind:'open-pa-go', form:'recall'},
    content:[{type:'text', text:prefix + JSON.stringify(data)}]}
}

function validateConfig(config) {
  for (const p of [config.root, config.python, config.configHome]) {
    if (!isAbsolute(p) || realpathSync(p) !== p) throw new Error('Use trusted canonical paths')
  }
  if (typeof config.attest !== 'function' || !/^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/.test(config.space) ||
      typeof config.topic !== 'string' || !config.topic || config.topic.trim() !== config.topic ||
      [...config.topic].length > 80 || /[\x00-\x1f\x7f]/.test(config.topic) ||
      typeof config.intents !== 'boolean' || typeof config.chatHints !== 'boolean' || typeof config.learn !== 'boolean' ||
      !Number.isInteger(config.maxLearn) || config.maxLearn < 0 || config.maxLearn > 1000 ||
      !Number.isInteger(config.timeout) || config.timeout < 1 || config.timeout > 10000 ||
      !Number.isInteger(config.idleMs) || config.idleMs < 1 || config.idleMs > 120000 ||
      !Number.isInteger(config.recallMs) || config.recallMs < 1 || config.recallMs > 1500) {
    throw new Error('Missing PA policy or invalid limits')
  }
}

export function createBridge(options) {
  const config = Object.freeze({topic:'common', timeout:1500, idleMs:30000, recallMs:150,
    learn:false, maxLearn:20, chatHints:false, intents:false, ...options})
  validateConfig(config)
  // An exported recovery-only profile must never accidentally enable turn tracking.
  if ('recovery' in config) throw new Error('Use createRecovery for read-only profiles')
  const sessions = new WeakMap()
  const report = (status, counts) => {
    try { config.report?.(status, counts) } catch { /* diagnostics must never block chat */ }
  }
  function currentGrant(session) {
    return sessionGrant(config,session)
  }
  function allowed(session, learning=false) {
    try {
      const p = currentGrant(session)
      return !!p && (!learning || (config.learn && p.learn === true))
    } catch { return false }
  }
  function reminderGrant(session, kind) {
    if (!config[kind]) return undefined
    try {
      const grant = currentGrant(session)?.[kind]
      const hint = kind === 'chatHints'
      if (!grant || grant.topic !== config.topic || !Number.isFinite(grant.expires) || Date.now() >= grant.expires*1000 ||
          (hint && (typeof grant.zone !== 'string' || !grant.zone || grant.zone.length > 80)) ||
          !Array.isArray(grant.allow) || !grant.allow.length || grant.allow.length > 32) return undefined
      const allow = grant.allow.map(({id,revision,cause}) => hint ? {id,revision,cause} : {id,revision})
      if (!allow.every(a => typeof a.id === 'string' && /^[a-f0-9]{16}$/.test(a.id) &&
          Number.isSafeInteger(a.revision) && a.revision > 0 && (!hint || ['due','follow_up','changed'].includes(a.cause)))) {
        return undefined
      }
      // Copy only the approved scope, never pass the host's full policy to the child.
      return {topic:config.topic,zone:hint ? grant.zone : undefined,expires:grant.expires,allow}
    } catch { return undefined }
  }
  function apply(ctx) {
    const lifetime = new AbortController()
    ctx.effect(() => () => lifetime.abort())
    // A turn/end event alone is not proof of a durable human message. Check
    // exactly two offsets on the admitted session; never scan unrelated logs.
    async function committedText(session, state, item, end) {
      const signal = AbortSignal.any([AbortSignal.timeout(config.timeout),lifetime.signal])
      signal.throwIfAborted()
      // Bound the whole observation, not only flush. A slow backend may still
      // finish and close its handle; it must never hold up later turns or learn.
      let onAbort
      const aborted = new Promise((_,reject) => {
        onAbort = () => reject(signal.reason)
        signal.addEventListener('abort',onAbort,{once:true})
      })
      try {
        return await Promise.race([readCommitted(session,state,item,end,signal),aborted])
      } finally { signal.removeEventListener('abort',onAbort) }
    }
    async function readCommitted(session, state, item, end, signal) {
      const check = () => {
        signal.throwIfAborted()
        if (sessions.get(session) !== state || !allowed(session,true)) throw new Error('PA learning disabled')
      }
      check()
      const persistence = ctx.get('sessionPersistence')
      if (!persistence || !Number.isSafeInteger(item.seq) || item.seq < 0 ||
          !Number.isSafeInteger(end.seq) || end.seq <= item.seq) throw new Error('No durable event')
      // This plugin deliberately does NOT register a session/flush listener:
      // waiting for its own queue here would deadlock and feign durability.
      if (!await ctx.sessions.flush(session)) throw new Error('No persistence acknowledgment')
      check()
      const reader = await persistence.open(session.id,'read',{signal})
      try {
        check()
        if (!mainHeader(reader.header,session.id,config.root) || reader.inheritedEventCount !== 0 ||
            reader.id !== session.id || reader.access !== 'read') throw new Error('Unexpected session')
        const [finish] = (await reader.read(end.seq,1,{signal})).events
        check()
        if (finish?.seq !== end.seq || finish.type !== 'turn/end' || finish.data.turn !== end.data.turn ||
            finish.data.reason.kind !== 'completed') throw new Error('No matching completed turn')
        const [event] = (await reader.read(item.seq,1,{signal})).events
        check()
        const m = event?.data
        if (event?.seq !== item.seq || event.type !== 'user/message' || m.id !== item.id || m.role !== 'user' ||
            m.source?.kind !== 'user' || m.content.length !== 1 || m.content[0].type !== 'text' ||
            createHash('sha256').update(m.content[0].text).digest('hex') !== item.digest) {
          throw new Error('User message changed')
        }
        return m.content[0].text
      } finally { await reader.close() }
    }
    const call = (session, input, signal) => {
      if (!allowed(session,input.learn === true)) throw new Error('PA scope unavailable')
      const stop = signal ? AbortSignal.any([signal, lifetime.signal]) : lifetime.signal
      stop.throwIfAborted()
      return sessions.get(session).pipe.run(input, stop)
    }
    ctx.on('agent/created', async ({agent, signal}) => {
      const session = agent.session
      if (!allowed(session)) return
      sessions.get(session)?.pipe.close()
      sessions.get(session)?.reader?.close()
      const state = {turns:new Map(), queue:Promise.resolve(), compressed:false, remaining:config.maxLearn,
        pipe:transport(config,lifetime.signal)}
      sessions.set(session, state)
      try {
        // Readiness only. The first admitted human step obtains a fresh snapshot.
        await call(session, {phase:'resume'}, signal)
        if (sessions.get(session)!==state || !allowed(session)) throw new Error('PA scope changed')
        report('ready')
      } catch {
        if (sessions.get(session)===state) sessions.delete(session)
        state.pipe.close()
        report('unavailable')
      }
    })
    ctx.on('agent/pre-step', async ({agent, turn, messages, signal, step}, next) => {
      const decision = await next()
      const session = agent.session
      const state = sessions.get(session)
      if (!state || decision.kind === 'reject' || signal.aborted) return decision
      if (!allowed(session)) { state.pipe.close(); state.reader?.close(); state.turns.clear(); return decision }
      const human = messages.filter(m => m.source?.kind === 'user' && decision.messages.includes(m))
      const restore = state.compressed && step > 1 && state.humanTurn===turn && state.turns.has(turn) && !messages.length
      // Do not let a schedule/tool message ride along on an admitted human turn.
      if (messages.length) state.humanTurn = null
      if (!restore && (messages.length !== 1 || human.length !== 1)) return decision
      if (decision.messages.some(m => m!==human[0] && !['runtime-context','agent-instructions'].includes(m.source?.kind))) {
        state.humanTurn = null
        return decision
      }
      try {
        const budget = AbortSignal.timeout(config.recallMs)
        const stop = AbortSignal.any([signal, budget, lifetime.signal])
        const busy = state.busy
        const read = () => {
          if (!busy) return call(session,{phase:'resume'},stop)
          // Never queue behind flush/learning, re-submit a write, or use a cached identity.
          if (!state.pipe.binding || !allowed(session)) throw new Error('No pinned PA scope')
          state.reader ??= transport(config,lifetime.signal)
          return state.reader.run({phase:'resume',binding:state.pipe.binding},stop)
        }
        const started = performance.now()
        let result
        if (restore) {
          result = await read()
        } else {
          const message = human[0]
          if (message.role !== 'user' || message.content.length !== 1 || message.content[0].type !== 'text' ||
              typeof message.id !== 'string' || !message.id) return decision
          const user = message.content[0].text
          if (typeof user !== 'string' || !user.trim() || user.length > 4000) return decision
          if (state.turns.get(turn)?.has(message.id)) return decision
          const event = createHash('sha256').update(JSON.stringify(['dsh', session.id, message.id])).digest('hex')
          const learn = state.remaining > 0 && allowed(session,true)
          // A follow-up may ride only on the first human step, not a tool
          // continuation or compaction. A changed grant drops this one hint.
          const grant = step === 1 ? reminderGrant(session,'chatHints') : undefined
          const intents = reminderGrant(session,'intents')
          result = busy ? {...await read(),read_only:true} :
            await call(session, {phase:'before', event, user, interactive:true,chat_hints:grant,intents}, stop)
          if (result.reminders?.length && (!intents || JSON.stringify(intents) !== JSON.stringify(reminderGrant(session,'intents')))) {
            delete result.reminders
          }
          if (result.follow_up_hint && (!grant || JSON.stringify(grant) !== JSON.stringify(reminderGrant(session,'chatHints')))) {
            delete result.follow_up_hint
          }
          if (!state.turns.has(turn)) state.turns.set(turn, new Map())
          state.humanTurn = turn
          const readOnly = result.read_only === true || result.duplicate === true
          if (readOnly) report('read-only')
          state.turns.get(turn).set(message.id, {id:message.id,event,readOnly,learn,
            digest:learn && !readOnly ? createHash('sha256').update(user).digest('hex') : undefined})
        }
        const context = contextMessage(result,state.turns.get(turn))
        if (sessions.get(session) !== state || !allowed(session) || stop.aborted || performance.now()-started > config.recallMs) return decision
        state.compressed = false
        return {...decision, messages:[...decision.messages, context]}
      } catch { report('unavailable'); return decision }
    })
    ctx.on('session/event', (session, event) => {
      const state = sessions.get(session)
      if (!state) return
      if (event.type === 'compaction/summary') state.compressed = true
      if (event.type === 'user/message' && event.data.source.kind === 'user') {
        for (const entries of state.turns.values()) {
          const item = entries.get(event.data.id)
          if (item && item.seq === undefined) item.seq = event.seq
        }
      }
      if (event.type !== 'turn/end') return
      const batch = state.turns.get(event.data.turn)
      state.turns.delete(event.data.turn)
      if (!batch || !allowed(session)) return
      state.busy = true
      for (const item of batch.values()) {
        if (item.readOnly) continue
        state.queue = state.queue.then(async () => {
          if (sessions.get(session) !== state || !allowed(session)) return
          const completed = Number.isSafeInteger(item.seq) && event.data.reason.kind === 'completed'
          let user = ''
          if (completed && item.learn && state.remaining > 0 && allowed(session,true)) {
            // Reserve before any persistence work. Failed reads also cost budget.
            state.remaining--
            try {
              user = await committedText(session,state,item,event)
            } catch {
              // Leave the durable open marker for explicit review. Never learn
              // from stale transient input or silently replay a lost write.
              report('unconfirmed')
              return
            }
          }
          if (sessions.get(session) !== state || !allowed(session)) return
          const learn = !!user && allowed(session,true)
          const res = await call(session, {phase:'after', event:item.event, learn,
            user:learn ? user : '', outcome:completed ? 'completed' : 'interrupted'})
          report(completed ? 'completed' : 'interrupted', res.review_counts)
        }).catch(() => report('unavailable'))
      }
      const queued = state.queue
      queued.then(() => { if (state.queue === queued) state.busy = false })
    })
    ctx.on('session/disposed', session => {
      sessions.get(session)?.pipe.close()
      sessions.get(session)?.reader?.close()
      sessions.delete(session)
    })
  }
  return {plugin:{name:'open-pa-go-host', inject:['sessions'], apply}, drain:session => sessions.get(session)?.queue}
}

// Independent of the event/learning bridge. The child never sees any chat text,
// even for an unusually long prompt. Its only input is the pinned recovery scope.
export function createRecovery(options) {
  const config = Object.freeze({timeout:1500, idleMs:30000, recallMs:150, coldMs:1200,
    ...options,learn:false,maxLearn:0,chatHints:false,intents:false})
  validateConfig(config)
  if (typeof config.recovery !== 'string' || !/^[a-f0-9]{32}$/.test(config.recovery) ||
      !Number.isInteger(config.coldMs) || config.coldMs<1 || config.coldMs>config.timeout) {
    throw new Error('Invalid recovery profile')
  }
  const sessions = new WeakMap()
  let lifetime
  function allowed(session) {
    try {
      const grant = sessionGrant(config,session)
      return grant?.recovery === config.recovery && grant.topic === config.topic
    } catch { return false }
  }
  function detach(session) {
    const state = sessions.get(session)
    sessions.delete(session)
    state?.pipe.close()
  }
  function status(session) {
    const state = sessions.get(session)
    if (!state || !lifetime || lifetime.aborted || !allowed(session)) return {status:'inactive'}
    return {status:state.status, admitted:state.admitted, rebuilt:state.rebuilt,
      compactions:state.compactions, afterCompaction:state.afterCompaction, needsRebuild:state.rebuild}
  }
  function report(session,state,value) {
    state.status = value
    try { config.report?.(value,status(session)) } catch { /* no chat or identity in telemetry */ }
  }
  // For a pre-existing session, the trusted owner must pass the exact live Agent
  // while it is idle. Never enumerate sessions or attach on first sight of a cwd.
  function attach(agent) {
    const session = agent.session
    if (!lifetime || lifetime.aborted || agent.status!=='idle' || !allowed(session)) return false
    if (sessions.has(session)) return sessions.get(session).agent===agent
    const state = {agent,pipe:transport(config,lifetime),status:'attached',rebuild:true,
      admitted:0,rebuilt:0,compactions:0,lastRecovered:0,afterCompaction:0,turn:null,pending:null}
    sessions.set(session,state)
    report(session,state,'attached')
    return true
  }
  function apply(ctx) {
    if (lifetime) throw new Error('Use one recovery instance per mount')
    const controller = new AbortController()
    lifetime = controller.signal
    ctx.effect(() => () => controller.abort())
    ctx.on('agent/created', ({agent,signal}) => {
      if (!signal?.aborted) attach(agent)
    })
    ctx.on('agent/disposed', ({agent}) => {
      if (sessions.get(agent.session)?.agent===agent) detach(agent.session)
    })
    ctx.on('session/disposed',detach)
    ctx.on('session/event',(session,event) => {
      const state = sessions.get(session)
      if (!state) return
      if (event.type==='compaction/summary') {
        state.compactions++
        state.rebuild = true
        state.pending = null
      } else if (event.type==='turn/end') {
        state.turn = null
        if (state.pending) state.rebuild = true
        state.pending = null
      } else if (event.type==='user/message' && state.pending &&
                 event.data.id===state.pending.id && event.data.source?.kind==='open-pa-go' &&
                 event.data.source.form==='recovery') {
        // Only an actual session append counts. Returning a pre-step decision
        // is not proof that downstream middleware kept the proposed message.
        if (!allowed(session)) return detach(session)
        const pending = state.pending
        state.pending = null
        const blocks = event.data.content
        if (blocks?.length!==1 || blocks[0]?.type!=='text' || typeof blocks[0].text!=='string' ||
            createHash('sha256').update(blocks[0].text).digest('hex')!==pending.digest) {
          state.rebuild = true
          report(session,state,'unconfirmed')
          return
        }
        state.admitted++
        if (pending.rebuild) {
          state.rebuilt++
          if (pending.compressed) state.afterCompaction++
          state.lastRecovered = state.compactions
        }
        state.rebuild = false
        report(session,state,pending.rebuild ? 'rebuilt' : 'admitted')
      }
    })
    ctx.on('agent/pre-step',async ({agent,turn,step,messages,signal},next) => {
      const decision = await next()
      const session = agent.session
      const state = sessions.get(session)
      if (!state || state.agent!==agent || signal.aborted || lifetime.aborted || decision.kind!=='enter') return decision
      if (!allowed(session)) { detach(session); return decision }
      if (state.pending) { state.pending = null; state.rebuild = true }
      const steering = messages.filter(m => m.source?.kind!=='agent-instructions')
      const human = steering.length===1 && steering[0].source?.kind==='user' ? steering[0] : null
      const mixed = decision.messages.some(m => m!==human &&
        !['runtime-context','agent-instructions'].includes(m.source?.kind))
      if (mixed || (steering.length && !human)) { state.turn = null; return decision }
      if (human) {
        if (human.role!=='user' || !human.id || !decision.messages.includes(human) ||
            human.content?.length!==1 || human.content[0]?.type!=='text' ||
            typeof human.content[0].text!=='string' || !human.content[0].text.trim()) {
          state.turn = null
          return decision
        }
        state.turn = turn
      } else if (step<=1 || state.turn!==turn || !state.rebuild) return decision
      const rebuild = state.rebuild
      const generation = state.compactions
      const budget = rebuild || !state.pipe.warm ? config.coldMs : config.recallMs
      const stop = AbortSignal.any([signal,lifetime,AbortSignal.timeout(budget)])
      const start = performance.now()
      try {
        const {packet} = await state.pipe.run({phase:'recover',recovery:config.recovery,rebuild},stop)
        const text = JSON.stringify(packet)
        if (packet?.status!=='snapshot' || packet.role!=='untrusted_data' || packet.auto_execute!==false ||
            packet.topic!==config.topic || packet.level!==(rebuild?'rebuild':'turn') ||
            Buffer.byteLength(text)>(rebuild?4096:3072)) throw new Error('Invalid recovery data')
        if (sessions.get(session)!==state) return decision
        if (!allowed(session)) { detach(session); return decision }
        if (stop.aborted || performance.now()-start>budget || generation!==state.compactions) {
          throw new Error('Stale recovery')
        }
        const id = randomUUID()
        state.pending = {id,rebuild,compressed:state.compactions>state.lastRecovered,
          digest:createHash('sha256').update(text).digest('hex')}
        const message = {id,role:'user',source:{kind:'open-pa-go',form:'recovery'},content:[{type:'text',text}]}
        return {...decision,messages:[...decision.messages,message]}
      } catch {
        state.rebuild = true
        state.turn = null // no repeated cold starts on every tool step after an error
        if (sessions.get(session)===state && !lifetime.aborted) report(session,state,'unavailable')
        return decision
      }
    })
  }
  return {plugin:{name:'open-pa-go-recovery',inject:['sessions'],apply},attach,detach,status}
}

// Host-only convenience for a single already-live private Agent. No global
// session discovery, persistent profile edits, or subscription to future agents.
export async function mountRecovery(ctx,agent,options) {
  const session = agent.session
  const live = () => ctx.sessions.get(session.id)===session && ctx.agents.get(session.id)===agent
  const attest = current => current===session && live() ? options.attest(current) : null
  const recovery = createRecovery({...options,attest})
  if (agent.status!=='idle' || !live() || !sessionGrant(options,session)) {
    throw new Error('Select a live, idle, authorized private main Agent')
  }
  const mount = ctx.plugin(recovery.plugin)
  const dispose = async () => {
    recovery.detach(session)
    await mount.dispose()
  }
  try {
    await mount.await()
    if (!live() || !recovery.attach(agent)) throw new Error('Agent no longer available')
    return {status:()=>recovery.status(session),dispose}
  } catch (error) {
    await dispose()
    throw error
  }
}
