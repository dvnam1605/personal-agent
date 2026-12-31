import React, { useState } from 'react'
import { FilePlus2, LoaderCircle, RefreshCw } from 'lucide-react'
import type { RecordingDetail, RecordingReportKind } from '../../../types/api'

interface Props {
  recording: RecordingDetail
  busy: 'summary' | 'report' | null
  onSummarise: () => void
  onReport: (kind: RecordingReportKind, wishes: string) => void
}

/** The summary of a recording and the form that turns it into a Word report. */
export const SummaryPanel: React.FC<Props> = ({ recording, busy, onSummarise, onReport }) => {
  const [kind, setKind] = useState<RecordingReportKind>('meeting_minutes')
  const [wishes, setWishes] = useState('')
  const { summary } = recording

  return (
    <div className="rec-columns">
      <section className="rec-card">
        <header className="rec-card__head">
          <h3>Tóm tắt</h3>
          <button type="button" className="rec-link" onClick={onSummarise} disabled={busy !== null}>
            {busy === 'summary' ? <LoaderCircle size={13} className="spin-anim" /> : <RefreshCw size={13} />}
            {summary ? 'Tóm tắt lại' : 'Tóm tắt'}
          </button>
        </header>
        {recording.summary_stale && (
          <p className="rec-note">Lời thoại đã được sửa sau bản tóm tắt này.</p>
        )}
        {summary ? (
          <>
            {summary.summary && <p>{summary.summary}</p>}
            {summary.decisions.length > 0 && (
              <>
                <h4>Quyết định</h4>
                <ul>
                  {summary.decisions.map((item, i) => (
                    <li key={i}>{item}</li>
                  ))}
                </ul>
              </>
            )}
            {summary.action_items.length > 0 && (
              <>
                <h4>Việc cần làm</h4>
                <ul>
                  {summary.action_items.map((item, i) => (
                    <li key={i}>
                      {item.task}
                      {(item.owner || item.due) && (
                        <span className="rec-muted">
                          {' '}
                          ({[item.owner, item.due && `hạn ${item.due}`].filter(Boolean).join(', ')})
                        </span>
                      )}
                    </li>
                  ))}
                </ul>
              </>
            )}
          </>
        ) : (
          <p className="rec-muted">Chưa có bản tóm tắt.</p>
        )}
      </section>

      <section className="rec-card">
        <header className="rec-card__head">
          <h3>Tạo báo cáo Word</h3>
        </header>
        <label className="rec-label" htmlFor="rec-kind">
          Loại
        </label>
        <select
          id="rec-kind"
          className="rec-select"
          value={kind}
          disabled={busy !== null}
          onChange={(e) => setKind(e.target.value as RecordingReportKind)}
        >
          <option value="meeting_minutes">Biên bản họp</option>
          <option value="conversation_report">Báo cáo tổng hợp</option>
        </select>
        <label className="rec-label" htmlFor="rec-wishes">
          Yêu cầu thêm (không bắt buộc)
        </label>
        <input
          id="rec-wishes"
          className="rec-input"
          value={wishes}
          maxLength={500}
          disabled={busy !== null}
          placeholder="Ví dụ: tập trung vào phần ngân sách"
          onChange={(e) => setWishes(e.target.value)}
        />
        <button
          type="button"
          className="rec-primary"
          disabled={busy !== null}
          onClick={() => onReport(kind, wishes)}
        >
          {busy === 'report' ? <LoaderCircle size={14} className="spin-anim" /> : <FilePlus2 size={14} />}
          {busy === 'report' ? 'Đang viết và kiểm tra…' : 'Tạo báo cáo'}
        </button>
        <p className="rec-muted">
          Sửa tên người nói và lời thoại trước để báo cáo ghi đúng ai nói gì.
        </p>
      </section>
    </div>
  )
}
