// Reads theme tokens from CSS variables and converts them to hex for chart libraries
// that don't parse space-separated hsl().

function hslToHex(h: number, s: number, l: number) {
  s /= 100
  l /= 100
  const k = (n: number) => (n + h / 30) % 12
  const a = s * Math.min(l, 1 - l)
  const f = (n: number) => Math.round(255 * (l - a * Math.max(-1, Math.min(k(n) - 3, Math.min(9 - k(n), 1)))))
  return `#${[f(0), f(8), f(4)].map((x) => x.toString(16).padStart(2, '0')).join('')}`
}

export function token(name: string, alpha?: number) {
  const raw = getComputedStyle(document.documentElement).getPropertyValue(`--${name}`).trim()
  const [h, s, l] = raw.replace(/%/g, '').split(/\s+/).map(Number)
  if ([h, s, l].some((v) => !Number.isFinite(v))) return '#888888'
  const hex = hslToHex(h, s, l)
  if (alpha === undefined) return hex
  return hex + Math.round(alpha * 255).toString(16).padStart(2, '0')
}

export function chartColors() {
  return {
    bg: token('card'),
    text: token('muted-foreground'),
    grid: token('border', 0.45),
    border: token('border'),
    up: token('up'),
    down: token('down'),
    upSoft: token('up', 0.45),
    downSoft: token('down', 0.45),
    primary: token('primary'),
    ai: token('ai'),
    warn: token('warn'),
    fg: token('foreground'),
  }
}

// Validated categorical palette (fixed order, never cycled). More than eight
// categories must fold into "Other" rather than generate new hues.
const CATEGORICAL = {
  light: ['#2a78d6', '#eb6834', '#1baf7a', '#eda100', '#e87ba4', '#008300', '#6250d6', '#e34948'],
  dark: ['#3987e5', '#d95926', '#199e70', '#c98500', '#d55181', '#008300', '#9085e9', '#e66767'],
}

export function categorical(): string[] {
  return document.documentElement.classList.contains('dark') ? CATEGORICAL.dark : CATEGORICAL.light
}

/** Shared Recharts styling derived from theme tokens. */
export function rechartsTheme() {
  const c = chartColors()
  return {
    axis: { stroke: c.border, tick: { fill: c.text, fontSize: 11 }, tickLine: false },
    tooltip: {
      contentStyle: { background: token('popover'), border: `1px solid ${c.border}`, borderRadius: 6, fontSize: 12, color: c.fg },
      labelStyle: { color: c.text },
      itemStyle: { color: c.fg },
    },
    muted: token('muted-foreground', 0.35),
    ...c,
  }
}
