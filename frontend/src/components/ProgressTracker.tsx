import { useEffect, useState } from 'react'

import type { RunProgress, RunProgressEvent } from '../api/chatType'

const agentLabels: Record<string, string> = {
  repository_analyst: 'Examining repository',
  code_changes_analyst: 'Reviewing code changes',
  issue_investigator: 'Investigating issues',
  implementation_planner: 'Developing a plan',
}

const stageLabels: Record<Exclude<RunProgressEvent['stage'], 'agent'>, string> = {
  preparing: 'Preparing response',
  context: 'Checking conversation context',
  planning: 'Understanding request',
  finalizing: 'Preparing answer',
}

function eventLabel(event: RunProgressEvent): string {
  if (event.stage !== 'agent') return stageLabels[event.stage]
  return event.agent_name ? agentLabels[event.agent_name] ?? 'Investigating request' : 'Investigating request'
}

function ElapsedTime() {
  const [seconds, setSeconds] = useState(0)

  useEffect(() => {
    const startedAt = Date.now()
    const timer = window.setInterval(() => {
      setSeconds(Math.floor((Date.now() - startedAt) / 1000))
    }, 1000)
    return () => window.clearInterval(timer)
  }, [])

  return <span className="progress-elapsed" aria-hidden="true">{seconds}s elapsed</span>
}

export default function ProgressTracker({ progress, fallback }: {
  progress: RunProgress | null
  fallback: string
}) {
  if (!progress || progress.events.length === 0) {
    return (
      <div className="progress-status">
        <span>{fallback}</span>
        <ElapsedTime />
      </div>
    )
  }

  // A task gets one row even though the backend records start and finish separately.
  const latest = new Map<string, RunProgressEvent>()
  for (const event of progress.events) {
    const key = event.stage === 'agent' ? `${event.stage}:${event.task_id}` : event.stage
    latest.set(key, event)
  }

  return (
    <div className="progress-status">
      <ol className="progress-tracker" aria-label="Answer progress">
        {[...latest.values()].map((event) => {
          const status = progress.status === 'failed' && event.status === 'running'
            ? 'failed' : event.status
          const marker = status === 'completed' ? '✓' : status === 'failed' ? '!' : status === 'blocked' ? '–' : '·'
          return (
            <li className={`progress-tracker__item progress-tracker__item--${status}`}
              key={event.stage === 'agent' ? `${event.stage}:${event.task_id}` : event.stage}>
              <span className="progress-tracker__marker" aria-hidden="true">{marker}</span>
              <span>{eventLabel(event)}</span>
              <span className="sr-only">{status}</span>
            </li>
          )
        })}
      </ol>
      <ElapsedTime />
    </div>
  )
}
