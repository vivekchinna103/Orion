import { useEffect, useRef, useState } from 'react'
import ReactMarkdown from 'react-markdown'
import remarkGfm from 'remark-gfm'
import ChatSidebar from './components/ChatSidebar'
import ChatComposer from './components/ChatComposer'
import BotAvatar from './components/BotAvatar'
import ProgressTracker from './components/ProgressTracker'
import MessageFeedback from './components/MessageFeedback'
import RenameChatDialog from './components/RenameChatDialog'
import WelcomePanel, { WelcomeSuggestions } from './components/WelcomePanel'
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
  type ChatMessage,
  type FeedbackRating,
  type ChatSummary,
  type RunProgress,
} from './api/chatType'
import { isValidGitHubRepoUrl } from './utils/githubRepoUrl'
import './App.css'

function isAbortError(error: unknown): boolean {
  return error instanceof DOMException && error.name === 'AbortError'
}

function describeError(error: unknown): string {
  return error instanceof Error ? error.message : 'Something went wrong. Please try again.'
}

function mergeChats(current: ChatSummary[], incoming: ChatSummary[]): ChatSummary[] {
  const byId = new Map(current.map((chat) => [chat.id, chat]))
  for (const chat of incoming) byId.set(chat.id, chat)
  return [...byId.values()].sort((a, b) => Number(b.is_pinned) - Number(a.is_pinned)
    || b.created_at.localeCompare(a.created_at) || b.id.localeCompare(a.id))
}

async function loadAllMessages(chatId: string, signal: AbortSignal): Promise<ChatMessage[]> {
  const messages: ChatMessage[] = []
  let cursor: number | null = null
  do {
    const page = await getChatMessages(chatId, {
      signal,
      ...(cursor === null ? {} : { cursor }),
    })
    messages.push(...page.messages)
    if (page.next_cursor !== null && (cursor !== null && page.next_cursor <= cursor)) {
      throw new ChatApiError('The API returned an invalid message cursor.')
    }
    cursor = page.next_cursor
  } while (cursor !== null)
  return messages
}

function App() {
  const [message, setMessage] = useState('')
  const [messages, setMessages] = useState<ChatMessage[]>([])
  const [pendingQuestion, setPendingQuestion] = useState<string | null>(null)
  const [sendPhase, setSendPhase] = useState<'creating' | 'answering'>('answering')
  const [runProgress, setRunProgress] = useState<RunProgress | null>(null)
  const [repoUrl, setRepoUrl] = useState('')
  const [githubToken, setGithubToken] = useState('')
  const [activeChatId, setActiveChatId] = useState<string | null>(null)
  const [chats, setChats] = useState<ChatSummary[]>([])
  const [nextChatCursor, setNextChatCursor] = useState<string | null>(null)
  const [isLoadingChats, setIsLoadingChats] = useState(true)
  const [isLoadingHistory, setIsLoadingHistory] = useState(false)
  const [historyUnavailable, setHistoryUnavailable] = useState(false)
  const [isSending, setIsSending] = useState(false)
  const [sidebarError, setSidebarError] = useState<string | null>(null)
  const [chatError, setChatError] = useState<string | null>(null)
  const [sidebarOpen, setSidebarOpen] = useState(() => window.matchMedia('(min-width: 761px)').matches)
  const [renamingChat, setRenamingChat] = useState<ChatSummary | null>(null)
  const [isUpdatingChat, setIsUpdatingChat] = useState(false)
  const messageEndRef = useRef<HTMLDivElement>(null)
  const historyAbortRef = useRef<AbortController | null>(null)
  const viewVersionRef = useRef(0)
  const sendingRef = useRef(false)
  const updatingChatRef = useRef(false)

  function closeSidebar() {
    setSidebarOpen(false)
  }

  useEffect(() => {
    if (!sidebarOpen) return
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape' && !document.querySelector('dialog[open], :popover-open')) {
        setSidebarOpen(false)
      }
    }
    document.addEventListener('keydown', onKeyDown)
    return () => document.removeEventListener('keydown', onKeyDown)
  }, [sidebarOpen])

  useEffect(() => {
    const controller = new AbortController()
    getChats({ signal: controller.signal })
      .then((page) => {
        setChats((current) => mergeChats(current, page.chats))
        setNextChatCursor(page.next_cursor)
      })
      .catch((error: unknown) => {
        if (!isAbortError(error)) setSidebarError(describeError(error))
      })
      .finally(() => {
        if (!controller.signal.aborted) setIsLoadingChats(false)
      })
    return () => controller.abort()
  }, [])

  useEffect(() => {
    messageEndRef.current?.scrollIntoView({ behavior: 'smooth', block: 'end' })
  }, [messages, pendingQuestion, isLoadingHistory])

  async function handleRetryChats() {
    if (isLoadingChats || updatingChatRef.current) return
    setIsLoadingChats(true)
    setSidebarError(null)
    try {
      const page = await getChats()
      setChats((current) => mergeChats(current, page.chats))
      setNextChatCursor(page.next_cursor)
    } catch (error) {
      setSidebarError(describeError(error))
    } finally {
      setIsLoadingChats(false)
    }
  }

  async function handleLoadMoreChats() {
    if (!nextChatCursor || isLoadingChats || updatingChatRef.current) return
    setIsLoadingChats(true)
    setSidebarError(null)
    try {
      const page = await getChats({ cursor: nextChatCursor })
      setChats((current) => mergeChats(current, page.chats))
      setNextChatCursor(page.next_cursor)
    } catch (error) {
      setSidebarError(describeError(error))
    } finally {
      setIsLoadingChats(false)
    }
  }

  async function handleSelectChat(chat: ChatSummary) {
    if (sendingRef.current || updatingChatRef.current) return
    historyAbortRef.current?.abort()
    const controller = new AbortController()
    historyAbortRef.current = controller
    const viewVersion = ++viewVersionRef.current
    setActiveChatId(chat.id)
    setRepoUrl(chat.repository_url)
    setMessages([])
    setMessage('')
    setChatError(null)
    setHistoryUnavailable(false)
    setIsLoadingHistory(true)
    setRunProgress(null)
    if (window.matchMedia('(max-width: 760px)').matches) setSidebarOpen(false)

    try {
      const [currentChat, history] = await Promise.all([
        getChat(chat.id, controller.signal),
        loadAllMessages(chat.id, controller.signal),
      ])
      if (viewVersion !== viewVersionRef.current) return
      setRepoUrl(currentChat.repository_url)
      setChats((current) => mergeChats(current, [currentChat]))
      setMessages(history)
      setHistoryUnavailable(false)
    } catch (error) {
      if (isAbortError(error) || viewVersion !== viewVersionRef.current) return
      controller.abort()
      if (error instanceof ChatApiError && error.status === 404) {
        setActiveChatId(null)
        setRepoUrl('')
        setChats((current) => current.filter((item) => item.id !== chat.id))
      } else {
        setHistoryUnavailable(true)
      }
      setChatError(describeError(error))
    } finally {
      if (viewVersion === viewVersionRef.current) setIsLoadingHistory(false)
    }
  }

  function handleNewChat() {
    if (sendingRef.current || updatingChatRef.current) return
    historyAbortRef.current?.abort()
    viewVersionRef.current += 1
    setActiveChatId(null)
    setMessages([])
    setMessage('')
    setRepoUrl('')
    setChatError(null)
    setHistoryUnavailable(false)
    setIsLoadingHistory(false)
    setRunProgress(null)
    if (window.matchMedia('(max-width: 760px)').matches) setSidebarOpen(false)
  }

  function handleRepoUrlChange(nextUrl: string) {
    if (sendingRef.current || updatingChatRef.current) return
    if (activeChatId && nextUrl.trim() !== repoUrl.trim()) {
      historyAbortRef.current?.abort()
      viewVersionRef.current += 1
      setActiveChatId(null)
      setMessages([])
      setChatError(null)
      setHistoryUnavailable(false)
      setIsLoadingHistory(false)
      setRunProgress(null)
    }
    setRepoUrl(nextUrl)
  }

  async function handlePinChat(chat: ChatSummary) {
    if (sendingRef.current || updatingChatRef.current || isLoadingChats || isLoadingHistory) return
    updatingChatRef.current = true
    setIsUpdatingChat(true)
    setSidebarError(null)
    try {
      const updated = await setChatPinned(chat.id, !chat.is_pinned)
      setChats((current) => mergeChats(current, [updated]))
      // Pinning changes the sort key. Restart pagination before loading more.
      setNextChatCursor(null)
      const page = await getChats()
      setChats((current) => mergeChats(current, page.chats))
      setNextChatCursor(page.next_cursor)
    } catch (error) {
      setSidebarError(describeError(error))
    } finally {
      updatingChatRef.current = false
      setIsUpdatingChat(false)
    }
  }

  async function handleDeleteChat(chat: ChatSummary) {
    if (sendingRef.current || updatingChatRef.current || isLoadingChats || isLoadingHistory) return
    const label = chat.title?.trim() || new URL(chat.repository_url).pathname.slice(1)
    if (!window.confirm(`Delete this chat with ${label}? Its messages and chat memory will be permanently removed.`)) return
    updatingChatRef.current = true
    setIsUpdatingChat(true)
    setSidebarError(null)
    try {
      await deleteChat(chat.id)
      setChats((current) => current.filter((item) => item.id !== chat.id))
      if (activeChatId === chat.id) {
        historyAbortRef.current?.abort()
        viewVersionRef.current += 1
        setActiveChatId(null)
        setMessages([])
        setMessage('')
        setRepoUrl('')
        setChatError(null)
        setHistoryUnavailable(false)
        setIsLoadingHistory(false)
        setRunProgress(null)
      }
    } catch (error) {
      setSidebarError(describeError(error))
    } finally {
      updatingChatRef.current = false
      setIsUpdatingChat(false)
    }
  }

  function handleRenameChat(chat: ChatSummary) {
    if (sendingRef.current || updatingChatRef.current || isLoadingChats || isLoadingHistory) return
    updatingChatRef.current = true
    setIsUpdatingChat(true)
    setRenamingChat(chat)
  }

  function closeRenameDialog() {
    setRenamingChat(null)
    updatingChatRef.current = false
    setIsUpdatingChat(false)
  }

  async function handleSendMessage(text: string) {
    const question = text.trim()
    if (!question || !isValidGitHubRepoUrl(repoUrl) || sendingRef.current
      || updatingChatRef.current || isLoadingHistory || historyUnavailable) return

    sendingRef.current = true
    setIsSending(true)
    setSendPhase(activeChatId ? 'answering' : 'creating')
    setPendingQuestion(question)
    setChatError(null)
    setRunProgress(null)
    const viewVersion = viewVersionRef.current
    let chatId = activeChatId
    let sendStarted = false
    const progressController = new AbortController()

    async function pollProgress(currentChatId: string, afterPosition: number) {
      while (!progressController.signal.aborted) {
        try {
          const progress = await getChatProgress(
            currentChatId, afterPosition, progressController.signal,
          )
          if (progress && !progressController.signal.aborted && viewVersion === viewVersionRef.current) {
            setRunProgress(progress)
          }
        } catch (error) {
          if (isAbortError(error)) return
          // The answer request remains authoritative if a progress poll fails.
        }
        await new Promise<void>((resolve) => {
          const onAbort = () => {
            window.clearTimeout(timer)
            resolve()
          }
          const timer = window.setTimeout(() => {
            progressController.signal.removeEventListener('abort', onAbort)
            resolve()
          }, 1200)
          progressController.signal.addEventListener('abort', onAbort, { once: true })
        })
      }
    }

    try {
      if (!chatId) {
        const chat = await createChat(repoUrl.trim())
        setChats((current) => mergeChats(current, [chat]))
        if (viewVersion !== viewVersionRef.current) return
        chatId = chat.id
        setActiveChatId(chat.id)
        setRepoUrl(chat.repository_url)
        setSendPhase('answering')
      }

      sendStarted = true
      void pollProgress(chatId, messages.at(-1)?.position ?? 0)
      const response = await sendChatMessage(chatId, question, githubToken)
      if (viewVersion !== viewVersionRef.current) return
      setMessages((current) => [...current, response.user_message, response.assistant_message])
      setMessage('')
    } catch (error) {
      if (viewVersion === viewVersionRef.current) {
        const caution = sendStarted
          ? ' The question may have been saved. Reopen this chat to check before retrying.'
          : ''
        setChatError(describeError(error) + caution)
      }
    } finally {
      progressController.abort()
      sendingRef.current = false
      if (viewVersion === viewVersionRef.current) {
        setPendingQuestion(null)
        setRunProgress(null)
        setIsSending(false)
      }
    }
  }

  const showConversation = messages.length > 0 || pendingQuestion !== null || isLoadingHistory || historyUnavailable

  function handleFeedbackChange(messageId: string, rating: FeedbackRating | null) {
    setMessages((current) => current.map((item) => (
      item.id === messageId ? { ...item, feedback_rating: rating } : item
    )))
  }

  return (
    <div className={`app-shell${sidebarOpen ? ' app-shell--sidebar-open' : ''}`}>
      {sidebarOpen && (
        <button
          className="sidebar-backdrop"
          type="button"
          aria-label="Dismiss sidebar"
          onClick={closeSidebar}
        />
      )}
      <ChatSidebar
        isOpen={sidebarOpen}
        onToggle={() => setSidebarOpen((open) => !open)}
        onNewChat={handleNewChat}
        onSelectChat={handleSelectChat}
        onLoadMore={handleLoadMoreChats}
        onRetry={chats.length > 0 && nextChatCursor ? handleLoadMoreChats : handleRetryChats}
        onPinChat={handlePinChat}
        onRenameChat={handleRenameChat}
        onDeleteChat={handleDeleteChat}
        chats={chats}
        activeChatId={activeChatId}
        nextCursor={nextChatCursor}
        isLoading={isLoadingChats}
        isBusy={isSending || isUpdatingChat || isLoadingHistory || isLoadingChats}
        error={sidebarError}
      />

      <main className="chat-main">
        <header className="workspace-header">
          <div className="workspace-brand" aria-label="Orion">
            <svg className="orion-mark" viewBox="0 0 38 32" fill="none" aria-hidden="true">
              <path d="M8 7 19 15 30 5M19 15l-3 12M19 15l11 10" stroke="currentColor" strokeWidth="1.35" />
              <circle cx="8" cy="7" r="2.5" fill="currentColor" />
              <circle cx="19" cy="15" r="2.2" fill="currentColor" />
              <circle cx="30" cy="5" r="2.8" fill="currentColor" />
              <circle cx="16" cy="27" r="1.7" fill="currentColor" opacity=".8" />
              <circle cx="30" cy="25" r="2" fill="currentColor" opacity=".85" />
            </svg>
            <span>Orion</span>
          </div>
        </header>

        <div className={`chat-workspace${showConversation ? '' : ' chat-workspace--empty'}`}>
        <section className={`conversation${showConversation ? ' conversation--active' : ''}`} aria-label="Conversation" aria-busy={isLoadingHistory || isSending}>
          {isLoadingHistory ? (
            <div className="conversation-loading" role="status">
              <BotAvatar size="small" animated />
              <span>Loading conversation…</span>
            </div>
          ) : historyUnavailable ? (
            <div className="conversation-loading">
              <BotAvatar size="small" />
              <span>This conversation could not be loaded. Use the retry button below.</span>
            </div>
          ) : !showConversation ? (
            <WelcomePanel />
          ) : (
            <div className="conversation-thread" aria-live="polite">
              <div className="conversation-thread__intro">
                <BotAvatar size="small" />
                <div>
                  <strong>Orion</strong>
                  <span>Insights for {repoUrl}</span>
                </div>
              </div>
              {messages.map((item) => item.role === 'user' ? (
                <div className="message-row message-row--user" key={item.id}>
                  <div className="message-bubble">{item.content}</div>
                  <span className="message-avatar" aria-label="You">Y</span>
                </div>
              ) : (
                <div className="message-row message-row--assistant" key={item.id}>
                  <BotAvatar size="small" />
                  <div className="assistant-response">
                    <div className="assistant-bubble markdown-content">
                      <ReactMarkdown remarkPlugins={[remarkGfm]} components={{
                        a: ({ href, title, children }) => (
                          <a href={href} title={title} target="_blank" rel="noopener noreferrer">{children}</a>
                        ),
                      }}>
                        {item.content}
                      </ReactMarkdown>
                    </div>
                    {activeChatId && (
                      <MessageFeedback
                        chatId={activeChatId}
                        messageId={item.id}
                        rating={item.feedback_rating}
                        onRatingChange={handleFeedbackChange}
                      />
                    )}
                  </div>
                </div>
              ))}
              {pendingQuestion && (
                <>
                  <div className="message-row message-row--user">
                    <div className="message-bubble message-bubble--pending">{pendingQuestion}</div>
                    <span className="message-avatar" aria-label="You">Y</span>
                  </div>
                  <div className="message-row message-row--assistant" role="status">
                    <BotAvatar size="small" animated />
                    <div className="assistant-bubble assistant-bubble--loading">
                      <ProgressTracker
                        progress={runProgress}
                        fallback={sendPhase === 'creating' ? 'Creating your chat…' : 'Preparing response…'}
                      />
                    </div>
                  </div>
                </>
              )}
              <div ref={messageEndRef} />
            </div>
          )}
        </section>

        <div className="composer-dock">
          {chatError && (
            <div className="chat-error" role="alert">
              <span>{chatError}</span>
              {historyUnavailable && activeChatId && (
                <button type="button" onClick={() => {
                  const chat = chats.find((item) => item.id === activeChatId)
                  if (chat) void handleSelectChat(chat)
                }}>Retry loading chat</button>
              )}
            </div>
          )}
          <ChatComposer
            message={message}
            onMessageChange={setMessage}
            onSend={handleSendMessage}
            repoUrl={repoUrl}
            onRepoUrlChange={handleRepoUrlChange}
            githubToken={githubToken}
            onGithubTokenChange={setGithubToken}
            disabled={isSending || isUpdatingChat || isLoadingHistory || historyUnavailable}
            disabledReason={historyUnavailable ? 'Reload this chat before sending a question' : undefined}
            hasActiveChat={activeChatId !== null}
          />
        </div>
        {!showConversation && <WelcomeSuggestions onSuggestionSelect={setMessage} />}
        </div>
      </main>
      {renamingChat && (
        <RenameChatDialog
          key={renamingChat.id}
          chat={renamingChat}
          onClose={closeRenameDialog}
          onSaved={(updated) => {
            setChats((current) => mergeChats(current, [updated]))
            closeRenameDialog()
          }}
        />
      )}
    </div>
  )
}

export default App
