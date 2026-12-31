import React, { useState } from 'react'
import { Check, Merge, Pencil, X } from 'lucide-react'
import { Hint } from '../../ui/Hint'
import type { RecordingDetail } from '../../../types/api'
import { clock } from '../../../lib/time'

interface Props {
  recording: RecordingDetail
  disabled: boolean
  onRename: (speaker: number, name: string) => Promise<void>
  onMerge: (source: number, into: number) => Promise<void>
}

/** The people of a recording: how long each speaks, their name, and "these two are the same". */
export const Speakers: React.FC<Props> = ({ recording, disabled, onRename, onMerge }) => {
  const [editing, setEditing] = useState<{ speaker: number; mode: 'name' | 'merge' } | null>(null)
  const [name, setName] = useState('')
  const people = Object.entries(recording.speakers).map(([key, label]) => ({
    speaker: Number(key),
    label,
    seconds: recording.turns
      .filter((turn) => turn.speaker === Number(key))
      .reduce((total, turn) => total + turn.end - turn.start, 0),
  }))

  const saveName = async (speaker: number) => {
    setEditing(null)
    await onRename(speaker, name.trim())
  }

  return (
    <ul className="rec-people">
      {people.map(({ speaker, label, seconds }) => {
        const mode = editing?.speaker === speaker ? editing.mode : null
        return (
          <li key={speaker} className="rec-person" data-speaker={speaker % 8}>
            <span className="rec-person__mark" />
            {mode === 'name' ? (
              <form
                className="rec-person__form"
                onSubmit={(e) => {
                  e.preventDefault()
                  void saveName(speaker)
                }}
              >
                <input
                  className="rec-input"
                  value={name}
                  maxLength={60}
                  autoFocus
                  aria-label={`Tên của ${label}`}
                  onChange={(e) => setName(e.target.value)}
                  onKeyDown={(e) => e.key === 'Escape' && setEditing(null)}
                />
                <button type="submit" className="rec-icon" aria-label="Lưu tên">
                  <Check size={14} />
                </button>
                <button type="button" className="rec-icon" aria-label="Thôi" onClick={() => setEditing(null)}>
                  <X size={14} />
                </button>
              </form>
            ) : mode === 'merge' ? (
              <span className="rec-person__form">
                <select
                  className="rec-select"
                  autoFocus
                  defaultValue=""
                  aria-label={`Gộp ${label} vào`}
                  onChange={(e) => {
                    setEditing(null)
                    void onMerge(speaker, Number(e.target.value))
                  }}
                >
                  <option value="" disabled>
                    {label} là cùng một người với…
                  </option>
                  {people
                    .filter((other) => other.speaker !== speaker)
                    .map((other) => (
                      <option key={other.speaker} value={other.speaker}>
                        {other.label}
                      </option>
                    ))}
                </select>
                <button type="button" className="rec-icon" aria-label="Thôi" onClick={() => setEditing(null)}>
                  <X size={14} />
                </button>
              </span>
            ) : (
              <>
                <span className="rec-person__name">{label}</span>
                <span className="rec-muted">{clock(seconds)}</span>
                <Hint label="Đổi tên">
                  <button
                    type="button"
                    className="rec-icon"
                    disabled={disabled}
                    aria-label={`Đổi tên ${label}`}
                    onClick={() => {
                      setName(/^Người \d+$/.test(label) ? '' : label)
                      setEditing({ speaker, mode: 'name' })
                    }}
                  >
                    <Pencil size={13} />
                  </button>
                </Hint>
                {people.length > 1 && (
                  <Hint label="Gộp với người khác">
                    <button
                      type="button"
                      className="rec-icon"
                      disabled={disabled}
                      aria-label={`Gộp ${label} với người khác`}
                      onClick={() => setEditing({ speaker, mode: 'merge' })}
                    >
                      <Merge size={13} />
                    </button>
                  </Hint>
                )}
              </>
            )}
          </li>
        )
      })}
    </ul>
  )
}
