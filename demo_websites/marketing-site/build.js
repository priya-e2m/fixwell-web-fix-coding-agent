const fs = require('node:fs')
for (const file of ['src/footer.js', 'src/contact.js']) {
  if (!fs.existsSync(file)) throw new Error(`Missing ${file}`)
  require('node:child_process').execFileSync(process.execPath, ['--check', file])
}
console.log('Marketing site build passed')
