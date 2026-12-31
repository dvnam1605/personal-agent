import React from 'react'

interface Props {
  id: string
  value: number
  disabled?: boolean
  onChange: (speakers: number) => void
}

/** How many people speak; "Tự nhận" lets the server find out. */
export const SpeakerCount: React.FC<Props> = ({ id, value, disabled, onChange }) => (
  <select
    id={id}
    className="rec-select"
    value={value}
    disabled={disabled}
    onChange={(e) => onChange(Number(e.target.value))}
  >
    <option value={0}>Tự nhận</option>
    {[1, 2, 3, 4, 5, 6, 7, 8].map((n) => (
      <option key={n} value={n}>
        {n} người
      </option>
    ))}
  </select>
)
