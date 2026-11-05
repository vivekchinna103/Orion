import assert from 'node:assert/strict'
import { afterEach, test } from 'node:test'
import {
  ChatApiError,
  createChat,
  deleteChat,
  getChat,
  getChatMessages,
  getChatProgress,
  getChats,
  sendChatMessage,
  setChatPinned,
  saveMessageFeedback,
  removeMessageFeedback,
  renameChat,
} from '../src/api/chatType.ts'

const originalFetch = globalThis.fetch
afterEach(() => { globalThis.fetch = originalFetch })

const chat = {
  id: '81f19060-c864-4472-a061-41af5a0743e7',
  repository_url: 'https://github.com/owner/repo',
  title: null,
  is_pinned: false,
  created_at: '2026-10-29T00:00:00Z',
  expires_at: '2026-11-13T00:00:00Z',
}
const userMessage = {
  id: 'ae1b98f0-b1e1-438d-a05b-aa166c09171b',
  position: 1,
  role: 'user',
  content: 'What does this do?',
  created_at: '2026-10-29T00:00:01Z',
  feedback_rating: null,
}
const assistantMessage = {
  id: '2f39f492-ab85-4b44-83ef-5c0b877bb6dd',
  position: 2,
  role: 'assistant',
  content: 'It explains the repository.',
  created_at: '2026-10-29T00:00:02Z',
  feedback_rating: null,
}

function json(body, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

test('createChat sends the backend field name and returns the chat', async () => {
  globalThis.fetch = async (path, options) => {
    assert.equal(path, '/api/v1/chats')
    assert.equal(options.method, 'POST')
    assert.deepEqual(JSON.parse(options.body), { repository_url: chat.repository_url })
    return json(chat, 201)
  }
  assert.deepEqual(await createChat(chat.repository_url), chat)
})

test('list, open, and paginate messages use the expected routes', async () => {
  globalThis.fetch = async (path) => {
    if (path.startsWith('/api/v1/chats?')) {
      assert.equal(new URL(path, 'http://localhost').searchParams.get('cursor'), 'next-page')
      return json({ chats: [chat], next_cursor: null })
    }
    if (path.endsWith('/messages?limit=100&cursor=2')) {
      return json({ messages: [assistantMessage], next_cursor: null })
    }
    assert.equal(path, `/api/v1/chats/${chat.id}`)
    return json(chat)
  }
  assert.deepEqual((await getChats({ cursor: 'next-page' })).chats, [chat])
  assert.deepEqual(await getChat(chat.id), chat)
  assert.deepEqual((await getChatMessages(chat.id, { cursor: 2 })).messages, [assistantMessage])
})

test('sendChatMessage returns both persisted messages', async () => {
  globalThis.fetch = async (path, options) => {
    assert.equal(path, `/api/v1/chats/${chat.id}/messages`)
    assert.deepEqual(JSON.parse(options.body), { question: userMessage.content })
    return json({ user_message: userMessage, assistant_message: assistantMessage, result: {} })
  }
  const result = await sendChatMessage(chat.id, userMessage.content)
  assert.equal(result.assistant_message.content, assistantMessage.content)
})

test('progress polling uses the current chat position and validates milestones', async () => {
  const progress = {
    run_id: 'f8c5e02c-25d0-4204-af2d-997c73105da9',
    status: 'running',
    events: [{ id: 1, stage: 'planning', status: 'running', task_id: null,
      agent_name: null, created_at: '2026-10-30T00:00:00Z' }],
  }
  globalThis.fetch = async (path) => {
    assert.equal(path, `/api/v1/chats/${chat.id}/progress?after_position=2`)
    return json(progress)
  }
  assert.deepEqual(await getChatProgress(chat.id, 2), progress)
  globalThis.fetch = async () => json(null)
  assert.equal(await getChatProgress(chat.id, 2), null)
  globalThis.fetch = async () => json({ ...progress, events: [{ ...progress.events[0], stage: 'invented' }] })
  await assert.rejects(getChatProgress(chat.id, 2), ChatApiError)
})

test('HTTP errors surface the backend detail and status', async () => {
  globalThis.fetch = async () => json({ detail: 'Chat not found or expired.' }, 404)
  await assert.rejects(getChat(chat.id), (error) => {
    assert.ok(error instanceof ChatApiError)
    assert.equal(error.status, 404)
    assert.equal(error.message, 'Chat not found or expired.')
    return true
  })
})

test('network errors and invalid success bodies do not look like successful chats', async () => {
  globalThis.fetch = async () => { throw new TypeError('Failed to fetch') }
  await assert.rejects(getChats(), /Cannot reach the API/)
  globalThis.fetch = async () => json({ wrong: 'shape' })
  await assert.rejects(getChats(), /unexpected response/)
})

test('proxy failures explain that FastAPI is unavailable', async () => {
  globalThis.fetch = async () => new Response('', { status: 502 })
  await assert.rejects(getChats(), /backend is unavailable/)
})

test('request cancellation stays distinguishable from an API failure', async () => {
  globalThis.fetch = async () => { throw new DOMException('Aborted', 'AbortError') }
  await assert.rejects(getChats(), (error) => error instanceof DOMException && error.name === 'AbortError')
})

test('deleteChat sends DELETE and accepts an empty 204 response', async () => {
  globalThis.fetch = async (path, options) => {
    assert.equal(path, `/api/v1/chats/${chat.id}`)
    assert.equal(options.method, 'DELETE')
    return new Response(null, { status: 204 })
  }
  assert.equal(await deleteChat(chat.id), undefined)
})

test('deleteChat preserves server errors instead of reporting deletion success', async () => {
  globalThis.fetch = async () => json({ detail: 'Wait for the current answer to finish.' }, 409)
  await assert.rejects(deleteChat(chat.id), (error) => {
    assert.equal(error.status, 409)
    assert.match(error.message, /Wait for/)
    return true
  })
})

test('setChatPinned sends the requested state and returns the persisted summary', async () => {
  globalThis.fetch = async (path, options) => {
    assert.equal(path, `/api/v1/chats/${chat.id}`)
    assert.equal(options.method, 'PATCH')
    assert.deepEqual(JSON.parse(options.body), { is_pinned: true })
    return json({ ...chat, is_pinned: true })
  }
  assert.equal((await setChatPinned(chat.id, true)).is_pinned, true)
  globalThis.fetch = async () => json({ ...chat, is_pinned: 'true' })
  await assert.rejects(setChatPinned(chat.id, true), ChatApiError)
})

test('saveMessageFeedback targets the assistant message and validates the saved rating', async () => {
  const saved = {
    assistant_message_id: assistantMessage.id, rating: -1,
    created_at: '2026-11-03T00:00:00Z', updated_at: '2026-11-03T00:00:00Z',
  }
  globalThis.fetch = async (path, options) => {
    assert.equal(path, `/api/v1/chats/${chat.id}/messages/${assistantMessage.id}/feedback`)
    assert.equal(options.method, 'PUT')
    assert.deepEqual(JSON.parse(options.body), { rating: -1 })
    return json(saved)
  }
  assert.deepEqual(await saveMessageFeedback(chat.id, assistantMessage.id, -1), saved)
  globalThis.fetch = async () => json({ ...saved, rating: 1 })
  await assert.rejects(saveMessageFeedback(chat.id, assistantMessage.id, -1), ChatApiError)
  globalThis.fetch = async () => json({ ...saved, assistant_message_id: 'another-answer' })
  await assert.rejects(saveMessageFeedback(chat.id, assistantMessage.id, -1), ChatApiError)
})

test('removeMessageFeedback accepts 204 and surfaces failures', async () => {
  globalThis.fetch = async (path, options) => {
    assert.equal(path, `/api/v1/chats/${chat.id}/messages/${assistantMessage.id}/feedback`)
    assert.equal(options.method, 'DELETE')
    return new Response(null, { status: 204 })
  }
  await removeMessageFeedback(chat.id, assistantMessage.id)
  globalThis.fetch = async () => json({ detail: 'Message not found in this chat.' }, 404)
  await assert.rejects(removeMessageFeedback(chat.id, assistantMessage.id), /Message not found/)
})

test('message history restores valid ratings and rejects malformed ones', async () => {
  globalThis.fetch = async () => json({ messages: [{ ...assistantMessage, feedback_rating: 1 }], next_cursor: null })
  assert.equal((await getChatMessages(chat.id)).messages[0].feedback_rating, 1)
  globalThis.fetch = async () => json({ messages: [{ ...assistantMessage, feedback_rating: true }], next_cursor: null })
  await assert.rejects(getChatMessages(chat.id), ChatApiError)
})

test('renameChat updates only the title and returns the persisted name', async () => {
  globalThis.fetch = async (path, options) => {
    assert.equal(path, `/api/v1/chats/${chat.id}`)
    assert.equal(options.method, 'PATCH')
    assert.deepEqual(JSON.parse(options.body), { title: 'Bug investigation' })
    return json({ ...chat, title: 'Bug investigation' })
  }
  assert.equal((await renameChat(chat.id, 'Bug investigation')).title, 'Bug investigation')
  globalThis.fetch = async () => json({ ...chat, id: 'another-chat', title: 'Bug investigation' })
  await assert.rejects(renameChat(chat.id, 'Bug investigation'), ChatApiError)
})
