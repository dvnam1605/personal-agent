import React, { useCallback, useEffect, useRef, useState } from 'react'
import { AlertCircle, LoaderCircle, Trash2, Users } from 'lucide-react'
import { apiClient } from '../../../api/client'
import type { RecordingDetail, RecordingReportKind } from '../../../types/api'
import { clock } from '../../../lib/time'
import { Conversation } from './Conversation'
import { SpeakerCount } from './SpeakerCount'
import { Speakers } from './Speakers'
import { SummaryPanel } from './SummaryPanel'

const POLL_MS = 2000

interface Props {
  id: string
  onError: (message: string) => void
  onChanged: () => void
  onDeleted: () => void
  onOpenDocument: (documentId: string) => void
}

const isWorking = (status: string) => status === 'queued' || status === 'processing'

/** Local date and time as a datetime-local input wants it. */
const localInput = (iso: string) => {
  const date = new Date(iso)
  return new Date(date.getTime() - date.getTimezoneOffset() * 60_000).toISOString().slice(0, 16)
}

/** One recording: progress while it is transcribed, then summary, reports and conversation. */
export const RecordingView: React.FC<Props> = ({ id, onError, onChanged, onDeleted, onOpenDocument }) => {
  const [recording, setRecording] = useState<RecordingDetail | null>(null)
  const [busy, setBusy] = useState<'summary' | 'report' | 'edit' | null>(null)
  const [asking, setAsking] = useState<'delete' | 'again' | null>(null)
  const [speakers, setSpeakers] = useState(0)
  const [audioUrl, setAudioUrl] = useState<string | null>(null)
  const [playing, setPlaying] = useState<number | null>(null)
  const player = useRef<HTMLAudioElement>(null)
  const mounted = useRef(true)

  const fail = useCallback(
    (error: unknown, fallback: string) => onError(error instanceof Error ? error.message : fallback),
    [onError]
  )

  useEffect(() => {
    mounted.current = true
    return () => {
      mounted.current = false
    }
  }, [])

  const status = recording?.status
  useEffect(() => {
    if (status && !isWorking(status)) return
    let timer: ReturnType<typeof setTimeout> | undefined
    let active = true
    const load = async () => {
      try {
        const next = await apiClient.getRecording(id)
        if (!active) return
        setRecording(next)
        if (!isWorking(next.status)) return onChanged()
      } catch (error) {
        if (!active) return
        if ((error as { status?: number }).status === 404) return fail(error, 'Không mở được bản ghi.')
      }
      timer = setTimeout(load, POLL_MS)
    }
    void load()
    return () => {
      active = false
      clearTimeout(timer)
    }
  }, [id, status, fail, onChanged])

  const hasAudio = Boolean(recording?.has_audio) && status === 'done'
  useEffect(() => {
    if (!hasAudio) return
    let url: string | null = null
    let active = true
    apiClient
      .fetchRecordingAudio(id)
      .then((fetched) => {
        if (!active) return URL.revokeObjectURL(fetched)
        url = fetched
        setAudioUrl(fetched)
      })
      .catch(() => {})
    return () => {
      active = false
      setAudioUrl(null)
      if (url) URL.revokeObjectURL(url)
    }
  }, [id, hasAudio])

  if (!recording) {
    return (
      <div className="workspace-loading-state">
        <LoaderCircle size={20} className="spin-anim text-primary" />
        <span>Đang mở bản ghi…</span>
      </div>
    )
  }

  /** Run one change; the server's answer replaces what is shown. */
  const change = async (
    kind: 'summary' | 'edit',
    request: () => Promise<RecordingDetail>,
    fallback: string
  ) => {
    setBusy(kind)
    try {
      const next = await request()
      if (mounted.current) setRecording(next)
      onChanged()
    } catch (error) {
      fail(error, fallback)
    } finally {
      if (mounted.current) setBusy(null)
    }
  }
  const edit = (request: () => Promise<RecordingDetail>) =>
    change('edit', request, 'Không lưu được thay đổi.')

  const report = async (kind: RecordingReportKind, wishes: string) => {
    setBusy('report')
    try {
      onOpenDocument((await apiClient.writeRecordingReport(id, kind, wishes)).document_id)
    } catch (error) {
      fail(error, 'Không viết được báo cáo.')
    } finally {
      if (mounted.current) setBusy(null)
    }
  }

  const remove = async () => {
    try {
      await apiClient.deleteRecording(id)
      onDeleted()
    } catch (error) {
      fail(error, 'Không xóa được bản ghi.')
    }
  }

  const process = () => {
    setAsking(null)
    void edit(() => apiClient.processRecording(id, speakers))
  }

  const play = (second: number) => {
    if (!player.current) return
    player.current.currentTime = second
    void player.current.play()
  }

  const done = status === 'done'
  const people = Object.keys(recording.speakers).length
  const fewer = recording.speakers_wanted > people

  return (
    <div className="rec-view">
      <header className="rec-view__head">
        <div className="rec-view__title">
          <input
            key={recording.title}
            className="rec-input rec-input--title"
            defaultValue={recording.title}
            maxLength={200}
            aria-label="Tên bản ghi"
            onKeyDown={(e) => e.key === 'Enter' && e.currentTarget.blur()}
            onBlur={(e) => {
              const title = e.target.value.trim()
              if (!title) e.target.value = recording.title
              else if (title !== recording.title) void edit(() => apiClient.updateRecording(id, { title }))
            }}
          />
          <div className="rec-view__facts">
            <input
              key={recording.recorded_at}
              type="datetime-local"
              className="rec-date"
              defaultValue={localInput(recording.recorded_at)}
              aria-label="Thời gian ghi"
              onBlur={(e) => {
                const value = e.target.value
                if (value && value !== localInput(recording.recorded_at)) {
                  void edit(() =>
                    apiClient.updateRecording(id, { recorded_at: new Date(value).toISOString() })
                  )
                }
              }}
            />
            {recording.seconds !== null && <span className="rec-muted">{clock(recording.seconds)}</span>}
          </div>
        </div>
        <div className="rec-view__actions">
          {done && recording.can_process && (
            <button type="button" className="rec-link" onClick={() => setAsking('again')} disabled={busy !== null}>
              <Users size={14} /> Tách lại
            </button>
          )}
          <button type="button" className="rec-link rec-link--danger" onClick={() => setAsking('delete')}>
            <Trash2 size={14} /> Xóa
          </button>
        </div>
      </header>

      {asking === 'delete' && (
        <div className="rec-confirm rec-confirm--box" role="alert">
          <span>Xóa hẳn âm thanh, lời thoại và bản tóm tắt? Báo cáo đã tạo vẫn còn.</span>
          <button type="button" className="rec-link rec-link--danger" onClick={remove}>
            Xóa hẳn
          </button>
          <button type="button" className="rec-link" onClick={() => setAsking(null)}>
            Thôi
          </button>
        </div>
      )}

      {asking === 'again' && (
        <div className="rec-confirm rec-confirm--box" role="alert">
          <span>Chép và tách người lại từ đầu. Các chỗ bạn đã sửa sẽ mất.</span>
          <SpeakerCount id="rec-again" value={speakers} onChange={setSpeakers} />
          <button type="button" className="rec-link" onClick={process}>
            Làm lại
          </button>
          <button type="button" className="rec-link" onClick={() => setAsking(null)}>
            Thôi
          </button>
        </div>
      )}

      {status && isWorking(status) && (
        <div className="rec-card" role="status">
          <div className="rec-live">
            <LoaderCircle size={16} className="spin-anim" />
            {status === 'queued' ? 'Đang chờ tới lượt' : `${recording.step || 'Đang xử lý'}…`}
          </div>
          <div className="rec-bar">
            <span style={{ width: `${recording.percent}%` }} />
          </div>
          <p className="rec-muted">Bạn có thể làm việc khác, xong sẽ có thông báo.</p>
        </div>
      )}

      {(status === 'failed' || status === 'uploading') && (
        <div className="rec-card">
          <div className="rec-live">
            <AlertCircle size={16} className="text-danger" />
            {recording.error || 'Bản ghi chưa gửi xong, có thể do tab bị đóng giữa chừng.'}
          </div>
          {recording.can_process && (
            <div className="rec-confirm">
              <SpeakerCount id="rec-retry" value={speakers} onChange={setSpeakers} />
              <button type="button" className="rec-link" onClick={process} disabled={busy !== null}>
                {status === 'failed' ? 'Thử lại' : 'Chép phần đã ghi'}
              </button>
            </div>
          )}
        </div>
      )}

      {done && (
        <>
          <SummaryPanel
            recording={recording}
            busy={busy === 'edit' ? null : busy}
            onSummarise={() =>
              void change('summary', () => apiClient.summariseRecording(id), 'Không tóm tắt được.')
            }
            onReport={report}
          />
          <section className="rec-card">
            <header className="rec-card__head">
              <h3>Lời thoại</h3>
              <span className="rec-muted">Bấm vào câu để sửa, bấm giờ để nghe</span>
            </header>
            {recording.error && (
              <p className="rec-note">Lần chép lại vừa rồi không thành: {recording.error}</p>
            )}
            {!recording.separated && (
              <p className="rec-note">Chưa tách được người nói trong bản ghi này.</p>
            )}
            {recording.separated && fewer && (
              <p className="rec-note">
                Bạn chọn {recording.speakers_wanted} người nhưng chỉ nghe ra {people} giọng khác nhau.
              </p>
            )}
            {audioUrl ? (
              <audio
                ref={player}
                className="rec-player"
                src={audioUrl}
                controls
                onTimeUpdate={(e) => setPlaying(e.currentTarget.currentTime)}
                onEnded={() => setPlaying(null)}
              />
            ) : (
              !recording.has_audio && (
                <p className="rec-muted">Âm thanh đã được xóa, lời thoại vẫn giữ.</p>
              )
            )}
            <Speakers
              recording={recording}
              disabled={busy !== null}
              onRename={(speaker, name) =>
                edit(() => apiClient.updateRecording(id, { names: { [speaker]: name } }))
              }
              onMerge={(source, into) =>
                edit(() => apiClient.mergeRecordingSpeakers(id, source, into))
              }
            />
            <Conversation
              recording={recording}
              disabled={busy !== null}
              playing={playing}
              onPlay={audioUrl ? play : null}
              onEdit={(index, changes) =>
                edit(() => apiClient.updateRecordingTurn(id, index, changes))
              }
            />
          </section>
        </>
      )}
    </div>
  )
}
