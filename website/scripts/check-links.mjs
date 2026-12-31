import { globSync, readFileSync, statSync } from 'node:fs'
import { parse } from 'parse5'
import { base, site } from '../site.mjs'

const pages = new Map()
const links = []

function collect(node, page) {
  for (const { name, value } of node.attrs ?? []) {
    if (name === 'id') pages.get(page).add(value)
    if (name === 'href' || name === 'src') links.push({ page, value })
  }
  for (const child of node.childNodes ?? []) collect(child, page)
}

for (const path of globSync('**/*.html', { cwd: 'dist' })) {
  const page = base + path.replace(/index\.html$/, '')
  pages.set(page, new Set())
  collect(parse(readFileSync('dist/' + path, 'utf8')), page)
}

if (!pages.has(base)) throw new Error('Missing documentation home page')
let checked = 0
for (const { page, value } of links) {
  const { origin, pathname, hash } = new URL(value, site + page)
  if (origin !== site) continue
  const path = decodeURIComponent(pathname)
  const fragment = decodeURIComponent(hash.slice(1))
  const ids = pages.get(path)
  const valid = ids
    ? !fragment || ids.has(fragment)
    : path.startsWith(base) && statSync('dist/' + path.slice(base.length), { throwIfNoEntry: false })?.isFile()
  if (!valid) throw new Error(`Broken reference on ${page}: ${value}`)
  checked++
}
console.log(`Verified ${checked} internal references across ${pages.size} HTML files at ${base}`)
