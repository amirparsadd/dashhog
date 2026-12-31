import { execFileSync } from 'node:child_process'
import { existsSync, globSync, readFileSync } from 'node:fs'
import { strict as assert } from 'node:assert'

function examples(path) {
  const markdown = readFileSync(path, 'utf8')
  return Array.from(markdown.matchAll(/^```sh\n([\s\S]*?)^```$/gm), match => match[1])
}

const docs = 'src/content/docs'
let count = 0
for (const path of ['../README.md', ...globSync(docs + '/*.{md,mdx}')]) {
  for (const input of examples(path)) {
    try {
      execFileSync('sh', ['-n'], { input })
    } catch (error) {
      throw new Error('Invalid shell example in ' + path, { cause: error })
    }
    for (const [, file] of input.matchAll(/ -f ([\w./-]+\.yaml)\b/g)) {
      assert(existsSync('../' + file), 'Missing Compose file in ' + path + ': ' + file)
    }
    count++
  }
}

const [start, ready] = examples(docs + '/local.md')
assert.equal(examples('../README.md')[0], start + ready, 'README and quickstart commands differ')

const compose = readFileSync('../compose.yaml', 'utf8')
const required = new Set(Array.from(compose.matchAll(/\$\{(DASHHOG_\w+):\?/g), match => match[1]))
assert(required.size > 0, 'Expected required Compose credentials')
for (const page of ['local', 'docker', 'kubernetes']) {
  const shell = examples(docs + '/' + page + '.md').join('\n')
  const generated = new Set(Array.from(shell.matchAll(/^export (DASHHOG_\w+)=/gm), match => match[1]))
  for (const key of required) {
    assert(generated.has(key), page + ' must generate ' + key)
    if (page === 'kubernetes') assert(shell.includes(key + '=$' + key), 'Missing Secret key ' + key)
  }
}

const [capture, trends] = examples(docs + '/events.md')
const event = JSON.parse(capture.match(/<<JSON\n([\s\S]*?)\nJSON/)[1])
const { query } = JSON.parse(trends.match(/-d '([\s\S]*?)'/)[1])
assert.match(event.api_key, /^\$\{DASHHOG_TOKEN:/)
assert.match(trends, /Authorization: Bearer \$\{DASHHOG_ADMIN_TOKEN:/)
assert.equal(query.series[0].event, event.event, 'Query must count the example event')

const eventGuide = readFileSync(docs + '/events.md', 'utf8')
const filtered = JSON.parse(eventGuide.match(/```json\n([\s\S]*?)\n```/)[1])
assert.equal(filtered.event, event.event)
for (const { key, value } of filtered.properties) {
  assert.equal(event.properties[key], value, 'Filter must match the example event')
}
console.log('Verified ' + count + ' shell examples, README consistency, Compose files, credentials and event payloads')
