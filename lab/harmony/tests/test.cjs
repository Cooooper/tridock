const {boardingStatus} = require(process.argv[2]);
const cases = require('../../cases.json');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const passed = [];
for (const [name, now, departure, cancelled, expected] of cases) {
  assert.equal(boardingStatus(now, departure, !!cancelled), expected, name);
  passed.push(name);
}
fs.writeFileSync(process.argv[3], JSON.stringify(passed));
console.log('Boarding HAR passed', passed.length);
