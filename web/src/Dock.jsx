import { useId } from 'react'

const series = (length) => Array.from({ length }, (_, index) => index)

function phase(value, start, end) {
  const t = Math.max(0, Math.min(1, (value - start) / (end - start)))
  return t * t * (3 - 2 * t)
}

function Mark({ x, y, scale = 1 }) {
  return (
    <path
      transform={'translate(' + x + ' ' + y + ') scale(' + scale + ')'}
      fill="currentColor"
      d="M2 7 10 2.5V21l16 9-8 4.5L2 25.3z M14 5 22 9.5v5L34 21v6L14 16z M18 1 34 10v7L18 8z"
    />
  )
}

function Carton({ x, y, scale = 1, tint = '#c99a6a', label = true, code = 'DSP–042' }) {
  return (
    <g
      transform={'translate(' + x + ' ' + y + ') scale(' + scale + ')'}
      stroke="#59412f"
      strokeWidth="1.05"
      strokeLinejoin="round"
    >
      <path d="M0 0 11-13H64L54 0Z" fill="#e8c69b" />
      <path d="M54 0 64-13V30L54 43Z" fill="#a5724b" />
      <rect width="54" height="43" fill={tint} />
      <path d="M23 0 34-13H42L31 0v13l-8-1Z" fill="#f6dfb8" stroke="none" />
      <path d="M1.5 39.5H52M2 3H21" stroke="#986a47" opacity=".48" />
      <path
        d="M39 36h8m-7-2v-7l-2 2m2-2 2 2m3 5v-7l-2 2m2-2 2 2"
        fill="none"
        stroke="#624b39"
        strokeWidth=".8"
      />
      {label && (
        <g stroke="none">
          <rect x="4" y="15" width="26" height="16" rx="1" fill="#faf4e8" />
          <text x="6" y="20" fontFamily="monospace" fontSize="3.5" fill="#382d25">
            {code}
          </text>
          <path
            d="M7 22v5m2-5v5m3-5v5m1-5v5m3-5v5m2-5v5m2-5v5m3-5v5m3-5v5"
            stroke="#483426"
            strokeWidth=".7"
          />
        </g>
      )}
    </g>
  )
}

function Door({ right, open, panelFill, railFill }) {
  const angle = open * Math.PI * 0.72
  const side = right ? -1 : 1
  const hingeX = right ? 451 : 149
  const cosine = Math.cos(angle) * side
  const shear = Math.sin(angle) * 0.065
  const label = Math.cos(angle) > 0.2
  return (
    <g
      data-door={right ? 'right' : 'left'}
      transform={'matrix(' + cosine + ' ' + shear + ' 0 1 ' + hingeX + ' 105)'}
      strokeLinejoin="round"
    >
      <rect width="148" height="217" rx="3" fill={panelFill} stroke="#692914" strokeWidth="2.2" />
      <rect
        x="5"
        y="6"
        width="139"
        height="205"
        rx="1"
        fill="none"
        stroke="#ffbb8e"
        strokeOpacity=".8"
        strokeWidth="1.1"
      />
      {series(8).map((index) => (
        <g key={index} transform={'translate(' + (9 + index * 17) + ' 12)'}>
          <path d="M0 4 4 0h9v191l-4 4H0Z" fill={railFill} opacity=".72" />
          <path d="M1 6v184M5 1h7" fill="none" stroke="#ffc392" strokeOpacity=".68" strokeWidth=".85" />
          <path d="M13 1v190l-4 4" fill="none" stroke="#984621" strokeOpacity=".8" strokeWidth="1.2" />
        </g>
      ))}
      <path d="M6 9H143M6 207H143" fill="none" stroke="#9b4124" strokeWidth="1.5" />
      <path d="M6 11H143M6 205H143" fill="none" stroke="#f4a574" strokeOpacity=".7" />
      {label && right && (
        <g transform="translate(137 29) scale(-1 1)" fontFamily="monospace" fill="#fff0da">
          <text fontSize="7" fontWeight="700" letterSpacing=".4">
            LLKU 026891 4
          </text>
          <text y="12" fontSize="5.5" letterSpacing=".4">
            22G1 · MAX GROSS 30 480 KG
          </text>
          <path d="M2 40h25v17H2z" fill="#f9bf65" stroke="#713c1c" strokeWidth=".7" />
          <path d="m10 53 4-9 4 9z" fill="none" stroke="#523722" strokeWidth=".75" />
          <path d="M14 47v3m0 1v.5" stroke="#523722" strokeWidth=".75" />
        </g>
      )}
      {label && !right && (
        <g transform="translate(14 169)">
          <rect width="52" height="28" rx="1" fill="#dfd9cb" stroke="#77442d" />
          <path
            d="M5 8h42M5 11h42M5 17h42M5 22h42M12 15v9m12-9v9m14-9v9"
            stroke="#84776b"
            strokeWidth=".55"
          />
          <text x="5" y="6" fill="#55473d" fontSize="4" fontFamily="monospace">
            CSC SAFETY APPROVAL
          </text>
        </g>
      )}
      {[39, 114].map((x) => (
        <g key={x}>
          <rect
            x={x}
            y="3"
            width="4.6"
            height="211"
            rx="1.7"
            fill="#bbb3a6"
            stroke="#5b5149"
            strokeWidth="1"
          />
          <path d={'M' + (x + 1.4) + ' 6V211'} stroke="#efe0ce" strokeWidth=".8" />
          {[18, 74, 152, 194].map((y) => (
            <g key={y}>
              <rect
                x={x - 2.4}
                y={y}
                width="9.4"
                height="5.5"
                rx="1"
                fill="#776151"
                stroke="#4b382d"
                strokeWidth=".8"
              />
              <path d={'M' + (x - 1) + ' ' + (y + 1.3) + 'h6.5'} stroke="#ba9e82" strokeWidth=".65" />
            </g>
          ))}
          <path d={'M' + (x + 2) + ' 139h20l5 4h-25z'} fill="#b6a694" stroke="#4b382d" strokeWidth=".9" />
        </g>
      ))}
      <path d="M145 9v199" stroke="#652f1a" strokeWidth="2.8" />
    </g>
  )
}

function PalletJack({ x, y, scale }) {
  return (
    <g transform={'translate(' + x + ' ' + y + ') scale(' + scale + ')'} strokeLinejoin="round">
      <ellipse cx="15" cy="27" rx="29" ry="6" fill="#44403c" opacity=".15" />
      <g fill="#343332" stroke="#1e1d1c">
        <ellipse cx="3" cy="24" rx="7" ry="6" />
        <ellipse cx="23" cy="25" rx="7" ry="6" />
      </g>
      <path d="M-16 12H1l11 8-15 4-16-6Z" fill="#dc6b28" stroke="#743411" />
      <path d="M10 13 21 7l10 10-2 8H12Z" fill="#e87536" stroke="#733711" strokeWidth="1.2" />
      <path
        d="M17 19 24 16 25 4 32-25"
        fill="none"
        stroke="#41403e"
        strokeWidth="4.5"
        strokeLinecap="round"
      />
      <path d="M25 6 32-25" stroke="#9e9a92" strokeWidth="1.25" />
      <path
        d="M32-24q-6-1-10-6l-1-10q0-2 3-2l17 3q3 1 2 4l-4 8q-2 4-7 3Z"
        fill="none"
        stroke="#32312e"
        strokeWidth="3.4"
      />
      <path d="m23-36 17 2" stroke="#b16c43" strokeWidth="1.35" />
      <circle cx="23" cy="25" r="2.5" fill="#aaa198" />
    </g>
  )
}

function Pallet({ load, entry = 0, withdraw = 0 }) {
  const x = 264 + 46 * load
  const y = 229 + 104 * load + entry * 180
  const scale = 0.72 + 0.47 * load
  return (
    <g transform={'translate(' + x + ' ' + y + ') scale(' + scale + ')'}>
      <ellipse cx="62" cy="60" rx="81" ry="10" fill="#3d342d" opacity=".2" />
      <path d="M-5 47 8 35H117L104 47Z" fill="#d4a476" stroke="#684831" strokeWidth="1.1" />
      <path d="M-5 47H104v13H-5Z" fill="#825c3b" stroke="#5a3d2a" strokeWidth="1.1" />
      <path d="M104 47 117 35v13L104 60Z" fill="#9a6e48" stroke="#654730" strokeWidth="1.1" />
      {[0, 42, 86].map((left) => (
        <rect key={left} x={left} y="49" width="14" height="10" fill="#b88856" />
      ))}
      <path d="M-4 48H104M-2 58H103" stroke="#c19565" strokeWidth="1.2" />
      {withdraw < 1 && (
        <PalletJack x={115 + withdraw * 145} y={34 + withdraw * 300} scale={0.78 + withdraw * 0.65} />
      )}
      <Carton x={0} y={0} tint="#c79564" />
      <Carton x={50} y={0} tint="#d2a270" code="LL–0891" />
      <Carton x={18} y={-40} tint="#d6aa7b" code="DSP–042" />
      <Carton x={68} y={-39} scale={0.72} tint="#dcb183" code="QC PASS" />
      <path d="M7 42H99M6 30H99M20-4H87" fill="none" stroke="#fbf2e0" strokeWidth=".8" opacity=".5" />
    </g>
  )
}

export default function Dock({ progress = 0, loading = false }) {
  const instance = useId()
  const id = (local) => instance + local
  const paint = (local) => 'url(#' + id(local) + ')'
  const open = loading
    ? phase(progress, 0.22, 0.315) - phase(progress, 0.515, 0.6)
    : phase(progress, 0.2, 0.45)
  const load = loading ? 1 - phase(progress, 0.345, 0.465) : phase(progress, 0.45, 0.9)
  const Frame = loading ? 'g' : 'svg'
  const attrs = loading
    ? {}
    : {
        className: 'freight',
        viewBox: '0 0 600 440',
        role: 'img',
        'aria-label':
          'Front view of an orange Leadlock freight container opening and unloading cartons on a pallet jack',
      }
  return (
    <Frame {...attrs}>
      <defs>
        <linearGradient id={id('panel')} x1="0" y1="0" x2="0" y2="1" gradientUnits="objectBoundingBox">
          <stop stopColor="#f9985a" />
          <stop offset=".49" stopColor="#e26d35" />
          <stop offset="1" stopColor="#bf4d24" />
        </linearGradient>
        <linearGradient id={id('corrugation')}>
          <stop stopColor="#a44828" />
          <stop offset=".27" stopColor="#e06d39" />
          <stop offset=".53" stopColor="#fca468" />
          <stop offset=".81" stopColor="#e58450" />
          <stop offset="1" stopColor="#a74523" />
        </linearGradient>
        <linearGradient id={id('frame')} x1="0" y1="0" x2="0" y2="1" gradientUnits="objectBoundingBox">
          <stop stopColor="#ffa568" />
          <stop offset=".41" stopColor="#e67a42" />
          <stop offset="1" stopColor="#ad4827" />
        </linearGradient>
        <linearGradient id={id('cavity')} x1="0" y1="0" x2="0" y2="1" gradientUnits="objectBoundingBox">
          <stop stopColor="#3d2b24" />
          <stop offset="1" stopColor="#65503e" />
        </linearGradient>
        <linearGradient id={id('floor')} x1="0" y1="0" x2="0" y2="1" gradientUnits="objectBoundingBox">
          <stop stopColor="#513e32" />
          <stop offset="1" stopColor="#9c7352" />
        </linearGradient>
        <radialGradient id={id('shadow')}>
          <stop stopColor="#43362d" stopOpacity=".3" />
          <stop offset=".56" stopColor="#776b60" stopOpacity=".14" />
          <stop offset="1" stopColor="#776b60" stopOpacity="0" />
        </radialGradient>
        <clipPath id={id('opening')}>
          <rect x="149" y="104" width="302" height="218" />
        </clipPath>
      </defs>

      <g opacity={loading ? phase(progress, 0.19, 0.23) - phase(progress, 0.59, 0.62) : 1}>
        <g fill="none" stroke="#b7b1a8" strokeWidth=".8">
          <path d="M84 345H516M62 361H537M40 383H557M20 410H577" opacity=".55" />
          {series(11).map((i) => (
            <path key={i} d={'M' + (122 + i * 35.5) + ' 325 ' + (35 + i * 53) + ' 420'} opacity=".45" />
          ))}
          <path
            d="M132 73V54m336 19V54M132 59h336m-336-4v8m336-8v8M126 85H98m28 246H98m7-246v246m-4-246h8m-8 246h8"
            opacity=".74"
          />
          <path d="M115 85H94m21 246H94" strokeDasharray="2 3" />
        </g>
        <g fill="#706961" fontFamily="monospace" fontSize="7" letterSpacing="1.4">
          <text x="300" y="50" textAnchor="middle">
            2 438 MM
          </text>
          <text x="96" y="208" textAnchor="middle" transform="rotate(-90 96 208)">
            2 591 MM
          </text>
        </g>
        <ellipse cx="300" cy="349" rx="242" ry="33" fill={paint('shadow')} />
      </g>
      <rect
        x="132"
        y="79"
        width="336"
        height="253"
        rx="4"
        fill={paint('frame')}
        stroke="#71351e"
        strokeWidth="2"
      />
      <path d="M136 79 148 71H452l12 8Z" fill="#ee9862" stroke="#81432b" strokeWidth="1" />
      <path d="M155 74h290" stroke="#ffd0aa" strokeOpacity=".7" />
      <rect
        x="145"
        y="101"
        width="310"
        height="225"
        rx="2"
        fill="#30241e"
        stroke="#743f28"
        strokeWidth="1.3"
      />
      <g clipPath={paint('opening')}>
        <rect x="149" y="104" width="302" height="218" fill={paint('cavity')} />
        <path d="M149 104H451L402 132H198Z" fill="#6c5140" />
        <path d="M149 104 198 132V267L149 322Z" fill="#6d503b" />
        <path d="M451 104 402 132V267L451 322Z" fill="#51392e" />
        <path d="M149 322 198 267H402L451 322Z" fill={paint('floor')} />
        {series(13).map((i) => (
          <path
            key={i}
            d={'M' + (155 + i * 24) + ' 105 ' + (200 + i * 16.6) + ' 133v132L' + (155 + i * 24) + ' 321'}
            fill="none"
            stroke="#2d231f"
            strokeWidth="1.15"
            opacity=".56"
          />
        ))}
        <path
          d="M149 107 198 132V267L149 322m302-215-49 25v135l49 55M198 132h204M198 267h204"
          fill="none"
          stroke="#38261d"
          strokeWidth="1.05"
        />
        {series(6).map((i) => (
          <path
            key={i}
            d={'M' + (194 - i * 6) + ' ' + (273 + i * 8) + 'H' + (406 + i * 6)}
            fill="none"
            stroke="#e4bb8b"
            strokeOpacity=".29"
          />
        ))}
        <g opacity=".88">
          <Carton x={168} y={257} scale={0.78} label={false} />
          <Carton x={211} y={257} scale={0.78} label={false} />
          <Carton x={173} y={224} scale={0.75} />
          <Carton x={211} y={224} scale={0.75} tint="#b99370" />
          <Carton x={178} y={192} scale={0.72} label={false} tint="#bea185" />
          <Carton x={349} y={253} scale={0.86} />
          <Carton x={392} y={251} scale={0.75} tint="#b8906f" />
          <Carton x={354} y={215} scale={0.82} tint="#cca577" />
          <Carton x={395} y={220} scale={0.69} label={false} />
        </g>
        {!loading && load === 0 && <Pallet load={0} />}
      </g>
      <path d="M147 103H453M148 322H452" stroke="#633520" strokeWidth="2" />
      <path d="M153 324H449" stroke="#f7a565" />
      <path d="M137 84H463M137 327H463" stroke="#ffd0a1" strokeOpacity=".82" />
      <path d="M140 92v224M460 92v224" stroke="#a04729" strokeWidth="1.3" />
      {loading && progress >= 0.47 && <Pallet load={0} withdraw={phase(progress, 0.47, 0.515)} />}
      <Door open={open} panelFill={paint('panel')} railFill={paint('corrugation')} />
      <Door right open={open} panelFill={paint('panel')} railFill={paint('corrugation')} />
      {[139, 461].map((x) => (
        <g key={x} transform={'translate(' + x + ' 0)'}>
          {[86, 324].map((y) => (
            <g key={y}>
              <rect
                x="-5"
                y={y - 5}
                width="11"
                height="12"
                rx="2"
                fill="#a15237"
                stroke="#65331f"
                strokeWidth="1.2"
              />
              <rect x="-2.4" y={y - 2.3} width="5.8" height="6.6" rx="2.4" fill="#4d362d" />
            </g>
          ))}
          {[115, 173, 233, 304].map((y) => (
            <g key={y}>
              <rect
                x="-2"
                y={y}
                width="13"
                height="8"
                rx="1"
                fill="#9d6146"
                stroke="#633b27"
                strokeWidth=".7"
              />
              <rect
                x="6"
                y={y - 1}
                width="5"
                height="10"
                rx="1.6"
                fill="#c28e6a"
                stroke="#653e2c"
                strokeWidth=".6"
              />
              <circle cx="1" cy={y + 4} r=".85" fill="#e5af89" />
            </g>
          ))}
        </g>
      ))}
      <g transform="translate(257 85)" color="#fff5e5" fill="#fff5e5">
        <Mark x={0} y={-0.6} scale={0.36} />
        <text
          x="17"
          y="10.5"
          fontFamily="Inter, Arial, sans-serif"
          fontWeight="760"
          fontSize="13.5"
          letterSpacing="-.55"
        >
          Leadlock
        </text>
      </g>
      <g fill="#ffe5c9" fontFamily="monospace" fontSize="5.4" letterSpacing=".5">
        <text x="158" y="94">
          LLKU 026891
        </text>
        <text x="441" y="94" textAnchor="end">
          22G1
        </text>
      </g>
      {loading
        ? progress > 0.3 && progress < 0.47 && <Pallet load={load} entry={1 - phase(progress, 0.3, 0.35)} />
        : load > 0 && <Pallet load={load} />}
    </Frame>
  )
}
