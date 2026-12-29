const test = require('node:test')
const assert = require('node:assert/strict')
const { isValidPostalCode, checkoutLabel } = require('../src/checkout')
const { heroClassName } = require('../src/hero')

test('checkout accepts common US postal codes', () => {
  assert.equal(isValidPostalCode('10001'), true)
})

test('checkout button uses the approved label', () => {
  assert.equal(checkoutLabel, 'Continue to checkout')
})

test('checkout does not yet support Canadian postal codes', () => {
  assert.equal(isValidPostalCode('K1A 0B1'), false)
})

test('checkout does not yet support UK postal codes', () => {
  assert.equal(isValidPostalCode('SW1A 1AA'), false)
})

test('mobile hero keeps horizontal breathing room', () => {
  assert.match(heroClassName, /px-4/)
})
