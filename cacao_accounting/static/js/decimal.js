// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: 2026 William Jose Moreno Reyes

/**
 * Aritmética y presentación decimal exacta para valores financieros.
 *
 * Los importes llegan como texto desde JSON o desde inputs HTML. Mantener
 * dígitos y escala evita que IEEE-754 altere cifras antes del payload o de
 * presentarlas. La utilidad no depende de bibliotecas externas.
 */
(function (root, factory) {
  const api = factory();
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  if (root) root.cacaoDecimal = api;
})(typeof globalThis !== 'undefined' ? globalThis : this, function () {
  const DEFAULT_SCALE = 9;
  const MAX_SCALE = 100;
  const MAX_TEXT_LENGTH = 128;
  const NUMERIC_PARTS = new Set(['integer', 'group', 'decimal', 'fraction']);

  function parse(value) {
    if (value === null || value === undefined || value === '') {
      return { negative: false, digits: 0n, scale: 0 };
    }
    const text = String(value).trim();
    if (!text || text.length > MAX_TEXT_LENGTH) return null;
    const match = text.match(/^([+-]?)(?:(\d+)(?:\.(\d*))?|\.(\d+))(?:[eE]([+-]?\d+))?$/);
    if (!match) return null;

    const integer = match[2] || '0';
    const fraction = match[3] ?? match[4] ?? '';
    const exponent = match[5] ? Number.parseInt(match[5], 10) : 0;
    if (!Number.isSafeInteger(exponent)) return null;
    const power = exponent - fraction.length;
    const rawDigits = (integer + fraction).replace(/^0+/, '') || '0';
    if (Math.abs(power) > MAX_SCALE || rawDigits.length + Math.max(0, power) > MAX_TEXT_LENGTH) return null;

    let digits = BigInt(rawDigits);
    let scale = 0;
    if (power >= 0) {
      digits *= 10n ** BigInt(power);
    } else {
      scale = -power;
    }
    return { negative: match[1] === '-', digits, scale };
  }

  function toString(value) {
    let { negative, digits, scale } = value;
    if (digits === 0n) return '0';
    while (scale > 0 && digits % 10n === 0n) {
      digits /= 10n;
      scale -= 1;
    }
    const raw = digits.toString().padStart(scale + 1, '0');
    const integer = scale ? raw.slice(0, -scale) : raw;
    const fraction = scale ? raw.slice(-scale) : '';
    return `${negative ? '-' : ''}${integer}${fraction ? `.${fraction}` : ''}`;
  }

  function alignedDigits(left, right) {
    const scale = Math.max(left.scale, right.scale);
    return {
      scale,
      left: left.digits * 10n ** BigInt(scale - left.scale),
      right: right.digits * 10n ** BigInt(scale - right.scale),
    };
  }

  function normalize(value, scale = DEFAULT_SCALE) {
    const parsed = parse(value);
    if (!parsed) return '0';
    const targetScale = Number.isInteger(scale) ? Math.max(0, Math.min(scale, MAX_SCALE)) : DEFAULT_SCALE;
    if (parsed.scale > targetScale) {
      parsed.digits /= 10n ** BigInt(parsed.scale - targetScale);
      parsed.scale = targetScale;
    }
    return toString(parsed);
  }

  function round(value, scale = DEFAULT_SCALE) {
    const parsed = parse(value);
    if (!parsed) return '0';
    const targetScale = Number.isInteger(scale) ? Math.max(0, Math.min(scale, MAX_SCALE)) : DEFAULT_SCALE;
    let digits = parsed.digits;
    if (parsed.scale > targetScale) {
      const divisor = 10n ** BigInt(parsed.scale - targetScale);
      const quotient = digits / divisor;
      const remainder = digits % divisor;
      digits = quotient + (remainder * 2n >= divisor ? 1n : 0n);
    } else {
      digits *= 10n ** BigInt(targetScale - parsed.scale);
    }
    return toString({ negative: parsed.negative, digits, scale: targetScale });
  }

  function add(left, right) {
    const a = parse(left);
    const b = parse(right);
    if (!a || !b) return '0';
    const aligned = alignedDigits(a, b);
    const leftDigits = a.negative ? -aligned.left : aligned.left;
    const rightDigits = b.negative ? -aligned.right : aligned.right;
    const total = leftDigits + rightDigits;
    return toString({
      negative: total < 0n,
      digits: total < 0n ? -total : total,
      scale: aligned.scale,
    });
  }

  function subtract(left, right) {
    const b = parse(right);
    return add(left, b ? toString({ ...b, negative: !b.negative }) : '0');
  }

  function multiply(left, right) {
    const a = parse(left);
    const b = parse(right);
    if (!a || !b) return '0';
    return toString({
      negative: a.negative !== b.negative,
      digits: a.digits * b.digits,
      scale: a.scale + b.scale,
    });
  }

  function divide(left, right, scale = DEFAULT_SCALE) {
    const a = parse(left);
    const b = parse(right);
    const targetScale = Number.isInteger(scale) ? Math.max(0, Math.min(scale, MAX_SCALE)) : DEFAULT_SCALE;
    if (!a || !b || b.digits === 0n) return '0';
    const power = targetScale + b.scale - a.scale;
    let numerator = a.digits;
    let denominator = b.digits;
    if (power >= 0) {
      numerator *= 10n ** BigInt(power);
    } else {
      denominator *= 10n ** BigInt(-power);
    }
    const quotient = numerator / denominator;
    const remainder = numerator % denominator;
    const digits = quotient + (remainder * 2n >= denominator ? 1n : 0n);
    return toString({ negative: a.negative !== b.negative, digits, scale: targetScale });
  }

  function sum(values) {
    return (values || []).reduce((total, value) => add(total, value), '0');
  }

  function compare(left, right) {
    const a = parse(left);
    const b = parse(right);
    if (!a || !b) return 0;
    const aligned = alignedDigits(a, b);
    const leftDigits = a.negative ? -aligned.left : aligned.left;
    const rightDigits = b.negative ? -aligned.right : aligned.right;
    return leftDigits === rightDigits ? 0 : leftDigits > rightDigits ? 1 : -1;
  }

  function isValid(value) {
    return parse(value) !== null;
  }

  function isZero(value) {
    const parsed = parse(value);
    return !parsed || parsed.digits === 0n;
  }

  function isPositive(value) {
    const parsed = parse(value);
    return Boolean(parsed && !parsed.negative && parsed.digits > 0n);
  }

  function maximum(left, right) {
    return compare(left, right) >= 0 ? normalize(left) : normalize(right);
  }

  function separators(locale) {
    const parts = new Intl.NumberFormat(locale).formatToParts(123456789.12);
    const integerParts = parts.filter((part) => part.type === 'integer');
    return {
      decimal: parts.find((part) => part.type === 'decimal')?.value || '.',
      group: parts.find((part) => part.type === 'group')?.value || ',',
      groupPattern: integerParts.slice(1).reverse().map((part) => part.value.length),
    };
  }

  function groupInteger(integer, locale) {
    const { group, groupPattern } = separators(locale);
    const groups = [];
    let remaining = integer;
    let patternIndex = 0;
    let size = groupPattern[0] || 3;
    while (remaining.length > size) {
      groups.unshift(remaining.slice(-size));
      remaining = remaining.slice(0, -size);
      patternIndex += 1;
      size = groupPattern[Math.min(patternIndex, groupPattern.length - 1)] || 3;
    }
    groups.unshift(remaining);
    return groups.join(group);
  }

  function format(value, options = {}) {
    const locale = options.locale || 'es-NI';
    const minimum = options.minimumFractionDigits ?? 0;
    const maximum = options.maximumFractionDigits ?? minimum;
    let digits = round(value, Math.max(minimum, maximum));
    const parsed = parse(digits);
    const negative = parsed?.negative || false;
    digits = toString({ ...parsed, negative: false });
    const [integer, fraction = ''] = digits.split('.');
    try {
      const { decimal } = separators(locale);
      const paddedFraction = fraction.padEnd(minimum, '0');
      return `${negative ? '-' : ''}${groupInteger(integer, locale)}${paddedFraction ? `${decimal}${paddedFraction}` : ''}`;
    } catch (_error) {
      const paddedFraction = fraction.padEnd(minimum, '0');
      return `${negative ? '-' : ''}${integer}${paddedFraction ? `.${paddedFraction}` : ''}`;
    }
  }

  function formatFixed(value, decimals, locale) {
    return format(value, {
      locale,
      minimumFractionDigits: decimals,
      maximumFractionDigits: decimals,
    });
  }

  function currencyTemplate(parts) {
    let started = false;
    return parts.map((part) => {
      if (!NUMERIC_PARTS.has(part.type)) return part.value;
      if (started) return '';
      started = true;
      return '{number}';
    }).join('');
  }

  function formatCurrency(value, currency, locale = 'es-NI', options = {}) {
    const minimum = options.minimumFractionDigits ?? 2;
    const maximum = options.maximumFractionDigits ?? 2;
    const amount = format(value, { locale, minimumFractionDigits: minimum, maximumFractionDigits: maximum });
    const parsed = parse(value);
    try {
      const formatter = new Intl.NumberFormat(locale, {
        style: 'currency',
        currency,
        minimumFractionDigits: minimum,
        maximumFractionDigits: maximum,
      });
      const parts = formatter.formatToParts(parsed?.negative ? -1 : 1);
      return currencyTemplate(parts).replace('{number}', amount.replace(/^-/, ''));
    } catch (_error) {
      return normalize(value, 9);
    }
  }

  return {
    add,
    compare,
    divide,
    format,
    formatCurrency,
    formatFixed,
    isPositive,
    isValid,
    isZero,
    maximum,
    multiply,
    normalize,
    round,
    subtract,
    sum,
  };
});
