import { useEffect, useRef, useState } from 'react'
import { renameChat, type ChatSummary } from '../api/chatType'

type RenameChatDialogProps = {
  chat: ChatSummary
  onSaved: (chat: ChatSummary) => void
  onClose: () => void
}

function RenameChatDialog({ chat, onSaved, onClose }: RenameChatDialogProps) {
  const [title, setTitle] = useState(chat.title?.trim() || new URL(chat.repository_url).pathname.slice(1))
  const [isSaving, setIsSaving] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const dialogRef = useRef<HTMLDialogElement>(null)
  const inputRef = useRef<HTMLInputElement>(null)
  const savingRef = useRef(false)

  useEffect(() => {
    const dialog = dialogRef.current
    dialog?.showModal()
    inputRef.current?.select()
    return () => dialog?.close()
  }, [])

  async function handleSave() {
    const name = title.trim()
    if (!name || savingRef.current) return
    savingRef.current = true
    setIsSaving(true)
    setError(null)
    try {
      const updated = await renameChat(chat.id, name)
      onSaved(updated)
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : 'Could not rename this chat. Please try again.')
    } finally {
      savingRef.current = false
      setIsSaving(false)
    }
  }

  return (
    <dialog
      ref={dialogRef}
      className="rename-dialog"
      aria-labelledby="rename-chat-heading"
      onCancel={(event) => {
        event.preventDefault()
        if (!savingRef.current) onClose()
      }}
      onClick={(event) => {
        if (event.target === event.currentTarget && !savingRef.current) onClose()
      }}
    >
      <form onSubmit={(event) => { event.preventDefault(); void handleSave() }}>
        <h2 id="rename-chat-heading">Rename chat</h2>
        <p>Give this conversation a name that is easy to find.</p>
        <label htmlFor="chat-title">Chat name</label>
        <input
          ref={inputRef}
          id="chat-title"
          value={title}
          onChange={(event) => setTitle(event.target.value)}
          maxLength={160}
          disabled={isSaving}
          autoComplete="off"
          required
          aria-describedby={error ? 'rename-chat-error' : undefined}
        />
        {error && <p id="rename-chat-error" className="rename-dialog__error" role="alert">{error}</p>}
        <div className="rename-dialog__actions">
          <button type="button" onClick={onClose} disabled={isSaving}>Cancel</button>
          <button className="rename-dialog__save" type="submit" disabled={isSaving || !title.trim()}>
            {isSaving ? 'Saving…' : 'Save name'}
          </button>
        </div>
      </form>
    </dialog>
  )
}

export default RenameChatDialog
