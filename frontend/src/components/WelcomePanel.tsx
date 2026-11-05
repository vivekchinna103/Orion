type WelcomePanelProps = {
  onSuggestionSelect: (question: string) => void
}

const suggestions = [
  {
    label: 'Pull requests',
    question: 'Summarize the latest pull request and its key code changes.',
  },
  {
    label: 'Codebase',
    question: 'How is authentication implemented in this repository?',
  },
  {
    label: 'History',
    question: 'What changed in the most recent commits?',
  },
]

function WelcomePanel() {
  return (
    <div className="welcome-panel">
      <span className="eyebrow">YOUR REPOSITORY INTELLIGENCE SPACE</span>
      <h1>
        What would <span>you like to explore?</span>
      </h1>
      <p className="welcome-panel__description">
        Explore pull requests, trace changes, and understand the story behind your repository.
      </p>
    </div>
  )
}

export function WelcomeSuggestions({ onSuggestionSelect }: WelcomePanelProps) {
  return (
      <div className="suggestion-list" aria-label="Example questions">
        {suggestions.map(({ label, question }) => (
          <button
            className="suggestion-card"
            key={label}
            type="button"
            onClick={() => onSuggestionSelect(question)}
          >
            <span className="suggestion-card__label">{label}</span>
            <span className="suggestion-card__question">{question}</span>
            <span className="suggestion-card__arrow" aria-hidden="true">↗</span>
          </button>
        ))}
      </div>
  )
}

export default WelcomePanel
