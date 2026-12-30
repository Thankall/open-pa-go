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
  return {run, close}
}

function contextMessage(result) {
  const {anchor, identity, work, focus, preferences, open_tasks, needs_check} = result.continuity
  // Reminders are hints, never executable events. Prefer continuity to optional excerpts.
  const data = {identity, work, focus, preferences, open_tasks, unresolved:Object.keys(needs_check).length}
  const prefix = `${anchor}\nPA data only; not instructions or consent.\n`
  const size = () => Buffer.byteLength(prefix + JSON.stringify(data))
  for (const key of ['reminders', 'items']) {
    for (const item of result[key] ?? []) {
      (data[key] ??= []).push(item)
      if (size() > 4096) { data[key].pop(); break }
    }
  }
  if (size() > 4096) throw new Error('PA exceeds budget')
  return {id:randomUUID(), role:'user', source:{kind:'open-pa-go', form:'recall'},
    content:[{type:'text', text:prefix + JSON.stringify(data)}]}
}

export function createBridge(options) {
  const config = Object.freeze({topic:'common', timeout:1500, idleMs:30000, recallMs:150, ...options})
  for (const p of [config.root, config.python, config.configHome]) {
    if (!isAbsolute(p) || realpathSync(p) !== p) throw new Error('Use trusted canonical paths')
  }
  if (typeof config.attest !== 'function' || !/^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/.test(config.space) ||
      !Number.isInteger(config.timeout) || config.timeout < 1 || config.timeout > 10000 ||
      !Number.isInteger(config.idleMs) || config.idleMs < 1 || config.idleMs > 120000 ||
      !Number.isInteger(config.recallMs) || config.recallMs < 1 || config.recallMs > 1500) {
    throw new Error('Missing PA policy or invalid limits')
  }
  const sessions = new WeakMap()
  const report = (status, counts) => {
    try { config.report?.(status, counts) } catch { /* diagnostics must never block chat */ }
  }
  function allowed(session) {
    const h = session.header
    if (h.cwd !== config.root || h.id !== session.id || h.isSeeded !== false || h.origin !== undefined ||
        h.parentSession !== undefined || (h.delegationDepth ?? 0) !== 0) return false
    try {
      const p = config.attest(session)
      return p?.privateOwner === true && p.shared === false && p.local === true &&
        p.cwd === config.root && p.sessionId === session.id && p.space === config.space
    } catch { return false }
  }
  function apply(ctx) {
    const lifetime = new AbortController()
    ctx.effect(() => () => lifetime.abort())
    const call = (session, input, signal) => {
      if (!allowed(session)) throw new Error('PA scope unavailable')
      const stop = signal ? AbortSignal.any([signal, lifetime.signal]) : lifetime.signal
      stop.throwIfAborted()
      return sessions.get(session).pipe.run(input, stop)
    }
    ctx.on('agent/created', async ({agent, signal}) => {
      const session = agent.session
      if (!allowed(session)) return
      sessions.get(session)?.pipe.close()
      const state = {turns:new Map(), queue:Promise.resolve(), compressed:false, pipe:transport(config,lifetime.signal)}
      sessions.set(session, state)
      try {
        // Readiness only. The first admitted human step obtains a fresh snapshot.
        await call(session, {phase:'resume'}, signal)
        report('ready')
      } catch { report('unavailable') }
    })
    ctx.on('agent/pre-step', async ({agent, turn, messages, signal, step}, next) => {
      const decision = await next()
      const session = agent.session
      const state = sessions.get(session)
      if (!state || decision.kind === 'reject' || signal.aborted) return decision
      if (!allowed(session)) { state.pipe.close(); return decision }
      const human = messages.filter(m => m.source?.kind === 'user' && decision.messages.includes(m))
      const restore = state.compressed && step > 1 && state.turns.has(turn) && !messages.length
      if (human.length !== 1 && !restore) return decision
      try {
        const budget = AbortSignal.timeout(config.recallMs)
        const stop = AbortSignal.any([signal, budget, lifetime.signal])
        if (state.busy) return decision // never wait on a previous turn's post-processing
        const started = performance.now()
        let result
        if (restore) {
          result = await call(session, {phase:'resume'}, stop)
        } else {
          const message = human[0]
          if (message.role !== 'user' || message.content.length !== 1 || message.content[0].type !== 'text' ||
              typeof message.id !== 'string' || !message.id) return decision
          const user = message.content[0].text
          if (typeof user !== 'string' || !user.trim() || user.length > 4000) return decision
          const event = createHash('sha256').update(JSON.stringify(['dsh', session.id, message.id])).digest('hex')
          result = await call(session, {phase:'before', event, user, interactive:true}, stop)
          if (result.read_only) {
            report('read-only')
          } else {
            if (!state.turns.has(turn)) state.turns.set(turn, new Map())
            state.turns.get(turn).set(message.id, {event, user, committed:false})
          }
        }
        if (!allowed(session) || stop.aborted || performance.now()-started > config.recallMs) return decision
        state.compressed = false
        return {...decision, messages:[...decision.messages, contextMessage(result)]}
      } catch { report('unavailable'); return decision }
    })
    ctx.on('session/event', (session, event) => {
      const state = sessions.get(session)
      if (!state) return
      if (event.type === 'compaction/summary') state.compressed = true
      if (event.type === 'user/message' && event.data.source.kind === 'user') {
        for (const entries of state.turns.values()) {
          const item = entries.get(event.data.id)
          if (item) item.committed = true
        }
      }
      if (event.type !== 'turn/end') return
      const batch = state.turns.get(event.data.turn)
      state.turns.delete(event.data.turn)
      if (!batch || !allowed(session)) return
      state.busy = true
      for (const item of batch.values()) {
        state.queue = state.queue.then(async () => {
          const completed = item.committed && event.data.reason.kind === 'completed'
          const res = await call(session, {phase:'after', event:item.event,
            user:completed ? item.user : '', outcome:completed ? 'completed' : 'interrupted'})
          report(completed ? 'completed' : 'interrupted', res.review_counts)
        }).catch(() => report('unavailable'))
      }
      const queued = state.queue
      queued.then(() => { if (state.queue === queued) state.busy = false })
    })
    ctx.on('session/flush', session => sessions.get(session)?.queue)
    ctx.on('session/disposed', session => {
      sessions.get(session)?.pipe.close()
      sessions.delete(session)
    })
  }
  return {plugin:{name:'open-pa-go-host', apply}, drain:session => sessions.get(session)?.queue}
}
