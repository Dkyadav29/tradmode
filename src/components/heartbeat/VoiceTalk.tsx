// Talk to the system brain by voice, hands-free. Say "Hey DK": TrdoMode greets you, listens to your question, answers
// from the database (apps/core/brain_talk.py, no language model, nothing invented) and speaks the answer. After an
// answer it keeps listening for a follow-up for a few seconds, then goes back to waiting for "Hey DK".
// Speech in and out is the browser's Web Speech API (Chrome and Edge). The orb follows the real microphone level while
// listening and the spoken words while answering; every spoken word also pulses the 3D brain. Typing always works.
import { useCallback, useEffect, useRef, useState } from 'react'
import { Mic, Send, Volume2, VolumeX, Radio } from 'lucide-react'
import { heartbeatAsk, type BrainAnswer, type BrainRegion } from '@/api/heartbeat'
import { Button } from '@/components/ui/button'
import { Badge } from '@/components/ui/primitives'
import { ApiError } from '@/api/client'
import { cn } from '@/lib/utils'

// ------------------------------------------------------------------ Web Speech API typing (not in every lib.dom)
interface SpeechRec {
  lang: string
  interimResults: boolean
  continuous: boolean
  maxAlternatives: number
  onresult: ((e: { resultIndex: number; results: ArrayLike<{ isFinal: boolean; length: number; [k: number]: { transcript: string; confidence: number } }> }) => void) | null
  onerror: ((e: { error: string }) => void) | null
  onend: (() => void) | null
  start: () => void
  stop: () => void
  abort: () => void
}
type SpeechRecCtor = new () => SpeechRec
const W = typeof window !== 'undefined' ? (window as unknown as { SpeechRecognition?: SpeechRecCtor; webkitSpeechRecognition?: SpeechRecCtor }) : {}
const Recognition: SpeechRecCtor | undefined = W.SpeechRecognition ?? W.webkitSpeechRecognition
const canSpeak = typeof window !== 'undefined' && 'speechSynthesis' in window

type Mode = 'off' | 'sleeping' | 'awake' | 'thinking' | 'speaking'
interface Turn { who: 'you' | 'brain'; text: string; ans?: BrainAnswer }

// "Hey DK" as speech recognisers actually write it down
const WAKE = /\b(?:hey|hi|hello|ok|okay|he|hay|a)\s*,?\s*(?:d\.?\s*k\.?|dk|dee\s*kay|dee\s*k|d\s*kay|decay|deke|dekay|deakay|the\s*k|dekh|dk's)(?![a-z])|(?:हे|है|हाय|हेलो)\s*(?:डी\s*के|डीके|डीके\.)/i
const EXAMPLES = ['What should I buy tomorrow?', 'Reliance price last month', 'TCS close on 1 December', 'What have you learned?', 'How accurate are you?', 'How did yesterday go?', 'What is your name?']
const FOLLOW_UP_MS = 9000
const LS = { wake: 'trdo.voice.heyDk', voice: 'trdo.voice.name', lang: 'trdo.voice.lang', mute: 'trdo.voice.mute' }

const greetingWord = () => { const h = new Date().getHours(); return h < 12 ? 'Good morning' : h < 17 ? 'Good afternoon' : 'Good evening' }
const toSpeech = (s: string) => s.replace(/TrdoMode/g, 'Trado Mode')

function pickVoice(voices: SpeechSynthesisVoice[], saved: string | null): SpeechSynthesisVoice | null {
  if (saved) { const v = voices.find((x) => x.name === saved); if (v) return v }
  const prefs = [/neerja.*natural|neerja online/i, /prabhat.*natural|prabhat online/i, /natural.*english \(india\)/i, /(aria|jenny|sonia|libby|ava|emma).*natural/i,
    /neerja/i, /heera/i, /google uk english female/i, /en-IN/i, /google us english/i]
  for (const p of prefs) { const v = voices.find((x) => p.test(x.name) || p.test(x.lang)); if (v) return v }
  return voices.find((v) => v.lang.startsWith('en')) ?? voices[0] ?? null
}

export function VoiceTalk({ onWord, onRegion, onSpeaking }: { onWord?: () => void; onRegion?: (r: BrainRegion | null) => void; onSpeaking?: (on: boolean) => void }) {
  const [mode, setModeState] = useState<Mode>('off')
  const [heyDk, setHeyDk] = useState(() => localStorage.getItem(LS.wake) === '1')
  const [caption, setCaption] = useState('')
  const [text, setText] = useState('')
  const [turns, setTurns] = useState<Turn[]>([])
  const [muted, setMuted] = useState(() => localStorage.getItem(LS.mute) === '1')
  const [lang, setLang] = useState<'en-IN' | 'hi-IN'>(() => (localStorage.getItem(LS.lang) as 'en-IN' | 'hi-IN') || 'en-IN')
  const [voices, setVoices] = useState<SpeechSynthesisVoice[]>([])
  const [voiceName, setVoiceName] = useState<string | null>(() => localStorage.getItem(LS.voice))
  const [err, setErr] = useState('')

  const modeRef = useRef<Mode>('off')
  const heyRef = useRef(heyDk)
  const mutedRef = useRef(muted)
  const voiceRef = useRef(voiceName)
  voiceRef.current = voiceName
  const recRef = useRef<SpeechRec | null>(null)
  const recOn = useRef(false)
  const followTimer = useRef<number | undefined>(undefined)
  const levelRef = useRef(0)       // 0..1: mic level while listening, word pulses while speaking
  const micRef = useRef<{ stream: MediaStream; ctx: AudioContext; an: AnalyserNode } | null>(null)
  const logRef = useRef<HTMLDivElement | null>(null)
  const orbRef = useRef<HTMLCanvasElement | null>(null)
  heyRef.current = heyDk
  mutedRef.current = muted

  const setMode = useCallback((m: Mode) => { modeRef.current = m; setModeState(m) }, [])

  // voices arrive asynchronously in Chrome
  useEffect(() => {
    if (!canSpeak) return
    const load = () => setVoices(window.speechSynthesis.getVoices().filter((v) => /^(en|hi)/i.test(v.lang)))
    load()
    window.speechSynthesis.addEventListener('voiceschanged', load)
    return () => window.speechSynthesis.removeEventListener('voiceschanged', load)
  }, [])
  useEffect(() => { logRef.current?.scrollTo({ top: logRef.current.scrollHeight, behavior: 'smooth' }) }, [turns, caption])

  // ---------------------------------------------------------------- the microphone level (for the orb)
  const openMic = async () => {
    if (micRef.current || !navigator.mediaDevices?.getUserMedia) return
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true } })
      const ctx = new AudioContext()
      const an = ctx.createAnalyser()
      an.fftSize = 256
      ctx.createMediaStreamSource(stream).connect(an)
      micRef.current = { stream, ctx, an }
    } catch { /* level meter is optional; recognition reports permission errors itself */ }
  }
  const closeMic = () => {
    micRef.current?.stream.getTracks().forEach((t) => t.stop())
    void micRef.current?.ctx.close()
    micRef.current = null
  }

  // ---------------------------------------------------------------- speaking (sentence by sentence: Chrome cuts long utterances)
  const speak = (say: string) => new Promise<void>((resolve) => {
    if (!canSpeak || mutedRef.current) return resolve()
    const synth = window.speechSynthesis
    synth.cancel()
    const parts = toSpeech(say).split(/(?<=[.!?;:])\s+/).map((p) => p.trim()).filter(Boolean)
    if (!parts.length) return resolve()
    const voice = pickVoice(synth.getVoices(), voiceRef.current)
    stopRecognition()  // never hear ourselves
    setMode('speaking')
    onSpeaking?.(true)
    let i = 0
    const finish = () => { onSpeaking?.(false); resolve() }
    const next = () => {
      if (i >= parts.length) return finish()
      const u = new SpeechSynthesisUtterance(parts[i++])
      if (voice) { u.voice = voice; u.lang = voice.lang } else u.lang = 'en-IN'
      u.rate = /natural/i.test(voice?.name ?? '') ? 1.0 : 0.96
      u.pitch = 1.0
      u.volume = 1
      u.onboundary = () => { levelRef.current = 1; onWord?.() }
      u.onend = () => window.setTimeout(next, 180)  // a breath between sentences
      u.onerror = (e) => (e.error === 'interrupted' || e.error === 'canceled' ? finish() : next())
      synth.speak(u)
    }
    next()
  })

  // ---------------------------------------------------------------- listening
  const stopRecognition = () => { recOn.current = false; try { recRef.current?.abort() } catch { /* already stopped */ } }

  const startRecognition = () => {
    if (!Recognition) { setErr('This browser cannot hear speech. Use Chrome or Edge, or type the question.'); return }
    stopRecognition()
    const rec = new Recognition()
    rec.lang = lang
    rec.interimResults = true
    rec.continuous = true
    rec.maxAlternatives = 3
    rec.onresult = (e) => {
      let live = ''
      for (let i = e.resultIndex; i < e.results.length; i++) {
        const r = e.results[i]
        const t = r[0].transcript
        if (r.isFinal) void heard(t, Array.from({ length: r.length }, (_, k) => r[k].transcript).slice(1))
        else live += t
      }
      setCaption(live)
    }
    rec.onerror = (e) => {
      if (e.error === 'not-allowed' || e.error === 'service-not-allowed') {
        setErr('Microphone permission was refused. Click the lock icon in the address bar, allow the microphone, then try again.')
        setHeyDk(false); localStorage.setItem(LS.wake, '0'); setMode('off')
      } else if (e.error === 'network') setErr('Speech recognition needs an internet connection in Chrome.')
    }
    rec.onend = () => {
      setCaption('')
      // Chrome ends continuous recognition every minute or so: restart while we still want to listen
      if (recOn.current && recRef.current === rec) { try { rec.start() } catch { /* restarting */ } }
    }
    recRef.current = rec
    recOn.current = true
    try { rec.start() } catch { /* already started */ }
  }

  const goSleep = () => {
    window.clearTimeout(followTimer.current)
    if (heyRef.current) { setMode('sleeping'); startRecognition() } else { stopRecognition(); setMode('off'); closeMic() }
  }
  const goAwake = (ms = FOLLOW_UP_MS) => {
    setMode('awake')
    startRecognition()
    window.clearTimeout(followTimer.current)
    followTimer.current = window.setTimeout(() => { if (modeRef.current === 'awake') goSleep() }, ms)
  }

  const heard = async (raw: string, alts: string[] = []) => {
    const t = raw.trim()
    if (!t) return
    const m = modeRef.current
    if (m === 'sleeping') {
      const w = WAKE.exec(t)
      if (!w) return
      const rest = t.slice(w.index + w[0].length).replace(/^[\s,.!?]+/, '')
      if (rest.split(/\s+/).filter(Boolean).length >= 2) return void ask(rest, alts.map((a) => a.replace(WAKE, '').replace(/^[\s,.!?]+/, '')))
      await greet()
      return
    }
    if (m === 'awake') {
      const w = WAKE.exec(t)
      const q = w ? t.slice(w.index + w[0].length).replace(/^[\s,.!?]+/, '') : t
      if (!q) return void greet()
      if (/^(stop|cancel|bye|goodbye|that'?s all|bas|ruko|band karo)\b/i.test(q)) {
        setTurns((x) => [...x, { who: 'you', text: q }, { who: 'brain', text: 'Okay. Say Hey DK whenever you need me.' }])
        await speak('Okay. Say Hey DK whenever you need me.')
        return goSleep()
      }
      void ask(q, w ? alts.map((a) => a.replace(WAKE, '').replace(/^[\s,.!?]+/, '')) : alts)
    }
  }

  const greet = async () => {
    window.clearTimeout(followTimer.current)
    const g = `${greetingWord()}! Welcome to TrdoMode. I'm listening, how may I help you?`
    setTurns((x) => [...x, { who: 'brain', text: g }])
    onRegion?.('frontal')
    await speak(g)
    goAwake()
  }

  const ask = async (q: string, alts: string[] = []) => {
    const question = q.trim()
    if (!question || modeRef.current === 'thinking') return
    window.clearTimeout(followTimer.current)
    stopRecognition()
    setTurns((x) => [...x, { who: 'you', text: question }])
    setText('')
    setCaption('')
    setErr('')
    setMode('thinking')
    try {
      const ans = await heartbeatAsk(question, alts)
      // if the speech engine's second guess made more sense, show what was actually answered
      setTurns((x) => {
        const y = [...x]
        if (ans.question && ans.question !== question) y[y.length - 1] = { who: 'you', text: ans.question }
        return [...y, { who: 'brain', text: ans.answer, ans }]
      })
      onRegion?.(ans.region ?? 'parietal')
      await speak(ans.speak ?? ans.answer)
    } catch (e) {
      const msg = e instanceof ApiError ? e.message : (e as Error).message
      setErr(msg)
      await speak('Sorry, I could not reach my data just now.')
    }
    // listen for a follow-up only if voice is in use
    if (heyRef.current || recRef.current) goAwake()
    else setMode('off')
  }

  // hands-free switch
  const toggleHeyDk = async () => {
    const on = !heyDk
    setHeyDk(on)
    heyRef.current = on
    localStorage.setItem(LS.wake, on ? '1' : '0')
    if (on) {
      if (!Recognition) { setErr('This browser cannot hear speech. Use Chrome or Edge.'); return }
      await openMic()
      setMode('sleeping')
      startRecognition()
      void speak('Hey DK is on. Call me any time.')
        .then(() => { if (modeRef.current === 'speaking') goSleep() })
    } else {
      window.clearTimeout(followTimer.current)
      stopRecognition()
      if (canSpeak) window.speechSynthesis.cancel()
      closeMic()
      setMode('off')
    }
  }
  // resume hands-free mode when the page opens, if it was left on (the browser remembers the mic permission)
  useEffect(() => {
    if (heyRef.current && Recognition) { void openMic(); setMode('sleeping'); startRecognition() }
    return () => { window.clearTimeout(followTimer.current); stopRecognition(); if (canSpeak) window.speechSynthesis.cancel(); closeMic() }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])
  // a language change needs a fresh recogniser
  useEffect(() => { localStorage.setItem(LS.lang, lang); if (recOn.current) startRecognition() }, [lang]) // eslint-disable-line react-hooks/exhaustive-deps

  const micClick = async () => {
    if (mode === 'speaking') { window.speechSynthesis.cancel(); return goAwake() }
    if (mode === 'awake' && !heyDk) { stopRecognition(); setMode('off'); return }
    await openMic()
    if (canSpeak) window.speechSynthesis.cancel()
    goAwake(12000)
  }

  // ---------------------------------------------------------------- the orb
  useEffect(() => {
    const c = orbRef.current
    if (!c) return
    const ctx = c.getContext('2d')
    if (!ctx) return
    let raf = 0
    const buf = new Uint8Array(128)
    const draw = () => {
      const dpr = window.devicePixelRatio || 1
      const s = c.clientWidth
      if (c.width !== Math.round(s * dpr)) { c.width = Math.round(s * dpr); c.height = Math.round(s * dpr) }
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0)
      ctx.clearRect(0, 0, s, s)
      const m = modeRef.current
      const t = performance.now() / 1000
      // level: real mic while listening, word pulses while speaking
      const mic = micRef.current
      if (mic && (m === 'awake' || m === 'sleeping')) {
        mic.an.getByteTimeDomainData(buf)
        let sum = 0
        for (const v of buf) sum += ((v - 128) / 128) ** 2
        const rms = Math.sqrt(sum / buf.length)
        levelRef.current = Math.max(levelRef.current * 0.85, Math.min(1, rms * (m === 'awake' ? 6 : 3)))
      } else levelRef.current *= 0.9
      const lv = levelRef.current
      const hue = m === 'speaking' ? 268 : m === 'awake' ? 168 : m === 'thinking' ? 38 : m === 'sleeping' ? 226 : 230
      const sat = m === 'off' ? 15 : 85
      const cx = s / 2, cy = s / 2
      const base = s * 0.25
      const breath = m === 'sleeping' || m === 'off' ? 0.04 * Math.sin(t * 1.6) : 0
      const r = base * (1 + breath + 0.28 * lv)
      // halo
      const halo = ctx.createRadialGradient(cx, cy, r * 0.6, cx, cy, s * 0.5)
      halo.addColorStop(0, `hsla(${hue}, ${sat}%, 60%, ${0.25 + 0.4 * lv})`)
      halo.addColorStop(1, `hsla(${hue}, ${sat}%, 60%, 0)`)
      ctx.fillStyle = halo
      ctx.fillRect(0, 0, s, s)
      // ring of bars
      const n = 48
      for (let i = 0; i < n; i++) {
        const a = (i / n) * Math.PI * 2 + (m === 'thinking' ? t * 2.5 : t * 0.25)
        const wob = m === 'thinking' ? 0.5 + 0.5 * Math.sin(t * 8 - i * 0.5) : 0.35 + 0.65 * Math.abs(Math.sin(i * 1.7 + t * (2 + 6 * lv)))
        const len = s * (0.03 + 0.12 * lv * wob + (m === 'thinking' ? 0.05 * wob : 0) + (m === 'off' ? 0 : 0.012))
        const r0 = r + s * 0.035
        ctx.strokeStyle = `hsla(${hue + i * 1.5}, ${sat}%, ${m === 'off' ? 55 : 62}%, ${m === 'off' ? 0.35 : 0.55 + 0.45 * wob})`
        ctx.lineWidth = Math.max(1.5, s * 0.014)
        ctx.lineCap = 'round'
        ctx.beginPath()
        ctx.moveTo(cx + Math.cos(a) * r0, cy + Math.sin(a) * r0)
        ctx.lineTo(cx + Math.cos(a) * (r0 + len), cy + Math.sin(a) * (r0 + len))
        ctx.stroke()
      }
      // the orb: a wobbling blob
      ctx.beginPath()
      for (let k = 0; k <= 64; k++) {
        const a = (k / 64) * Math.PI * 2
        const rr = r * (1 + (0.04 + 0.12 * lv) * Math.sin(a * 3 + t * 2.2) * Math.cos(a * 2 - t * 1.4))
        const x = cx + Math.cos(a) * rr, y = cy + Math.sin(a) * rr
        if (k === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y)
      }
      const g = ctx.createRadialGradient(cx - r * 0.35, cy - r * 0.4, r * 0.1, cx, cy, r * 1.1)
      g.addColorStop(0, `hsla(${hue - 20}, ${sat}%, 82%, 1)`)
      g.addColorStop(0.5, `hsla(${hue}, ${sat}%, 58%, 1)`)
      g.addColorStop(1, `hsla(${hue + 30}, ${sat}%, 32%, 1)`)
      ctx.fillStyle = g
      ctx.fill()
      // gloss
      ctx.fillStyle = 'rgba(255,255,255,0.18)'
      ctx.beginPath()
      ctx.ellipse(cx - r * 0.3, cy - r * 0.38, r * 0.38, r * 0.2, -0.5, 0, Math.PI * 2)
      ctx.fill()
      raf = requestAnimationFrame(draw)
    }
    raf = requestAnimationFrame(draw)
    return () => cancelAnimationFrame(raf)
  }, [])

  const status = {
    off: { title: 'Talk to TrdoMode', sub: Recognition ? 'Click the orb and speak, or switch on "Hey DK" for hands-free.' : 'This browser has no speech input (use Chrome or Edge). Typing works.' },
    sleeping: { title: 'Say "Hey DK"', sub: 'Hands-free is on. I am waiting for my name.' },
    awake: { title: 'Listening…', sub: 'Ask your question. Say "stop" to end.' },
    thinking: { title: 'Reading the data…', sub: 'The answer comes only from your stored data.' },
    speaking: { title: 'Speaking…', sub: 'Click the orb to interrupt and ask again.' },
  }[mode]
  const voice = canSpeak ? pickVoice(voices, voiceName) : null

  return (
    <div className="overflow-hidden rounded-xl border bg-gradient-to-br from-violet-500/[0.07] via-transparent to-cyan-500/[0.07]">
      <div className="flex flex-wrap items-center gap-3 p-3">
        <button type="button" onClick={() => void micClick()} className="relative size-[108px] shrink-0 rounded-full outline-none focus-visible:ring-2 focus-visible:ring-primary" title={mode === 'awake' ? 'Stop listening' : 'Talk to TrdoMode'} aria-label="Talk to TrdoMode">
          <canvas ref={orbRef} className="size-full" />
          <span className="pointer-events-none absolute inset-0 grid place-items-center text-white drop-shadow">
            {mode === 'awake' ? <Mic className="size-6" /> : mode === 'off' ? <Mic className="size-5 opacity-80" /> : mode === 'sleeping' ? <Radio className="size-5 opacity-90" /> : null}
          </span>
        </button>
        <div className="min-w-[180px] flex-1">
          <div className="flex items-center gap-2">
            <span className="text-[15px] font-semibold tracking-tight">{status.title}</span>
            {mode !== 'off' && <span className={cn('inline-block size-2 rounded-full', mode === 'awake' ? 'animate-pulse bg-emerald-500' : mode === 'speaking' ? 'animate-pulse bg-violet-500' : mode === 'thinking' ? 'animate-pulse bg-amber-500' : 'bg-indigo-400')} />}
          </div>
          <div className="text-[11.5px] text-muted-foreground">{status.sub}</div>
          <div className={cn('mt-1.5 min-h-[20px] text-[13px] italic', caption ? 'text-foreground' : 'text-transparent')}>{caption || '.'}</div>
        </div>
        <div className="flex flex-col items-end gap-1.5">
          <button type="button" onClick={() => void toggleHeyDk()} disabled={!Recognition}
            className={cn('flex items-center gap-2 rounded-full border px-3 py-1 text-[12px] font-medium transition-colors', heyDk ? 'border-emerald-500/60 bg-emerald-500/15 text-emerald-700 dark:text-emerald-300' : 'hover:bg-accent')}>
            <span className={cn('relative inline-flex h-4 w-7 items-center rounded-full transition-colors', heyDk ? 'bg-emerald-500' : 'bg-muted-foreground/30')}>
              <span className={cn('absolute size-3 rounded-full bg-white shadow transition-all', heyDk ? 'left-3.5' : 'left-0.5')} />
            </span>
            "Hey DK" hands-free
          </button>
          <div className="flex items-center gap-1">
            <select value={lang} onChange={(e) => setLang(e.target.value as 'en-IN' | 'hi-IN')} className="h-7 rounded border bg-background px-1 text-[11px]" title="Language you speak in">
              <option value="en-IN">I speak English</option>
              <option value="hi-IN">I speak Hindi / Hinglish</option>
            </select>
            {canSpeak && voices.length > 0 && (
              <select value={voice?.name ?? ''} onChange={(e) => { setVoiceName(e.target.value); localStorage.setItem(LS.voice, e.target.value) }} className="h-7 max-w-[150px] rounded border bg-background px-1 text-[11px]" title="TrdoMode's voice">
                {voices.map((v) => <option key={v.name} value={v.name}>{v.name.replace(/^(Microsoft|Google)\s*/, '').replace(/\s*Online \(Natural\)/, ' (natural)')} · {v.lang}</option>)}
              </select>
            )}
            {canSpeak && (
              <Button size="xs" variant="ghost" onClick={() => { const m = !muted; setMuted(m); localStorage.setItem(LS.mute, m ? '1' : '0'); if (m) window.speechSynthesis.cancel() }} title={muted ? 'Let TrdoMode speak' : 'Mute TrdoMode'}>
                {muted ? <VolumeX /> : <Volume2 />}
              </Button>
            )}
          </div>
        </div>
      </div>

      {turns.length > 0 && (
        <div ref={logRef} className="max-h-[300px] space-y-2 overflow-auto border-t bg-background/40 px-3 py-2 text-[12.5px]">
          {turns.map((t, i) => (
            <div key={i} className={cn('flex gap-2', t.who === 'you' ? 'justify-end' : 'justify-start')}>
              {t.who === 'brain' && <span className="mt-0.5 grid size-6 shrink-0 place-items-center rounded-full bg-gradient-to-br from-violet-500 to-cyan-500 text-[9px] font-bold text-white">TM</span>}
              <div className={cn('max-w-[88%] rounded-2xl px-3 py-1.5 shadow-sm', t.who === 'you' ? 'rounded-br-sm bg-primary text-primary-foreground' : 'rounded-bl-sm border bg-card')}>
                {t.ans && t.ans.intent !== 'unknown' && <Badge tone="muted" className="mb-0.5 mr-1 align-middle text-[9.5px]">{t.ans.intent}</Badge>}
                {t.text}
                {t.ans && t.ans.rows.length > 0 && <Rows rows={t.ans.rows} />}
              </div>
            </div>
          ))}
        </div>
      )}
      {err && <p className="border-t px-3 py-1.5 text-[11.5px] text-down">{err}</p>}

      <div className="border-t px-3 py-2">
        <form className="flex gap-1.5" onSubmit={(e) => { e.preventDefault(); void ask(text) }}>
          <input value={text} onChange={(e) => setText(e.target.value)} placeholder="…or type: Reliance price last month" className="h-8 min-w-0 flex-1 rounded-full border bg-background px-3 text-[12px]" />
          <Button size="sm" type="submit" disabled={mode === 'thinking' || !text.trim()} className="rounded-full"><Send /></Button>
        </form>
        <div className="mt-1.5 flex flex-wrap gap-1">
          {EXAMPLES.map((q) => (
            <button key={q} type="button" onClick={() => void ask(q)} disabled={mode === 'thinking'} className="rounded-full border bg-background/60 px-2 py-0.5 text-[10.5px] text-muted-foreground hover:bg-accent hover:text-foreground">{q}</button>
          ))}
        </div>
      </div>
    </div>
  )
}

const LABELS: Record<string, string> = { symbol: 'Stock', date: 'Date', session: 'Session', call: 'Call', tier: 'Tier', status: 'Outcome', probUp: 'P(up)', entry: 'Entry', stop: 'Stop', target: 'Target', net: 'Net', open: 'Open', high: 'High', low: 'Low', close: 'Close', volume: 'Volume' }

function Rows({ rows }: { rows: Record<string, string | number | null>[] }) {
  const cols = Object.keys(rows[0]).filter((k) => k in LABELS)
  const fmt = (k: string, v: string | number | null) => {
    if (v === null || v === undefined) return '—'
    if (typeof v !== 'number') return k === 'status' ? String(v).replace('_', ' ').toLowerCase() : String(v)
    if (k === 'probUp') return `${Math.round(v * 100)}%`
    if (k === 'net') return `${v >= 0 ? '+' : ''}${(v * 100).toFixed(2)}%`
    if (k === 'volume') return v.toLocaleString('en-IN')
    return v.toLocaleString('en-IN', { maximumFractionDigits: 2 })
  }
  return (
    <div className="mt-1.5 overflow-x-auto">
      <table className="w-full text-[11px]">
        <thead><tr className="text-left text-[9.5px] uppercase tracking-wide text-muted-foreground">{cols.map((c) => <th key={c} className={cn('py-0.5 pr-2', !['symbol', 'date', 'session', 'call', 'tier', 'status'].includes(c) && 'text-right')}>{LABELS[c]}</th>)}</tr></thead>
        <tbody>
          {rows.map((r, i) => (
            <tr key={i} className="border-t border-border/50">
              {cols.map((c) => (
                <td key={c} className={cn('py-0.5 pr-2', ['symbol'].includes(c) && 'font-medium', !['symbol', 'date', 'session', 'call', 'tier', 'status'].includes(c) && 'num text-right',
                  c === 'net' && typeof r[c] === 'number' && ((r[c] as number) >= 0 ? 'text-up' : 'text-down'))}>{fmt(c, r[c])}</td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}
