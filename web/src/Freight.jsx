import React from 'react'
const range = (n) => Array.from({ length: n }, (_, i) => i)
export default function Freight({ opening = 0 }) {
  // Project each hinged door onto the same isometric axes as the box.
  const angle = opening * Math.PI * 0.905
  function hinge(x) {
    const side = x === 5 ? 1 : -1
    const pivot = x === 5 ? 5 : 139
    const u = Math.cos(angle) - side * Math.sin(angle)
    const v = side * Math.sin(angle)
    return 'matrix(' + u + ' ' + v + ' 0 1 ' + (pivot + (x - pivot) * u) + ' ' + (5 + (x - pivot) * v) + ')'
  }

  return (
    <svg
      className="freight"
      viewBox="30 -65 600 488"
      role="img"
      aria-label="Technical illustration of a Leadlock freight container with a technical dimension drawing"
    >
      <defs>
        <linearGradient id="side" x2=".9" y2=".5">
          <stop stopColor="#d9602c" />
          <stop offset=".6" stopColor="#c94e1b" />
          <stop offset="1" stopColor="#a93912" />
        </linearGradient>
        <linearGradient id="rib">
          <stop stopColor="#fca46c" />
          <stop offset=".12" stopColor="#e67740" />
          <stop offset=".34" stopColor="#d95e29" />
          <stop offset=".74" stopColor="#c54a18" />
          <stop offset="1" stopColor="#872c0d" />
        </linearGradient>
        <linearGradient id="roof" x2=".6" y2="1">
          <stop stopColor="#ffb780" />
          <stop offset=".4" stopColor="#f68a4e" />
          <stop offset="1" stopColor="#e5763a" />
        </linearGradient>
        <pattern id="shade" width="4" height="4" patternUnits="userSpaceOnUse">
          <path d="M0 4 4 0" stroke="#444547" strokeWidth="1" />
        </pattern>
      </defs>
      <g fill="none" stroke="#bcbec1" strokeWidth=".9">
        {range(11).map((i) => (
          <path
            key={i}
            d="M0 0 390 195"
            transform={'translate(' + (14 + i * 24) + ' ' + (190 - i * 12) + ')'}
            opacity=".42"
          />
        ))}
        {range(11).map((i) => (
          <path
            key={i}
            d="M0 0 400 -200"
            transform={'translate(' + (38 + i * 22) + ' ' + (290 + i * 11) + ')'}
            opacity=".42"
          />
        ))}
        <path
          d="M103 274 271 358 573 207 M271 342v30 M101 264v20 M573 196v20 M93 100v145 M85 100h16 M85 245h16"
          stroke="#737578"
        />
        <path
          d="M126 254 84 275 M271 326 271 350 M536 194 582 217 M126 120 71 92 M126 254 71 226"
          strokeDasharray="3 4"
        />
      </g>
      <path d="M126 254 271 326 553 220 605 156 394 105Z" fill="url(#shade)" opacity=".65" />
      <g strokeLinejoin="round">
        <g transform="translate(0 67)">
          <path d="M126 53 271 125 536 -7 391 -79Z" fill="url(#roof)" stroke="#823111" strokeWidth="2" />
          {range(25).map((i) => (
            <path
              key={i}
              d="M139 53 271 119"
              transform={'translate(' + i * 10.3 + ' ' + -i * 5.15 + ')'}
              stroke="#c65726"
              strokeWidth="5"
            />
          ))}
          {range(25).map((i) => (
            <path
              key={i}
              d="M138 55 270 121"
              transform={'translate(' + i * 10.3 + ' ' + -i * 5.15 + ')'}
              stroke="#ffc397"
              opacity=".75"
            />
          ))}
          <g transform="matrix(1 -.5 0 1 271 125)">
            <rect width="265" height="134" fill="url(#side)" stroke="#7f2b0b" strokeWidth="2" />
            {range(23).map((i) => (
              <rect key={i} x={8 + i * 10.85} y="6" width="8" height="122" rx="1.5" fill="url(#rib)" />
            ))}
            <path d="M1 4H264M1 129H264" stroke="#f78b51" strokeWidth="2" />
            <g fill="#fff8e8">
              <path
                transform="translate(43 43) scale(1.23)"
                d="M2 7 10 2.5V21l16 9-8 4.5L2 25.3z M14 5 22 9.5v5L34 21v6L14 16z M18 1 34 10v7L18 8z"
              />
              <text x="91" y="78" fontSize="32" fontWeight="700" letterSpacing="-1.5">
                Leadlock
              </text>
            </g>
            <text x="184" y="118" fill="#fff1cd" fontSize="8" fontFamily="monospace">
              LLKU 026891 4
            </text>
          </g>
          <g transform="matrix(1 .5 0 1 126 53)">
            <rect width="145" height="134" fill="#822d0d" stroke="#5a260f" strokeWidth="2" />
            <rect x="4" y="4" width="136" height="126" fill="#261c18" stroke="#552912" />
            <path d="M5 129 50 84H140V129Z" fill="#664130" />
            {range(3).map((row) =>
              range(3).map((col) => (
                <g
                  key={row + '-' + col}
                  transform={'translate(' + (7 + col * 39) + ' ' + (28 + row * 32) + ')'}
                >
                  <rect width="40" height="30" fill={row === 0 ? '#9d6946' : '#c69262'} stroke="#4c2918" />
                  <path d="M0 0 12 -12H52L40 0Z" fill="#e3b383" stroke="#432918" />
                  <path d="M17 0 29 -12H35L23 0V10H17Z" fill="#f3d4ae" />
                  <rect x="3" y="13" width="16" height="11" fill="#fff" />
                  <path d="M6 16v6m2-6v6m3-6v6m1-6v6m3-6v6" stroke="#312d2c" strokeWidth=".9" />
                </g>
              )),
            )}
            <path d="M5 126H140V131H5Z" fill="#9d401b" />
            {[5, 74].map((x) => (
              <g key={x} transform={hinge(x)} data-door={x === 5 ? 'left' : 'right'}>
                <rect width="65" height="124" fill="#a33712" stroke="#c67049" strokeWidth="2" />
                {range(6).map((i) => (
                  <rect
                    key={i}
                    x="4"
                    y={8 + i * 19}
                    width="57"
                    height="13"
                    rx="2"
                    fill="#8c2f0e"
                    stroke="#cc5220"
                  />
                ))}
                {x === 74 && (
                  <g transform="translate(22 40)">
                    <rect width="19" height="17" fill="#efb84b" />
                    <path d="M4 13 9 3 14 13Z" fill="#282828" />
                  </g>
                )}
                {[14, 50].map((a) => (
                  <g key={a}>
                    <rect x={a} width="5" height="124" fill="url(#rib)" stroke="#eabe99" strokeWidth=".6" />
                    {[4, 28, 88, 115].map((b) => (
                      <rect key={b} x={a - 2} y={b} width="9" height="5" fill="#654a36" stroke="#402818" />
                    ))}
                    <rect x={a - 2} y="72" width="17" height="4" fill="#eee0c8" />
                  </g>
                ))}
              </g>
            ))}
          </g>
        </g>
        <path
          d="M126 120 271 192 536 60 391 -12 126 120V254L271 326 536 194V60M271 192V326"
          stroke="#753419"
          strokeWidth="1.6"
          fill="none"
        />
      </g>
    </svg>
  )
}
