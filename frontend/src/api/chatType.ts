export type ChatSummary = {
  id: string
  repository_url: string
  title: string | null
  is_pinned: boolean
  created_at: string
  expires_at: string
}

export type ChatList = {
  chats: ChatSummary[]
  next_cursor: string | null
}

export type FeedbackRating = -1 | 1

export type MessageFeedback = {
  assistant_message_id: string
  rating: FeedbackRating
  created_at: string
  updated_at: string
}

export type ChatMessage = {
  id: string
  position: number
  role: 'user' | 'assistant'
  content: string
  created_at: string
  feedback_rating: FeedbackRating | null
}

export type ChatMessageList = {
  messages: ChatMessage[]
  next_cursor: number | null
}

export type SendChatMessageResponse = {
  user_message: ChatMessage
  assistant_message: ChatMessage
  result: unknown
}

export type RunProgressEvent = {
  id: number
  stage: 'preparing' | 'context' | 'planning' | 'agent' | 'finalizing'
  status: 'running' | 'completed' | 'failed' | 'blocked'
  task_id: string | null
  agent_name: string | null
  created_at: string
}

export type RunProgress = {
  run_id: string
  status: 'running' | 'completed' | 'failed'
  events: RunProgressEvent[]
}

export class ChatApiError extends Error {
  readonly status?: number

  constructor(message: string, status?: number) {
    super(message)
    this.name = 'ChatApiError'
    this.status = status
  }
}

type JsonObject = Record<string, unknown>

function isObject(value: unknown): value is JsonObject {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function isChatSummary(value: unknown): value is ChatSummary {
  return isObject(value)
    && typeof value.id === 'string'
    && typeof value.repository_url === 'string'
    && (value.title === null || typeof value.title === 'string')
    && typeof value.is_pinned === 'boolean'
    && typeof value.created_at === 'string'
    && typeof value.expires_at === 'string'
}

function isChatMessage(value: unknown): value is ChatMessage {
  return isObject(value)
    && typeof value.id === 'string'
    && typeof value.position === 'number'
    && (value.role === 'user' || value.role === 'assistant')
    && typeof value.content === 'string'
    && typeof value.created_at === 'string'
    && (value.feedback_rating === null || value.feedback_rating === 1 || value.feedback_rating === -1)
}

function isRunProgressEvent(value: unknown): value is RunProgressEvent {
  return isObject(value)
    && typeof value.id === 'number'
    && ['preparing', 'context', 'planning', 'agent', 'finalizing'].includes(String(value.stage))
    && ['running', 'completed', 'failed', 'blocked'].includes(String(value.status))
    && (value.task_id === null || typeof value.task_id === 'string')
    && (value.agent_name === null || typeof value.agent_name === 'string')
    && typeof value.created_at === 'string'
}

function invalidResponse(): never {
  throw new ChatApiError('The API returned an unexpected response. Please try again.')
}

function errorDetail(payload: unknown, status: number): string {
  if (isObject(payload)) {
    if (typeof payload.detail === 'string') return payload.detail
    if (typeof payload.message === 'string') return payload.message
    if (Array.isArray(payload.detail)) {
      const messages = payload.detail
        .filter(isObject)
        .map((item) => item.msg)
        .filter((message): message is string => typeof message === 'string')
      if (messages.length > 0) return messages.join('; ')
    }
  }
  if (status === 502 || status === 503) {
    return 'The backend is unavailable or waking up. Please try again shortly.'
  }
  return `Request failed (HTTP ${status}). Please try again.`
}

async function requestJson(path: string, options: RequestInit = {}): Promise<unknown> {
  let response: Response
  try {
    response = await fetch(path, options)
  } catch (error) {
    if (error instanceof DOMException && error.name === 'AbortError') throw error
    throw new ChatApiError('Cannot reach the API. Check that the backend is running.')
  }

  let body: string
  try {
    body = await response.text()
  } catch (error) {
    if (error instanceof DOMException && error.name === 'AbortError') throw error
    throw new ChatApiError('The API connection was interrupted. Please try again.')
  }
  let payload: unknown
  try {
    payload = body ? JSON.parse(body) as unknown : null
  } catch {
    if (!response.ok) throw new ChatApiError(errorDetail(null, response.status), response.status)
    return invalidResponse()
  }
  if (!response.ok) throw new ChatApiError(errorDetail(payload, response.status), response.status)
  return payload
}

export async function createChat(repositoryUrl: string): Promise<ChatSummary> {
  const payload = await requestJson('/api/v1/chats', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ repository_url: repositoryUrl }),
  })
  if (!isChatSummary(payload)) return invalidResponse()
  return payload
}

export async function getChats(options: { cursor?: string; signal?: AbortSignal } = {}): Promise<ChatList> {
  const params = new URLSearchParams({ limit: '20' })
  if (options.cursor) params.set('cursor', options.cursor)
  const payload = await requestJson(`/api/v1/chats?${params}`, { signal: options.signal })
  if (!isObject(payload) || !Array.isArray(payload.chats)
    || !payload.chats.every(isChatSummary)
    || !(payload.next_cursor === null || typeof payload.next_cursor === 'string')) {
    return invalidResponse()
  }
  return { chats: payload.chats, next_cursor: payload.next_cursor }
}

export async function getChat(chatId: string, signal?: AbortSignal): Promise<ChatSummary> {
  const payload = await requestJson(`/api/v1/chats/${encodeURIComponent(chatId)}`, { signal })
  if (!isChatSummary(payload)) return invalidResponse()
  return payload
}

async function updateChat(chatId: string, changes: { is_pinned?: boolean; title?: string }): Promise<ChatSummary> {
  const payload = await requestJson(`/api/v1/chats/${encodeURIComponent(chatId)}`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(changes),
  })
  if (!isChatSummary(payload) || payload.id !== chatId) return invalidResponse()
  return payload
}

export async function setChatPinned(chatId: string, isPinned: boolean): Promise<ChatSummary> {
  return updateChat(chatId, { is_pinned: isPinned })
}

export async function renameChat(chatId: string, title: string): Promise<ChatSummary> {
  return updateChat(chatId, { title })
}

export async function deleteChat(chatId: string): Promise<void> {
  await requestJson(`/api/v1/chats/${encodeURIComponent(chatId)}`, { method: 'DELETE' })
}

export async function saveMessageFeedback(
  chatId: string, messageId: string, rating: FeedbackRating,
): Promise<MessageFeedback> {
  const payload = await requestJson(
    `/api/v1/chats/${encodeURIComponent(chatId)}/messages/${encodeURIComponent(messageId)}/feedback`,
    {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ rating }),
    },
  )
  if (!isObject(payload) || payload.assistant_message_id !== messageId
    || payload.rating !== rating
    || typeof payload.created_at !== 'string' || typeof payload.updated_at !== 'string') {
    return invalidResponse()
  }
  return payload as MessageFeedback
}

export async function removeMessageFeedback(chatId: string, messageId: string): Promise<void> {
  await requestJson(
    `/api/v1/chats/${encodeURIComponent(chatId)}/messages/${encodeURIComponent(messageId)}/feedback`,
    { method: 'DELETE' },
  )
}

export async function getChatMessages(
  chatId: string,
  options: { cursor?: number; signal?: AbortSignal } = {},
): Promise<ChatMessageList> {
  const params = new URLSearchParams({ limit: '100' })
  if (options.cursor !== undefined) params.set('cursor', String(options.cursor))
  const payload = await requestJson(
    `/api/v1/chats/${encodeURIComponent(chatId)}/messages?${params}`,
    { signal: options.signal },
  )
  if (!isObject(payload) || !Array.isArray(payload.messages)
    || !payload.messages.every(isChatMessage)
    || !(payload.next_cursor === null || typeof payload.next_cursor === 'number')) {
    return invalidResponse()
  }
  return { messages: payload.messages, next_cursor: payload.next_cursor }
}

export async function sendChatMessage(
  chatId: string, question: string, githubToken?: string,
): Promise<SendChatMessageResponse> {
  const headers: Record<string, string> = { 'Content-Type': 'application/json' }
  if (githubToken?.trim()) headers['X-GitHub-Token'] = githubToken.trim()
  const payload = await requestJson(`/api/v1/chats/${encodeURIComponent(chatId)}/messages`, {
    method: 'POST',
    headers,
    body: JSON.stringify({ question }),
  })
  if (!isObject(payload) || !isChatMessage(payload.user_message)
    || !isChatMessage(payload.assistant_message)) {
    return invalidResponse()
  }
  return {
    user_message: payload.user_message,
    assistant_message: payload.assistant_message,
    result: payload.result,
  }
}

export async function getChatProgress(
  chatId: string, afterPosition: number, signal?: AbortSignal,
): Promise<RunProgress | null> {
  const params = new URLSearchParams({ after_position: String(afterPosition) })
  const payload = await requestJson(
    `/api/v1/chats/${encodeURIComponent(chatId)}/progress?${params}`, { signal },
  )
  if (payload === null) return null
  if (!isObject(payload) || typeof payload.run_id !== 'string'
    || !['running', 'completed', 'failed'].includes(String(payload.status))
    || !Array.isArray(payload.events) || !payload.events.every(isRunProgressEvent)) {
    return invalidResponse()
  }
  return payload as RunProgress
}
