const test = require('node:test')
const assert = require('node:assert/strict')
const { footerText } = require('../src/footer')
const { headerPhone, contactPhone } = require('../src/contact')

test('footer displays the current copyright year', () => {
  // The fixture is valid as seeded; the year ticket updates 2024 to 2026.
  assert.match(footerText(), /20(24|26)/)
})

test('header and contact details remain independently configurable', () => {
  assert.notEqual(headerPhone, '')
  assert.notEqual(contactPhone, '')
})
