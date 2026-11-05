import { useRef, useState } from 'react'
import { saveMessageFeedback, type FeedbackRating } from '../api/chatType'

type MessageFeedbackProps = {
  chatId: string
  messageId: string
  rating: FeedbackRating | null
  onRatingChange: (messageId: string, rating: FeedbackRating | null) => void
}

function MessageFeedback({ chatId, messageId, rating, onRatingChange }: MessageFeedbackProps) {
  const [isSaving, setIsSaving] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const savingRef = useRef(false)

  async function handleRating(value: FeedbackRating) {
    if (savingRef.current || rating !== null) return
    savingRef.current = true
    setIsSaving(true)
    setError(null)
    try {
      const saved = await saveMessageFeedback(chatId, messageId, value)
      onRatingChange(messageId, saved.rating)
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : 'Could not save feedback. Please try again.')
    } finally {
      savingRef.current = false
      setIsSaving(false)
    }
  }

  if (rating !== null) {
    return <div className="message-feedback message-feedback__thanks" role="status">Thanks for your feedback</div>
  }

  return (
    <div className="message-feedback">
      <div className="message-feedback__controls" role="group" aria-label="Rate this answer" aria-busy={isSaving}>
        <button className="feedback-button" type="button" aria-label="Helpful answer" aria-pressed="false"
          title="Helpful answer" disabled={isSaving} onClick={() => void handleRating(1)}>
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" aria-hidden="true">
            <path d="M7 10H3v11h4M7 10l5-8a3 3 0 0 1 2 4l-1 4h6a2 2 0 0 1 2 2l-2 7a3 3 0 0 1-3 2H7V10Z" strokeLinejoin="round" />
          </svg>
        </button>
        <button className="feedback-button" type="button" aria-label="Unhelpful answer" aria-pressed="false"
          title="Unhelpful answer" disabled={isSaving} onClick={() => void handleRating(-1)}>
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" aria-hidden="true">
            <path d="M7 14H3V3h4M7 14l5 8a3 3 0 0 0 2-4l-1-4h6a2 2 0 0 0 2-2l-2-7a3 3 0 0 0-3-2H7v11Z" strokeLinejoin="round" />
          </svg>
        </button>
        <span className="message-feedback__status" role="status">{isSaving ? 'Saving feedback…' : ''}</span>
      </div>
      {error && <p className="message-feedback__error" role="alert">{error}</p>}
    </div>
  )
}

export default MessageFeedback
