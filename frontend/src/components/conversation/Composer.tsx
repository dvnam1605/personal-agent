import React, { useState, useRef, useEffect, useCallback } from 'react'
import { Check, Send, Sparkles, Command, LoaderCircle, Mic, Square, X } from 'lucide-react'
import { useVoiceInput } from '../../hooks/useVoiceInput'
import { clock } from '../../lib/time'
import { Button } from '../ui/Button'
import { Hint } from '../ui/Hint'
import { useToast } from '../ui/toastContext'
import './Composer.css'

interface ComposerProps {
  onSendMessage: (text: string) => void
  isBusy: boolean
  onStop?: () => void
  placeholder?: string
}

/**
 * The message box under the conversation: auto-growing textarea, Enter to send, and a "/" menu of
 * quick prompts. While a reply is streaming (`isBusy`) sending is locked and, when `onStop` is
 * given, the send button becomes a stop button. The microphone writes what it heard into the box,
 * so a misheard word can be corrected before sending.
 */
export const Composer: React.FC<ComposerProps> = ({
  onSendMessage,
  isBusy,
  onStop,
  placeholder = 'Nhập câu hỏi hoặc yêu cầu (ví dụ: Lịch ngày mai, tóm tắt email...)...',
}) => {
  const [text, setText] = useState('')
  const [showSlashMenu, setShowSlashMenu] = useState(false)
  const textareaRef = useRef<HTMLTextAreaElement>(null)
  const { showToast } = useToast()
  const addHeard = useCallback((heard: string) => {
    setText((current) => (current.trim() ? `${current.trim()} ${heard}` : heard))
    textareaRef.current?.focus()
  }, [])
  const showVoiceError = useCallback((message: string) => showToast(message, 'error'), [showToast])
  const voice = useVoiceInput(addHeard, showVoiceError)

  const slashCommands = [
    { label: '/lich', desc: 'Xem lịch hôm nay & ngày mai', prompt: 'Lịch của tôi hôm nay và ngày mai?' },
    { label: '/mail', desc: 'Đọc email chưa đọc mới nhất', prompt: 'Đọc các email mới nhất trong hộp thư đến' },
    { label: '/hop', desc: 'Chuẩn bị hồ sơ cho cuộc họp kế tiếp', prompt: 'Chuẩn bị cuộc họp tiếp theo' },
    { label: '/tailieu', desc: 'Tra cứu quy chế và văn bản nội bộ', prompt: 'Tài liệu nội bộ nói gì về: ' },
  ]

  useEffect(() => {
    if (textareaRef.current) {
      textareaRef.current.style.height = 'auto'
      textareaRef.current.style.height = `${Math.min(textareaRef.current.scrollHeight, 140)}px`
    }
  }, [text])

  const handleKeyDown = (e: React.KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault()
      handleSend()
    }
  }

  const handleSend = () => {
    if (!text.trim() || isBusy) return
    onSendMessage(text.trim())
    setText('')
    setShowSlashMenu(false)
    if (textareaRef.current) {
      textareaRef.current.style.height = 'auto'
    }
  }

  const handleTextChange = (e: React.ChangeEvent<HTMLTextAreaElement>) => {
    const val = e.target.value
    setText(val)
    if (val.startsWith('/') && val.length <= 8) {
      setShowSlashMenu(true)
    } else {
      setShowSlashMenu(false)
    }
  }

  const handleSelectSlash = (prompt: string) => {
    setText(prompt)
    setShowSlashMenu(false)
    textareaRef.current?.focus()
  }

  return (
    <div className="composer-wrapper">
      {showSlashMenu && (
        <div className="slash-menu animate-slide-in">
          <div className="slash-menu__header">
            <Command size={13} />
            <span>Lệnh thao tác nhanh</span>
          </div>
          {slashCommands.map((cmd) => (
            <button
              key={cmd.label}
              className="slash-menu-item"
              onClick={() => handleSelectSlash(cmd.prompt)}
            >
              <span className="slash-menu-item__label">{cmd.label}</span>
              <span className="slash-menu-item__desc">{cmd.desc}</span>
            </button>
          ))}
        </div>
      )}

      <div className={`composer-box ${text.trim() ? 'composer-box--active' : ''}`}>
        <textarea
          ref={textareaRef}
          className="composer-textarea"
          placeholder={placeholder}
          value={text}
          onChange={handleTextChange}
          onKeyDown={handleKeyDown}
          disabled={isBusy}
          rows={1}
        />

        <div className="composer-controls">
          <div className="composer-hints">
            <span className="hint-pill">
              <Sparkles size={11} /> Gõ <strong>/</strong> để chọn lệnh nhanh
            </span>
          </div>

          <div className="composer-actions">
            {voice.available && voice.state === 'idle' && (
              <Hint label="Nói thay vì gõ" side="top">
                <button
                  type="button"
                  className="composer-mic"
                  onClick={voice.start}
                  disabled={isBusy}
                  aria-label="Nói thay vì gõ"
                >
                  <Mic size={17} />
                </button>
              </Hint>
            )}
            {voice.state === 'recording' && (
              <div className="composer-recording" role="status">
                <span className="composer-recording__dot" />
                <span className="composer-recording__time">{clock(voice.seconds)}</span>
                <Hint label="Bỏ đoạn ghi" side="top">
                  <button type="button" className="composer-mic" onClick={voice.cancel} aria-label="Bỏ đoạn ghi">
                    <X size={16} />
                  </button>
                </Hint>
                <Hint label="Xong, chuyển thành chữ" side="top">
                  <button
                    type="button"
                    className="composer-mic composer-mic--done"
                    onClick={voice.stop}
                    aria-label="Xong, chuyển thành chữ"
                  >
                    <Check size={16} />
                  </button>
                </Hint>
              </div>
            )}
            {voice.state === 'transcribing' && (
              <span className="composer-recording" role="status">
                <LoaderCircle size={15} className="spin-anim" />
                Đang chuyển thành chữ…
              </span>
            )}

            {isBusy && onStop ? (
              <Button size="sm" variant="secondary" onClick={onStop} rightIcon={<Square size={12} />}>
                Dừng
              </Button>
            ) : (
              <Button
                size="sm"
                variant="primary"
                onClick={handleSend}
                disabled={!text.trim() || isBusy}
                isLoading={isBusy}
                rightIcon={<Send size={13} />}
              >
                Gửi
              </Button>
            )}
          </div>
        </div>
      </div>
    </div>
  )
}
