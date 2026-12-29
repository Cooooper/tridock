const {due} = require('./Fare');
console.log(JSON.stringify(due(...process.argv.slice(2).map(Number))));
