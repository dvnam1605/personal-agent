import React from 'react'
import { Square } from 'lucide-react'
import { stopRecording, useRecorder } from '../../../lib/recorder'
import { clock } from '../../../lib/time'
import './RecordingsWorkspace.css'

interface Props {
  onOpen: () => void
}

/** Reminder shown on the other pages while a recording is running. */
export const RecordingPill: React.FC<Props> = ({ onOpen }) => {
  const recorder = useRecorder()
  if (recorder.phase !== 'recording') return null
  return (
    <div className="rec-pill" role="status">
      <button type="button" className="rec-pill__open" onClick={onOpen}>
        <span className="rec-dot" /> Đang ghi {clock(recorder.seconds)}
      </button>
      <button type="button" className="rec-pill__stop" onClick={stopRecording}>
        <Square size={11} /> Dừng
      </button>
    </div>
  )
}
