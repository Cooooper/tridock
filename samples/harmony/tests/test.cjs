const assert = require('node:assert/strict');
const { due } = require(process.argv[2]);
for (const [name, price, coupon, expected] of [
  ['discount', 18000, 1500, 16500], ['floor', 100, 200, 0],
  ['zero', 0, 0, 0], ['invalid', 1, -1, -1]
]) {
  assert.equal(due(price, coupon), expected, name);
  console.log('PASS', name);
}
