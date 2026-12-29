const fs = require('node:fs')
for (const file of ['src/checkout.js', 'src/hero.js']) {
  if (!fs.existsSync(file)) throw new Error(`Missing ${file}`)
  require('node:child_process').execFileSync(process.execPath, ['--check', file])
}
console.log('Storefront build passed')
