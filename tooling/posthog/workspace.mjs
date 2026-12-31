import { globSync, readFileSync } from 'node:fs'

process.chdir(process.argv[2])
const packages = globSync('**/package.json', { exclude: ['**/node_modules/**', '**/dist/**'] })
const names = new Set()
const links = new Set()
for (const path of packages) {
    const pkg = JSON.parse(readFileSync(path, 'utf8'))
    names.add(pkg.name)
    for (const section of ['dependencies', 'devDependencies', 'peerDependencies', 'optionalDependencies']) {
        for (const [name, version] of Object.entries(pkg[section] ?? {})) {
            if (version.startsWith('workspace:')) {
                links.add(name)
            }
        }
    }
}
const missing = links.difference(names)
if (missing.size) {
    throw new Error('Missing local packages: ' + [...missing].join(', '))
}
const manifests = globSync('products/*/manifest.tsx')
if (!manifests.includes('products/product_analytics/manifest.tsx') || !names.has('@posthog/frontend')) {
    throw new Error('Missing PostHog frontend or analytics manifest')
}
console.log(`Found ${manifests.length} product manifests and resolved ${links.size} workspace dependencies`)
