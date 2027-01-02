'use strict';

// Construct arguments before a JSON-only tool boundary. Omit optional fields, never coerce nulls.
function stringArg(value, field) {
  if (typeof value !== 'string' || !value.trim() || value.includes('\0')) {
    throw new TypeError('invalid ' + field);
  }
  return value;
}

function searchArgs({pattern, path, include, regex = false}) {
  stringArg(pattern, 'pattern');
  if (typeof regex !== 'boolean') throw new TypeError('invalid regex flag');
  if (regex) {
    try { new RegExp(pattern); } catch { throw new TypeError('invalid search regex'); }
  } else {
    pattern = pattern.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  }
  const args = {pattern};
  if (path !== undefined) args.path = stringArg(path, 'path');
  if (include !== undefined) args.include = stringArg(include, 'include');
  return args;
}

function commandArgs({description, command, workdir}) {
  const args = {description: stringArg(description, 'description'), command: stringArg(command, 'command')};
  if (workdir !== undefined) args.workdir = stringArg(workdir, 'workdir');
  return args;
}

module.exports = {searchArgs, commandArgs};
