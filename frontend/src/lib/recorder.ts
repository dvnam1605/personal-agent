import { useSyncExternalStore } from 'react'
import { apiClient } from '../api/client'

const PIECE_BYTES = 8_000_000
const SEND_EVERY_MS = 10_000
const RETRY_MS = 3_000
const BITS_PER_SECOND = 48_000
const MIME_TYPES = ['audio/webm;codecs=opus', 'audio/mp4']

export interface RecorderState {
  phase: 'idle' | 'recording' | 'sending'
  /** Seconds recorded so far. */
  seconds: number
  /** Share of a file already sent, 0–100. */
  percent: number
  /** The server cannot be reached; the audio is kept here and sent again. */
  offline: boolean
  error: string | null
  /** The last recording handed over for transcription. */
  finishedId: string | null
}

let state: RecorderState = {
  phase: 'idle',
  seconds: 0,
  percent: 0,
  offline: false,
  error: null,
  finishedId: null,
}
const listeners = new Set<() => void>()

const update = (changes: Partial<RecorderState>) => {
  state = { ...state, ...changes }
  listeners.forEach((listener) => listener())
}

const subscribe = (listener: () => void) => {
  listeners.add(listener)
  return () => listeners.delete(listener)
}

/** What the recorder is doing; it lives outside the pages, so changing page never stops it. */
export const useRecorder = () => useSyncExternalStore(subscribe, () => state)

let live: { recorder: MediaRecorder; cancelled: boolean } | null = null

const warnBeforeLeaving = (event: BeforeUnloadEvent) => event.preventDefault()

/** Sends a growing list of blobs in order; the server's answer says where to continue. */
class Uploader {
  private parts: Blob[] = []
  private sent = 0
  private readonly id: string

  constructor(id: string) {
    this.id = id
  }

  add(part: Blob) {
    this.parts.push(part)
  }

  async send(onProgress?: (percent: number) => void) {
    for (;;) {
      const audio = new Blob(this.parts)
      if (this.sent >= audio.size) return
      const piece = audio.slice(this.sent, this.sent + PIECE_BYTES)
      this.sent = await apiClient.appendRecordingAudio(this.id, this.sent, piece)
      onProgress?.(Math.round((100 * this.sent) / audio.size))
    }
  }
}

const pause = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms))

const statusOf = (error: unknown) => (error as { status?: number })?.status

/** No HTTP status, or the proxy cannot reach the backend: worth trying again, unlike a refusal. */
const isOffline = (error: unknown) => [undefined, 502, 504].includes(statusOf(error))

const messageOf = (error: unknown, fallback: string) =>
  error instanceof Error && !isOffline(error) ? error.message : fallback

/**
 * Record from the microphone until `stopRecording`. The audio is sent every few seconds, so
 * closing the tab loses only the last moments; while the server is unreachable it is kept here.
 */
export async function startRecording(title: string, speakers: number, maxMinutes: number) {
  if (state.phase !== 'idle') return
  let stream: MediaStream
  try {
    // Noise suppression is tuned for one near voice and erases people across the table.
    stream = await navigator.mediaDevices.getUserMedia({
      audio: { echoCancellation: false, noiseSuppression: false, autoGainControl: true },
    })
  } catch {
    update({ error: 'Trình duyệt chưa cho phép dùng micro.' })
    return
  }
  const release = () => stream.getTracks().forEach((track) => track.stop())
  let id: string
  try {
    id = (await apiClient.createRecording(title, new Date())).id
  } catch (error) {
    release()
    update({ error: messageOf(error, 'Không kết nối được máy chủ.') })
    return
  }

  const uploader = new Uploader(id)
  const mimeType = MIME_TYPES.find((type) => MediaRecorder.isTypeSupported(type))
  const recorder = new MediaRecorder(stream, { mimeType, audioBitsPerSecond: BITS_PER_SECOND })
  const current = { recorder, cancelled: false }
  const started = Date.now()
  let refused: string | null = null
  let sending: Promise<void> = Promise.resolve()

  const send = async () => {
    try {
      await uploader.send()
      update({ offline: false })
    } catch (error) {
      if (isOffline(error)) {
        update({ offline: true })
      } else {
        refused = messageOf(error, 'Máy chủ không nhận bản ghi.')
        if (recorder.state === 'recording') recorder.stop()
      }
    }
  }
  const clock = window.setInterval(() => {
    const seconds = Math.floor((Date.now() - started) / 1000)
    update({ seconds })
    if (seconds >= maxMinutes * 60 - 1 && recorder.state === 'recording') recorder.stop()
  }, 500)

  recorder.ondataavailable = (event) => {
    if (!event.data.size) return
    uploader.add(event.data)
    sending = sending.then(send)
  }
  recorder.onstop = async () => {
    window.clearInterval(clock)
    release()
    live = null
    if (current.cancelled) {
      await sending
      await apiClient.deleteRecording(id).catch(() => {})
    } else {
      update({ phase: 'sending', percent: 100 })
      await sending
      while (!refused) {
        try {
          await uploader.send()
          await apiClient.processRecording(id, speakers)
          update({ finishedId: id })
          break
        } catch (error) {
          if (!isOffline(error)) {
            refused = messageOf(error, 'Máy chủ không nhận bản ghi.')
            break
          }
          update({ offline: true })
          await pause(RETRY_MS)
        }
      }
    }
    window.removeEventListener('beforeunload', warnBeforeLeaving)
    update({ phase: 'idle', seconds: 0, offline: false, error: refused })
  }
  // The microphone was unplugged or its permission withdrawn: keep what was recorded.
  stream.getAudioTracks()[0]?.addEventListener('ended', () => stopRecording())

  live = current
  window.addEventListener('beforeunload', warnBeforeLeaving)
  recorder.start(SEND_EVERY_MS)
  update({ phase: 'recording', seconds: 0, offline: false, error: null })
}

/** End the recording and hand it over for transcription. */
export function stopRecording() {
  if (live?.recorder.state === 'recording') live.recorder.stop()
}

/** Throw the recording away. */
export function cancelRecording() {
  if (!live) return
  live.cancelled = true
  stopRecording()
}

/** Send an audio file in pieces and hand it over for transcription. */
export async function sendFile(file: File, title: string, speakers: number) {
  if (state.phase !== 'idle') return
  update({ phase: 'sending', percent: 0, error: null })
  window.addEventListener('beforeunload', warnBeforeLeaving)
  let id: string | null = null
  try {
    id = (await apiClient.createRecording(title, new Date(file.lastModified))).id
    const uploader = new Uploader(id)
    uploader.add(file)
    await uploader.send((percent) => update({ percent }))
    await apiClient.processRecording(id, speakers)
    update({ phase: 'idle', finishedId: id })
  } catch (error) {
    if (id) await apiClient.deleteRecording(id).catch(() => {})
    update({ phase: 'idle', error: messageOf(error, 'Mất kết nối khi tải tệp lên. Hãy thử lại.') })
  } finally {
    window.removeEventListener('beforeunload', warnBeforeLeaving)
  }
}
