'use strict'
const { execFileSync: exec } = require('node:child_process')
const fs = require('node:fs')
const path = require('node:path')
const os = require('node:os')
const assert = require('node:assert/strict')
const pkg = require('../package.json')
const { digest } = require('../bin/thinkboard.cjs')
process.chdir(path.join(__dirname, '..'))
const out = path.resolve('dist')
const tmp = fs.mkdtempSync(path.join(os.tmpdir(),'thinkboard-pkg-'))
fs.mkdirSync(out,{recursive:true})
const npm = (...args) => exec(process.execPath,[process.env.npm_execpath, ...args,
  '--cache',path.join(tmp,'cache'),'--offline','--ignore-scripts','--no-audit','--no-fund'],{encoding:'utf8'})
try {
  // npm versions differ in the shape of the pack report. Verify the actual
  // archive in an empty directory so a stale dist file cannot pass the checks.
  const filename = pkg.name + '-' + pkg.version + '.tgz'
  npm('pack','--silent','--pack-destination',tmp)
  const expected = ['package.json','LICENSE','README.md','README.zh-CN.md',...pkg.files].sort()
  const tar = path.join(tmp,filename)
  const listing = exec('tar',['-tzf',tar],{encoding:'utf8'}).trim().split('\n').sort()
  assert.deepEqual(listing,expected.map(f=>'package/'+f))
  npm('install','-g','--prefix',tmp,tar)
  const installed = path.join(tmp,'lib/node_modules',pkg.name)
  for (const file of expected) {
    assert.deepEqual(fs.readFileSync(path.join(installed,file)),fs.readFileSync(file),file)
  }
  const cli = path.join(tmp,'bin',pkg.name)
  assert.equal(exec(cli,['--version'],{encoding:'utf8'}).trim(),pkg.version)
  for (const [locale,beta,expected] of [
    ['C','0',/Show installation/],
    ['zh_CN.UTF-8','0',/Show installation/],
    ['zh_CN.UTF-8','1',/查看安装版本/]
  ]) {
    const env = {...process.env, LC_ALL:locale, THINKBOARD_LANG:'', THINKBOARD_ZH_BETA:beta}
    assert.match(exec(cli,['--help'],{env,encoding:'utf8'}),expected)
  }
  require(path.join(installed,'bin/thinkboard.cjs')).payload({adapter:'hci0'})
  npm('uninstall','-g','--prefix',tmp,pkg.name)
  assert.ok(!fs.existsSync(installed) && !fs.lstatSync(cli,{throwIfNoEntry:false}))
  const archive = fs.readFileSync(tar)
  const sha = digest(archive)
  fs.writeFileSync(path.join(out,filename),archive)
  fs.writeFileSync(path.join(out,filename+'.sha256'),sha+'  '+filename+'\n')
  console.log('PASS',filename,listing.length,'files',archive.length,'bytes',sha)
} finally {
  fs.rmSync(tmp,{recursive:true,force:true})
}
