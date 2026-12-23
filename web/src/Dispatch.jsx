import React, { useId } from 'react'
import Dock from './Dock'

const range = (length) => Array.from({ length }, (_, index) => index)
const graphite = '#292b2c'
const orange = '#c44e25'
const mark = 'M2 7 10 2.5V21l16 9-8 4.5L2 25.3z M14 5 22 9.5v5L34 21v6L14 16z M18 1 34 10v7L18 8z'
const smooth = (value, start, end) => {
  const t = Math.min(1, Math.max(0, (value - start) / (end - start)))
  return t * t * (3 - 2 * t)
}

function Wheel({ x, rotation, metal }) {
  return (
    <g transform={'translate(' + x + ' 367)'}>
      <circle r="24" fill="#222426" stroke="#141618" strokeWidth="1.5" />
      <circle r="20.8" fill="none" stroke="#535657" strokeWidth=".8" />
      <g transform={'rotate(' + rotation + ')'}>
        {range(16).map((i) => (
          <path
            key={i}
            d="M-.7-23.1.7-21.3"
            stroke="#959692"
            strokeWidth=".55"
            transform={'rotate(' + i * 22.5 + ')'}
          />
        ))}
        <circle r="13.5" fill={metal} stroke="#141618" strokeWidth="1.3" />
        <circle r="10.7" fill="#999d9d" stroke="#555958" strokeWidth=".75" />
        {range(8).map((i) => (
          <rect
            key={i}
            x="-1.6"
            y="-11"
            width="3.2"
            height="4.2"
            rx="1.2"
            fill="#424546"
            transform={'rotate(' + i * 45 + ')'}
          />
        ))}
        <circle r="5.4" fill="#e8e6df" stroke="#515658" />
        <circle r="2" fill="#44484a" />
      </g>
    </g>
  )
}

function Container({ trim, rib, paint, flat = false }) {
  return (
    <g strokeLinejoin="round">
      {!flat && (
        <g>
          <path d="M111 0 124-7H413L400 0Z" fill="#f49b6c" stroke="#83381d" />
          <path d="M400 0 413-7V101L400 108Z" fill="#a94423" stroke="#73321d" />
          <path d="M403 8 409 4V97L403 101Z" fill="#cc673f" stroke="#83381d" strokeWidth=".7" />
        </g>
      )}
      <rect x="111" width="289" height="108" rx="1.5" fill={paint} stroke="#71311b" strokeWidth="1.4" />
      {range(26).map((i) => (
        <g key={i} transform={'translate(' + (119 + i * 10.7) + ' 6)'}>
          <rect width="8.1" height="96" rx="1.45" fill={rib} />
          <path d="M1 2v92" stroke="#fac09b" strokeWidth=".48" opacity=".65" />
        </g>
      ))}
      <path d="M114 2H397V7H114ZM114 101H397V106H114Z" fill={trim} stroke="#8b3a21" strokeWidth=".65" />
      <g fill="#e78b62" stroke="#823a23" strokeWidth=".85">
        <rect x="111" y="0" width="10" height="10" rx="1.4" />
        <rect x="391" y="0" width="10" height="10" rx="1.4" />
        <rect x="111" y="98" width="10" height="10" rx="1.4" />
        <rect x="391" y="98" width="10" height="10" rx="1.4" />
      </g>
      <path d="M114 4h4m276 0h4M114 103h4m276 0h4" stroke="#6e301c" strokeWidth="1.6" strokeLinecap="round" />
      <g fill="#fff4e8">
        <path d={mark} transform="translate(165 32) scale(1.03)" />
        <text
          x="210"
          y="62"
          fontFamily="Inter Variable, Arial, sans-serif"
          fontSize="32"
          fontWeight="710"
          letterSpacing="-1.6"
        >
          Leadlock
        </text>
      </g>
      <g fill="#fbe0ce" fontFamily="monospace" fontSize="6.2" letterSpacing=".5">
        <text x="332" y="20">
          LLKU 026891 4
        </text>
        <text x="342" y="95">
          45G1
        </text>
      </g>
      <rect x="376" y="85" width="11" height="10" rx="1" fill="#eacb82" stroke="#85401e" strokeWidth=".5" />
      <path d="M381.5 86.8l3.4 6.4h-6.8Z" fill="none" stroke="#613e23" strokeWidth=".65" />
    </g>
  )
}

// Orthographic projection of a single box. All faces share the same corners,
// including the broadside handoff to the crane at the end of the turn.
function TurningContainer({ p, url }) {
  const front = smooth(p, 0.055, 0.22)
  const side = smooth(p, 0.6, 0.735)
  const yaw = (1 - front) * 0.775 + (side * Math.PI) / 2
  const pitch = (1 - front) * 0.46 + Math.sin(side * Math.PI) * 0.18
  const c = Math.cos(yaw),
    s = Math.sin(yaw),
    tilt = Math.sin(pitch)
  const width = 1.12 * c + 2.68 * s
  const height = Math.cos(pitch) + (1.12 * s + 2.68 * c) * tilt
  const scale = Math.min(520 / width, 346 / height, 253) * (1 - side) + 108 * side
  const fx = scale * 1.12 * c,
    fy = scale * 1.12 * s * tilt
  const sx = scale * 2.68 * s,
    sy = -scale * 2.68 * c * tilt
  const h = scale * Math.cos(pitch)
  const x = 300 - 44.5 * side - (fx + sx) / 2
  const y = 207 + 22 * side - (fy + sy + h) / 2
  const corners = [
    [x, y + h],
    [x + fx, y + fy + h],
    [x + fx + sx, y + fy + sy + h],
    [x + sx, y + sy + h],
  ]
  return (
    <g data-part="turning-container">
      <g opacity={(1 - front) * 0.6} stroke="#c4c5c5" strokeWidth=".65">
        {range(11).map((i) => (
          <path
            key={i}
            d={`M${5 + i * 27} ${277 - i * 13}l304 147 M${13 + i * 25} ${294 + i * 12}l317 -151`}
          />
        ))}
        <polygon
          points={corners.map(([a, b]) => [a + 24, b + 8].join(',')).join(' ')}
          fill={url('crosshatch')}
        />
      </g>
      {pitch > 0 && (
        <g transform={`matrix(${fx / 112} ${fy / 112} ${sx / 268} ${sy / 268} ${x} ${y})`}>
          <rect width="112" height="268" fill="#f78c4e" stroke="#813918" strokeWidth="1.2" />
          {range(25).map((i) => (
            <g key={i}>
              <rect x="4" y={6 + i * 10.4} width="104" height="6" fill="#c85b27" rx="1.4" />
              <path d={`M4 ${6 + i * 10.4}h104`} stroke="#ffbc90" />
            </g>
          ))}
        </g>
      )}
      {sx > 0.01 && (
        <g transform={`matrix(${sx / 289} ${sy / 289} 0 ${h / 108} ${x + fx} ${y + fy}) translate(-111 0)`}>
          <Container flat trim={url('trim')} rib={url('rib')} paint={url('paint')} />
        </g>
      )}
      {fx > 0.01 && (
        <g transform={`matrix(${fx / 336} ${fy / 336} 0 ${h / 253} ${x} ${y}) translate(-132 -79)`}>
          <Dock loading progress={p} />
        </g>
      )}
    </g>
  )
}

// Particles stay near their emission points while the vehicle accelerates away.
function Exhaust({ progress, mist }) {
  if (progress <= 0.852 || progress >= 0.978) return null
  return (
    <g aria-hidden="true" data-part="exhaust">
      {range(24).map((i) => {
        const birth = 0.852 + i * 0.0032
        const age = (progress - birth) / 0.052
        if (age <= 0 || age >= 1) return null
        const advance = 950 * Math.pow(Math.max(0, (birth - 0.862) / 0.097), 2)
        const x = 102 + advance - age * (50 + 8 * Math.sin(i * 4))
        const y = 351 - age * (29 + 11 * Math.cos(i * 2.2))
        const r = 5 + age * (23 + 4 * Math.cos(i))
        return (
          <ellipse
            key={i}
            cx={x}
            cy={y}
            rx={r * 1.4}
            ry={r}
            fill={mist}
            opacity={0.32 * smooth(age, 0, 0.12) * (1 - smooth(age, 0.18, 1))}
          />
        )
      })}
    </g>
  )
}

export default function Dispatch({ progress = 0, journey = false }) {
  const id = useId().replaceAll(':', '')
  const url = (name) => 'url(#' + id + '-' + name + ')'
  const yard = journey ? smooth(progress, 0.66, 0.744) : 1
  const exit = journey ? smooth(progress, 0.951, 0.98) : 0
  const lower = journey ? smooth(progress, 0.75, 0.815) : smooth(progress, 0.03, 0.39)
  const lift = journey ? smooth(progress, 0.815, 0.868) : smooth(progress, 0.4, 0.69)
  const travel = journey
    ? 950 * Math.pow(Math.max(0, (progress - 0.862) / 0.097), 2)
    : smooth(progress, 0.55, 0.98) * 79
  const boxTop = 175 + lower * 32
  const spreader = boxTop - 19 - lift * 77
  const rotation = (travel * 180) / (Math.PI * 23)
  const stroke = { stroke: graphite, strokeLinejoin: 'round', strokeLinecap: 'round' }

  return (
    <svg
      className="freight"
      style={journey ? { overflow: progress > 0.86 ? 'visible' : 'hidden', opacity: 1 - exit } : undefined}
      viewBox="0 0 600 433"
      role="img"
      aria-label="Orange Leadlock freight container lowered by a gantry crane onto a semi-trailer truck"
    >
      <defs>
        <radialGradient id={id + '-mist'}>
          <stop stopColor="#838683" />
          <stop offset=".5" stopColor="#a1a4a2" stopOpacity=".65" />
          <stop offset="1" stopColor="#bfc1be" stopOpacity="0" />
        </radialGradient>
        <linearGradient id={id + '-steel'} x2=".9" y2=".4">
          <stop stopColor="#9a9d98" />
          <stop offset=".36" stopColor="#6b706d" />
          <stop offset="1" stopColor="#414746" />
        </linearGradient>
        <linearGradient id={id + '-paint'} x1="0" y1="0" x2=".95" y2="1">
          <stop stopColor="#dc6d3b" />
          <stop offset=".52" stopColor="#cf5527" />
          <stop offset="1" stopColor="#a63d1c" />
        </linearGradient>
        <linearGradient id={id + '-rib'}>
          <stop stopColor="#efa271" />
          <stop offset=".17" stopColor="#dd743f" />
          <stop offset=".7" stopColor="#be491f" />
          <stop offset="1" stopColor="#89381e" />
        </linearGradient>
        <linearGradient id={id + '-trim'} x2="0" y2="1">
          <stop stopColor="#ed9365" />
          <stop offset="1" stopColor="#b54721" />
        </linearGradient>
        <linearGradient id={id + '-cab'} x2=".65" y2="1">
          <stop stopColor="#fefdf8" />
          <stop offset=".42" stopColor="#e9e8e1" />
          <stop offset="1" stopColor="#a9adab" />
        </linearGradient>
        <linearGradient id={id + '-glass'} x2=".48" y2="1">
          <stop stopColor="#6d8087" />
          <stop offset=".55" stopColor="#3d4c52" />
          <stop offset="1" stopColor="#202a2f" />
        </linearGradient>
        <linearGradient id={id + '-metal'} x2="0" y2="1">
          <stop stopColor="#f2f1e9" />
          <stop offset=".44" stopColor="#a8adad" />
          <stop offset=".75" stopColor="#d6d7d4" />
          <stop offset="1" stopColor="#797e7e" />
        </linearGradient>
        <pattern id={id + '-crosshatch'} width="5" height="5" patternUnits="userSpaceOnUse">
          <path d="M-1 4 4-1M1 6 6 1" stroke="#7d7d77" strokeWidth=".5" />
        </pattern>
        <pattern
          id={id + '-hazard'}
          width="10"
          height="10"
          patternUnits="userSpaceOnUse"
          patternTransform="rotate(38)"
        >
          <path d="M0 0h10v10H0Z" fill="#dd925a" />
          <path d="M0 0h5v10H0Z" fill="#353737" />
        </pattern>
      </defs>
      <g opacity={yard}>
        <g fill="none" stroke="#d4d0c7" strokeWidth=".65">
          {range(11).map((i) => (
            <path key={i} d={'M' + (40 + i * 46) + ' 184v205'} opacity=".4" />
          ))}
          {[110, 170, 225, 280, 335].map((y) => (
            <path key={y} d={'M33 ' + y + 'H566'} strokeDasharray="2 6" opacity=".55" />
          ))}
          <path d="M38 389H579M33 392H583M69 402H557M15 419H585" />
          <path d="M95 171h13m-6 0v143m-7 0h13m-6-137 1-6m-1 143 1-6" stroke="#aca79d" />
          <path d="M115 129v-12m0 6h286m0-6v12M115 123l8-2m278 2-8 2" stroke="#b9b4aa" />
          <path d="M115 130v20m286-20v20M95 175h-5m5 139h-5" strokeDasharray="2 3" />
        </g>
        <path d="M41 376H112L137 391H20Z" fill={url('crosshatch')} opacity=".65" />
        <g transform={'translate(' + travel + ' 0)'}>
          <path d="M105 379H493L514 392H81Z" fill={url('crosshatch')} opacity=".65" />
          <path d="M100 390h402" stroke="#4d4b46" strokeWidth="1" opacity=".32" />
        </g>
        <g opacity={Math.min(0.7, travel / 100)} stroke="#b8b4ac" strokeWidth=".85" strokeLinecap="round">
          <path
            d={'M' + (54 + travel * 0.46) + ' 355h38m-68 10h52m-17 10h25M195 405h39m33 0h29M334 416h51'}
          />
        </g>
        <g {...stroke}>
          <path d="M53 56H77V367H53Z" fill={url('steel')} strokeWidth="1.15" />
          <path d="M49 53h7v314h-7zm26 0h6v314h-6z" fill="#b4b4aa" strokeWidth=".85" />
          <path d="M55 76h20v270H55Z" fill="#f4f0e5" strokeWidth=".7" />
          {range(10).map((i) => (
            <g key={i} transform={'translate(55 ' + (77 + i * 26) + ')'}>
              <path d="M0 0h20L0 26h20Z" fill="#838781" strokeWidth=".8" />
              <path d="M2 0h15L2 20" fill="none" stroke="#c6c6bb" strokeWidth=".6" />
            </g>
          ))}
          <path d="M46 351h39v33H46Z" fill="#686962" />
          <path d="M37 383h60v6H37Z" fill="#888980" />
          <path d="M47 357h36v10H47Z" fill={url('hazard')} strokeWidth=".7" />
          <path d="M34 29H415L427 43V67H34Z" fill={url('steel')} strokeWidth="1.3" />
          <path d="M42 36H413L421 44V58H42Z" fill="#f4f1e8" strokeWidth=".85" />
          {range(14).map((i) => (
            <g key={i} transform={'translate(' + (43 + i * 26.4) + ' 36)'}>
              <path d="M0 0h6l21 22h-7Z" fill="#a0a29a" strokeWidth=".6" />
              <path d="M3 22H0L20 0h5Z" fill="#777d77" strokeWidth=".6" />
            </g>
          ))}
          <path d="M35 29H414L421 35H35Z" fill="#b7b8ae" strokeWidth=".7" />
          <path d="M35 58h392v9H35Z" fill="#646964" strokeWidth=".85" />
          <path d="M35 60h392" stroke="#c3c5bb" strokeWidth=".65" />
          <path d="M420 38l7 6v19h-7Z" fill={url('hazard')} strokeWidth=".7" />
          <path d="M34 33h7v32h-7Z" fill={url('hazard')} strokeWidth=".8" />
          <path d="M50 71h30l23-11v13L78 89H50Z" fill="#70736d" strokeWidth=".9" />
          <path d="M53 76h24l21-10" fill="none" stroke="#b8bab2" strokeWidth=".7" />
          {[39, 56, 78, 416, 424].map((x, i) => (
            <circle
              key={x}
              cx={x}
              cy={i === 1 || i === 2 ? 81 : 62}
              r="1.15"
              fill="#c9c9bd"
              strokeWidth=".5"
            />
          ))}
          <path d="M240 65h43v7h-43z" fill="#444947" />
          <path d="M246 68h30l7 8v9h-47v-9Z" fill={url('steel')} />
          <path d="M237 77h45v6h-45Z" fill={url('hazard')} strokeWidth=".7" />
          <circle cx="246" cy="68" r="4.5" fill="#353936" />
          <circle cx="271" cy="68" r="4.5" fill="#353936" />
        </g>
        <g {...stroke} fill="none">
          <path d={'M255 85V' + (spreader - 10) + 'M265 85V' + (spreader - 10)} strokeWidth="1" />
          <path d={'M259 85v' + (spreader - 98)} stroke="#777a74" strokeWidth=".55" />
          <g transform={'translate(0 ' + spreader + ')'}>
            <path d="M248-11h24v11h-24Z" fill={url('steel')} />
            <path d="M250-10h20v3h-20Z" fill={url('hazard')} strokeWidth=".6" />
            <circle cx="260" cy="-3" r="3" fill="#d2c1a7" strokeWidth=".8" />
            <path d="M259 0v4q0 4 4 3 3-1 2-4" strokeWidth="2" />
            <path d="M116 13 260 6 397 13M122 13 260 7 391 13" stroke="#484541" strokeWidth=".75" />
            <path d="M113 12h287v6H113Z" fill="#7a7468" />
            <path d="M116 13h280v2H116Z" fill="#bcb9a6" strokeWidth=".65" />
            <path d="M114 18h7v2h-7zm278 0h7v2h-7z" fill="#4d4d46" strokeWidth=".65" />
          </g>
        </g>
      </g>
      {journey && progress < 0.735 ? (
        <TurningContainer p={progress} url={url} />
      ) : (
        <g data-part="container" transform={'translate(' + travel + ' ' + boxTop + ')'}>
          <Container flat={journey} trim={url('trim')} rib={url('rib')} paint={url('paint')} />
        </g>
      )}
      {journey && <Exhaust progress={progress} mist={url('mist')} />}
      <g opacity={yard} data-part="truck" transform={'translate(' + (travel + (1 - yard) * 275) + ' 0)'}>
        <g {...stroke}>
          <path d="M120 334v16h-18" fill="none" stroke="#535656" strokeWidth="5" />
          <path d="M101 347v6" stroke="#1d2021" strokeWidth="2" />
          <path d="M105 316h304v12H105Z" fill="#343638" />
          <path d="M104 313h306v6H104Z" fill={url('metal')} strokeWidth="1.1" />
          <path d="M115 314h282M110 326h281" stroke="#b7b8b3" strokeWidth=".7" />
          {range(18).map((i) => (
            <path
              key={i}
              d={'M' + (110 + i * 16) + ' 322h7'}
              stroke={i % 2 ? '#e77740' : '#e6dad1'}
              strokeWidth="1.65"
            />
          ))}
          <path d="M105 326h8v38h-8zm5 30h22v6h-22z" fill={url('steel')} />
          <rect x="105" y="330" width="5" height="7" rx="1" fill="#d55839" />
          <path d="M122 330h109l-4 16h-98Z" fill="#666a69" />
          <path d="M131 332h91m-84 6h72" stroke="#9d9e99" strokeWidth=".9" />
          <path d="M232 329h87l7 8h-94Z" fill={url('metal')} />
          <path d="M231 347h95m-94 8h94m-94 7h94" stroke="#676c6a" strokeWidth="2.5" />
          <path d="M243 328v36m70-36v36m17-35v26m-6 0h12" strokeWidth="2.6" />
          <path d="M334 330h73v10l-8 11h-62Z" fill="#3d4041" />
          <path d="M352 326h46v4h-46Z" fill={url('metal')} strokeWidth=".8" />
          <path d="M339 321h8v13h-8zm-7 35h6v19h-6z" fill="#454749" />
          <path d="M376 335h115v17H376Z" fill="#343637" />
          <path
            d="M398 277v-15l10-18q6-9 20-9h21l23 14 12 10 13 39v43h-70l-6-13h-23Z"
            fill={url('cab')}
            strokeWidth="1.45"
          />
          <path d="M398 270h29v57h-29Z" fill="#c4c8c5" strokeWidth=".85" />
          <path d="M404 263l9-14q5-5 11-5h28l10 7h-33q-10 0-15 10Z" fill="#f8f7f1" strokeWidth=".65" />
          <path d="M425 271l11-19h32l13 11 9 25h-65Z" fill={url('glass')} strokeWidth="1.15" />
          <path d="M436 255h32l10 9 5 17h-13l-23-26Z" fill="#d0d9d7" opacity=".25" stroke="none" />
          <path d="M470 254l7 30m-53 5h64m-47-39-3 42v35m47-40v42" strokeWidth=".75" opacity=".76" />
          <path d="M432 293h56l7 12v9h-63Z" fill="#c6532d" stroke="#91391e" strokeWidth=".55" />
          <path d="M433 293h52l4 4h-56Z" fill="#ed8e60" stroke="none" />
          <path d="M415 288h5v32h-5zM483 269h14l3 8v10h-4l-2-12h-11Z" fill="#454b4d" strokeWidth=".8" />
          <path d="M428 306h12m3-14h7" stroke="#313638" strokeWidth="1.8" />
          <path d="M485 301h12v24h-12Z" fill="#33383a" strokeWidth=".75" />
          <path d="M487 304h9m-9 4h9m-9 4h9m-9 4h9" stroke="#909594" strokeWidth=".8" />
          <path d="M489 320h9v9h-9Z" fill="#f5dfaf" strokeWidth=".65" />
          <path d="M397 325h25l10 13h-35Z" fill="#565a5b" strokeWidth=".8" />
          <path d="M405 333h54v11h-54Z" fill="#303435" />
          <path d="M411 344h22v12h-22Z" fill={url('metal')} strokeWidth=".8" />
          <path d="M414 347h16m-16 4h16" stroke="#5a6260" strokeWidth=".7" />
          <path
            d="M436 358q4-18 24-24 15-3 28 8l7 14h-8q-8-17-23-15-15 2-22 17Z"
            fill="#424647"
            strokeWidth=".85"
          />
          <path d="M490 340h11v10h-11Z" fill={url('metal')} strokeWidth=".8" />
          <path d="M396 326v-19h-5v22M400 302v-29l4-2" stroke="#777e7c" strokeWidth="1.6" />
          <path d="M352 351v22h7v-10m43-12v22h7v-21M212 353v23h7v-20" fill="#414345" strokeWidth=".75" />
          <path
            d="M130 346q4-7 12-7h59q8 0 12 7m133 3q4-8 14-8h35q9 0 14 8"
            fill="none"
            stroke="#797d7b"
            strokeWidth="2.4"
          />
          <path d="M498 327v11m-66-4h15m-6 6h6" stroke="#f0eee8" strokeWidth=".75" />
          <path d="M449 299h6m-9 12h8" stroke="#f2c5ad" strokeWidth=".75" />
        </g>
        {[146, 181, 216, 355, 389, 467].map((x) => (
          <Wheel key={x} x={x} rotation={rotation} metal={url('metal')} />
        ))}
        <g fill="#71675a" opacity=".65">
          <circle cx="401" cy="322" r="1" />
          <circle cx="412" cy="322" r="1" />
          <circle cx="471" cy="294" r="1" />
          <circle cx="483" cy="294" r="1" />
        </g>
        <path d="M408 292h9" stroke={orange} strokeWidth="2" />
      </g>
    </svg>
  )
}
