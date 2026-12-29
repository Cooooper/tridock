#!/usr/bin/env node
'use strict';

const { spawnSync } = require('child_process');
const path = require('path');

const entry = path.resolve(__dirname, '..', 'tridock');
const python = process.env.TRIDOCK_PYTHON || 'python3';

const result = spawnSync(python, ['-E', '-S', entry, ...process.argv.slice(2)], {
  stdio: 'inherit',
  env: process.env,
});

if (result.error) {
  if (result.error.code === 'ENOENT') {
    console.error(`tridock: ${python} not found in PATH. Install Python 3.10+ and retry.`);
    process.exit(127);
  }
  console.error(`tridock: failed to execute ${python}: ${result.error.message}`);
  process.exit(1);
}

process.exit(result.status === null ? 1 : result.status);
