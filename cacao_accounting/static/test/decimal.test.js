// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: 2026 William Jose Moreno Reyes

const assert = require('assert');
const decimal = require('../js/decimal.js');

describe('decimal financial arithmetic', function () {
  it('preserves valid Numeric(20, 4) text and expands exponents', function () {
    assert.strictEqual(decimal.normalize('9999999999999.9999', 4), '9999999999999.9999');
    assert.strictEqual(decimal.normalize('123456789012.3456', 4), '123456789012.3456');
    assert.strictEqual(decimal.normalize('0012.3400', 4), '12.34');
    assert.strictEqual(decimal.normalize('-0.0000', 4), '0');
    assert.strictEqual(decimal.normalize('1.234567890123e2', 4), '123.4567');
    assert.strictEqual(decimal.normalize('5e-9', 9), '0.000000005');
  });

  it('adds and subtracts large balances without binary coercion', function () {
    assert.strictEqual(decimal.add('9007199254740993.20', '0.001'), '9007199254740993.201');
    assert.strictEqual(decimal.subtract('9007199254740993.20', '0.20'), '9007199254740993');
    assert.strictEqual(decimal.subtract('500', '200'), '300');
    assert.strictEqual(decimal.add('-500', '200'), '-300');
    assert.strictEqual(decimal.sum(['9999999999999.9999', '0.0001']), '10000000000000');
  });

  it('multiplies quantities and rates exactly before applying the field scale', function () {
    assert.strictEqual(decimal.multiply('123456789012.3456', '1'), '123456789012.3456');
    assert.strictEqual(decimal.multiply('1.000000001', '9999999999999.9999'), '10000000009999.9998999999999');
    assert.strictEqual(decimal.round(decimal.multiply('1.000000001', '9999999999999.9999'), 4), '10000000009999.9999');
    assert.strictEqual(decimal.divide('1', '3', 9), '0.333333333');
    assert.strictEqual(decimal.divide('0.01', '2', 4), '0.005');
  });

  it('formats the documented large amount without changing its digits', function () {
    const formatted = decimal.formatCurrency('9007199254740993.20', 'NIO', 'es-NI');
    assert.ok(formatted.includes('9,007,199,254,740,993.20'));
    assert.ok(!formatted.includes('9,007,199,254,740,994'));
    assert.match(decimal.formatFixed('0.000000001', 9, 'es-NI'), /^0[.,]000000001$/);
    assert.strictEqual(decimal.formatFixed('1234567890.12', 2, 'en-IN'), '1,23,45,67,890.12');
  });

  it('keeps fallbacks exact when a currency code is invalid', function () {
    assert.strictEqual(decimal.formatCurrency('9007199254740993.20', 'PE NT', 'es-NI'), '9007199254740993.2');
    assert.strictEqual(decimal.formatCurrency('1234.5', 'PE NT', 'es-NI'), '1234.5');
  });
});
