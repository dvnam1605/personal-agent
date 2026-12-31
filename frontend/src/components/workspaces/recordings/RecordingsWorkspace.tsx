import React, { useCallback, useEffect, useState } from 'react'
import { AudioLines } from 'lucide-react'
import { apiClient } from '../../../api/client'
import type { RecordingList, RecordingSummary } from '../../../types/api'
import { useRecorder } from '../../../lib/recorder'
import { clock } from '../../../lib/time'
import { useToast } from '../../ui/toastContext'
import { RecorderPanel } from './RecorderPanel'
import { RecordingView } from './RecordingView'
import '../Workspaces.css'
import './RecordingsWorkspace.css'

const POLL_MS = 3000

const statusText = (item: RecordingSummary) =>
  ({
    uploading: 'Chưa gửi xong',
    queued: 'Đang chờ',
    processing: `Đang chép ${item.percent}%`,
    done: item.seconds === null ? '' : clock(item.seconds),
    failed: 'Lỗi',
  })[item.status]

interface Props {
  selectedId: string | null
  onSelect: (id: string | null) => void
  onOpenDocument: (documentId: string) => void
}

/** Recordings workspace: record or upload, then read the conversation, its summary and reports. */
export const RecordingsWorkspace: React.FC<Props> = ({ selectedId, onSelect, onOpenDocument }) => {
  const { showToast } = useToast()
  const [list, setList] = useState<RecordingList | null>(null)
  const [error, setError] = useState<string | null>(null)
  const recorder = useRecorder()

  const [reloadKey, setReloadKey] = useState(0)
  const refresh = useCallback(() => setReloadKey((key) => key + 1), [])
  const showError = useCallback((message: string) => showToast(message, 'error'), [showToast])

  useEffect(() => {
    let active = true
    apiClient
      .listRecordings()
      .then((loaded) => {
        if (!active) return
        setList(loaded)
        setError(null)
      })
      .catch((err: Error) => active && setError(err.message))
    return () => {
      active = false
    }
  }, [reloadKey, recorder.phase])

  // Only a recording handed over while this page is open is opened by itself.
  const [seenId, setSeenId] = useState(recorder.finishedId)
  if (recorder.finishedId !== seenId) {
    setSeenId(recorder.finishedId)
    onSelect(recorder.finishedId)
  }

  useEffect(() => {
    if (recorder.error) showError(recorder.error)
  }, [recorder.error, showError])

  const waiting = list?.items.some((item) => item.status === 'queued' || item.status === 'processing')
  useEffect(() => {
    if (!waiting) return
    const timer = setInterval(refresh, POLL_MS)
    return () => clearInterval(timer)
  }, [waiting, refresh])

  return (
    <div className="workspace-container recordings-workspace">
      <aside className="rec-sidebar">
        {list?.available && (
          <RecorderPanel maxMinutes={list.max_minutes} maxBytes={list.max_bytes} onError={showError} />
        )}
        {list && !list.available && (
          <p className="rec-note">
            Máy chủ chưa có model ghi âm. Chạy <code>scripts/fetch_speech_models.py</code> rồi mở lại
            trang.
          </p>
        )}
        <div className="rec-list">
          <h3 className="rec-label">Bản ghi của bạn</h3>
          {error && <p className="rec-note">{error}</p>}
          {list?.items.length === 0 && <p className="rec-muted">Chưa có bản ghi nào.</p>}
          {list?.items.map((item) => (
            <button
              key={item.id}
              type="button"
              className={`rec-item ${selectedId === item.id ? 'rec-item--active' : ''}`}
              aria-current={selectedId === item.id}
              onClick={() => onSelect(item.id)}
            >
              <span className="rec-item__title">{item.title}</span>
              <span className="rec-item__facts">
                <span>
                  {new Date(item.recorded_at).toLocaleDateString('vi-VN', {
                    day: '2-digit',
                    month: '2-digit',
                  })}
                </span>
                <span className={item.status === 'failed' ? 'text-danger' : ''}>{statusText(item)}</span>
              </span>
            </button>
          ))}
          {list && list.items.length > 0 && (
            <p className="rec-muted">
              Âm thanh tự xóa sau {list.audio_retention_days} ngày, lời thoại giữ lại.
            </p>
          )}
        </div>
      </aside>

      <section className="rec-main workspace-content-scroll">
        {selectedId ? (
          <RecordingView
            key={selectedId}
            id={selectedId}
            onError={showError}
            onChanged={refresh}
            onDeleted={() => {
              onSelect(null)
              refresh()
            }}
            onOpenDocument={onOpenDocument}
          />
        ) : (
          <div className="workspace-empty-state">
            <div className="empty-icon-wrap">
              <AudioLines size={32} />
            </div>
            <h3>Ghi âm, tóm tắt và báo cáo</h3>
            <p>
              Ghi cuộc họp hoặc tải file lên. Trợ lý chép lời theo từng người nói, tóm tắt, rồi viết biên
              bản hoặc báo cáo Word. Âm thanh được xử lý ngay trên máy này; chỉ lời thoại dạng chữ được gửi
              tới model AI.
            </p>
          </div>
        )}
      </section>
    </div>
  )
}
