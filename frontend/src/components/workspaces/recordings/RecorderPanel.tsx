import React, { useRef, useState } from 'react'
import { LoaderCircle, Mic, Square, Upload } from 'lucide-react'
import {
  cancelRecording,
  sendFile,
  startRecording,
  stopRecording,
  useRecorder,
} from '../../../lib/recorder'
import { clock } from '../../../lib/time'
import { SpeakerCount } from './SpeakerCount'

interface Props {
  maxMinutes: number
  maxBytes: number
  onError: (message: string) => void
}

const AUDIO_TYPES = 'audio/*,video/mp4,video/webm,.m4a,.mp3,.wav,.ogg,.opus,.flac,.amr,.aac,.webm'

const nameForNow = () =>
  `Ghi âm ${new Date().toLocaleString('vi-VN', { hour: '2-digit', minute: '2-digit', day: '2-digit', month: '2-digit' })}`

/** Start a live recording or pick a file, and follow it until it is handed over. */
export const RecorderPanel: React.FC<Props> = ({ maxMinutes, maxBytes, onError }) => {
  const recorder = useRecorder()
  const [speakers, setSpeakers] = useState(0)
  const [title, setTitle] = useState('')
  const [confirming, setConfirming] = useState(false)
  const fileInput = useRef<HTMLInputElement>(null)
  const canRecord = Boolean(navigator.mediaDevices) && typeof MediaRecorder !== 'undefined'

  const start = async () => {
    setConfirming(false)
    await startRecording(title.trim() || nameForNow(), speakers, maxMinutes)
    setTitle('')
  }

  const pickFile = async (file: File | undefined) => {
    if (!file) return
    if (file.size > maxBytes) {
      onError(`Tệp quá lớn, tối đa ${Math.floor(maxBytes / 1_000_000)} MB.`)
      return
    }
    const name = title.trim() || file.name.replace(/\.[^.]+$/, '').trim() || nameForNow()
    await sendFile(file, name.slice(0, 200), speakers)
    setTitle('')
  }

  if (recorder.phase === 'recording') {
    return (
      <div className="rec-panel rec-panel--live">
        <div className="rec-live">
          <span className="rec-dot" />
          <span className="rec-live__time">{clock(recorder.seconds)}</span>
          <span className="rec-muted">/ {maxMinutes} phút</span>
        </div>
        <p className="rec-muted">
          {recorder.offline
            ? 'Mất kết nối máy chủ. Vẫn đang ghi và sẽ gửi lại khi có mạng, đừng đóng tab.'
            : 'Âm thanh được lưu dần lên máy chủ. Bạn có thể sang trang khác trong lúc ghi.'}
        </p>
        <button type="button" className="rec-primary rec-primary--stop" onClick={stopRecording}>
          <Square size={13} /> Dừng và chép lời
        </button>
        {confirming ? (
          <div className="rec-confirm">
            <span>Bỏ hẳn đoạn đang ghi?</span>
            <button type="button" className="rec-link rec-link--danger" onClick={cancelRecording}>
              Bỏ
            </button>
            <button type="button" className="rec-link" onClick={() => setConfirming(false)}>
              Ghi tiếp
            </button>
          </div>
        ) : (
          <button type="button" className="rec-link" onClick={() => setConfirming(true)}>
            Bỏ đoạn ghi này
          </button>
        )}
      </div>
    )
  }

  if (recorder.phase === 'sending') {
    return (
      <div className="rec-panel" role="status">
        <div className="rec-live">
          <LoaderCircle size={16} className="spin-anim" />
          {recorder.offline ? 'Mất kết nối, đang thử lại…' : `Đang gửi lên máy chủ ${recorder.percent}%`}
        </div>
        <div className="rec-bar">
          <span style={{ width: `${recorder.percent}%` }} />
        </div>
      </div>
    )
  }

  return (
    <div className="rec-panel">
      <label className="rec-label" htmlFor="rec-title">
        Tên bản ghi
      </label>
      <input
        id="rec-title"
        className="rec-input"
        value={title}
        maxLength={200}
        placeholder="Ví dụ: Họp giao ban thứ hai"
        onChange={(e) => setTitle(e.target.value)}
      />
      <label className="rec-label" htmlFor="rec-speakers">
        Số người nói
      </label>
      <SpeakerCount id="rec-speakers" value={speakers} onChange={setSpeakers} />
      <button type="button" className="rec-primary" onClick={start} disabled={!canRecord}>
        <Mic size={15} /> Bắt đầu ghi
      </button>
      <button type="button" className="rec-secondary" onClick={() => fileInput.current?.click()}>
        <Upload size={14} /> Tải file ghi âm lên
      </button>
      <input
        ref={fileInput}
        type="file"
        accept={AUDIO_TYPES}
        hidden
        onChange={(e) => {
          void pickFile(e.target.files?.[0])
          e.target.value = ''
        }}
      />
      <p className="rec-muted">
        {canRecord
          ? `Tối đa ${maxMinutes} phút. Micro chỉ thu tiếng quanh máy; họp online đeo tai nghe thì nên tải file lên.`
          : 'Trình duyệt chỉ cho ghi âm khi mở trang bằng localhost hoặc HTTPS. Bạn vẫn tải file lên được.'}
      </p>
    </div>
  )
}
