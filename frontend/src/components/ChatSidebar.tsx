import type { ChatSummary } from '../api/chatType'
import BotAvatar from './BotAvatar'

type ChatSidebarProps = {
  isOpen: boolean
  onToggle: () => void
  onNewChat: () => void
  onSelectChat: (chat: ChatSummary) => void
  onLoadMore: () => void
  onRetry: () => void
  onPinChat: (chat: ChatSummary) => void
  onRenameChat: (chat: ChatSummary) => void
  onDeleteChat: (chat: ChatSummary) => void
  chats: ChatSummary[]
  activeChatId: string | null
  nextCursor: string | null
  isLoading: boolean
  isBusy: boolean
  error: string | null
}

function repositoryName(url: string): string {
  try {
    return new URL(url).pathname.split('/').filter(Boolean).join('/')
  } catch {
    return url
  }
}

function ChatSidebar({
  isOpen, onToggle, onNewChat, onSelectChat, onLoadMore, onRetry, onPinChat, onRenameChat, onDeleteChat,
  chats, activeChatId, nextCursor, isLoading, isBusy, error,
}: ChatSidebarProps) {
  return (
    <aside id="chat-sidebar" className={`chat-sidebar${isOpen ? ' chat-sidebar--open' : ''}`} aria-label="Chat sidebar">
      <button className="sidebar-rail-toggle icon-button" type="button" onClick={onToggle}
        aria-label={isOpen ? 'Collapse sidebar' : 'Expand sidebar'} aria-expanded={isOpen}>
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" aria-hidden="true">
          <rect x="3" y="4" width="18" height="16" rx="3" /><path d="M9 4v16" />
        </svg>
      </button>
      <div className="chat-sidebar__top">
        <div className="brand">
          <div className="brand__icon"><BotAvatar size="small" /></div>
          <div>
            <strong>Orion</strong>
            <span>Your intelligent guide to code history.</span>
          </div>
        </div>
      </div>

      <button className="new-chat-button" type="button" onClick={onNewChat} disabled={isBusy}>
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" aria-hidden="true">
          <path d="M12 5v14M5 12h14" strokeLinecap="round" />
        </svg>
        New chat
        <span aria-hidden="true">↗</span>
      </button>

      <div className="sidebar-section">
        <div className="sidebar-section__heading">YOUR CHATS</div>
        {error && (
          <div className="sidebar-error" role="alert">
            <p>{error}</p>
            <button type="button" onClick={onRetry} disabled={isLoading}>Retry</button>
          </div>
        )}
        {chats.length === 0 && isLoading && <p className="sidebar-loading" role="status">Loading chats…</p>}
        {chats.length === 0 && !isLoading && !error && (
          <div className="sidebar-empty">
            <div className="sidebar-empty__icon" aria-hidden="true">
              <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7">
                <path d="M20 11.5a7.5 7.5 0 0 1-7.5 7.5H6l-3 2v-6.5A7.5 7.5 0 1 1 20 11.5Z" strokeLinejoin="round" />
                <path d="M8 10h7M8 13h5" strokeLinecap="round" />
              </svg>
            </div>
            <strong>No saved chats yet</strong>
            <p>Your first repository conversation will appear here.</p>
          </div>
        )}
        {chats.length > 0 && (
          <div className="chat-list">
            {chats.map((chat) => (
              <div className={`chat-list-row${chat.id === activeChatId ? ' chat-list-row--active' : ''}`} key={chat.id}>
                <button
                  className="chat-list-item"
                  type="button"
                  onClick={() => onSelectChat(chat)}
                  disabled={isBusy}
                  aria-current={chat.id === activeChatId ? 'page' : undefined}
                >
                  <strong>
                    {chat.is_pinned && (
                      <span className="chat-pin-label" aria-label="Pinned">
                        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" aria-hidden="true">
                          <path d="m15 3 6 6-3 1-4 4-1 4-3-3-6 6 5-7-3-3 4-1 4-4Z" strokeLinejoin="round" />
                        </svg>
                      </span>
                    )}
                    {chat.title?.trim() || repositoryName(chat.repository_url)}
                  </strong>
                  <span>{new Date(chat.created_at).toLocaleString()}</span>
                </button>
                <button
                  className="chat-actions-toggle icon-button"
                  type="button"
                  aria-label={`Options for ${chat.title?.trim() || repositoryName(chat.repository_url)}`}
                  popoverTarget={`chat-options-${chat.id}`}
                  disabled={isBusy}
                  onClick={(event) => {
                    const rect = event.currentTarget.getBoundingClientRect()
                    const menu = document.getElementById(`chat-options-${chat.id}`)
                    if (menu) {
                      menu.style.left = `${Math.max(8, Math.min(rect.right - 168, window.innerWidth - 176))}px`
                      menu.style.top = `${rect.bottom + 156 > window.innerHeight ? Math.max(8, rect.top - 150) : rect.bottom + 5}px`
                    }
                  }}
                >
                  <svg viewBox="0 0 24 24" fill="currentColor" aria-hidden="true">
                    <circle cx="5" cy="12" r="1.7" /><circle cx="12" cy="12" r="1.7" /><circle cx="19" cy="12" r="1.7" />
                  </svg>
                </button>
                <div className="chat-options" id={`chat-options-${chat.id}`} popover="auto" aria-label="Chat options">
                  <button type="button" disabled={isBusy} onClick={(event) => {
                    event.currentTarget.closest<HTMLElement>('.chat-options')?.hidePopover()
                    onPinChat(chat)
                  }}>
                    {chat.is_pinned ? 'Unpin chat' : 'Pin chat'}
                  </button>
                  <button type="button" disabled={isBusy} onClick={(event) => {
                    event.currentTarget.closest<HTMLElement>('.chat-options')?.hidePopover()
                    onRenameChat(chat)
                  }}>
                    Rename chat
                  </button>
                  <button className="chat-options__delete" type="button" disabled={isBusy} onClick={(event) => {
                    event.currentTarget.closest<HTMLElement>('.chat-options')?.hidePopover()
                    onDeleteChat(chat)
                  }}>
                    Delete chat
                  </button>
                </div>
              </div>
            ))}
          </div>
        )}
        {nextCursor && (
          <button className="load-more-button" type="button" onClick={onLoadMore} disabled={isLoading}>
            {isLoading ? 'Loading…' : 'Load more chats'}
          </button>
        )}
      </div>

    </aside>
  )
}

export default ChatSidebar
