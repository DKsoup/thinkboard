#!/usr/bin/env node
'use strict'
const fs = require('node:fs')
const os = require('node:os')
const path = require('node:path')
const { spawnSync } = require('node:child_process')
const { parseArgs } = require('node:util')
const { createHash, randomUUID } = require('node:crypto')
const root = path.resolve(__dirname, '..')
const pkg = require('../package.json')
const unit = 'thinkboard.service'
const serviceFile = '.config/systemd/user/' + unit
const wireFile = '.config/wireplumber/wireplumber.conf.d/50-thinkboard.conf'
const base = '.local/share/thinkboard/'
const manifest = base + 'installed.json'
const pending = base + 'transaction.json'
const names = ['package.json', ...pkg.files, 'LICENSE']
const allowed = new Set([...names.map(n => base + n), serviceFile, wireFile, manifest, pending])
const digest = s => createHash('sha256').update(s).digest('hex')
const read = p => fs.readFileSync(p, 'utf8')
const fail = msg => { throw new Error(msg) }
const exists = p => !!fs.lstatSync(p, { throwIfNoEntry: false })
const {language,help,t,describe} = require('./messages.cjs')

function parseOptions(args) {
  try {
    return parseArgs({args, allowPositionals: true, options: {
      help: {type: 'boolean', short: 'h'}, version: {type: 'boolean', short: 'v'},
      'dry-run': {type: 'boolean'}, boot: {type: 'boolean'}, dedicated: {type: 'boolean'},
      'one-seat': {type: 'boolean'}, adapter: {type: 'string'}, host: {type: 'string'}
    }})
  } catch (error) {
    if (!error.code?.startsWith('ERR_PARSE_ARGS_')) throw error
    // Only display an option name, never the host address or other option values.
    const option = error.message.match(/'(-{1,2}[a-zA-Z0-9-]+)/)?.[1]
    if (!option) fail(t('invalidCommand'))
    fail(t(error.code === 'ERR_PARSE_ARGS_UNKNOWN_OPTION' ? 'unknownOption' : 'invalidOption', option))
  }
}

function parse(args) {
  const {values: flags, positionals} = parseOptions(args)
  let [cmd] = positionals
  if (!args.length || flags.help) cmd = 'help'
  if (flags.version) cmd = 'version'
  if (!['help','version','doctor','status','setup','uninstall','recover','start','stop','forget-host'].includes(cmd)
      || positionals.length > 1) fail(t('invalidCommand'))
  for (const key of Object.keys(flags)) {
    if (cmd === 'setup' || ['version','help'].includes(cmd)) continue
    if ((cmd === 'uninstall' && key === 'dry-run') || (cmd === 'doctor' && key === 'adapter')) continue
    fail(t('unsupported',key))
  }
  if (flags.adapter !== undefined && !/^hci[0-9]+$/.test(flags.adapter)) fail(t('badAdapter'))
  if (flags.host !== undefined && !/^([0-9a-f]{2}:){5}[0-9a-f]{2}$/i.test(flags.host)) fail(t('badHost'))
  return {cmd, flags}
}

function command(name, args, optional = false) {
  const privileged = name === 'sudo'
  const r = spawnSync('/usr/bin/' + name, args, {encoding: 'utf8',
    stdio: privileged ? 'inherit' : 'pipe', timeout: privileged ? undefined : 40000})
  if (r.status !== 0) {
    if (optional) return null
    fail(t('commandFailed',name))
  }
  return (r.stdout || '').trim()
}

function environment(home = os.homedir(), run = command) {
  const user = (...args) => run('systemctl', ['--user', ...args])
  const show = (property, target = unit) => run('systemctl', ['--user','show',target,'-p',property,'--value'], true)
  const mode = () => run('busctl', ['--user','get-property','org.x230.Hogp','/org/x230/hogp','org.x230.Hogp','Mode'], true)
  const system = (action, cfg) => {
    const code = read(path.join(root, 'share/access.py'))
    const catalog = require('../checksums.json')
    if (digest(code) !== catalog['share/access.py']) fail(t('helperChanged'))
    run('sudo', ['--','/usr/bin/python3','-I','-S','-c',code,language,action,cfg.id,
      ...(cfg.boot ? ['boot'] : []), ...(cfg.dedicated ? ['dedicated'] : [])])
  }
  function checkOwnership() {
    const actual = show('FragmentPath')
    if (actual && actual !== path.join(home, serviceFile)) fail(t('conflict'))
  }
  function checkIdle() {
    checkOwnership()
    const active = show('ActiveState') || (show('LoadState') === 'not-found' ? 'inactive' : null)
    const value = mode()
    if (!active || !['active','inactive','failed'].includes(active)
        || (active === 'active' && value !== 's "normal"') || (value && value !== 's "normal"')) {
      fail(t('busy'))
    }
  }
  const authenticate = () => run('sudo',['-v'])
  return {home, run, user, show, mode, system, checkIdle, checkOwnership, authenticate, checkSystemFiles}
}

// A stopped pre-ThinkBoard service can still claim the devices on the next login.
// Keep its files and the shared D-Bus name intact. Never migrate an active install.
function hasConflict(env, present = exists) {
  const {home} = env
  const files = [
    path.join(home,serviceFile),
    path.join(home,'.config/systemd/user/x230-hogp.service'),
    path.join(home,'.local/share/x230-hid/installed.json'),
    path.join(home,'.local/share/x230-hid/transaction.json'),
    path.join(home,'.config/wireplumber/wireplumber.conf.d/50-x230-hid.conf'),
    path.join(home,'.config/wireplumber/wireplumber.conf.d/50-one-seat.conf'),
    '/etc/udev/rules.d/99-x230-hid.rules',
    '/etc/udev/rules.d/99-x230-hid-rc.rules',
    '/etc/systemd/system/x230-hid-hotkeys.service',
    '/etc/systemd/system/x230-hid-panel.service',
    '/etc/systemd/system/x230-hid-keys.service',
    '/etc/udev/rules.d/99-thinkboard-rc.rules'
  ]
  return files.some(present) || !!env.show('FragmentPath') ||
    !!env.show('FragmentPath','x230-hogp.service') || !!env.mode()
}

function doctor(env, cfg, installed) {
  const errors = []
  function test(value, msg) {
    console.log((value ? '✓ ' : '✗ ') + msg)
    if (!value) errors.push(msg)
  }
  const {run, home} = env
  const ok = (name, args) => run(name, args, true) !== null
  test(process.platform === 'linux' && process.arch === 'x64', 'Linux x86_64')
  if (process.platform !== 'linux') return errors
  const get = p => { try { return read(p).trim() } catch { return '' } }
  test(process.getuid() !== 0 && os.userInfo().homedir === home &&
       (!process.env.XDG_CONFIG_HOME || process.env.XDG_CONFIG_HOME === path.join(home,'.config')),
       t('user'))
  test(/ThinkPad X230\b/i.test(get('/sys/class/dmi/id/product_version')), 'ThinkPad X230')
  test(ok('python3',['-I','-B','-c','import sys, curses, gi; from gi.repository import Gio,GLib,GLibUnix; assert sys.version_info >= (3,10)']), 'Python 3.10+ / python-gobject / curses')
  for (const name of ['sudo','systemctl','udevadm','loginctl','busctl']) test(exists('/usr/bin/'+name), name)
  test(ok('systemctl',['--user','show','-p','Version']), t('manager'))
  test(ok('systemctl',['is-active','--quiet','bluetooth.service']), 'bluetooth.service')
  const adapters = fs.existsSync('/sys/class/bluetooth') ?
    fs.readdirSync('/sys/class/bluetooth').filter(x => /^hci\d+$/.test(x)) : []
  if (!cfg.adapter && adapters.length === 1) cfg.adapter = adapters[0]
  test(adapters.includes(cfg.adapter), cfg.adapter ? t('adapter',cfg.adapter) : t('chooseAdapter'))
  if (cfg.adapter) {
    const prefix = ['--system','get-property','org.bluez','/org/bluez/'+cfg.adapter]
    const result = (intf, property) => run('busctl',[...prefix,'org.bluez.'+intf,property],true)
    test(result('Adapter1','Powered') === 'b true', t('power'))
    test(Number(result('LEAdvertisingManager1','SupportedInstances')?.split(' ')[1]) > 0, t('advertising'))
    const info = run('busctl',['--system','introspect','org.bluez',prefix[3],'org.bluez.GattManager1'],true)
    test(info?.includes('RegisterApplication'), t('gatt'))
    if (cfg.host) test(run('busctl',[...prefix.slice(0,3), prefix[3]+'/dev_'+cfg.host.replaceAll(':','_'),
      'org.bluez.Device1','Bonded'],true) === 'b true',t('bonded'))
  }
  for (const [alias,name] of [
    ['platform-i8042-serio-0-event-kbd','AT Translated Set 2 keyboard'],
    ['platform-i8042-serio-2-event-mouse','TPPS/2 IBM TrackPoint'],
    ['platform-thinkpad_acpi-event','ThinkPad Extra Buttons']
  ]) {
    const p = '/dev/input/by-path/' + alias
    let match = false, readable = false
    try {
      const node = path.basename(fs.realpathSync(p))
      match = get('/sys/class/input/'+node+'/device/name') === name
      fs.accessSync(p, fs.constants.R_OK)
      readable = true
    } catch {}
    test(match && (!installed || readable),name + (readable ? '' : t('permission')))
  }
  if (cfg.dedicated) {
    test(exists('/usr/bin/wpctl') && exists('/proc/acpi/ibm/hotkey') && exists('/etc/pam.d/login'), t('dedicatedDeps'))
    if (!installed) test(!exists('/etc/systemd/system/getty@tty2.service.d') &&
      !ok('systemctl',['is-active','--quiet','getty@tty2.service']) &&
      get('/sys/class/tty/tty0/active') !== 'tty2',t('tty'))
  }
  if (cfg['one-seat']) test(exists('/usr/bin/wireplumber'), 'WirePlumber')
  if (!installed) test(!hasConflict(env), t('legacy'))
  return errors
}

function payload(cfg, source = root) {
  const catalog = JSON.parse(read(path.join(source,'checksums.json')))
  const result = {}
  for (const name of names) {
    const text = read(path.join(source,name))
    if (name !== 'checksums.json' && digest(text) !== catalog[name]) fail(t('integrity',name))
    result[base+name] = text
  }
  const profile = [cfg.dedicated ? '--dedicated' : '--no-logout', ...(cfg.host ? ['--receiver',cfg.host] : [])]
  result[serviceFile] = result[base+'share/thinkboard.service.in'].replace('@ADAPTER@',cfg.adapter).replace('@PROFILE@',profile.join(' '))
  if (cfg['one-seat']) result[wireFile] = result[base+'share/one-seat.conf']
  return result
}

// The privileged helper verifies the root-only ledger before changes. For a
// no-op compare the readable system files without prompting for sudo.
function checkSystemFiles(cfg, recorded, directory = '/') {
  const files = ['etc/udev/rules.d/99-thinkboard-rc.rules']
  if (cfg.dedicated) files.push('etc/systemd/system/thinkboard-panel.service',
    'etc/systemd/system/thinkboard-keys.service', 'usr/lib/systemd/system-sleep/thinkboard-rc')
  const hashes = {}
  for (const name of files) {
    const file = path.join(directory, name)
    if (!fs.lstatSync(file, {throwIfNoEntry:false})?.isFile()) fail(t('systemFiles'))
    hashes[name] = digest(read(file))
    if (recorded && hashes[name] !== recorded[name]) fail(t('systemFiles'))
  }
  return hashes
}

function stopManaged(env, get, location) {
  // Neither journal is parsed here. Match the complete generated unit, including
  // the previous RC's restart policy, even during a partially applied upgrade.
  const file = location(serviceFile)
  if (env.show('FragmentPath') !== file || !fs.lstatSync(file, {throwIfNoEntry:false})?.isFile() ||
      ![manifest, pending].some(key => fs.lstatSync(location(key), {throwIfNoEntry:false})?.isFile())) {
    fail(t('stopUnknown'))
  }
  const body = get(serviceFile)
  const template = read(path.join(root, 'share/thinkboard.service.in'))
  const normalized = body.replace(/ --adapter hci\d+ --(?:no-logout|dedicated)(?: --receiver (?:[A-F0-9]{2}:){5}[A-F0-9]{2})?\n/,
    ' --adapter @ADAPTER@ @PROFILE@\n')
  if (body === normalized || (normalized !== template &&
      normalized !== template.replace('StartLimitIntervalSec=0','StartLimitIntervalSec=120\nStartLimitBurst=6'))) {
    fail(t('stopUnknown'))
  }
  env.user('stop', unit)
}

function forgetHost(env, cfg) {
  if (cfg.host) fail(t('pinned'))
  if (!/^hci\d+$/.test(cfg.adapter)) fail(t('corrupt'))
  env.checkOwnership()
  if (!['inactive','failed'].includes(env.show('ActiveState')) || env.mode()) fail(t('stopFirst'))
  const file = safePath(env.home, '.local/state/thinkboard/receiver-' + cfg.adapter)
  if (exists(file)) {
    if (!fs.lstatSync(file).isFile() || !new RegExp('^/org/bluez/' + cfg.adapter +
        '/dev_[A-F0-9]{2}(_[A-F0-9]{2}){5}$').test(read(file).trim())) fail(t('corrupt'))
    fs.unlinkSync(file)
  }
  console.log(t('forgotten'))
}

function safePath(home, key) {
  let p = home
  for (const item of key.split('/')) {
    p = path.join(p,item)
    if (fs.lstatSync(p,{throwIfNoEntry:false})?.isSymbolicLink()) fail(t('symlink',p))
  }
  return p
}

function store(home) {
  function location(key) {
    if (!allowed.has(key)) fail(t('unknownPath'))
    return safePath(home, key)
  }
  const get = key => { const p = location(key); return exists(p) ? read(p) : null }
  const put = (key, data) => {
    const p = location(key)
    if (data === null) { if (exists(p)) fs.unlinkSync(p); return }
    fs.mkdirSync(path.dirname(p),{recursive:true,mode:0o700})
    const tmp = p + '.' + randomUUID()
    fs.writeFileSync(tmp,data,{flag:'wx',mode:0o600,flush:true})
    fs.renameSync(tmp,p)
  }
  return {get,put,location}
}

function transaction(env, args, preflight = doctor, source = root) {
  const {cmd,flags} = args
  const {get,put,location} = store(env.home)
  if (cmd === 'stop') return stopManaged(env, get, location)
  if (cmd === 'recover') {
    const job = JSON.parse(get(pending))
    if (!job) { console.log(t('noRecovery')); return }
    env.checkIdle()
    recover(job)
    console.log(t('recovered'))
    return
  }
  const previous = JSON.parse(get(manifest))
  const mutating = !flags['dry-run']
  const cfg = {...(previous?.cfg || {id:randomUUID()}), ...flags}
  if (cmd === 'setup' && (cfg.adapter && !/^hci[0-9]+$/.test(cfg.adapter) ||
      cfg.host && !/^([0-9a-f]{2}:){5}[0-9a-f]{2}$/i.test(cfg.host))) fail(t('corrupt'))
  delete cfg['dry-run']
  if (cfg.host) cfg.host = cfg.host.toUpperCase()
  if (cmd === 'status') {
    console.log(previous?.version ? t('version',previous.version) : t('unmanaged'))
    console.log(t('service'),env.show('ActiveState') || t('unavailable'))
    console.log(t('mode'),env.mode()?.replace(/^s "(.*)"$/, '$1') || t('unknown'))
    if (get(pending)) console.log(t('pending'))
    return
  }
  if (cmd === 'doctor') {
    if (preflight(env,cfg,!!previous).length) fail(t('preflight'))
    return
  }
  if (get(pending)) fail(t('pending'))
  if (!previous && cmd !== 'setup') fail(t('missing'))
  if (cmd === 'setup') {
    if (preflight(env,cfg,!!previous).length) fail(t('preflight'))
    if (previous && ['boot','dedicated','one-seat','host','adapter'].some(k=>previous.cfg[k] !== cfg[k])) {
      fail(t('change'))
    }
  }
  const next = cmd === 'setup' ? payload(cfg, source) : {}
  const old = previous?.hashes || {}
  const before = {}
  for (const key of new Set([...Object.keys(old),...Object.keys(next)])) {
    const value = get(key)
    if ((key in old) ? value === null || digest(value) !== old[key] : value !== null)
      fail(t('preserve',key))
    before[key] = value
  }
  if (cmd === 'forget-host') return forgetHost(env, cfg)
  if (cmd === 'start') {
    env.checkOwnership()
    env.checkIdle()
    env.user('start',unit)
    return
  }
  const hashes = Object.fromEntries(Object.entries(next).map(([key,data])=>[key,digest(data)]))
  if (previous && JSON.stringify(old) === JSON.stringify(hashes)) {
    env.checkOwnership()
    env.checkSystemFiles(cfg, previous.systemHashes)
    console.log(t('unchanged'))
    return
  }
  env.checkIdle()
  const uninstall = cmd === 'uninstall'
  console.log(uninstall ? t('remove') : t('install'))
  console.log(Object.keys(before).join('\n'))
  console.log(t('permissions'))
  if (cfg.dedicated) console.log(t('dedicated'))
  if (cfg.boot) console.log(t('boot'))
  if (cfg['one-seat']) console.log(t('oneSeat'))
  if (!mutating) return
  env.authenticate()
  if (previous) env.system('verify',cfg)
  env.checkIdle()
  const job = {before, cfg, hashes, previous, uninstall,
    panelActive:!!(previous && cfg.dedicated && !uninstall &&
      env.run('systemctl', ['is-active','--quiet','thinkboard-panel.service'], true) === ''),
    active:env.show('ActiveState') === 'active',enabled:env.show('UnitFileState') === 'enabled'}
  fs.mkdirSync(path.dirname(location(pending)),{recursive:true,mode:0o700})
  fs.writeFileSync(location(pending), JSON.stringify(job), {flag:'wx', mode:0o600,flush:true})
  try {
    if (previous) env.user('disable','--now',unit)
    if (uninstall) env.system('remove',cfg)
    for (const key of Object.keys(before)) put(key, next[key] ?? null)
    if (!previous) env.system('install',cfg)
    else if (!uninstall && cfg.dedicated) env.system('refresh-panel', cfg)
    const systemHashes = uninstall ? null : env.checkSystemFiles(cfg, previous?.systemHashes)
    env.user('daemon-reload')
    if (!uninstall) {
      env.user('enable','--now',unit)
      if (env.mode() !== 's "normal"') fail(t('notNormal'))
    }
    put(manifest,uninstall ? null : JSON.stringify({version:pkg.version,cfg,hashes,systemHashes}))
    put(pending,null)
  } catch (error) {
    try { recover(job) } catch (rollback) {
      fail(t('rollback',describe(error),describe(rollback)))
    }
    fail(describe(error)+'\n'+t('recovered'))
  }
  console.log(uninstall ? t('removed') : t('ready'))

  function recover(job) {
    for (const [key,value] of Object.entries(job.before)) {
      const current = get(key)
      if (current !== null && current !== value && digest(current) !== job.hashes[key])
        fail(t('edited',key))
    }
    if (get(serviceFile) !== null) env.user('disable','--now',unit)
    if (!job.previous) env.system('remove',job.cfg)
    for (const [key,value] of Object.entries(job.before)) put(key,value)
    if (job.uninstall) env.system('restore',job.cfg)
    else if (job.previous && job.cfg.dedicated) {
      // A failed upgrade can leave the panel inactive. Restore the prior running
      // state explicitly in that case, leaving intentionally stopped panels alone.
      env.system(job.panelActive ? 'restore-panel' : 'refresh-panel', job.cfg)
    }
    env.user('daemon-reload')
    if (job.enabled) env.user('enable',unit)
    if (job.active) env.user('start',unit)
    put(manifest,job.previous ? JSON.stringify(job.previous) : null)
    put(pending,null)
  }
}

module.exports = {checkSystemFiles,parse,hasConflict,transaction,environment,payload,unit,serviceFile,manifest,pending,base,digest}
if (require.main === module) {
  try {
    const args = parse(process.argv.slice(2))
    if (args.cmd === 'version') console.log(pkg.version)
    else if (args.cmd === 'help') console.log(help(pkg.version))
    else {
      if (process.platform !== 'linux' && args.cmd !== 'doctor') fail(t('linux'))
      if (process.getuid?.() === 0) fail(t('root'))
      transaction(environment(),args)
    }
  } catch (error) {
    console.error('thinkboard:',describe(error))
    process.exitCode = 1
  }
}
