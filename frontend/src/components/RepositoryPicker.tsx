import { useEffect, useRef, useState } from 'react'
import { isValidGitHubRepoUrl } from '../utils/githubRepoUrl'

type Props = {
  repoUrl: string
  disabled: boolean
  hasActiveChat: boolean
  onSelect: (url: string) => void
  githubToken: string
  onGithubTokenChange: (token: string) => void
}

export default function RepositoryPicker({ repoUrl, disabled, hasActiveChat, onSelect, githubToken, onGithubTokenChange }: Props) {
  const [open, setOpen] = useState(false)
  const triggerRef = useRef<HTMLButtonElement>(null)
  const valid = isValidGitHubRepoUrl(repoUrl)
  const label = valid ? new URL(repoUrl.trim()).pathname.replace(/^\//, '').replace(/\/$/, '') : ''
  function close() {
    setOpen(false)
    triggerRef.current?.focus()
  }
  return (
    <div className="repository-selector">
      <button ref={triggerRef} className="repository-selector__button" type="button" disabled={disabled}
        aria-haspopup="dialog" onClick={() => setOpen(true)} title={valid ? repoUrl : undefined}>
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.6" aria-hidden="true">
          <rect x="5" y="3" width="14" height="18" rx="2" /><path d="M9 3v18M12 8h4M12 12h4" />
        </svg>
        <span>{valid ? label : 'Select GitHub repository'}</span>
        <span aria-hidden="true">⌄</span>
      </button>
      {open && <RepositoryDialog repoUrl={repoUrl} hasActiveChat={hasActiveChat} githubToken={githubToken} onGithubTokenChange={onGithubTokenChange} onClose={close}
        onSelect={(url) => { onSelect(url); close() }} />}
    </div>
  )
}

function RepositoryDialog({ repoUrl, hasActiveChat, githubToken, onGithubTokenChange, onClose, onSelect }: Omit<Props, 'disabled'> & { onClose: () => void }) {
  const [draft, setDraft] = useState(repoUrl)
  const [tokenDraft, setTokenDraft] = useState(githubToken)
  const [showTokenInput, setShowTokenInput] = useState(Boolean(githubToken))
  const [submitted, setSubmitted] = useState(false)
  const dialogRef = useRef<HTMLDialogElement>(null)
  const valid = isValidGitHubRepoUrl(draft)
  useEffect(() => {
    const dialog = dialogRef.current
    dialog?.showModal()
    return () => dialog?.close()
  }, [])
  return (
    <dialog ref={dialogRef} className="rename-dialog repository-dialog" aria-labelledby="repository-heading"
      onCancel={(event) => { event.preventDefault(); onClose() }}
      onClick={(event) => { if (event.target === event.currentTarget) onClose() }}>
      <form onSubmit={(event) => {
        event.preventDefault()
        setSubmitted(true)
        if (valid) {
          onGithubTokenChange(tokenDraft.trim())
          onSelect(draft.trim())
        }
      }} noValidate>
        <h2 id="repository-heading">Choose your repository</h2>
        <p>Add a GitHub URL to give your conversation a home.</p>
        <label htmlFor="repository-url">Repository URL</label>
        <input id="repository-url" type="url" autoFocus autoComplete="url" spellCheck={false}
          placeholder="https://github.com/owner/repository" value={draft}
          onChange={(event) => setDraft(event.target.value)} aria-invalid={submitted && !valid}
          aria-describedby={submitted && !valid ? 'repository-error' : 'repository-help'} />
        {submitted && !valid && <p id="repository-error" className="rename-dialog__error" role="alert">Enter a valid GitHub repository URL.</p>}
        <button className="private-repository-toggle" type="button" onClick={() => {
          if (showTokenInput) setTokenDraft('')
          setShowTokenInput((shown) => !shown)
        }}>
          {showTokenInput ? 'Remove private repository token' : 'Private repository? Add a GitHub token'}
        </button>
        {showTokenInput && <>
          <label htmlFor="github-token">GitHub personal access token</label>
          <input id="github-token" type="password" autoComplete="off" spellCheck={false}
            value={tokenDraft} onChange={(event) => setTokenDraft(event.target.value)}
            placeholder="Fine-grained token with repository access" />
          <p className="repository-token-note">Used only for this browser session and request. It is never saved in a chat or database.</p>
        </>}
        <p id="repository-help">{hasActiveChat ? 'Choosing a different repository starts a new chat. Your current chat stays saved.' : 'Your questions will stay linked to this repository.'}</p>
        <div className="rename-dialog__actions">
          <button type="button" onClick={onClose}>Cancel</button>
          <button className="rename-dialog__save" type="submit">{hasActiveChat ? 'Use repository' : 'Continue'}</button>
        </div>
      </form>
    </dialog>
  )
}
