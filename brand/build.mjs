import { readFileSync, writeFileSync } from 'node:fs'

function art(name) {
    const svg = readFileSync(new URL(name + '.svg', import.meta.url), 'utf8')
    return svg.slice(svg.indexOf('>') + 1, svg.indexOf('</svg>'))
}

const svg = `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 422 68" width="844" height="136" role="img" aria-label="DashHog" shape-rendering="crispEdges">
  <g transform="translate(0 4) scale(3)">${art('mark')}</g>
  <g transform="translate(126 0) scale(4)">${art('wordmark')}</g>
</svg>
`
writeFileSync(new URL('dashhog.svg', import.meta.url), svg)
