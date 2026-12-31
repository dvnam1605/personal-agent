import React, { useState } from 'react'
import { Play } from 'lucide-react'
import type { RecordingDetail } from '../../../types/api'
import { clock } from '../../../lib/time'

interface Props {
  recording: RecordingDetail
  disabled: boolean
  /** Second being played, to highlight its turn; null when nothing plays. */
  playing: number | null
  onPlay: ((second: number) => void) | null
  onEdit: (index: number, changes: { text?: string; speaker?: number }) => Promise<void>
}

/** What was said, turn by turn: play it, correct the words, or give it to another person. */
export const Conversation: React.FC<Props> = ({ recording, disabled, playing, onPlay, onEdit }) => {
  const [editing, setEditing] = useState<number | null>(null)
  const [text, setText] = useState('')
  const people = Object.entries(recording.speakers)
  const unused = Math.max(-1, ...people.map(([key]) => Number(key))) + 1

  const save = async (index: number) => {
    setEditing(null)
    const cleaned = text.trim()
    if (cleaned && cleaned !== recording.turns[index].text) await onEdit(index, { text: cleaned })
  }

  return (
    <ol className="rec-turns">
      {recording.turns.map((turn, index) => {
        const active = playing !== null && playing >= turn.start && playing < turn.end
        return (
          <li
            key={index}
            className={`rec-turn ${active ? 'rec-turn--active' : ''}`}
            data-speaker={turn.speaker % 8}
          >
            <div className="rec-turn__head">
              <select
                className="rec-turn__who"
                value={turn.speaker}
                disabled={disabled}
                aria-label="Người nói câu này"
                onChange={(e) => void onEdit(index, { speaker: Number(e.target.value) })}
              >
                {people.map(([key, label]) => (
                  <option key={key} value={key}>
                    {label}
                  </option>
                ))}
                <option value={unused}>Người khác…</option>
              </select>
              <button
                type="button"
                className="rec-turn__time"
                disabled={!onPlay}
                aria-label={`Nghe từ ${clock(turn.start)}`}
                onClick={() => onPlay?.(turn.start)}
              >
                {onPlay && <Play size={10} />} {clock(turn.start)}
              </button>
            </div>
            {editing === index ? (
              <textarea
                className="rec-input rec-turn__edit"
                value={text}
                autoFocus
                rows={Math.min(8, Math.ceil(text.length / 90) + 1)}
                aria-label="Sửa lời thoại"
                onChange={(e) => setText(e.target.value)}
                onBlur={() => void save(index)}
                onKeyDown={(e) => {
                  if (e.key === 'Escape') setEditing(null)
                  if (e.key === 'Enter' && !e.shiftKey) {
                    e.preventDefault()
                    e.currentTarget.blur()
                  }
                }}
              />
            ) : (
              <button
                type="button"
                className="rec-turn__text"
                disabled={disabled}
                title="Bấm để sửa"
                onClick={() => {
                  setText(turn.text)
                  setEditing(index)
                }}
              >
                {turn.text}
              </button>
            )}
          </li>
        )
      })}
    </ol>
  )
}
