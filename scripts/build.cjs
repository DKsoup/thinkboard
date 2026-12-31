'use strict'
const fs = require('node:fs')
const path = require('node:path')
const {execFileSync} = require('node:child_process')
const {digest} = require('../bin/thinkboard.cjs')
const pkg = require('../package.json')
process.chdir(path.join(__dirname, '..'))
if (process.env.GITHUB_REF_TYPE === 'tag' && process.env.GITHUB_REF_NAME !== 'v' + pkg.version) {
  throw Error('tag does not match package version')
}
const lock = require('../package-lock.json')
for (const entry of [lock, lock.packages['']]) {
  if (entry.version !== pkg.version || entry.name !== pkg.name) throw Error('package lock mismatch')
}
if (!pkg.private || pkg.license !== 'SEE LICENSE IN LICENSE') throw Error('private RC only')
if (!fs.readFileSync('LICENSE','utf8').startsWith('MIT + NO CLAUDE License (MITNC-1.0)\n')) throw Error('wrong license')
const sums = {}
for (const name of ['package.json','LICENSE',...pkg.files]) {
  if (name === 'checksums.json') continue
  if (!fs.lstatSync(name).isFile()) throw Error('unexpected asset ' + name)
  const data = fs.readFileSync(name)
  if (name.endsWith('.py')) execFileSync('python3',['-I','-B','-c','import sys; compile(sys.stdin.buffer.read(),sys.argv[1],"exec")',name], {input:data})
  if (name.endsWith('.cjs')) execFileSync(process.execPath,['--check',name])
  sums[name] = digest(data)
}
fs.writeFileSync('checksums.json',JSON.stringify(sums,null,2)+'\n')
console.log(pkg.name,pkg.version,Object.keys(sums).length,'verified')
