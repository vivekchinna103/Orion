import { useLayoutEffect, useRef } from 'react'
import { isValidGitHubRepoUrl } from '../utils/githubRepoUrl'
import RepositoryPicker from './RepositoryPicker'

type ChatComposerProps = {
  message: string
  onMessageChange: (message: string) => void
  onSend: (message: string) => void
  repoUrl: string
  onRepoUrlChange: (url: string) => void
  githubToken: string
  onGithubTokenChange: (token: string) => void
  disabled: boolean
  disabledReason?: string
  hasActiveChat: boolean
}

function ChatComposer({ message, onMessageChange, onSend, repoUrl, onRepoUrlChange, githubToken, onGithubTokenChange, disabled, disabledReason, hasActiveChat }: ChatComposerProps) {
  const textareaRef = useRef<HTMLTextAreaElement>(null)
  const valid = isValidGitHubRepoUrl(repoUrl)
  const canSend = !disabled && message.trim().length > 0 && valid

  useLayoutEffect(() => {
    const textarea = textareaRef.current
    if (!textarea) return
    textarea.style.height = 'auto'
    const nextHeight = Math.min(textarea.scrollHeight, 160)
    textarea.style.height = `${nextHeight}px`
    textarea.style.overflowY = textarea.scrollHeight > 160 ? 'auto' : 'hidden'
  }, [message])

  return (
    <div className="chat-composer">
      <RepositoryPicker repoUrl={repoUrl} disabled={disabled} hasActiveChat={hasActiveChat} onSelect={onRepoUrlChange}
        githubToken={githubToken} onGithubTokenChange={onGithubTokenChange} />
      <div className="composer-card">
        <label className="sr-only" htmlFor="question-input">Ask Orion a question</label>
        <textarea ref={textareaRef} id="question-input" className="chat-textarea" placeholder="Ask anything about your repository..."
          rows={1} maxLength={4000} value={message} disabled={disabled}
          onChange={(event) => onMessageChange(event.target.value)}
          onKeyDown={(event) => {
            if (event.key === 'Enter' && !event.shiftKey && !event.nativeEvent.isComposing) {
              event.preventDefault()
              if (canSend) onSend(message)
            }
          }} />
        <div className="composer-actions composer-actions--send-only">
          <span className={!valid ? 'send-tooltip' : undefined} data-tooltip="Select a GitHub repository before sending">
            <button className="send-button" type="button" disabled={!canSend} onClick={() => onSend(message)} aria-label="Send question">
              <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" aria-hidden="true">
                <path d="M12 19V5m0 0-6 6m6-6 6 6" strokeLinecap="round" strokeLinejoin="round" />
              </svg>
            </button>
          </span>
        </div>
      </div>
      <p className="composer-caption">
        {disabled ? disabledReason ?? 'Please wait for the current request to finish'
          : valid ? 'Enter to send · Shift + Enter for a new line' : 'Choose a repository above to get started'}
      </p>
    </div>
  )
}

export default ChatComposer
