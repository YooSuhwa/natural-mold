import { useId } from 'react'

import styles from './OfficeSproutPortrait.module.css'

export type SproutPose =
  | { mode: 'idle' | 'covered' | 'revealed' }
  | { mode: 'email'; x: number; y: number }

const body =
  'M60 46 C76.3 45.6 88.9 57.4 92.1 72.9 C94.2 82.8 95.5 94.1 97.4 104.8 C99.6 117.7 84.5 120.2 60 120.2 C34.5 120.2 20.7 117.1 22.9 103.9 C24.6 93.4 26.5 81.8 28.7 72.3 C32.4 56.8 45 46.4 60 46Z'

// The original privacy portrait folds each jelly mitten from the shoulder to the eye.
// All poses share Bézier segments, so interrupted transitions start at the visible contour.
function mitten(shoulderX: number, shoulderY: number, x: number, y: number, radius: number) {
  const dx = x - shoulderX
  const dy = y - shoulderY
  const length = Math.hypot(dx, dy)
  const point = (u: number, v: number) =>
    `${(shoulderX + (u * dx - v * dy) / length).toFixed(2)} ${(shoulderY + (u * dy + v * dx) / length).toFixed(2)}`
  const wrist = radius * 0.66
  const d = [
    `M${point(-1, -wrist)}`,
    `C${point(length * 0.31, -wrist)} ${point(length * 0.64, -radius - 0.6)} ${point(length, -radius)}`,
    `C${point(length + radius * 1.35, -radius * 0.9)} ${point(length + radius * 1.3, radius * 0.87)} ${point(length, radius)}`,
    `C${point(length * 0.62, radius + 0.35)} ${point(length * 0.29, wrist)} ${point(-1, wrist)}`,
    `C${point(-6, wrist)} ${point(-6, -wrist)} ${point(-1, -wrist)}Z`,
  ].join(' ')
  return { d, x, y }
}

const leftRest = mitten(28.3, 77.8, 25, 85, 6.2)
const rightRest = mitten(92.7, 80.4, 102, 100, 5.7)
const leftCover = mitten(37.1, 80.1, 49.7, 67.5, 8.25)
const rightCover = mitten(82.9, 80.1, 70.3, 67.5, 8.25)
const rightPeek = mitten(82.9, 80.1, 80.7, 75.5, 8.25)
const typingPalm = mitten(28.3, 77.8, 28.4, 87.5, 6.2)

function normalized(value: number) {
  return Number.isFinite(value) ? Math.min(1, Math.max(-1, value)) : 0
}

export function OfficeSproutPortrait({ pose }: { pose: SproutPose }) {
  const id = useId()
  const paint = (name: string) => `url(#${id}-${name})`
  const x = pose.mode === 'email' ? normalized(pose.x) : 0
  const y = pose.mode === 'email' ? normalized(pose.y) : 0
  const covered = pose.mode === 'covered'
  const revealed = pose.mode === 'revealed'
  const privacy = covered || revealed
  const left = privacy ? leftCover : pose.mode === 'email' ? typingPalm : leftRest
  const right = covered ? rightCover : revealed ? rightPeek : rightRest

  return (
    <svg
      className={styles.portrait}
      viewBox="0 20 120 107"
      aria-hidden="true"
      focusable="false"
      data-office-sprout=""
      data-pose={pose.mode}
      data-gaze-x={x}
      data-gaze-y={y}
    >
      <defs>
        <radialGradient id={id + '-body'} cx="47%" cy="46%" r="62%">
          <stop offset="0" stopColor="#85ddc3" stopOpacity=".85" />
          <stop offset=".64" stopColor="#85ddc3" stopOpacity=".85" />
          <stop offset=".86" stopColor="#89c5b3" stopOpacity=".86" />
          <stop offset=".96" stopColor="#95cbba" stopOpacity=".83" />
          <stop offset="1" stopColor="#b7e1d4" stopOpacity=".72" />
        </radialGradient>
        <radialGradient
          id={id + '-foot'}
          gradientUnits="userSpaceOnUse"
          cx="60"
          cy="47"
          r="74"
          gradientTransform="translate(60 47) scale(1.8 1) translate(-60 -47)"
        >
          <stop offset=".75" stopColor="#fff" stopOpacity="0" />
          <stop offset=".81" stopColor="#fff" stopOpacity=".22" />
          <stop offset=".855" stopColor="#71a998" stopOpacity=".33" />
          <stop offset=".91" stopColor="#97e1ca" stopOpacity=".26" />
          <stop offset=".965" stopColor="#fff" stopOpacity=".33" />
          <stop offset="1" stopColor="#71a998" stopOpacity=".26" />
        </radialGradient>
        <radialGradient id={id + '-limb'} cx="34%" cy="26%" r="78%">
          <stop offset="0" stopColor="#d7f2e9" />
          <stop offset=".43" stopColor="#a6dfcc" />
          <stop offset=".9" stopColor="#78b7a1" />
          <stop offset="1" stopColor="#a4d1bf" />
        </radialGradient>
        <radialGradient id={id + '-light'}>
          <stop offset="0" stopColor="#fff" stopOpacity=".87" />
          <stop offset=".67" stopColor="#fff" stopOpacity=".72" />
          <stop offset="1" stopColor="#fff" stopOpacity="0" />
        </radialGradient>
        <radialGradient id={id + '-eye'} cx="29%" cy="23%" r="84%">
          <stop offset="0" stopColor="#737575" />
          <stop offset=".39" stopColor="#292928" />
          <stop offset="1" stopColor="#161514" />
        </radialGradient>
        <linearGradient id={id + '-stalk'} x2="100%" y2="20%">
          <stop stopColor="#98cb50" />
          <stop offset="1" stopColor="#557e25" />
        </linearGradient>
        <radialGradient id={id + '-leaf-left'} cx="31%" cy="25%" r="91%">
          <stop stopColor="#afda65" />
          <stop offset=".43" stopColor="#97c84e" />
          <stop offset="1" stopColor="#4f7924" />
        </radialGradient>
        <radialGradient id={id + '-leaf-right'} cx="58%" cy="17%" r="92%">
          <stop stopColor="#abd65a" />
          <stop offset=".48" stopColor="#95c148" />
          <stop offset="1" stopColor="#507d20" />
        </radialGradient>
        <radialGradient id={id + '-shadow'}>
          <stop stopColor="#695741" stopOpacity=".29" />
          <stop offset=".63" stopColor="#75634c" stopOpacity=".17" />
          <stop offset="1" stopColor="#75634c" stopOpacity="0" />
        </radialGradient>
      </defs>
      <ellipse cx="60" cy="118.9" rx="47" ry="5.5" fill={paint('shadow')} />
      <g
        className={styles.jelly}
        transform={privacy ? 'translate(-.48 4.08) scale(1.008 .966)' : 'translate(0 0) scale(1 1)'}
      >
        <g className={styles.sprout} transform={`rotate(${x * 5} 61 46)`}>
          <path
            d="M59.8 47 C60 44.3 60.7 40.7 62.2 37.5 L64.2 38.2 C62.9 41.6 62.3 45 62.3 47.2Z"
            fill={paint('stalk')}
          />
          <path
            d="M62.7 39.2 C56.6 40.3 48.5 37.3 48.6 31.5 C48.7 27.8 54.6 28 57.9 30.8 C60.2 32.6 62 36 62.7 39.2Z"
            fill={paint('leaf-left')}
          />
          <path
            d="M62.3 39.1 C64 33.7 69.2 27.9 75.1 28.2 C82.2 28.3 79.8 35 74.4 38.1 C70.3 40.4 65.3 40.5 62.3 39.1Z"
            fill={paint('leaf-right')}
          />
          <path
            d="M62.3 39.1 Q69.4 32.8 77.3 30.8 Q77 36.3 71.6 38.6 Q66.6 40.3 62.3 39.1Z"
            fill={paint('leaf-left')}
            opacity=".67"
          />
        </g>
        <path d={body} fill={paint('body')} />
        <path d={body} fill={paint('foot')} />
        <g fill={paint('light')}>
          <ellipse
            cx="47.3"
            cy="61.7"
            rx="8.8"
            ry="5.1"
            transform="rotate(-34 47.3 61.7)"
            opacity=".91"
          />
          <ellipse
            cx="38.8"
            cy="53.5"
            rx="6.2"
            ry="1.5"
            transform="rotate(-39 38.8 53.5)"
            opacity=".42"
          />
          <ellipse
            cx="82.1"
            cy="108.9"
            rx="4.7"
            ry="2.2"
            transform="rotate(-13 82.1 108.9)"
            opacity=".43"
          />
        </g>
        <g
          data-sprout-part="face"
          className={styles.face}
          transform={`translate(${x * 6.4} ${y * 3.4})`}
        >
          <g
            data-sprout-part="eyes"
            className={styles.eyes}
            transform={`translate(${revealed ? 2 : x * 1.8} ${y * 0.6})`}
          >
            {[49.7, 70.3].map((cx, i) => {
              const closed = covered || (revealed && i === 0)
              return (
                <g key={cx}>
                  <g opacity={closed ? 0 : 1}>
                    <ellipse
                      cx={cx}
                      cy="67.5"
                      rx={revealed ? 2.85 : 3.2}
                      ry={revealed ? 2.1 : 3.49}
                      fill={paint('eye')}
                    />
                    <circle cx={cx - 1.34} cy="66" r=".61" fill="#fff" opacity=".88" />
                  </g>
                  <path
                    d={`M${cx - 3.9} 67.3 q3.7 3.2 7.8 .1`}
                    stroke="#191917"
                    strokeWidth="2.15"
                    strokeLinecap="round"
                    fill="none"
                    opacity={closed ? 1 : 0}
                  />
                </g>
              )
            })}
          </g>
          <path
            d={privacy ? 'M55.5 77.7 Q60 81.5 64.5 77.6' : 'M51.1 75.2 Q60 82.7 68.9 75.2'}
            stroke="#191917"
            strokeWidth={privacy ? 2.3 : 3}
            strokeLinecap="round"
            fill="none"
          />
        </g>
        {[left, right].map((hand, i) => (
          <g key={i} data-hand={i ? 'right' : 'left'}>
            <path
              className={styles.arm}
              d={hand.d}
              transform="translate(.2 1.1)"
              fill="#52796b"
              opacity={privacy ? '.19' : '.04'}
            />
            <path className={styles.arm} d={hand.d} fill={paint('limb')} />
            <ellipse
              className={styles.glint}
              cx={hand.x - 1.5}
              cy={hand.y - 2.5}
              rx="3.55"
              ry="1.85"
              fill={paint('light')}
              opacity=".51"
            />
          </g>
        ))}
      </g>
    </svg>
  )
}
