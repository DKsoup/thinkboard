'use strict'
const {test} = require('node:test')
const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const os = require('node:os')
const {parse,hasConflict,transaction,environment,manifest,pending,serviceFile,base,payload,digest} = require('../bin/thinkboard.cjs')

function fixture(t) {
  const home = fs.mkdtempSync(path.join(os.tmpdir(),'thinkboard-check-'))
  t.after(()=>fs.rmSync(home,{recursive:true,force:true}))
  const file = key => path.join(home,key)
  const calls = []
  const env = environment(home,(program,args) => {
    if (program === 'systemctl' && args[1] === 'show') {
      if (args[4] === 'FragmentPath') return fs.existsSync(file(serviceFile)) ? file(serviceFile) : ''
      return args[4] === 'ActiveState' ? 'inactive' : 'disabled'
    }
    if (program === 'busctl') return env.busy ? 's "Bluetooth keyboard"' : 's "normal"'
    calls.push([program,...args])
    if (program === 'sudo') throw Error('unexpected root command')
    if (args[1] === 'enable' && env.broken) throw Error('unit startup failed')
  })
  env.authenticate = () => { if (env.refuse) throw Error('sudo refused') }
  env.system = (cmd,cfg) => {
    calls.push(['access',cmd,cfg.id])
    if (env.denied === cmd) throw Error('permission denied')
  }
  const act = (line,src) => transaction(env,parse(line.split(' ')),
      (_,cfg)=>{cfg.adapter ??= 'hci0';return []},src)
  return {home,file,calls,env,act}
}

test('reject unknown options, malformed host, adapter injection and dry-run misuse',()=>{
  for (const a of [['setup','--adapter','hci0\nExecStart=oops'],['setup','--host','stale'],['setup','--sudo'],['stop','--dry-run'],['start','extra']]) {
    assert.throws(()=>parse(a))
  }
})

test('dry-run has no writes, no elevation or service changes',t=>{
  const {home,act,calls}=fixture(t)
  act('setup --dry-run --dedicated --boot --one-seat')
  assert.deepEqual(fs.readdirSync(home),[])
  assert.deepEqual(calls,[])
})

test('default profile and emergency stop, idempotent install, reversible removal',t=>{
  const {act,calls,file}=fixture(t)
  act('setup')
  const unit=fs.readFileSync(file(serviceFile),'utf8')
  assert.match(unit,/--no-logout/)
  assert.doesNotMatch(unit,/--dedicated/)
  assert.equal(JSON.parse(fs.readFileSync(file(manifest))).version,'1.0.0-rc.1')
  const output=[]
  const log=t.mock.method(console,'log',(...args)=>output.push(args.join(' ')))
  act('status')
  log.mock.restore()
  assert.match(output[0],/^(Installed version|安装版本) 1\.0\.0-rc\.1$/)
  const count=calls.length
  act('setup')
  act('uninstall --dry-run')
  assert.equal(calls.length,count)
  act('stop')
  act('start')
  act('uninstall')
  for (const k of [serviceFile,manifest,pending,base+'share/hogp-kbd.py']) assert.ok(!fs.existsSync(file(k)))
  assert.deepEqual(calls.filter(c=>c[0]==='access').map(c=>c[1]),['install','verify','remove'])
})

test('dedicated profile is explicit, stable, and independent of npm prefix',t=>{
  const {act,file}=fixture(t)
  act('setup --dedicated --boot --one-seat --adapter hci1 --host 02:00:00:00:00:01')
  assert.match(fs.readFileSync(file(serviceFile),'utf8'),/--adapter hci1 --dedicated --receiver 02:00:00:00:00:01/)
  assert.ok(fs.existsSync(file(base+'bin/thinkboard.cjs')))
  assert.ok(fs.existsSync(file('.config/wireplumber/wireplumber.conf.d/50-thinkboard.conf')))
  act('setup')
  act('uninstall')
})

test('busy session blocks install and uninstall',t=>{
  const {env,act,calls}=fixture(t)
  env.busy=true
  assert.throws(()=>act('setup'),/normal mode|普通模式/)
  assert.equal(calls.length,0)
  env.busy=false
  act('setup')
  env.busy=true
  assert.throws(()=>act('uninstall'),/normal mode|普通模式/)
  act('stop')
})

test('refuse unmanaged files and symlinks',t=>{
  const {file,act}=fixture(t)
  fs.mkdirSync(path.dirname(file(serviceFile)),{recursive:true})
  fs.writeFileSync(file(serviceFile),'custom')
  assert.throws(()=>act('setup'),/preserve an existing|保留已有/)
  assert.equal(fs.readFileSync(file(serviceFile),'utf8'),'custom')
  fs.unlinkSync(file(serviceFile))
  fs.symlinkSync('/dev/null',file(serviceFile))
  assert.throws(()=>act('setup'),/symbolic link|符号链接/)
})

test('preserve locally edited files on uninstall',t=>{
  const {file,act}=fixture(t)
  act('setup')
  fs.appendFileSync(file(serviceFile),'# manual')
  assert.throws(()=>act('uninstall'),/preserve an existing|保留已有/)
  assert.ok(fs.readFileSync(file(serviceFile),'utf8').endsWith('# manual'))
})

test('access rejected and service failure both roll back files',t=>{
  const {env,act,file}=fixture(t)
  env.denied='install'
  assert.throws(()=>act('setup'),/permission denied/)
  assert.ok(!fs.existsSync(file(manifest)))
  env.denied=null
  env.broken=true
  assert.throws(()=>act('setup'),/startup failed/)
  for(const k of [pending,manifest,serviceFile]) assert.ok(!fs.existsSync(file(k)))
})

test('upgrade rollback restores previous engine bytes',t=>{
  const {file,act,env}=fixture(t)
  act('setup')
  const key=base+'share/hogp-kbd.py'
  const state=JSON.parse(fs.readFileSync(file(manifest)))
  state.hashes[key]=digest('previous')
  fs.writeFileSync(file(key),'previous')
  fs.writeFileSync(file(manifest),JSON.stringify(state))
  env.broken=true
  assert.throws(()=>act('setup'),/startup failed/)
  assert.equal(fs.readFileSync(file(key),'utf8'),'previous')
  env.broken=false
  act('setup')
  assert.equal(fs.readFileSync(file(key),'utf8'),payload(state.cfg)[key])
})

test('interruption leaves a recoverable journal and blocks conflicting operations',t=>{
  const {file,act,env}=fixture(t)
  env.broken=true
  env.denied='remove'
  assert.throws(()=>act('setup'),/recover/)
  assert.ok(fs.existsSync(file(pending)))
  assert.throws(()=>act('setup'),/recover/)
  env.denied=null
  act('recover')
  assert.ok(!fs.existsSync(file(pending)))
  assert.ok(!fs.existsSync(file(serviceFile)))
})

test('refuse damaged package before privileged step',t=>{
  const {home,act,calls}=fixture(t)
  fs.writeFileSync(path.join(home,'checksums.json'),'{}')
  fs.writeFileSync(path.join(home,'package.json'),'{}')
  assert.throws(()=>act('setup',home),/integrity check failed|发行文件/)
  assert.equal(calls.length,0)
})

test('authentication denied leaves no files or pending transaction',t=>{
  const {home,act,env,calls}=fixture(t)
  env.refuse=true
  assert.throws(()=>act('setup'),/sudo refused/)
  assert.deepEqual(fs.readdirSync(home),[])
  assert.deepEqual(calls,[])
})

test('preflight protects existing installations even when the old service is stopped',()=>{
  const env = {home:'/home/test', show:()=>'', mode:()=>null}
  assert.equal(hasConflict(env,()=>false),false)
  for (const file of [
    '/home/test/.config/systemd/user/x230-hogp.service',
    '/home/test/.local/share/x230-hid/installed.json',
    '/home/test/.local/share/x230-hid/transaction.json',
    '/etc/udev/rules.d/99-x230-hid.rules',
    '/etc/udev/rules.d/99-x230-hid-rc.rules',
    '/etc/systemd/system/x230-hid-panel.service',
    '/etc/udev/rules.d/99-thinkboard-rc.rules'
  ]) assert.equal(hasConflict(env,p=>p===file),true,file)
  const old = environment(env.home,(name,args)=>name==='systemctl' && args[2]==='x230-hogp.service' ? '/external' : '')
  assert.equal(hasConflict(old,()=>false),true)
  assert.equal(hasConflict({...env, mode:()=>'s "normal"'},()=>false),true)
})

test('package, CLI, service and recovery path agree on the ThinkBoard name',()=>{
  const pkg = require('../package.json')
  assert.equal(pkg.name,'thinkboard')
  assert.deepEqual(pkg.bin,{thinkboard:'bin/thinkboard.cjs'})
  assert.equal(serviceFile,'.config/systemd/user/thinkboard.service')
  const files = payload({adapter:'hci0'})
  assert.ok(files['.local/share/thinkboard/bin/thinkboard.cjs'])
  assert.ok(files[serviceFile].includes('%h/.local/share/thinkboard/share/hogp-kbd.py'))
  assert.ok(files[serviceFile].includes('BusName=org.x230.Hogp'))
})
