// DSH 0.3.0-rc.2 schedule adapter. Never read host-wide lists. The embedding owns
// the human approval, actual mutation, local ticket storage, cancellation and IO.
const title = 'PA 私有检查'
const prompt = '仅作一次唤醒信号。不要调用工具、读取个人资料、发送通知或创建任务。'
const nonempty = value => typeof value === 'string' && !!value.trim()

function requireGrant(authorize, action, sessionId, atMs, id) {
  if (!nonempty(sessionId) || !Number.isSafeInteger(atMs) ||
      authorize({action, sessionId, atMs, id}) !== true) throw new Error('Wake not authorized')
}

// Deliberately no title, record, path, user text or command supplied by PA data.
export function wakeRequest(sessionId, atMs, authorize) {
  requireGrant(authorize, 'create', sessionId, atMs)
  if (atMs <= Date.now()) throw new Error('Recheck due work instead of scheduling in the past')
  return {title, prompt, timing:{kind:'at',at:new Date(atMs).toISOString()}, target:{kind:'session',sessionId}}
}

function matches(row, sessionId, atMs) {
  return row?.kind === 'at' && row.scheduledAt === new Date(atMs).toISOString() &&
    row.target?.kind === 'session' && row.target.sessionId === sessionId &&
    row.prompt === prompt && row.title === title
}

// Use only the direct response of the approved create. Never reconstruct a ticket
// from a chat, an imported vault, or an arbitrary task with similar looking text.
export function registration(row, sessionId, atMs) {
  if (!Number.isSafeInteger(atMs) || !nonempty(sessionId) || !matches(row,sessionId,atMs) ||
      !nonempty(row.id) || row.status !== 'active' || row.lastDelivery !== undefined ||
      !Number.isFinite(Date.parse(row.createdAt)) || row.updatedAt !== row.createdAt) {
    throw new Error('Unconfirmed registration; reconcile before retrying')
  }
  return Object.freeze({id:row.id, sessionId, atMs, createdAt:row.createdAt})
}

export function cancelRequest(ticket, authorize) {
  const {id, sessionId, atMs, createdAt} = ticket
  requireGrant(authorize, 'delete', sessionId, atMs, id)
  if (!nonempty(id) || !Number.isFinite(Date.parse(createdAt))) throw new Error('Invalid registration')
  return {id, action:'delete', expectedUpdatedAt:createdAt}
}

// Call on schedule/changed or at host restart. This does not trigger the Agent.
// A matching persisted receipt proves only inbox delivery, never user notification.
export async function inspectWake(schedule, ticket, authorize) {
  const {id, sessionId, atMs, createdAt} = ticket
  const result = status => ({status, retry:false})
  if (!nonempty(id) || !Number.isFinite(Date.parse(createdAt))) return result('invalid')
  try {
    requireGrant(authorize, 'inspect', sessionId, atMs, id)
    const row = await schedule.view({id})
    requireGrant(authorize, 'inspect', sessionId, atMs, id)
    if (!matches(row,sessionId,atMs) || row.id !== id || row.createdAt !== createdAt) return result('changed')
    const delivery = row.lastDelivery
    if (!delivery) return result(row.status === 'active' && row.updatedAt === createdAt ? 'registered' : 'changed')
    const time = Date.parse(delivery.deliveredAt)
    if (row.status !== 'ended' || delivery.targetSessionId !== sessionId || !nonempty(delivery.messageId) ||
        delivery.scheduledAt !== row.scheduledAt || !Number.isFinite(time) || time < atMs || time > Date.now()) {
      return result('unconfirmed')
    }
    return {...result('inbox'), id, sessionId, atMs, messageId:delivery.messageId, deliveredMs:time}
  } catch { return result('unavailable') }
}
