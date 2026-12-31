import { useCallback, useEffect, useRef, useState } from 'react'
import { apiClient } from '../api/client'

const MAX_SECONDS = 180

export type VoiceState = 'idle' | 'recording' | 'transcribing'

/**
 * Microphone input for the composer: record, send to the server, hand the text back through
 * `onText`. The text is for the user to check and send; nothing runs by itself. `available` stays
 * false when the browser cannot record or the server has no speech models, so the button is hidden.
 */
export function useVoiceInput(onText: (text: string) => void, onError: (message: string) => void) {
  const [available, setAvailable] = useState(false)
  const [state, setState] = useState<VoiceState>('idle')
  const [seconds, setSeconds] = useState(0)
  const recorder = useRef<MediaRecorder | null>(null)
  const discard = useRef(false)
  const mounted = useRef(true)

  useEffect(() => {
    mounted.current = true
    // getUserMedia exists only on https or localhost.
    if (navigator.mediaDevices && typeof MediaRecorder !== 'undefined') {
      apiClient
        .getSpeechStatus()
        .then((status) => mounted.current && setAvailable(status.available))
        .catch(() => {})
    }
    return () => {
      mounted.current = false
      discard.current = true
      if (recorder.current?.state === 'recording') recorder.current.stop()
    }
  }, [])

  const stop = useCallback(() => {
    if (recorder.current?.state === 'recording') recorder.current.stop()
  }, [])

  const cancel = useCallback(() => {
    discard.current = true
    stop()
  }, [stop])

  const start = useCallback(async () => {
    let stream: MediaStream
    try {
      stream = await navigator.mediaDevices.getUserMedia({ audio: true })
    } catch {
      onError('Trình duyệt chưa cho phép dùng micro.')
      return
    }
    const release = () => stream.getTracks().forEach((track) => track.stop())
    if (!mounted.current) return release()
    const chunks: Blob[] = []
    const current = new MediaRecorder(stream)
    const started = Date.now()
    const timer = window.setInterval(() => {
      const passed = Math.floor((Date.now() - started) / 1000)
      setSeconds(passed)
      if (passed >= MAX_SECONDS && current.state === 'recording') current.stop()
    }, 250)
    current.ondataavailable = (event) => chunks.push(event.data)
    current.onstop = async () => {
      window.clearInterval(timer)
      release()
      if (discard.current) {
        if (mounted.current) setState('idle')
        return
      }
      setState('transcribing')
      try {
        const heard = await apiClient.transcribe(new Blob(chunks, { type: current.mimeType }))
        if (mounted.current) onText(heard.text)
      } catch (error) {
        if (mounted.current) {
          onError(error instanceof Error ? error.message : 'Không nhận dạng được giọng nói.')
        }
      } finally {
        if (mounted.current) setState('idle')
      }
    }
    apiClient.warmUpSpeech().catch(() => {})
    discard.current = false
    recorder.current = current
    current.start()
    setSeconds(0)
    setState('recording')
  }, [onError, onText])

  return { available, state, seconds, start, stop, cancel }
}
